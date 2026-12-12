"""Atomic, incremental shop checkpoints; fixtures never touch runtime history."""
import json
from threading import Event, Thread

import pytest

from backend.app.errors import StorageError
from backend.app.services.garrison_report_store import ArchiveVersionChanged, GarrisonReportStore
from backend.app.storage.garrison_archive import GarrisonArchive
from backend.test_shop_history import sample


SESSION = 'a' * 32


def report(session=SESSION):
    return {'captureSessionId': session, 'rounds': {'3': {}}, 'players': {'1': '甲'},
            'capture': {'stageId': 'fixture', 'stageSeed': 5, 'self': 1}}


def observe(store, sequence):
    store.shop_history.observe(SESSION, sample(sequence, 0))


def save(store, revision):
    store.save(store.with_shop_history(report()), finished=False, revision=revision)


def test_old_report_read_and_export_derive_survivor_assists_without_rewriting_archive(tmp_path):
    store = GarrisonReportStore(tmp_path)
    old = report()
    old['players'] = {str(seat): str(seat) for seat in (1, 2, 3, 4)}
    old['capture'].update(transport='pc_memory', round=6)
    online = ('1', '2', '4')
    connections = {'1': 1, '2': 1, '3': 3, '4': 1}
    def result(seat):
        return dict(seat=int(seat), round=6, finished=True, total=30, killed=30, escaped=0,
                    escapedIds=[], escapedTokenIds=[], escapedEnemies=[])

    old['rounds'] = {
        '5': {'phase': 'settle', 'seat_connections': connections},
        '6': {'phase': 'settle', 'seat_connections': connections, 'leaks_status': 'reported',
              'leaks': dict.fromkeys(online, 0), 'hp_costs': dict.fromkeys(online, 0),
              'local_result': result('1'), 'peer_results': {seat: result(seat) for seat in ('2', '4')},
              'sourceStates': {f'leaks.{seat}': {'collectionState': 'current', 'source': 'memory',
                                                'comparisonState': 'pending', 'sourceFrame': 100}
                               for seat in online}},
    }
    store.save(old, finished=True, revision=1)
    restored = store.read(SESSION, include_shop=False)
    exported = json.loads(b''.join(store.export_chunks(SESSION)))['report']
    for value in (restored, exported):
        row = value['rounds']['6']
        assert row['assists_others'] == dict.fromkeys(online, 0)
        assert row['assist_confirmation'] == 'verified_zero_leaks'
    original = store.archive.report(SESSION)
    assert 'assists_others' not in original['rounds']['6']
    assert original['archive']['revision'] == 1


def test_rows_commit_incrementally_and_report_only_checkpoint_keeps_shop_token(tmp_path):
    store = GarrisonReportStore(tmp_path)
    for sequence in range(1, 131):
        observe(store, sequence)
    save(store, 1)
    assert not list(tmp_path.glob('*.shop')) and not list(tmp_path.glob('*.json'))
    first = store.read(SESSION, include_shop=False)['shopHistoryRef']['token']
    writes = store.archive.metrics()['rowsWritten']
    save(store, 2)
    assert store.archive.metrics()['rowsWritten'] == writes
    assert store.read(SESSION, include_shop=False)['shopHistoryRef']['token'] == first
    observe(store, 131)
    save(store, 3)
    assert store.archive.metrics()['rowsWritten'] == writes + 1
    assert store.shop_page(SESSION, 130, 1, None)['rows'][0]['seq'] == 131


def test_late_enrichment_updates_one_old_row_and_preserves_empty_and_frame(tmp_path):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    save(store, 1)
    original = store.read(SESSION, include_shop=False)['shopHistoryRef']['token']
    value = sample(1, 0)
    value['chessState'] = {'hand': [], 'sourceFrame': 17}
    store.shop_history.observe(SESSION, value)
    save(store, 2)
    page = store.shop_page(SESSION, 0, 1, None)
    assert page['rows'][0]['hand'] == {'items': [], 'sourceFrame': 17}
    assert store.archive.metrics()['rowsWritten'] == 2
    with pytest.raises(ArchiveVersionChanged):
        store.shop_page(SESSION, 0, 1, None, original)


def test_commit_ack_does_not_erase_a_newer_same_row_enrichment(tmp_path, monkeypatch):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    checkpoint = store.with_shop_history(report())
    entered, release = Event(), Event()
    def pause(_db):
        entered.set()
        assert release.wait(3)
    monkeypatch.setattr(store.archive, '_before_commit', pause)
    worker = Thread(target=lambda: store.save(checkpoint, finished=False, revision=1))
    worker.start()
    assert entered.wait(3)
    value = sample(1, 0)
    value['chessState'] = {'hand': [], 'sourceFrame': 25}
    store.shop_history.observe(SESSION, value)
    release.set()
    worker.join(3)
    assert store.shop_history.pending_count(SESSION) == 1
    monkeypatch.setattr(store.archive, '_before_commit', lambda _db: None)
    save(store, 2)
    assert store.shop_history.pending_count(SESSION) == 0
    assert store.read(SESSION)['shopHistory']['rows'][0]['hand']['sourceFrame'] == 25


