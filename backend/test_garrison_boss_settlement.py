"""End-of-round player totals have a different source from ranks and hit uplinks."""
from dataclasses import replace
from pathlib import Path
from struct import pack

import pytest

from backend.app.services.garrison_capture import GarrisonCapture
from backend.app.services.garrison_protocol_report import MatchScope, ProtocolAnalysis
from backend.app.services.garrison_report import BattleReportHistory
from backend.app.services.garrison_report_store import GarrisonReportStore
from backend.app.services.garrison_wire import Framer


SESSION = 'a' * 32
SCOPE = MatchScope(SESSION, 'mode_multi_hard', 'stage', 14, 6, 1, scene_address=20, stage_seed=42)
TOTALS = {1: 1200, 2: 400, 3: 200, 4: 0}


def scene(analysis, number, phase, totals):
    body = pack('!bBBqH', 1, phase, number, 0, len(totals))
    body += b''.join(pack('!BBBBhBBBBi', seat, 0, 1, 3, 20, 2, 0, 0, 0, damage)
                     for seat, damage in totals.items())
    frame, = Framer('down').feed(pack('!II', len(body), 302) + body)
    analysis._frame('down', frame)


def sample(number, phase, **evidence):
    return {'round': number, 'phase': phase, 'stageId': 'stage', 'modeId': 'mode_multi_hard',
            'selfSeat': 1, 'players': [], 'reportEvidence': evidence}


def observe_boss():
    analysis = ProtocolAnalysis()
    analysis.synchronize(SCOPE)
    scene(analysis, 14, 6, TOTALS)
    history = BattleReportHistory()
    report = history.observe(SESSION, sample(14, 6, bossHp=2000), protocol=analysis.snapshot('connected'))
    assert 'boss_settlement' not in report['rounds'][14]
    return analysis, history, report


@pytest.mark.parametrize('phase', [7, 8])
def test_explicit_settlement_has_all_reported_seats_and_true_zero(phase):
    analysis, history, report = observe_boss()
    scene(analysis, 14, phase, TOTALS)
    report = history.refresh_protocol(report, analysis.snapshot('connected'), None)
    row = report['rounds'][14]
    assert row['boss_settlement'] == TOTALS
    assert row['boss_settlement_source'] == 'protocol_scene'
    assert row['boss_status'] == 'settlement' and row['boss_ended']
    assert row['boss_percent'] == {1: 60, 2: 20, 3: 10, 4: 0}


def test_delayed_scene_reaches_the_previous_round_on_disk_without_a_new_sample(tmp_path):
    analysis, _, _ = observe_boss()
    store = GarrisonReportStore(tmp_path)
    capture = GarrisonCapture(Path('unused'), report_store=store)
    capture._session = SESSION
    try:
        for number, phase in [(14, 6), (15, 3)]:
            capture._set(0, 'active', session=SESSION, value=sample(number, phase))
        analysis.synchronize(replace(SCOPE, round=15, phase=3))
        scene(analysis, 15, 3, TOTALS)
        assert not analysis.snapshot('connected')['rounds'].get(14, {}).get('protocol_boss_settlement')
        scene(analysis, 14, 7, TOTALS)
        assert analysis._wire_scope == (15, 3)
        capture._protocol_report_updated(SESSION, analysis.snapshot('connected'))
        capture._archive_writer.flush()
        archived = store.read(SESSION, strict=True)
        assert archived['rounds']['14']['boss_settlement'] == {str(k): v for k, v in TOTALS.items()}
        assert 'boss_settlement' not in archived['rounds']['15']
    finally:
        capture.close()


@pytest.mark.parametrize('case', ['different_session', 'different_seed', 'different_scene', 'next_boss',
                                  'expired', 'wrong_seats', 'negative_value', 'non_boss', 'preparation'])
def test_unsafe_sources_never_settle_the_old_boss(case, monkeypatch):
    analysis, history, report = observe_boss()
    scope = replace(SCOPE, round=15, phase=3)
    changes = {'different_session': {'session': 'b' * 32}, 'different_seed': {'stage_seed': 12},
               'different_scene': {'scene_address': 77}, 'next_boss': {'phase': 6}}
    monkeypatch.setattr('backend.app.services.garrison_protocol_report.monotonic', lambda: 10.)
    analysis.synchronize(replace(scope, **changes.get(case, {})))
    if case == 'expired':
        monkeypatch.setattr('backend.app.services.garrison_protocol_report.monotonic', lambda: 27.)
    totals = {1: 1200, 2: 400} if case == 'wrong_seats' else {**TOTALS, 2: -1} if case == 'negative_value' else TOTALS
    number, phase = {'preparation': (15, 3), 'non_boss': (13, 7)}.get(case, (14, 7))
    scene(analysis, number, phase, totals)
    report = history.refresh_protocol(report, analysis.snapshot('connected'), None)
    assert not any('boss_settlement' in row for row in report['rounds'].values())


def test_conflicting_protocol_results_yield_to_validated_memory_settlement():
    analysis, history, report = observe_boss()
    scene(analysis, 14, 7, TOTALS)
    report = history.refresh_protocol(report, analysis.snapshot('connected'), None)
    assert report['rounds'][14]['boss_settlement'] == TOTALS
    scene(analysis, 14, 7, {**TOTALS, 1: 1222})
    report = history.refresh_protocol(report, analysis.snapshot('connected'), None)
    assert 'boss_settlement' not in report['rounds'][14]
    assert 'boss_percent' not in report['rounds'][14]
    report = history.observe(SESSION, sample(14, 7, bossDamage={**TOTALS, 1: 1234}),
                             protocol=analysis.snapshot('connected'))
    assert report['rounds'][14]['boss_settlement'][1] == 1234
    assert report['rounds'][14]['boss_settlement_source'] == 'memory_scene'


def test_non_boss_round_cannot_promote_runtime_totals_left_over_from_a_boss():
    analysis = ProtocolAnalysis()
    scope = replace(SCOPE, phase=4)
    analysis.synchronize(scope)
    scene(analysis, 14, 4, TOTALS)
    analysis.synchronize(replace(scope, phase=7))
    scene(analysis, 14, 7, TOTALS)
    history = BattleReportHistory()
    report = history.observe(SESSION, sample(14, 7), protocol=analysis.snapshot('connected'))
    assert 'boss_settlement' not in report['rounds'][14]


def test_protocol_does_not_replace_existing_memory_settlement_or_reset_its_status():
    analysis, history, _ = observe_boss()
    memory = {**TOTALS, 1: 1400}
    report = history.observe(SESSION, sample(14, 7, bossDamage=memory))
    scene(analysis, 14, 7, TOTALS)
    report = history.refresh_protocol(report, analysis.snapshot('connected'), None)
    assert report['rounds'][14]['boss_settlement'] == memory
    assert report['rounds'][14]['boss_settlement_source'] == 'memory_scene'
    report = history.observe(SESSION, sample(14, 6, bossBoard=[{'player': 1, 'damage': 199, 'identifier': 9}]))
    assert report['rounds'][14]['boss_status'] == 'settlement'
