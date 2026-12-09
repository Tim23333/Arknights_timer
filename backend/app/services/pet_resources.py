"""Independent breeze configuration, backed by shared portable media files."""
import json
import logging
import platform
import sqlite3
from threading import Lock
import time
from pathlib import Path
from uuid import uuid4

from ..storage_paths import data_root
from ..errors import StorageError
from ..version import VERSION
from .art_library import ArtLibrary, legacy_database
from .resource_paths import plugin_resources_root
from .pet_validation import decode_media, normalize_frame, normalize_item_frames, validate_tree

MIB = 1024 * 1024
_LOG = logging.getLogger(__name__)
NAMESPACE = "plugins/breeze"
JSON = "application/json; charset=utf-8"
WIDGET_VERSION = "0.4.2"
LIMITS = {"import-legacy.json": 50 * MIB, "roles.json": 30 * MIB, "audio.json": 8 * MIB, "bubble-img-upload.json": 10 * MIB,
          "bubble.json": 512 * 1024, "usage-settings.json": 256 * 1024, "size.json": 8192,
          "role-pin.json": 8192, "role-delete.json": 8192}
PRESETS = {
    "ya1": ("小黄鸭·按下", "Ya1.mp3"), "ya2": ("小黄鸭·松开", "Ya2.mp3"),
    "d1": ("音效1·按下", "D1.mp3"), "d2": ("音效1·松开", "D2.mp3"),
}
GROUPS = {"duck": ("小黄鸭", "ya1", "ya2"), "fx1": ("音效1", "d1", "d2")}
SIZE = dict(scale=1, sound=True, vol=.9, soundSet="duck", bubbleOn=True, pressOn=True,
            scrollGapOn=False, scrollGapPx=17, menuBtnHide=False)


def now() -> int:
    return time.time_ns() // 1_000_000


def title(value: object, fallback: str, limit: int = 40) -> str:
    if value is not None and not isinstance(value, str):
        raise ValueError("名称必须为文字")
    return (value or "").strip()[:limit] or fallback


def _stored_json(raw: str):
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise StorageError("STORAGE.READ_FAILED", "桌宠资源库中的记录不可读") from error


def doc(db: sqlite3.Connection, key: str, fallback: object = None):
    row = db.execute("SELECT value FROM docs WHERE key=?", (key,)).fetchone()
    if not row:
        return fallback
    value = _stored_json(row[0])
    if key != "defaultRolePin" and not isinstance(value, dict):
        raise StorageError("STORAGE.READ_FAILED", "桌宠配置记录无效")
    return value


def put_doc(db: sqlite3.Connection, key: str, value: object) -> None:
    db.execute("INSERT OR REPLACE INTO docs VALUES (?,?)", (key, json.dumps(value, ensure_ascii=False, allow_nan=False)))


def listed(db: sqlite3.Connection, kind: str) -> list[dict]:
    items = [_stored_json(row[0]) for row in db.execute("SELECT meta FROM media WHERE kind=? ORDER BY rowid", (kind,))]
    if any(not isinstance(item, dict) or not isinstance(item.get("id"), str) for item in items):
        raise StorageError("STORAGE.READ_FAILED", "桌宠资源记录无效")
    return items


def put_media(db: sqlite3.Connection, kind: str, row: dict, mime: str = "", data: bytes = b"", *, art: ArtLibrary) -> None:
    count = db.execute("SELECT COUNT(*) FROM media").fetchone()[0]
    size = db.execute("SELECT COALESCE(SUM(o.size),0) FROM art.refs r JOIN art.objects o ON o.hash=r.hash "
                      "WHERE r.namespace=?", (NAMESPACE,)).fetchone()[0]
    if count >= 2048 or size + len(data) > 256 * MIB:
        raise ValueError("桌宠资源库已满")
    db.execute("INSERT INTO media VALUES (?,?,?,?)", (row["id"], kind, json.dumps(row, ensure_ascii=False), mime))
    if data:
        art.put(db, NAMESPACE, kind + "/" + row["id"], data, mime)


def change_media(db: sqlite3.Connection, kind: str, row: dict) -> None:
    db.execute("UPDATE media SET meta=? WHERE kind=? AND id=?", (json.dumps(row, ensure_ascii=False), kind, row["id"]))


def blob(db: sqlite3.Connection, kind: str, ident: str, art: ArtLibrary) -> tuple:
    row = db.execute("SELECT mime FROM media WHERE kind=? AND id=?", (kind, ident)).fetchone()
    if not row:
        raise LookupError("资源不存在")
    _, raw = art.read(db, NAMESPACE, kind + "/" + ident)
    return 200, raw, row[0]


