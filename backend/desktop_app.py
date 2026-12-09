"""Electron sidecar entry point. Game capture runs with a QtCore event loop."""

# Imports below the source/frozen path bootstrap are intentional.
# ruff: noqa: E402

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys
import threading

_REPO_ROOT = (
    Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[1]
)
_roots = (
    (_REPO_ROOT,)
    if getattr(sys, "frozen", False)
    else (_REPO_ROOT / "backend", _REPO_ROOT)
)
for _root in _roots:
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

from PySide6.QtCore import QCoreApplication, QSettings, QThread, QTimer, Qt

from app.runtime import common
from app.runtime.common import (
    BEGINNER_GUIDE_FALLBACK,
    RNG_EXPORT_HISTORY_LEN,
    RNG_HISTORY_LEN,
    TEST_BUILD,
    _build_rng_export_payload,
    _format_enemy_read_mode,
    _is_admin,
    fail_closed_mismatched_enemy_pathing,
    load_beginner_guide,
)
from app.runtime.controller import BackendRuntime
from app.runtime.workers import (
    DeployPollWorker,
    DeployScanWorker,
    EnemyScanWorker,
    GuestAddressWorker,
    RngScanWorker,
)
from app.runtime.enemy_poll import EnemyPollWorker
from app.diagnostic_log import DiagnosticLogManager
from app.custom_options import CustomOptions
from app.services.desktop_host import DesktopHost
from app.version import PRODUCT_NAME, VERSION_LABEL

# Kept as a data-owner import alias for existing Python integrations.
CoachWindow = BackendRuntime

__all__ = [
    "BackendRuntime",
    "CoachWindow",
    "CustomOptions",
    "DiagnosticLogManager",
    "EnemyScanWorker",
    "EnemyPollWorker",
    "DeployScanWorker",
    "DeployPollWorker",
    "GuestAddressWorker",
    "RngScanWorker",
    "QCoreApplication",
    "QSettings",
    "QThread",
    "QTimer",
    "Qt",
    "TEST_BUILD",
    "BEGINNER_GUIDE_FALLBACK",
    "RNG_EXPORT_HISTORY_LEN",
    "RNG_HISTORY_LEN",
    "_build_rng_export_payload",
    "_format_enemy_read_mode",
    "_is_admin",
    "fail_closed_mismatched_enemy_pathing",
    "load_beginner_guide",
    "main",
]


def _environment_settings() -> QSettings | None:
    """An explicit host/test INI never reads or migrates native preferences."""
    if not (configured := os.environ.get('BREEZE_SETTINGS_FILE')):
        return None
    path = Path(configured)
    if not path.is_absolute():
        raise ValueError('BREEZE_SETTINGS_FILE 必须为绝对路径')
    settings = QSettings(str(path.resolve()), QSettings.Format.IniFormat)
    settings.setFallbacksEnabled(False)
    return settings


def main() -> None:
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "ArknightsTimeline"
        )
    app = QCoreApplication.instance() or QCoreApplication(sys.argv)
    app.setApplicationName(PRODUCT_NAME)
    logger = DiagnosticLogManager()
    common._DIAGNOSTIC_LOGGER = logger
    previous_stdout, previous_stderr = sys.stdout, sys.stderr
    previous_thread_hook, previous_main_hook = threading.excepthook, sys.excepthook
    sys.stdout, sys.stderr = logger.text_stream("stdout"), logger.text_stream("stderr")
    logger.enable_fault_handler()

    def thread_failure(args):
        if issubclass(args.exc_type, (SystemExit, KeyboardInterrupt)):
            return previous_thread_hook(args)
        logger.failure(
            args.exc_value.with_traceback(args.exc_traceback), "app.thread.unhandled"
        )

    def main_failure(exc_type, value, traceback):
        if issubclass(exc_type, (SystemExit, KeyboardInterrupt)):
            return previous_main_hook(exc_type, value, traceback)
        logger.failure(value.with_traceback(traceback), "app.main.unhandled")

    threading.excepthook, sys.excepthook = thread_failure, main_failure
    runtime = None
    try:
        logger.emit('info', 'app.start', f"{PRODUCT_NAME} {VERSION_LABEL} 后台采集服务", limit=False)
        runtime = BackendRuntime(
            diagnostic_logger=logger, settings=_environment_settings()
        )
        runtime._quit_when_closed = True
        port = (
            int(sys.argv[sys.argv.index("--webui-port") + 1])
            if "--webui-port" in sys.argv
            else 8768
        )
        url = runtime.open_webui(port, open_browser=False)
        if "--desktop-host" in sys.argv:
            runtime._desktop_host = DesktopHost(runtime, event_stream=previous_stdout)
            runtime._desktop_host.announce(
                url, Path(os.environ["BREEZE_DESKTOP_READY_FILE"]), sys.stdin
            )
        app.exec()
    finally:
        if runtime is not None:
            runtime.close()
        threading.excepthook, sys.excepthook = previous_thread_hook, previous_main_hook
        sys.stdout, sys.stderr = previous_stdout, previous_stderr
        logger.close()
        common._DIAGNOSTIC_LOGGER = None


if __name__ == "__main__":
    main()
