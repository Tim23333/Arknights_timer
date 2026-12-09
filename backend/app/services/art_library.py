"""Shared, content-addressed media files with transactional owner references.

Files publish atomically before their SQLite references commit. Reclamation
runs on one background worker and coordinates with reader and writer locks.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from threading import Lock, Thread
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from ..errors import StorageError
from ..storage_paths import data_root

_LOG = logging.getLogger(__name__)
_EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
               "image/webp": ".webp", "image/bmp": ".bmp", "audio/wav": ".wav",
               "audio/mpeg": ".mp3"}
_MANAGED = re.compile(r"[a-f0-9]{64}\.(?:png|jpg|gif|webp|bmp|wav|mp3|bin)")
_TEMPORARY = re.compile(_MANAGED.pattern + r"\.[a-f0-9]{32}\.tmp")
_COLLECT_BATCH = 64
_MAX_READ_BYTES = 64 * 1024 * 1024
_COLLECTION_LOCK = Lock()
_COLLECTION_PENDING: dict[Path, ArtLibrary] = {}
_COLLECTION_RUNNING = False
_SCHEMA = """
CREATE TABLE IF NOT EXISTS {prefix}objects (
    hash TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE,
    mime TEXT NOT NULL, size INTEGER NOT NULL CHECK(size > 0)
);
CREATE TABLE IF NOT EXISTS {prefix}refs (
    namespace TEXT NOT NULL, key TEXT NOT NULL, variant TEXT NOT NULL,
    hash TEXT NOT NULL REFERENCES objects(hash),
    PRIMARY KEY(namespace,key,variant)
);
CREATE INDEX IF NOT EXISTS {prefix}refs_by_hash ON refs(hash);
CREATE TABLE IF NOT EXISTS {prefix}migrations (
    namespace TEXT NOT NULL, source TEXT NOT NULL,
    PRIMARY KEY(namespace,source)
);
"""


def _prefix(db: sqlite3.Connection) -> str:
    return "art." if any(row[1] == "art" for row in db.execute("PRAGMA database_list")) else ""


def _collect_pending() -> None:
    global _COLLECTION_RUNNING
    while True:
        with _COLLECTION_LOCK:
            if not _COLLECTION_PENDING:
                _COLLECTION_RUNNING = False
                return
            art = _COLLECTION_PENDING.pop(next(iter(_COLLECTION_PENDING)))
        art.collect()


class ArtLibrary:
    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else data_root() / "art"
        self.file = self.root / "library.sqlite3"
        self._schema_ready = False

    def _schedule_collection(self) -> None:
        global _COLLECTION_RUNNING
        with _COLLECTION_LOCK:
            key = self.root.resolve()
            if len(_COLLECTION_PENDING) >= 32 and key not in _COLLECTION_PENDING:
                _LOG.warning("媒体库回收等待下次提交", extra={"evt": "art.collect"})
                return
            _COLLECTION_PENDING[key] = self
            if not _COLLECTION_RUNNING:
                worker = Thread(target=_collect_pending, name="art-collection", daemon=True)
                try:
                    worker.start()
                except RuntimeError:
                    _COLLECTION_PENDING.pop(key, None)
                    _LOG.exception("媒体回收线程无法启动", extra={"evt": "art.collect"})
                    return
                _COLLECTION_RUNNING = True

    @contextmanager
    def reader(self, metadata_file: Path | None = None) -> Iterator[sqlite3.Connection]:
        """Keep a read transaction open until the caller has read its media files."""
        target = metadata_file or self.file
        with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            if metadata_file is not None:
                db.execute("ATTACH DATABASE ? AS art", (self.file.resolve().as_uri() + "?mode=ro",))
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            with db:
                yield db

    @contextmanager
    def transaction(self, metadata_file: Path | None = None) -> Iterator[sqlite3.Connection]:
        """Optionally include plugin metadata in the same rollback-journal commit."""
        self.root.mkdir(parents=True, exist_ok=True)
        for directory in ("files", "thumbnails"):
            (self.root / directory).mkdir(exist_ok=True)
        target = metadata_file or self.file
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(target, timeout=5)) as db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA journal_mode=DELETE")
                if metadata_file:
                    db.execute("ATTACH DATABASE ? AS art", (str(self.file),))
                    db.execute("PRAGMA art.journal_mode=DELETE")
                if not self._schema_ready:
                    db.executescript(_SCHEMA.format(prefix=_prefix(db)))
                    self._schema_ready = True
                db.execute("BEGIN IMMEDIATE")
                with db:
                    yield db
        except (sqlite3.Error, OSError):
            _LOG.exception("媒体库事务失败", extra={"code": "STORAGE.WRITE_FAILED", "evt": "art.transaction"})
            raise
        finally:
            self._schedule_collection()

    def _path(self, relative: str) -> Path:
        pieces = relative.split("/")
        if len(pieces) != 2 or pieces[0] not in {"files", "thumbnails"} or not _MANAGED.fullmatch(pieces[1]):
            raise StorageError("STORAGE.READ_FAILED", "媒体库文件引用无效")
        path = self.root / relative
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise StorageError("STORAGE.READ_FAILED", "媒体库文件引用越界")
        return path

    def _publish(self, relative: str, raw: bytes) -> None:
        path = self._path(relative)
        if path.exists():
            if path.read_bytes() != raw:
                raise StorageError("STORAGE.READ_FAILED", "媒体库文件校验失败")
            return
        temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
        try:
            with temporary.open("xb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def put(self, db: sqlite3.Connection, namespace: str, key: str, raw: bytes,
            mime: str, *, variant: str = "original", thumbnail: bool = False) -> str:
        if not raw:
            raise ValueError("媒体文件不能为空")
        digest = hashlib.sha256(raw).hexdigest()
        prefix = _prefix(db)
        row = db.execute(f"SELECT path,mime,size FROM {prefix}objects WHERE hash=?", (digest,)).fetchone()
        relative = row[0] if row else ("thumbnails" if thumbnail else "files") + "/" + digest + _EXTENSIONS.get(mime, ".bin")
        self._publish(relative, raw)
        if row and row[2] != len(raw):
            raise StorageError("STORAGE.READ_FAILED", "媒体库元数据校验失败")
        db.execute(f"INSERT OR IGNORE INTO {prefix}objects VALUES (?,?,?,?)", (digest, relative, mime, len(raw)))
        db.execute(f"INSERT INTO {prefix}refs VALUES (?,?,?,?) ON CONFLICT(namespace,key,variant) "
                   "DO UPDATE SET hash=excluded.hash", (namespace, key, variant, digest))
        return digest

    def read(self, db: sqlite3.Connection, namespace: str, key: str, *, variant: str = "original") -> tuple[str, bytes]:
        prefix = _prefix(db)
        row = db.execute(f"SELECT o.mime,o.path,o.hash,o.size FROM {prefix}refs r "
                         f"JOIN {prefix}objects o ON o.hash=r.hash WHERE namespace=? AND key=? AND variant=?",
                         (namespace, key, variant)).fetchone()
        if not row:
            raise LookupError("资源不存在")
        mime, relative, digest, size = row
        if type(size) is not int or not 0 < size <= _MAX_READ_BYTES:
            raise StorageError("STORAGE.READ_FAILED", "媒体库文件大小超出读取范围")
        try:
            with self._path(relative).open("rb") as stream:
                if os.fstat(stream.fileno()).st_size != size:
                    raise StorageError("STORAGE.READ_FAILED", "媒体库文件大小校验失败")
                raw = stream.read(size + 1)
        except OSError as error:
            _LOG.exception("媒体库文件读取失败", extra={"code": "STORAGE.READ_FAILED", "evt": "art.read"})
            raise StorageError("STORAGE.READ_FAILED", "媒体库文件不可读") from error
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
            raise StorageError("STORAGE.READ_FAILED", "媒体库文件校验失败")
        return mime, raw

    @staticmethod
    def remove(db: sqlite3.Connection, namespace: str, key: str) -> None:
        db.execute(f"DELETE FROM {_prefix(db)}refs WHERE namespace=? AND key=?", (namespace, key))

    @staticmethod
    def migrated(db: sqlite3.Connection, namespace: str, source: Path) -> bool:
        # Each namespace owns one fixed legacy filename. Absolute program paths
        # cannot identify a migration in a portable application: moving the whole
        # data tree must not reimport the deliberately retained old database.
        key = "legacy/" + source.name
        prefix = _prefix(db)
        rows = db.execute(f"SELECT source FROM {prefix}migrations WHERE namespace=?", (namespace,)).fetchall()
        if any(row[0] == key for row in rows):
            return True
        old_keys = [row[0] for row in rows if row[0].replace("\\", "/").rsplit("/", 1)[-1] == source.name]
        if not old_keys:
            return False
        # Upgrade completion markers produced by early builds, including a
        # marker whose old absolute program directory no longer exists.
        db.executemany(f"DELETE FROM {prefix}migrations WHERE namespace=? AND source=?",
                       [(namespace, old_key) for old_key in old_keys])
        db.execute(f"INSERT INTO {prefix}migrations VALUES (?,?)", (namespace, key))
        return True

    @staticmethod
    def finish_migration(db: sqlite3.Connection, namespace: str, source: Path) -> None:
        db.execute(f"INSERT INTO {_prefix(db)}migrations VALUES (?,?)", (namespace, "legacy/" + source.name))

    def collect(self) -> None:
        """Recheck each small batch under an exclusive SQLite lock before unlink."""
        if not self.file.is_file():
            return
        try:
            with closing(sqlite3.connect(self.file, timeout=5)) as db:
                db.execute("PRAGMA foreign_keys=ON")
                last = ""
                while True:
                    rows = db.execute("SELECT hash,path FROM objects o WHERE hash>? "
                                      "AND NOT EXISTS (SELECT 1 FROM refs r WHERE r.hash=o.hash) "
                                      "ORDER BY hash LIMIT ?", (last, _COLLECT_BATCH)).fetchall()
                    if not rows:
                        break
                    last = rows[-1][0]
                    with db:
                        db.execute("BEGIN EXCLUSIVE")
                        for digest, relative in rows:
                            deleted = db.execute(
                                "DELETE FROM objects WHERE hash=? AND NOT EXISTS "
                                "(SELECT 1 FROM refs WHERE hash=?)", (digest, digest))
                            if deleted.rowcount:
                                self._path(relative).unlink(missing_ok=True)
                for directory in ("files", "thumbnails"):
                    with os.scandir(self.root / directory) as entries:
                        for entry in entries:
                            relative = directory + "/" + entry.name
                            if (entry.is_file(follow_symlinks=False)
                                    and (_MANAGED.fullmatch(entry.name) or _TEMPORARY.fullmatch(entry.name))
                                    and not db.execute("SELECT 1 FROM objects WHERE path=?", (relative,)).fetchone()):
                                with db:
                                    db.execute("BEGIN EXCLUSIVE")
                                    if not db.execute("SELECT 1 FROM objects WHERE path=?", (relative,)).fetchone():
                                        path = Path(entry.path)
                                        if not path.resolve().is_relative_to(self.root.resolve()):
                                            raise StorageError("STORAGE.READ_FAILED", "媒体库回收路径越界")
                                        path.unlink(missing_ok=True)
        except (sqlite3.Error, OSError, StorageError):
            # The committed references remain authoritative. A locked file or
            # interrupted cleanup is retried by the next transaction.
            _LOG.exception("媒体库回收将在下次访问重试", extra={"code": "STORAGE.WRITE_FAILED", "evt": "art.collect"})


@contextmanager
def legacy_database(file: Path) -> Iterator[sqlite3.Connection]:
    """Read a stable legacy snapshot without modifying or journaling its database."""
    try:
        connection = sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as error:
        raise StorageError("STORAGE.READ_FAILED", "旧媒体库不可读") from error
    with closing(connection) as db:
        try:
            db.execute("BEGIN")
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise StorageError("STORAGE.READ_FAILED", "旧媒体库校验失败")
        except sqlite3.Error as error:
            raise StorageError("STORAGE.READ_FAILED", "旧媒体库不可读") from error
        yield db
