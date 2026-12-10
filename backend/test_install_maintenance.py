"""Installer maintenance uses temporary user and install directories only."""
import json
import os
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.app.install_maintenance import PRODUCT_ID, _published_marker, main, maintain
from backend.app.resource_control.lifecycle import DataRootBusy, DataRootOwner


def put(path, value=b'data'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())


class InstallerMaintenanceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.install = self.root / 'Programs' / 'BreezeToolkit'
        self.install.mkdir(parents=True)
        self.data = self.install / 'data'
        self.bootstrap = self.root / 'BreezeToolkit' / 'bootstrap'
        self.location = self.bootstrap / 'data-location.json'

    def apply(self, mode, legacy=False):
        maintain(mode, self.install, self.bootstrap, legacy=legacy)

    def migrated(self):
        external = self.root / 'external' / '微风的工具包数据'
        put(external / '.breeze-migration.json', dict(schema=1, id=str(uuid4()),
            target=str(external), source=str(self.data), contract='1' * 64,
            digest='2' * 64, sourceBytes=52))
        put(self.data / 'desktop-profile' / 'data-location.json',
            dict(schema=1, current=str(external), retained=dict(path=str(self.data), bytes=52)))
        return external

    def test_update_uses_old_location_and_preserves_all_stores(self):
        external = self.migrated()
        put(external / 'storage' / 'workspace.sqlite3')
        with patch('backend.app.install_maintenance.migrate_legacy_preferences') as migrate:
            self.apply('update', True)
            migrate.assert_called_once()
        self.assertEqual(json.loads(self.location.read_bytes())['current'], str(external))
        self.assertTrue((external / 'storage' / 'workspace.sqlite3').is_file())
        self.apply('update')

    def test_reset_all_owned_categories_and_retained_copy_preserves_location(self):
        external = self.migrated()
        for root in (self.data, external):
            for store in ('garrison', 'storage', 'art', 'exports', 'config', 'pet', 'backgrounds'):
                put(root / store / 'deep' / 'payload')
            put(root / 'unknown.txt')
            put(root / 'resource_versions' / 'activation.json')
        put(self.install / 'custom_options.json', {})
        self.apply('reset', True)
        self.apply('reset')
        for root in (self.data, external):
            self.assertTrue((root / 'unknown.txt').exists())
            self.assertTrue((root / 'resource_versions' / 'activation.json').exists())
            self.assertFalse((root / 'garrison').exists())
            self.assertFalse((root / 'exports').exists())
            self.assertFalse((root / 'art').exists())
            self.assertFalse((root / 'storage').exists())
        self.assertFalse((self.install / 'custom_options.json').exists())
        self.assertEqual(json.loads(self.location.read_bytes())['current'], str(external))

    def test_unverified_pointer_cannot_authorize_external_delete(self):
        other = self.root / 'Documents'
        put(other / 'exports' / 'important')
        put(self.data / 'garrison' / 'report')
        put(self.data / 'desktop-profile' / 'data-location.json', dict(schema=1,current=str(other)))
        with self.assertRaises(ValueError):
            self.apply('reset', True)
        self.assertTrue((self.data / 'garrison' / 'report').exists())
        self.assertTrue((other / 'exports' / 'important').exists())

    def test_uninstall_cleans_only_registered_managed_data_including_resources(self) -> None:
        external = self.migrated()
        self.apply('update', True)
        for root in (self.data, external):
            put(root / 'exports' / 'report.json')
            put(root / 'resource_versions' / 'activation.json')
            put(root / 'unmanaged.txt')
        legacy = self.install / 'custom_options.json'
        put(legacy)
        outside = self.root / 'Documents' / 'export.json'
        put(outside)

        self.apply('uninstall-data')

        for root in (self.data, external):
            self.assertFalse((root / 'exports').exists())
            self.assertFalse((root / 'resource_versions').exists())
            self.assertTrue((root / 'unmanaged.txt').exists())
        self.assertTrue(legacy.is_file())
        self.assertTrue(outside.is_file())

    def test_uninstall_without_registration_leaves_user_data_intact(self) -> None:
        saved = self.data / 'exports' / 'report.json'
        put(saved)
        with self.assertRaisesRegex(ValueError, '数据归属'):
            self.apply('uninstall-data')
        self.assertTrue(saved.is_file())

    def test_uninstall_never_writes_to_a_shared_owner_lock(self) -> None:
        self.apply('update')
        lock = self.data / '.breeze-data-owner.lock'
        lock.unlink()
        unrelated = self.root / 'unrelated.txt'
        put(unrelated, b'')
        os.link(unrelated, lock)
        saved = self.data / 'exports' / 'report.json'
        put(saved)

        with self.assertRaisesRegex(ValueError, '拥有者锁存在其他硬链接'):
            self.apply('uninstall-data')

        self.assertEqual(unrelated.read_bytes(), b'')
        self.assertTrue(saved.is_file())

    def test_uninstall_fails_closed_with_invalid_location_record(self) -> None:
        self.apply('update')
        saved = self.data / 'exports' / 'report.json'
        put(saved)
        put(self.location, b'[' * 2000)
        with self.assertRaisesRegex(ValueError, '无法读取安装维护记录.*data-location.json'):
            self.apply('uninstall-data')
        self.assertTrue(saved.is_file())

    def test_uninstall_retry_also_cleans_managed_data_written_after_prior_commit(self) -> None:
        self.apply('update')
        put(self.data / 'exports' / 'old-report.json')
        with patch('backend.app.install_maintenance.shutil.rmtree', side_effect=OSError('busy')):
            with self.assertRaises(OSError):
                self.apply('uninstall-data')
        put(self.data / 'exports' / 'new-report.json')

        self.apply('uninstall-data')

        self.assertFalse((self.data / 'exports').exists())
        self.assertEqual(list(self.data.glob('.breeze-reset-*')), [])

    def test_busy_root_stops_before_reset(self):
        external = self.migrated()
        put(self.data / 'garrison' / 'report')
        with DataRootOwner(external), self.assertRaises(DataRootBusy):
            self.apply('reset', True)
        self.assertTrue((self.data / 'garrison' / 'report').exists())

    def test_pending_migration_blocks_mutation(self):
        self.data.mkdir()
        put(self.data / 'desktop-profile' / 'data-location.json',
            dict(schema=1,current=str(self.data),pending=str(self.root / 'new')))
        with self.assertRaises(ValueError):
            self.apply('reset', True)
        self.assertTrue((self.data / 'desktop-profile').exists())

    def test_fresh_install_cannot_adopt_unclaimed_data(self):
        put(self.data / 'exports' / 'important')
        for mode in ('update', 'reset'):
            with self.assertRaises(ValueError):
                self.apply(mode)
        self.assertTrue((self.data / 'exports' / 'important').exists())

    def test_committed_cleanup_can_resume_then_preserve_new_files(self):
        put(self.data / 'garrison' / 'report')
        put(self.data / 'exports' / 'old')
        with patch('backend.app.install_maintenance.shutil.rmtree', side_effect=OSError('busy')):
            with self.assertRaises(OSError):
                self.apply('reset', True)
        put(self.data / 'exports' / 'new-after-commit')
        self.apply('update')
        self.assertTrue((self.data / 'exports' / 'new-after-commit').exists())
        self.assertFalse((self.data / 'exports' / 'old').exists())
        self.assertEqual(list(self.data.glob('.breeze-reset-*')), [])

    def test_locked_file_rolls_back_previously_detached_stores(self):
        put(self.data / 'art' / 'asset')
        put(self.data / 'exports' / 'receipt')
        original = Path.rename

        def rename(source, dest):
            if source == self.data / 'exports':
                raise PermissionError('busy')
            return original(source, dest)

        with patch.object(Path, 'rename', rename), self.assertRaises(PermissionError):
            self.apply('reset', True)
        self.assertTrue((self.data / 'art' / 'asset').exists())
        self.assertTrue((self.data / 'exports' / 'receipt').exists())
        self.assertFalse((self.bootstrap / 'install-reset.json').exists())

    def test_nested_junction_never_traversed(self):
        other = self.root / 'unrelated'
        put(other / 'user-photo')
        put(self.data / 'garrison' / 'report')
        folder = self.data / 'art'
        folder.mkdir()
        link = folder / 'linked'
        if os.name == 'nt':
            from _winapi import CreateJunction
            CreateJunction(str(other), str(link))
        else:
            link.symlink_to(other, target_is_directory=True)
        try:
            with self.assertRaises(ValueError):
                self.apply('reset', True)
        finally:
            if os.name == 'nt':
                link.rmdir()
            else:
                link.unlink()
        self.assertTrue((other / 'user-photo').is_file())
        self.assertTrue((self.data / 'garrison' / 'report').is_file())

    def test_registered_installation_is_not_adopted_by_another_copy(self):
        self.apply('update')
        put(self.data / 'exports' / 'sentinel')
        other = self.root / 'second'
        other.mkdir()
        with self.assertRaises(ValueError):
            maintain('reset', other, self.bootstrap)
        self.assertTrue((self.data / 'exports' / 'sentinel').is_file())

    def test_uninstall_log_or_launcher_failure_after_prepare_leaves_data_intact(self):
        external = self.migrated()
        put(external / 'garrison' / 'report')
        put(self.data / 'storage' / 'draft')
        put(self.install / 'custom_options.json', {})
        self.apply('prepare-reset', True)
        self.assertTrue((self.install / 'custom_options.json').is_file())
        self.assertTrue((external / 'garrison' / 'report').is_file())
        self.assertTrue((self.data / 'storage' / 'draft').is_file())
        self.assertFalse((self.bootstrap / 'install-reset.json').exists())
        # The program layout may already look new on retry. Updating instead
        # of resetting must still import the legacy settings exactly once.
        with patch('backend.app.install_maintenance.migrate_legacy_preferences') as migrate:
            self.apply('update')
            self.apply('update')
            migrate.assert_called_once_with(self.install, external, native=True)
        self.assertTrue((external / 'garrison' / 'report').is_file())

    def test_post_install_commit_after_prepare_never_reimports_legacy_settings(self):
        put(self.data / 'exports' / 'artifact')
        with patch('backend.app.install_maintenance.migrate_legacy_preferences') as migrate:
            self.apply('prepare-reset', True)
            self.apply('reset')
            self.apply('update', True)
            migrate.assert_not_called()
        self.assertFalse((self.data / 'exports' / 'artifact').exists())

    def test_reset_cli_requires_registered_and_published_matching_product(self):
        exe = self.install / 'app' / 'resources' / 'backend' / 'breeze-backend.exe'
        put(exe)
        marker = self.install / 'app' / 'breeze-installed.ini'
        argv = ['reset', '--install-root', str(self.install)]
        with (patch('sys.frozen', True, create=True), patch('sys.executable', str(exe)),
              patch('backend.app.install_maintenance.maintain') as worker,
              patch('sys.stderr'), patch.dict(os.environ, LOCALAPPDATA=str(self.bootstrap.parents[1]))):
            with patch('backend.app.install_maintenance._registered_root', return_value=False):
                self.assertEqual(main(argv), 2)
            with patch('backend.app.install_maintenance._registered_root', return_value=True):
                self.assertEqual(main(argv), 2)
                put(marker, b'[Install]\nProductId=other\nLayout=1\n')
                self.assertEqual(main(argv), 2)
                worker.assert_not_called()
                put(marker, f'[Install]\nProductId={PRODUCT_ID}\nLayout=1\n'.encode('utf-16'))
                self.assertTrue(_published_marker(self.install))
                self.assertEqual(main(argv), 0)
                worker.assert_called_once()

    @unittest.skipUnless(os.name == 'nt', 'Windows readonly file attribute')
    def test_readonly_managed_file_can_be_purged_without_changing_shared_files(self):
        readonly = self.data / 'exports' / 'local'
        put(readonly)
        readonly.chmod(stat.S_IREAD)
        other = self.root / 'unrelated'
        put(other)
        shared = self.data / 'exports' / 'shared'
        os.link(other, shared)
        other.chmod(stat.S_IREAD)
        try:
            with self.assertRaises(ValueError):
                self.apply('reset', True)
            self.assertTrue(readonly.is_file())
            self.assertTrue(other.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
        finally:
            other.chmod(stat.S_IWRITE)
        self.apply('reset', True)
        self.assertTrue(other.is_file())
        self.assertFalse(readonly.exists())
