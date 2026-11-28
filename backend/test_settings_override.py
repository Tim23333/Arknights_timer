"""The explicit test/host override must isolate Qt migration preferences."""
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings

from backend import desktop_app
from backend.app.models.character import load_character_columns
from backend.app.models.enemy import load_visible_columns


def test_no_override_preserves_default_native_settings(monkeypatch):
    monkeypatch.delenv('BREEZE_SETTINGS_FILE', raising=False)
    constructor = Mock()
    monkeypatch.setattr(desktop_app, 'QSettings', constructor)

    assert desktop_app._environment_settings() is None
    constructor.assert_not_called()


def test_explicit_ini_receives_column_migrations_without_native_fallback(tmp_path: Path, monkeypatch):
    target = tmp_path / 'isolated.ini'
    monkeypatch.setenv('BREEZE_SETTINGS_FILE', str(target))

    settings = desktop_app._environment_settings()
    assert settings.format() == QSettings.Format.IniFormat
    assert Path(settings.fileName()).resolve() == target.resolve()
    assert not settings.fallbacksEnabled()
    load_visible_columns(settings, 'enemy_table/visible_columns')
    load_character_columns(settings, 'character_table/visible_columns')
    settings.sync()

    assert settings.status() == QSettings.Status.NoError
    text = target.read_text(encoding='utf-8')
    assert '[enemy_table]' in text and '[character_table]' in text


def test_relative_settings_override_is_rejected_before_creating_qsettings(monkeypatch):
    monkeypatch.setenv('BREEZE_SETTINGS_FILE', 'relative/preferences.ini')
    constructor = Mock()
    monkeypatch.setattr(desktop_app, 'QSettings', constructor)

    with pytest.raises(ValueError, match='绝对路径'):
        desktop_app._environment_settings()
    constructor.assert_not_called()
