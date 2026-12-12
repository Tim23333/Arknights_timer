"""Offline tests for installing, activating and restoring resource snapshots."""

import hashlib
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile
from unittest.mock import patch

from backend.app.errors import DataError, StorageError
from backend.app.services.resource_versions import ResourceVersions


MAP_ART = 'resources/images/map/tiles.webp'
LEVELS = 'resources/simulator/deployment.zip'
ENEMIES = 'game_data/catalogs/enemy_database.json'


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


def deployment_pack():
    payload = BytesIO()
    with ZipFile(payload, 'w') as archive:
        archive.writestr('stages.json', '{"version":1,"stages":[]}')
        archive.writestr('operators.json', '{"units":{},"skills":{}}')
    return payload.getvalue()


def manifest(revision, files):
    groups = {'map-visuals': MAP_ART, 'levels': LEVELS, 'game-data': ENEMIES}
    return json.dumps({
        'version': 1,
        'game': {'region': 'CN', 'clientVersion': '2.8.01', 'resVersion': 'fixture-hot'},
        'revision': revision,
        'packs': {
            name: {'files': {path: {'sha256': digest(files[path]), 'bytes': len(files[path])}}}
            for name, path in groups.items()
        },
    }, sort_keys=True).encode('utf-8')


class ResourceVersionsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix='breeze-snapshot-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.resources = self.base / 'resources'
        self.game_data = self.base / 'game_data'
        self.root = self.base / 'versions'
        self.baseline = {MAP_ART: b'map art one', LEVELS: deployment_pack(), ENEMIES: b'{}'}
        baseline = manifest(1, self.baseline)
        self.baseline_id = digest(baseline)
        path = self.resources / 'snapshots' / 'bundled.json'
        path.parent.mkdir(parents=True)
        path.write_bytes(baseline)
        for relative, payload in self.baseline.items():
            path = self.base / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)

    def open(self):
        return ResourceVersions(self.resources, self.game_data, self.root)

    def archive(self, revision, *, map_art, corrupt=False, include=True):
        files = {**self.baseline, MAP_ART: map_art}
        path = self.base / f'update-{revision}.zip'
        with ZipFile(path, 'w') as bundle:
            bundle.writestr('snapshot.json', manifest(revision, files))
            if include:
                bundle.writestr(f'objects/sha256/{digest(map_art)}', b'corrupt' if corrupt else map_art)
        return path

    def test_stage_changes_only_on_next_start_and_previous_version_can_be_restored(self):
        running = self.open()
        self.assertEqual(running.current.id, self.baseline_id)
        candidate = running.install(self.archive(2, map_art=b'map art two'))
        running.stage(candidate.id)
        self.assertEqual(running.current.id, self.baseline_id)
        self.assertEqual(running.status()['pending'], candidate.id)
        self.assertEqual(running.current.file(MAP_ART).read_bytes(), self.baseline[MAP_ART])

        restarted = self.open()
        self.assertEqual(restarted.current.id, candidate.id)
        self.assertIsNone(restarted.status()['pending'])
        self.assertEqual(restarted.status()['previous'], self.baseline_id)
        self.assertEqual(restarted.current.file(MAP_ART).read_bytes(), b'map art two')
        self.assertEqual(restarted.current.file(LEVELS).read_bytes(), running.current.file(LEVELS).read_bytes())
        self.assertEqual(restarted.current.file(ENEMIES).read_bytes(), running.current.file(ENEMIES).read_bytes())

        restarted.stage(self.baseline_id)
        self.assertEqual(self.open().current.id, self.baseline_id)

    def test_corrupt_import_keeps_committed_snapshot(self):
        running = self.open()
        candidate = running.install(self.archive(2, map_art=b'map art two'))
        running.stage(candidate.id)
        restarted = self.open()

        archive = self.archive(3, map_art=b'map art three', corrupt=True)
        with self.assertRaises((StorageError, ValueError)):
            restarted.install(archive)
        self.assertEqual(self.open().current.id, candidate.id)

    def test_missing_changed_blob_cannot_be_substituted_with_old_art(self):
        running = self.open()
        archive = self.archive(2, map_art=b'map art two', include=False)
        with self.assertRaises((StorageError, ValueError)):
            running.install(archive)
        self.assertEqual(self.open().current.id, self.baseline_id)

    def test_corrupt_pending_asset_falls_back_at_startup(self):
        running = self.open()
        candidate = running.install(self.archive(2, map_art=b'map art two'))
        running.stage(candidate.id)
        candidate.file(MAP_ART).write_bytes(b'broken art')

        restarted = self.open()
        self.assertEqual(restarted.current.id, self.baseline_id)
        self.assertIsNone(restarted.status()['pending'])
        self.assertEqual(restarted.current.file(MAP_ART).read_bytes(), self.baseline[MAP_ART])

    def test_retained_snapshot_survives_replacing_bundled_assets(self):
        running = self.open()
        running.retain(self.baseline_id)
        newer = {**self.baseline, MAP_ART: b'new bundled artwork'}
        (self.resources / 'snapshots/bundled.json').write_bytes(manifest(2, newer))
        (self.base / MAP_ART).write_bytes(newer[MAP_ART])
        self.assertEqual(self.open().get(self.baseline_id).file(MAP_ART).read_bytes(), self.baseline[MAP_ART])

    def test_retaining_bundled_snapshot_repairs_archive_before_bundle_changes(self):
        running = self.open()
        running.retain(self.baseline_id)
        archived = running.object_path(digest(self.baseline[MAP_ART]))
        archived.write_bytes(b'bad map one')
        index = self.root / 'snapshots' / f'{self.baseline_id}.json'
        index.write_bytes(b'invalid manifest')
        running.retain(self.baseline_id)
        newer = {**self.baseline, MAP_ART: b'new bundled artwork'}
        (self.resources / 'snapshots/bundled.json').write_bytes(manifest(2, newer))
        (self.base / MAP_ART).write_bytes(newer[MAP_ART])
        self.assertEqual(self.open().get(self.baseline_id).file(MAP_ART).read_bytes(), self.baseline[MAP_ART])

    def test_new_bundled_manifest_does_not_reuse_old_catalog_at_the_same_path(self):
        current = self.open().current
        self.assertEqual(current.game_catalog('enemy_database'), {})
        changed = {'enemy_test': []}
        files = {**self.baseline, ENEMIES: json.dumps(changed).encode()}
        (self.base / ENEMIES).write_bytes(files[ENEMIES])
        (self.resources / 'snapshots/bundled.json').write_bytes(manifest(2, files))
        self.assertEqual(self.open().current.game_catalog('enemy_database'), changed)

    def test_rejects_hashed_but_unreadable_game_catalog(self):
        files = {**self.baseline, ENEMIES: b'[]'}
        path = self.base / 'invalid-catalog.zip'
        with ZipFile(path, 'w') as bundle:
            bundle.writestr('snapshot.json', manifest(2, files))
            bundle.writestr(f'objects/sha256/{digest(files[ENEMIES])}', files[ENEMIES])
        running = self.open()
        with self.assertRaisesRegex(ValueError, '游戏资料目录格式无效'):
            running.install(path)
        self.assertEqual(running.current.id, self.baseline_id)

    def test_rechecks_installed_objects_after_disk_change(self):
        store = self.open()
        snapshot = store.install(self.archive(2, map_art=b'new artwork'))
        path = snapshot.file(MAP_ART)
        self.assertEqual(path.read_bytes(), b'new artwork')
        path.write_bytes(b'bad artwork')
        # Some filesystems coalesce timestamps. Force an observable same-length change.
        import os
        stamp = path.stat().st_mtime_ns + 2_000_000_000
        os.utime(path, ns=(stamp, stamp))
        with self.assertRaisesRegex(ValueError, '校验失败'):
            snapshot.file(MAP_ART)

    def test_invalid_bundled_manifest_cannot_fall_through_to_unverified_legacy_files(self):
        path = self.resources / 'snapshots/bundled.json'
        path.write_bytes(b'invalid json')
        store = self.open()
        self.assertEqual(store.status()['problemCode'], 'DATA.RESOURCE_INVALID')
        with self.assertRaises(DataError) as caught:
            store.get()
        self.assertEqual(caught.exception.code, 'DATA.RESOURCE_INVALID')
        path.unlink()
        self.assertIsNone(self.open().get())

    def test_rejects_malformed_deployment_operators_before_activating(self):
        inner = BytesIO()
        with ZipFile(inner, 'w') as pack:
            pack.writestr('stages.json', '{"version":1,"stages":[]}')
            pack.writestr('operators.json', '{"units":[],"skills":{}}')
        raw = inner.getvalue()
        path = self.base / 'bad-deployment.zip'
        with ZipFile(path, 'w') as archive:
            archive.writestr('snapshot.json', manifest(2, {**self.baseline, LEVELS: raw}))
            archive.writestr('objects/sha256/' + digest(raw), raw)
        store = self.open()
        with self.assertRaisesRegex(ValueError, '干员或技能'):
            store.install(path)
        self.assertEqual(store.status()['installed'], [self.baseline_id])
        self.assertFalse(store.object_path(digest(raw)).exists())
        self.assertEqual(list(self.root.glob('.resource-install-*')), [])

    def test_activation_write_failure_restores_current_and_reports_disk_error(self):
        store = self.open()
        newer = store.install(self.archive(2, map_art=b'new artwork'))
        store.stage(newer.id)
        with patch('backend.app.services.resource_versions._atomic_write', side_effect=PermissionError()):
            restarted = self.open()
        self.assertEqual(restarted.current.id, self.baseline_id)
        self.assertEqual(restarted.status()['problemCode'], 'STORAGE.WRITE_FAILED')

    def test_failed_export_preserves_existing_zip(self):
        from tools.build_resource_snapshot import _export
        current = self.open().current
        output = self.base / 'existing.zip'
        output.write_bytes(b'previous export')
        with patch.object(current, 'file', return_value=None), self.assertRaises(FileNotFoundError):
            _export(current, output, None)
        self.assertEqual(output.read_bytes(), b'previous export')

    def test_renamed_thin_asset_reuses_verified_digest(self):
        value = json.loads(manifest(2, self.baseline))
        files = value['packs']['map-visuals']['files']
        renamed = MAP_ART.replace('tiles.webp', 'terrain.webp')
        files[renamed] = files.pop(MAP_ART)
        path = self.base / 'renamed-thin.zip'
        with ZipFile(path, 'w') as bundle:
            bundle.writestr('snapshot.json', json.dumps(value))
        snapshot = self.open().install(path)
        self.assertEqual(snapshot.file(renamed).read_bytes(), self.baseline[MAP_ART])


if __name__ == '__main__':
    unittest.main()
