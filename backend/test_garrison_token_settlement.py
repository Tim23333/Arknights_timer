import pytest

from backend.app.services.garrison_report import BattleReportHistory


PLAYERS = [{'seat': seat, 'name': str(seat), 'hp': 30} for seat in range(1, 5)]
SEATS = frozenset(range(1, 5))
TOKEN = (12 << 16) | (1 << 8) | 2
LOST = {'owner': 2, 'instance': TOKEN, 'token': True, 'enemyId': 'token_enemy', 'escapeObserved': True}


def report_for(history, *, protocol=None, evidence=None, round_number=8, pc=True):
    return history.observe('match', {'stageId': 'stage', 'selfSeat': 2, 'players': PLAYERS,
                                    'phase': 5, 'round': round_number, 'reportEvidence': evidence or {}},
                           seed=42, pc_seats=SEATS if pc else frozenset(),
                           protocol={'session': 'match', 'rounds': {8: protocol}} if protocol else None)


@pytest.mark.parametrize('pc', [False, True])
def test_token_assist_is_additive_and_requires_an_escape_witness(pc):
    history = BattleReportHistory()
    own = {'seat': 2, 'finished': True, 'escaped': 1, 'escapedIds': [], 'escapedTokenIds': []}
    token_kill = {**LOST, 'killer': 4, 'escapeObserved': False}
    baseline = report_for(BattleReportHistory(), evidence={'selfBattle': own}, pc=pc)['rounds'][8]
    unknown = report_for(history, evidence={'selfBattle': own}, pc=pc,
                         protocol={'protocol_assists': [token_kill]})['rounds'][8]
    assert not unknown['tokenStats']['leaks']
    assert not unknown['tokenStats']['assists']
    source = {'protocol_assists': [token_kill, LOST]}
    row = report_for(history, protocol=source, pc=pc)['rounds'][8]
    assert row['tokenStats']['leaks'] == {2: 1}
    assert row['tokenStats']['assists'] == {4: 1}
    assert row['tokenStats']['unpriced'] == {2: 1}
    for field in ('leaks', 'leaks_status', 'wave_power', 'hp_costs'):
        assert row.get(field) == baseline.get(field)
    assert report_for(history, protocol=source, pc=pc)['rounds'][8]['tokenStats'] == row['tokenStats']


def test_token_power_and_resume_preserve_ordinary_result_and_avoid_double_counting():
    history = BattleReportHistory()
    report_for(history)
    history._power = {'templates': {'token_enemy': {'name': '青铜镜', 'hp': 100, 'attack': 0,
                                                    'defense': 0, 'resistance': 0, 'factor': 1}},
                      'weights': dict.fromkeys(('hp', 'attack', 'defense', 'resistance'), 1),
                      'tokens': {'12': 'token_enemy'}, 'resourceVersion': 'resource'}
    evidence = {'selfBattle': {'seat': 2, 'finished': True, 'escaped': 1, 'escapedIds': [], 'escapedTokenIds': [TOKEN]}}
    report = report_for(history, evidence=evidence)
    assert report['rounds'][8]['leaks'] == {2: 0}
    assert report['rounds'][8]['tokenStats']['power'] == {2: 100.0}
    saved = history.archive_report(report)
    resumed = BattleReportHistory()
    resumed.set_resume(saved)
    row = report_for(resumed, protocol={'protocol_assists': [{**LOST, 'killer': 4}]})['rounds'][8]
    assert row['tokenStats']['leaks'] == {2: 1}
    assert row['tokenStats']['power'] == {2: 100.0}
    assert row['tokenStats']['assists'] == {4: 1}


def test_token_killer_conflict_withholds_only_the_disputed_increment():
    history = BattleReportHistory()
    ordinary = {'owner': 2, 'instance': 21, 'token': False, 'killer': 4}
    clean = {**LOST, 'instance': TOKEN + 256, 'killer': 4}
    row = report_for(history, protocol={'protocol_assists': [ordinary, clean,
                       {**LOST, 'killer': 3}, {**LOST, 'killer': 4}]})['rounds'][8]
    assert row['assists_others'] == {4: 1}
    assert row['tokenStats']['assists'] == {4: 1}
    assert row['tokenStats']['leaks'] == {2: 2}


def test_memory_list_can_supply_token_when_ordinary_list_is_missing():
    only_token = {'seat': 2, 'finished': True, 'escaped': 1, 'escapedTokenIds': [TOKEN]}
    killer_only = {**LOST, 'escapeObserved': False, 'killer': 4}
    row = report_for(BattleReportHistory(), evidence={'selfBattle': only_token},
                     protocol={'protocol_assists': [killer_only]})['rounds'][8]
    assert not row.get('leaks')
    assert row['tokenStats']['leaks'] == {2: 1}
    assert not row['tokenStats']['assists']


def test_two_sources_keep_memory_value_and_frame_until_round_evidence_changes(caplog):
    history = BattleReportHistory()
    history.resolver.source_frame = 123
    evidence = {'escapeContext': {'items': [{**LOST, 'killer': 3}]}}
    wire = {'protocol_assists': [{**LOST, 'killer': 4}]}
    row = report_for(history, evidence=evidence, protocol=wire)['rounds'][8]
    assert row['tokenStats']['assists'] == {3: 1}
    history.resolver.source_frame = 321
    again = report_for(history, evidence=evidence, protocol=wire)['rounds'][8]
    assert again['tokenStats']['evidence'][0]['memory']['sourceFrame'] == 123
    disagreements = [log for log in caplog.records if getattr(log, 'evt', '') == 'garrison.token.assist_discrepancy']
    assert len(disagreements) == 1 and disagreements[0].source_frame == 123


def test_token_identity_collision_never_counts_the_ordinary_instance_twice():
    history = BattleReportHistory()
    report_for(history, protocol={'protocol_assists': [{**LOST, 'killer': 4}]})
    ordinary = {**LOST, 'token': False, 'killer': 4}
    row = report_for(history, evidence={'escapes': [ordinary]})['rounds'][8]
    assert row['assists_others'] == {4: 1}
    assert not row['tokenStats']['assists'] and not row['tokenStats']['leaks']


def test_later_ordinary_protocol_finish_excludes_prior_token_for_that_identity():
    history = BattleReportHistory()
    report_for(history, protocol={'protocol_self_tokens': (2, (TOKEN,))})
    row = report_for(history, protocol={'protocol_self_finish': (2, (TOKEN,))})['rounds'][8]
    assert row['leaks'] == {2: 1}
    assert not row['tokenStats']['leaks']
