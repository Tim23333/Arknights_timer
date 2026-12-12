"""A tool-session authorization for the selected Windows PC game image."""

from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import json
import logging
import os
from pathlib import PureWindowsPath
import secrets
from threading import Event, RLock

from core.pc.pc_memory import _image_path, query_process_image

from .host_access import (READ_ACCESS, _PC_IMAGE, _PipeServer, _identity, _kernel, _launch_helper,
                          _read_signed, _same_identity, _send_signed, _signature,
                          close_handle, duplicate_handle)


class PcAuthorizationDisconnected(OSError):
    """The previously granted helper session can no longer supply a handle."""


def _image_scope(value):
    path = PureWindowsPath(value)
    if not path.is_absolute() or path.name.casefold() != _PC_IMAGE.casefold():
        raise ValueError('PC 授权只适用于已选定的 Arknights.exe')
    return path


def _connect(target, cancel):
    parent = _identity(os.getpid())
    key = secrets.token_bytes(32)
    server = _PipeServer()
    connection = None
    try:
        _launch_helper(server.address, key, parent, target)
        if cancel.is_set():
            raise TimeoutError('PC 授权已取消')
        connection = server.accept(cancel, timeout=30)
        nonce = secrets.token_hex(32)
        connection.send_bytes(json.dumps({'challenge': nonce, 'signature': _signature(key, 'server', nonce)}).encode('utf-8'))
        ready = _read_signed(connection, key, nonce, cancel)
        if ready != {'scope': 'pc-session', 'image': target['image']}:
            raise ValueError('PC 只读授权范围与目标不符')
        session = connection, key
        connection = None
        return session
    finally:
        if connection is not None:
            connection.close()
        server.close()


class PcReadAuthorization:
    def __init__(self):
        self._lock = RLock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='pc-read-access')
        self._cancel = Event()
        self._future = None
        self._session = None
        self._sequence = 0
        self._scope = None
        self._state = 'idle'
        self._failure_reason = None

    def status(self):
        with self._lock:
            return self._state

    def failure_reason(self):
        with self._lock:
            return self._failure_reason

    def matches(self, image):
        with self._lock:
            return self._scope is None or PureWindowsPath(image) == self._scope

    def reset_failed_grant(self) -> None:
        """Retire an unusable grant on the memory worker after an explicit user retry."""
        with self._lock:
            if self._state == 'pending' or self._cancel.is_set():
                return
            if self._session is not None:
                self._session[0].close()
            self._session = self._scope = self._failure_reason = None
            self._state = 'idle'

    def authorize(self, target, image):
        scope = _image_scope(image)
        if target['name'].casefold() != _PC_IMAGE.casefold() or not _same_identity(target):
            raise ValueError('PC 客户端进程身份在授权前变化')
        with self._lock:
            if self._cancel.is_set() or self._state in ('pending', 'granted'):
                return
            self._state = 'pending'
            self._failure_reason = None
            try:
                self._future = self._pool.submit(self._start, {**target, 'scope': 'pc-session', 'image': str(scope)}, scope)
            except RuntimeError:
                self._authorization_failed('authorization_ipc_failed')
                logging.getLogger(__name__).exception('PC 授权任务启动失败', extra={
                    'evt': 'runtime.pc.authorization', 'code': 'CAPTURE.PC_AUTH_IPC_FAILED'})

    def _start(self, target, scope):
        try:
            session = _connect(target, self._cancel)
        except TimeoutError:
            self._authorization_failed('authorization_timeout')
            return
        except OSError as error:
            reason = 'authorization_cancelled' if getattr(error, 'winerror', None) == 1223 else 'authorization_ipc_failed'
            self._authorization_failed(reason)
            return
        except (ValueError, EOFError):
            self._authorization_failed('authorization_ipc_failed')
            return
        except Exception:
            self._authorization_failed('authorization_ipc_failed')
            logging.getLogger(__name__).exception('PC 授权任务异常结束', extra={
                'evt': 'runtime.pc.authorization', 'code': 'CAPTURE.PC_AUTH_IPC_FAILED'})
            return
        with self._lock:
            if self._cancel.is_set():
                session[0].close()
                return
            self._session, self._scope = session, scope
            self._sequence = 0
            self._state = 'granted'

    def _authorization_failed(self, reason):
        with self._lock:
            if not self._cancel.is_set():
                self._state = 'error'
                self._failure_reason = reason

    def open_process(self, target, image):
        """Called by the one PC capture worker. Return a caller-owned handle."""
        with self._lock:
            if self._session is None or not self.matches(image):
                return None
            session = self._session
            self._sequence += 1
            sequence = self._sequence
        connection, key = session
        purpose = f'pc-read-{sequence}'
        request = {'target': target, 'sequence': sequence}
        owned = None
        try:
            _send_signed(connection, key, purpose, request)
            reply = _read_signed(connection, key, purpose + '-reply', self._cancel)
            if reply.get('target') != target or reply.get('sequence') != sequence:
                raise ValueError('PC 只读句柄与请求不符')
            loan = reply.get('handle')
            if loan is None:
                return None
            if not isinstance(loan, int) or isinstance(loan, bool) or loan <= 0:
                raise ValueError('PC 只读句柄无效')
            if _same_identity(target):
                owned = duplicate_handle(loan)
            _send_signed(connection, key, purpose + '-received', request)
            if self._cancel.is_set():
                return None
            result, owned = owned, None
            return result
        except (EOFError, OSError, ValueError) as error:
            with self._lock:
                if self._session is session:
                    self._session = None
                    self._authorization_failed('authorization_timeout' if isinstance(error, TimeoutError)
                                               else 'authorization_ipc_failed')
                    connection.close()
            raise PcAuthorizationDisconnected('PC 只读授权连接已断开') from error
        finally:
            if owned is not None:
                close_handle(owned)

    def close(self):
        with self._lock:
            if not self._cancel.is_set():
                self._cancel.set()
                self._state = 'idle'
                self._failure_reason = None
                if self._session is not None:
                    self._session[0].close()
                    self._session = None
                self._pool.shutdown(wait=False, cancel_futures=True)
            return self._future is None or self._future.done()


