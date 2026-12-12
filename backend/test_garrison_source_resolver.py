"""Memory is independently valid; disagreement is evidence, never a veto."""
import logging

from app.services.garrison_pc_protocol import ProtocolEvidence, _evidence
from app.services.garrison_pc_session import PcMemorySession
from app.services.garrison_protocol_report import MatchScope
from app.services.garrison_report import BattleReportHistory
from app.services.garrison_report_evidence import pc_assist_rows
from backend.test_garrison_pc_protocol_close import OWNER, memory_sample


def wire(sample, rounds, preview=None):
    scope = MatchScope('isolated', sample['modeId'], sample['stageId'], sample['round'],
                       sample['phase'], sample['selfSeat'], stage_seed=sample['stageSeed'])
    accounts = tuple(sorted((p['seat'], p['_accountDigest']) for p in sample['players']))
    return ProtocolEvidence(scope, accounts, OWNER, preview, None, rounds, '2026-12-08T20:00:00Z')


def test_memory_zero_survives_protocol_disagreement_with_error(caplog):
    sample = memory_sample(5, 4, reportEvidence={'selfBattle': {
        'seat': 1, 'finished': True, 'escapedIds': [], 'escapedTokenIds': [], 'escaped': 0}})
    session = PcMemorySession()
    with caplog.at_level(logging.ERROR):
        result = session.update(sample, 'now', OWNER,
                                wire=wire(sample, {5: {'protocol_self_finish': (1, (44,)),
                                                       'protocol_phase': 'self'}}))
    row = result['betaReport']['rounds'][5]
    assert row['leaks'][1] == 0
    assert row['sourceStates']['leaks.1']['comparisonState'] == 'different'
    assert row['sourceStates']['leaks.1']['collectionState'] == 'current'
    assert any(getattr(r, 'evt', '') == 'garrison.source.discrepancy' for r in caplog.records)


def test_boss_fills_each_missing_seat_and_preserves_memory_zero():
    row = {'boss_settlement': {1: 0}, 'boss_damage': {1: 0}, 'boss_settlement_source': 'memory_scene'}
    BattleReportHistory._merge_boss_settlement(row, {1: 200, 2: 50, 3: 0, 4: 0})
    assert row['boss_settlement'] == {1: 0, 2: 50, 3: 0, 4: 0}


def test_memory_killer_is_not_overwritten_by_protocol_final():
    result = pc_assist_rows({(1, 44): {'owner': 1, 'instance': 44, 'token': False, 'killer': 2}}, {
        'protocol_assists': ({'owner': 1, 'instance': 44, 'token': False, 'killer': 3},),
        'protocol_help_final': ((1, 44, 3),), 'protocol_active_seats': (1, 2, 3, 4),
        'protocol_leak_totals': {1: 1, 2: 0, 3: 0, 4: 0}})
    assert result[(1, 44)]['killer'] == 2


def test_native_preview_is_not_replaced_and_empty_is_a_value():
    session = PcMemorySession()
    for native in ([], [{'enemyId': 'memory', 'count': 1}]):
        value = {'round': 5, 'enemyPreview': native}
        assert not session._apply_protocol_preview(value, [{'round': 5, 'enemyId': 'wire', 'count': 2}])
        assert value['enemyPreview'] == native


def test_protocol_adapter_does_not_drop_business_results():
    sample = memory_sample()
    entry = wire(sample, {})
    protocol = {'rounds': {5: {'protocol_boss_settlement': {1: 0}, 'protocol_boss_hp': 200,
                              'protocol_pieces': (), 'boss_protocol_rank': []}}, 'opening': [],
                'capture': {'tcp_gaps': 2}, 'inventoryChanges': (), 'squad_names': ()}
    result = _evidence((1, entry.scope, entry.accounts, None, protocol), OWNER)
    assert result.rounds == protocol['rounds']
    assert result.protocol['capture'] == {'tcp_gaps': 2}
