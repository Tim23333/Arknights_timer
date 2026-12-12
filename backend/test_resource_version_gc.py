"""Reference-safe maintenance; every file belongs to an isolated fixture."""
import gc
import json
from pathlib import Path

import pytest

from backend.app.resource_control.budget import BudgetExceeded
from backend.app.resource_control.weighted_cache import resource_cache
from backend.app.errors import StorageError
from backend.app.storage import WorkspaceStorage
from backend import test_resource_versions as fixtures

MAP_ART = fixtures.MAP_ART


@pytest.fixture
def fixture():
    case = fixtures.ResourceVersionsTests()
    case.setUp()
    try:
        yield case
    finally:
        resource_cache.clear()
        gc.collect()
        case.doCleanups()


def test_user_install_is_pinned_but_unreferenced_objects_are_collected(fixture):
    store = fixture.open()
    ident = store.install(fixture.archive(2, map_art=b'new')).id
    orphan = store.object_path('f' * 64)
    orphan.write_bytes(b'orphan')
    status = store.storage_status()
    assert status['reclaimable'] == 6
    assert sum(status['categories'].values()) == status['used']
    result = store.maintain()
    assert result['freed'] == len(b'orphan') and not orphan.exists()
    assert store.get(ident).file(MAP_ART).read_bytes() == b'new'


def test_explicit_remove_rejects_live_readers_then_removes_only_unshared_objects(fixture):
    store = fixture.open()
    reader = store.install(fixture.archive(2, map_art=b'new'))
    ident = reader.id
    with pytest.raises(ValueError, match='reader'):
        store.remove(ident)
    del reader
    gc.collect()
    assert store.remove(ident)['removed'] >= 1
    assert ident not in store.status()['installed']
    assert store.current.file(MAP_ART).read_bytes() == fixture.baseline[MAP_ART]


def test_every_historical_plan_and_squad_is_a_gc_root(fixture):
    store = fixture.open()
    ident = store.install(fixture.archive(2, map_art=b'old-plan')).id
    db = WorkspaceStorage(store.root.parent / 'storage/workspaces.sqlite3')
    db.handle('deployment', {'op': 'write', 'data': {
        'key': 'stage:old', 'snapshotId': ident, 'plan': {}, 'squad': {}, 'updateLegacySquad': False,
        'squadSnapshotId': ident}}, retain_resource=store.retain)
    db.handle('deployment', {'op': 'write', 'data': {
        'key': 'stage:old', 'snapshotId': store.current.id, 'plan': {}, 'squad': {}, 'updateLegacySquad': False}},
        retain_resource=store.retain)
    with pytest.raises(ValueError, match='workspace'):
        store.remove(ident)
    assert store.get(ident).file(MAP_ART).read_bytes() == b'old-plan'


def test_corrupt_workspace_stops_the_whole_sweep(fixture):
    store = fixture.open()
    orphan = store.object_path('f' * 64)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b'keep')
    db = store.root.parent / 'storage/workspaces.sqlite3'
    db.parent.mkdir()
    db.write_bytes(b'corrupt database')
    with pytest.raises((ValueError, StorageError)):
        store.maintain()
    assert orphan.read_bytes() == b'keep'


def test_workspace_guard_excludes_sweep_without_holding_mutex_over_db(fixture):
    store = fixture.open()
    with store.workspace_guard():
        with pytest.raises(BudgetExceeded):
            store.maintain()
        with store.workspace_guard():
            pass
    assert store.maintain()['failed'] == 0


def test_upload_failure_cleans_its_owner_only_and_returns_reservation(fixture):
    store = fixture.open()
    unknown = store.root / 'staging/unowned.zip'
    unknown.parent.mkdir(parents=True)
    unknown.write_bytes(b'untouched')
    with pytest.raises(RuntimeError):
        with store.upload(5) as target:
            target.write_bytes(b'12345')
            raise RuntimeError('interrupted upload')
    assert list((store.root / '.jobs').glob('*')) == []
    assert store._quota.stats()['reserved'] == 0
    assert unknown.read_bytes() == b'untouched'


def test_quota_rejection_preserves_current_and_does_not_publish_a_snapshot(fixture):
    store = fixture.open()
    before = store.status()
    store._quota.limit = store._quota.stats()['used'] + 10
    with pytest.raises(BudgetExceeded):
        store.install(fixture.archive(2, map_art=b'quota-test'))
    assert store.status()['active'] == before['active']
    assert store.status()['installed'] == before['installed']
    assert not list((store.root / '.jobs').glob('*'))


