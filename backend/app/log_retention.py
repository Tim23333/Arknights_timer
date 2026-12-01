"""FIFO retention shared by the session writer and managed diagnostic exports."""
from collections import Counter
from contextlib import contextmanager
import errno
import fnmatch
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
from time import monotonic
import weakref

import psutil

from .version import PRODUCT_NAME


MAX_LOG_BYTES = 300_000_000
_NAMES = ('session_*.jsonl', 'session_*.jsonl.*', 'session_*.log', 'fault_*.log', 'diagnostics_*.zip',
          'ArknightsTimeline_*_diagnostics_*.zip', f'{PRODUCT_NAME}_*_diagnostics_*.zip')
_WRITER = re.compile(
    r'(?:session|fault)_\d{8}_\d{6}_(\d+)(?:_\d+)?\.(?:jsonl|log)'
    r'|session_\d+_(\d+)_desktop\.jsonl'
    r'|(?:diagnostics|session_export)_pending_(\d+)_.+\.(?:zip|log)')


def _managed(name):
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in _NAMES)


def _live_writer(name, mtime_ns, pids):
    match = _WRITER.fullmatch(name)
    if not match:
        return False
    value = next(value for value in match.groups() if value)
    if len(value) > 10 or not 0 < int(value) <= 0x7fffffff:
        return False
    pid = int(value)
    if pid == os.getpid():
        return False  # This process registers the actual open files below.
    if pid not in pids:
        try:
            pids[pid] = psutil.Process(pid).create_time()
        except psutil.NoSuchProcess:
            pids[pid] = None
        except psutil.AccessDenied:
            pids[pid] = 0
    # A recycled PID does not keep an abandoned log alive forever.
    return pids[pid] is not None and pids[pid] <= mtime_ns / 1e9 + 2