def test_failure_rolls_back_report_and_rows_and_leaves_dirty_for_retry(tmp_path, monkeypatch):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    save(store, 1)
    observe(store, 2)
    def fail(_db):
        raise OSError('injected full disk')
    with monkeypatch.context() as guard:
        guard.setattr(store.archive, '_before_commit', fail)
        with pytest.raises(StorageError):
            save(store, 2)
    assert store.read(SESSION)['archive']['revision'] == 1
    assert store.archive.page(SESSION, 0, 5, None)['total'] == 1
    assert store.shop_history.pending_count(SESSION) == 1
    save(store, 2)
    assert store.archive.page(SESSION, 0, 5, None)['total'] == 2


def test_immediate_history_barrier_commits_observed_rows_before_first_checkpoint(tmp_path):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    page = store.shop_page(SESSION, 0, 5, None)
    assert page['total'] == 1 and page['rows'][0]['seq'] == 1
    assert GarrisonReportStore(tmp_path).shop_page(SESSION, 0, 5, None)['total'] == 1
    save(store, 0)
    assert store.read(SESSION)['capture']['stageId'] == 'fixture'


def test_cross_session_barrier_waits_for_a_complete_recovery_checkpoint(tmp_path):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    save(store, 1)
    target = 'b' * 32
    saved = store.find_resumable('fixture', 5, seat=1)
    store.shop_history.resume(target, saved, 'fixture', 5, seat=1)
    with pytest.raises(StorageError):
        store.shop_page(target, 0, 5, None)
    assert store.archive.report(SESSION)['rounds'] == {'3': {}}
    store.save(store.with_shop_history(report(target)), finished=False, revision=1)
    assert store.shop_page(target, 0, 5, None)['total'] == 1


def test_same_archive_cannot_mix_known_identity_after_initial_placeholder(tmp_path):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    save(store, 1)
    changed = report()
    changed['capture']['stageSeed'] = 6
    with pytest.raises(StorageError):
        store.save(changed, finished=False, revision=2)
    assert store.read(SESSION)['capture']['stageSeed'] == 5


def test_resuming_optional_unavailable_history_still_restores_settlement(tmp_path):
    store = GarrisonReportStore(tmp_path)
    store.save({**report(), 'shopHistoryStatus': 'unavailable'}, finished=False, revision=1)
    resumed = store.find_resumable('fixture', 5, seat=1)
    assert resumed['rounds'] == {'3': {}} and resumed['_shopResumeRows'] == ()


def test_identity_projection_deduplicates_without_impersonating_full_history(tmp_path):
    store = GarrisonReportStore(tmp_path)
    for sequence in range(1, 51):
        value = sample(sequence, 0)
        value['chessState'] = {'sourceFrame': sequence, 'hand': [{'id': 4, 'chessId': 'piece',
                                                               'characterId': 'char_test', 'squadType': 1}]}
        store.shop_history.observe(SESSION, value)
    save(store, 1)
    result = store.shop_identities(SESSION, 3)
    assert len(result['rows']) == 1 and len(result['rows'][0]['hand']['items']) == 1
    assert store.archive.page(SESSION, 0, 1, None)['total'] == 50
    exported = json.loads(b''.join(store.export_chunks(SESSION)))
    assert len(exported['rows']) == 50 and exported['shopArchiveVersion'] == 1


def test_late_identity_verification_rebases_a_pending_same_row_enrichment(tmp_path):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    save(store, 1)
    row = store.read(SESSION)['shopHistory']['rows'][0]
    row = {**row, 'coin': 0, 'economySource': 'pc_scene', 'economyObservedAt': 'same'}
    store.save({**report(), 'shopHistory': {'schema': 1, 'rows': [row]}}, finished=False, revision=2)
    restarted = GarrisonReportStore(tmp_path)
    value = sample(1, 0)
    value['shop'].update(coin=0, economySource='pc_scene', economyObservedAt='same')
    value['chessState'] = {'sourceFrame': 31, 'hand': []}
    restarted.shop_history.observe(SESSION, value)
    resumed = restarted.find_resumable('fixture', 5, seat=1)
    restarted.shop_history.resume(SESSION, resumed, 'fixture', 5, seat=1)
    save(restarted, 3)
    assert restarted.read(SESSION)['shopHistory']['rows'][0]['hand'] == {'sourceFrame': 31, 'items': []}


def test_actual_history_gap_survives_reopen_and_is_in_page_coverage(tmp_path):
    store = GarrisonReportStore(tmp_path)
    store.shop_history._pending_limit = 700
    observe(store, 1)
    save(store, 1)
    page = store.shop_page(SESSION, 0, 5, None)
    assert page['coverage']['state'] == 'partial'
    restarted = GarrisonReportStore(tmp_path)
    restarted.save(report(), finished=False, revision=2)
    assert restarted.shop_page(SESSION, 0, 5, None)['coverage']['state'] == 'partial'


