"""Faults at round handoff, independently usable sources and atomic durability."""
from dataclasses import replace
import json
from struct import pack

import pytest

from backend.app.contracts import garrison_evidence_contract
from backend.app.services.garrison_evidence import EvidenceJournal
from backend.app.services.garrison_evidence import EvidenceWorkBudget
from backend.app.services.garrison_source_resolver import SourceResolver
from backend.app.services.garrison_host_session import HostSession
from backend.app.services.garrison_packets import Segment
from backend.app.services.garrison_pc_protocol import PcProtocolLane
from backend.app.services.garrison_pc_session import PcMemorySession
from backend.app.services.garrison_report_store import GarrisonReportStore
from backend.app.storage.garrison_archive import GarrisonArchive
from backend.app.storage.garrison_budget import ArchiveWorkBudget
from backend.test_garrison_pc_protocol_close import (
    ACCOUNTS, NAMES, OWNER, SEED, AssistTrace, BossTrace, SkippedAssistTrace, memory_sample,
)
from backend.test_garrison_host_session import FLOW, frame, full, scene


@pytest.mark.parametrize('trace', [AssistTrace(), BossTrace(), SkippedAssistTrace()])
def test_full_protocol_capability_routes_and_safe_enhanced_equivalence(trace):
    safe_states = []
    safe = HostSession(on_protocol_close=safe_states.append)
    trace.replay(safe.offer, lambda _: None)
    lane = PcProtocolLane(None)
    lane._capture(trace)
    wire = lane._closed[-1]
    safe_state = safe_states[-1][4]
    assert wire.protocol['rounds'] == safe_state['rounds']
    assert wire.protocol['capture'] == safe_state['capture']
    for key in safe_state.keys() - {'session'}:
        assert wire.protocol[key] == safe_state[key]
    contract = garrison_evidence_contract()
    assert set(wire.protocol) <= contract['x-protocol-root-routes'].keys()
    assert all(set(row) <= contract['x-protocol-round-routes'].keys() for row in wire.rounds.values())
    assert wire.business and wire.business['betaReport']


@pytest.mark.parametrize('broken_continuity', [False, True])
def test_suspended_numbered_self_finish_survives_until_continuous_scene(broken_continuity):
    session = HostSession()
    opening = frame(300, full(SEED, 4, 4, NAMES, accounts=ACCOUNTS, damage=(0,) * 4, self_seat=1))
    session.offer(FLOW, Segment(FLOW.local, FLOW.remote, 2000, 2, b''), 10.)
    session.offer(FLOW, Segment(FLOW.remote, FLOW.local, 1000, 16, opening), 10.01)
    session.reset('ownership_discovery_failed', preserve_transport=True)
    if broken_continuity:
        # A prior TCP/framing loss cannot be upgraded by a later OS ownership retry.
        session._suspended.suspended_continuous = False
        session.reset('ownership_discovery_failed', preserve_transport=True)
        assert not session._suspended.suspended_continuous
    finished = frame(311, pack('!BB', 4, 0) + bytes(8))
    session.offer(FLOW, Segment(FLOW.local, FLOW.remote, 2001, 16, finished), 10.02)
    assert session.verified_evidence() is None
    assert len(session._suspended.pending_settlements.rows) == (0 if broken_continuity else 1)
    costs = pack('!H', 4) + b''.join(pack('!Bh', seat, 0) for seat in range(1, 5))
    prep = frame(302, scene(5, 3, (0,) * 4)[:-20] + bytes(14) + costs)
    session.offer(FLOW, Segment(FLOW.remote, FLOW.local, 1000 + len(opening), 16, prep), 10.03)
    row = session.verified_evidence()[4]['rounds'][4]
    if broken_continuity:
        assert 'protocol_self_finish' not in row and 'protocol_help_skipped' not in row
        return
    assert row['protocol_self_finish'] == (1, ())
    assert row['protocol_help_skipped'] is True
    assert row['protocol_skip_active_seats'] == (1, 2, 3, 4)
    assert not session._active.pending_settlements.rows


