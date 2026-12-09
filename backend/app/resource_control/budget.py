"""Atomic admission before allocation, including in-flight reservations."""
from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
import os
import shutil
import stat
import threading


class BudgetExceeded(ValueError):
    """No work was accepted; callers may retry after releasing resources."""

    code = 'UI.CAPACITY_EXCEEDED'


class StorageCapacityExceeded(BudgetExceeded):
    """Persistent capacity needs user action before the request can succeed."""

    code = 'STORAGE.CAPACITY_EXCEEDED'


class Reservation(AbstractContextManager):
    def __init__(self, budget: ByteBudget, size: int) -> None:
        self._budget, self.size, self._released = budget, size, False

    def resize(self, size: int) -> None:
        if type(size) is not int or size < 0:
            raise ValueError('资源预留大小无效')
        with self._budget._lock:
            if self._released:
                raise RuntimeError('资源预留已释放')
            self._budget._change(size - self.size)
            self.size = size

    def release(self) -> None:
        with self._budget._lock:
            if not self._released:
                self._budget._used -= self.size
                self._released = True

    def __exit__(self, *args) -> None:
        self.release()


class ByteBudget:
    def __init__(self, limit: int, *, name: str = '资源') -> None:
        if type(limit) is not int or limit < 1:
            raise ValueError('资源预算无效')
        self.limit, self.name = limit, name
        self._used = self._peak = self._rejected = 0
        self._lock = threading.RLock()

    def _change(self, delta: int) -> None:
        if self._used + delta > self.limit:
            self._rejected += 1
            raise BudgetExceeded(f'{self.name}预算不足，请稍后重试或调整预算')
        self._used += delta
        self._peak = max(self._peak, self._used)

    def reserve(self, size: int) -> Reservation:
        if type(size) is not int or size < 0:
            raise ValueError('资源预留大小无效')
        with self._lock:
            self._change(size)
            return Reservation(self, size)

    def stats(self) -> dict:
        with self._lock:
            return {'limit': self.limit, 'reserved': self._used,
                    'peak': self._peak, 'rejected': self._rejected}


def directory_bytes(root: Path) -> int:
    """Count actual regular files; do not follow managed-tree links."""
    try:
        info = root.lstat()
    except FileNotFoundError:
        return 0
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise ValueError('受管理存储含有链接，无法安全核算')
    if stat.S_ISREG(info.st_mode):
        return info.st_size
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('受管理存储类型无效')
    total, pending = 0, [root]
    while pending:
        path = pending.pop()
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError('受管理存储含有链接，无法安全核算')
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    try:
                        item = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # A finished transaction may remove its journal concurrently.
                    if stat.S_ISLNK(item.st_mode) or getattr(item, 'st_file_attributes', 0) & 0x400:
                        raise ValueError('受管理存储含有链接，无法安全核算')
                    if stat.S_ISDIR(item.st_mode):
                        pending.append(Path(entry.path))
                    elif stat.S_ISREG(item.st_mode):
                        total += item.st_size
                    else:
                        raise ValueError('受管理存储类型无效')
        except FileNotFoundError:
            continue
    return total


class DirectoryQuota:
    """One process owner serializes domain admission; OS errors remain authoritative."""
    def __init__(self, root: Path, limit: int, *, free_margin: int = 1024**3) -> None:
        self.root, self.limit, self.free_margin = root, limit, free_margin
        self._reserved = 0
        self._lock = threading.RLock()

    def reserve(self, size: int):
        if type(size) is not int or size < 0:
            raise ValueError('存储预留大小无效')
        with self._lock:
            used = directory_bytes(self.root)
            target = self.root
            while not target.exists():
                target = target.parent
            free = shutil.disk_usage(target).free
            if used + self._reserved + size > self.limit or free - self._reserved - size < self.free_margin:
                raise StorageCapacityExceeded('存储空间或资源配额不足，现有数据保持可用')
            self._reserved += size
        quota = self

        class Hold(AbstractContextManager):
            released = False

            def __exit__(self, *args):
                with quota._lock:
                    if not self.released:
                        quota._reserved -= size
                        self.released = True

        return Hold()

    def stats(self) -> dict:
        with self._lock:
            return {'limit': self.limit, 'used': directory_bytes(self.root),
                    'reserved': self._reserved, 'freeMargin': self.free_margin}
