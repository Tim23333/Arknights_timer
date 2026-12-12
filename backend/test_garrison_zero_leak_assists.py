from copy import deepcopy
import json

import pytest

from app.services.garrison_round_integrity import annotate_report, project_settled_assists
from app.services.garrison_report import BattleReportHistory
from app.services.garrison_protocol_report import ProtocolAnalysis


def settled():
    seats = (1, 2, 4)
    def battle(seat):
        return dict(round=6, seat=seat, finished=True, total=30, killed=30, escaped=0, escapedIds=[])
    row = dict(phase='settle', seat_connections={1:1, 2:1, 3:3, 4:1},
               local_result=battle(4), peer_results={seat:battle(seat) for seat in (1, 2)},
               leaks=dict.fromkeys(seats, 0), leaks_status='reported', hp_costs=dict.fromkeys(seats, 0),
               sourceStates={f'leaks.{seat}':dict(collectionState='current', source='memory',
                                                   comparisonState='pending') for seat in seats})
    return dict(capture={'target':'pc', 'transport':'pc_memory'},
                players={n:str(n) for n in range(1, 5)}, eliminated={},
                rounds={3:{'phase':'settle', 'seat_connections':{3:3}}, 6:row})


def test_archived_r6_projects_only_three_confirmed_seats_and_is_idempotent():
    report = json.loads(json.dumps(settled()))
    original = deepcopy(report)
    result = project_settled_assists(report)
    row = result['rounds']['6']
    assert row['assists_others'] == {'1':0, '2':0, '4':0}
    assert row['assist_confirmation'] == 'verified_zero_leaks' and row['assists_others_status'] == 'reported'
    assert row['integrity']['missing'] == {} and row['integrity']['integrityState'] == 'complete'
    assert row['sourceStates'] == original['rounds']['6']['sourceStates'] and report == original
    assert project_settled_assists(result) == result


@pytest.mark.parametrize('problem', ['same_round_exit', 'later_exit', 'reconnect', 'current_only',
                                     'missing_seat', 'positive_leaks', 'positive_pairs', 'conflicting',
                                     'bad_finished', 'different_round', 'partial_source', 'inferred', 'ledger'])
def test_partial_or_conflicting_evidence_does_not_establish_zero_assists(problem):
    report = settled()
    row = report['rounds'][6]
    if problem in ('same_round_exit', 'later_exit', 'reconnect', 'current_only'):
        report['rounds'][3]['seat_connections'][3] = 2 if problem == 'reconnect' else 1
        if problem == 'current_only': report['eliminated'][3] = 6
        if problem == 'later_exit': report['eliminated'][3] = 7
    if problem == 'missing_seat': del row['leaks'][1]
    if problem == 'positive_leaks': row['leak_minimums'] = {1:1}
    if problem == 'positive_pairs': row['assist_pairs'] = [{'owner':1, 'killer':4, 'count':1}]
    if problem == 'conflicting': row['sourceStates']['leaks.2']['comparisonState'] = 'different'
    if problem == 'bad_finished': row['peer_results'][1]['escapedIds'] = [45]
    if problem == 'different_round': row['peer_results'][1]['round'] = 5
    if problem == 'partial_source': row['sourceStates']['leaks.1']['collectionState'] = 'last_known'
    if problem == 'inferred': row['inferred_no_leak'] = [2]
    if problem == 'ledger': report['pcEscapeEvidence'] = {6:[{'owner':2, 'instance':4, 'token':False}]}
    projected = project_settled_assists(report)
    assert 'assists_others' not in projected['rounds'][6]


def test_prior_death_is_distinct_from_temporary_disconnect_and_does_not_relabel_death_round():
    report = settled()
    report['rounds'][3]['seat_connections'] = {3:2}
    report['rounds'][6]['seat_connections'][3] = 1
    report['eliminated'] = {3:5}
    report['rounds'][5] = deepcopy(report['rounds'][6])
    result = annotate_report(report, frozenset(range(1, 5)), {})
    assert result['rounds'][6]['assists_others'] == {1:0, 2:0, 4:0}
    assert 3 in result['rounds'][5]['integrity']['missing']['leaks']


