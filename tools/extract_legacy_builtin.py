"""Deterministically extract existing bundled images without image transcoding.

One-time migration helper: python tools/extract_legacy_builtin.py
When old inputs have been removed, rebuilds from the verified canonical tree.
Normal resource maintenance uses tools/verify_builtin_resources.py instead.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import shutil
from pathlib import Path

_MIME = {".png": "image/png", ".webp": "image/webp", ".svg": "image/svg+xml", ".ico": "image/x-icon"}


def _json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _canonical(repository: Path, target: Path, catalogs: Path) -> dict:
    """Historical sources may be absent after migration; canonical bytes own IDs."""
    source = repository / "resources"
    catalog = json.loads((source / "catalog.json").read_text(encoding="utf-8"))
    for entry in catalog["entries"]:
        path = (source / entry["path"]).resolve()
        if not path.is_relative_to(source.resolve()):
            raise ValueError("Canonical resource path escapes its root")
        raw = path.read_bytes()
        if len(raw) != entry["bytes"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("Canonical resource differs from catalog: " + entry["id"])
        output = target / entry["path"]
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.resolve() != path:
            output.write_bytes(raw)
    _json(target / "catalog.json", catalog)
    _json(target / "sources.json", json.loads((source / "sources.json").read_text(encoding="utf-8")))
    for path in (source / "metadata").iterdir():
        output = target / "metadata" / path.name
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.resolve() != path.resolve():
            shutil.copyfile(path, output)
    mapping = repository / "game_data/catalogs/garrison_shop_images.json"
    _json(catalogs / mapping.name, json.loads(mapping.read_text(encoding="utf-8")))
    return catalog


def extract(repository: Path, target: Path | None = None, catalogs: Path | None = None) -> dict:
    target = target or repository / "resources"
    catalogs = catalogs or repository / "game_data" / "catalogs"
    provenance = repository / "resources/sources.json"
    if provenance.is_file():
        recorded = json.loads(provenance.read_text(encoding="utf-8"))["files"]
        if any(not (repository / row["path"]).is_file() for row in recorded):
            return _canonical(repository, target, catalogs)
    # Match decorative assets to the shipped UI. Keep the full game portrait collections below.
    manifest = repository / "resources/catalog.json"
    if not manifest.is_file():
        manifest = Path(__file__).resolve().parents[1] / "resources/catalog.json"
    approved = {row["id"] for row in json.loads(manifest.read_text(encoding="utf-8"))["entries"]}
    entries, sources = [], {}
    for category in ("app", "ui", "backgrounds", "operators", "enemies", "items", "effects"):
        (target / "images" / category).mkdir(parents=True, exist_ok=True)

    def register_source(relative: str, *, canonical: Path | None = None) -> bytes:
        source = repository / relative
        if not source.is_file() and canonical is not None:
            # Once the obsolete desktop/assets copy is removed, the canonical
            # icon plus its previously recorded source hash remains the input.
            records = json.loads((repository / "resources/sources.json").read_text(encoding="utf-8"))["files"]
            expected = next(row for row in records if row["path"] == relative)
            raw = canonical.read_bytes()
            if hashlib.sha256(raw).hexdigest() != expected["sha256"]:
                raise ValueError("Canonical icon differs from the recorded original: " + relative)
        else:
            raw = source.read_bytes()
        sources[relative] = {"path": relative, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        return raw

    def image(ident: str, relative: str, raw: bytes, source: str, *, aliases: list[str] | None = None,
              game_id: str | None = None) -> None:
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        row = {"id": ident, "path": relative, "source": source,
               "category": ident.split("/", 1)[0], "mime": _MIME[Path(relative).suffix],
               "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "legacyUrls": aliases or []}
        if game_id is not None:
            row["gameId"] = game_id
        entries.append(row)

    for original in sorted((repository / "webui" / "assets").iterdir()):
        if not original.is_file() or original.name in {"breeze.png", "breeze-clock.png", "SOURCES.md"} or original.suffix == ".gz":
            continue
        category = ("app" if original.stem in {"toolkit-icon", "toolkit-wordmark"} else
                    "backgrounds" if original.stem == "workspace-background" else "ui")
        if category + "/" + original.stem not in approved:
            continue
        source = original.relative_to(repository).as_posix()
        image(category + "/" + original.stem, f"images/{category}/{original.name}", register_source(source), source,
              aliases=["/assets/" + original.name])

    for filename, ident in (("timeline.ico", "app/timeline-icon"), ("timeline.png", "app/timeline-image")):
        if ident not in approved:
            continue
        source = "desktop/assets/" + filename
        raw = register_source(source, canonical=repository / "resources/images/app" / filename)
        image(ident, "images/app/" + filename, raw, source)

    for filename in ("meteor-core.svg", "meteor-trail.svg", "contribution-wave.svg"):
        if "effects/" + Path(filename).stem not in approved:
            continue
        source = "webui/garrison/analytics/" + filename
        image("effects/" + Path(filename).stem, "images/effects/" + filename, register_source(source), source,
              aliases=["/garrison/analytics/" + filename])

    portraits = repository / "webui" / "map" / "assets" / "portraits"
    for original in sorted(portraits.glob("*.png")):
        source = original.relative_to(repository).as_posix()
        image("operators/" + original.stem, "images/operators/" + original.name, register_source(source), source,
              aliases=["/map/assets/portraits/" + original.name], game_id=original.stem)
    manifest_source = "webui/map/assets/portraits/manifest.json"
    _json(target / "metadata" / "operator-portraits.json", json.loads(register_source(manifest_source)))

    enemy_source = "webui/assets/enemy-portraits.json.gz"
    enemy = json.loads(gzip.decompress(register_source(enemy_source)))
    for ident, encoded in sorted(enemy["webp"].items()):
        image("enemies/" + ident, "images/enemies/" + ident + ".webp", base64.b64decode(encoded, validate=True),
              enemy_source + "#webp/" + ident, game_id=ident)

    shop_source = "webui/garrison/assets/shop-images.json.gz"
    shop = json.loads(gzip.decompress(register_source(shop_source)))
    for ident, encoded in sorted(shop["png"].items()):
        category = "operators/shop" if ident.startswith("char_") else "effects" if ident.startswith("band_") else "items"
        image(category + "/" + ident, "images/" + category + "/" + ident + ".png",
              base64.b64decode(encoded, validate=True), shop_source + "#png/" + ident, game_id=ident)
    _json(catalogs / "garrison_shop_images.json", {key: value for key, value in shop.items() if key != "png"})

    for source, name in (("webui/assets/SOURCES.md", "enemy-sources.md"),
                         ("webui/garrison/assets/SOURCES.md", "garrison-sources.md"),
                         ("webui/map/SOURCES.md", "operator-sources.md")):
        register_source(source)
        shutil.copyfile(repository / source, target / "metadata" / name)
    catalog = {"version": 1, "entries": sorted(entries, key=lambda row: row["id"])}
    _json(target / "catalog.json", catalog)
    _json(target / "sources.json", {"version": 1, "files": sorted(sources.values(), key=lambda row: row["path"])})
    return catalog


if __name__ == "__main__":
    result = extract(Path(__file__).resolve().parents[1])
    print(f"Registered {len(result['entries'])} builtin images; original bytes retained.")
