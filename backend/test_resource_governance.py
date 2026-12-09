"""Safety boundaries use small isolated fixtures, never live resources."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
from zipfile import ZipFile


class ResourceGovernanceTests(unittest.TestCase):
    def test_budget_reserves_overlap_and_releases_idempotently(self):
        from backend.app.resource_control.budget import ByteBudget, BudgetExceeded
        budget = ByteBudget(12)
        one = budget.reserve(8)
        with self.assertRaises(BudgetExceeded):
            budget.reserve(5)
        with self.assertRaises(BudgetExceeded):
            one.resize(13)
        with self.assertRaises(ValueError):
            one.resize(-1)
        with self.assertRaises(ValueError):
            one.resize(True)
        self.assertEqual(budget.stats()['reserved'], 8)
        one.release()
        one.release()
        self.assertEqual(budget.stats()['reserved'], 0)

    def test_count_and_actual_directory_checked_before_zipfile(self):
        from backend.app.services.resource_archives import ArchiveLimits, preflight
        raw = BytesIO()
        with ZipFile(raw, 'w') as zip:
            for n in range(5):
                zip.writestr(str(n), b'')
        with self.assertRaises(ValueError):
            preflight(BytesIO(raw.getvalue()), ArchiveLimits(entries=4))
        forged = bytearray(raw.getvalue())
        struct.pack_into('<HH', forged, len(forged) - 22 + 8, 1, 1)
        with self.assertRaises(ValueError):
            preflight(BytesIO(forged))

    def test_normal_and_forced_zip64_member_pass(self):
        from backend.app.services.resource_archives import preflight
        raw = BytesIO()
        with ZipFile(raw, 'w') as zip:
            with zip.open('sample.json', 'w', force_zip64=True) as out:
                out.write(b'{}')
        self.assertEqual(preflight(BytesIO(raw.getvalue()))['expandedBytes'], 2)

    def test_classic_and_zip64_entry_boundaries(self):
        from backend.app.services.resource_archives import ArchiveLimits, preflight
        raw = BytesIO()
        with ZipFile(raw, 'w') as archive:
            for index in range(65535):
                archive.writestr(str(index), b'')
        end = raw.getvalue()
        self.assertNotEqual(end[-42:-38], b'PK\x06\x07')
        self.assertEqual(preflight(raw)['entries'], 65535)
        with ZipFile(raw, 'a') as archive:
            archive.writestr('65535', b'')
        self.assertEqual(raw.getvalue()[-42:-38], b'PK\x06\x07')
        self.assertEqual(preflight(raw)['entries'], 65536)
        with self.assertRaisesRegex(ValueError, '目录超过'):
            preflight(raw, ArchiveLimits(entries=65535))

    def test_zip64_directory_with_ordinary_classic_counts_passes(self):
        from backend.app.services.resource_archives import preflight
        raw = BytesIO()
        with patch('zipfile.ZIP64_LIMIT', 32):
            with ZipFile(raw, 'w') as archive:
                archive.writestr('sample.json', b'{}')
        end = raw.getvalue()
        self.assertEqual(end[-42:-38], b'PK\x06\x07')
        self.assertEqual(struct.unpack_from('<H', end, -12)[0], 1)
        self.assertEqual(preflight(raw)['entries'], 1)

    def test_same_descriptor_and_entry_budget(self):
        from backend.app.services.resource_archives import ArchiveLimits, bounded_archive
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'pack.zip'
            with ZipFile(path, 'w') as zip:
                zip.writestr('large', b'123456')
            with self.assertRaises(ValueError):
                with bounded_archive(path, ArchiveLimits(member_bytes=5)):
                    self.fail('directory admission must happen first')

    def test_single_owner_is_cross_handle_and_recoverable(self):
        from backend.app.resource_control.lifecycle import DataRootOwner, DataRootBusy
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with DataRootOwner(root):
                with self.assertRaises(DataRootBusy):
                    with DataRootOwner(root):
                        self.fail('second owner accepted')
            with DataRootOwner(root):
                pass

    def test_directory_is_never_used_as_a_lock_file(self):
        from backend.app.resource_control.lifecycle import DataRootOwner
        with TemporaryDirectory() as directory:
            root = Path(directory)
            lock_name = root / '.breeze-data-owner.lock'
            lock_name.mkdir()
            with self.assertRaisesRegex(ValueError, '锁路径无效'):
                with DataRootOwner(root):
                    self.fail('non-file lock accepted')
            self.assertTrue(lock_name.is_dir())

    def test_quota_counts_unremoved_files_and_active_reservations(self):
        from backend.app.resource_control.budget import DirectoryQuota, BudgetExceeded
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'old').write_bytes(b'1234')
            quota = DirectoryQuota(root, 10, free_margin=0)
            with quota.reserve(4):
                with self.assertRaises(BudgetExceeded):
                    quota.reserve(3)
            self.assertEqual(quota.stats()['used'], 4)


if __name__ == '__main__':
    unittest.main()
