"""Electron sidecar lifetime. The inherited pipe is private to the launching process."""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import TextIO

from PySide6.QtCore import QObject, Qt, Signal, Slot
from shiboken6 import isValid
from ..runtime.mini_input import MiniInputBridge


class DesktopHost(QObject):
    stop_requested = Signal()
    command_requested = Signal(dict)

    def __init__(self, window, *, event_stream=None):
        super().__init__(window)
        self.window = window
        self._event_stream = (
            event_stream if event_stream is not None else sys.__stdout__
        )
        self._output_lock = threading.Lock()
        parent_pid = int(os.environ.get("BREEZE_DESKTOP_PARENT_PID", os.getppid()))
        self._mini_input = MiniInputBridge(parent_pid, self)
        self._mini_input.input_received.connect(self._write_input)
        self.command_requested.connect(
            self._command, Qt.ConnectionType.QueuedConnection
        )
        self.stop_requested.connect(self._stop, Qt.ConnectionType.QueuedConnection)

    def announce(self, url: str, ready: Path, commands: TextIO) -> None:
        if commands is None:
            raise RuntimeError("桌面宿主未提供生命周期管道")
        temp = ready.with_suffix(".tmp")
        temp.write_text(json.dumps({"url": url, "pid": os.getpid()}), encoding="utf-8")
        temp.replace(ready)
        threading.Thread(
            target=self._watch, args=(commands,), name="desktop-parent", daemon=True
        ).start()

    def _watch(self, commands: TextIO) -> None:
        try:
            while True:
                line = commands.readline(65537)
                if not line or line.strip() == "quit":
                    break
                try:
                    if len(line) > 65536:
                        raise ValueError("宿主命令超过大小限制")
                    command = json.loads(line)
                    if (
                        not isinstance(command, dict)
                        or command.get("command") != "mini-configure"
                        or not isinstance(command.get("params"), dict)
                    ):
                        raise ValueError("未知宿主命令")
                    self.command_requested.emit(command)
                except (ValueError, TypeError):
                    logging.getLogger(__name__).warning(
                        "桌面宿主命令已拒绝",
                        extra={
                            "evt": "desktop.host.command",
                            "code": "UI.REQUEST_REJECTED",
                        },
                    )
        except (OSError, ValueError):
            if not commands.closed:
                logging.getLogger(__name__).exception(
                    "桌面宿主管道读取失败",
                    extra={"evt": "desktop.host.pipe", "code": "UI.HOST_DISCONNECTED"},
                )
        finally:
            try:
                self.stop_requested.emit()
            except RuntimeError:
                # Closing the application can delete the QObject before pipe EOF arrives.
                if isValid(self):
                    logging.getLogger(__name__).exception(
                        "桌面退出通知失败",
                        extra={
                            "evt": "desktop.host.stop",
                            "code": "UI.CALLBACK_FAILED",
                        },
                    )

    @Slot()
    def _stop(self) -> None:
        self._mini_input.close()
        self.window._quit_when_closed = True
        self.window.close()

    @Slot(dict)
    def _command(self, command):
        if getattr(self.window, "_closing", False):
            return
        try:
            self._mini_input.configure(command["params"])
        except (ValueError, OSError, RuntimeError):
            logging.getLogger(__name__).exception(
                "迷你窗口配置已拒绝",
                extra={"evt": "desktop.mini.configure", "code": "UI.REQUEST_REJECTED"},
            )

    def _write_input(self, payload):
        if getattr(self.window, "_closing", False) or self._event_stream is None:
            return
        try:
            with self._output_lock:
                self._event_stream.write(
                    json.dumps({"event": "mini-input", "payload": payload}) + "\n"
                )
                self._event_stream.flush()
        except (OSError, ValueError):
            self._mini_input.close()
            logging.getLogger(__name__).exception(
                "迷你窗口宿主通道已断开",
                extra={"evt": "desktop.mini.pipe", "code": "UI.HOST_DISCONNECTED"},
            )

    def stop_input(self):
        return self._mini_input.close()