def test_rejected_observation_watermark_survives_restart_without_a_row(tmp_path):
    store = GarrisonReportStore(tmp_path)
    store.shop_history._pending_limit = 700
    observe(store, 1)
    save(store, 1)
    assert store.archive.row_revision(SESSION) == 0
    assert store.read(SESSION, include_shop=False)['archive']['shopWatermark'] == 1
    reopened = GarrisonReportStore(tmp_path)
    saved = reopened.find_resumable('fixture', 5, seat=1)
    assert saved['_shopRowRevision'] == 1
    reopened.shop_history.resume(SESSION, saved, 'fixture', 5, seat=1)
    value = sample(2, 0)
    value['shop']['sourceFrame'] = 37
    reopened.shop_history.observe(SESSION, value)
    assert reopened.shop_history.changes(SESSION)[0].revision == 2
    save(reopened, 2)
    assert reopened.read(SESSION)['shopHistory']['rows'][0]['sourceFrame'] == 37
    assert reopened.read(SESSION, include_shop=False)['archive']['shopWatermark'] == 2


def test_cross_session_copy_keeps_producer_floor_after_source_fifo_and_restart(tmp_path):
    store = GarrisonReportStore(tmp_path)
    for sequence in range(1, 6):
        observe(store, sequence)
    save(store, 1)
    rows = store.archive.page(SESSION, 0, 10, None)['rows']
    target = 'b' * 32
    store.shop_history.resume(target, store.find_resumable('fixture', 5, seat=1), 'fixture', 5, seat=1)
    store.save(store.with_shop_history(report(target)), finished=False, revision=1)
    assert store.read(SESSION, include_shop=False) is None
    assert store.archive.row_revision(target) == 0
    assert store.read(target, include_shop=False)['archive']['shopWatermark'] == 5
    reopened = GarrisonReportStore(tmp_path)
    saved = reopened.find_resumable('fixture', 5, seat=1)
    assert saved['_shopRowRevision'] == 5
    reopened.shop_history.resume(target, saved, 'fixture', 5, seat=1)
    value = sample(6, 0)
    value['shop']['sourceFrame'] = 600
    reopened.shop_history.observe(target, value)
    assert reopened.shop_history.changes(target)[0].revision == 6
    reopened.save(reopened.with_shop_history(report(target)), finished=False, revision=2)
    actual = reopened.archive.page(target, 0, 10, None)['rows']
    assert actual[:5] == rows and actual[-1]['sourceFrame'] == 600


def test_watermark_and_rows_roll_back_together_without_acknowledging_newer_dirty(tmp_path, monkeypatch):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    save(store, 1)
    observe(store, 2)
    def fail(_db):
        raise OSError('injected failed checkpoint')
    with monkeypatch.context() as guard:
        guard.setattr(store.archive, '_before_commit', fail)
        with pytest.raises(StorageError):
            save(store, 2)
    assert store.read(SESSION, include_shop=False)['archive']['shopWatermark'] == 1
    assert store.archive.page(SESSION, 0, 10, None)['total'] == 1
    assert store.shop_history.committed(SESSION) == 1
    assert store.shop_history.changes(SESSION)[0].revision == 2
    assert GarrisonReportStore(tmp_path).find_resumable('fixture', 5, seat=1)['_shopRowRevision'] == 1
    save(store, 2)
    assert store.read(SESSION, include_shop=False)['archive']['shopWatermark'] == 2


@pytest.mark.parametrize('stored_floor', [None, 0, 20])
def test_recovery_uses_greater_row_revision_and_floor_and_report_only_save_cannot_lower_it(tmp_path, stored_floor):
    store = GarrisonReportStore(tmp_path)
    for sequence in range(1, 6):
        observe(store, sequence)
    save(store, 1)
    with store.archive.transaction(write=True) as db:
        document = json.loads(db.execute('SELECT payload FROM reports WHERE session=?', (SESSION,)).fetchone()[0])
        if stored_floor is None:
            document['archive'].pop('shopWatermark', None)
        else:
            document['archive']['shopWatermark'] = stored_floor
        db.execute('UPDATE reports SET payload=? WHERE session=?', (json.dumps(document), SESSION))
    expected = max(stored_floor or 0, 5)
    reopened = GarrisonReportStore(tmp_path)
    assert reopened.find_resumable('fixture', 5, seat=1)['_shopRowRevision'] == expected
    reopened.save(report(), finished=False, revision=2)
    assert reopened.read(SESSION, include_shop=False)['archive']['shopWatermark'] == expected


@pytest.mark.parametrize('invalid', [-1, True, '2', None])
def test_invalid_checkpoint_watermark_cannot_commit_or_ack(tmp_path, invalid):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    checkpoint = {**store.with_shop_history(report()), '_shopWatermark': invalid}
    with pytest.raises((StorageError, ValueError)):
        store.save(checkpoint, finished=False, revision=1)
    assert store.archive.report(SESSION) is None
    assert store.shop_history.pending_count(SESSION) == 1
    assert store.shop_history.committed(SESSION) == 0


def test_join_host_checkpoints_preserves_highest_producer_floor():
    base, earlier = report(), report('b' * 32)
    joined = GarrisonReportStore._join_host_checkpoints(
        [{**base, '_shopRowRevision': 5}, {**earlier, '_shopRowRevision': 20}], 'fixture', 5, 1)
    assert joined['_shopRowRevision'] == 20