def test_protocol_business_is_usable_when_memory_has_no_sample():
    lane = PcProtocolLane(None)
    lane._capture(SkippedAssistTrace())
    wire = lane._closed[-1]
    session = PcMemorySession()
    assert session.update_protocol(wire, (OWNER[0], OWNER[1] + 1)) is None
    value = session.update_protocol(wire, OWNER)
    assert value and value['meta']['transport'] == 'host_protocol'
    assert value['betaReport']['rounds'][4]['leaks'] == {1: 0, 2: 0, 3: 0, 4: 0}
    assert value['fieldStates']['battleClock']['collectionState'] == 'unavailable'
    restored = session.update(memory_sample(5, 3), 'now', OWNER)
    assert restored['captureSessionId'] == value['captureSessionId']
    assert restored['betaReport']['rounds'][4]['leaks'][1] == 0


@pytest.mark.parametrize(('leaks', 'final', 'expected', 'status'), [
    ((1, 0, 0, 0), ((1, 91, 2),), {2: 1}, 'observed'),
    ((0, 0, 0, 0), None, {1: 0, 2: 0, 3: 0, 4: 0}, 'reported'),
])
def test_assist_fallback_survives_protocol_only_to_memory_handoff(leaks, final, expected, status):
    lane = PcProtocolLane(None)
    lane._capture(SkippedAssistTrace())
    wire = lane._closed[-1]
    seats = (1, 2, 3, 4)
    row = {'protocol_phase': 'settle', 'protocol_active_seats': seats,
           'protocol_leak_totals': dict(zip(seats, leaks))}
    if final is not None:
        row['protocol_help_final'] = final
    rounds = {4: row}
    wire = replace(wire, rounds=rounds, protocol={**wire.protocol, 'rounds': rounds})

    session = PcMemorySession()
    protocol_view = session.update_protocol(wire, OWNER)
    memory_view = session.update(memory_sample(5, 3), 'later', OWNER)
    assert protocol_view['captureSessionId'] == memory_view['captureSessionId']
    for view in (protocol_view, memory_view):
        result = view['betaReport']['rounds'][4]
        assert result['assists_others'] == expected
        assert result['assists_others_status'] == status
        assert result['sourceStates']['leaks.1']['source'] == 'protocol'


def test_evidence_is_immutable_idempotent_and_acknowledged_only_after_commit(tmp_path, monkeypatch):
    budget = ArchiveWorkBudget()
    journal = EvidenceJournal('a' * 32, budget=budget)
    candidate = {'ordinary': [], 'tokens': [21]}
    journal.record(4, 'self_finish', 'memory', candidate, 'at', 300)
    original = journal.checkpoint()['_evidenceBatch'][0]
    candidate['tokens'].append(22)
    assert json.loads(original.payload)['value']['tokens'] == [21]
    journal.record(4, 'self_finish', 'memory', {'ordinary': [], 'tokens': [21]}, 'later', 400)
    assert journal.revision == 1
    store = GarrisonReportStore(tmp_path)
    report = {'captureSessionId': 'a' * 32, 'players': {1: 'one'}, 'rounds': {4: {'phase': 'settle'}},
              'capture': {'stageId': 'test', 'stageSeed': 3, 'self': 1}, **journal.checkpoint()}
    with monkeypatch.context() as patch:
        patch.setattr(store.archive, '_before_commit', lambda _: (_ for _ in ()).throw(OSError('disk full')))
        with pytest.raises(Exception):
            store.save(report, finished=False, revision=1)
    assert journal.committed == 0 and journal.checkpoint()['_evidenceBatch']
    store.save(report, finished=False, revision=1)
    assert journal.committed == 1 and not journal.checkpoint()['_evidenceBatch']
    with store.archive.transaction() as db:
        assert db.execute('SELECT COUNT(*) FROM settlement_evidence').fetchone()[0] == 1
        assert db.execute('SELECT evidence_watermark FROM reports').fetchone()[0] == 1
    assert store.read('a' * 32)['evidenceState']['persistenceState'] == 'committed'
    assert 0 < budget.used() < 1024  # The bounded de-duplication index is also charged.
    journal.retire()
    assert budget.used() == 0


def test_pending_evidence_is_bounded_without_faking_ack():
    budget = ArchiveWorkBudget(limit=2000)
    journal = EvidenceJournal('a' * 32, budget=budget)
    for index in range(200):
        journal.record(1, f'result.{index}', 'protocol', [index] * 20)
    assert budget.used() <= 2000
    assert journal.gaps > 0 and journal.committed == 0
    assert journal.state()['persistenceState'] == 'failed'