def _checked_target(target, scope):
    if not isinstance(target, dict) or set(target) != {'pid', 'created', 'name'}:
        return False
    pid, created, name = target['pid'], target['created'], target['name']
    return (type(pid) is int and 0 < pid < 2**32 and type(created) in (int, float)
            and isinstance(name, str) and name.casefold() == _PC_IMAGE.casefold()
            and _same_identity(target) and query_process_image(pid) == scope)


def _grant(connection, key, purpose, request, parent_handle, scope, cancel):
    target = request['target']
    reply = {**request, 'handle': None}
    target_handle = loan = None
    try:
        try:
            if _checked_target(target, scope):
                target_handle = _kernel().OpenProcess(READ_ACCESS, False, target['pid'])
                if target_handle and _image_path(target_handle) == scope and _same_identity(target):
                    loan = duplicate_handle(target_handle, target_process=parent_handle)
                    reply['handle'] = loan
        except OSError:
            pass
        _send_signed(connection, key, purpose + '-reply', reply)
        if loan is not None and _read_signed(connection, key, purpose + '-received', cancel) != request:
            raise ValueError('PC 只读句柄确认不匹配')
    finally:
        try:
            if loan is not None:
                close_handle(duplicate_handle(loan, source_process=parent_handle, close_source=True))
        finally:
            if target_handle:
                close_handle(target_handle)


def helper_session(connection, key, nonce, parent, initial):
    """Serve only this parent and image. Every exchange lends a read/query handle."""
    scope = _image_scope(initial['image'])
    target = {key: initial[key] for key in ('pid', 'created', 'name')}
    server_pid = wintypes.ULONG()
    dll = _kernel()
    if (not dll.GetNamedPipeServerProcessId(connection.fileno(), ctypes.byref(server_pid))
            or server_pid.value != parent['pid'] or not _same_identity(parent)
            or not _checked_target(target, scope)):
        raise ValueError('PC 只读授权的宿主或目标身份已变化')
    parent_handle = dll.OpenProcess(0x0040, False, parent['pid'])  # PROCESS_DUP_HANDLE
    if not parent_handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        _send_signed(connection, key, nonce, {'scope': 'pc-session', 'image': initial['image']})
        sequence = 0
        cancel = Event()
        while _same_identity(parent):
            if not connection.poll(1):
                continue
            sequence += 1
            purpose = f'pc-read-{sequence}'
            request = _read_signed(connection, key, purpose, cancel)
            if set(request) != {'target', 'sequence'} or request['sequence'] != sequence:
                raise ValueError('PC 只读请求顺序无效')
            _grant(connection, key, purpose, request, parent_handle, scope, cancel)
    except (EOFError, BrokenPipeError):
        pass
    finally:
        close_handle(parent_handle)