def test_streaming_export_rejects_fifo_removal_instead_of_completing_partial_json(tmp_path, monkeypatch):
    from backend.app.services import garrison_report_store
    store = GarrisonReportStore(tmp_path)
    for sequence in range(1, 141):
        observe(store, sequence)
    save(store, 1)
    stream = store.export_chunks(SESSION)
    chunks = [next(stream), next(stream)]
    monkeypatch.setattr(garrison_report_store, '_MAX_MATCHES', 1)
    other = report('b' * 32)
    other['capture']['stageSeed'] = 6
    store.save(other, finished=False, revision=1)
    assert store.archive.report(SESSION) is None
    with pytest.raises(ArchiveVersionChanged):
        chunks.extend(stream)
    assert not b''.join(chunks).endswith(b'\n]}')


@pytest.mark.parametrize('projection', ['operations', 'identities'])
def test_derived_pages_reject_disappearing_archive_between_row_pages(tmp_path, monkeypatch, projection):
    store = GarrisonReportStore(tmp_path)
    for sequence in range(1, 141):
        observe(store, sequence)
    save(store, 1)
    original = store.archive.page
    def remove_after_page(*args, **kwargs):
        page = original(*args, **kwargs)
        if args[1] == 0:
            store.archive.delete((SESSION,))
        return page
    monkeypatch.setattr(store.archive, 'page', remove_after_page)
    with pytest.raises(ArchiveVersionChanged):
        if projection == 'operations':
            store.operations_page(SESSION)
        else:
            store.shop_identities(SESSION, 3)


def test_report_backed_operations_still_check_archive_after_projection(tmp_path, monkeypatch):
    from backend.app.storage import garrison_queries
    store = GarrisonReportStore(tmp_path)
    store.save({**report(), 'records': []}, finished=False, revision=1)
    original = garrison_queries.operations_page
    def remove_during_projection(*args):
        result = original(*args)
        store.archive.delete((SESSION,))
        return result
    monkeypatch.setattr(garrison_queries, 'operations_page', remove_during_projection)
    with pytest.raises(ArchiveVersionChanged):
        store.operations_page(SESSION)


@pytest.mark.parametrize('failure', ['empty', 'count'])
def test_row_iteration_rejects_a_short_page_before_the_expected_count(tmp_path, monkeypatch, failure):
    from backend.app.storage.garrison_archive import ArchiveRevisionChanged
    store = GarrisonReportStore(tmp_path)
    for sequence in range(1, 141):
        observe(store, sequence)
    save(store, 1)
    original = store.archive.page
    def inconsistent_page(*args, **kwargs):
        page = original(*args, **kwargs)
        if args[1] == 128:
            if failure == 'empty':
                page['rows'] = []
            else:
                page['total'] = 129
        return page
    monkeypatch.setattr(store.archive, 'page', inconsistent_page)
    with pytest.raises(ArchiveRevisionChanged):
        list(store.archive.iter_rows(SESSION))


@pytest.mark.parametrize('query', ['shop', 'operations', 'identities', 'export'])
def test_explicit_version_is_not_a_successful_empty_result_after_archive_deletion(tmp_path, query):
    store = GarrisonReportStore(tmp_path)
    save(store, 1)
    token = store.read(SESSION, include_shop=False)['shopHistoryRef']['token']
    store.archive.delete((SESSION,))
    with pytest.raises(ArchiveVersionChanged):
        if query == 'shop':
            store.shop_page(SESSION, 0, 5, None, token)
        elif query == 'operations':
            store.operations_page(SESSION, token=token)
        elif query == 'identities':
            store.shop_identities(SESSION, 3, token)
        else:
            b''.join(store.export_chunks(SESSION, token))


def test_verified_cross_session_copy_streams_in_the_same_transaction(tmp_path):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    first = store.shop_history.rows[0]
    rows = [{**first, 'seq': sequence, 'items': [{'slotId': 0, 'chessId': 'wide_' + 'x' * 10000}]}
            for sequence in range(300)]
    store.save({**report(), 'shopHistory': {'schema': 1, 'rows': rows}}, finished=False, revision=1)
    target = 'b' * 32
    resumed = store.find_resumable('fixture', 5, seat=1)
    store.shop_history.resume(target, resumed, 'fixture', 5, seat=1)
    store.save(store.with_shop_history(report(target)), finished=False, revision=1)
    assert store.archive.page(target, 299, 1, None)['rows'][0] == rows[-1]
    assert store.read(SESSION) is None


def test_committed_history_is_not_retained_as_an_unbounded_capture_tuple(tmp_path):
    store = GarrisonReportStore(tmp_path)
    for sequence in range(1, 501):
        observe(store, sequence)
        save(store, sequence)
    assert store.shop_history.pending_count(SESSION) == 0
    assert store.shop_history.memory_bytes() < 32 * 1024
    assert store.archive.page(SESSION, 499, 1, None)['rows'][0]['seq'] == 500


def test_archive_quota_does_not_publish_partial_checkpoint(tmp_path):
    archive = GarrisonArchive(tmp_path / 'small.sqlite3', match_limit=2000)
    store = GarrisonReportStore(tmp_path, archive=archive)
    observe(store, 1)
    save(store, 1)
    for sequence in range(2, 8):
        observe(store, sequence)
    with pytest.raises(StorageError):
        save(store, 2)
    assert store.read(SESSION)['archive']['revision'] == 1
    assert store.archive.page(SESSION, 0, 50, None)['total'] == 1