def test_four_current_owners_must_all_have_clean_evidence():
    report = settled()
    row = report['rounds'][6]
    row['seat_connections'][3] = 1
    row['leaks'][3] = 0
    assert 'assists_others' not in project_settled_assists(report, {1, 2, 4})['rounds'][6]
    row['peer_results'][3] = {**row['peer_results'][1], 'seat':3}
    assert project_settled_assists(report)['rounds'][6]['assists_others'] == dict.fromkeys(range(1, 5), 0)
    row['peer_results'][3]['escaped'] = 1
    assert 'assists_others' not in project_settled_assists(report)['rounds'][6]


def test_reprojected_evidence_retires_derived_zero_but_keeps_late_reported_values():
    report = project_settled_assists(settled())
    row = report['rounds'][6]
    row['assists_others'] = {4:1}
    revised = project_settled_assists(report)['rounds'][6]
    assert revised['assists_others'] == {4:1} and 'assist_confirmation' not in revised
    del row['assists_others'][4]
    report['capture']['boss_rounds'] = [6]
    boss = project_settled_assists(report)['rounds'][6]
    assert 'assists' not in boss and 'assist_confirmation' not in boss


@pytest.mark.parametrize('source', ['host_protocol', 'timeline_memory'])
def test_non_pc_memory_sources_can_use_explicit_round_totals(source):
    report = settled()
    report['capture'] = {'source': source}
    row = report['rounds'][6]
    for field in ('sourceStates', 'local_result', 'peer_results'):
        del row[field]
    assert project_settled_assists(report)['rounds'][6]['assists_others'] == {1:0, 2:0, 4:0}
    row.update(protocol_leak_totals={'1':0, '2':0, '4':0}, protocol_active_seats=[1, 2, 4])
    assert project_settled_assists(report)['rounds'][6]['assist_confirmation'] == 'verified_zero_leaks'
    for invalid in ({'protocol_active_seats':[1,2]}, {'protocol_active_seats':[1,2,2]},
                    {'protocol_leak_totals':None}, {'protocol_leak_totals':{1:0, 2:0, 4:1}},
                    {'protocol_leak_conflict':True}, {'inferred_no_leak':[2]}):
        candidate = deepcopy(report)
        candidate['rounds'][6].update(invalid)
        assert 'assists_others' not in project_settled_assists(candidate)['rounds'][6]
    del report['players'][3]
    assert 'assists_others' not in project_settled_assists(report)['rounds'][6]


def _sample(phase, *, memory=False):
    sample = dict(phase=phase, round=6, stageId='test_stage', selfSeat=4,
                  players=[{'name':str(n), 'seat':n} for n in range(1, 5)])
    if memory:
        sample['reportEvidence'] = {'escapes':[dict(owner=1, killer=2, instance=91, token=False)]}
    return sample


def _wire(**fields):
    return {'session':'match', 'rounds':{6:fields}}


@pytest.mark.parametrize('memory', [False, True], ids=['safe-protocol', 'emulator-memory-and-protocol'])
def test_non_pc_mode_keeps_partial_identity_through_sparse_refresh_until_final(memory):
    history = BattleReportHistory()
    item = dict(owner=1, killer=2, instance=91, token=False)
    wire = _wire(protocol_leak_totals={1:1, 2:0, 3:0, 4:0}, protocol_active_seats=(1,2,3,4),
                 protocol_assists=(item,), protocol_phase='assist')
    first = history.observe('match', _sample(5, memory=memory), protocol=wire)['rounds'][6]
    assert first['assists_others'] == {2:1} and first['assists_others_status'] == 'observed'
    snap = history.observe('match', _sample(7), protocol=None)
    assert snap['rounds'][6]['assists_others'] == {2:1}
    sparse = _wire(protocol_phase='settle', protocol_hp_costs={1:0,2:0,3:0,4:0})
    snap = history.refresh_protocol(snap, sparse, None)
    assert snap['rounds'][6]['assists_others'] == {2:1}
    snap = history.refresh_protocol(snap, _wire(protocol_help_final=((1,91,2),)), None)
    row = snap['rounds'][6]
    assert row['assists_others_status'] == 'reported' and row['assists_others'] == {1:0,2:1,3:0,4:0}
    conflict = history.refresh_protocol(snap, _wire(protocol_help_final=()), None)['rounds'][6]
    assert conflict['assist_final_conflict'] and conflict['assists_others_status'] == 'observed'


