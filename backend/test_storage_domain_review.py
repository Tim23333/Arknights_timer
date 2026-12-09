"""Focused post-change review regressions; every path is an owned fixture."""
import json
from pathlib import Path

import pytest

from backend.app.services.garrison_report_store import GarrisonReportStore, ArchiveVersionChanged
from backend.app.storage.resource_index import ResourceIndex
from backend.app.storage.recovery import ResourceRecovery
from backend.test_garrison_sqlite_archive import SESSION, report


def _multi_seat_legacy(store):
    from backend.app.services.garrison_shop_history import ShopHistory
    from backend.test_shop_history import sample
    history = ShopHistory()
    for seat in (1, 2):
        value = sample(1, 0, seat=seat)
        value['shop']['sourceFrame'] = 300 + seat
        history.observe(SESSION, value)
    document = report()
    document['capture']['self'] = None
    store.save({**document, 'shopHistory': {'schema': 1, 'rows': list(history.rows)}}, finished=False, revision=1)
    return document


def test_first_owner_marker_failure_cleans_its_new_task_without_touching_neighbors(tmp_path, monkeypatch):
    recovery = ResourceRecovery(tmp_path, ResourceIndex(tmp_path / 'resource_index.sqlite3'))
    neighbor = tmp_path / 'unowned.txt'
    neighbor.write_bytes(b'keep')
    original, calls = recovery._marker, []
    def interrupted(folder, manifest):
        calls.append(1)
        if len(calls) == 1:
            (folder / '.owner.tmp').write_bytes(b'{"schema":')
            raise OSError('first owner marker interrupted')
        return original(folder, manifest)
    monkeypatch.setattr(recovery, '_marker', interrupted)
    with pytest.raises(OSError):
        with recovery.job('install'):
            raise AssertionError('unmarked task was exposed')
    assert not list((tmp_path / '.jobs').iterdir())
    assert not recovery._active and neighbor.read_bytes() == b'keep'


def test_status_reclaimable_rejects_invalid_candidate_path_before_stat_outside_root(tmp_path, monkeypatch):
    root = tmp_path / 'versions'
    index = ResourceIndex(root / 'resource_index.sqlite3')
    outside = tmp_path / 'outside.bin'
    outside.write_bytes(b'private')
    index.candidate('object', 'f' * 64, 'objects/sha256/' + 'f' * 64, '../outside.bin', 7)
    touched = []
    original = Path.is_file
    def observed(path):
        if path.resolve() == outside:
            touched.append(path)
        return original(path)
    monkeypatch.setattr(Path, 'is_file', observed)
    with pytest.raises(ValueError):
        index.reclaimable(root, set())
    assert not touched and outside.read_bytes() == b'private'


def test_legacy_unknown_seat_resume_copies_only_the_verified_target_seat(tmp_path):
    store = GarrisonReportStore(tmp_path)
    _multi_seat_legacy(store)
    target = 'b' * 32
    saved = store.find_resumable('fixture', 5, seat=1)
    assert saved['capture']['self'] is None
    store.shop_history.resume(target, saved, 'fixture', 5, seat=1)
    store.save(store.with_shop_history(report(target)), finished=False, revision=1)
    rows = store.archive.page(target, 0, 10, None)['rows']
    assert [(row['seat'], row['sourceFrame']) for row in rows] == [(1, 301)]
    assert {row['seat'] for row in store.archive.page(SESSION, 0, 10, None)['rows']} == {1, 2}
    # The pinned local main filters a full legacy archive by the same seat.
    import os
    import subprocess
    import types
    commit = '9512cc92ba8b80d96c05a8c277b058a615ddc650'
    source = subprocess.check_output(['git', 'show', commit + ':backend/app/services/garrison_shop_history.py'],
        text=True, encoding='utf8', cwd=Path(__file__).resolve().parents[1],
        env={key: value for key, value in os.environ.items() if not key.startswith('GIT_CONFIG_')})
    baseline = types.ModuleType('backend.app.services._review_baseline_resume')
    baseline.__package__ = 'backend.app.services'
    exec(compile(source, '<main-baseline-resume>', 'exec'), baseline.__dict__)
    old = baseline.ShopHistory()
    legacy = {**saved, 'shopHistory': {'schema': 1, 'rows': store.archive.page(SESSION, 0, 10, None)['rows']}}
    old.resume(target, legacy, 'fixture', 5, seat=1)
    assert rows == list(old.rows)


def test_resume_proof_is_rechecked_if_unknown_source_identity_becomes_conflicting(tmp_path):
    store = GarrisonReportStore(tmp_path)
    document = _multi_seat_legacy(store)
    target = 'b' * 32
    saved = store.find_resumable('fixture', 5, seat=1)
    store.shop_history.resume(target, saved, 'fixture', 5, seat=1)
    document['capture']['self'] = 2
    store.save(document, finished=False, revision=2)
    with pytest.raises(ArchiveVersionChanged):
        store.save(store.with_shop_history(report(target)), finished=False, revision=1)
    assert store.archive.report(target) is None
    assert store.shop_history.sources(target) == (SESSION,)