def test_legacy_files_migrate_once_remain_untouched_and_cannot_resurrect_after_fifo(tmp_path, monkeypatch):
    from backend.app.services import garrison_report_store as module
    legacy = {**report(), 'archive': {'schema': 1, 'finished': False, 'revision': 7},
              'shopHistory': {'schema': 1, 'rows': [{**sample(1, 0)['shop'],
                  'round': 3, 'seat': 1, 'seq': 1, 'kind': 'baseline'}]}}
    path = tmp_path / f'{SESSION}.json'
    raw = json.dumps(legacy, ensure_ascii=False).encode()
    path.write_bytes(raw)
    store = GarrisonReportStore(tmp_path)
    assert store.read(SESSION)['shopHistory']['rows'][0]['seq'] == 1
    assert path.read_bytes() == raw
    monkeypatch.setattr(module, '_MAX_MATCHES', 1)
    newer = report('b' * 32)
    newer['capture']['stageSeed'] = 6
    store.save(newer, finished=False, revision=1)
    store = GarrisonReportStore(tmp_path)
    assert store.read(SESSION) is None
    assert path.read_bytes() == raw


def test_wide_pages_return_next_offset_without_skipping_rows(tmp_path, monkeypatch):
    from backend.app.storage import garrison_archive as module
    monkeypatch.setattr(module, 'PAGE_LIMIT', 1200)
    store = GarrisonReportStore(tmp_path)
    for sequence in range(1, 9):
        observe(store, sequence)
    save(store, 1)
    offset, sequences = 0, []
    while True:
        page = store.shop_page(SESSION, offset, 8, None)
        sequences.extend(row['seq'] for row in page['rows'])
        offset = page.get('nextOffset', offset + len(page['rows']))
        if offset >= page['total']:
            break
    assert sequences == list(range(1, 9))
    exported = json.loads(b''.join(store.export_chunks(SESSION)))
    assert [row['seq'] for row in exported['rows']] == sequences


def test_capture_and_writer_share_one_work_set_allowance(tmp_path, monkeypatch):
    from backend.app.services.garrison_archive_writer import ArchiveWriter
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    store.work_budget.limit = store.work_budget.used() + 64
    writer = ArchiveWriter(store)
    monkeypatch.setattr(writer, '_start', lambda: False)
    writer.submit(report(), False, 1)
    assert writer.metrics()['capacityFailures'] == 1
    assert writer.metrics()['pendingSessions'] == 0
    assert store.shop_history.pending_count(SESSION) == 1
    assert store.work_budget.used() <= store.work_budget.limit


def test_shared_immutable_row_versions_do_not_prevent_the_writer_from_draining(tmp_path, monkeypatch):
    from backend.app.services.garrison_archive_writer import ArchiveWriter, _weight
    store = GarrisonReportStore(tmp_path)
    for sequence in range(1, 51):
        observe(store, sequence)
    own_report_bytes = _weight(store.with_shop_history(report()))
    store.work_budget.limit = store.work_budget.used() + own_report_bytes
    writer = ArchiveWriter(store)
    monkeypatch.setattr(writer, '_start', lambda: False)
    writer.submit(report(), False, 1)
    assert writer.metrics()['capacityFailures'] == 0
    assert writer.metrics()['pendingSessions'] == 1
    assert store.work_budget.used() == store.work_budget.limit
    writer._drain()
    assert store.shop_history.pending_count(SESSION) == 0
    assert store.work_budget.used() == store.shop_history.memory_bytes()


def test_session_allowance_covers_capture_and_writer_owners_together():
    from backend.app.storage.garrison_budget import ArchiveWorkBudget
    budget = ArchiveWorkBudget()
    assert budget.replace('history', 10, sessions=('one', 'two', 'three'))
    assert budget.replace('writer', 10, sessions=('three', 'four'))
    assert not budget.replace('writer', 10, sessions=('four', 'five'))
    assert budget.used() == 20


def test_two_capture_sources_share_one_writer_and_owner_scoped_flush(tmp_path, monkeypatch):
    from backend.app.services.garrison_capture import GarrisonCapture
    from backend.app.services.garrison_host_capture import HostCapture
    store = GarrisonReportStore(tmp_path)
    guest = GarrisonCapture('unused', report_store=store)
    host = HostCapture(notify=lambda: None, report_store=store)
    assert guest._archive_writer is host._writer is store.archive_writer()
    entered, release = Event(), Event()
    def pause(_db):
        entered.set()
        assert release.wait(3)
    monkeypatch.setattr(store.archive, '_before_commit', pause)
    observe(store, 1)
    guest._archive_writer.submit(report(), False, 1, owner=guest._archive_owner)
    assert entered.wait(3)
    assert not guest._archive_writer.flush(0, owner=guest._archive_owner)
    assert host._writer.flush(0, owner=host._archive_owner)
    other = 'b' * 32
    store.shop_history.observe(other, sample(1, 0))
    host_report = report(other)
    host_report['capture']['stageSeed'] = 6
    host._writer.submit(host_report, False, 1, owner=host._archive_owner)
    assert host._writer.metrics()['pendingSessions'] == 1
    assert store.work_budget.used() >= host._writer.metrics()['pendingBytes']
    release.set()
    assert host._writer.flush(3, owner=host._archive_owner)
    assert guest._archive_writer.flush(3, owner=guest._archive_owner)
    assert store.shop_page(SESSION, 0, 5, None)['total'] == 1
    assert store.shop_page(other, 0, 5, None)['total'] == 1


