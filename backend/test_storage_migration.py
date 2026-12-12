from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import pytest

from backend.app.storage.migration_verifier import verify_migration_root
from backend.app.storage import WorkspaceStorage
from backend.app.storage.garrison_archive import GarrisonArchive


def files(root: Path) -> dict[str, bytes]:
    return {file.relative_to(root).as_posix(): file.read_bytes()
            for file in root.rglob('*') if file.is_file()}


def test_verify_migration_opening_databases_is_read_only(tmp_path):
    root = tmp_path / 'copy'
    store = WorkspaceStorage(root / 'storage' / 'workspaces.sqlite3')
    store.handle('timeline', {'op': 'read'})
    baseline = files(root)
    assert verify_migration_root(root) == {'databases': 1, 'snapshots': 0}
    assert files(root) == baseline


def test_verify_migration_rejects_missing_deployment_snapshot(tmp_path):
    store = WorkspaceStorage(tmp_path / 'storage' / 'workspaces.sqlite3')
    store.handle('deployment', {
        'op': 'write',
        'data': {'key': 'ro1:test', 'snapshotId': 'a' * 64, 'plan': {}, 'squad': {}, 'updateLegacySquad': True},
    }, retain_resource=lambda ident: None)
    baseline = files(tmp_path)
    with pytest.raises(ValueError, match='缺少布置方案引用'):
        verify_migration_root(tmp_path)
    assert files(tmp_path) == baseline


def test_verify_migration_rejects_missing_pending_resource_activation(tmp_path):
    versions = tmp_path / 'resource_versions'
    versions.mkdir()
    activation = versions / 'activation.json'
    activation.write_text(json.dumps({'pending': '5' * 64}), encoding='utf-8')
    baseline = files(tmp_path)
    with pytest.raises(ValueError, match='缺少已启用或待启用资源版本'):
        verify_migration_root(tmp_path)
    assert files(tmp_path) == baseline


def test_verify_migration_rejects_referenced_artifact_corruption(tmp_path):
    media = tmp_path / 'art'
    (media / 'files').mkdir(parents=True)
    raw = b'referenced media bytes'
    digest = sha256(raw).hexdigest()
    relative = f'files/{digest}.png'
    object_file = media / relative
    object_file.write_bytes(raw)
    with closing(sqlite3.connect(media / 'library.sqlite3')) as db, db:
        db.execute('CREATE TABLE objects (hash TEXT, path TEXT, size INTEGER)')
        db.execute('CREATE TABLE refs (hash TEXT)')
        db.execute('INSERT INTO objects VALUES (?, ?, ?)', (digest, relative, len(raw)))
        db.execute('INSERT INTO refs VALUES (?)', (digest,))
    assert verify_migration_root(tmp_path)['databases'] == 1
    object_file.write_bytes(b'X' + raw[1:])
    with pytest.raises(ValueError, match='媒体对象校验失败'):
        verify_migration_root(tmp_path)


def test_verify_migration_rejects_a_nonempty_database_journal(tmp_path):
    store = WorkspaceStorage(tmp_path / 'storage' / 'workspaces.sqlite3')
    store.handle('timeline', {'op': 'read'})
    journal = store.path.with_suffix('.sqlite3-journal')
    journal.write_bytes(b'interrupted commit')
    with pytest.raises(ValueError, match='尚有待恢复'):
        verify_migration_root(tmp_path)
    assert journal.read_bytes() == b'interrupted commit'


def test_verify_migration_preserves_current_garrison_evidence_schema(tmp_path):
    archive = GarrisonArchive(tmp_path / 'garrison' / 'archive.sqlite3')
    with archive.transaction() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 3
    baseline = files(tmp_path)
    assert verify_migration_root(tmp_path) == {'databases': 1, 'snapshots': 0}
    assert files(tmp_path) == baseline
    with closing(sqlite3.connect(archive.path)) as db, db:
        db.execute('DROP TABLE settlement_evidence')
    with pytest.raises(ValueError, match='缺少卫戍结算证据结构'):
        verify_migration_root(tmp_path)
