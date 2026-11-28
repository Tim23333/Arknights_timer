"""One structured log format for the whole program.

Every line on disk is a single JSON object (JSON Lines). Humans read a rendered
projection of the same records in the app window, in exported text and in the
support bundle - there is no second format to keep in sync.

Field contract (order fixed, reserved keys never reused by context):
    ts    ISO-8601 local timestamp with milliseconds
    lvl   trace|debug|info|warn|error
    sev   OpenTelemetry severity number (1,5,9,13,17)
    seq   monotonic per-session sequence number
    evt   dotted event name, closed vocabulary per domain
    code  catalog code (see app/errors) or null
    dom   adb|engine|capture|contract|storage|data|ui|null
    sid   session identifier
    th    thread name
    msg   human readable text
    ctx   bounded context object
    exc   {type,msg,stack} on error records, else null

Hot-path rule: callers must not pre-format messages; pass objects in ctx and let
the writer serialize once. Records below the configured level are dropped before
any string work happens.
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from pathlib import Path

LEVELS = ('trace', 'debug', 'info', 'warn', 'error')
LEVEL_ORDER = {name: index for index, name in enumerate(LEVELS)}
# OpenTelemetry log severity numbers: TRACE=1 DEBUG=5 INFO=9 WARN=13 ERROR=17
SEVERITY = {'trace': 1, 'debug': 5, 'info': 9, 'warn': 13, 'error': 17}

MAX_BYTES = 8 * 1024 * 1024
KEEP_BACKUPS = 3
CONTEXT_LIMIT = 24
STRING_LIMIT = 400

_RESERVED = frozenset({'ts', 'lvl', 'sev', 'seq', 'evt', 'code', 'dom',
                       'sid', 'th', 'msg', 'ctx', 'exc'})


def now_iso(timestamp: float | None = None) -> str:
    stamp = time.time() if timestamp is None else timestamp
    local = time.localtime(stamp)
    zone = time.strftime('%z', local)
    if zone and len(zone) == 5:
        zone = f'{zone[:3]}:{zone[3:]}'
    return f'{time.strftime("%Y-%m-%dT%H:%M:%S", local)}.{int((stamp % 1) * 1000):03d}{zone}'


def _short(value) -> object:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    text = str(value)
    return text if len(text) <= STRING_LIMIT else text[:STRING_LIMIT] + '…'


def build_record(*, level: str, event: str, message: str, session_id: str,
                 thread: str, sequence: int, code: str | None = None,
                 domain: str | None = None, context: dict | None = None,
                 exc: dict | None = None, timestamp: float | None = None) -> dict:
    """Assemble one record with the fixed field order."""
    clean: dict[str, object] = {}
    for key, value in (context or {}).items():
        if key in _RESERVED or value is None:
            continue
        if len(clean) >= CONTEXT_LIMIT:
            break
        clean[str(key)[:40]] = _short(value)
    return {
        'ts': now_iso(timestamp),
        'lvl': level,
        'sev': SEVERITY[level],
        'seq': sequence,
        'evt': event,
        'code': code,
        'dom': domain,
        'sid': session_id,
        'th': thread,
        'msg': message,
        'ctx': clean,
        'exc': exc,
    }


# 文本投影的固定列宽：先在模型层对齐，前端/导出/终端看到的是同一列。
CODE_WIDTH = 31     # 最长码 CONTRACT.UNSUPPORTED_BY_SOURCE = 30，留一位
THREAD_WIDTH = 18   # 最长内建线程名 DiagnosticSnapshot = 18


def render(record: dict) -> str:
    """Human projection of a record; the only thing UI and text export show.

    列顺序固定为 时间 │ 级别 │ 码 │ 线程 │ 消息，空码用 ``-`` 占位，
    因此每行消息都从同一列开始，等宽字体下天然对齐。
    """
    stamp = str(record.get('ts', ''))
    if 'T' in stamp:
        stamp = stamp.replace('T', ' ')[:23]
    level = str(record.get('lvl', 'info')).upper().ljust(5)
    code = str(record.get('code') or '-').ljust(CODE_WIDTH)
    thread = str(record.get('th') or '-').ljust(THREAD_WIDTH)
    line = f'{stamp} {level} {code} {thread} {record.get("msg", "")}'.rstrip()
    context = record.get('ctx') or {}
    if context:
        line += ' | ' + ' '.join(f'{key}={value}' for key, value in context.items())
    exc = record.get('exc')
    if exc:
        line += f' | {exc.get("type")}: {exc.get("msg")}'
    return line


class JsonlSink:
    """Append-only JSONL writer with size rotation and drop accounting."""

    def __init__(self, path: Path, *, max_bytes: int = MAX_BYTES,
                 keep: int = KEEP_BACKUPS, retention=None) -> None:
        self.path = Path(path)
        self._max_bytes = max_bytes
        self._keep = keep
        self._retention = retention
        self._lock = threading.RLock()
        self._stream = None
        self._closed = False
        self._bytes = 0
        self.written = 0
        self.dropped = 0
        self.rotations = 0
        self.io_failures = 0
        try:
            self._stream = self._open()
            self._bytes = self._stream.tell()
        except OSError:
            self.io_failures += 1

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return self.path.open('a', encoding='utf-8', errors='backslashreplace', buffering=1, newline='\n')

    def write(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False, separators=(',', ':')) + '\n'
        encoded = line.encode('utf-8', errors='backslashreplace')
        with self._lock:
            if self._closed:
                self.dropped += 1
                return
            try:
                if self._stream is None:
                    self._stream = self._open()
                if self._retention is None:
                    self._stream.write(line)
                else:
                    offset = self._stream.tell()
                    try:
                        with self._retention.growing(self.path.name, offset, offset + len(encoded)):
                            self._stream.write(line)
                    except OSError:
                        # Only this sink writes the session. Undo an incomplete
                        # row or a write rejected during concurrent reconciliation.
                        if self._stream.tell() > offset:
                            self._stream.truncate(offset)
                        raise
                self.written += 1
                self._bytes += len(encoded)
            except (OSError, ValueError):
                self.io_failures += 1
                self.dropped += 1
                if self._stream is not None:
                    try:
                        self._stream.close()
                    except (OSError, ValueError):
                        pass
                    self._stream = None
                return
            if self._bytes >= self._max_bytes:
                self._rotate()

    def _rotate(self) -> None:
        stem = self.path.stem
        try:
            self._stream.close()
            for index in range(self._keep - 1, 0, -1):
                current = self.path.with_name(f'{stem}.{index}.jsonl')
                try:
                    current.replace(self.path.with_name(f'{stem}.{index + 1}.jsonl'))
                except FileNotFoundError:
                    pass
            if self._keep:
                self.path.replace(self.path.with_name(f'{stem}.1.jsonl'))
            else:
                self.path.unlink()
            self.rotations += 1
        except OSError:
            self.io_failures += 1
        # A locked file stays in place. Wait for another full window before
        # trying to rotate again instead of renaming backups on every message.
        self._bytes = 0
        self._stream = None
        try:
            self._stream = self._open()
        except OSError:
            self.io_failures += 1

    def flush(self) -> None:
        with self._lock:
            if self._stream is not None:
                try:
                    self._stream.flush()
                except OSError:
                    self.io_failures += 1

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._stream is None:
                return
            try:
                self._stream.close()
            except OSError:
                self.io_failures += 1
            self._stream = None


class RateLimiter:
    """Deduplicate repeating states without hiding that they happened."""

    def __init__(self, window: float = 20.0, burst: int = 1) -> None:
        self.window = window
        self.burst = max(1, burst)
        self._lock = threading.Lock()
        self._seen: dict[str, list[float]] = {}
        self._suppressed: dict[str, int] = {}

    def allow(self, key: str, now: float) -> tuple[bool, int]:
        with self._lock:
            stamps = [stamp for stamp in self._seen.get(key, ()) if now - stamp < self.window]
            if len(stamps) < self.burst:
                stamps.append(now)
                self._seen[key] = stamps
                suppressed = self._suppressed.pop(key, 0)
                return True, suppressed
            self._seen[key] = stamps
            self._suppressed[key] = self._suppressed.get(key, 0) + 1
            return False, self._suppressed[key]


class TimelineLogger:
    """Level-filtered, rate-limited writer; the only producer of log records."""

    def __init__(self, sink: JsonlSink, session_id: str, *,
                 minimum: str = 'info', limiter: RateLimiter | None = None,
                 clock=time.time) -> None:
        self.sink = sink
        self.session_id = session_id
        self.minimum = minimum if minimum in LEVEL_ORDER else 'info'
        self.limiter = limiter or RateLimiter()
        self._clock = clock
        self._sequence = 0
        self._lock = threading.Lock()
        self.counts: dict[str, int] = {name: 0 for name in LEVELS}
        self.suppressed = 0

    def enabled(self, level: str) -> bool:
        return LEVEL_ORDER.get(level, 9) >= LEVEL_ORDER[self.minimum]

    def emit(self, level: str, event: str, message: str | None = None, *,
             code: str | None = None, domain: str | None = None,
             exc: BaseException | None = None, limit: bool = True, remote_stack: str | None = None,
             **context) -> dict | None:
        if not self.enabled(level):
            return None
        now = self._clock()
        if code and not domain:
            # Domain follows the catalog so records stay groupable without the
            # caller repeating it (and without a second source of truth).
            try:
                from .errors import spec_for
                domain = spec_for(code).domain
            except KeyError:
                domain = None
        if limit and code:
            allowed, suppressed = self.limiter.allow(f'{code}|{event}|{level}', time.monotonic())
            if not allowed:
                with self._lock:
                    self.suppressed += 1
                return None
            if suppressed:
                context['suppressed'] = suppressed
        payload = None
        if remote_stack and level == "error":
            payload = {"type": "JavaScriptError", "msg": message or "", "stack": remote_stack}
        elif exc is not None:
            import traceback
            payload = {
                'type': type(exc).__name__,
                'msg': str(exc)[:STRING_LIMIT],
                'stack': ''.join(traceback.format_exception(
                    type(exc), exc, exc.__traceback__)).rstrip()[:8000],
            }
        with self._lock:
            self._sequence += 1
            record = build_record(
                level=level, event=event, message=message or '',
                session_id=self.session_id, thread=threading.current_thread().name,
                sequence=self._sequence, code=code, domain=domain,
                context=context, exc=payload, timestamp=now)
            self.sink.write(record)
            self.counts[level] = self.counts.get(level, 0) + 1
        return record

    # -- convenience -------------------------------------------------------
    def trace(self, event, message=None, **kw):
        return self.emit('trace', event, message, **kw)

    def debug(self, event, message=None, **kw):
        return self.emit('debug', event, message, **kw)

    def info(self, event, message=None, **kw):
        return self.emit('info', event, message, **kw)

    def warn(self, event, message=None, **kw):
        return self.emit('warn', event, message, **kw)

    def error(self, event, message=None, **kw):
        return self.emit('error', event, message, **kw)

    def failure(self, exc: BaseException, event: str, code: str | None = None,
                **context) -> dict | None:
        """Record an exception with its stack; never swallows."""
        from .errors import code_of
        resolved = code or code_of(exc, 'UI.ACTION_FAILED')
        return self.emit('error', event, str(exc) or type(exc).__name__,
                         code=resolved, exc=exc, **context)

    def legacy(self, *parts) -> dict | None:
        """Old ``log(*parts)`` call sites: text without a code, never limited."""
        message = ' '.join(str(part) for part in parts)
        return self.emit('info', 'app.log', message, limit=False)

    def summary(self) -> dict:
        with self._lock:
            return {'sessionId': self.session_id,
                    'written': self.sink.written, 'dropped': self.sink.dropped,
                    'ioFailures': self.sink.io_failures,
                    'suppressed': self.suppressed, 'rotations': self.sink.rotations,
                    'counts': dict(self.counts), 'minimum': self.minimum}


_STDLIB_LEVELS = {
    logging.DEBUG: 'debug', logging.INFO: 'info',
    logging.WARNING: 'warn', logging.ERROR: 'error', logging.CRITICAL: 'error',
}


class _StdlibHandler(logging.Handler):
    """Forward stdlib logging (used by tools/*) into the structured pipeline."""

    _timeline_bridge = True

    def __init__(self, sink) -> None:
        super().__init__()
        # ``sink`` 必须是拥有 emit() 的边界对象（DiagnosticLogManager），不能是裸
        # logger：直写 logger 会拿到序号却不进内存缓冲，界面里就会出现序号空洞。
        self.sink = sink
        self.active = True
        self.failed_emits = 0

    def emit(self, record: logging.LogRecord) -> None:
        if not self.active:
            return
        try:
            level = _STDLIB_LEVELS.get(record.levelno, 'info')
            message = record.getMessage()
            code = getattr(record, 'code', None)
            event = getattr(record, 'evt', None) or f'log.{record.name}'
            self.sink.emit(
                level, event, message,
                code=code, limit=bool(code),
                logger=record.name, module=record.module, http_status=getattr(record, 'http_status', None),
                systemCode=getattr(record, 'systemCode', None), remote_stack=getattr(record, 'remote_stack', None),
                exc=record.exc_info[1] if record.exc_info else None)
        except Exception:
            # The logging boundary cannot report its own failure through itself.
            self.failed_emits += 1


_BRIDGE_LOCK = threading.RLock()


def install_stdlib_bridge(sink, level: str = 'info') -> _StdlibHandler:
    """Route ``logging.getLogger`` output into the structured file.

    Without this the third-party modules emit to ``lastResort`` (stderr only),
    which loses INFO entirely and cannot be aggregated. ``sink`` must be the
    boundary object that both writes and buffers records (see _StdlibHandler).
    """
    root = logging.getLogger()
    handler = _StdlibHandler(sink)
    handler.setLevel(logging.DEBUG if level == 'trace' else getattr(logging, level.upper(), logging.INFO))
    with _BRIDGE_LOCK:
        previous = [h for h in root.handlers if getattr(h, '_timeline_bridge', False)]
        handler.original_root_level = previous[-1].original_root_level if previous else root.level
        for old in previous:
            old.active = False
        root.addHandler(handler)
        root.setLevel(min(handler.original_root_level, handler.level))
    return handler


def remove_stdlib_bridge(handler: _StdlibHandler) -> None:
    root = logging.getLogger()
    with _BRIDGE_LOCK:
        if handler not in root.handlers:
            return
        root.removeHandler(handler)
        handler.active = False
        remaining = [h for h in root.handlers if getattr(h, '_timeline_bridge', False)]
        if remaining:
            remaining[-1].active = True
            root.setLevel(min(handler.original_root_level, remaining[-1].level))
        else:
            root.setLevel(handler.original_root_level)
        handler.close()


def level_from_env(default: str = 'info') -> str:
    value = os.environ.get('TIMELINE_LOG_LEVEL', '').strip().lower()
    return value if value in LEVEL_ORDER else default
