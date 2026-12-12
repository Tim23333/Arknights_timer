"""Loopback Web UI transport; all game and Qt work belongs to injected callbacks.

HTTP workers consume frozen state and submit commands through the application's
main-thread dispatcher. They never read memory or touch widgets directly.
"""

import json
import logging
import mimetypes
import os
import re
import socket
import sqlite3
import threading
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic
from urllib.parse import quote, unquote, urlsplit, parse_qs

from tools.enemy_preview_details import enemy_preview_details
from tools.roguelike_catalog import roguelike_catalog

from ..errors import DataError, StorageError, TimelineError, scope_of, spec_for, storage_is_full
from ..event_scope import command_scope, producer_scope, valid_scope
from ..desktop_paths import renderer_root
from ..storage_paths import data_root
from ..storage import WorkspaceConflict, WorkspaceStorage
from .resource_paths import BuiltinResources, bundle_root, garrison_display_catalog, plugin_resources_root
from .stage_simulator import PACK_PATH, simulator_pack, simulator_stage_entry
from .deployment_pack import DEPLOYMENT_PACK_PATH, deployment_pack
from .resource_versions import (MAX_PACKAGE, RESOURCE_FORMAT_ERRORS, InvalidSnapshotId, ResourceVersionIncompatible,
                                ResourceVersionInUse, ResourceVersions, managed_path)
from .client_diagnostics import record_client_event
from .garrison_report_store import ArchiveVersionChanged, ShopHistoryUnavailable
from .background_library import MAX_UPLOAD as BACKGROUND_MAX_UPLOAD, BackgroundLibrary
from .pet_resources import LIMITS as PET_BODY_LIMITS, PetResources
from .webui_preferences import WebUiPreferences
from .workspace_scope import resolve_workspace_run
from ..resource_control.budget import BudgetExceeded, ByteBudget
from .http_resources import HttpResources, RequestMemory, error_json
from .storage_health import storage_status

_LOG = logging.getLogger(__name__)
_WORKSPACE_LIMIT = 16 * 1024 * 1024  # Allows migration of existing whole browser workspaces.
_WORKSPACE_KINDS = frozenset({'roguelike', 'deployment', 'timeline'})


class ResourceSnapshotUnavailable(LookupError):
    pass


def _snapshot_pack(snapshot, relative, open_pack):
    if snapshot is None:
        return open_pack()
    path = snapshot.file('resources/' + relative.as_posix())
    return open_pack(path) if path else None


def _official_simulator_stages(snapshot):
    resolve = snapshot.game_file if snapshot else None
    try:
        themes = roguelike_catalog(resolve=resolve)['topics']
        return {key: stage for theme in themes
                for key, stage in roguelike_catalog(theme['id'], resolve=resolve).get('stages', {}).items()}
    except BudgetExceeded:
        raise
    except (FileNotFoundError, *RESOURCE_FORMAT_ERRORS):
        # Offline browsing is available with just the simulation pack.
        return {}


def request_trace(error):
    # A callback can embed a complete URL, upload name or command value in its
    # exception message. Keep the failure location and numeric OS cause.
    cause = type(error).__name__
    for name in ('errno', 'winerror', 'sqlite_errorcode'):
        value = getattr(error, name, None)
        if type(value) is int:
            cause += f' {name}={value}'
    return RuntimeError(cause).with_traceback(error.__traceback__)


class _BoundedServer(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = True
    # The inherited TCP backlog can be only five pending connections. A cold ESM
    # import graph can overflow that queue while this accept thread is briefly
    # descheduled, failing before an HTTP handler can return any response.
    # This is pending admission capacity, NOT more active workers: keep the
    # separate 16-worker semaphore and per-stream limits below unchanged.
    request_queue_size = 64

    def __init__(self, address, handler):
        self._slots = threading.BoundedSemaphore(16)
        self._rejected = {}
        self._active = set()
        self._admission = threading.Lock()
        self._draining = False
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        # Slow/malformed local callers must not create unlimited HTTP threads.
        with self._admission:
            if self._draining:
                self.shutdown_request(request)
                return
            accepted = self._slots.acquire(blocking=False)
            if accepted:
                self._active.add(request)
        if not accepted:
            code = BudgetExceeded.code
            _LOG.warning("本地请求并发已达上限", extra={"code": code, "evt": "webui.capacity", "http_status": 503})
            payload = json.dumps({"code": code, "error": "本地服务繁忙，请稍后重试"}).encode("ascii")
            try:
                request.setblocking(False)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\n"
                                + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode("ascii")
                                + payload)
                # Let a concurrent POST finish after the client receives the 503. Closing with
                # unread data can reset the Windows connection and discard the response.
                request.shutdown(socket.SHUT_WR)
                if len(self._rejected) >= 16:
                    oldest = next(iter(self._rejected))
                    oldest.close()
                    del self._rejected[oldest]
                self._rejected[request] = monotonic() + 1
            except OSError:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            with self._admission:
                self._active.discard(request)
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._admission:
                self._active.discard(request)
            self._slots.release()

    def begin_shutdown(self):
        with self._admission:
            self._draining = True
            requests = tuple(self._active)
        # Shutdown wakes blocked readers/writers, even when makefile() still
        # owns a socket reference. Do not close a handler's file from here.
        for request in requests:
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def service_actions(self):
        super().service_actions()
        now = monotonic()
        for request, deadline in tuple(self._rejected.items()):
            if now < deadline:
                try:
                    if request.recv(8192):
                        continue
                except BlockingIOError:
                    continue
                except OSError:
                    pass
            request.close()
            del self._rejected[request]

    def server_close(self):
        for request in self._rejected:
            request.close()
        self._rejected.clear()
        super().server_close()


