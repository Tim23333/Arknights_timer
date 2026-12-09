"""Verify/update the canonical builtin catalog, independent of retired sources."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def verify(root: Path, *, update: bool = False) -> int:
    catalog = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
    provenance = json.loads((root / "sources.json").read_text(encoding="utf-8"))
    if catalog.get("version") != 1 or provenance.get("version") != 1:
        raise ValueError("Unsupported builtin catalog version")
    sources = {row["path"]: row for row in provenance["files"]}
    seen_ids, seen_paths = set(), set()
    entries = []
    for entry in catalog["entries"]:
        path = (root / entry["path"]).resolve()
        if not path.is_relative_to(root.resolve()) or entry["id"] in seen_ids or entry["path"] in seen_paths:
            raise ValueError("Invalid or duplicate builtin ID/path: " + entry["id"])
        origin = entry["source"].split("#", 1)[0]
        derived = sources.get("resources/" + entry["path"], {})
        if origin not in sources and derived.get("derivedFrom") != entry["source"]:
            raise ValueError("Missing source provenance: " + entry["id"])
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if not update and (len(raw) != entry["bytes"] or digest != entry["sha256"]):
            raise ValueError("Builtin bytes differ from catalog: " + entry["id"])
        entries.append(dict(entry, bytes=len(raw), sha256=digest))
        seen_ids.add(entry["id"])
        seen_paths.add(entry["path"])
    actual = {path.relative_to(root).as_posix() for path in (root / "images").rglob("*") if path.is_file()}
    expected_images = {path for path in seen_paths if path.startswith("images/")}
    if actual != expected_images:
        raise ValueError("Builtin image inventory differs: " + str(sorted(actual ^ expected_images)[:5]))
    if update:
        value = dict(catalog, entries=entries)
        (root / "catalog.json").write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return len(entries)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1] / "resources")
    parser.add_argument("--update", action="store_true", help="Record intentional canonical image byte changes")
    arguments = parser.parse_args()
    count = verify(arguments.root, update=arguments.update)
    print(f"Verified {count} canonical builtin images.")