def test_new_acquire_and_workspace_publish_are_barred_after_mark(fixture, monkeypatch):
    store = fixture.open()
    ident = store.install(fixture.archive(2, map_art=b'new')).id
    def race():
        with pytest.raises(BudgetExceeded):
            store.get(ident)
        with pytest.raises(BudgetExceeded):
            with store.workspace_guard():
                pass
    monkeypatch.setattr(store, '_before_sweep', race)
    store.maintain()


def test_failed_unlink_remains_counted_and_interrupted_quarantine_is_restored(fixture, monkeypatch):
    store = fixture.open()
    orphan = store.object_path('f' * 64)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b'orphan')
    original = Path.unlink
    def fail(path, *args, **kwargs):
        if path.parent.name == 'trash':
            raise PermissionError('in use')
        return original(path, *args, **kwargs)
    with monkeypatch.context() as guard:
        guard.setattr(Path, 'unlink', fail)
        assert store.maintain()['failed'] == 1
    assert store._quota.stats()['used'] >= 6
    assert orphan.exists() or list((store.root / 'trash').glob('*'))
    reopened = fixture.open()
    assert orphan.read_bytes() == b'orphan'
    assert reopened.maintain()['freed'] == 6


@pytest.mark.parametrize('failure', ['rename', 'unlink'])
def test_failed_manifest_removal_cannot_delete_its_objects(fixture, monkeypatch, failure):
    store = fixture.open()
    contents = b'keep complete failed version'
    ident = store.install(fixture.archive(2, map_art=contents)).id
    manifest = store.root / 'snapshots' / (ident + '.json')
    raw = manifest.read_bytes()
    replace, unlink = Path.replace, Path.unlink
    def blocked_replace(path, target):
        if failure == 'rename' and path == manifest:
            raise PermissionError('manifest open without delete sharing')
        return replace(path, target)
    def blocked_unlink(path, *args, **kwargs):
        if failure == 'unlink' and path.parent.name == 'trash' and path.read_bytes() == raw:
            raise PermissionError('quarantined manifest is busy')
        return unlink(path, *args, **kwargs)
    with monkeypatch.context() as guard:
        guard.setattr(Path, 'replace', blocked_replace)
        guard.setattr(Path, 'unlink', blocked_unlink)
        assert store.remove(ident)['failed'] == 1
    assert manifest.read_bytes() == raw
    assert store.get(ident).file(MAP_ART).read_bytes() == contents
    gc.collect()
    assert store.remove(ident)['failed'] == 0


def test_storage_status_neither_reconciles_unknown_manifests_nor_releases_stale_leases(fixture):
    from zipfile import ZipFile
    store = fixture.open()
    with ZipFile(fixture.archive(2, map_art=b'unknown manual version')) as package:
        raw = package.read('snapshot.json')
    ident = fixtures.digest(raw)
    manifest = store.root / 'snapshots' / (ident + '.json')
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(raw)
    blob = store.object_path(fixtures.digest(b'unknown manual version'))
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b'unknown manual version')
    store._index.lease('e' * 32, store._recovery.owner['instance'], store.current.id,
        {'owner': store._recovery.owner, 'expires': 0, 'kind': 'reader'})
    before = store._index.path.read_bytes()
    status = store.storage_status()
    assert store._index.path.read_bytes() == before
    assert status['reconciliationRequired'] is True
    assert status['reclaimable'] == 0
    assert next(row for row in status['versions'] if row['id'] == ident)['protected'] is True
    store.maintain()
    assert any(row['snapshot'] == ident and row['kind'] == 'legacy' for row in store._index.pins())
    assert not any(row['id'] == 'e' * 32 for row in store._index.leases())
    assert store.storage_status()['reconciliationRequired'] is False


def test_storage_status_cannot_recreate_a_missing_index(fixture):
    store = fixture.open()
    original = store._index.path
    held = original.with_suffix('.held')
    original.replace(held)
    try:
        with pytest.raises(StorageError):
            store.storage_status()
        assert not original.exists()
    finally:
        held.replace(original)


