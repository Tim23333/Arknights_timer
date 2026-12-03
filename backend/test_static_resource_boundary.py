"""Installed single-copy resource roots and final-directory index containment."""
import hashlib
import json
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from backend.app.services.webui_server import WebUiServer
from backend.app.services.garrison_shop import garrison_catalog_key


def read(server, path):
    try:
        response = urlopen(server.url + path.lstrip("/"), timeout=3)
    except HTTPError as error:
        response = error
    with response:
        return response.status, response.read()


def test_final_directory_index_symlink_cannot_escape_static_root(tmp_path):
    assets = tmp_path / "ui"
    folder = assets / "folder"
    folder.mkdir(parents=True)
    outside = tmp_path / "outside.html"
    outside.write_text("private document", encoding="utf-8")
    try:
        (folder / "index.html").symlink_to(outside)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows account cannot create test symlinks")
        raise
    server = WebUiServer(lambda: {}, lambda: {}, lambda *_: {}, lambda *_: {}, lambda *_: "",
                         asset_dir=assets, pet_root=tmp_path / "pet")
    try:
        server.start()
        assert read(server, "/folder/")[0] == 404
    finally:
        server.stop()


def test_directory_index_checks_its_final_resolved_path_without_link_privileges(tmp_path, monkeypatch):
    assets = tmp_path / "ui"
    folder = assets / "folder"
    folder.mkdir(parents=True)
    index = folder / "index.html"
    index.write_text("test directory index", encoding="utf-8")
    outside = tmp_path / "outside.html"
    outside.write_text("private document", encoding="utf-8")
    original = Path.resolve

    def resolved(path, *args, **kwargs):
        # Model a final path component resolving outside the root on accounts
        # where Windows prohibits creating an actual filesystem symlink.
        return outside if path == index else original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolved)
    server = WebUiServer(lambda: {}, lambda: {}, lambda *_: {}, lambda *_: {}, lambda *_: "",
                         asset_dir=assets, pet_root=tmp_path / "pet")
    try:
        server.start()
        assert read(server, "/folder/")[0] == 404
    finally:
        server.stop()


def test_installed_ui_art_plugin_and_game_catalog_roots_are_independent(tmp_path, monkeypatch):
    ui, art, plugins = tmp_path / "ui", tmp_path / "art", tmp_path / "plugins"
    internal = tmp_path / "backend/_internal"
    image = art / "images/app/test.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"exact builtin image bytes")
    (art / "catalog.json").write_text(json.dumps({"version": 1, "entries": [{
        "id": "app/test", "path": "images/app/test.png", "legacyUrls": ["/assets/test.png"],
        "bytes": image.stat().st_size, "sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
    }]}), encoding="utf-8")
    pet = plugins / "breeze/resources/breeze.png"
    pet.parent.mkdir(parents=True)
    pet.write_bytes(b"independent plugin image bytes")
    emitted = ui / "plugins/breeze/src/index.mjs"
    emitted.parent.mkdir(parents=True)
    emitted.write_text("export const ready=true;", encoding="utf-8")
    for entry in ("index.html", "enemy-mini/index.html", "addressing/index.html"):
        file = ui / entry
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("<html>installed UI</html>", encoding="utf-8")
    mapping = internal / "game_data/catalogs/garrison_shop_images.json"
    mapping.parent.mkdir(parents=True)
    shop = {"items":{}, "activity":"test", "modes":{}}
    operations = {"activity":"test", "modes":{}, "version":"current"}
    mapping.write_text(json.dumps({'shopCatalog': shop}), encoding="utf-8")
    mapping.with_name('garrison_operations.json').write_text(json.dumps(operations), encoding='utf-8')
    mapping.with_name('characters.json').write_text('{"char_test":{"name":"Test"}}', encoding='utf-8')
    (mapping.parents[1] / 'manifest.json').write_text(json.dumps({'schema_version':1, 'garrison':{
        'resource_data_version':'test', 'activity':'test', 'season':'current'}}), encoding='utf-8')
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    monkeypatch.setenv('BREEZE_PORTABLE_ROOT', str(tmp_path))
    monkeypatch.delenv("BREEZE_RESOURCE_ROOT", raising=False)
    for variable, root in (("BREEZE_UI_ROOT", ui), ("BREEZE_ART_ROOT", art), ("BREEZE_PLUGIN_ROOT", plugins),
                           ("BREEZE_DATA_ROOT", tmp_path / "data")):
        monkeypatch.setenv(variable, str(root))
    server = WebUiServer(lambda: {}, lambda: {}, lambda *_: {}, lambda *_: {}, lambda *_: "")
    garrison_catalog_key.cache_clear()
    try:
        server.start()
        assert read(server, "/resources/images/app/test.png") == (200, image.read_bytes())
        assert read(server, "/assets/test.png") == (200, image.read_bytes())
        assert read(server, "/plugins/breeze/resources/breeze.png") == (200, pet.read_bytes())
        assert read(server, "/plugins/breeze/src/index.mjs") == (200, emitted.read_bytes())
        for path in ("/", "/enemy-mini/", "/addressing/"):
            assert read(server, path) == (200, b"<html>installed UI</html>")
        assert json.loads(read(server, "/api/resources/shop-catalog")[1]) == {
            **shop, 'operations': operations, 'operators': {'char_test': 'Test'}, 'key': 'test/test/current'}
        assert read(server, "/resources/%2e%2e/backend/_internal/game_data/manifest.json")[0] == 404
    finally:
        server.stop()
        garrison_catalog_key.cache_clear()