def test_checkpoint_batch_and_watermark_cannot_ack_an_interleaved_observation(tmp_path, monkeypatch):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    batch_read, new_row = Event(), Event()
    old_changes = store.shop_history.changes
    def interleave(session):
        result = old_changes(session)
        batch_read.set()
        assert new_row.wait(2)
        return result
    monkeypatch.setattr(store.shop_history, 'changes', interleave)
    def producer():
        batch_read.wait(.05)
        observe(store, 2)
        new_row.set()
    thread = Thread(target=producer)
    thread.start()
    checkpoint = store.with_shop_history(report())
    thread.join(3)
    assert checkpoint['_shopWatermark'] == max(change.revision for change in checkpoint['_shopBatch']) == 1
    store.save(checkpoint, finished=False, revision=1)
    # Inspect the commit before a barrier gets any chance to repair a bad ack.
    assert store.archive.page(SESSION, 0, 5, None)['total'] == 1
    assert store.shop_history.committed(SESSION) == 1
    assert store.read(SESSION, include_shop=False)['archive']['shopWatermark'] == 1
    assert store.shop_history.pending_count(SESSION) == 1
    assert store.shop_page(SESSION, 0, 5, None)['total'] == 2


def test_row_only_flush_cannot_replace_a_concurrent_new_report_body(tmp_path, monkeypatch):
    from threading import current_thread
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    save(store, 1)
    observe(store, 2)
    before_flush_save, release, full_done = Event(), Event(), Event()
    original = store.save
    def intercept(document, **options):
        if current_thread().name == 'shop-barrier-fixture':
            before_flush_save.set()
            assert release.wait(3)
        return original(document, **options)
    monkeypatch.setattr(store, 'save', intercept)
    flusher = Thread(target=lambda: store.flush_shop(SESSION), name='shop-barrier-fixture')
    flusher.start()
    assert before_flush_save.wait(3)
    def full_checkpoint():
        store.save({**report(), 'rounds': {'4': {'marker': 'newer'}}}, finished=False, revision=2)
        full_done.set()
    full = Thread(target=full_checkpoint)
    full.start()
    try:
        assert not full_done.wait(.2)
    finally:
        release.set()
        flusher.join(3)
        full.join(3)
    assert store.read(SESSION, include_shop=False)['rounds'] == {'4': {'marker': 'newer'}}
    assert store.archive.page(SESSION, 0, 5, None)['total'] == 2


def test_idle_owner_flush_does_not_claim_durability_after_a_write_failure(tmp_path, monkeypatch, caplog):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    writer = store.archive_writer()
    def fail(_db):
        raise OSError('injected write failure')
    monkeypatch.setattr(store.archive, '_before_commit', fail)
    writer.submit(report(), False, 1, owner='fixture-owner')
    assert writer.flush(3, owner='fixture-owner')
    assert writer.metrics()['failedSessions'] == 1
    assert store.shop_history.committed(SESSION) == 0
    assert store.shop_history.pending_count(SESSION) == 1
    assert store.archive.report(SESSION) is None
    assert any(getattr(record, 'evt', None) == 'garrison.archive.save'
               and getattr(record, 'code', None) == 'STORAGE.WRITE_FAILED' for record in caplog.records)


def test_restore_work_set_failure_cannot_overwrite_old_rows_as_new_baselines(tmp_path):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    save(store, 1)
    saved = store.find_resumable('fixture', 5, seat=1)
    resumed = GarrisonReportStore(tmp_path)
    resumed.work_budget.limit = 1
    resumed.shop_history.resume(SESSION, saved, 'fixture', 5, seat=1)
    value = sample(1, 0)
    value['chessState'] = {'hand': [], 'sourceFrame': 300}
    resumed.shop_history.observe(SESSION, value)
    assert resumed.shop_history.changes(SESSION) == ()
    assert resumed.shop_history.health(SESSION)['state'] == 'partial'
    before = store.archive.page(SESSION, 0, 1, None)['rows']
    resumed.save(resumed.with_shop_history(report()), finished=False, revision=2)
    assert resumed.archive.page(SESSION, 0, 1, None)['rows'] == before
    assert resumed.read(SESSION, include_shop=False)['archive']['storage']['state'] == 'partial'


def test_resume_query_rejects_a_work_set_instead_of_publishing_a_partial_tuple(tmp_path):
    from backend.app.storage.garrison_archive import ArchiveCapacityError
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    save(store, 1)
    with pytest.raises(ArchiveCapacityError):
        store.archive.resume_rows(SESSION, byte_limit=1)
    assert len(store.archive.resume_rows(SESSION)) == 1


def test_migration_changed_source_rolls_back_without_a_receipt(tmp_path, monkeypatch):
    from backend.app.storage import garrison_legacy
    legacy = {**report(), 'archive': {'schema': 1, 'finished': False},
              'shopHistory': {'schema': 1, 'rows': [{**sample(1, 0)['shop'],
                  'round': 3, 'seat': 1, 'seq': 1, 'kind': 'baseline'}]}}
    path = tmp_path / f'{SESSION}.json'
    path.write_text(json.dumps(legacy), encoding='utf8')
    original, calls = garrison_legacy.changes, []
    def changing(root, document):
        calls.append(1)
        yield from original(root, document)
        if len(calls) == 2:
            path.write_text(json.dumps({**legacy, 'players': {'1': 'changed'}}), encoding='utf8')
    monkeypatch.setattr(garrison_legacy, 'changes', changing)
    store = GarrisonReportStore(tmp_path)
    with pytest.raises(StorageError):
        store.read(SESSION, strict=True)
    assert store.archive.report(SESSION) is None
    assert not store.archive.imported(path.name)


