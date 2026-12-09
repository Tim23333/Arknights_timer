"""Wallpaper history metadata and shared original/display/thumbnail references."""
from __future__ import annotations

import hashlib
import io
import logging
import re
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ..storage_paths import data_root
from ..errors import StorageError
from .art_library import ArtLibrary, legacy_database


MAX_UPLOAD = 20 * 1024 * 1024
HISTORY_LIMIT = 10
DEFAULT_OPACITY = 35
MAX_PIXELS = 32_000_000
FORMATS = ("PNG", "JPEG", "WEBP", "BMP", "GIF")
NAMESPACE = "backgrounds"
_LOG = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS background_wallpapers (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, used INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS background_wallpapers_recent ON background_wallpapers(used DESC);
CREATE TABLE IF NOT EXISTS background_appearance (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    current TEXT REFERENCES background_wallpapers(id),
    opacity INTEGER NOT NULL CHECK(opacity BETWEEN 0 AND 100)
);
"""


def _images(raw: bytes) -> tuple[bytes, bytes]:
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(raw), formats=FORMATS) as source:
            if source.width * source.height > MAX_PIXELS:
                raise ValueError("背景图片像素过多")
            # The first frame is sufficient for a static workspace background.
            image = ImageOps.exif_transpose(source)
            image.thumbnail((3840, 3840), Image.Resampling.LANCZOS)
            image = image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
            image.info.clear()
            full, thumb = io.BytesIO(), io.BytesIO()
            image.save(full, "WEBP", quality=90, method=4)
            image.thumbnail((384, 256), Image.Resampling.LANCZOS)
            image.save(thumb, "WEBP", quality=80)
            return full.getvalue(), thumb.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValueError("无法读取背景图片，请选择有效的 PNG、JPG、WebP、BMP 或 GIF 文件") from error


def _item(row: tuple[str, str]) -> dict:
    ident, name = row
    url = f"/api/background/image?id={ident}"
    return {"id": ident, "name": name, "url": url, "thumbnail": f"{url}&variant=thumbnail"}


class BackgroundLibrary:
    def __init__(self, root: Path | None = None, *, art_root: Path | None = None) -> None:
        self._file = (Path(root) if root is not None else data_root() / "backgrounds") / "library.sqlite3"
        self.art = ArtLibrary(art_root if art_root is not None else (Path(root) / "art" if root is not None else None))
        self._lock = threading.Lock()
        self._ready = False

    def initialize(self) -> None:
        with self._lock:
            if self._file.is_file() or self.art.file.is_file():
                self._initialize()

    def _initialize(self) -> None:
        if self._ready:
            return
        with self.art.transaction() as db:
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)
            self._migrate(db)
            db.execute("INSERT OR IGNORE INTO background_appearance VALUES (1, NULL, ?)", (DEFAULT_OPACITY,))
        self._ready = True

    @contextmanager
    def _connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        self._initialize()
        with (self.art.transaction() if write else self.art.reader()) as db:
            yield db

    def _migrate(self, db: sqlite3.Connection) -> None:
        if not self._file.is_file() or self.art.migrated(db, NAMESPACE, self._file):
            return
        try:
            with legacy_database(self._file) as old:
                rows = old.execute("SELECT id,name,used,image,thumbnail FROM wallpapers ORDER BY used DESC").fetchall()
                appearance = old.execute("SELECT singleton,current,opacity FROM appearance").fetchall()
                for ident, name, used, raw, thumb in rows:
                    db.execute("INSERT INTO background_wallpapers VALUES (?,?,?)", (ident, name, used))
                    # Earlier versions retained only WebP display bytes. They
                    # remain the exact available original during migration.
                    self.art.put(db, NAMESPACE, ident, raw, "image/webp")
                    self.art.put(db, NAMESPACE, ident, raw, "image/webp", variant="display")
                    self.art.put(db, NAMESPACE, ident, thumb, "image/webp", variant="thumbnail", thumbnail=True)
                    if (self.art.read(db, NAMESPACE, ident)[1] != raw or
                            self.art.read(db, NAMESPACE, ident, variant="thumbnail")[1] != thumb):
                        raise ValueError("旧背景文件迁移校验失败")
                db.executemany("INSERT INTO background_appearance VALUES (?,?,?)", appearance)
                if (db.execute("SELECT id,name,used FROM background_wallpapers ORDER BY used DESC").fetchall() !=
                        [row[:3] for row in rows] or db.execute(
                            "SELECT singleton,current,opacity FROM background_appearance").fetchall() != appearance):
                    raise ValueError("旧背景配置迁移校验失败")
                self.art.finish_migration(db, NAMESPACE, self._file)
                _LOG.info("背景库迁移完成", extra={"evt": "art.migration", "resource_count": len(rows)})
        except (sqlite3.Error, OSError, ValueError, StorageError) as error:
            code = error.code if isinstance(error, StorageError) else "STORAGE.MIGRATION_FAILED"
            _LOG.exception("背景迁移失败，可重试", extra={"code": code, "evt": "art.migration"})
            raise StorageError(code, "背景资源迁移失败，原资源库已保留") from error

    @staticmethod
    def _state(db: sqlite3.Connection, history: bool) -> dict:
        row = db.execute(
            "SELECT opacity, background_wallpapers.id, background_wallpapers.name FROM background_appearance "
            "LEFT JOIN background_wallpapers ON current = background_wallpapers.id WHERE singleton = 1"
        ).fetchone()
        opacity, ident, name = row or (DEFAULT_OPACITY, None, None)
        result = {"opacity": opacity, "current": _item((ident, name)) if ident else None}
        if history:
            rows = db.execute("SELECT id, name FROM background_wallpapers ORDER BY used DESC LIMIT ?", (HISTORY_LIMIT,))
            result["history"] = [_item(row) for row in rows]
        return result

    def state(self, *, history: bool = False) -> dict:
        with self._lock:
            if self._file.is_file() or self.art.file.is_file():
                with self._connect() as db:
                    return self._state(db, history)
        result = {"current": None, "opacity": DEFAULT_OPACITY}
        if history:
            result["history"] = []
        return result

    def upload(self, name: str, raw: bytes) -> dict:
        if not 0 < len(raw) <= MAX_UPLOAD:
            raise ValueError("背景图片为空或超过 20 MB")
        clean = re.split(r"[/\\]", name)[-1].strip()[:160] or "背景图片"
        full, thumb = _images(raw)
        ident = hashlib.sha256(full).hexdigest()
        with self._lock:
            with self._connect(write=True) as db:
                db.execute(
                    "INSERT INTO background_wallpapers VALUES (?, ?, (SELECT COALESCE(MAX(used), 0) + 1 FROM background_wallpapers)) "
                    "ON CONFLICT(id) DO UPDATE SET used = excluded.used",
                    (ident, clean),
                )
                self.art.put(db, NAMESPACE, ident, raw, _image_mime(raw))
                self.art.put(db, NAMESPACE, ident, full, "image/webp", variant="display")
                self.art.put(db, NAMESPACE, ident, thumb, "image/webp", variant="thumbnail", thumbnail=True)
                db.execute("UPDATE background_appearance SET current = ? WHERE singleton = 1", (ident,))
                expired = db.execute("SELECT id FROM background_wallpapers ORDER BY used DESC LIMIT -1 OFFSET ?",
                                     (HISTORY_LIMIT,)).fetchall()
                for expired_id, in expired:
                    db.execute("DELETE FROM background_wallpapers WHERE id=?", (expired_id,))
                    self.art.remove(db, NAMESPACE, expired_id)
                return self._state(db, True)

    def update(self, body: dict) -> dict:
        action = body.get("action")
        opacity, ident = body.get("opacity"), body.get("id")
        if action == "select":
            if not isinstance(ident, str) or not re.fullmatch(r"[a-f0-9]{64}", ident):
                raise ValueError("背景图片标识无效")
        elif action == "opacity":
            if type(opacity) is not int or not 0 <= opacity <= 100:
                raise ValueError("透明度必须为 0 到 100 的整数")
        elif action != "reset":
            raise ValueError("未知的背景图片操作")

        with self._lock:
            if action == "select" and not (self._file.is_file() or self.art.file.is_file()):
                raise LookupError("历史背景图片已移除")
            with self._connect(write=True) as db:
                if action == "select":
                    selected = db.execute(
                        "UPDATE background_wallpapers SET used = (SELECT MAX(used) + 1 FROM background_wallpapers) WHERE id = ?",
                        (ident,),
                    )
                    if not selected.rowcount:
                        raise LookupError("历史背景图片已移除")
                    db.execute("UPDATE background_appearance SET current = ? WHERE singleton = 1", (ident,))
                elif action == "opacity":
                    db.execute("UPDATE background_appearance SET opacity = ? WHERE singleton = 1", (opacity,))
                else:
                    db.execute("UPDATE background_appearance SET current = NULL, opacity = ? WHERE singleton = 1", (DEFAULT_OPACITY,))
                return self._state(db, True)

    def image(self, ident: str, *, thumbnail: bool = False) -> bytes:
        if not re.fullmatch(r"[a-f0-9]{64}", ident):
            raise LookupError("背景图片不存在")
        with self._lock:
            if self._file.is_file() or self.art.file.is_file():
                with self._connect() as db:
                    return self.art.read(db, NAMESPACE, ident, variant="thumbnail" if thumbnail else "display")[1]
        raise LookupError("背景图片不存在")

    def original(self, ident: str) -> bytes:
        if not re.fullmatch(r"[a-f0-9]{64}", ident):
            raise LookupError("背景图片不存在")
        with self._lock, self._connect() as db:
            return self.art.read(db, NAMESPACE, ident)[1]


def _image_mime(raw: bytes) -> str:
    from PIL import Image
    with Image.open(io.BytesIO(raw), formats=FORMATS) as image:
        return Image.MIME[image.format]
