"""诊断日志：单一结构化落盘、线程安全、订阅与一键打包。

磁盘上每一行都是一个 JSON 对象（见 ``logging_setup`` 的字段契约）。人读的
文本只是同一批记录的投影：窗口显示、导出文本、诊断包里的 ``session.log``
都由 ``render()`` 生成，不存在第二套需要同步维护的日志格式。
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future
from contextlib import ExitStack
import errno
import io
import json
import os
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path
import zipfile

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)
from .errors import BY_CODE, code_of
from .log_retention import LogRetention, MAX_LOG_BYTES
from .logging_setup import (
    LEVEL_ORDER, JsonlSink, TimelineLogger, install_stdlib_bridge,
    level_from_env, remove_stdlib_bridge, render,
)
from .version import PRODUCT_NAME, VERSION, VERSION_LABEL
from .storage_paths import data_root


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def default_log_root() -> Path:
    """默认使用程序相对目录；仅显式环境配置可以覆盖存储位置。"""
    override = os.environ.get('TIMELINE_LOG_DIR')
    if override:
        return Path(override).expanduser().resolve()
    return data_root() / 'logs'


def _open_rotatable_log(path: str, _flags: int) -> int:
    """Let the Windows writer rename or retire a segment while it is being read."""
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    # GENERIC_READ; FILE_SHARE_READ | WRITE | DELETE; OPEN_EXISTING.
    handle = create(path, 0x80000000, 0x7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise


class _DiagnosticTextStream:
    """把 windowed EXE 中的 stdout/stderr 行转入结构化日志。"""

    def __init__(self, manager: "DiagnosticLogManager", source: str) -> None:
        self.manager = manager
        self.source = source
        self._buffer = ""
        self._lock = threading.Lock()

    def write(self, text) -> int:
        value = str(text or "")
        if not value:
            return 0
        with self._lock:
            self._buffer += value.replace("\r\n", "\n").replace("\r", "\n")
            parts = self._buffer.split("\n")
            self._buffer = parts.pop()
        for line in parts:
            if line:
                self.manager.emit('info', f'stdio.{self.source}', line, limit=False)
        return len(value)

    def flush(self) -> None:
        with self._lock:
            line, self._buffer = self._buffer, ""
        if line:
            self.manager.emit('info', f'stdio.{self.source}', line, limit=False)

    def isatty(self) -> bool:
        return False

    @property
    def encoding(self) -> str:
        return "utf-8"


class DiagnosticLogManager(QObject):
    """管理单次运行的结构化日志，并生成可直接发送的 ZIP。"""

    line_added = Signal(str)

    LOG_RETENTION_DAYS = 7   # 启动时清理超过该天数的 session/fault 日志与诊断 ZIP
    LOG_MAX_BYTES = MAX_LOG_BYTES
    MEMORY_RECORDS = 10_000  # 实时窗口与 WS 游标的内存上限

    def __init__(self, log_root: Path | str | None = None,
                 *, minimum: str | None = None) -> None:
        super().__init__()
        self.log_root = Path(log_root) if log_root else default_log_root()
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.session_id = f"{stamp}_{os.getpid()}_{time.monotonic_ns()}"
        self.log_path = self.log_root / f"session_{self.session_id}.jsonl"
        self.fault_path = self.log_root / f"fault_{self.session_id}.log"
        self._retention = LogRetention.for_directory(self.log_root, self.LOG_MAX_BYTES)
        self._retention.protect(self.log_path.name, self.fault_path.name)
        self._sink = JsonlSink(self.log_path, retention=self._retention)
        self._logger = TimelineLogger(
            self._sink, self.session_id,
            minimum=minimum or level_from_env('info'))
        self._records: deque[dict] = deque(maxlen=self.MEMORY_RECORDS)
        self._disk_misses: deque[dict] = deque(maxlen=self.MEMORY_RECORDS)
        self._records_lock = threading.RLock()
        self._code_counts: dict[str, dict] = {}
        self._fault_stream = None
        self._context_provider = None
        self._closed = False
        if self._sink.io_failures:
            self.emit('warn', 'storage.log_unavailable', '会话日志暂时无法写入磁盘，实时日志仍可查看。',
                      code='STORAGE.WRITE_FAILED')
        if self._sink.io_failures == 0:
            before = self._retention.expired_files
            self._retention.prune(cutoff=time.time_ns() - self.LOG_RETENTION_DAYS * 86400 * 10**9)
            if expired := self._retention.expired_files - before:
                self.emit('info', 'app.log', f'已清理 {expired} 个超过 {self.LOG_RETENTION_DAYS} 天的历史诊断文件')
        self._bridge = install_stdlib_bridge(self, self._logger.minimum)

    def set_context_provider(self, provider) -> None:
        self._context_provider = provider

    # -- writing -----------------------------------------------------------
    def emit(self, level: str, event: str, message: str = '', *, code: str | None = None,
             domain: str | None = None, exc: BaseException | None = None,
             limit: bool = True, **context) -> dict | None:
        """写一条结构化记录；级别、限频与字段裁剪都在 logger 内完成。"""
        with self._records_lock:
            if self._closed:
                return None
            previous_drops = self._sink.dropped
            record = self._logger.emit(level, event, message, code=code, domain=domain,
                                       exc=exc, limit=limit, **context)
            if record is None:
                return None
            self._records.append(record)
            if self._sink.dropped > previous_drops:
                self._disk_misses.append(record)
            if code in BY_CODE and level in ('warn', 'error'):
                count = self._code_counts.setdefault(code, {'code': code, 'count': 0, 'firstSeen': record['ts']})
                count['count'] += 1
                count['lastSeen'] = record['ts']
        self.line_added.emit(render(record))
        return record

    def log(self, *parts) -> str:
        """兼容既有调用点的纯文本日志，不带 code、不做限频。"""
        message = " ".join(str(part) for part in parts)
        record = self.emit('info', 'app.log', message, limit=False)
        return render(record) if record else ''

    def failure(self, exc: BaseException, event: str, *, code: str | None = None,
                **context) -> dict | None:
        return self.emit('error', event, str(exc) or type(exc).__name__,
                         code=code or code_of(exc, 'UI.ACTION_FAILED'), exc=exc, **context)

    def summary(self) -> dict:
        return {**self._logger.summary(),
                'retention': self._retention.summary(),
                'bridgeFailures': self._bridge.failed_emits,
                'logPath': str(self.log_path),
                'errorCodes': self.error_counts()}

    def error_counts(self, limit: int = 20) -> list[dict]:
        with self._records_lock:
            rows = [dict(row) for row in self._code_counts.values()]
        rows.sort(key=lambda row: (-row['count'], row['code']))
        return rows[:limit]

    # -- reading -----------------------------------------------------------
    def snapshot_lines(self) -> list[str]:
        with self._records_lock:
            records = list(self._records)
        return [render(record) for record in records]

    def snapshot(self, after: int = 0, limit: int = 10000) -> dict:
        """有界增量日志；序号单调递增，淘汰的显示缓存不冒充完整历史。"""
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 10000:
            raise ValueError('日志游标必须为非负整数，条数必须为 1–10000')
        with self._records_lock:
            records = list(self._records)
        rows = []
        for record in records:
            if int(record.get('seq', 0)) <= after:
                continue
            rows.append({'seq': record['seq'], 'level': record['lvl'],
                         'code': record.get('code'), 'text': render(record),
                         'record': record})
            if len(rows) >= limit:
                break
        first = int(records[0]['seq']) if records else 0
        last = int(records[-1]['seq']) if records else 0
        return {'sessionId': self.session_id, 'firstSeq': first, 'lastSeq': last,
                'nextCursor': rows[-1]['seq'] if rows else min(after, last),
                'gap': bool(after and first and after < first - 1), 'items': rows,
                'logPath': str(self.log_path), 'logRoot': str(self.log_root),
                'format': 'jsonl'}

    def text_stream(self, source: str) -> _DiagnosticTextStream:
        return _DiagnosticTextStream(self, source)

    def _session_parts(self) -> list[Path]:
        """按时间顺序返回本会话的所有 JSONL 分段（含 8MB 轮转出来的旧段）。"""
        stem = self.log_path.stem
        parts = [(0, self.log_path)]
        for path in self.log_root.glob(f'{stem}.*.jsonl'):
            index = path.stem[len(stem) + 1:]
            if index.isascii() and index.isdigit():
                parts.append((int(index), path))
        return [path for _, path in sorted(parts, reverse=True)]

    def _session_bytes(self) -> list[bytes]:
        opener = _open_rotatable_log if os.name == 'nt' else None
        with ExitStack() as stack:
            with self._records_lock, self._sink._lock, self._retention.lock:
                self._sink.flush()
                segments = []
                for path in self._session_parts():
                    try:
                        stream = stack.enter_context(io.open(path, 'rb', opener=opener))
                    except OSError:
                        if path != self.log_path and not path.exists():
                            continue  # A different process retired this FIFO segment.
                        if path == self.log_path and self._sink._stream is None and self._sink.io_failures:
                            # Startup or rotation has not yet created a writable current segment.
                            continue
                        raise
                    segments.append((stream, os.fstat(stream.fileno()).st_size))
                pending = deque(self._disk_misses)
            parts = [stream.read(size) for stream, size in segments]
        if not pending:
            return parts
        # Merge only records rejected by the disk. Preserve the raw bytes of
        # successful writes, including malformed legacy lines.
        output = io.BytesIO()
        def write_pending():
            line = json.dumps(pending.popleft(), ensure_ascii=False, separators=(',', ':'))
            output.write((line + '\n').encode('utf-8', errors='backslashreplace'))
        for part in parts:
            for line in part.splitlines(keepends=True):
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    row = None
                if isinstance(row, dict) and type(row.get('seq')) is int:
                    while pending and pending[0]['seq'] < row['seq']:
                        write_pending()
                    if pending and pending[0]['seq'] == row['seq']:
                        pending.popleft()
                output.write(line)
        while pending:
            write_pending()
        return [output.getvalue()]

    @staticmethod
    def _rendered_session_text(parts: list[bytes]) -> str:
        rows = []
        for raw in parts:
            for line in raw.decode('utf-8', errors='replace').splitlines():
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                    if (isinstance(record, dict)
                            and all(record.get(k) is None or isinstance(record[k], dict) for k in ('ctx', 'exc'))):
                        rows.append(render(record))
                    else:
                        rows.append(line)
                except ValueError:
                    rows.append(line)
        return '\n'.join(rows) + ('\n' if rows else '')

    def export_session(self, output_path: Path) -> Path:
        """导出人读文本投影；只在字节边界取一次，慢盘写入不持锁。"""
        if self._closed:
            raise RuntimeError('日志管理器已关闭')
        text = self._rendered_session_text(self._session_bytes())
        with self._retention.output(output_path) as target:
            target.write(text.encode('utf-8'))
        return output_path

    # -- crash handler -----------------------------------------------------
    def enable_fault_handler(self) -> bool:
        try:
            import faulthandler
            with self._records_lock, ExitStack() as pending:
                if self._closed:
                    return False
                if self._fault_stream is not None:
                    return True
                stream = pending.enter_context(self.fault_path.open("ab", buffering=0))
                faulthandler.enable(file=stream, all_threads=True)
                self._fault_stream = stream
                pending.pop_all()  # close() owns this file after successful installation.
            return True
        except (OSError, RuntimeError, ValueError) as exc:
            self.failure(exc, 'diagnostics.fault_handler', code='STORAGE.WRITE_FAILED')
            return False

    @staticmethod
    def _run_command(command: list[str], timeout: int = 12) -> str:
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, errors="replace",
                timeout=timeout, creationflags=_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"执行失败: {type(exc).__name__}: {exc}"
        output = "\n".join(
            part.strip() for part in (result.stdout, result.stderr) if part.strip())
        return f"exit={result.returncode}\n{output or '(无输出)'}"

    def _context(self) -> dict:
        if not self._context_provider:
            return {}
        try:
            value = self._context_provider()
            return dict(value) if isinstance(value, dict) else {}
        except Exception as exc:
            return {"context_error": f"{type(exc).__name__}: {exc}"}

    # -- diagnostics -------------------------------------------------------
    def diagnostic_report(self, context: dict | None = None) -> str:
        context = self._context() if context is None else context
        rows = [
            f"{PRODUCT_NAME} {VERSION_LABEL} 诊断信息",
            f"app_version={VERSION}",
            f"generated_at={time.strftime('%Y-%m-%d %H:%M:%S %z')}",
            f"session_id={self.session_id}",
            f"log_format=jsonl",
            f"frozen={getattr(sys, 'frozen', False)}",
            f"executable={sys.executable}",
            f"launch_modes={json.dumps([flag for flag in ('--webui', '--desktop-host') if flag in sys.argv[1:]])}",
            f"cwd={os.getcwd()}",
            f"python={sys.version.replace(chr(10), ' ')}",
            f"platform={platform.platform()}",
            f"machine={platform.machine()}",
            f"processor={platform.processor()}",
        ]
        try:
            import PySide6
            rows.append(f"pyside6={PySide6.__version__}")
        except Exception as exc:
            rows.append(f"pyside6=读取失败: {exc}")
        try:
            from tools.enemy_health import game_structs
            rows.append("generated_offsets=" + json.dumps(
                game_structs.GENERATED_OFFSET_INFO, ensure_ascii=False,
                sort_keys=True, default=str))
        except Exception as exc:
            rows.append(f"generated_offsets=读取失败: {exc}")
        try:
            from tools.game_data import manifest, bundle_root
            rows.append('game_data_directory=' + str(bundle_root()))
            rows.append('game_data_version=' + str(manifest().get('data_version', 'legacy')))
        except Exception as exc:
            rows.append(f'game_data=读取失败: {exc}')

        rows.extend(("", "[runtime_context]", json.dumps(
            context, ensure_ascii=False, indent=2, sort_keys=True, default=str)))

        adb_path = str(context.get("adb_path") or "")
        adb_serial = str(context.get("adb_serial") or "")
        package = str(context.get("package") or "")
        if adb_path and Path(adb_path).is_file():
            rows.extend(("", "[adb version]", self._run_command([adb_path, "version"])))
            rows.extend(("", "[adb devices -l]",
                         self._run_command([adb_path, "devices", "-l"])))
            rows.extend(("", "[adb forward --list]",
                         self._run_command([adb_path, "forward", "--list"])))
            target = [adb_path]
            if adb_serial:
                target += ["-s", adb_serial]
            rows.extend(("", "[device abi]", self._run_command(
                target + ["shell", "getprop", "ro.product.cpu.abilist"])))
            if package:
                package_dump = self._run_command(
                    target + ["shell", "dumpsys", "package", package])
                selected = [line.strip() for line in package_dump.splitlines()
                            if any(key in line for key in (
                                "exit=", "versionName=", "versionCode=",
                                "primaryCpuAbi=", "secondaryCpuAbi="))]
                rows.extend(("", f"[game package {package}]",
                             "\n".join(selected) or "(未提取到版本字段)"))
        else:
            rows.extend(("", "[adb]", "尚未选择可用的 adb.exe"))
        return "\n".join(rows) + "\n"

    def append_environment_snapshot(self, context: dict | None = None) -> None:
        self.emit('info', 'diagnostics.environment', '环境诊断快照')
        for line in self.diagnostic_report(context).splitlines():
            self.emit('info', 'diagnostics.environment', line, limit=False)

    def build_package(self, output_path: Path | str | None = None, *, context: dict | None = None) -> Path:
        self._sink.flush()
        if output_path is None:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            output_path = (
                self.log_root
                / f"{PRODUCT_NAME}_{VERSION_LABEL}_diagnostics_{stamp}.zip")
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        context = self._context() if context is None else context
        parts = self._session_bytes()
        destination = self._retention.output(output, on_published=lambda: self.log('诊断日志包已生成:', output))
        with destination as target, zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            with archive.open('session.jsonl', 'w', force_zip64=True) as session:
                for part in parts:
                    session.write(part)
            archive.writestr('session.log', self._rendered_session_text(parts))
            if self.fault_path.is_file() and self.fault_path.stat().st_size:
                archive.write(self.fault_path, "fault.log")
            archive.writestr("diagnostics.txt", self.diagnostic_report(context))
            archive.writestr(
                "runtime_context.json",
                json.dumps(context, ensure_ascii=False, indent=2,
                           sort_keys=True, default=str) + "\n",
            )
            archive.writestr("error_summary.json", json.dumps(
                {'sessionId': self.session_id, 'counts': self.error_counts(50),
                 'log': self.summary()}, ensure_ascii=False, indent=2) + "\n")
            try:
                from tools.enemy_health import game_structs
                offsets = Path(game_structs.__file__).with_name("generated_offsets.json")
                from tools.game_data import offset_path, bundle_root
                offsets = offset_path('android_arm64') or offsets
                if offsets.is_file():
                    archive.write(offsets, "generated_offsets.json")
                data_directory = bundle_root()
                if data_directory:
                    archive.write(data_directory / 'manifest.json', 'game_data_manifest.json')
            except Exception as exc:
                if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                    raise
                archive.writestr('bundle_assets_error.txt',
                                 f'{type(exc).__name__}: {exc}\n')
        return output

    def close(self) -> None:
        with self._records_lock:
            if self._closed:
                return
            self._closed = True
        remove_stdlib_bridge(self._bridge)
        if self._fault_stream is not None:
            try:
                import faulthandler
                faulthandler.disable()
            except (RuntimeError, ValueError):
                pass
        self._sink.close()
        if self._fault_stream is not None:
            try:
                self._fault_stream.close()
            except OSError:
                pass
            self._fault_stream = None
        self._retention.release(self.log_path.name, self.fault_path.name)


class DiagnosticLogWindow(QWidget):
    """测试版的独立实时日志窗口；普通关闭只隐藏，主程序退出时销毁。"""

    def __init__(self, manager: DiagnosticLogManager, parent=None) -> None:
        super().__init__(parent, Qt.Window)
        self.manager = manager
        self._allow_close = False
        self.setWindowTitle(
            f"ArknightsTimeline {VERSION_LABEL} 测试版诊断日志")
        self.resize(960, 600)
        self.setMinimumSize(700, 420)

        layout = QVBoxLayout(self)
        title = QLabel(f"ArknightsTimeline {VERSION_LABEL} · 测试版诊断日志")
        title.setObjectName("DiagnosticLogTitle")
        title.setStyleSheet("font-size:18px;font-weight:600;")
        layout.addWidget(title)
        intro = QLabel(
            "此窗口实时记录扫描、ADB、内存通道和异常信息。关闭窗口只会隐藏日志，"
            "不会停止记录。遇到问题后点击“一键打包日志”并发送生成的 ZIP。")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.path_label = QLabel(f"会话日志：{manager.log_path}")
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.path_label)

        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(10_000)
        self.output.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.output.setStyleSheet("font-family:Consolas, 'Microsoft YaHei UI', monospace;")
        existing = manager.snapshot_lines()
        if existing:
            self.output.setPlainText("\n".join(existing))
            self.output.moveCursor(QTextCursor.MoveOperation.End)
        manager.line_added.connect(self.output.appendPlainText)
        layout.addWidget(self.output, 1)

        buttons = QHBoxLayout()
        package_button = QPushButton("一键打包日志")
        package_button.setProperty("buttonRole", "primary")
        package_button.clicked.connect(self._build_package)
        buttons.addWidget(package_button)
        refresh_button = QPushButton("刷新环境信息")
        refresh_button.clicked.connect(self._refresh_environment)
        buttons.addWidget(refresh_button)
        folder_button = QPushButton("打开日志目录")
        folder_button.clicked.connect(self._open_folder)
        buttons.addWidget(folder_button)
        clear_button = QPushButton("清空显示")
        clear_button.clicked.connect(self.output.clear)
        buttons.addWidget(clear_button)
        buttons.addStretch(1)
        hide_button = QPushButton("隐藏窗口")
        hide_button.clicked.connect(self.hide)
        buttons.addWidget(hide_button)
        layout.addLayout(buttons)

    def _build_package(self) -> None:
        try:
            path = self.manager.build_package()
        except Exception as exc:
            self.manager.log("打包诊断日志失败:", type(exc).__name__, exc)
            QMessageBox.critical(self, "打包失败", str(exc))
            return
        QMessageBox.information(
            self, "日志已打包", f"诊断日志包已生成：\n{path}\n\n请把该 ZIP 发给开发者。")

    def _refresh_environment(self) -> None:
        threading.Thread(
            target=self.manager.append_environment_snapshot,
            name="DiagnosticSnapshot", daemon=True,
        ).start()

    def _open_folder(self) -> None:
        try:
            if os.name == "nt":
                os.startfile(str(self.manager.log_root))
            else:
                subprocess.Popen(["xdg-open", str(self.manager.log_root)])
        except OSError as exc:
            QMessageBox.warning(self, "无法打开目录", str(exc))

    def shutdown(self) -> None:
        self._allow_close = True
        self.close()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._allow_close:
            event.accept()
        else:
            event.ignore()
            self.hide()
