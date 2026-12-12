"""Cross-process single-writer ownership of one normalized runtime data root."""
from __future__ import annotations

from contextlib import AbstractContextManager
import os
from pathlib import Path
import stat


class DataRootBusy(RuntimeError):
    pass


class DataRootOwner(AbstractContextManager):
    def __init__(self, root: Path) -> None:
        self.root, self._stream = root.resolve(), None

    def __enter__(self):
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / '.breeze-data-owner.lock'
        if path.is_symlink() or path.exists() and not path.is_file():
            raise ValueError('数据目录拥有者锁路径无效')
        flags = os.O_CREAT | os.O_RDWR | os.O_APPEND | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        stream = os.fdopen(os.open(path, flags, 0o600), 'a+b')
        try:
            opened = os.fstat(stream.fileno())
            current = path.lstat()
            if (not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode)
                    or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
                raise ValueError('数据目录拥有者锁路径无效')
            if opened.st_size == 0:
                stream.write(b'\0')
                stream.flush()
            stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            stream.close()
            raise DataRootBusy('此数据目录已由另一后台或迁移任务使用') from error
        except BaseException:
            stream.close()
            raise
        self._stream = stream
        return self

    def __exit__(self, *args) -> None:
        if self._stream is None:
            return
        try:
            self._stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self._stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._stream.fileno(), fcntl.LOCK_UN)
        finally:
            self._stream.close()
            self._stream = None
