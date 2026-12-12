"""Read-only source/package resources; writable media always uses storage_paths."""
from __future__ import annotations

import json
import os
import sys
from functools import cached_property
from pathlib import Path
from urllib.parse import unquote, urlsplit

from tools.game_data import catalog_path, load_catalog

from ..errors import StorageError
from .garrison_shop import garrison_catalog_key


def bundle_root() -> Path:
    override = os.environ.get("BREEZE_RESOURCE_ROOT")
    if override:
        return Path(override).resolve()
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)).resolve()
    return Path(__file__).resolve().parents[3]


def bundled_resources_root() -> Path:
    return _absolute_override("BREEZE_ART_ROOT") or bundle_root() / "resources"


def _absolute_override(variable: str) -> Path | None:
    value = os.environ.get(variable)
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"{variable} 必须为绝对路径")
    return path.resolve()


def plugin_resources_root(plugin: str) -> Path:
    if not plugin or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for char in plugin):
        raise ValueError("插件标识无效")
    root = _absolute_override("BREEZE_PLUGIN_ROOT") or bundle_root() / "plugins"
    return root / plugin / "resources"


def shop_catalog(snapshot=None) -> dict:
    """Game mapping metadata is separate from image bytes and plugin resources."""
    try:
        path = (snapshot.game_file('catalogs/garrison_shop_images.json') if snapshot
                else catalog_path('garrison_shop_images'))
        if path is None:
            raise FileNotFoundError('garrison_shop_images')
        value = json.loads(path.read_text(encoding="utf-8"))["shopCatalog"]
        if not isinstance(value, dict):
            raise ValueError("商店映射格式无效")
        return value
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise StorageError("STORAGE.READ_FAILED", "内置商店映射不可读") from error


def garrison_display_catalog(snapshot=None) -> dict:
    key = garrison_catalog_key()
    # Live season/identity belongs to the runtime and cannot follow an offline asset selection.
    if snapshot and not (key and key.split('/', 1)[0] == snapshot.manifest['game']['resVersion']):
        snapshot = None
    shop = shop_catalog(snapshot)
    catalog = snapshot.game_catalog if snapshot else load_catalog
    operations = catalog('garrison_operations')
    characters = catalog('characters')
    if not operations or not characters or (shop['activity'], shop['modes']) != (
            operations['activity'], operations['modes']):
        raise StorageError('STORAGE.READ_FAILED', '卫戍显示目录不完整')
    return {**shop, 'key': key, 'operations': operations,
            'operators': {key: row['name'] for key, row in characters.items() if key.startswith('char_')}}


class BuiltinResources:
    """Stable resource IDs and exact legacy URL aliases, never arbitrary files."""
    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else bundled_resources_root()

    @cached_property
    def catalog(self) -> dict:
        try:
            result = json.loads((self.root / "catalog.json").read_text(encoding="utf-8"))
            if result.get("version") != 1 or not isinstance(result.get("entries"), list):
                raise ValueError("无效资源清单")
            entries = result["entries"]
            if any(not isinstance(row, dict) or not isinstance(row.get("id"), str) or
                   not isinstance(row.get("path"), str) for row in entries):
                raise ValueError("无效资源条目")
            if len({row["id"] for row in entries}) != len(entries):
                raise ValueError("资源标识重复")
            return result
        except (OSError, ValueError, AttributeError) as error:
            raise StorageError("STORAGE.READ_FAILED", "内置资源清单不可读") from error

    @cached_property
    def _ids(self) -> dict[str, dict]:
        return {entry["id"]: entry for entry in self.catalog["entries"]}

    @cached_property
    def _aliases(self) -> dict[str, str]:
        return {alias: entry["id"] for entry in self.catalog["entries"] for alias in entry.get("legacyUrls", [])}

    def resolve(self, ident: str) -> Path:
        entry = self._ids.get(ident)
        if entry is None:
            raise LookupError("内置资源不存在")
        path = (self.root / entry["path"]).resolve()
        if not path.is_relative_to(self.root.resolve()) or not path.is_file():
            raise StorageError("STORAGE.READ_FAILED", "内置资源文件不可用")
        return path

    def legacy_path(self, url: str) -> Path | None:
        path = unquote(urlsplit(url).path)
        ident = self._aliases.get(path)
        return self.resolve(ident) if ident else None