def test_main_baseline_observation_fields_frames_and_first_seen_order_remain_equal():
    import os
    import subprocess
    import types
    from pathlib import Path
    from backend.app.services.garrison_shop_history import ShopHistory
    commit = '9512cc92ba8b80d96c05a8c277b058a615ddc650'
    source = subprocess.check_output(['git', 'show', commit + ':backend/app/services/garrison_shop_history.py'],
        text=True, encoding='utf8', cwd=Path(__file__).resolve().parents[1],
        env={key: value for key, value in os.environ.items() if not key.startswith('GIT_CONFIG_')})
    baseline = types.ModuleType('backend.app.services._review_baseline_shop_history')
    baseline.__package__ = 'backend.app.services'
    exec(compile(source, '<main-baseline-shop-history>', 'exec'), baseline.__dict__)
    old, current = baseline.ShopHistory(), ShopHistory()
    for sequence, goods_type in [(1, 1), (1, 0), (2, 1), (3, 1), (2, 0)]:
        value = sample(sequence, 0)
        value['shop']['goodsType'] = goods_type
        value['shop']['sourceFrame'] = sequence * 31 + goods_type
        value['chessState'] = {'sourceFrame': sequence * 29, 'hand': []}
        value['preparationLineup'] = {'sourceFrame': sequence * 17, 'items': []}
        old.observe(SESSION, value)
        current.observe(SESSION, value)
    assert current.rows == old.rows


def _v2_archive(path):
    import sqlite3
    from backend.app.storage.garrison_archive import _SCHEMA
    with sqlite3.connect(path) as db:
        for sql in _SCHEMA:
            db.execute(sql.replace(', evidence_watermark INTEGER NOT NULL DEFAULT 0,\n        evidence_bytes INTEGER NOT NULL DEFAULT 0', ''))
        document = {**report(), 'archive': {'schema': 1, 'finished': False}, 'marker': 'before'}
        db.execute('''INSERT INTO reports(session,payload,revision,match_key,seat,finished,saved_ns)
                      VALUES(?,?,?,?,?,?,?)''', (SESSION, json.dumps(document), 1, 'old-match', 1, 0, 1))
        db.execute('PRAGMA user_version=2')
    return GarrisonArchive(path)


@pytest.mark.parametrize('bad_backup', ['truncated', 'empty-v2', 'wrong-version'])
def test_v2_upgrade_rejects_invalid_existing_backup_and_preserves_source(tmp_path, bad_backup):
    import sqlite3
    path = tmp_path / 'archive.sqlite3'
    archive = _v2_archive(path)
    target = path.with_suffix('.pre-evidence-v2.sqlite3')
    if bad_backup == 'truncated':
        target.write_bytes(b'SQLite format 3\0incomplete')
    else:
        with sqlite3.connect(target) as db:
            db.execute('PRAGMA user_version=' + ('2' if bad_backup == 'empty-v2' else '1'))
    before, original = target.read_bytes(), path.read_bytes()
    with pytest.raises((StorageError, ValueError)):
        with archive.transaction():
            pass
    assert path.read_bytes() == original and target.read_bytes() == before
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 2


@pytest.mark.parametrize('has_previous', [False, True])
def test_v2_backup_publish_failure_leaves_v2_and_no_false_final_backup(tmp_path, monkeypatch, has_previous):
    import sqlite3
    from contextlib import closing
    from pathlib import Path
    path = tmp_path / 'archive.sqlite3'
    archive = _v2_archive(path)
    target = path.with_suffix('.pre-evidence-v2.sqlite3')
    if has_previous:
        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(target)) as backup:
            source.backup(backup)
    old_backup = target.read_bytes() if has_previous else None
    original = Path.replace
    def busy(source, destination):
        if destination == target:
            raise PermissionError('backup publication denied')
        return original(source, destination)
    monkeypatch.setattr(Path, 'replace', busy)
    with pytest.raises(StorageError):
        with archive.transaction():
            pass
    if has_previous:
        assert target.read_bytes() == old_backup
    else:
        assert not target.exists()
    assert not list(tmp_path.glob('*.pending.sqlite3*'))
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 2


def test_v2_backup_interrupted_copy_cannot_publish_a_partial_final(tmp_path, monkeypatch):
    import sqlite3
    from backend.app.storage import garrison_archive as module
    path = tmp_path / 'archive.sqlite3'
    archive = _v2_archive(path)
    connect = sqlite3.connect
    class InterruptedSource:
        def __init__(self, db):
            self.db = db
        def __getattr__(self, key):
            return getattr(self.db, key)
        def backup(self, target):
            target.execute('CREATE TABLE partial_copy(value TEXT)')
            raise OSError('interrupted SQLite backup')
    def interrupted(target, *args, **kwargs):
        db = connect(target, *args, **kwargs)
        return InterruptedSource(db) if target == path.as_uri() + '?mode=ro' else db
    monkeypatch.setattr(module.sqlite3, 'connect', interrupted)
    with pytest.raises(StorageError):
        with archive.transaction():
            pass
    assert not path.with_suffix('.pre-evidence-v2.sqlite3').exists()
    assert not list(tmp_path.glob('*.pending.sqlite3*'))
    with connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 2


