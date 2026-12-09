from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from backend.app.errors import StorageError
from backend.app.storage import WorkspaceConflict, WorkspaceStorage


def scope(index):
    return {'topic': 'rogue_6', 'storageId': f'{index:032x}'}


def conditions(difficulty=1, node_key=None, node=None):
    return {'run': {'difficulty': difficulty}, 'nodeKey': node_key, 'node': node or {}}


def call(store, kind, op, data=None, revision=None, **kwargs):
    return store.handle(kind, {'op': op, 'data': data, 'revision': revision}, **kwargs)


@pytest.fixture
def store(tmp_path):
    return WorkspaceStorage(tmp_path / 'db' / 'workspaces.sqlite3')


def test_deployment_history_reads_metadata_then_only_selected_plan_and_squad(store):
    first, second = 'a' * 64, 'b' * 64
    level = 'obt/roguelike/ro1_n_1_4'
    other = level + '_unrelated'
    selected = level + ':normal'
    for key, snapshot, marker in [(selected, first, 1), (selected, second, 2), (other + ':normal', first, 3)]:
        call(store, 'deployment', 'write', {'key': key, 'snapshotId': snapshot, 'plan': {'marker': marker},
             'squad': {'marker': marker}, 'squadSnapshotId': snapshot, 'updateLegacySquad': snapshot == second},
             retain_resource=lambda ident: None)
    with store._database.transaction(write=True) as db:
        db.execute('UPDATE deployment_plans SET payload = ? WHERE plan_key = ?', ('unrelated invalid JSON', other + ':normal'))
    history = call(store, 'deployment', 'history-index', {'levelPath': level, 'snapshotId': second})
    assert history['data'] == [{'key': selected, 'snapshotId': first}]
    target = call(store, 'deployment', 'read-target',
                  {'key': selected, 'snapshotId': first, 'squadSnapshotId': first, 'updateLegacySquad': False})
    assert target['revision'] == history['revision']
    assert target['data'] == {'version': 1, 'squad': {}, 'plans': {selected: {'marker': 2}},
                              'planSnapshots': {selected: second},
                              'versionedPlans': {f'{first}/{selected}': {'marker': 1}},
                              'squadsBySnapshot': {first: {'marker': 3}}}


def test_roguelike_fifo_uses_first_save_and_reopen(store):
    for index in range(30):
        call(store, 'roguelike', 'write', conditions(), run_scope=scope(index))
    call(store, 'roguelike', 'write', conditions(2), run_scope=scope(0))
    call(store, 'roguelike', 'write', conditions(), run_scope=scope(30))
    reopened = WorkspaceStorage(store.path)
    assert call(reopened, 'roguelike', 'read', run_scope=scope(0))['data'] is None
    assert call(reopened, 'roguelike', 'read', run_scope=scope(1))['data']['run'] == {'difficulty': 1}
    assert call(reopened, 'roguelike', 'read', run_scope=scope(30))['data'] is not None


def test_failed_roguelike_eviction_also_rolls_back_the_new_record(store):
    for index in range(30):
        call(store, 'roguelike', 'write', conditions(), run_scope=scope(index))
    with store._database.transaction(write=True) as db:
        db.execute('''CREATE TRIGGER fail_eviction BEFORE DELETE ON roguelike_conditions
                      BEGIN SELECT RAISE(ABORT, 'test eviction failure'); END''')
    with pytest.raises(StorageError) as failure:
        call(store, 'roguelike', 'write', conditions(), run_scope=scope(30))
    assert failure.value.code == 'STORAGE.WRITE_FAILED'
    assert call(store, 'roguelike', 'read', run_scope=scope(0))['data'] is not None
    assert call(store, 'roguelike', 'read', run_scope=scope(30))['data'] is None


def test_roguelike_conflicts_or_failed_writes_preserve_rows_and_revision(store):
    first = call(store, 'roguelike', 'write', conditions(), run_scope=scope(1))
    with pytest.raises(WorkspaceConflict):
        call(store, 'roguelike', 'write', conditions(2), revision=0, run_scope=scope(1))
    assert call(store, 'roguelike', 'read', run_scope=scope(1))['revision'] == first['revision']
    bound = call(store, 'roguelike', 'verify', run_scope={**scope(1), 'runUid': 'a' * 32})
    with pytest.raises(WorkspaceConflict):
        call(store, 'roguelike', 'write', conditions(), revision=bound['revision'],
             run_scope={**scope(1), 'runUid': 'b' * 32})
    assert call(store, 'roguelike', 'read', run_scope=scope(1))['data'] == {'version': 1, 'ambiguous': True}