class WebUiServer:
    """Serve bundled assets and validated JSON API on an ephemeral loopback port.

    ``policy_commit(fields, expected_generation)`` must validate and persist one
    atomic transaction. ``command(action, params)`` must dispatch to the main
    thread and return a real result, or raise when it cannot complete.
    """

    def __init__(self, state_provider, policy_provider, policy_commit, command,
                 docs, asset_dir=None, port=0, download=None, streams=None, preferences=None,
                 stream_allowed=None, report_store=None, health=None, pet_root=None, background_root=None,
                 operations=None, workspace_sources=None):
        self._state = state_provider
        self._health = health or (lambda: {'status': 'ok'})
        self._operations = operations
        self._policy = policy_provider
        self._commit = policy_commit
        self._command = command
        self._docs = docs
        self._download = download
        self._report_store = report_store
        self._preferences = preferences if preferences is not None else WebUiPreferences()
        self._assets = Path(asset_dir or renderer_root()).resolve()
        self._builtin = BuiltinResources()
        # Use the game data distributed with these assets. An EXE-adjacent
        # runtime override still belongs to the PC/emulator capture loaders.
        self._resources = ResourceVersions(self._builtin.root, bundle_root() / 'game_data',
                                           data_root() / 'resource_versions')
        self._workspaces = WorkspaceStorage()
        self._workspace_sources = workspace_sources
        self._resource_upload = threading.BoundedSemaphore(1)
        self._transport = HttpResources()
        self._clock_transport = ByteBudget(1024 * 1024, name='实时钟传输')
        self._request_memory = RequestMemory()
        self._plugin_assets = plugin_resources_root('breeze').resolve()
        self._plugin_source = bundle_root() / 'plugins' / 'breeze'
        self._pet = PetResources(assets=self._assets if asset_dir is not None else None, root=pet_root,
                                 plugin_resource_root=self._plugin_assets if asset_dir is None else None)
        self._background = BackgroundLibrary(background_root)
        self._background_upload = threading.BoundedSemaphore(1)
        self._pet_uploads = threading.BoundedSemaphore(2)
        self._port = port
        self._server = None
        self._thread = None
        self._lifecycle_lock = threading.RLock()
        self._commit_lock = threading.Lock()
        self._streams = streams or {}
        # At most four tabs (two channels each), leaving HTTP slots for commands.
        self._stream_slots = {key: threading.BoundedSemaphore(4) for key in self._streams}
        self._stream_allowed = stream_allowed or (lambda client: True)
        self._stream_lock = threading.Lock()
        self._stream_clients = set()
        self._stream_counts = {key: 0 for key in self._streams}

    def stream_counts(self):
        with self._stream_lock:
            return dict(self._stream_counts)

    @property
    def url(self):
        return f"http://127.0.0.1:{self._server.server_port}/" if self._server else None

    def start(self):
        with self._lifecycle_lock:
            return self._start()

    def _start(self):
        if self._server:
            return self.url
        owner = self
        for library in (self._pet, self._background):
            try:
                library.initialize()
            except (OSError, sqlite3.Error, TimelineError, ValueError):
                _LOG.exception('媒体初始化受阻，读取将保留明确失败状态',
                               extra={'evt': 'webui.media.initialize', 'code': 'STORAGE.READ_FAILED'})

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(5)
                self._body_holds = []

            def finish(self):
                try:
                    super().finish()
                finally:
                    for hold in self._body_holds:
                        hold.release()

            def log_message(self, format, *args):
                # The base handler embeds request lines in parser diagnostics.
                _LOG.debug("本地 HTTP 协议诊断")

            def log_request(self, code="-", size="-"):
                method = self.command if self.command in {"GET", "POST", "PUT", "HEAD"} else "other"
                _LOG.debug("本地 HTTP %s %s", method, code)

            def send_error(self, code, message=None, explain=None):
                if code == 501 and getattr(self, 'path', '').startswith('/api/'):
                    if self._validate_caller():
                        self._send(code, {'error': '此接口不支持该 HTTP 方法'})
                    return
                super().send_error(code, message, explain)

            def _send(self, status, data, content_type="application/json; charset=utf-8", *, cache_control="no-store",
                      code=None, exc=None, passive=False):
                if status >= 400 and isinstance(data, dict):
                    code = code or ("UI.REQUEST_FAILED" if status == 503 else "UI.REQUEST_REJECTED")
                    parts = self.path.partition("?")[0].split("/")
                    group = parts[2] if len(parts) > 2 and parts[1] == "api" else "asset"
                    if group not in {"asset", "pet", "background", "stream", "state", "health", "policy",
                                     "ui", "garrison", "logs", "docs", "diagnostics", "command", "resources",
                                     "deployment", "stage-simulator", "workspaces", "storage"}:
                        group = "other"
                    method = self.command.lower() if self.command in {"GET", "POST", "PUT", "HEAD"} else "other"
                    event = f"webui.{group}.{method}"
                    scope = scope_of(exc) or getattr(self, '_command_event_scope', None) or producer_scope(event)
                    if scope is None and group in ('deployment', 'stage-simulator'):
                        scope = valid_scope(self.headers.get('X-Breeze-Event-Scope')) or 'overview'
                    if scope is None and group == 'workspaces' and len(parts) == 4:
                        if parts[3] == 'deployment':
                            scope = valid_scope(self.headers.get('X-Breeze-Event-Scope')) or 'overview'
                        else:
                            scope = {'roguelike': 'roguelike', 'timeline': 'global'}.get(parts[3])
                    data = {**data, "code": code, **({"scope": scope} if scope else {})}
                    # A standby tab deliberately loses its stream. Returning its
                    # conflict status is sufficient and avoids a false alarm.
                    stream_conflict = status == 409 and self.path.startswith("/api/stream/")
                    if not stream_conflict:
                        spec = spec_for(code)
                        level = (logging.INFO if spec.severity == 'info' else
                                 logging.ERROR if exc and spec.severity == "error" else logging.WARNING)
                        _LOG.log(level, spec.label, extra={"code": code, "evt": event, "http_status": status, "scope": scope},
                                 exc_info=request_trace(exc) if level == logging.ERROR else None)
                if status >= 400:
                    # A bounded error response must still fit when normal response admission is full.
                    raw = error_json(data, code, valid_scope(data.get('scope')) if isinstance(data, dict) else None)
                    self._send_bytes(status, raw, content_type, cache_control, passive)
                else:
                    with owner._transport.encoded(data) as raw:
                        self._send_bytes(status, raw, content_type, cache_control, passive)

            def _send_bytes(self, status, data, content_type, cache_control, passive):
                try:
                    self._response_headers(status, len(data), content_type, cache_control, passive)
                    if self.command != "HEAD":
                        self.wfile.write(data)
                except OSError:
                    self.close_connection = True

            def _response_headers(self, status, length, content_type, cache_control, passive, attachment=None):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(length))
                if attachment is not None:
                    fallback = attachment if re.fullmatch(r'[A-Za-z0-9_.-]+', attachment) else (
                        'diagnostics.zip' if attachment.endswith('.zip') else 'diagnostics.txt')
                    self.send_header('Content-Disposition', f'attachment; filename="{fallback}"; '
                                     f"filename*=UTF-8''{quote(attachment, safe='')}")
                self.send_header("Cache-Control", cache_control)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", "default-src 'none'; sandbox; frame-ancestors 'none'" if passive else
                                 "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self' ws://127.0.0.1:* ws://localhost:*; img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
                self.end_headers()

            def _send_file(self, path, content_type="application/json; charset=utf-8", *,
                           cache_control="no-store", passive=False, attachment=None):
                with path.open('rb', buffering=0) as stream:
                    remaining = os.fstat(stream.fileno()).st_size
                    size = 0 if self.command == 'HEAD' else min(remaining, 65536)
                    with owner._transport.budget.reserve(size + 1024):
                        block = bytearray(size)
                        view = memoryview(block)
                        try:
                            self._response_headers(200, remaining, content_type, cache_control, passive, attachment)
                            if self.command == 'HEAD':
                                return
                            while remaining:
                                try:
                                    count = stream.readinto(view[:min(remaining, size)])
                                except OSError:
                                    _LOG.warning('本地文件传输读取中断',
                                                 extra={'code': 'STORAGE.READ_FAILED', 'evt': 'webui.asset.read'})
                                    self.close_connection = True
                                    return
                                if not count:
                                    self.close_connection = True
                                    return
                                self.wfile.write(view[:count])
                                remaining -= count
                        except OSError:
                            self.close_connection = True

            def _exception(self, exc, *, write=False):
                route = self.path.partition("?")[0]
                resource = route.startswith(('/api/resources/', '/api/deployment/', '/api/stage-simulator/',
                                             '/resources/'))
                if isinstance(exc, BudgetExceeded):
                    self._send(503, {'error': str(exc)}, code=exc.code, exc=exc)
                elif storage_is_full(exc):
                    code = 'STORAGE.CAPACITY_EXCEEDED'
                    self._send(507, {'error': spec_for(code).label}, code=code, exc=exc)
                elif isinstance(exc, InvalidSnapshotId):
                    self._send(400, {'error': str(exc)}, code='UI.REQUEST_REJECTED')
                elif isinstance(exc, ResourceVersionIncompatible):
                    self._send(409, {'error': str(exc)}, code='DATA.RESOURCE_INCOMPATIBLE', exc=exc)
                elif isinstance(exc, ResourceVersionInUse):
                    self._send(409, {'error': str(exc)}, code='UI.REQUEST_REJECTED', exc=exc)
                elif resource and isinstance(exc, RESOURCE_FORMAT_ERRORS):
                    self._send(400 if write else 500, {'error': '资源清单或内容无效'},
                               code='DATA.RESOURCE_INVALID', exc=exc)
                elif isinstance(exc, TimelineError):
                    status = 503 if exc.retryable else 400
                    if exc.code == "UI.COMMAND_OUTCOME_UNKNOWN":
                        status = 504
                    elif exc.code == 'STORAGE.CAPACITY_EXCEEDED':
                        status = 507
                    elif exc.spec.domain == "storage":
                        status = 500
                    elif exc.code == 'DATA.RESOURCE_INVALID':
                        status = 400 if write else 500
                    elif exc.code == 'DATA.RESOURCE_INCOMPATIBLE':
                        status = 409
                    self._send(status, {"error": exc.message}, code=exc.code, exc=exc)
                elif isinstance(exc, TimeoutError):
                    self._send(503, {"error": "本地服务响应超时，请稍后重试"}, code="UI.REQUEST_FAILED", exc=exc)
                elif isinstance(exc, sqlite3.DatabaseError):
                    primary_code = (getattr(exc, "sqlite_errorcode", 0) or 0) & 0xff
                    corrupt = primary_code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}
                    code = "STORAGE.WRITE_FAILED" if write and not corrupt else "STORAGE.READ_FAILED"
                    self._send(500, {"error": spec_for(code).label}, code=code, exc=exc)
                elif isinstance(exc, OSError):
                    if resource or route.startswith(("/api/garrison/", "/api/logs/", "/api/pet/", "/api/background/",
                                         "/api/workspaces/",
                                         "/api/docs/", "/api/ui/", "/api/resources/")) or route == "/api/policy" or not route.startswith("/api/"):
                        code = "STORAGE.WRITE_FAILED" if write else "STORAGE.READ_FAILED"
                    else:
                        code = "UI.ACTION_FAILED"
                    self._send(500, {"error": spec_for(code).label}, code=code, exc=exc)
                else:
                    self._send(503 if isinstance(exc, RuntimeError) else 500,
                               {"error": "后端操作失败，请查看诊断日志"}, code="UI.ACTION_FAILED", exc=exc)

            def _validate_caller(self):
                allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
                if self.headers.get("Host") not in allowed:
                    self._send(403, {"error": "仅允许本机地址访问"})
                    return False
                origin = self.headers.get("Origin")
                if origin and origin != "http://" + self.headers.get("Host", ""):
                    self._send(403, {"error": "拒绝跨来源访问"})
                    return False
                if self.headers.get("Sec-Fetch-Site") == "cross-site":
                    self._send(403, {"error": "拒绝跨站访问"})
                    return False
                return True

            def _pet_request(self, route, body=None):
                try:
                    result = owner._pet.handle(route, parse_qs(urlsplit(self.path).query), body)
                    self._send(*result)
                except LookupError as error:
                    self._send(404, {"ok": False, "error": str(error)})
                except BudgetExceeded:
                    raise
                except (ValueError, RecursionError) as error:
                    self._send(400, {"ok": False, "error": str(error)})

            def _background_image(self, query):
                ident = query.get("id", [""])[0]
                thumbnail = query.get("variant", [""])[0] == "thumbnail"
                try:
                    media = owner._background.image(ident, thumbnail=thumbnail)
                except LookupError as error:
                    self._send(404, {"error": str(error)})
                    return
                self._send(200, media, "image/webp", cache_control="private, max-age=86400, immutable")

            def _read_body(self, length, *, json_body=True):
                raw, hold = owner._request_memory.read(self.rfile, length, json_body=json_body)
                self._body_holds.append(hold)
                return raw

            def _resource_snapshot(self, query):
                ident = query.get('snapshot', [None])[0]
                try:
                    return owner._resources.get(ident)
                except FileNotFoundError as error:
                    raise ResourceSnapshotUnavailable('找不到所用的资源快照') from error

            def _resource_missing(self, message):
                self._send(404, {'error': message}, code='DATA.RESOURCE_MISSING')

            def _resource_file(self, snapshot, relative):
                suffix = Path(relative).suffix
                if not relative.startswith('images/') or not managed_path('resources/' + relative):
                    return self._resource_missing('图片资源不存在')
                path = snapshot.file('resources/' + relative)
                if path is None:
                    return self._resource_missing('此快照缺少图片资源')
                mime = mimetypes.guess_type('asset' + suffix)[0] or 'application/octet-stream'
                self._send_file(path, mime, cache_control='private, max-age=31536000, immutable', passive=True)

            def _install_resources(self, length, content_type):
                if content_type != 'application/octet-stream':
                    raise ValueError('资源包需要以 ZIP 文件上传')
                if not 0 < length <= MAX_PACKAGE:
                    return self._send(413, {'error': '资源包为空或超过大小限制'})
                if not owner._resource_upload.acquire(blocking=False):
                    return self._send(503, {'error': '正在安装资源，请稍后重试'}, code=BudgetExceeded.code)
                problem = None
                try:
                    with owner._resources.upload(length) as temporary:
                        with temporary.open('wb') as stream:
                            while length:
                                size = min(length, 1024 * 1024)
                                data, hold = owner._request_memory.read(self.rfile, size, json_body=False)
                                try:
                                    stream.write(data)
                                finally:
                                    del data
                                    hold.release()
                                length -= size
                            stream.flush()
                            os.fsync(stream.fileno())
                        snapshot_id = owner._resources.install(temporary).id
                except Exception as error:
                    problem = error
                finally:
                    owner._resource_upload.release()
                # A response acknowledges cleanup/admission release as well as installation.
                if problem is not None:
                    self._exception(problem, write=True)
                else:
                    self._send(200, {'id': snapshot_id})

            def _garrison_query(self, path, query):
                prefix = next(prefix for prefix in ('operations', 'shop-identities', 'export')
                              if path.startswith('/api/garrison/' + prefix + '/'))
                try:
                    session = path.removeprefix('/api/garrison/' + prefix + '/')
                    if not re.fullmatch('[0-9a-f]{32}', session):
                        raise ValueError('无效的战报标识')
                    number = int(query['round'][0]) if 'round' in query else None
                    offset, limit = int(query.get('offset', ['0'])[0]), int(query.get('limit', ['25'])[0])
                    if offset < 0 or not 1 <= limit <= 200 or number is not None and not 1 <= number <= 99:
                        raise ValueError('无效的战报查询范围')
                    token = query.get('version', [None])[0]
                    if prefix == 'export':
                        self._garrison_export(session, token)
                        return
                    result = (owner._report_store.operations_page(session, offset, limit, number, token)
                              if prefix == 'operations' else owner._report_store.shop_identities(session, number, token))
                except ArchiveVersionChanged as error:
                    self._send(409, {'error': str(error)})
                except ShopHistoryUnavailable as error:
                    self._send(422, {'error': str(error)}, code='STORAGE.READ_FAILED', exc=error)
                except LookupError:
                    self._send(404, {'error': '对局记录不存在'})
                except BudgetExceeded:
                    raise
                except ValueError as error:
                    self._send(400, {'error': str(error)})
                else:
                    self._send(404, {'error': '对局记录不存在'}) if result is None else self._send(200, result)

            def _garrison_export(self, session, token):
                if self.request_version != 'HTTP/1.1':
                    self._send(505, {'error': '流式导出需要 HTTP/1.1'})
                    return
                chunks = iter(owner._report_store.export_chunks(session, token))
                started = False
                try:
                    first = next(chunks)  # Validate before promising a successful download.
                    self.protocol_version = 'HTTP/1.1'
                    self.close_connection = True
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    name = f'微风的工具包-卫戍战报-{session}.json'
                    self.send_header('Content-Disposition',
                        f'attachment; filename="garrison-{session}.json"; filename*=UTF-8\'\'{quote(name, safe="")}')
                    self.send_header('Transfer-Encoding', 'chunked')
                    self.send_header('Connection', 'close')
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('X-Content-Type-Options', 'nosniff')
                    self.end_headers()
                    started = True
                    from itertools import chain
                    for chunk in chain((first,), chunks):
                        if not chunk:
                            continue
                        with owner._transport.budget.reserve(len(chunk)):
                            self.wfile.write(f'{len(chunk):X}\r\n'.encode('ascii'))
                            self.wfile.write(chunk)
                            self.wfile.write(b'\r\n')
                    self.wfile.write(b'0\r\n\r\n')
                    self.wfile.flush()
                except Exception as error:
                    # Missing the terminating chunk makes interrupted exports fail at the client.
                    self.close_connection = True
                    if not started:
                        raise
                    _LOG.warning('卫戍导出流未完成，连接已关闭',
                                 extra={'evt': 'webui.garrison.export', 'code': 'STORAGE.READ_FAILED',
                                        'exception_type': type(error).__name__})
                finally:
                    close = getattr(chunks, 'close', None)
                    if close:
                        close()

            def _upload_background(self, query, length, content_type):
                if content_type != "application/octet-stream":
                    raise ValueError("背景图片必须以文件上传")
                if not 0 < length <= BACKGROUND_MAX_UPLOAD:
                    self._send(413, {"error": "背景图片为空或超过 20 MB"})
                    return
                if not owner._background_upload.acquire(blocking=False):
                    self._send(503, {"error": "正在导入背景图片，请稍后重试"}, code=BudgetExceeded.code)
                    return
                try:
                    raw = self._read_body(length, json_body=False)
                    self._send(200, owner._background.upload(query.get("name", [""])[0], raw))
                finally:
                    owner._background_upload.release()

            def do_PUT(self):
                if urlsplit(self.path).path.startswith("/api/pet/"):
                    self.do_POST()
                else:
                    self._send(405, {"error": "此接口不支持 PUT"})

            def do_GET(self):
                self._command_event_scope = None
                if not self._validate_caller():
                    return
                path = unquote(urlsplit(self.path).path)
                current = owner._resources.current
                try:
                    asset_name = path.removeprefix('/api/stage-simulator/asset/')
                    if path.startswith('/api/stage-simulator/asset/snapshot/'):
                        ident, _, asset_name = asset_name.removeprefix('snapshot/').partition('/')
                        current = self._resource_snapshot({'snapshot': [ident]})
                    elif path.startswith('/api/stage-simulator/') or path in (
                            '/api/resources/roguelike-catalog', '/api/resources/shop-catalog', '/resources/sources.json'):
                        current = self._resource_snapshot(parse_qs(urlsplit(self.path).query))
                    if path == '/api/resources/versions':
                        self._send(200, owner._resources.status())
                        return
                    if path == '/resources/sources.json' and current:
                        source = current.file('resources/sources.json')
                        if source:
                            self._send_file(source)
                        else:
                            self._resource_missing('此快照未提供来源记录')
                        return
                    if path == '/api/resources/map-visuals':
                        snapshot = self._resource_snapshot(parse_qs(urlsplit(self.path).query))
                        visuals = snapshot.map_visuals if snapshot else None
                        self._send(200, {'snapshotId': snapshot.id if snapshot else None, 'visuals': visuals})
                        return
                    if path.startswith('/api/resources/asset/'):
                        ident, _, relative = path.removeprefix('/api/resources/asset/').partition('/')
                        snapshot = self._resource_snapshot({'snapshot': [ident]})
                        self._resource_file(snapshot, relative)
                        return
                    if path == '/resources/catalog.json':
                        query = parse_qs(urlsplit(self.path).query)
                        snapshot = self._resource_snapshot(query)
                        if snapshot and snapshot.catalog:
                            base = (entry for entry in owner._builtin.catalog['entries']
                                    if not managed_path('resources/' + entry['path']))
                            self._send(200, {'version': 1, 'entries': [*base, *snapshot.catalog['entries']]})
                            return
                        if 'snapshot' in query:
                            self._resource_missing('此快照未提供图像目录')
                            return
                    if path == '/api/resources/shop-catalog':
                        self._send(200, garrison_display_catalog(current))
                        return
                    if path == '/api/resources/enemy-preview':
                        enemy_id = parse_qs(urlsplit(self.path).query).get('id', [''])[0]
                        snapshot = self._resource_snapshot(parse_qs(urlsplit(self.path).query))
                        try:
                            detail = enemy_preview_details(enemy_id, snapshot.game_catalog if snapshot else None)
                        except BudgetExceeded:
                            raise
                        except RESOURCE_FORMAT_ERRORS as error:
                            raise DataError('DATA.RESOURCE_INVALID', '敌人图鉴目录无效') from error
                        intelligence = None
                        try:
                            pack = _snapshot_pack(snapshot, PACK_PATH, simulator_pack)
                            intelligence = pack.intelligence(enemy_id) if pack else None
                        except BudgetExceeded:
                            raise
                        except (StorageError, DataError, OSError, *RESOURCE_FORMAT_ERRORS) as error:
                            if detail is None:
                                raise
                            code = getattr(error, 'code', 'STORAGE.READ_FAILED' if isinstance(error, OSError)
                                           else 'DATA.RESOURCE_INVALID')
                            _LOG.warning('Tomimi 情报不可读', extra={'code': code,
                                                                  'evt': 'webui.resources.intelligence'},
                                         exc_info=request_trace(error))
                        if detail is None and intelligence is None:
                            self._resource_missing('此敌人没有可用的图鉴资料')
                        else:
                            self._send(200, {**(detail or {'id': enemy_id}), 'intelligence': intelligence}
                                       if intelligence is not None else detail)
                        return
                    if path in ('/api/deployment/stages', '/api/deployment/operators', '/api/deployment/stage'):
                        snapshot = self._resource_snapshot(parse_qs(urlsplit(self.path).query))
                        pack = _snapshot_pack(snapshot, DEPLOYMENT_PACK_PATH, deployment_pack)
                        if pack is None:
                            self._resource_missing('未安装离线部署资源包')
                        elif path == '/api/deployment/stage':
                            key = parse_qs(urlsplit(self.path).query).get('id', [''])[0]
                            stage = pack.stage(key) if key and len(key) <= 240 else None
                            if stage is None:
                                self._resource_missing('此关卡没有离线部署配置')
                            else:
                                self._send(200, {**stage, 'snapshotId': snapshot.id if snapshot else None})
                        elif path.endswith('/stages'):
                            self._send(200, {'version': 1, 'stages': list(pack.stages.values()),
                                             'snapshotId': snapshot.id if snapshot else None},
                                       cache_control='private, max-age=3600')
                        else:
                            self._send(200, pack.operators, cache_control='private, max-age=3600')
                        return
                    if path == '/api/stage-simulator/stages':
                        pack = _snapshot_pack(current, PACK_PATH, simulator_pack)
                        if pack is None:
                            self._resource_missing('未安装关卡播放资源包')
                        else:
                            check = (current.manifest['packs'].get('simulation', {}).get('stages', [])
                                     if current else [])
                            deployment = _snapshot_pack(current, DEPLOYMENT_PACK_PATH, deployment_pack)
                            official = _official_simulator_stages(current)
                            by_variant = {(row['file'], row['row']): row for row in check}
                            stages = []
                            for row in pack.manifest['stages']:
                                entry = by_variant.get((row['file'], row['row']), {})
                                stages.append({**simulator_stage_entry(row, deployment, official, pack.equivalent_choices),
                                               'compatibility': entry.get('compatibility', 'offline-reference'),
                                               'resVersion': entry.get('resVersion')})
                            self._send(200, {'revision': pack.manifest['revision'], 'stages': stages,
                                             'snapshotId': current.id if current else None})
                        return
                    if path == '/api/stage-simulator/tables':
                        pack = _snapshot_pack(current, PACK_PATH, simulator_pack)
                        if pack is None:
                            self._resource_missing('未安装关卡播放资源包')
                        else:
                            self._send(200, pack.runtime_tables_payload)
                        return
                    if path == '/api/stage-simulator/stage':
                        pack = _snapshot_pack(current, PACK_PATH, simulator_pack)
                        key = parse_qs(urlsplit(self.path).query).get('id', [''])[0]
                        stage = pack.stage(key) if pack and key else None
                        if stage is None:
                            self._resource_missing('此关卡没有播放配置')
                        else:
                            entry = pack.entry(key)
                            deployment = _snapshot_pack(current, DEPLOYMENT_PACK_PATH, deployment_pack)
                            official = _official_simulator_stages(current)
                            self._send(200, {**stage, 'selection': simulator_stage_entry(entry, deployment, official,
                                                                                       pack.equivalent_choices),
                                             'snapshotId': current.id if current else None})
                        return
                    if path.startswith('/api/stage-simulator/asset/'):
                        pack = _snapshot_pack(current, PACK_PATH, simulator_pack)
                        asset = pack.asset(asset_name) if pack else None
                        if asset is None:
                            self._resource_missing('播放素材不存在')
                        else:
                            self._send(200, *asset, passive=True)
                        return
                    if path == '/api/resources/roguelike-catalog':
                        topic = parse_qs(urlsplit(self.path).query).get('topic', [None])[0]
                        try:
                            catalog = roguelike_catalog(topic, resolve=current.game_file if current else None)
                        except FileNotFoundError:
                            self._resource_missing('所选资源版本缺少集成战略原文目录')
                            return
                        except BudgetExceeded:
                            raise
                        except RESOURCE_FORMAT_ERRORS as error:
                            raise DataError('DATA.RESOURCE_INVALID', '集成战略原文目录无效') from error
                        if catalog is None:
                            self._resource_missing('集成战略主题不存在')
                        else:
                            self._send(200, catalog)
                        return
                    if path in {"/api/background/state", "/api/background/image"}:
                        query = parse_qs(urlsplit(self.path).query)
                        if path.endswith("/image"):
                            self._background_image(query)
                        else:
                            self._send(200, owner._background.state(history=query.get("history") == ["1"]))
                        return
                    if path.startswith('/api/pet/'):
                        self._pet_request(path.removeprefix('/api/pet/'))
                        return
                    if path.startswith('/api/stream/'):
                        channel = path.rsplit('/', 1)[1]
                        stream = owner._streams.get(channel)
                        if stream is None:
                            self._send(404, {'error': '未知推送通道'})
                            return
                        client = parse_qs(urlsplit(self.path).query).get('client', [''])[0]
                        if not owner._stream_allowed(client):
                            self._send(409, {'error': '此页面处于待机状态'})
                            return
                        key = (channel, client)
                        with owner._stream_lock:
                            duplicate = bool(client) and key in owner._stream_clients
                            if not duplicate and client:
                                owner._stream_clients.add(key)
                        if duplicate:
                            self._send(409, {'error': '此页面已有实时连接'})
                            return
                        slots = owner._stream_slots[channel]
                        if not slots.acquire(blocking=False):
                            with owner._stream_lock:
                                owner._stream_clients.discard(key)
                            self._send(503, {'error': '本地实时连接数量已达上限'}, code=BudgetExceeded.code)
                            return
                        with owner._stream_lock:
                            owner._stream_counts[channel] += 1
                        try:
                            self.send_response(200)
                            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
                            self.send_header('Cache-Control', 'no-store')
                            self.send_header('X-Content-Type-Options', 'nosniff')
                            self.send_header('Connection', 'close')
                            self.end_headers()
                            cursor = {}
                            budget = owner._clock_transport if channel == 'clock' else owner._transport.budget
                            while not stream.closed and owner._stream_allowed(client):
                                with stream.reserved_after(cursor, budget) as packets:
                                    if stream.closed or not owner._stream_allowed(client):
                                        break
                                    if not packets:
                                        self.wfile.write(b': heartbeat\n\n')
                                    for sequence, topic, packet in packets:
                                        self.wfile.write(b'data: ')
                                        self.wfile.write(packet)
                                        self.wfile.write(b'\n\n')
                                        cursor[topic] = sequence
                                        del packet
                                    self.wfile.flush()
                        except BudgetExceeded:
                            self.close_connection = True
                        except (OSError, TimeoutError):
                            pass  # Ordinary tab close / slow socket timeout.
                        finally:
                            with owner._stream_lock:
                                owner._stream_counts[channel] -= 1
                                owner._stream_clients.discard(key)
                            slots.release()
                        return
                    elif path == "/api/state":
                        self._send(200, owner._state())
                    elif path == "/api/health":
                        self._send(200, owner._health())
                    elif path == '/api/storage/status':
                        self._send(200, storage_status(owner._resources, owner._report_store))
                    elif path.startswith(('/api/garrison/operations/', '/api/garrison/shop-identities/',
                                          '/api/garrison/export/')) and owner._report_store is not None:
                        self._garrison_query(path, parse_qs(urlsplit(self.path).query))
                    elif path == "/api/operations/metrics" and owner._operations is not None:
                        self._send(200, owner._operations())
                    elif path == "/api/policy":
                        self._send(200, owner._policy())
                    elif path == "/api/ui/column-order":
                        self._send(200, owner._preferences.read())
                    elif path == "/api/ui/workbench-toggles":
                        self._send(200, owner._preferences.toggles())
                    elif path.startswith('/api/garrison/shop-history/') and owner._report_store is not None:
                        session = path.removeprefix('/api/garrison/shop-history/')
                        query = parse_qs(urlsplit(self.path).query)
                        try:
                            offset = int(query.get('offset', ['0'])[0])
                            limit = int(query.get('limit', ['25'])[0])
                            number = int(query['round'][0]) if 'round' in query else None
                            if offset < 0 or not 1 <= limit <= 200 or number is not None and not 1 <= number <= 99:
                                raise ValueError
                            page = owner._report_store.shop_page(session, offset, limit, number, query.get('version', [None])[0])
                        except ArchiveVersionChanged as error:
                            self._send(409, {"error": str(error)})
                        except ShopHistoryUnavailable as error:
                            self._send(422, {'error': str(error)}, code='STORAGE.READ_FAILED', exc=error)
                        except BudgetExceeded:
                            raise
                        except ValueError:
                            self._send(400, {'error': '无效的商店记录查询'})
                        else:
                            if page is None:
                                self._send(404, {'error': '对局记录不存在'})
                            else:
                                self._send(200, page)
                    elif path == '/api/garrison/reports' and owner._report_store is not None:
                        self._send(200, {'reports': owner._report_store.recent()})
                    elif path.startswith('/api/garrison/reports/') and owner._report_store is not None:
                        try:
                            report = owner._report_store.read(path.removeprefix('/api/garrison/reports/'), include_shop=False, strict=True)
                        except BudgetExceeded:
                            raise
                        except ValueError:
                            self._send(400, {'error': '无效的战报标识'})
                            return
                        if report is None:
                            self._send(404, {'error': '战报不存在或无效'})
                        else:
                            self._send(200, report)
                    elif path == '/api/logs/download' and owner._download is not None:
                        job_id = parse_qs(urlsplit(self.path).query).get('id', [''])[0]
                        try:
                            file = owner._download(job_id)
                        except ValueError as error:
                            self._send(404, {'error': str(error)})
                            return
                        mime = 'application/zip' if file.suffix == '.zip' else 'text/plain; charset=utf-8'
                        self._send_file(file, mime, attachment=file.name)
                    elif path in ("/api/docs/guide", "/api/docs/api", "/api/docs/announcements"):
                        self._send(200, {"markdown": owner._docs(path.rsplit("/", 1)[1])})
                    elif path.startswith("/api/"):
                        self._send(404, {"error": "未知接口"})
                    else:
                        parts = Path(path.lstrip("/")).parts
                        if "\\" in path or any(p.startswith(".") for p in parts):
                            self._send(404, {"error": "资源不存在"})
                            return
                        legacy = owner._builtin.legacy_path(path) if path.startswith(
                            ('/assets/', '/map/assets/', '/garrison/assets/', '/garrison/analytics/')) else None
                        logical = ('resources/' + legacy.relative_to(owner._builtin.root.resolve()).as_posix()
                                   if legacy is not None else path.lstrip('/'))
                        if logical.startswith('resources/images/') and managed_path(logical):
                            current = self._resource_snapshot(parse_qs(urlsplit(self.path).query))
                            if current:
                                file = current.file(logical)
                                if file is None:
                                    self._resource_missing('此快照缺少图片资源')
                                else:
                                    mime = mimetypes.guess_type(logical)[0] or 'application/octet-stream'
                                    self._send_file(file, mime, passive=True)
                                return
                        if legacy is not None:
                            root = owner._builtin.root.resolve()
                            relative = legacy.relative_to(root).as_posix()
                        elif path.startswith('/resources/'):
                            root = owner._builtin.root.resolve()
                            relative = path.removeprefix('/resources/')
                        elif path.startswith('/plugins/breeze/resources/'):
                            root = owner._plugin_assets
                            relative = path.removeprefix('/plugins/breeze/resources/')
                        elif path.startswith('/plugins/breeze/') and not (owner._assets / path.lstrip('/')).is_file():
                            root = owner._plugin_source.resolve()
                            relative = path.removeprefix('/plugins/breeze/')
                        else:
                            root = owner._assets
                            relative = path.lstrip("/")
                        file = (root / (relative or "index.html")).resolve()
                        if file.is_dir():
                            file = (file / 'index.html').resolve()
                        private_packs = {(owner._builtin.root / item).resolve() for item in
                                         (PACK_PATH, DEPLOYMENT_PACK_PATH)}
                        if file in private_packs or not file.is_relative_to(root) or not file.is_file():
                            self._send(404, {"error": "资源不存在"})
                            return
                        mime = mimetypes.guess_type(str(file))[0] or "application/octet-stream"
                        if file.suffix in (".mjs", ".js"):
                            mime = "text/javascript"
                        self._send_file(file, mime + "; charset=utf-8")
                except ResourceSnapshotUnavailable as error:
                    self._resource_missing(str(error))
                except Exception as error:
                    self._exception(error)

            def _workspace_request(self, kind, length):
                if kind not in _WORKSPACE_KINDS:
                    self._send(404, {'error': '未知工作区类型'})
                    return
                if not 0 < length <= _WORKSPACE_LIMIT:
                    self._send(413, {'error': '工作区数据超过请求大小限制'})
                    return
                body = json.loads(self._read_body(length).decode('utf-8'), parse_constant=self._invalid_json_number)
                if not isinstance(body, dict):
                    raise ValueError('请求内容必须为对象')
                run_scope = None
                revalidate_run = None
                try:
                    if kind == 'roguelike':
                        if owner._workspace_sources is None:
                            raise WorkspaceConflict('当前肉鸽探索不可用')
                        def verify_run():
                            return resolve_workspace_run(body, *owner._workspace_sources())
                        run_scope = verify_run()
                        revalidate_run = verify_run
                    with owner._resources.workspace_guard():
                        result = owner._workspaces.handle(
                            kind, body, run_scope=run_scope, revalidate_run=revalidate_run,
                            retain_resource=self._retain_workspace_resource)
                except WorkspaceConflict as error:
                    self._send(409, {'error': str(error)}, code='UI.REQUEST_REJECTED')
                    return
                self._send(200, result)

            def _retain_workspace_resource(self, snapshot_id):
                try:
                    owner._resources.retain(snapshot_id)
                except FileNotFoundError as error:
                    raise DataError('DATA.RESOURCE_MISSING', '布置引用的资源快照不可用') from error
                except ResourceVersionIncompatible as error:
                    raise DataError('DATA.RESOURCE_INCOMPATIBLE', '布置引用的资源快照版本不兼容') from error
                except BudgetExceeded:
                    raise
                except RESOURCE_FORMAT_ERRORS as error:
                    raise DataError('DATA.RESOURCE_INVALID', '布置引用的资源快照校验失败') from error

            @staticmethod
            def _invalid_json_number(_value):
                raise ValueError('JSON 数字无效')

            def do_POST(self):
                self._command_event_scope = None
                if not self._validate_caller():
                    return
                try:
                    if self.headers.get("Transfer-Encoding"):
                        raise ValueError("不支持分块请求")
                    content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip()
                    length = int(self.headers.get("Content-Length", "0"))
                    target = urlsplit(self.path)
                    path = target.path
                    if path == "/api/diagnostics/event" and not 0 < length <= 2048:
                        self._send(413, {"error": "诊断事件长度无效"})
                        return
                    if path == "/api/background/upload":
                        self._upload_background(parse_qs(target.query), length, content_type)
                        return
                    if path == '/api/resources/install':
                        self._install_resources(length, content_type)
                        return
                    if content_type != "application/json":
                        raise ValueError("请求必须使用 application/json")
                    if path.startswith('/api/workspaces/'):
                        self._workspace_request(path.removeprefix('/api/workspaces/'), length)
                        return
                    if path.startswith("/api/pet/"):
                        route = path.removeprefix("/api/pet/")
                        limit = PET_BODY_LIMITS.get(route)
                        if limit is None:
                            self._send(404, {"ok": False, "error": "未知桌宠写入接口"})
                            return
                        if not 0 < length <= limit:
                            self._send(413, {"ok": False, "error": "请求超过此资源的大小限制"})
                            return
                        large = length > 1024 * 1024
                        if large and not owner._pet_uploads.acquire(blocking=False):
                            self._send(503, {"ok": False, "error": "桌宠资源正在写入，请重试"}, code=BudgetExceeded.code)
                            return
                        try:
                            raw = self._read_body(length)
                            body = json.loads(raw, parse_constant=self._invalid_json_number)
                            if not isinstance(body, dict):
                                raise ValueError("请求内容必须为对象")
                            self._pet_request(route, body)
                        finally:
                            if large:
                                owner._pet_uploads.release()
                        return
                    if not 0 < length <= 262144:
                        self._send(413, {"error": "请求长度必须介于 1 和 262144 字节"})
                        return
                    body = json.loads(self._read_body(length).decode("utf-8"), parse_constant=self._invalid_json_number)
                    if not isinstance(body, dict):
                        raise ValueError("请求内容必须为对象")
                    if path == "/api/diagnostics/event":
                        record_client_event(body)
                        self._send(200, {"ok": True})
                    elif path == '/api/storage/maintain':
                        if body:
                            raise ValueError('安全回收不接受自定义路径')
                        result = owner._resources.maintain()
                        self._send(200, {**result, 'reclaimedBytes': result['freed']})
                    elif path == '/api/resources/remove':
                        if set(body) != {'id'} or not isinstance(body['id'], str):
                            raise ValueError('需要指定唯一资源版本')
                        self._send(200, owner._resources.remove(body['id']))
                    elif path in ('/api/resources/activate', '/api/resources/retain'):
                        if not isinstance(body.get('id'), str):
                            raise ValueError('需要指定资源快照')
                        try:
                            if path.endswith('/retain'):
                                owner._resources.retain(body['id'])
                            else:
                                owner._resources.stage(body['id'])
                        except FileNotFoundError:
                            self._resource_missing('资源快照尚未安装')
                            return
                        except BudgetExceeded:
                            raise
                        except RESOURCE_FORMAT_ERRORS as error:
                            self._exception(error, write=True)
                            return
                        self._send(200, {'ok': True} if path.endswith('/retain') else owner._resources.status())
                    elif path == "/api/garrison/open-report-directory" and owner._report_store is not None:
                        root = owner._report_store.root
                        root.mkdir(parents=True, exist_ok=True)
                        if os.name == 'nt':
                            os.startfile(str(root))
                        else:
                            import subprocess
                            subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(root)])
                        self._send(200, {"ok": True})
                    elif path == "/api/background/settings":
                        try:
                            self._send(200, owner._background.update(body))
                        except LookupError as error:
                            self._send(404, {"error": str(error)})
                    elif path == "/api/policy":
                        fields = body.get("fields")
                        generation = body.get("generation")
                        if not isinstance(fields, dict) or type(generation) is not int:
                            raise ValueError("策略需要 fields 对象和 generation 整数")
                        with owner._commit_lock:
                            if generation != owner._policy().get("generation"):
                                self._send(409, {"error": "策略已更新，请刷新后重试", "policy": owner._policy()})
                                return
                            self._send(200, owner._commit(fields, generation))
                    elif path == "/api/command":
                        action, params = body.get("action"), body.get("params", {})
                        if not isinstance(action, str) or not 0 < len(action) <= 64 or not isinstance(params, dict):
                            raise ValueError("命令需要 action 字符串和 params 对象")
                        self._command_event_scope = command_scope(action, params)
                        self._send(200, owner._command(action, params))
                    elif path == "/api/ui/column-order":
                        if "order" not in body:
                            raise ValueError("排序配置需要 order 字段；恢复默认请传 null")
                        self._send(200, owner._preferences.update(body.get("table"), body["order"]))
                    elif path == "/api/ui/workbench-toggles":
                        if (set(body) != {"values", "onlyMissing"} or type(body["onlyMissing"]) is not bool
                                or not isinstance(body["values"], dict)):
                            raise ValueError("工作台开关请求无效")
                        self._send(200, owner._preferences.toggles(body["values"], only_missing=body["onlyMissing"]))
                    else:
                        self._send(404, {"error": "未知接口"})
                except BudgetExceeded as error:
                    self._exception(error, write=True)
                except ResourceVersionInUse as error:
                    self._exception(error, write=True)
                except (ValueError, UnicodeDecodeError, RecursionError) as error:
                    self._send(400, {"error": str(error)})
                except Exception as error:
                    self._exception(error, write=True)

        self._server = _BoundedServer(("127.0.0.1", self._port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, name="timeline-webui", daemon=True)
        self._thread.start()
        return self.url

    def stop(self):
        with self._lifecycle_lock:
            server = self._server
            if server:
                server.begin_shutdown()
            for stream in self._streams.values():
                stream.close()
            if server:
                server.shutdown()
                # ThreadingMixIn joins every accepted worker before returning.
                server.server_close()
                self._thread.join()
                self._server = None
                self._thread = None
