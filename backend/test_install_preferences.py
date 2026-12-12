import json
from pathlib import Path
import pytest

from backend.app import custom_options
from backend.app.storage import preference_migration as migration


def test_update_imports_options_once_into_selected_root(tmp_path, monkeypatch):
    install, data = tmp_path / "app", tmp_path / "chosen"
    install.mkdir()
    monkeypatch.setenv("BREEZE_DATA_ROOT", str(data))
    legacy = install / "custom_options.json"
    legacy.write_text('{"capture_engines":{"general_default":false}}')
    migration.migrate_legacy_preferences(install, data, native=False)
    assert Path(custom_options.default_path()) == data / "config" / "custom_options.json"
    assert custom_options.load()["capture_engines"]["general_default"] is False
    legacy.write_text("{}")
    migration.migrate_legacy_preferences(install, data, native=False)
    assert json.loads(Path(custom_options.default_path()).read_text())["capture_engines"]["general_default"] is False


@pytest.mark.parametrize("old_checkout", [False, True])
def test_source_checkout_imports_adb_once_across_core_move(tmp_path, monkeypatch, old_checkout):
    monkeypatch.setattr(custom_options, "__file__", str(tmp_path / "backend/app/custom_options.py"))
    monkeypatch.delenv("BREEZE_SETTINGS_FILE", raising=False)
    monkeypatch.delenv("BREEZE_INSTALL_ROOT", raising=False)
    monkeypatch.setenv("BREEZE_DATA_ROOT", str(tmp_path / "data"))
    current = tmp_path / "core/emulator/enemy_health/config.json"
    current.parent.mkdir(parents=True)
    current.write_text('{"adb_serial":"current"}')
    if old_checkout:
        old = tmp_path / "tools/enemy_health/config.json"
        old.parent.mkdir(parents=True)
        old.write_text('{"adb_serial":"old"}')
    migration.upgrade_uninstalled_preferences()
    target = tmp_path / "data/config/enemy_adb_config.json"
    assert json.loads(target.read_text())["adb_serial"] == ("old" if old_checkout else "current")
    target.write_text('{"adb_serial":"user"}')
    migration.upgrade_uninstalled_preferences()
    assert json.loads(target.read_text())["adb_serial"] == "user"


def test_native_migration_uses_only_recognized_settings(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    source = QSettings(str(tmp_path / "legacy.ini"), QSettings.Format.IniFormat)
    source.setValue("enemy_table/precise_position_enabled", True)
    source.setValue("unrelated/token", "unrelated")
    monkeypatch.setattr(migration, "_old_settings", lambda: source)
    migration.migrate_legacy_preferences(tmp_path, tmp_path / "data", native=True)
    upgraded = migration.runtime_settings(tmp_path / "data")
    assert upgraded.value("enemy_table/precise_position_enabled", type=bool)
    assert not upgraded.contains("unrelated/token")


def test_new_install_does_not_import_global_or_legacy_preferences(tmp_path, monkeypatch):
    monkeypatch.setenv("BREEZE_INSTALL_ROOT", str(tmp_path))
    monkeypatch.setenv("BREEZE_DATA_ROOT", str(tmp_path / "data"))
    (tmp_path / "custom_options.json").write_text('{"capture_engines":{"general_default":false}}')
    migration.upgrade_uninstalled_preferences()
    assert custom_options.load()["capture_engines"]["general_default"] is True
    assert not migration.runtime_settings(tmp_path / "data").fallbacksEnabled()


def test_portable_external_root_with_explicit_ini_preserves_old_files(tmp_path, monkeypatch):
    install, data = tmp_path / "portable", tmp_path / "external"
    install.mkdir()
    monkeypatch.setattr(migration.sys, "frozen", True, raising=False)
    monkeypatch.delenv("BREEZE_INSTALL_ROOT", raising=False)
    monkeypatch.setenv("BREEZE_PORTABLE_ROOT", str(install))
    monkeypatch.setenv("BREEZE_DATA_ROOT", str(data))
    monkeypatch.setenv("BREEZE_SETTINGS_FILE", str(tmp_path / "isolation.ini"))
    (install / "custom_options.json").write_text('{"capture_engines":{"general_default":false}}')
    (install / "enemy_adb_config.json").write_text('{"adb_serial":"test"}')
    migration.upgrade_uninstalled_preferences()
    assert custom_options.load()["capture_engines"]["general_default"] is False
    assert json.loads((data / "config" / "enemy_adb_config.json").read_text()) == {"adb_serial": "test"}
    assert not (data / "config" / "runtime.ini").exists()


def test_bad_json_stops_import_and_preserves_previous_files(tmp_path):
    destination = tmp_path / "data"
    legacy = tmp_path / "custom_options.json"
    legacy.write_text("{")
    with pytest.raises(ValueError):
        migration.migrate_legacy_preferences(tmp_path, destination, native=False)
    assert legacy.read_text() == "{"
    assert not (destination / "config" / "custom_options.json").exists()