def test_roguelike_migration_leaves_ambiguous_scope_unfinished_and_keeps_other_nodes(store):
    one = json.dumps(['rogue_6_level', 1, '2', '3'], separators=(',', ':'))
    two = json.dumps(['rogue_6_level', 1, '3', '3'], separators=(',', ':'))
    legacy = {'version': 1, 'run': {'difficulty': 5}, 'nodes': {one: {'gold': 0}}}
    masked = call(store, 'roguelike', 'migrate', legacy, run_scope={**scope(1), 'ambiguous': True})
    assert not masked['migrationComplete'] and not masked['migrationApplied']
    imported = call(store, 'roguelike', 'migrate', legacy, run_scope=scope(1))
    assert imported['migrationComplete'] and imported['migrationApplied']
    assert imported['data']['nodes'] == legacy['nodes']
    result = call(store, 'roguelike', 'write', conditions(6, two, {'floor': 1}), run_scope=scope(1))
    assert result['data']['nodes'] == {one: {'gold': 0}, two: {'floor': 1}}
    imported_second = call(store, 'roguelike', 'migrate', legacy, run_scope=scope(2))
    assert imported_second['migrationComplete'] and imported_second['migrationApplied']
    assert imported_second['data']['run'] == legacy['run']
    assert call(store, 'roguelike', 'read', run_scope=scope(1))['data'] == result['data']


def test_roguelike_legacy_migration_after_upgrade_never_revives_a_cleared_run(store):
    first = call(store, 'roguelike', 'migrate', run_scope=scope(1))
    assert first['migrationComplete']
    with store._database.transaction(write=True) as db:
        db.execute('DROP TABLE roguelike_legacy_receipts')
        db.execute('PRAGMA user_version = 1')
    reopened = WorkspaceStorage(store.path)
    legacy = {'version': 1, 'run': {'difficulty': 5}}
    imported = call(reopened, 'roguelike', 'migrate', legacy, run_scope=scope(2))
    assert imported['migrationApplied']
    cleared = call(reopened, 'roguelike', 'write', {'run': {}},
                   revision=imported['revision'], run_scope=scope(2))
    assert cleared['data'] is None
    replay = call(WorkspaceStorage(store.path), 'roguelike', 'migrate', legacy, run_scope=scope(2))
    assert not replay['migrationApplied'] and replay['data'] is None


def test_roguelike_stale_browser_record_cannot_mask_current_durable_settings(store):
    active = {**scope(1), 'runUid': 'current'}
    saved = call(store, 'roguelike', 'write', conditions(9), run_scope=active)
    legacy = {'version': 1, 'run': {'difficulty': 5}, 'runUid': 'old'}
    attempted = call(store, 'roguelike', 'migrate', legacy, run_scope=active)
    assert not attempted['migrationApplied']
    assert attempted['revision'] == saved['revision']
    assert attempted['data'] == saved['data']


@pytest.mark.parametrize('operation', ['read', 'verify', 'migrate', 'write'])
def test_roguelike_stale_scope_never_modifies_existing_record(store, operation):
    initial = call(store, 'roguelike', 'write', conditions(), run_scope=scope(1))
    with pytest.raises(WorkspaceConflict):
        call(store, 'roguelike', operation, {'version': 1, 'run': {'difficulty': 5}},
             run_scope={**scope(1), 'runUid': 'a' * 32}, revalidate_run=lambda: scope(2))
    assert call(store, 'roguelike', 'read', run_scope=scope(1)) == initial


def test_clearing_empty_roguelike_conditions_releases_the_queue_position(store):
    node = json.dumps(['rogue_6_level', 1, '2', '3'], separators=(',', ':'))
    first = call(store, 'roguelike', 'write', conditions(6, node, {'floor': 1}), run_scope=scope(1))
    still_saved = call(store, 'roguelike', 'write', {'run': {}}, revision=first['revision'], run_scope=scope(1))
    assert still_saved['data']['nodes'] == {node: {'floor': 1}}
    cleared = call(store, 'roguelike', 'write', {'run': {}, 'nodeKey': node},
                   revision=still_saved['revision'], run_scope=scope(1))
    assert cleared['data'] is None and cleared['revision'] == 0
    recreated = call(store, 'roguelike', 'write', conditions(), revision=0, run_scope=scope(1))
    assert recreated['revision'] > still_saved['revision']


def test_timeline_has_one_durable_slot_and_revision_check(store):
    first_data = {'schema': 'arknights-stage-strategy', 'schemaVersion': 1, 'stage': {'levelId': 'a'}}
    second_data = {**first_data, 'stage': {'levelId': 'b'}}
    first = call(store, 'timeline', 'migrate', first_data)
    assert first['data'] == first_data and first['migrationComplete'] and first['migrationApplied']
    result = call(store, 'timeline', 'write', second_data, revision=first['revision'])
    with pytest.raises(WorkspaceConflict):
        call(store, 'timeline', 'write', first_data, revision=first['revision'])
    assert call(WorkspaceStorage(store.path), 'timeline', 'read') == result


