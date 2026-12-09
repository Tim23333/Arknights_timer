"""Recoverable media migration and reference ownership, using isolated D-drive data."""
import base64
import hashlib
import io
import json
import sqlite3
import shutil
from pathlib import Path
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image

from backend.app.services.art_library import ArtLibrary
from backend.app.services.background_library import BackgroundLibrary, _images
from backend.app.services.pet_resources import PetResources


def picture(fmt="PNG"):
    stream = io.BytesIO()
    Image.new("RGBA" if fmt == "PNG" else "RGB", (24, 24), (30, 80, 90)).save(stream, fmt)
    return stream.getvalue()


def legacy_pet(root, raw):
    root.mkdir(parents=True, exist_ok=True)
    docs = {"size.json": {"scale": 1.5, "soundSet": "group_fixed", "roleId": "role_fixed"},
            "bubble.json": {"items": [{"frameId": "frame_fixed"}], "lib": [],
                            "frames": [{"id": "frame_fixed", "slots": {"big": {"imgId": "image_fixed"}}}]}}
    rows = [("role_fixed", "role", {"id": "role_fixed", "name": "角色", "pinnedAt": 19,
                                   "createdAt": 7, "format": "png"}, "image/png", raw),
            ("image_fixed", "image", {"id": "image_fixed", "name": "图片", "createdAt": 9}, "image/png", raw),
            ("group_fixed", "group", {"id": "group_fixed", "press": "ya1", "release": "", "name": "组合",
                                       "createdAt": 5, "pinnedAt": 8}, "", b"")]
    with closing(sqlite3.connect(root / "resources.sqlite3")) as db, db:
        db.execute("CREATE TABLE docs(key TEXT PRIMARY KEY, value TEXT)")
        db.execute("CREATE TABLE media(id TEXT PRIMARY KEY,kind TEXT,meta TEXT,mime TEXT,data BLOB)")
        db.executemany("INSERT INTO docs VALUES (?,?)", [(key, json.dumps(value)) for key, value in docs.items()])
        db.executemany("INSERT INTO media VALUES (?,?,?,?,?)", [(i, k, json.dumps(m), t, d) for i,k,m,t,d in rows])
    return docs


def test_pet_migration_failure_retry_preserves_ids_bindings_and_original(tmp_path, monkeypatch):
    raw = picture()
    docs = legacy_pet(tmp_path, raw)
    old = (tmp_path / "resources.sqlite3").read_bytes()
    pet = PetResources(root=tmp_path)
    publish = pet.art._publish
    calls = 0
    def fail(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated media publication failure after first file")
        return publish(*args, **kwargs)
    monkeypatch.setattr(pet.art, "_publish", fail)
    with pytest.raises(Exception) as raised:
        pet.handle("roles.json", {}, None)
    assert raised.value.code == "STORAGE.MIGRATION_FAILED"
    pet.art.collect()
    assert not list((pet.art.root / "files").iterdir())
    with closing(sqlite3.connect(pet.art.file)) as db:
        assert db.execute("SELECT count(*) FROM refs").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM migrations").fetchone()[0] == 0
    monkeypatch.setattr(pet.art, "_publish", publish)
    roles = pet.handle("roles.json", {}, None)[1]["roles"]
    assert roles[0]["id"] == "role_fixed"
    assert pet.handle("role-image.png", {"id": ["role_fixed"]}, None)[1] == raw
    assert pet.handle("size.json", {}, None)[1]["roleId"] == "role_fixed"
    assert pet.handle("bubble.json", {}, None)[1]["config"] == docs["bubble.json"]
    assert pet.handle("audio.json", {}, None)[1]["groups"][0]["id"] == "group_fixed"
    assert (tmp_path / "resources.sqlite3").read_bytes() == old
    # A second instance must not reimport deleted references from the retained DB.
    pet.handle("role-delete.json", {}, {"id": "role_fixed"})
    assert len(PetResources(root=tmp_path).handle("roles.json", {}, None)[1]["roles"]) == 1


def test_same_bytes_survive_until_last_reference_and_recover_orphans(tmp_path):
    art = ArtLibrary(tmp_path / "art")
    raw = picture()
    with art.transaction() as db:
        art.put(db, "first", "image", raw, "image/png")
        art.put(db, "second", "image", raw, "image/png")
    paths = list((art.root / "files").iterdir())
    assert len(paths) == 1
    with art.transaction() as db:
        art.remove(db, "first", "image")
    assert paths[0].read_bytes() == raw
    with art.transaction() as db:
        assert art.read(db, "second", "image")[1] == raw
        art.remove(db, "second", "image")
    art.collect()
    assert not paths[0].exists()
    with pytest.raises(ValueError):
        with art.transaction() as db:
            art.put(db, "failed", "image", raw, "image/png")
            raise ValueError("rollback")
    art.collect()
    assert not list((art.root / "files").iterdir())
    orphan = art.root / "files" / ("f" * 64 + ".png")
    orphan.write_bytes(raw)
    ArtLibrary(art.root).collect()
    assert not orphan.exists()


def test_media_get_reuses_committed_schema_without_starting_write_transaction(tmp_path, monkeypatch):
    library = BackgroundLibrary(tmp_path)
    ident = library.upload('wallpaper.png', picture())['current']['id']

    def forbid(*_args, **_kwargs):
        pytest.fail('Existing media GET entered a write transaction')

    monkeypatch.setattr(library.art, 'transaction', forbid)
    assert library.image(ident)
    with closing(sqlite3.connect(library.art.file)) as db:
        plan = db.execute('EXPLAIN QUERY PLAN SELECT 1 FROM refs WHERE hash=?', (ident,)).fetchone()[3]
    assert 'INDEX' in plan and 'SCAN' not in plan


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "GIF", "WEBP", "BMP"])
def test_background_archives_original_format_bytes_and_keeps_display_contract(tmp_path, fmt):
    raw = picture(fmt)
    library = BackgroundLibrary(tmp_path)
    state = library.upload("original." + fmt.lower(), raw)
    ident = state["current"]["id"]
    assert library.original(ident) == raw
    assert library.image(ident) == _images(raw)[0]
    with closing(sqlite3.connect(library.art.file)) as db:
        for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            assert all(column[2].upper() != "BLOB" for column in db.execute(f'PRAGMA table_info("{name}")'))


