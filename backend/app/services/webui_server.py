"""Loopback Web UI transport; all game and Qt work belongs to injected callbacks.

HTTP workers consume frozen state and submit commands through the application's
main-thread dispatcher. They never read memory or touch widgets directly.
"""

import json
import logging
import mimetypes
import os
import sqlite3
from ..errors import TimelineError, spec_for
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit, parse_qs

from .webui_preferences import WebUiPreferences

_LOG = logging.getLogger(__name__)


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
    daemon_threads = True
    allow_reuse_address = True
    # The inherited TCP backlog can be only five pending connections. A cold ESM
    # import graph can overflow that queue while this accept thread is briefly
    # descheduled, failing before an HTTP handler can return any response.
    # This is pending admission capacity, NOT more active workers: keep the
    # separate 16-worker semaphore and per-stream limits below unchanged.
    request_queue_size = 64

    def __init__(self, address, handler):
        self._slots = threading.BoundedSemaphore(16)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        # Slow/malformed local callers must not create unlimited HTTP threads.
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class WebUiServer:
    """Serve bundled assets and validated JSON API on an ephemeral loopback port.

    ``policy_commit(fields, expected_generation)`` must validate and persist one
    atomic transaction. ``command(action, params)`` must dispatch to the main
    thread and return a real result, or raise when it cannot complete.
    """

    def __init__(self, state_provider, policy_provider, policy_commit, command,
                 docs, asset_dir=None, port=0, download=None, streams=None, preferences=None,
                 stream_allowed=None):
        self._state = state_provider
        self._policy = policy_provider
        self._commit = policy_commit
        self._command = command
        self._docs = docs
        self._download = download
        self._preferences = preferences if preferences is not None else WebUiPreferences()
        self._assets = Path(asset_dir or Path(__file__).resolve().parents[3] / "webui").resolve()
        self._port = port
        self._server = None
        self._thread = None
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
        if self._server:
            return self.url
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(5)

            def log_message(self, format, *args):
                _LOG.debug("Web UI: " + format, *args)

            def _send(self, status, data, content_type="application/json; charset=utf-8", *, cache_control="no-store",
                      code=None, exc=None):
                if status >= 400 and isinstance(data, dict):
                    code = code or ("UI.REQUEST_FAILED" if status == 503 else "UI.REQUEST_REJECTED")
                    data = {**data, "code": code}
                    parts = self.path.partition("?")[0].split("/")
                    group = parts[2] if len(parts) > 2 and parts[1] == "api" else "asset"
                    if group not in {"asset", "pet", "background", "stream", "state", "health", "policy",
                                     "ui", "garrison", "logs", "docs", "diagnostics", "command"}:
                        group = "other"
                    method = self.command.lower() if self.command in {"GET", "POST", "PUT", "HEAD"} else "other"
                    event = f"webui.{group}.{method}"
                    # A standby tab deliberately loses its stream. Returning its
                    # conflict status is sufficient and avoids a false alarm.
                    stream_conflict = status == 409 and self.path.startswith("/api/stream/")
                    if not stream_conflict:
                        spec = spec_for(code)
                        level = logging.ERROR if exc and spec.severity == "error" else logging.WARNING
                        _LOG.log(level, spec.label, extra={"code": code, "evt": event, "http_status": status},
                                 exc_info=request_trace(exc) if level == logging.ERROR else None)
                if not isinstance(data, bytes):
                    try:
                        data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
                    except (ValueError, TypeError, RecursionError) as exc:
                        raise TypeError("后端响应无法编码") from exc
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", cache_control)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self' ws://127.0.0.1:* ws://localhost:*; img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
                try:
                    self.end_headers()
                    if self.command != "HEAD":
                        self.wfile.write(data)
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError):
                    # A reload or closed window can retire this HTTP request after
                    # the command has finished. Only the response write was lost.
                    self.close_connection = True

            def _exception(self, exc, *, write=False):
                if isinstance(exc, TimelineError):
                    status = 503 if exc.retryable else 400
                    if exc.code == "UI.COMMAND_OUTCOME_UNKNOWN":
                        status = 504
                    elif exc.spec.domain == "storage":
                        status = 500
                    self._send(status, {"error": exc.message}, code=exc.code, exc=exc)
                elif isinstance(exc, TimeoutError):
                    self._send(503, {"error": "本地服务响应超时，请稍后重试"}, code="UI.REQUEST_FAILED", exc=exc)
                elif isinstance(exc, sqlite3.DatabaseError):
                    primary_code = (getattr(exc, "sqlite_errorcode", 0) or 0) & 0xff
                    corrupt = primary_code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}
                    code = "STORAGE.WRITE_FAILED" if write and not corrupt else "STORAGE.READ_FAILED"
                    self._send(500, {"error": spec_for(code).label}, code=code, exc=exc)
                elif isinstance(exc, OSError):
                    route = self.path.partition("?")[0]
                    if route.startswith(("/api/garrison/", "/api/logs/", "/api/pet/", "/api/background/",
                                         "/api/docs/", "/api/ui/")) or route == "/api/policy" or not route.startswith("/api/"):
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

            def do_GET(self):
                if not self._validate_caller():
                    return
                path = unquote(urlsplit(self.path).path)
                try:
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
                            self._send(503, {'error': '本地实时连接数量已达上限'})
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
                            while not stream.closed and owner._stream_allowed(client):
                                packets = stream.read_after(cursor)
                                if not owner._stream_allowed(client):
                                    break
                                # Heartbeats detect abandoned sockets and keep
                                # reconnects alive; writes have a 5s timeout.
                                if not packets:
                                    self.wfile.write(b': heartbeat\n\n')
                                for sequence, topic, packet in packets:
                                    self.wfile.write(b'data: ' + packet + b'\n\n')
                                    cursor[topic] = sequence
                                self.wfile.flush()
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
                    elif path == "/api/policy":
                        self._send(200, owner._policy())
                    elif path == "/api/ui/column-order":
                        self._send(200, owner._preferences.read())
                    elif path == '/api/logs/download' and owner._download is not None:
                        job_id = parse_qs(urlsplit(self.path).query).get('id', [''])[0]
                        try:
                            file = owner._download(job_id)
                        except ValueError as error:
                            self._send(404, {'error': str(error)})
                            return
                        # Stream session artifacts so a large test log/ZIP is
                        # neither copied into a Qt snapshot nor base64-encoded.
                        with file.open('rb') as source:
                            self.send_response(200)
                            self.send_header('Content-Type', 'application/zip' if file.suffix == '.zip' else 'text/plain; charset=utf-8')
                            self.send_header('Content-Disposition', f'attachment; filename="{file.name}"')
                            self.send_header('Content-Length', str(os.fstat(source.fileno()).st_size))
                            self.send_header('Cache-Control', 'no-store')
                            self.send_header('X-Content-Type-Options', 'nosniff')
                            self.end_headers()
                            while chunk := source.read(65536):
                                self.wfile.write(chunk)
                    elif path in ("/api/docs/guide", "/api/docs/api"):
                        self._send(200, {"markdown": owner._docs(path.rsplit("/", 1)[1])})
                    elif path.startswith("/api/"):
                        self._send(404, {"error": "未知接口"})
                    else:
                        parts = Path(path.lstrip("/")).parts
                        if "\\" in path or any(p.startswith(".") for p in parts):
                            self._send(404, {"error": "资源不存在"})
                            return
                        file = (owner._assets / (path.lstrip("/") or "index.html")).resolve()
                        if not file.is_relative_to(owner._assets) or not file.is_file():
                            self._send(404, {"error": "资源不存在"})
                            return
                        mime = mimetypes.guess_type(str(file))[0] or "application/octet-stream"
                        if file.suffix in (".mjs", ".js"):
                            mime = "text/javascript"
                        self._send(200, file.read_bytes(), mime + "; charset=utf-8")
                except Exception as error:
                    self._exception(error)

            def do_POST(self):
                if not self._validate_caller():
                    return
                try:
                    if self.headers.get("Transfer-Encoding"):
                        raise ValueError("不支持分块请求")
                    if self.headers.get("Content-Type", "").split(";", 1)[0].strip() != "application/json":
                        raise ValueError("请求必须使用 application/json")
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 262144:
                        self._send(413, {"error": "请求长度必须介于 1 和 262144 字节"})
                        return
                    body = json.loads(self.rfile.read(length).decode("utf-8"), parse_constant=lambda _: (_ for _ in ()).throw(ValueError("JSON 数字无效")))
                    if not isinstance(body, dict):
                        raise ValueError("请求内容必须为对象")
                    path = urlsplit(self.path).path
                    if path == "/api/policy":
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
                        self._send(200, owner._command(action, params))
                    elif path == "/api/ui/column-order":
                        if "order" not in body:
                            raise ValueError("排序配置需要 order 字段；恢复默认请传 null")
                        self._send(200, owner._preferences.update(body.get("table"), body["order"]))
                    else:
                        self._send(404, {"error": "未知接口"})
                except (ValueError, UnicodeDecodeError, RecursionError) as error:
                    self._send(400, {"error": str(error)})
                except Exception as error:
                    self._exception(error, write=True)

        self._server = _BoundedServer(("127.0.0.1", self._port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, name="timeline-webui", daemon=True)
        self._thread.start()
        return self.url

    def stop(self):
        for stream in self._streams.values():
            stream.close()
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=2)
            self._server = None
            self._thread = None
