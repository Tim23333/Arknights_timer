"""Every extracted source image retains its original ID and exact bytes."""
import base64
import gzip
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from backend.app.errors import StorageError
from backend.app.services.resource_paths import BuiltinResources, bundle_root, plugin_resources_root, shop_catalog
from tools.extract_legacy_builtin import extract
from tools.verify_builtin_resources import verify

ROOT = Path(__file__).resolve().parents[1]


def test_cataloged_text_resources_keep_exact_bytes_with_windows_git_filters(tmp_path):
    """A checkout must not invalidate media hashes by changing SVG/license EOLs."""
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(tmp_path), 'config', 'core.autocrlf', 'true'], check=True)
    (tmp_path / '.gitattributes').write_bytes((ROOT / '.gitattributes').read_bytes())
    examples = {
        'resources/images/effects/test.svg': b'<svg>\n</svg>\n',
        'plugins/breeze/resources/fonts/LICENSE.txt': b'License\r\nOriginal bytes\r\n',
    }
    for name, raw in examples.items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True, capture_output=True)
    for name, raw in examples.items():
        stored = subprocess.run(['git', '-C', str(tmp_path), 'show', ':' + name],
                                check=True, capture_output=True).stdout
        assert stored == raw
        (tmp_path / name).unlink()
    subprocess.run(['git', '-C', str(tmp_path), 'checkout', '--', *examples], check=True, capture_output=True)
    for name, raw in examples.items():
        assert (tmp_path / name).read_bytes() == raw


def test_complete_catalog_preserves_source_bytes_and_game_ids():
    resources = BuiltinResources(ROOT / "resources")
    bundles = {}
    ids = set()
    for entry in resources.catalog["entries"]:
        assert entry["id"] not in ids
        ids.add(entry["id"])
        source, _, fragment = entry["source"].partition("#")
        source_file = ROOT / source
        if not source_file.is_file():
            # Retired source trees are optional after migration. The checked-in
            # catalog remains the independent recorded byte/hash contract.
            expected = resources.resolve(entry["id"]).read_bytes()
        elif fragment:
            if source not in bundles:
                bundles[source] = json.loads(gzip.decompress((ROOT / source).read_bytes()))
            kind, key = fragment.split("/", 1)
            expected = base64.b64decode(bundles[source][kind][key], validate=True)
            assert entry["gameId"] == key
        else:
            expected = source_file.read_bytes()
        assert resources.resolve(entry["id"]).read_bytes() == expected
        assert entry["bytes"] == len(expected)
        assert entry["sha256"] == hashlib.sha256(expected).hexdigest()
        for alias in entry["legacyUrls"]:
            assert resources.legacy_path(alias) == resources.resolve(entry["id"])
    # Keep the full portrait library, including variants the current UI does not select.
    portraits = json.loads((ROOT / "resources/metadata/operator-portraits.json").read_text(encoding="utf-8"))
    assert {entry["gameId"] for entry in resources.catalog["entries"] if entry["id"].startswith("operators/")
            and not entry["id"].startswith("operators/shop/")} == {entry["key"] for entry in portraits["entries"]}
    if "webui/assets/enemy-portraits.json.gz" in bundles:
        enemy = bundles["webui/assets/enemy-portraits.json.gz"]["webp"]
        assert {entry["gameId"] for entry in resources.catalog["entries"] if entry["category"] == "enemies"} == set(enemy)
    if "webui/garrison/assets/shop-images.json.gz" in bundles:
        shop = bundles["webui/garrison/assets/shop-images.json.gz"]["png"]
        assert len([entry for entry in resources.catalog["entries"] if "shop-images.json.gz#" in entry["source"]]) == len(shop)
    assert not any(entry["source"] == "webui/assets/breeze.png" or "/pet/" in entry["source"]
                   for entry in resources.catalog["entries"])


def test_source_manifest_and_shop_mapping_are_complete():
    manifest = json.loads((ROOT / "resources" / "sources.json").read_text(encoding="utf-8"))
    for item in manifest["files"]:
        source_file = ROOT / item["path"]
        if not source_file.is_file():
            continue
        raw = source_file.read_bytes()
        assert item["sha256"] == hashlib.sha256(raw).hexdigest()
        assert item["bytes"] == len(raw)
    extracted = json.loads((ROOT / "game_data/catalogs/garrison_shop_images.json").read_text(encoding="utf-8"))
    assert shop_catalog() == extracted["shopCatalog"]
    strategy_ids = set(json.loads((ROOT / "game_data/catalogs/garrison.json").read_text(encoding="utf-8"))["strategyNames"])
    icons = BuiltinResources(ROOT / "resources")
    for band_id in strategy_ids:
        assert icons.resolve("effects/" + band_id).is_file()
    original = ROOT / "webui/garrison/assets/shop-images.json.gz"
    if original.is_file():
        original_data = json.loads(gzip.decompress(original.read_bytes()))
        assert extracted == {key: value for key, value in original_data.items() if key != "png"}