@pytest.mark.parametrize('memory,protocol,expected', [(0, 1, 0), (None, 0, 0), (False, True, False),
                                                    ([], [1], []), (None, [], [])])
def test_absence_is_not_truthiness(memory, protocol, expected):
    value, state = SourceResolver().select('value', memory, protocol)
    assert value == expected and state['collectionState'] == 'current'


def test_seat_key_normalization_cannot_create_duplicate_json_keys():
    assert SourceResolver().seats('boss_settlement', {'1': 0}, {1: 200, 2: 30}) == {'1': 0, '2': 30}


def test_resume_restores_committed_watermark_without_promoting_origin_frames():
    journal = EvidenceJournal('a' * 32)
    journal.restore({'committedWatermark': 200, 'evidenceBytes': 1024})
    journal.record(5, 'leaks.1', 'memory', 0, 'then', 17)
    assert journal.revision == 201 and journal.committed == 200
    resolver = SourceResolver(journal=journal)
    resolver.restore_origins({'rounds': {'5': {'leaks': {'1': 0}, 'sourceStates': {
        'leaks.1': {'source': 'memory', 'sourceFrame': 17, 'observedAt': 'then'}}}}})
    value, state = resolver.select('leaks.1', 0, 1, number=5, observed_at='now', source_frame=300)
    assert value == 0 and state['sourceFrame'] == 17 and state['observedAt'] == 'then'
    assert state['collectionState'] == 'last_known'


def test_evidence_migration_is_backed_up_and_cascades_with_match(tmp_path):
    import sqlite3
    from backend.app.storage.garrison_archive import _SCHEMA
    path = tmp_path / 'archive.sqlite3'
    with sqlite3.connect(path) as db:
        for sql in _SCHEMA:
            db.execute(sql.replace(", evidence_watermark INTEGER NOT NULL DEFAULT 0,\n        evidence_bytes INTEGER NOT NULL DEFAULT 0", ''))
        db.execute('PRAGMA user_version=2')
    archive = GarrisonArchive(path)
    with archive.transaction() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 3
    with sqlite3.connect(path.with_suffix('.pre-evidence-v2.sqlite3')) as backup:
        assert backup.execute('PRAGMA user_version').fetchone()[0] == 2
        assert backup.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    store = GarrisonReportStore(tmp_path, archive=archive)
    journal = EvidenceJournal('a' * 32)
    journal.record(1, 'leaks.1', 'memory', 0)
    store.save({'captureSessionId': 'a' * 32, 'players': {}, 'rounds': {}, **journal.checkpoint()}, finished=True, revision=1)
    with archive.transaction(write=True) as db:
        db.execute('DELETE FROM reports WHERE session=?', ('a' * 32,))
        assert db.execute('SELECT COUNT(*) FROM settlement_evidence').fetchone()[0] == 0


def test_protocol_and_journal_share_one_pending_allowance():
    from backend.app.services.garrison_host_recovery import PendingSettlements
    parent = ArchiveWorkBudget(limit=16 * 1024 * 1024)
    budget = EvidenceWorkBudget(parent)
    journal = EvidenceJournal('a' * 32, budget=budget)
    pending = PendingSettlements(budget)
    event = {'kind': 'self_finish', 'round': 4, 'normal': tuple(range(1, 15000))}
    # The queue retains parsed frame events with the original round, not a game pointer.
    # dataclasses.replace is used by the production queue.
    from dataclasses import make_dataclass
    candidate = make_dataclass('Candidate', ['event'])(event)
    for _ in range(4):
        pending.offer(candidate, 4)
    for index in range(200):
        journal.record(4, f'metric.{index}', 'memory', list(range(100)))
    assert budget.used() <= 2 * 1024 * 1024 and parent.used() == budget.used()
    assert pending.dropped or journal.gaps
    pending.clear()
    journal.close()
    assert parent.used() == 0