def test_background_legacy_migration_retry_preserves_selection_order_and_original(tmp_path, monkeypatch):
    raw, thumb = _images(picture())
    ident = hashlib.sha256(raw).hexdigest()
    with closing(sqlite3.connect(tmp_path / "library.sqlite3")) as db, db:
        db.execute("CREATE TABLE wallpapers(id TEXT PRIMARY KEY,name TEXT,used INTEGER,image BLOB,thumbnail BLOB)")
        db.execute("CREATE TABLE appearance(singleton INTEGER PRIMARY KEY,current TEXT,opacity INTEGER)")
        db.execute("INSERT INTO wallpapers VALUES (?,?,?,?,?)", (ident, "旧背景", 72, raw, thumb))
        db.execute("INSERT INTO appearance VALUES (1,?,0)", (ident,))
    old = (tmp_path / "library.sqlite3").read_bytes()
    library = BackgroundLibrary(tmp_path)
    publish = library.art._publish
    monkeypatch.setattr(library.art, "_publish", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(Exception) as raised:
        library.state(history=True)
    assert raised.value.code == "STORAGE.MIGRATION_FAILED"
    monkeypatch.setattr(library.art, "_publish", publish)
    state = library.state(history=True)
    assert state["opacity"] == 0 and state["current"]["id"] == ident
    assert [row["id"] for row in state["history"]] == [ident]
    assert library.original(ident) == raw
    assert library.image(ident, thumbnail=True) == thumb
    assert (tmp_path / "library.sqlite3").read_bytes() == old
    assert BackgroundLibrary(tmp_path).state(history=True) == state


def test_pet_upload_is_shared_with_background_original(tmp_path):
    raw = picture()
    art_root = tmp_path / "art"
    pet = PetResources(root=tmp_path / "pet", art_root=art_root)
    result = pet.handle("roles.json", {}, {"name": "共享", "image": "data:image/png;base64," + base64.b64encode(raw).decode()})
    role = next(r for r in result[1]["roles"] if r["id"] != "default")
    background = BackgroundLibrary(tmp_path / "backgrounds", art_root=art_root)
    ident = background.upload("same.png", raw)["current"]["id"]
    pet.handle("role-delete.json", {}, {"id": role["id"]})
    assert background.original(ident) == raw


def test_corrupt_or_missing_media_returns_storage_code(tmp_path):
    art = ArtLibrary(tmp_path / "art")
    with art.transaction() as db:
        art.put(db, "owner", "image", picture(), "image/png")
    path = next((art.root / "files").iterdir())
    path.write_bytes(b"damaged")
    with pytest.raises(Exception) as raised:
        with art.transaction() as db:
            art.read(db, "owner", "image")
    assert raised.value.code == "STORAGE.READ_FAILED"
    path.unlink()
    with pytest.raises(Exception) as raised:
        with art.transaction() as db:
            art.read(db, "owner", "image")
    assert raised.value.code == "STORAGE.READ_FAILED"


def test_failed_garbage_collection_retries_without_restoring_deleted_reference(tmp_path, monkeypatch):
    art = ArtLibrary(tmp_path / "art")
    with art.transaction() as db:
        art.put(db, "owner", "image", picture(), "image/png")
    path = next((art.root / "files").iterdir())
    unlink = Path.unlink
    def locked(file, *args, **kwargs):
        if file == path:
            raise PermissionError("simulated Windows file lock")
        return unlink(file, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", locked)
    with art.transaction() as db:
        art.remove(db, "owner", "image")
    assert path.exists()
    monkeypatch.setattr(Path, "unlink", unlink)
    with art.transaction() as db:
        with pytest.raises(LookupError):
            art.read(db, "owner", "image")
    art.collect()
    assert not path.exists()


def test_multiple_service_instances_publish_delete_and_collect_without_dangling_references(tmp_path):
    art_root = tmp_path / "art"
    def work(index):
        pet = PetResources(root=tmp_path / f"pet-{index}", art_root=art_root)
        background = BackgroundLibrary(tmp_path / f"background-{index}", art_root=art_root)
        raw = picture()
        for _ in range(4):
            result = pet.handle("roles.json", {}, {"image": "data:image/png;base64," + base64.b64encode(raw).decode()})
            role = next(row for row in result[1]["roles"] if row["id"] != "default")
            ident = background.upload("same.png", raw)["current"]["id"]
            pet.handle("role-delete.json", {}, {"id": role["id"]})
            assert background.original(ident) == raw
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(work, range(4)))
    with closing(sqlite3.connect(art_root / "library.sqlite3")) as db:
        assert db.execute("SELECT count(*) FROM refs r LEFT JOIN objects o ON r.hash=o.hash WHERE o.hash IS NULL").fetchone()[0] == 0
        objects = db.execute("SELECT path,hash,size FROM objects").fetchall()
    for relative, digest, size in objects:
        raw = (art_root / relative).read_bytes()
        assert len(raw) == size and hashlib.sha256(raw).hexdigest() == digest
    assert not list(art_root.rglob("*.tmp"))


@pytest.mark.parametrize("fmt,mime", [("JPEG", "image/jpeg"), ("WEBP", "image/webp"), ("GIF", "image/gif")])
def test_pet_upload_keeps_image_format_metadata_and_bytes(tmp_path, fmt, mime):
    pet = PetResources(root=tmp_path)
    raw = picture(fmt)
    result = pet.handle("roles.json", {}, {"image": "data:" + mime + ";base64," + base64.b64encode(raw).decode()})
    role = next(row for row in result[1]["roles"] if row["id"] != "default")
    assert role["format"] == mime.split("/", 1)[1]
    assert pet.handle("role-image.png", {"id": [role["id"]]}, None) == (200, raw, mime)


@pytest.mark.parametrize("old_absolute_marker", [False, True])
def test_completed_migrations_survive_portable_directory_relocation(tmp_path, old_absolute_marker):
    original, relocated = tmp_path / "original", tmp_path / "relocated"
    legacy_pet(original / "pet", picture())
    background_root = original / "backgrounds"
    background_root.mkdir()
    raw, thumb = _images(picture())
    ident = hashlib.sha256(raw).hexdigest()
    with closing(sqlite3.connect(background_root / "library.sqlite3")) as db, db:
        db.execute("CREATE TABLE wallpapers(id TEXT PRIMARY KEY,name TEXT,used INTEGER,image BLOB,thumbnail BLOB)")
        db.execute("CREATE TABLE appearance(singleton INTEGER PRIMARY KEY,current TEXT,opacity INTEGER)")
        db.execute("INSERT INTO wallpapers VALUES (?,?,?,?,?)", (ident, "便携背景", 17, raw, thumb))
        db.execute("INSERT INTO appearance VALUES (1,?,0)", (ident,))
    pet = PetResources(root=original / "pet", art_root=original / "art")
    pet.handle("roles.json", {}, None)
    pet.handle("role-delete.json", {}, {"id": "role_fixed"})
    background = BackgroundLibrary(background_root, art_root=original / "art")
    state = background.state(history=True)
    if old_absolute_marker:
        with closing(sqlite3.connect(original / "art/library.sqlite3")) as db, db:
            db.execute("UPDATE migrations SET source=? WHERE namespace='plugins/breeze'",
                       (str((original / "pet/resources.sqlite3").resolve()),))
            db.execute("UPDATE migrations SET source=? WHERE namespace='backgrounds'",
                       (str((background_root / "library.sqlite3").resolve()),))
    shutil.copytree(original, relocated)
    moved_pet = PetResources(root=relocated / "pet", art_root=relocated / "art")
    assert len(moved_pet.handle("roles.json", {}, None)[1]["roles"]) == 1
    moved_background = BackgroundLibrary(relocated / "backgrounds", art_root=relocated / "art")
    assert moved_background.state(history=True) == state
    assert moved_background.image(ident) == raw
    with closing(sqlite3.connect(relocated / "art/library.sqlite3")) as db:
        assert {row[0] for row in db.execute("SELECT source FROM migrations")} == {
            "legacy/resources.sqlite3", "legacy/library.sqlite3"}