def test_only_registered_paths_are_exposed_and_package_root_is_overridable(tmp_path, monkeypatch):
    resources = BuiltinResources(ROOT / "resources")
    assert resources.legacy_path("/assets/toolkit-icon.png?v=2") == resources.resolve("app/toolkit-icon")
    assert resources.legacy_path("/assets/../../private") is None
    with pytest.raises(LookupError):
        resources.resolve("../private")
    monkeypatch.setenv("BREEZE_RESOURCE_ROOT", str(tmp_path))
    assert plugin_resources_root("breeze") == tmp_path / "plugins/breeze/resources"
    with pytest.raises(ValueError):
        plugin_resources_root("../breeze")
    with pytest.raises(StorageError):
        shop_catalog()
    (tmp_path / "catalog.json").write_text(json.dumps({"version": 1, "entries": [{"id": "bad", "path": "../private"}]}))
    (tmp_path.parent / "private").write_text("outside")
    with pytest.raises(StorageError):
        BuiltinResources(tmp_path).resolve("bad")
    (tmp_path / "catalog.json").write_text("invalid")
    with pytest.raises(StorageError):
        BuiltinResources(tmp_path).catalog


def test_electron_single_copy_resource_overrides_match_source_layout(tmp_path, monkeypatch):
    monkeypatch.delenv("BREEZE_RESOURCE_ROOT", raising=False)
    source = BuiltinResources(ROOT / "resources")
    entry = next(row for row in source.catalog["entries"] if row["id"] == "app/toolkit-icon")
    art = tmp_path / "electron/resources/art"
    image = art / entry["path"]
    image.parent.mkdir(parents=True)
    image.write_bytes(source.resolve(entry["id"]).read_bytes())
    (art / "catalog.json").write_text(json.dumps({"version": 1, "entries": [entry]}), encoding="utf-8")
    plugins = tmp_path / "electron/resources/plugins"
    pet = plugins / "breeze/resources/breeze.png"
    pet.parent.mkdir(parents=True)
    pet.write_bytes((ROOT / "plugins/breeze/resources/breeze.png").read_bytes())
    internal = tmp_path / "electron/resources/backend/_internal"
    game_data = internal / "game_data/catalogs/garrison_shop_images.json"
    game_data.parent.mkdir(parents=True)
    game_data.write_bytes((ROOT / "game_data/catalogs/garrison_shop_images.json").read_bytes())
    source_mapping = shop_catalog()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    monkeypatch.setenv("BREEZE_ART_ROOT", str(art))
    monkeypatch.setenv("BREEZE_PLUGIN_ROOT", str(plugins))
    assert bundle_root() == internal
    assert BuiltinResources().resolve(entry["id"]).read_bytes() == source.resolve(entry["id"]).read_bytes()
    assert plugin_resources_root("breeze") / "breeze.png" == pet
    assert shop_catalog() == source_mapping
    monkeypatch.setenv("BREEZE_ART_ROOT", "relative/art")
    with pytest.raises(ValueError):
        BuiltinResources()
    monkeypatch.setenv("BREEZE_PLUGIN_ROOT", "relative/plugins")
    with pytest.raises(ValueError):
        plugin_resources_root("breeze")


def test_canonical_verify_update_and_rebuild_need_no_legacy_source_tree(tmp_path):
    canonical = tmp_path / "resources"
    image = canonical / "images/app/test.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"original image bytes")
    row = {"id": "app/test", "path": "images/app/test.png", "source": "retired/assets/test.png",
           "bytes": image.stat().st_size, "sha256": hashlib.sha256(image.read_bytes()).hexdigest()}
    catalog = {"version": 1, "entries": [row]}
    (canonical / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    provenance = {"version": 1, "files": [{"path": row["source"], "bytes": row["bytes"], "sha256": row["sha256"]}]}
    (canonical / "sources.json").write_text(json.dumps(provenance), encoding="utf-8")
    (canonical / "metadata").mkdir()
    (canonical / "metadata/source.md").write_text("Recorded provenance", encoding="utf-8")
    mapping = tmp_path / "game_data/catalogs/garrison_shop_images.json"
    mapping.parent.mkdir(parents=True)
    mapping.write_text('{"shopCatalog":{"items":{}}}', encoding="utf-8")
    assert verify(canonical) == 1
    rebuilt = tmp_path / "rebuilt"
    assert extract(tmp_path, rebuilt, tmp_path / "rebuilt-catalogs") == catalog
    assert (rebuilt / row["path"]).read_bytes() == image.read_bytes()
    assert verify(rebuilt) == 1
    image.write_bytes(b"intentional replacement")
    with pytest.raises(ValueError):
        verify(canonical)
    assert verify(canonical, update=True) == 1
    assert verify(canonical) == 1
    assert extract(tmp_path, rebuilt, tmp_path / "rebuilt-catalogs")["entries"][0]["sha256"] == hashlib.sha256(image.read_bytes()).hexdigest()
