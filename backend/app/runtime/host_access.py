"""Explicit Windows elevation for read-only process-handle grants."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path, PureWindowsPath
import secrets
import subprocess
import sys
import threading
import time
from functools import lru_cache

import psutil
import pymem


_LOG = logging.getLogger(__name__)
READ_ACCESS = 0x0010 | 0x0400  # PROCESS_VM_READ | PROCESS_QUERY_INFORMATION
_PC_IMAGE = 'Arknights.exe'


@lru_cache(maxsize=1)
def _kernel():
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    dll.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    dll.OpenProcess.restype = wintypes.HANDLE
    dll.GetCurrentProcess.restype = wintypes.HANDLE
    dll.DuplicateHandle.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    dll.CloseHandle.argtypes = [wintypes.HANDLE]
    dll.GetNamedPipeServerProcessId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    dll.GetNamedPipeServerProcessId.restype = wintypes.BOOL
    return dll


def close_handle(handle):
    if handle and not _kernel().CloseHandle(handle):
        raise ctypes.WinError(ctypes.get_last_error())


def duplicate_handle(
    handle, *, source_process=None, target_process=None, close_source=False
):
    dll = _kernel()
    copied = wintypes.HANDLE()
    current = dll.GetCurrentProcess()
    if not dll.DuplicateHandle(
        source_process or current,
        handle,
        target_process or current,
        ctypes.byref(copied),
        0,
        False,
        2 | int(close_source),
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return copied.value


def _identity(pid):
    process = psutil.Process(pid)
    return {"pid": pid, "created": process.create_time(), "name": process.name()}


def _same_identity(target):
    try:
        return _identity(target["pid"]) == target
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def _signature(key, purpose, value):
    payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(key, purpose.encode("ascii") + payload, hashlib.sha256).hexdigest()


def _receive(connection, cancel, timeout=15):
    deadline = time.monotonic() + timeout
    while not cancel.is_set() and time.monotonic() < deadline:
        if connection.poll(0.1):
            return json.loads(connection.recv_bytes(16384))
    raise TimeoutError("授权通道已取消或超时")


def _send_signed(connection, key, purpose, payload):
    envelope = {'payload': payload, 'signature': _signature(key, purpose, payload)}
    connection.send_bytes(json.dumps(envelope).encode('utf-8'))


def _read_signed(connection, key, purpose, cancel):
    envelope = _receive(connection, cancel)
    if not isinstance(envelope, dict):
        raise ValueError('PC 只读授权响应无效')
    payload = envelope.get('payload')
    signature = envelope.get('signature')
    if not isinstance(payload, dict) or not isinstance(signature, str) or not hmac.compare_digest(
            signature, _signature(key, purpose, payload)):
        raise ValueError('PC 只读授权通道校验失败')
    return payload


class _PipeServer:
    """Cancellable AF_PIPE accept with overlapped Win32 IO and no pickle data."""

    def __init__(self):
        import _winapi

        self.address = r"\\.\pipe\breeze-read-" + secrets.token_hex(24)
        self.handle = _winapi.CreateNamedPipe(
            self.address,
            _winapi.PIPE_ACCESS_DUPLEX
            | _winapi.FILE_FLAG_OVERLAPPED
            | _winapi.FILE_FLAG_FIRST_PIPE_INSTANCE,
            _winapi.PIPE_TYPE_MESSAGE
            | _winapi.PIPE_READMODE_MESSAGE
            | _winapi.PIPE_WAIT,
            1,
            16384,
            16384,
            0,
            _winapi.NULL,
        )

    def accept(self, cancel, timeout=None):
        import _winapi
        from multiprocessing.connection import PipeConnection

        deadline = time.monotonic() + timeout if timeout is not None else None
        operation = _winapi.ConnectNamedPipe(self.handle, overlapped=True)
        try:
            while (
                _winapi.WaitForMultipleObjects([operation.event], False, 100)
                == _winapi.WAIT_TIMEOUT
            ):
                if cancel.is_set():
                    raise TimeoutError("授权已取消")
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("授权助手连接超时")
            _, error = operation.GetOverlappedResult(True)
            if error:
                raise OSError(error, "授权通道连接失败")
            connection = PipeConnection(self.handle)
            self.handle = None
            return connection
        finally:
            operation.cancel()

    def close(self):
        if self.handle is not None:
            close_handle(self.handle)
            self.handle = None


def _launch_helper(address, key, parent, target):
    arguments = [
        "--host-access-helper",
        address,
        key.hex(),
        json.dumps(parent, separators=(",", ":")),
        json.dumps(target, separators=(",", ":")),
    ]
    executable = Path(sys.executable)
    if not getattr(sys, "frozen", False):
        pythonw = executable.with_name("pythonw.exe")
        executable = pythonw if pythonw.is_file() else executable
        arguments.insert(0, str(Path(__file__).resolve().parents[2] / "run.py"))

    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    info = ShellExecuteInfo()
    info.cbSize, info.fMask = ctypes.sizeof(info), 0x40
    info.lpVerb, info.lpFile = "runas", str(executable)
    info.lpParameters, info.nShow = subprocess.list2cmdline(arguments), 0
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    shell.ShellExecuteExW.restype = wintypes.BOOL
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if info.hProcess:
        close_handle(info.hProcess)


def request_grant(target, context, cancel):
    key = secrets.token_bytes(32)
    parent = _identity(os.getpid())
    server = _PipeServer()
    connection = None
    owned = None
    try:
        _launch_helper(server.address, key, parent, target)
        if cancel.is_set():
            raise TimeoutError("授权已取消")
        connection = server.accept(cancel)
        challenge = secrets.token_hex(32)
        connection.send_bytes(
            json.dumps(
                {
                    "challenge": challenge,
                    "signature": _signature(key, "server", challenge),
                }
            ).encode("utf-8")
        )
        response = _receive(connection, cancel)
        payload = response.get("payload")
        if not isinstance(payload, dict) or not hmac.compare_digest(
            response.get("signature", ""), _signature(key, challenge, payload)
        ):
            raise ValueError("授权响应身份校验失败")
        if payload.get("target") != target or not _same_identity(target):
            raise ValueError("目标进程身份已变化，请重新扫描")
        # Keep the helper's loan handle separate from our owned copy. The helper
        # always reclaims its loan, even if cancellation races the acknowledgement.
        owned = duplicate_handle(payload["handle"])
        connection.send_bytes(b'{"received":true}')
        result, owned = owned, None
        return result, target, context
    finally:
        if owned is not None:
            close_handle(owned)
        if connection is not None:
            connection.close()
        server.close()


class HostAccess:
    def __init__(self, context=lambda: 0):
        self._context = context
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="host-read-access"
        )
        self._future = None
        self._cancel = threading.Event()
        self._grant = None
        self._generation = 0
        self._closed = False
        self._status = {"authorization": "idle", "requiresAdmin": False}

    def status(self):
        with self._lock:
            return dict(self._status)

    def authorize(self, process_name, process_id=None):
        if os.name != "nt":
            raise ValueError("宿主进程授权只适用于 Windows")
        if not isinstance(process_name, str) or not process_name.strip():
            raise ValueError("请选择有效的模拟器进程")
        if process_id is not None and (
            isinstance(process_id, bool)
            or not isinstance(process_id, int)
            or process_id <= 0
        ):
            raise ValueError("进程PID需要正整数")
        target = (
            _identity(process_id)
            if process_id is not None
            else next(
                (
                    _identity(process.pid)
                    for process in psutil.process_iter(["name"])
                    if (process.info.get("name") or "").casefold()
                    == process_name.casefold()
                ),
                None,
            )
        )
        if target is None:
            raise ValueError("目标进程已退出，请刷新进程列表")
        if target["name"].casefold() != process_name.casefold():
            raise ValueError("进程PID与名称不匹配，请刷新进程列表")
        with self._lock:
            if self._closed or (self._future is not None and not self._future.done()):
                raise ValueError("授权正在进行或服务已关闭")
            self._generation += 1
            generation, context = self._generation, self._context()
            self._cancel = threading.Event()
            self._status = {"authorization": "pending", "requiresAdmin": True}
            self._future = self._pool.submit(
                self._perform, target, context, generation, self._cancel
            )
        return self.status()

    def _perform(self, target, context, generation, cancel):
        owned = None
        try:
            owned, target, context = request_grant(target, context, cancel)
            with self._lock:
                if self._closed or cancel.is_set() or generation != self._generation:
                    return
                if context != self._context() or not _same_identity(target):
                    self._status = {"authorization": "expired", "requiresAdmin": True}
                    return
                self._release_grant()
                self._grant = (owned, target, context)
                owned = None
                self._status = {"authorization": "granted", "requiresAdmin": False}
        except Exception as error:
            with self._lock:
                if generation == self._generation and not cancel.is_set():
                    self._status = {
                        "authorization": "error",
                        "requiresAdmin": True,
                        "error": str(error),
                        "code": "CAPTURE.READ_FAILED",
                    }
            if not cancel.is_set():
                _LOG.exception(
                    "只读进程授权失败",
                    extra={
                        "evt": "runtime.addressing.authorize",
                        "code": "CAPTURE.READ_FAILED",
                    },
                )
        finally:
            if owned is not None:
                close_handle(owned)

    def open_process(self, process_name, process_id=None):
        with self._lock:
            if self._grant is None:
                return None
            handle, target, context = self._grant
            if context != self._context() or not _same_identity(target):
                self._release_grant()
                self._status = {"authorization": "expired", "requiresAdmin": True}
                return None
            if process_name.casefold() != target["name"].casefold():
                return None
            if process_id is not None and process_id != target["pid"]:
                return None
            owned = duplicate_handle(handle)
        try:
            memory = pymem.Pymem()
            memory.process_handle, memory.process_id = owned, target["pid"]
            return memory
        except Exception:
            close_handle(owned)
            raise

    def _release_grant(self):
        if self._grant is not None:
            handle, _, _ = self._grant
            self._grant = None
            close_handle(handle)

    def cancel(self):
        with self._lock:
            self._generation += 1
            self._cancel.set()
            self._release_grant()
            self._status = {"authorization": "cancelled", "requiresAdmin": False}

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self.cancel()
                self._pool.shutdown(wait=False, cancel_futures=True)
            return self._future is None or self._future.done()


def helper_main(arguments):
    """Elevated one-shot entry. Opens only read/query handles, then exits."""
    from multiprocessing.connection import Client

    address, raw_key, raw_parent, raw_target = arguments
    if not address.startswith(r"\\.\pipe\breeze-read-") or len(raw_key) != 64:
        raise ValueError("无效的授权入口")
    key = bytes.fromhex(raw_key)
    parent, target = json.loads(raw_parent), json.loads(raw_target)
    pc_session = target.get('scope') == 'pc-session'
    if not _same_identity(parent) or (not pc_session and not _same_identity(target)):
        raise ValueError("进程已退出或身份改变")
    connection = Client(address, family="AF_PIPE")
    parent_handle = target_handle = loan = None
    try:
        challenge = _receive(connection, threading.Event())
        nonce = challenge.get("challenge")
        if not isinstance(nonce, str) or not hmac.compare_digest(
            challenge.get("signature", ""), _signature(key, "server", nonce)
        ):
            raise ValueError("授权宿主校验失败")
        if pc_session:
            from .pc_authorization import helper_session
            helper_session(connection, key, nonce, parent, target)
            return
        dll = _kernel()
        parent_handle = dll.OpenProcess(
            0x0040, False, parent["pid"]
        )  # PROCESS_DUP_HANDLE
        target_handle = dll.OpenProcess(READ_ACCESS, False, target["pid"])
        if not parent_handle or not target_handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if not _same_identity(parent) or not _same_identity(target):
            raise ValueError("授权期间进程已重启")
        loan = duplicate_handle(target_handle, target_process=parent_handle)
        payload = {"handle": loan, "target": target}
        connection.send_bytes(
            json.dumps(
                {"payload": payload, "signature": _signature(key, nonce, payload)}
            ).encode("utf-8")
        )
        _receive(connection, threading.Event())
    finally:
        try:
            if loan is not None:
                reclaimed = duplicate_handle(
                    loan, source_process=parent_handle, close_source=True
                )
                close_handle(reclaimed)
        finally:
            try:
                if target_handle:
                    close_handle(target_handle)
            finally:
                try:
                    if parent_handle:
                        close_handle(parent_handle)
                finally:
                    connection.close()