def test_v2_upgrade_capacity_refusal_happens_before_copy_and_keeps_source(tmp_path, monkeypatch):
    from backend.app.resource_control.budget import BudgetExceeded
    path = tmp_path / 'archive.sqlite3'
    archive = _v2_archive(path)
    before = path.read_bytes()
    def no_space(_amount):
        raise BudgetExceeded('injected migration space refusal')
    def must_not_copy():
        raise AssertionError('copy started before admission')
    monkeypatch.setattr(archive._migration_quota, 'reserve', no_space)
    monkeypatch.setattr(archive, '_backup_v2', must_not_copy)
    with pytest.raises(BudgetExceeded):
        with archive.transaction():
            pass
    assert path.read_bytes() == before and not path.with_suffix('.pre-evidence-v2.sqlite3').exists()


def test_v2_upgrade_recovers_only_its_reserved_pending_backup(tmp_path):
    path = tmp_path / 'archive.sqlite3'
    archive = _v2_archive(path)
    pending = path.with_suffix('.pre-evidence-v2.pending.sqlite3')
    pending.write_bytes(b'interrupted backup')
    unrelated = tmp_path / 'user-backup.sqlite3'
    unrelated.write_bytes(b'not ours')
    with archive.transaction() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 3
    assert not pending.exists() and unrelated.read_bytes() == b'not ours'


def test_valid_older_v2_backup_is_refreshed_before_upgrade(tmp_path):
    import sqlite3
    from contextlib import closing
    path = tmp_path / 'archive.sqlite3'
    archive = _v2_archive(path)
    target = path.with_suffix('.pre-evidence-v2.sqlite3')
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(target)) as backup:
        source.backup(backup)
    with sqlite3.connect(path) as db:
        document = json.loads(db.execute('SELECT payload FROM reports').fetchone()[0])
        document['marker'] = 'latest-v2'
        db.execute('UPDATE reports SET payload=?,revision=2,saved_ns=2', (json.dumps(document),))
    with archive.transaction() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 3
    with sqlite3.connect(target) as backup:
        assert backup.execute('PRAGMA user_version').fetchone()[0] == 2
        assert backup.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert json.loads(backup.execute('SELECT payload FROM reports').fetchone()[0])['marker'] == 'latest-v2'


def test_v2_upgrade_reserves_backup_and_journal_overlap_until_commit(tmp_path):
    import sqlite3
    from contextlib import contextmanager
    path = tmp_path / 'archive.sqlite3'
    archive = _v2_archive(path)
    observations = []
    class Quota:
        @contextmanager
        def reserve(self, amount):
            observations.append(('reserve', amount))
            assert amount >= 2 * path.stat().st_size
            yield
            with sqlite3.connect(path) as db:
                observations.append(('released', db.execute('PRAGMA user_version').fetchone()[0]))
    archive._migration_quota = Quota()
    with archive.transaction():
        pass
    assert observations[-1] == ('released', 3)


def test_shop_watermark_and_evidence_owner_coexist_without_copying_locks(tmp_path, monkeypatch):
    from backend.app.services.garrison_evidence import EvidenceJournal, EvidenceWorkBudget
    store = GarrisonReportStore(tmp_path)
    journal = EvidenceJournal(SESSION, budget=EvidenceWorkBudget(store.work_budget))
    observe(store, 1)
    journal.record(3, 'leaks.1', 'protocol', 0, 'old', 300)
    entered, release = Event(), Event()
    def paused(_db):
        entered.set()
        assert release.wait(3)
    monkeypatch.setattr(store.archive, '_before_commit', paused)
    writer = store.archive_writer()
    writer.submit({**report(), **journal.checkpoint()}, False, 1)
    assert entered.wait(3)
    observe(store, 2)
    journal.record(3, 'leaks.1', 'protocol', 1, 'new', 400)
    release.set()
    assert writer.flush(3)
    with store.archive.transaction() as db:
        row = db.execute('SELECT payload,evidence_watermark FROM reports').fetchone()
        assert row['evidence_watermark'] == 1
        assert json.loads(row['payload'])['archive']['shopWatermark'] == 1
        assert not any(key.startswith(('_shop', '_evidence')) for key in json.loads(row['payload']))
        assert json.loads(db.execute('SELECT payload FROM settlement_evidence').fetchone()[0])['sourceFrame'] == 300
    assert journal.committed == store.shop_history.committed(SESSION) == 1
    assert journal.checkpoint()['_evidenceBatch'][0].revision == 2
    assert store.shop_history.changes(SESSION)[0].revision == 2
    writer.submit({**report(), **journal.checkpoint()}, False, 2)
    assert writer.flush(3)
    assert journal.committed == store.shop_history.committed(SESSION) == 2
    assert not journal.checkpoint()['_evidenceBatch'] and not store.shop_history.changes(SESSION)
