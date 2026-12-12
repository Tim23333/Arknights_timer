"""Installed data and user-overridable resources follow the outer portable EXE."""
import sys
from pathlib import Path

from backend.app import custom_options, storage_paths
from tools import game_data


def test_desktop_pipe_eof_after_qt_owner_disposal_is_quiet():
    from io import StringIO
    from PySide6.QtCore import QObject
    import shiboken6
    from backend.app.services.desktop_host import DesktopHost
    window = QObject()
    host = DesktopHost(window)
    shiboken6.delete(window)
    host._watch(StringIO(''))


def test_corrupt_pet_database_record_keeps_read_error_on_update(tmp_path):
    import sqlite3
    from contextlib import closing
    import pytest
    from backend.app.errors import StorageError
    from backend.app.services.pet_resources import PetResources

    pet = PetResources(tmp_path, tmp_path)
    pet.handle('size.json', {}, {'scale': 1})
    with closing(sqlite3.connect(tmp_path / 'plugins' / 'breeze' / 'resources.sqlite3')) as db, db:
        db.execute("UPDATE docs SET value='broken json' WHERE key='size.json'")
    with pytest.raises(StorageError) as caught:
        pet.handle('size.json', {}, {'scale': 2})
    assert caught.value.code == 'STORAGE.READ_FAILED'
    assert isinstance(caught.value.__cause__, ValueError)


def test_packaged_sidecar_uses_outer_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("BREEZE_DATA_ROOT", raising=False)
    exe = tmp_path / "resources" / "backend" / "breeze-backend.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setenv("BREEZE_PORTABLE_ROOT", str(tmp_path))
    monkeypatch.delenv(game_data.ENV_NAME, raising=False)
    bundle = tmp_path / "game_data"
    bundle.mkdir()
    (bundle / "manifest.json").write_text("{}", encoding="utf-8")
    assert storage_paths.data_root() == tmp_path / "data"
    assert Path(custom_options.default_path()).parent == tmp_path / "data" / "config"
    assert game_data.bundle_root() == bundle
    monkeypatch.delenv("BREEZE_PORTABLE_ROOT")
    assert storage_paths.data_root() == exe.parent / "data"