class LogRetention:
    _directories = weakref.WeakValueDictionary()
    _registry_lock = threading.Lock()

    @classmethod
    def for_directory(cls, root, limit):
        root = Path(root).resolve()
        with cls._registry_lock:
            policy = cls._directories.get(root)
            if policy is None:
                policy = cls(root, limit)
                cls._directories[root] = policy
            return policy

    def __init__(self, root, limit):
        self.root = root
        self.limit = limit
        self.lock = threading.RLock()
        self.protected = Counter()
        self._pending_extents = {}
        self._credit = 0
        self._dir_stamp = None
        self._expires = 0
        self._check_after_write = False
        self.capacity_evictions = 0
        self.expired_files = 0
        self.cleanup_errors = 0

    def protect(self, *names):
        with self.lock:
            self.protected.update(names)
            self._credit = 0

    def release(self, *names):
        with self.lock:
            for name in names:
                self.protected[name] -= 1
                if not self.protected[name]:
                    del self.protected[name]
            self._credit = 0

    def summary(self):
        with self.lock:
            return {'limitBytes': self.limit, 'expiredFiles': self.expired_files,
                    'capacityEvictions': self.capacity_evictions, 'cleanupErrors': self.cleanup_errors}

    def _scan(self, growth=0, cutoff=None):
        entries = []
        with os.scandir(self.root) as directory:
            for entry in directory:
                if _managed(entry.name):
                    try:
                        # On Windows FindFirstFile can report size zero until an
                        # active writer closes, even after flush. Query the path.
                        info = os.stat(entry.path, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISREG(info.st_mode):
                        entries.append((info.st_mtime_ns, entry.name, info))
        # Growing writers reserve their final extent before releasing the lock.
        # A second scan may already see a partial or complete write on disk.
        total = sum(max(info.st_size, self._pending_extents.get(name, 0))
                    for _, name, info in entries)
        pids = {}
        live = {name for mtime, name, _ in entries if _live_writer(name, mtime, pids)}
        for mtime, name, info in sorted(entries):
            expired = cutoff is not None and mtime < cutoff
            if not expired and total + growth <= self.limit:
                break
            if name in self.protected or name in live:
                continue
            path = self.root / name
            try:
                current = path.lstat()
                if (not stat.S_ISREG(current.st_mode)
                        or (info.st_ino and not os.path.samestat(info, current))
                        or info.st_size != current.st_size
                        or mtime != current.st_mtime_ns):
                    total += max(0, current.st_size - info.st_size)
                    continue
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                self.cleanup_errors += 1
                continue
            else:
                if expired:
                    self.expired_files += 1
                else:
                    self.capacity_evictions += 1
            total -= info.st_size
        # Charge local writers against the same headroom, even when an export and
        # the live log run concurrently. Reconcile external writes periodically.
        self._dir_stamp = self.root.stat().st_mtime_ns
        self._expires = monotonic() + 1
        self._credit = min(self.limit - total, 256 * 1024)
        self._check_after_write = bool(live) or self.limit - total <= 256 * 1024
        return self.limit - total

    def prune(self, *, cutoff=None):
        with self.lock:
            try:
                self._scan(cutoff=cutoff)
            except OSError:
                self._credit = 0
                self.cleanup_errors += 1

    @contextmanager
    def growing(self, name, previous, end):
        size = end - previous
        with self.lock:
            if size > self.limit:
                raise OSError(errno.ENOSPC, '单个日志写入超过诊断日志容量上限')
            if (size > self._credit or monotonic() >= self._expires
                    or self._dir_stamp != self.root.stat().st_mtime_ns):
                if self._scan(size) < size:
                    raise OSError(errno.ENOSPC, '诊断日志配额已满，旧文件正在使用或无法删除')
            self._credit -= size
            self._pending_extents[name] = end
        try:
            yield
        except BaseException:
            with self.lock:
                del self._pending_extents[name]
                self._credit = 0
            raise
        else:
            with self.lock:
                del self._pending_extents[name]
                if self._check_after_write or self.root.stat().st_mtime_ns != self._dir_stamp:
                    if self._scan() < 0:
                        raise OSError(errno.ENOSPC, '并发写入后诊断日志空间不足')

    @contextmanager
    def output(self, path, *, on_published=None):
        """Charge only program-owned exports; atomically publish complete files."""
        path = Path(path)
        if path.parent.resolve() != self.root or not _managed(path.name):
            # Manual exports share the same publish-on-success guarantee. A
            # failed serializer or full disk must leave the user's file intact.
            temp = tempfile.NamedTemporaryFile(mode='w+b', dir=path.parent, delete=False)
            pending = Path(temp.name)
            try:
                with temp:
                    yield temp
                pending.replace(path)
            finally:
                pending.unlink(missing_ok=True)
            if on_published:
                on_published()
            return
        prefix = 'diagnostics' if path.suffix == '.zip' else 'session_export'
        with self.lock:
            temp = tempfile.NamedTemporaryFile(mode='w+b', buffering=0, dir=self.root, delete=False,
                                              prefix=f'{prefix}_pending_{os.getpid()}_', suffix=path.suffix)
            pending = Path(temp.name)
            self.protect(pending.name, path.name)
        try:
            with temp:
                yield _ExportWriter(temp, self)
            with self.lock:
                pending.replace(path)
            if on_published:
                on_published()
        finally:
            with self.lock:
                try:
                    pending.unlink(missing_ok=True)
                finally:
                    self.prune()
                    self.release(pending.name, path.name)


class _ExportWriter:
    """The ZIP writer may seek back to replace headers; only file growth counts."""
    def __init__(self, stream, retention):
        self.stream = stream
        self.retention = retention
        self.extent = 0

    def write(self, data):
        end = self.stream.tell() + len(data)
        if end > self.retention.limit:
            raise OSError(errno.ENOSPC, '单个导出文件超过诊断日志容量上限')
        if end <= self.extent:
            return self.stream.write(data)
        with self.retention.growing(Path(self.stream.name).name, self.extent, end):
            written = self.stream.write(data)
            self.extent = self.stream.tell()
            return written

    def tell(self):
        return self.stream.tell()

    def seek(self, *args):
        return self.stream.seek(*args)

    def flush(self):
        self.stream.flush()