def test_deployment_versions_and_squads_write_individually_and_pin_resources(store):
    first, second = 'a' * 64, 'b' * 64
    original = {'placements': [{'unit': 'a'}]}
    updated = {'placements': [{'unit': 'b'}]}
    retained = []
    read = call(store, 'deployment', 'migrate', {
        'version': 1, 'squad': {}, 'plans': {'level:normal': original},
        'planSnapshots': {'level:normal': first}, 'squadsBySnapshot': {first: {'a': {}}},
        'versionedPlans': {first + '/level:normal': original},
    }, retain_resource=retained.append)
    assert read['migrationComplete'] and read['migrationApplied'] and retained == [first]
    call(store, 'deployment', 'write', {
        'key': 'level:normal', 'plan': updated, 'snapshotId': second,
        'squad': {'b': {}}, 'squadSnapshotId': second, 'updateLegacySquad': False,
    }, revision=read['revision'], retain_resource=retained.append)
    current = call(store, 'deployment', 'read')['data']
    assert current['plans'] == {'level:normal': updated}
    assert current['versionedPlans'] == {first + '/level:normal': original, second + '/level:normal': updated}
    assert current['squadsBySnapshot'] == {first: {'a': {}}, second: {'b': {}}}
    assert retained == [first, second]
    stable = call(store, 'deployment', 'write', {
        'key': 'level:normal', 'plan': {}, 'snapshotId': second,
        'squad': {'b': {}}, 'squadSnapshotId': second, 'updateLegacySquad': False,
    }, retain_resource=retained.append)
    call(store, 'deployment', 'write', {
        'key': 'level:normal', 'plan': original, 'snapshotId': None,
        'squad': {'a': {}}, 'squadSnapshotId': None, 'updateLegacySquad': True,
    }, revision=stable['revision'])
    current = call(store, 'deployment', 'read')['data']
    assert current['plans']['level:normal'] == original and current['planSnapshots'] == {}
    assert second + '/level:normal' in current['versionedPlans']
    assert retained == [first, second]


def test_unavailable_resource_aborts_migration_without_removing_legacy(store):
    def missing(_snapshot):
        raise FileNotFoundError('missing')

    unused = 'b' * 64
    with pytest.raises((FileNotFoundError, StorageError)):
        call(store, 'deployment', 'migrate', {
            'version': 1, 'plans': {'level:normal': {}}, 'planSnapshots': {'level:normal': unused},
        }, retain_resource=missing)
    result = call(store, 'deployment', 'read')
    assert not result['migrationComplete'] and result['data']['plans'] == {}


def test_new_deployment_reference_rechecks_resources_already_used_by_another_plan(store):
    snapshot = 'c' * 64
    first = {'key': 'first:normal', 'plan': {}, 'snapshotId': snapshot, 'squad': {},
             'squadSnapshotId': snapshot, 'updateLegacySquad': False}
    written = call(store, 'deployment', 'write', first, retain_resource=lambda _snapshot: None)

    def missing(ident):
        assert ident == snapshot
        raise FileNotFoundError('snapshot resource was removed')

    with pytest.raises(FileNotFoundError):
        call(store, 'deployment', 'write', {**first, 'key': 'second:normal'}, revision=written['revision'],
             retain_resource=missing)
    preserved = call(store, 'deployment', 'read')
    assert preserved['revision'] == written['revision']
    assert preserved['data']['plans'] == {'first:normal': {}}


def test_concurrent_new_saves_keep_exactly_thirty_roguelike_rows(store):
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda index: call(store, 'roguelike', 'write', conditions(), run_scope=scope(index)), range(36)))
    assert sum(call(store, 'roguelike', 'read', run_scope=scope(index))['data'] is not None
               for index in range(36)) == 30


@pytest.mark.parametrize('kind', ['roguelike', 'timeline', 'deployment'])
def test_only_the_committing_migration_returns_an_acknowledgement(store, kind):
    data = {
        'roguelike': {'version': 1, 'run': {'difficulty': 5}},
        'timeline': {'schema': 'arknights-stage-strategy', 'schemaVersion': 1},
        'deployment': {'version': 1, 'plans': {'level:normal': {}}},
    }[kind]
    kwargs = {'run_scope': scope(1)} if kind == 'roguelike' else {}

    def migrate(_index):
        # Each caller gets a separate database facade and a separate connection.
        return call(WorkspaceStorage(store.path), kind, 'migrate', data, **kwargs)

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(migrate, range(4)))
    assert all(response['migrationComplete'] for response in responses)
    assert sum(response['migrationApplied'] for response in responses) == 1
    assert all(response['revision'] == responses[0]['revision'] for response in responses)
    assert all(response['data'] == responses[0]['data'] for response in responses)