def test_install_http_status_then_remove_needs_no_cache_clear(fixture, monkeypatch):
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen
    from backend.app.services.webui_server import WebUiServer
    from unittest.mock import patch
    store = fixture.open()
    monkeypatch.setenv('BREEZE_DATA_ROOT', str(fixture.base / 'http-data'))
    with patch('backend.app.services.webui_server.ResourceVersions', return_value=store):
        server = WebUiServer(lambda: {}, lambda: {}, lambda *_: {}, lambda *_: {}, lambda *_: '')
    url = server.start()
    def request(path, payload=None, *, zipped=None):
        content = zipped if zipped is not None else json.dumps(payload).encode('utf8') if payload is not None else None
        headers = {'Content-Type': 'application/octet-stream' if zipped is not None else 'application/json'}
        candidate = Request(url + path, data=content, headers=headers)
        try:
            response = urlopen(candidate, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)
    try:
        code, result = request('api/resources/install', zipped=fixture.archive(2, map_art=b'http-reader-life').read_bytes())
        assert code == 200, result
        ident = result['id']
        code, result = request('api/storage/status')
        assert code == 200, result
        version = next(row for row in result['versions'] if row['id'] == ident)
        assert version['removable'] is True, version
        reader = store.get(ident)
        code, result = request('api/resources/remove', {'id': ident})
        assert code == 409 and result['code'] == 'UI.REQUEST_REJECTED', result
        assert reader.file(MAP_ART).read_bytes() == b'http-reader-life'
        del reader
        code, result = request('api/resources/remove', {'id': ident})
        assert code == 200 and result['failed'] == 0, result
    finally:
        server.stop()


def test_failed_install_discards_only_its_task_snapshot_cache(fixture):
    store = fixture.open()
    before = set(resource_cache.live_keys())
    with pytest.raises((ValueError, StorageError)):
        store.install(fixture.archive(2, map_art=b'bad-install-candidate', corrupt=True))
    after = set(resource_cache.live_keys())
    assert not {key for key in after - before if isinstance(key, tuple) and key[:2] == ('resource-snapshot', id(store))}
    assert store.current.file(MAP_ART).read_bytes() == fixture.baseline[MAP_ART]


def test_recovery_removes_only_dead_owned_jobs_and_keeps_sleeping_owner(fixture):
    from backend.app.storage.recovery import owner_identity
    store = fixture.open()
    alive = owner_identity()
    dead = {**alive, 'pid': 99999999}
    for ident, owner in [('a' * 32, alive), ('b' * 32, dead)]:
        folder = store.root / '.jobs' / ident
        folder.mkdir(parents=True)
        payload = {'schema': 1, 'id': ident, 'owner': owner, 'relative': '.jobs/' + ident,
                   'kind': 'upload', 'created': 0, 'reserved': 10}
        (folder / 'owner.json').write_text(json.dumps(payload), encoding='utf8')
        (folder / 'upload.zip').write_bytes(b'known job')
        store._index.job(ident, owner['instance'], payload)
    unknown = store.root / '.jobs' / ('c' * 32)
    unknown.mkdir()
    (unknown / 'user.txt').write_text('leave untouched')
    assert store._recovery.recover()['recoveredJobs'] == 1
    assert (store.root / '.jobs' / ('a' * 32)).exists()
    assert not (store.root / '.jobs' / ('b' * 32)).exists()
    assert (unknown / 'user.txt').read_text() == 'leave untouched'


def test_finished_job_cleanup_failure_can_retry_while_owner_stays_alive(fixture, monkeypatch):
    from backend.app.storage import recovery
    store = fixture.open()
    original = recovery.shutil.rmtree
    with monkeypatch.context() as guard:
        guard.setattr(recovery.shutil, 'rmtree', lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError('busy')))
        with store._recovery.job('upload') as (folder, _job):
            (folder / 'upload.zip').write_bytes(b'retry')
    assert folder.exists()
    assert store._recovery.recover()['recoveredJobs'] == 1
    assert not folder.exists()


def test_external_archive_reader_protects_the_object_after_snapshot_metadata_dies(fixture):
    from backend.app.services.deployment_pack import deployment_pack
    store = fixture.open()
    snapshot = store.install(fixture.archive(2, map_art=b'archive-reader'))
    ident = snapshot.id
    pack = deployment_pack(snapshot.file(fixtures.LEVELS))
    del snapshot
    gc.collect()
    with pytest.raises(ValueError, match='archive_reader'):
        store.remove(ident)
    assert pack.stages == {}
    del pack
    gc.collect()
    assert store.remove(ident)['removed'] >= 1


def test_explicit_remove_can_manage_a_corrupt_unreferenced_manifest(fixture):
    store = fixture.open()
    ident = store.install(fixture.archive(2, map_art=b'corrupt-manifest')).id
    (store.root / 'snapshots' / (ident + '.json')).write_bytes(b'broken manifest')
    with pytest.raises(ValueError):
        store.maintain()
    assert store.remove(ident)['removed'] >= 1


