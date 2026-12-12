"""Migrate the old desktop settings while the owner has exclusive use of the data root."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtCore import QSettings

from .. import custom_options, storage_paths
from .install_ownership import ordinary


_LEGACY_BROWSER = "legacy-browser-import-v1.json"


def allow_legacy_browser_import(config: Path) -> bool:
    return not os.environ.get("BREEZE_INSTALL_ROOT") or ordinary(config / _LEGACY_BROWSER, directory=False)


def _config(root: Path) -> Path:
    return storage_paths.store_path("config", root=root)


def runtime_settings(root: Path | None = None) -> QSettings:
    from PySide6.QtCore import QSettings

    path = _config(storage_paths.data_root() if root is None else root) / "runtime.ini"
    settings = QSettings(str(path), QSettings.Format.IniFormat)
    settings.setFallbacksEnabled(False)
    return settings


def _old_settings() -> QSettings:
    from PySide6.QtCore import QSettings

    settings = QSettings("ArknightsTools", "ArknightsTimeline")
    settings.setFallbacksEnabled(False)
    return settings


def _import_document(legacy: Path, destination: Path) -> None:
    if ordinary(destination, directory=False) or not ordinary(legacy, directory=False):
        return
    # Keep unknown fields. Using the tolerant runtime reader here would silently
    # replace malformed evidence with defaults and mark the import as complete.
    with legacy.open("rb") as stream:
        raw = stream.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("旧版设置文件超出大小限制")
    document = json.loads(raw)
    if not isinstance(document, dict):
        raise ValueError("旧版设置不是 JSON 对象")
    custom_options.save(destination, document)


def migrate_legacy_preferences(install_root: Path, data_root: Path, *, native: bool, browser: bool = True) -> None:
    config = _config(data_root)
    ordinary(config, directory=True)
    for name in (custom_options.CONFIG_FILENAME, "enemy_adb_config.json"):
        _import_document(install_root / name, config / name)
    if native and not ordinary(config / "runtime.ini", directory=False):
        from PySide6.QtCore import QSettings

        old = _old_settings()
        keys = [k for k in old.allKeys() if k.startswith(("enemy_table/", "character_table/"))]
        if old.status() != QSettings.Status.NoError:
            raise OSError("无法读取旧版 Qt 设置")
        if keys:
            config.mkdir(parents=True, exist_ok=True)
            settings = runtime_settings(data_root)
            for key in keys:
                settings.setValue(key, old.value(key))
            settings.sync()
            if settings.status() != QSettings.Status.NoError:
                raise OSError("无法保存迁移后的 Qt 设置")
    # Only an authorized installed upgrade enables importing from an old
    # browser origin. This flag follows this data root and is cleared by reset.
    if browser and not ordinary(config / _LEGACY_BROWSER, directory=False):
        custom_options.save(config / _LEGACY_BROWSER, {"version": 1})


def upgrade_uninstalled_preferences() -> None:
    # Installed upgrades are explicitly authorized by the installer. A fresh
    # install, a full overwrite and an explicitly isolated test must start clean.
    if os.environ.get("BREEZE_INSTALL_ROOT"):
        return
    frozen = getattr(sys, "frozen", False)
    source = Path(custom_options.__file__).resolve().parent
    base = storage_paths.portable_root() if frozen else source.parents[1]
    root = storage_paths.data_root()
    if root != base / "data" and not frozen:
        return
    old_root = base if frozen else source
    previous = any((old_root / name).is_file() for name in (custom_options.CONFIG_FILENAME, "enemy_adb_config.json"))
    if previous:
        migrate_legacy_preferences(old_root, root, native=not os.environ.get("BREEZE_SETTINGS_FILE"), browser=False)
    if not frozen and not os.environ.get("BREEZE_SETTINGS_FILE"):
        _import_document(base / "tools" / "enemy_health" / "config.json", _config(root) / "enemy_adb_config.json")
        _import_document(base / "core" / "emulator" / "enemy_health" / "config.json", _config(root) / "enemy_adb_config.json")