def test_protocol_changes_drive_host_when_memory_keeps_returning_none():
    from threading import Event
    from backend.app.services.garrison_host_capture import HostCapture
    lane = PcProtocolLane(None)
    lane._capture(SkippedAssistTrace())
    first = replace(lane._closed[-1], closed=False)
    second = replace(first, version=first.version + 1, scope=replace(first.scope, round=6),
                     business={**first.business, 'round': 6})
    available = [first]
    stop = Event()
    seen = []
    def notify():
        view = host.take_pending_snapshot()
        if view.get('round'):
            seen.append(view['round'])
            available[0] = second
            if view['round'] == 6:
                stop.set()
    class Protocol:
        def snapshot(self, *_):
            return available[0]
        def offer_scene(self, *_):
            pass
        def closed_snapshot(self, *_):
            return None
    host = HostCapture(notify=notify, report_store=None, read_pc_scene=lambda _: None,
                       pc_scene_owner=lambda: ('process', (*OWNER, 1)))
    host._enhanced = True
    try:
        host._capture_memory(stop, Event(), Protocol())
        assert seen == [5, 6]
        assert host.snapshot()['meta']['transport'] == 'host_protocol'
    finally:
        host._scene_poll.close()


def test_resumed_journal_uses_the_archived_match_and_monotonic_watermark(tmp_path):
    store = GarrisonReportStore(tmp_path)
    first = PcMemorySession()
    before = first.update(memory_sample(4, 4, reportEvidence={'selfBattle': {
        'seat': 1, 'finished': True, 'escapedIds': [], 'escapedTokenIds': []}}), 'then', OWNER)
    store.save(first.archive_report(before['betaReport']), finished=False, revision=1)
    saved = store.read(before['captureSessionId'])
    second = PcMemorySession(resume_report=store.pc_memory_history)
    after = second.update(memory_sample(5, 3), 'now', OWNER)
    assert after['captureSessionId'] == before['captureSessionId']
    assert second._journal.match == after['captureSessionId'] == second._resolver.match
    assert second._journal.committed == saved['evidenceState']['committedWatermark']


def test_archived_protocol_killer_never_becomes_a_memory_candidate():
    from backend.app.services.garrison_report_evidence import restored_escapes, pc_assist_rows
    from backend.app.services.garrison_report import BattleReportHistory
    prior = {'owner': 1, 'instance': 22, 'token': False, 'killer': 2,
             'killerSource': 'protocol', 'escapeSource': 'protocol'}
    restored, = restored_escapes([prior])
    current = {'protocol_assists': [{**prior, 'killer': 3}], 'protocol_help_final': ((1, 22, 3),),
               'protocol_active_seats': (1, 2, 3), 'protocol_leak_totals': {1: 1, 2: 0, 3: 0}}
    selected = pc_assist_rows({(1, 22): restored}, current)
    assert selected[1, 22]['killer'] == 3 and selected[1, 22]['killerSource'] == 'protocol'
    history = BattleReportHistory()
    history._pc_memory = True
    history._merge_escapes(5, [restored])
    memory = {k: v for k, v in prior.items() if k not in ('killerSource', 'escapeSource')}
    merged = history._merge_escapes(5, [{**memory, 'killer': 4}])
    assert merged[1, 22]['killer'] == 4 and not merged[1, 22].get('killerConflict')


def test_archived_protocol_leak_cannot_override_new_memory_zero(tmp_path):
    from backend.test_garrison_source_resolver import wire
    store = GarrisonReportStore(tmp_path)
    first = PcMemorySession()
    sample = memory_sample(5, 4)
    original = first.update(sample, 'then', OWNER, wire=wire(sample, {
        5: {'protocol_phase': 'self', 'protocol_self_finish': (1, (44,))}}))
    assert original['betaReport']['rounds'][5]['leaks'] == {1: 1}
    store.save(first.archive_report(original['betaReport']), finished=False, revision=1)
    second = PcMemorySession(resume_report=store.pc_memory_history)
    native = memory_sample(5, 4, reportEvidence={'selfBattle': {
        'seat': 1, 'finished': True, 'escapedIds': [], 'escapedTokenIds': []}})
    value = second.update(memory_sample(6, 3, _reportTransitions=[native]), 'now', OWNER)
    row = value['betaReport']['rounds'][5]
    assert row['leaks'][1] == 0 and row['sourceStates']['leaks.1']['source'] == 'memory'