def test_non_pc_final_positive_without_independent_escape_identity_cannot_fill_other_seats():
    history = BattleReportHistory()
    row = history.observe('match', _sample(7), protocol=_wire(protocol_phase='settle', protocol_active_seats=(1,2,3,4),
        protocol_leak_totals={1:1,2:0,3:0,4:0}, protocol_help_final=((1,91,2),)))['rounds'][6]
    assert row['assists_others'] == {2:1} and row['assists_others_status'] == 'observed'


@pytest.mark.parametrize('path', ['pc_memory', 'host_protocol'])
def test_pc_protocol_fallback_and_mixed_sources_use_the_same_final_validation(path):
    from dataclasses import replace
    from backend.test_garrison_source_resolver import memory_sample, wire
    from app.services.garrison_pc_session import PcMemorySession
    from backend.test_garrison_pc_protocol_close import OWNER
    source = {'protocol_phase':'settle', 'protocol_help_final':((1,91,2),), 'protocol_active_seats':(1,2,3,4),
              'protocol_leak_totals':{1:1,2:0,3:0,4:0}}
    sample = memory_sample(6, 7)
    session = PcMemorySession()
    def observe(fields):
        evidence = wire(sample, {6:fields})
        if path == 'host_protocol':
            business = {**sample, 'captureSessionId':evidence.scope.session, 'meta':{}}
            return session.update_protocol(replace(evidence, business=business), OWNER)
        return session.update(sample, 'now', OWNER, wire=evidence)
    snap = observe(source)
    assert snap['betaReport']['capture']['transport'] == path
    row = snap['betaReport']['rounds'][6]
    assert row['assists_others_status'] == 'observed' and row['assists_others'] == {2:1}
    assert row['sourceStates']['killer.1.91']['source'] == 'protocol'
    snap = observe({'protocol_hp_costs':{1:0}})
    assert snap['betaReport']['rounds'][6]['assists_others'] == {2:1}
    snap = observe({'protocol_assists':[dict(owner=1,instance=91,token=False)]})
    assert snap['betaReport']['rounds'][6]['assists_others_status'] == 'reported'
    snap = observe({'protocol_leak_totals':dict.fromkeys(range(1,5),0)})
    row = snap['betaReport']['rounds'][6]
    assert row['protocol_leak_conflict'] is True
    assert row.get('assists_others_status') != 'reported' and 'assist_confirmation' not in row


def test_decoder_cannot_hide_a_conflict_between_two_publications():
    decoder = ProtocolAnalysis()
    item = dict(owner=1, instance=91, token=False)
    decoder._merge_assists(6, [{**item, 'killer':2}, {**item, 'killer':3}])
    row, = decoder._round_snapshot()[6]['protocol_assists']
    assert row['killerConflict'] and 'killer' not in row
    decoder._merge_assists(6, [{**item, 'instance':92}])
    decoder._assist_dates[6] = 1
    for seat in (1, 3):
        decoder._record_assist_kill(6, {'instance':92, 'token':False, 'player':seat})
    row = decoder._round_snapshot()[6]['protocol_assists'][1]
    assert row['killerConflict'] and 'killer' not in row


def test_pc_archive_protocol_killer_does_not_survive_an_explicit_dispute():
    from app.services.garrison_report_evidence import pc_assist_rows
    old = dict(owner=1, instance=91, token=False, killer=2, killerSource='protocol', escapeSource='protocol')
    wire = {'protocol_assists':[dict(owner=1, instance=91, token=False, killerConflict=True)]}
    row = pc_assist_rows({(1,91):old}, wire)[1,91]
    assert row['killerConflict'] and 'killer' not in row and 'killerSource' not in row


@pytest.mark.parametrize('final', [((1,91,2),(1,91,3)), ((1,91,2),(1,92,2)), ((1,91,5),)])
def test_invalid_final_identity_cannot_supply_a_positive(final):
    row = BattleReportHistory().observe('match', _sample(7), protocol=_wire(
        protocol_phase='settle', protocol_active_seats=(1,2,3,4), protocol_leak_totals={1:1,2:0,3:0,4:0},
        protocol_help_final=final))['rounds'][6]
    assert 'assists_others' not in row and row['assist_final_conflict']