def test_host_join_keeps_origin_states_for_values_merged_from_older_segments():
    base, earlier = report(), report('b' * 32)
    first = {'source': 'memory', 'sourceFrame': 17, 'observedAt': 'first'}
    second = {'source': 'protocol', 'sourceFrame': 23, 'observedAt': 'second'}
    base['rounds'] = {'3': {'leaks': {'2': 1}, 'sourceStates': {'leaks.2': second}}}
    earlier['rounds'] = {'3': {'leaks': {'1': 0}, 'sourceStates': {'leaks.1': first}}}
    joined = GarrisonReportStore._join_host_checkpoints([base, earlier], 'fixture', 5, 1)
    assert joined['rounds']['3']['leaks'] == {'1': 0, '2': 1}
    assert joined['rounds']['3']['sourceStates'] == {'leaks.1': first, 'leaks.2': second}


def test_barrier_outcome_keeps_no_waiter_traceback(tmp_path, monkeypatch):
    from backend.app.services import garrison_archive_writer as module
    from backend.app.storage.garrison_archive import GarrisonArchive
    from backend.app.errors import StorageError
    from backend.test_garrison_sqlite_archive import observe
    store = GarrisonReportStore(tmp_path, archive=GarrisonArchive(tmp_path / 'archive.sqlite3', match_limit=1))
    observe(store, 1)
    clones, original = [], module._barrier_failure
    def cloned(error):
        value = original(error)
        clones.append(value)
        return value
    monkeypatch.setattr(module, '_barrier_failure', cloned)
    with pytest.raises(StorageError):
        store.shop_page(SESSION, 0, 5, None)
    assert len(clones) == 2 and clones[0] is not clones[1]
    assert clones[0].__traceback__ is None and clones[0].__context__ is None


def test_protocol_only_checkpoint_reuses_verified_pc_session_and_its_evidence_after_restart(tmp_path):
    from backend.app.services.garrison_pc_session import PcMemorySession
    value = {'modeId': 'mode_multi', 'stageId': 'fixture-pc', 'stageSeed': 325, 'selfSeat': 1,
             'round': 3, 'phase': 3, 'observedSeatCode': 1,
             'players': [{'seat': 1, '_accountDigest': 'a' * 64, 'name': 'one', 'hp': 10, 'connectionCode': 1},
                         {'seat': 2, '_accountDigest': 'b' * 64, 'name': 'two', 'hp': 10, 'connectionCode': 1}]}
    owner = (476, 1796551832.25)
    store = GarrisonReportStore(tmp_path)
    original = PcMemorySession(shop_history=store.shop_history)
    view = original.update(value, 'first', owner)
    original._journal.record(3, 'leaks.1', 'protocol', 0, 'first', 17)
    archived = original.archive_report(view['betaReport'])
    archived['capture'].update(source='host_protocol', transport='host_protocol')
    session = archived['captureSessionId']
    store.save(archived, finished=False, revision=1)
    with store.archive.transaction() as db:
        evidence = db.execute('SELECT event_id,payload FROM settlement_evidence WHERE session=?', (session,)).fetchall()
    reopened = GarrisonReportStore(tmp_path)
    restored = PcMemorySession(shop_history=reopened.shop_history, resume_report=reopened.pc_memory_history)
    fresh = restored.update(value, 'after restart', owner)
    assert fresh['captureSessionId'] == session
    assert restored._journal.committed >= 1
    with reopened.archive.transaction() as db:
        assert [tuple(row) for row in db.execute('SELECT event_id,payload FROM settlement_evidence WHERE session=?',
                                                (session,))] == [tuple(row) for row in evidence]
    # A conflicting process epoch or a different seat still cannot claim it.
    alien = PcMemorySession(resume_report=reopened.pc_memory_history)
    assert alien.update(value, 'other process', (owner[0], owner[1] + 1))['captureSessionId'] != session


def test_evidence_gap_survives_journal_restore_and_a_report_without_a_new_journal(tmp_path):
    from backend.app.services.garrison_evidence import EvidenceJournal
    store = GarrisonReportStore(tmp_path)
    journal = EvidenceJournal(SESSION)
    journal.record(3, 'leaks.1', 'protocol', 0, 'original', 17)
    journal.gaps = 2
    store.save({**report(), 'evidenceState': journal.state(), **journal.checkpoint()}, finished=False, revision=1)
    archived = store.read(SESSION, include_shop=False)
    restored = EvidenceJournal(SESSION)
    restored.restore(archived['evidenceState'])
    assert restored.gaps == 2 and restored.state()['persistenceState'] == 'failed'
    reopened = GarrisonReportStore(tmp_path)
    reopened.save(report(), finished=False, revision=2)
    after = reopened.read(SESSION, include_shop=False)
    assert after['evidenceState']['evidenceGaps'] == 2
    assert after['evidenceState']['persistenceState'] == 'failed'
    with reopened.archive.transaction() as db:
        saved = json.loads(db.execute('SELECT payload FROM settlement_evidence').fetchone()[0])
    assert saved['sourceFrame'] == 17 and saved['observedAt'] == 'original'
