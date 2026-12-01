"""Locked Electron mini-table input, scoped to a verified owner window."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import math
import os
import threading
from functools import lru_cache

import psutil
from PySide6.QtCore import QObject, QTimer, Qt, Signal


_LOG = logging.getLogger(__name__)
WHEEL, RIGHT_DOWN, RIGHT_UP = 0x020A, 0x0204, 0x0205


def validate_config(params, parent_pid, previous_generation):
    if not isinstance(params, dict) or params.get("parentPid") != parent_pid:
        raise ValueError("迷你窗口宿主身份不匹配")
    generation = params.get("generation")
    if (
        isinstance(generation, bool)
        or not isinstance(generation, int)
        or generation <= previous_generation
    ):
        raise ValueError("迷你窗口配置代际已过期")
    locked = params.get("locked")
    if not isinstance(locked, bool):
        raise ValueError("锁定状态需要布尔值")
    hwnd = params.get("hwnd")
    if isinstance(hwnd, str):
        try:
            hwnd = int(hwnd, 0)
        except ValueError as error:
            raise ValueError("无效的迷你窗口句柄") from error
    if isinstance(hwnd, bool) or not isinstance(hwnd, int) or not 0 < hwnd < 1 << 64:
        raise ValueError("无效的迷你窗口句柄")
    scale = params.get("scaleFactor")
    rect = params.get("tableRect")
    if not isinstance(rect, dict):
        raise ValueError("缺少迷你表格边界")
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        for value in [scale, *(rect.get(key) for key in ("x", "y", "width", "height"))]
    ):
        raise ValueError("迷你表格坐标或缩放无效")
    if scale <= 0 or rect["width"] < 0 or rect["height"] < 0:
        raise ValueError("迷你表格尺寸无效")
    return {
        "hwnd": hwnd,
        "parentPid": parent_pid,
        "locked": locked,
        "generation": generation,
        "scaleFactor": scale,
        "tableRect": {key: rect[key] for key in ("x", "y", "width", "height")},
    }


@lru_cache(maxsize=1)
def _user_library():
    return ctypes.WinDLL("user32", use_last_error=True)


def _window_pid(hwnd):
    user = _user_library()
    user.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _native_window(hwnd, expected_pid, x, y):
    """Use physical client coordinates and reject windows ahead in Z order."""
    user = _user_library()
    user.IsWindow.argtypes = user.IsWindowVisible.argtypes = user.IsIconic.argtypes = [
        wintypes.HWND
    ]
    user.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user.GetClientRect.argtypes = user.GetWindowRect.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.RECT),
    ]
    user.GetWindow.argtypes, user.GetWindow.restype = [
        wintypes.HWND,
        wintypes.UINT,
    ], wintypes.HWND
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if (
        pid.value != expected_pid
        or not user.IsWindow(hwnd)
        or not user.IsWindowVisible(hwnd)
        or user.IsIconic(hwnd)
    ):
        return None
    origin, client = wintypes.POINT(), wintypes.RECT()
    if not user.ClientToScreen(hwnd, ctypes.byref(origin)) or not user.GetClientRect(
        hwnd, ctypes.byref(client)
    ):
        return None
    if not (
        origin.x <= x < origin.x + client.right
        and origin.y <= y < origin.y + client.bottom
    ):
        return None
    above = user.GetWindow(hwnd, 3)  # GW_HWNDPREV
    for _ in range(256):
        if not above:
            break
        if user.IsWindowVisible(above) and not user.IsIconic(above):
            rect = wintypes.RECT()
            if (
                user.GetWindowRect(above, ctypes.byref(rect))
                and rect.left <= x < rect.right
                and rect.top <= y < rect.bottom
            ):
                return None
        above = user.GetWindow(above, 3)
    return origin.x, origin.y


class MiniInputBridge(QObject):
    input_received = Signal(dict)
    _queued_input = Signal(dict)

    def __init__(self, parent_pid, parent=None):
        super().__init__(parent)
        self._parent_pid = parent_pid
        self._parent_created = psutil.Process(parent_pid).create_time()
        self._lock = threading.RLock()
        self._config = None
        self._right_down_hwnd = None
        self._generation = -1
        self._thread = None
        self._thread_id = 0
        self._callback = None
        self._stop = threading.Event()
        self._closed = False
        self._queued_input.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def configure(self, params):
        config = validate_config(params, self._parent_pid, self._generation)
        process = psutil.Process(self._parent_pid)
        if process.create_time() != self._parent_created:
            raise ValueError("迷你窗口宿主进程已重启")
        if config["locked"] and _window_pid(config["hwnd"]) != self._parent_pid:
            raise ValueError("迷你窗口已销毁或不属于当前宿主")
        with self._lock:
            if self._closed:
                raise ValueError("迷你窗口输入服务已关闭")
            if not config['locked'] and self._config is not None and config['hwnd'] != self._config['hwnd']:
                raise ValueError('关闭配置不属于当前迷你窗口')
            self._config, self._generation = config, config["generation"]
            if not config['locked'] or self._right_down_hwnd != config['hwnd']:
                self._right_down_hwnd = None
        if config["locked"]:
            self._start_if_requested()
        else:
            self._request_stop()

    def _deliver(self, event):
        with self._lock:
            config = self._config
            valid = (
                not self._closed
                and config
                and config["locked"]
                and event["generation"] == config["generation"]
                and event["hwnd"] == hex(config["hwnd"])
            )
        if valid and _window_pid(config["hwnd"]) == self._parent_pid:
            self.input_received.emit(event)

    def handle_input(self, message, x, y, delta=0):
        """Consume table input and pair each captured right press with its release."""
        if message not in (WHEEL, RIGHT_DOWN, RIGHT_UP):
            return False
        with self._lock:
            config = self._config
            if (
                self._closed
                or self._stop.is_set()
                or not config
                or not config["locked"]
            ):
                return False
            if message == RIGHT_UP:
                pressed = self._right_down_hwnd
                self._right_down_hwnd = None
                if pressed != config["hwnd"]:
                    return False  # The application behind the table owns this drag.
        origin = _native_window(config["hwnd"], self._parent_pid, x, y)
        if origin is None:
            return message == RIGHT_UP
        local_x = (x - origin[0]) / config["scaleFactor"]
        local_y = (y - origin[1]) / config["scaleFactor"]
        rect = config["tableRect"]
        if not (
            rect["x"] <= local_x < rect["x"] + rect["width"]
            and rect["y"] <= local_y < rect["y"] + rect["height"]
        ):
            return message == RIGHT_UP
        if message == RIGHT_DOWN:
            with self._lock:
                if self._config is not config:
                    return False
                self._right_down_hwnd = config["hwnd"]
            return True
        self._queued_input.emit(
            {
                "kind": "wheel" if message == WHEEL else "right",
                "x": local_x,
                "y": local_y,
                "delta": delta,
                "hwnd": hex(config["hwnd"]),
                "generation": config["generation"],
            }
        )
        return True

    def _start_if_requested(self):
        if self._closed or not self._config or not self._config["locked"]:
            return
        if self._thread is not None and self._thread.is_alive():
            if self._stop.is_set():
                QTimer.singleShot(100, self, self._start_if_requested)
            return
        if os.name != "nt":
            raise ValueError("锁定迷你窗口输入仅支持 Windows")
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="mini-window-input", daemon=True
        )
        self._thread.start()

    def _run(self):
        user, kernel = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL(
            "kernel32", use_last_error=True
        )
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t
        )
        user.SetWindowsHookExW.argtypes = [
            ctypes.c_int,
            callback_type,
            wintypes.HINSTANCE,
            wintypes.DWORD,
        ]
        user.SetWindowsHookExW.restype = wintypes.HANDLE
        user.CallNextHookEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        user.CallNextHookEx.restype = ctypes.c_ssize_t
        user.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        user.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user.TranslateMessage.argtypes = user.DispatchMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG)
        ]
        kernel.GetCurrentThreadId.restype = wintypes.DWORD
        kernel.GetModuleHandleW.argtypes, kernel.GetModuleHandleW.restype = [
            wintypes.LPCWSTR
        ], wintypes.HMODULE
        user.SetThreadDpiAwarenessContext.argtypes = [wintypes.HANDLE]
        user.SetThreadDpiAwarenessContext.restype = wintypes.HANDLE

        class MouseData(ctypes.Structure):
            _fields_ = [
                ("pt", wintypes.POINT),
                ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t),
            ]

        def callback(code, message, pointer):
            if code >= 0 and message in (WHEEL, RIGHT_DOWN, RIGHT_UP):
                try:
                    data = ctypes.cast(pointer, ctypes.POINTER(MouseData)).contents
                    delta = ctypes.c_short((data.mouseData >> 16) & 0xFFFF).value
                    if self.handle_input(message, data.pt.x, data.pt.y, delta):
                        return 1
                except Exception:
                    _LOG.exception(
                        "迷你窗口输入转发失败",
                        extra={
                            "evt": "desktop.mini.input",
                            "code": "UI.CALLBACK_FAILED",
                        },
                    )
            return user.CallNextHookEx(None, code, message, pointer)

        self._callback = callback_type(callback)
        previous_dpi = user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        hook = None
        try:
            message = wintypes.MSG()
            user.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
            self._thread_id = int(kernel.GetCurrentThreadId())
            if self._stop.is_set():
                return
            hook = user.SetWindowsHookExW(
                14, self._callback, kernel.GetModuleHandleW(None), 0
            )
            if not hook:
                raise ctypes.WinError(ctypes.get_last_error())
            while (
                not self._stop.is_set()
                and user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0
            ):
                user.TranslateMessage(ctypes.byref(message))
                user.DispatchMessageW(ctypes.byref(message))
        except Exception:
            _LOG.exception(
                "迷你窗口输入服务失败",
                extra={"evt": "desktop.mini.hook", "code": "UI.CALLBACK_FAILED"},
            )
        finally:
            if hook:
                user.UnhookWindowsHookEx(hook)
            self._thread_id = 0
            if previous_dpi:
                user.SetThreadDpiAwarenessContext(previous_dpi)

    def _request_stop(self):
        self._stop.set()
        thread_id = self._thread_id
        if thread_id and os.name == "nt":
            ctypes.windll.user32.PostThreadMessageW(thread_id, 0x0012, 0, 0)

    def close(self):
        with self._lock:
            self._closed = True
            self._config = None
            self._right_down_hwnd = None
        self._request_stop()
        stopped = self._thread is None or not self._thread.is_alive()
        if stopped:
            self._callback = None
            self._thread = None
        return stopped