def test_non_pc_live_late_settlement_projects_zero_then_retracts_it_on_a_positive():
    history = BattleReportHistory()
    snap = history.observe('match', _sample(5), protocol=_wire(protocol_phase='assist',
        protocol_leak_totals=dict.fromkeys(range(1,5), 0), protocol_active_seats=(1,2,3,4)))
    assert 'assists_others' not in snap['rounds'][6]
    row = history.refresh_protocol(snap, _wire(protocol_phase='settle', protocol_hp_costs={1:0}), None)['rounds'][6]
    assert row['assists_others'] == dict.fromkeys(range(1,5), 0)
    updated = history.refresh_protocol(snap, _wire(protocol_assists=(dict(owner=1,killer=2,instance=91,token=False),)), None)
    assert updated['rounds'][6]['assists_others'] == {2:1}
    assert 'assist_confirmation' not in updated['rounds'][6]


def test_partial_archive_without_leaks_joins_distinct_positive_seats_without_double_counting():
    history = BattleReportHistory()
    history.set_resume({'capture':{'stageId':'test_stage','stageSeed':7}, 'rounds':{'6':{
        'assists_status':'observed', 'assists_others_status':'observed', 'assists':{'2':1}, 'assists_others':{'2':1},
        'assist_pairs':[{'owner':1,'killer':2,'count':1}]}}})
    item = dict(owner=1,killer=4,instance=98,token=False)
    snap = history.observe('match', _sample(5), seed=7, protocol=_wire(protocol_assists=(item,)))
    assert snap['rounds'][6]['assists_others'] == {2:1,4:1}
    replay = _wire(protocol_assists=(dict(owner=1,killer=2,instance=56,token=False),))
    snap = history.refresh_protocol(snap, replay, None)
    assert snap['rounds'][6]['assists_others'] == {2:1,4:1}


def test_sparse_replay_keeps_unrelated_settled_archive_credits():
    history = BattleReportHistory()
    history.set_resume({'capture':{'stageId':'test_stage','stageSeed':7}, 'rounds':{'6':{
        'phase':'settle', 'leaks':{'1':1,'2':0,'3':1,'4':0}, 'leaks_status':'reported',
        'assists_status':'reported', 'assists_others_status':'reported',
        'assists':{'1':0,'2':2,'3':0,'4':0}, 'assists_others':{'1':0,'2':2,'3':0,'4':0},
        'assist_pairs':[{'owner':1,'killer':2,'count':1},{'owner':3,'killer':2,'count':1}]}}})
    revised = dict(owner=1,killer=4,instance=91,token=False)
    row = history.observe('match', _sample(7), seed=7, protocol=_wire(protocol_assists=(revised,)))['rounds'][6]
    assert row['assists_others'] == {2:1,4:1}
    assert row['assists_others_status'] == 'observed'


def test_skip_inference_preserves_saved_positive_and_conflicting_owner_does_not_erase_unrelated_credit():
    history = BattleReportHistory()
    history.set_resume({'capture':{'stageId':'test_stage','stageSeed':7}, 'rounds':{'6':{
        'assists_status':'observed', 'assists_others_status':'observed', 'assists':{'2':1, '4':2},
        'assists_others':{'2':1, '4':2}, 'assist_pairs':[{'owner':1,'killer':2,'count':1},
                                                         {'owner':3,'killer':4,'count':2}]}}})
    snap = history.observe('match', _sample(7), seed=7,
        protocol=_wire(protocol_phase='settle', protocol_help_skipped=True, protocol_hp_costs={1:0}))
    assert snap['rounds'][6]['assists_others'] == {2:1, 4:2}
    item = dict(owner=1, killer=2, instance=91, token=False)
    snap = history.refresh_protocol(snap, _wire(protocol_assists=(item,)), None)
    snap = history.refresh_protocol(snap, _wire(protocol_assists=({**item, 'killer':3},)), None)
    assert snap['rounds'][6]['assists_others'] == {4:2}
    final = _wire(protocol_leak_totals={1:1,2:0,3:0,4:0}, protocol_active_seats=(1,2,3,4),
                  protocol_help_final=((1,91,3),))
    row = history.refresh_protocol(snap, final, None)['rounds'][6]
    assert row['assists_others'] == {1:0, 2:0, 3:1, 4:0} and row['assists_others_status'] == 'reported'