def test_expired_lease_needs_confirmed_dead_owner(fixture):
    from backend.app.storage.recovery import owner_identity
    store = fixture.open()
    ident = store.install(fixture.archive(2, map_art=b'lease-test')).id
    owner = owner_identity()
    token = 'd' * 32
    store._index.lease(token, owner['instance'], ident, {'owner': owner, 'expires': 0, 'kind': 'reader'})
    with pytest.raises(ValueError, match='reader'):
        store.remove(ident)
    store._index.lease(token, owner['instance'], ident,
        {'owner': {**owner, 'pid': 99999999}, 'expires': 0, 'kind': 'reader'})
    assert store.remove(ident)['removed'] >= 1


def test_import_reclaims_proven_orphans_before_refusing_capacity(fixture):
    store = fixture.open()
    orphan = store.object_path('f' * 64)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b'x' * 300000)
    store._quota.limit = store._quota.stats()['used'] + 1024
    installed = store.install(fixture.archive(2, map_art=b'after-maintenance'))
    assert installed.file(MAP_ART).read_bytes() == b'after-maintenance'
    assert not orphan.exists()


def test_activation_revalidates_cached_target_before_publishing_pending(fixture):
    store = fixture.open()
    target = store.install(fixture.archive(2, map_art=b'valid-art'))
    target.file(MAP_ART).write_bytes(b'broken-art')
    with pytest.raises(ValueError):
        store.stage(target.id)
    assert store.status()['active'] == fixture.baseline_id
    assert store.status()['pending'] is None


def test_index_repair_uses_authoritative_manifest_before_collecting_objects(fixture):
    store = fixture.open()
    ident = store.install(fixture.archive(2, map_art=b'repair-edges')).id
    with store._index.transaction(write=True) as db:
        db.execute('DELETE FROM snapshot_objects WHERE snapshot=?', (ident,))
    store.maintain()
    assert store.get(ident).file(MAP_ART).read_bytes() == b'repair-edges'


def test_unchanged_index_graph_is_not_rewritten(fixture):
    store = fixture.open()
    snapshot = store.install(fixture.archive(2, map_art=b'idempotent'))
    before = store._index.path.read_bytes()
    store._index.register(snapshot.id, snapshot.objects)
    assert store._index.path.read_bytes() == before


def test_reparse_point_and_lexical_escape_are_rejected_before_file_operations(fixture, monkeypatch):
    from backend.app.storage.recovery import safe_owned_path
    from types import SimpleNamespace
    root = fixture.root
    (root / 'objects').mkdir(parents=True)
    original = Path.lstat
    def lstat(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path == root / 'objects':
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
        return info
    with monkeypatch.context() as guard:
        guard.setattr(Path, 'lstat', lstat)
        with pytest.raises(ValueError):
            safe_owned_path(root, 'objects/sha256/' + 'a' * 64)
    for relative in ('../outside', 'objects/a:stream', 'objects/trailing. '):
        with pytest.raises(ValueError):
            safe_owned_path(root, relative)


def test_reader_index_write_failure_keeps_verified_existing_resources_readable(fixture, monkeypatch):
    from backend.app.storage.resource_index import ResourceIndex
    def fail(*_args, **_kwargs):
        raise StorageError('STORAGE.WRITE_FAILED', 'injected read-only index')
    monkeypatch.setattr(ResourceIndex, 'lease', fail)
    store = fixture.open()
    assert store.get().id == fixture.baseline_id
    assert store.get().file(MAP_ART).read_bytes() == fixture.baseline[MAP_ART]
    assert store.status()['problemCode'] == 'STORAGE.WRITE_FAILED'


def test_read_only_snapshot_verification_does_not_write_the_runtime_index(fixture):
    from types import SimpleNamespace
    from backend.app.services.resource_versions import ResourceSnapshot
    store = fixture.open()
    readonly = SimpleNamespace(root=store.root, bundled=None, builtin_file=store.builtin_file)
    before = store._index.path.read_bytes()
    snapshot = ResourceSnapshot(store.bundled.raw, readonly, bundled=True)
    snapshot.verify(lazy_builtin=True)
    assert store._index.path.read_bytes() == before


def test_pre_index_manual_snapshot_is_protected_when_origin_is_unknown(fixture):
    from zipfile import ZipFile
    store = fixture.open()
    archive = fixture.archive(2, map_art=b'manual-old')
    with ZipFile(archive) as package:
        raw = package.read('snapshot.json')
    ident = fixtures.digest(raw)
    manifest = store.root / 'snapshots' / (ident + '.json')
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(raw)
    blob = store.object_path(fixtures.digest(b'manual-old'))
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b'manual-old')
    store.maintain()
    assert store.get(ident).file(MAP_ART).read_bytes() == b'manual-old'
    assert any(row['snapshot'] == ident and row['kind'] == 'legacy' for row in store._index.pins())
