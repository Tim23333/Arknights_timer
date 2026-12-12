"""A transient missing clock must not consume the only cross-round witness."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from core.pc import pc_garrison as garrison
from core.pc import pc_garrison_report
from core.pc.test_pc_garrison import SceneMemory


@pytest.mark.parametrize('initial_failure', ['clock', 'roster'])
def test_handoff_retries_using_fresh_roots_and_original_round(monkeypatch, initial_failure):
    memory = SceneMemory()
    reader = memory.capture()
    scope = garrison._scope(garrison.PcMemoryView(reader.reader._memory), reader.slot)
    original = replace(scope, phase=4)
    current = replace(scope, phase=3, round=scope.round + 1)
    generation = (scope.root, scope.scene, scope.stage, scope.mode, scope.seed, scope.seat, scope.server_match_digest)
    players = [{'seat': scope.seat, '_accountDigest': 'aa' * 32}]
    clock = SimpleNamespace(identity=(1, 2, 'clock'))
    reader._self_battle_witness = garrison.SelfBattleWitness(
        original, generation, clock.identity, 123, garrison._report_roster(players), frozenset({scope.seat}))
    monkeypatch.setattr(garrison, '_scope', lambda *_: current)
    calls = []
    def tail(_view, center, own, started, stamp):
        calls.append((center, own, stamp))
        return {'selfBattle': {'seat': own, 'finished': True, 'escapedIds': [], 'escapedTokenIds': []}}
    monkeypatch.setattr(pc_garrison_report, 'read_self_battle_tail', tail)
    monkeypatch.setattr(reader, '_same_manager', lambda *_: True)
    reader._read_previous_self(current, generation, None if initial_failure == 'clock' else clock,
                               0, 0, None if initial_failure == 'roster' else players, {})
    assert reader._self_battle_witness is not None and not calls
    reader._read_previous_self(current, generation, clock, 10, 20, players, {})
    assert calls == [(20, scope.seat, 123)] * 2  # The reader's existing double-read consistency guard stays enabled.
    assert reader._self_battle_witness is None
    prior, = reader._pending_reports.values()
    assert prior['round'] == original.round and prior['phase'] == 4
    assert prior['reportEvidence']['selfBattle']['escapedIds'] == []


def test_handoff_has_bounded_retries_and_rejects_a_new_clock(monkeypatch):
    memory = SceneMemory()
    reader = memory.capture()
    scope = garrison._scope(garrison.PcMemoryView(reader.reader._memory), reader.slot)
    current = replace(scope, phase=3, round=scope.round + 1)
    original = replace(scope, phase=4)
    players = [{'seat': scope.seat, '_accountDigest': 'aa' * 32}]
    reader._self_battle_witness = garrison.SelfBattleWitness(original, ('match',), (1,), 3,
        garrison._report_roster(players), frozenset({scope.seat}))
    for _ in range(5):
        reader._read_previous_self(current, ('match',), None, 0, 0, players, {})
    assert reader._self_battle_witness is None
    reader._self_battle_witness = garrison.SelfBattleWitness(original, ('match',), (1,), 3,
        garrison._report_roster(players), frozenset({scope.seat}))
    reader._read_previous_self(current, ('match',), SimpleNamespace(identity=(2,)), 10, 20, players, {})
    assert reader._self_battle_witness is None and not reader._pending_reports