def new_id(prefix: str) -> str:
    return prefix + "_" + uuid4().hex


def json_result(payload: dict) -> tuple:
    return 200, payload, JSON


class PetResources:
    def __init__(self, assets: Path | None = None, root: Path | None = None, *,
                 art_root: Path | None = None, plugin_resource_root: Path | None = None) -> None:
        # Explicit legacy asset_dir remains supported for isolated older callers.
        self.assets = (Path(plugin_resource_root) if plugin_resource_root is not None else
                       (Path(assets) / "assets" if assets is not None else plugin_resources_root("breeze")))
        self.root = Path(root) / "plugins" / "breeze" if root is not None else data_root() / "plugins" / "breeze"
        self._legacy = (Path(root) if root is not None else data_root() / "pet") / "resources.sqlite3"
        self.art = ArtLibrary(art_root if art_root is not None else (Path(root) / "art" if root is not None else None))
        self._initialize_lock = Lock()
        self._metadata_file = self.root / "resources.sqlite3"
        self._ready = False

    def initialize(self) -> None:
        with self._initialize_lock:
            if self._ready:
                return
            with self.art.transaction(self._metadata_file) as db:
                db.execute("CREATE TABLE IF NOT EXISTS docs(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
                db.execute("CREATE TABLE IF NOT EXISTS media(id TEXT PRIMARY KEY,kind TEXT,meta TEXT,mime TEXT)")
                self._migrate(db)
            self._ready = True

    def _migrate(self, db: sqlite3.Connection) -> None:
        if not self._legacy.is_file() or self.art.migrated(db, NAMESPACE, self._legacy):
            return
        try:
            with legacy_database(self._legacy) as old:
                docs = old.execute("SELECT key,value FROM docs ORDER BY rowid").fetchall()
                rows = old.execute("SELECT id,kind,meta,mime,data FROM media ORDER BY rowid").fetchall()
                for key, value in docs:
                    _stored_json(value)
                    db.execute("INSERT INTO docs VALUES (?,?)", (key, value))
                for ident, kind, meta, mime, raw in rows:
                    parsed = _stored_json(meta)
                    if not isinstance(parsed, dict) or parsed.get("id") != ident:
                        raise ValueError("旧桌宠资源 ID 无效")
                    db.execute("INSERT INTO media VALUES (?,?,?,?)", (ident, kind, meta, mime))
                    if raw:
                        self.art.put(db, NAMESPACE, kind + "/" + ident, raw, mime)
                        if self.art.read(db, NAMESPACE, kind + "/" + ident)[1] != raw:
                            raise ValueError("旧桌宠资源迁移校验失败")
                if db.execute("SELECT key,value FROM docs ORDER BY rowid").fetchall() != docs or db.execute(
                        "SELECT id,kind,meta,mime FROM media ORDER BY rowid").fetchall() != [row[:4] for row in rows]:
                    raise ValueError("旧桌宠配置迁移校验失败")
                self.art.finish_migration(db, NAMESPACE, self._legacy)
                _LOG.info("桌宠配置与资源迁移完成", extra={"evt": "art.migration", "resource_count": len(rows)})
        except (sqlite3.Error, OSError, ValueError, StorageError) as error:
            code = error.code if isinstance(error, StorageError) else "STORAGE.MIGRATION_FAILED"
            _LOG.exception("桌宠迁移失败，可重试", extra={"code": code, "evt": "art.migration"})
            raise StorageError(code, "桌宠资源迁移失败，原资源库已保留") from error

    def _remove(self, db: sqlite3.Connection, kind: str, ident: str) -> bool:
        deleted = db.execute("DELETE FROM media WHERE kind=? AND id=?", (kind, ident)).rowcount
        self.art.remove(db, NAMESPACE, kind + "/" + ident)
        return bool(deleted)

    def handle(self, route: str, query: dict, body: dict | None) -> tuple:
        if route == "about.json" and body is None:
            return json_result(dict(ok=True, desktopPet="小微风", widgetVersion=WIDGET_VERSION,
                                    timelineVersion=VERSION, runtime=platform.python_version(),
                                    platform=platform.system(), storage="data/art/library.sqlite3"))
        if route not in LIMITS and route not in {
                "status.json", "image.png", "role-image.png", "audio-fragment", "audio-fragment.wav",
                "sound/press.mp3", "sound/release.mp3", "bubble-imgs.json", "bubble-img.png"}:
            raise LookupError("未知桌宠接口")
        if body is not None and route not in LIMITS:
            raise ValueError("此接口只支持读取")
        self.initialize()
        connection = self.art.reader if body is None else self.art.transaction
        with connection(self._metadata_file) as db:
            if route == "status.json":
                used = self._configured(db)
                return json_result(dict(ok=True, configured=bool(used)))
            if route == "import-legacy.json":
                return self._import_legacy(db, body)
            if route in {"size.json", "usage-settings.json", "bubble.json"}:
                return self._config(db, route, body)
            ident = query.get("id", [""])[0]
            if body is not None:
                ident = body.get("id", "")
                if not isinstance(ident, str) or len(ident) > 128:
                    raise ValueError("资源 ID 无效")
            if route in {"roles.json", "role-delete.json", "role-pin.json", "image.png", "role-image.png"}:
                return self._roles(db, route, ident, body)
            if route in {"bubble-imgs.json", "bubble-img-upload.json", "bubble-img.png"}:
                return self._gallery(db, route, ident, body)
            return self._audio(db, route, ident, query, body)

    def _config(self, db: sqlite3.Connection, route: str, body: dict | None) -> tuple:
        if body is not None:
            validate_tree(body)
        if route == "size.json":
            current = doc(db, route, dict(SIZE))
            if body is None:
                return json_result(dict(current, version=WIDGET_VERSION, versionLabel=WIDGET_VERSION))
            if type(body.get("scale")) not in {int, float} or not .1 <= body["scale"] <= 10:
                raise ValueError("尺寸 scale 无效")
            for key, default in SIZE.items():
                if key not in body:
                    continue
                val = body[key]
                if type(default) is bool and type(val) is not bool:
                    raise ValueError("开关类型错误")
                if key == "vol" and (type(val) not in {int, float} or not 0 <= val <= 1):
                    raise ValueError("音量必须介于 0 和 1")
                if key == "scrollGapPx" and (type(val) not in {int, float} or not 0 <= val <= 1024):
                    raise ValueError("滚动条间距无效")
                if key == "soundSet":
                    val = title(val, "duck", 128)
                current[key] = val
            put_doc(db, route, current)
            return json_result(dict(current, ok=True))
        if route == "usage-settings.json":
            settings = doc(db, route, {"events": {"press": {"vol": 1}}})
            if body is not None:
                if body.get("resetEvents") is True:
                    settings = {"events": {"press": {"vol": 1}}}
                events = body.get("events", {})
                if not isinstance(events, dict):
                    raise ValueError("按压设置无效")
                updates = events.get("press", {})
                if not isinstance(updates, dict):
                    raise ValueError("按压设置无效")
                if "vol" in updates:
                    volume = updates["vol"]
                    if type(volume) not in {int, float} or not 0 <= volume <= 1:
                        raise ValueError("按压音量无效")
                    settings["events"]["press"]["vol"] = volume
                put_doc(db, route, settings)
            return json_result(dict(ok=True, settings=settings))
        if body is not None:
            if not isinstance(body.get("items"), list) or not isinstance(body.get("lib"), list):
                raise ValueError("气泡队列与模块库必须是列表")
            config = dict(body, v=1, tapAdvance=body.get("tapAdvance") is True)
            normalize_item_frames(config["items"])
            if "frames" in config:
                frames = config["frames"]
                if not isinstance(frames, list) or len(frames) > 50 or any(not isinstance(f, dict) for f in frames):
                    raise ValueError("气泡框库无效")
                config["frames"] = [normalize_frame(f, i, now(), new_id("frame")) for i, f in enumerate(frames)
                                    if f.get("id") != "frame_classic"]
                if config.get("defaultFrameId") not in [f.get("id") for f in config["frames"]]:
                    config["defaultFrameId"] = "frame_classic"
            put_doc(db, route, config)
        return json_result(dict(ok=True, config=doc(db, route)))

    def _role_list(self, db: sqlite3.Connection) -> list[dict]:
        base = dict(id="default", name="小微风", createdAt=None, pinnedAt=doc(db, "defaultRolePin", 1), format="png")
        rows = [base, *listed(db, "role")]
        rows.sort(key=lambda row: (row.get("pinnedAt") or 0, row.get("createdAt") or 0), reverse=True)
        return [dict(row, pinned=bool(row["pinnedAt"]), url="/api/pet/" + (
            "image.png" if row["id"] == "default" else "role-image.png?id=" + row["id"])) for row in rows]

    def _roles(self, db: sqlite3.Connection, route: str, ident: str, body: dict | None) -> tuple:
        if route == "image.png" or (route == "role-image.png" and ident == "default"):
            return self._asset(self.assets / "breeze.png", "image/png")
        if route == "role-image.png":
            return blob(db, "role", ident, self.art)
        if body is None and route != "roles.json":
            raise ValueError("需要请求体")
        if body is not None:
            if route == "roles.json":
                mime, data = decode_media(body.get("image"), {"image/png", "image/jpeg", "image/webp", "image/gif"}, 20*MIB)
                fmt = "apng" if mime == "image/png" and body.get("format") == "apng" else mime.split("/", 1)[1]
                row = dict(id=new_id("role"), name=title(body.get("name"), "新角色", 20), format=fmt,
                           createdAt=now(), pinnedAt=None)
                put_media(db, "role", row, mime, data, art=self.art)
            else:
                if ident != "default" and not any(r["id"] == ident for r in listed(db, "role")):
                    raise LookupError("角色不存在")
                if route == "role-delete.json":
                    if ident == "default":
                        raise ValueError("不能删除内置角色")
                    self._remove(db, "role", ident)
                else:
                    stamp = now() if body.get("pinned") is True else None
                    if ident == "default":
                        put_doc(db, "defaultRolePin", stamp)
                    else:
                        row = next(r for r in listed(db, "role") if r["id"] == ident)
                        change_media(db, "role", dict(row, pinnedAt=stamp))
        return json_result(dict(ok=True, roles=self._role_list(db)))

    @staticmethod
    def _asset(path: Path, mime: str) -> tuple:
        if not path.is_file():
            raise LookupError("内置资源不可用")
        return 200, path.read_bytes(), mime

    def _gallery(self, db: sqlite3.Connection, route: str, ident: str, body: dict | None) -> tuple:
        if route == "bubble-img.png":
            return blob(db, "image", ident, self.art)
        if route == "bubble-img-upload.json":
            if not body:
                raise ValueError("需要图库操作")
            if body.get("action") == "upload":
                mime, data = decode_media(body.get("data"), {"image/png", "image/gif"}, 8*MIB)
                row = dict(id=new_id("bimg"), name=title(body.get("name"), ""),
                           format=mime.split("/")[1], createdAt=now())
                put_media(db, "image", row, mime, data, art=self.art)
            elif body.get("action") == "delete":
                if not self._remove(db, "image", ident):
                    raise LookupError("图片不存在")
            else:
                raise ValueError("未知图库操作")
        images = reversed(listed(db, "image"))
        return json_result(dict(ok=True, images=[dict(im, url="/api/pet/bubble-img.png?id=" + im["id"]) for im in images]))

    def _preset_file(self, ident: str) -> Path:
        name = PRESETS[ident][1]
        local = self.assets / "whale-local" / name
        return local if local.is_file() else self.assets / "pet" / Path(name).with_suffix(".wav")

    def _fragment(self, db: sqlite3.Connection, ident: str) -> tuple:
        if ident not in PRESETS:
            return blob(db, "fragment", ident, self.art)
        path = self._preset_file(ident)
        return self._asset(path, "audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav")

    def _audio_list(self, db: sqlite3.Connection) -> dict:
        fragments = [dict(id=key, name=value[0], preset=True) for key, value in PRESETS.items()
                     if self._preset_file(key).is_file()]
        fragments += [dict(row, preset=False) for row in listed(db, "fragment")]
        customs = [dict(row, preset=False, pinned=bool(row.get("pinnedAt"))) for row in listed(db, "group")]
        presets = [dict(id=k, name=n, press=p, release=r, preset=True, pinned=False, pinnedAt=None, createdAt=0)
                   for k, (n, p, r) in GROUPS.items()]
        pinned = sorted((g for g in customs if g["pinned"]), key=lambda g: g["pinnedAt"], reverse=True)
        unpinned = sorted((g for g in customs if not g["pinned"]), key=lambda g: g["createdAt"], reverse=True)
        return dict(ok=True, groups=pinned + presets + unpinned, fragments=fragments)

    def _audio(self, db: sqlite3.Connection, route: str, ident: str, query: dict, body: dict | None) -> tuple:
        if route in {"audio-fragment", "audio-fragment.wav"}:
            return self._fragment(db, ident)
        library = self._audio_list(db)
        if route.startswith("sound/"):
            slot = "press" if route == "sound/press.mp3" else "release"
            group = next((g for g in library["groups"] if g["id"] == query.get("set", ["duck"])[0]), None)
            fragment = group[slot] if group else GROUPS["duck"][1 if slot == "press" else 2]
            return self._fragment(db, fragment) if fragment else (204, b"", "application/octet-stream")
        if body is None:
            return json_result(library)
        action = body.get("action")
        if action == "upload-fragment":
            mime, data = decode_media(body.get("audio"), {"audio/wav"}, 8*MIB)
            row = dict(id=new_id("audio"), name=title(body.get("name"), "未命名音频"), createdAt=now())
            put_media(db, "fragment", row, mime, data, art=self.art)
            return json_result(dict(ok=True, id=row["id"], fragments=self._audio_list(db)["fragments"]))
        if action == "save-group":
            valid = {f["id"] for f in library["fragments"]} | {""}
            fields = {}
            for slot, default in (("press", "ya1"), ("release", "ya2")):
                value = body.get(slot, "")
                if not isinstance(value, str):
                    raise ValueError("音效片段 ID 无效")
                fields[slot] = value if value in valid else default
            fields["name"] = title(body.get("name"), "未命名音效组", 20)
            group = next((g for g in listed(db, "group") if g["id"] == ident), None)
            if group:
                change_media(db, "group", dict(group, **fields))
            else:
                put_media(db, "group", dict(fields, id=new_id("group"), pinnedAt=None, createdAt=now()), art=self.art)
        elif action in ("pin-group", "delete-group"):
            if ident in GROUPS:
                raise ValueError("不能修改内置音效组")
            group = next((g for g in listed(db, "group") if g["id"] == ident), None)
            if not group:
                raise LookupError("音效组不存在")
            if action == "delete-group":
                self._remove(db, "group", ident)
            else:
                change_media(db, "group", dict(group, pinnedAt=now() if body.get("pinned") is True else None))
        elif action == "delete-fragment":
            if ident in PRESETS:
                raise ValueError("不能删除内置片段")
            self._remove(db, "fragment", ident)
            for group in listed(db, "group"):
                changed = False
                for slot, fallback in (("press", "ya1"), ("release", "ya2")):
                    if group[slot] == ident and ident:
                        group[slot] = fallback
                        changed = True
                if changed:
                    change_media(db, "group", group)
        else:
            raise ValueError("未知音效操作")
        return json_result(self._audio_list(db))

    def _import_legacy(self, db: sqlite3.Connection, body: dict | None) -> tuple:
        if body is None or not isinstance(body.get("size"), dict):
            raise ValueError("迁移需要有效的尺寸配置")
        if self._configured(db):
            return 409, dict(ok=False, error="已有桌宠配置"), JSON
        size = dict(body["size"])
        role_id = None
        if body.get("role") is not None:
            role = body["role"]
            if not isinstance(role, dict):
                raise ValueError("角色无效")
            roles = self._roles(db, "roles.json", "", role)[1]["roles"]
            role_id = next(r["id"] for r in roles if r["id"] != "default")
        if body.get("bubble") is not None:
            if (not isinstance(body["bubble"], dict) or
                    len(json.dumps(body["bubble"], ensure_ascii=False).encode()) > LIMITS["bubble.json"]):
                raise ValueError("气泡配置无效")
            self._config(db, "bubble.json", body["bubble"])
        if body.get("audio") is not None:
            audio = body["audio"]
            if not isinstance(audio, dict):
                raise ValueError("音效组无效")
            refs = {"press": "ya1", "release": "ya2"}
            for slot, entry in ((s, audio.get(s)) for s in refs):
                if entry is not None:
                    if not isinstance(entry, dict):
                        raise ValueError("音频片段无效")
                    refs[slot] = self._audio(db, "audio.json", "", {}, dict(entry, action="upload-fragment"))[1]["id"]
            if any(audio.get(slot) is not None for slot in refs):
                groups = self._audio(db, "audio.json", "", {}, dict(refs, action="save-group", name="迁移音效组"))[1]["groups"]
                size["soundSet"] = next(g["id"] for g in groups if not g["preset"])
        self._config(db, "size.json", size)
        return json_result(dict(ok=True, roleId=role_id))

    @staticmethod
    def _configured(db: sqlite3.Connection) -> bool:
        return bool(db.execute("SELECT EXISTS(SELECT 1 FROM docs) OR EXISTS(SELECT 1 FROM media)").fetchone()[0])
