from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.app.services.webui_preferences import WebUiPreferences
from backend.app.errors import StorageError
from backend.app.storage.preference_migration import migrate_legacy_preferences


class WorkbenchTogglesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'config' / 'webui.json'
        self.prefs = WebUiPreferences(self.path)

    def test_migration_fills_only_missing_and_preserves_column_file(self):
        self.assertEqual(self.prefs.toggles(), {})
        self.assertFalse(self.path.parent.exists())
        self.prefs.update('enemy', ['hp'])
        order_file = self.path.read_bytes()
        self.prefs.toggles({'deploymentFollow': False})
        result = self.prefs.toggles({'deploymentFollow': True, 'simulatorFollow': False}, only_missing=True)
        self.assertEqual(result, {'deploymentFollow': False, 'simulatorFollow': False})
        self.assertEqual(self.path.read_bytes(), order_file)
        self.assertEqual(WebUiPreferences(self.path).toggles(), result)

    def test_invalid_stored_document_survives_update(self):
        self.path.parent.mkdir()
        file = self.path.with_name('workbench-toggles.json')
        file.write_bytes(b'{"version":4}')
        with self.assertRaises(StorageError) as failure:
            self.prefs.toggles({'preparationReminder': False})
        self.assertEqual(failure.exception.code, 'STORAGE.READ_FAILED')
        self.assertEqual(file.read_bytes(), b'{"version":4}')

    def test_invalid_input_is_rejected_before_writing(self):
        for changes in ({'preparationReminder': 1}, {'unrecognized': True}):
            with self.assertRaises(ValueError):
                self.prefs.toggles(changes)
        self.assertFalse(self.path.parent.exists())

    def test_external_browser_can_import_only_on_an_installed_upgrade(self):
        root = self.path.parent.parent
        with patch.dict("os.environ", {"BREEZE_INSTALL_ROOT": str(root / "app")}):
            legacy = {"simulatorFollow": False}
            self.assertEqual(self.prefs.toggles(legacy, only_missing=True), {})
            self.assertFalse(self.path.parent.exists())
            migrate_legacy_preferences(root / "app", root, native=False)
            self.assertEqual(self.prefs.toggles(legacy, only_missing=True), legacy)
