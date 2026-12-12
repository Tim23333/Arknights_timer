from hashlib import sha256

import msgpack

from app.services.garrison_pc_session import PcMemorySession, _public_report_evidence
from app.services.garrison_pc_protocol import PcProtocolLane, ProtocolEvidence, _combine
from app.services.garrison_protocol_report import MatchScope
from app.services.garrison_report import BattleReportHistory
from app.services.garrison_report_store import GarrisonReportStore
from app.services.garrison_scene_contract import project_garrison_game_topic


OWNER = (476, 1796551832.25)
AT = '2026-12-06T08:30:21.630+00:00'
LATER = '2026-12-06T08:30:22.230+00:00'
ROSTER = [
    {'seat': 1, '_accountDigest': 'aa' * 32, 'name': '甲', 'hp': 12, 'connectionCode': 1},
    {'seat': 2, '_accountDigest': 'bb' * 32, 'name': '乙', 'hp': 0, 'connectionCode': 1},
    {'seat': 3, '_accountDigest': 'cc' * 32, 'name': '丙', 'hp': 17, 'connectionCode': 2},
]


def sample(number=1, phase=3, **extra):
    return {'modeId': 'mode_multi', 'stageId': 'act_test_level', 'stageSeed': 925, 'selfSeat': 1,
            'round': number, 'phase': phase, 'observedSeatCode': 1, 'players': ROSTER, **extra}


def shop(sequence, free=1, coin=4):
    return {'coin': coin, 'level': 2, 'refreshSeq': sequence, 'goodsType': 0, 'freeRefreshRemaining': free,
            'refreshPrice': 1, 'specialRefresh': False, 'items': []}


def test_ipc_preserves_archived_sync_help_identity_and_seat_keys():
    evidence = {'syncHelpVersion': (120, 400, 7), 'assistCounts': {2: 0}}
    received = msgpack.unpackb(msgpack.packb(evidence), raw=False, strict_map_key=False)
    expected = {'syncHelpIdentity': sha256(b'(120, 400)').hexdigest(),
                'syncHelpRevision': 7, 'assistCounts': {2: 0}}
    assert _public_report_evidence(received) == _public_report_evidence(evidence) == expected


def test_pc_scene_joins_native_hand_equipment_and_names_and_drops_private_fields():
    session = PcMemorySession()
    hand = {'id': 42, 'chessId': 'chess_fixture', 'seat': 1, 'x': 5, 'y': 2}
    prep = sample(shop=shop(4), lineup=[{'id': 42, 'chessId': hand['chessId'], 'equipment': ['gear_fixture'],
                                        'position': None}], chessState={'hand': [hand], 'formation': []},
                  enemyPreview=[{'enemyId': 'enemy_1325_cbgpro', 'count': 2}])
    view = session.update(prep, AT, OWNER)
    assert view['chessState']['hand'][0]['equipment'] == ['gear_fixture']
    assert view['preparationLineup']['items'][0]['onBoard'] is False
    assert view['enemyPreview'][0]['name'] == '军用猎狗'
    assert view['betaReport']['capture']['transport'] == 'pc_memory'
    assert not any('_accountDigest' in row for row in view['players'])
    assert 'reportEvidence' not in view and 'equipment' not in hand

    battle = sample(phase=4, battleClock={'sourceFrame': 40, 'seconds': 1.33},
                    battleEnemies={'seat': 1, 'sourceFrame': 39, 'items': [
                        {'enemyId': 'enemy_1000_gopro_2', 'name': 'enemy_1000_gopro_2'},
                        {'enemyId': 'enemy_1169_duphlx'},
                    ]})
    active = session.update(battle, LATER, OWNER)
    assert [row['name'] for row in active['battleEnemies']['items']] == ['猎狗pro', '深池方阵战士']
    assert active['fieldStates']['battleEnemies']['sourceFrame'] == 39
    assert active['lastPreparation']['hand']['items'][0]['equipment'] == ['gear_fixture']
    assert 'battleEnemies' in project_garrison_game_topic(active)
    assert view['fieldStates']['battleClock']['collectionState'] == 'unavailable'


def test_own_zeros_and_peer_leaks_are_observed_without_inventing_prior_rounds():
    session = PcMemorySession()
    running = session.update(sample(5, 4, reportEvidence={
        'selfBattle': {'seat': 1, 'finished': True, 'escapedIds': []},
        'selfBattles': [
            {'seat': 1, 'finished': True, 'escapedIds': [99]},
            {'seat': 2, 'finished': True, 'escapedIds': [42], 'escapedEnemies': [{'instance': 42, 'enemyId': 'e'}]},
            {'seat': 3, 'finished': False, 'escapedIds': []},
            {'seat': 4, 'finished': True, 'escapedIds': []},
        ],
    }), AT, OWNER)['betaReport']
    assert list(running['rounds']) == [5]
    assert running['rounds'][5]['leaks'] == {1: 0, 2: 1}
    assert running['hp'][2] == 0
    assist = session.update(sample(5, 5, reportEvidence={
        'escapeContext': {'items': []},
        'selfBattles': [{'seat': 2, 'finished': True, 'escapedIds': [42], 'escapedEnemies': None}],
    }), LATER, OWNER)
    assert assist['betaReport']['rounds'][5]['leaks'] == {1: 0, 2: 1}
    assert assist['betaReport']['rounds'][5]['peer_results'][2]['escapedEnemies'][0]['enemyId'] == 'e'
    assert session.update(sample(5, 4), LATER, OWNER) is None
    assert session.update(sample(4, 5), LATER, OWNER) is None
    assert session.snapshot() is assist
    costs = session.update(sample(6, 3, reportEvidence={'hpCosts': {'1': 0, '2': 3}}), LATER, OWNER)
    assert costs['betaReport']['rounds'][5]['hp_costs'] == {'1': 0, '2': 3}
    assert running['rounds'][5]['phase'] == 'self' and 'hp_costs' not in running['rounds'][5]


def test_finished_leak_count_survives_cleared_instances_when_corroborated_by_assist():
    session = PcMemorySession()
    battle = {'seat': 3, 'finished': True, 'total': 8, 'killed': 7, 'escaped': 1,
              'escapedIds': [], 'escapedTokenIds': []}
    aid = {'instance': 42, 'owner': 3, 'killer': 2, 'token': False}
    self_phase = session.update(sample(2, 4, reportEvidence={'selfBattles': [battle]}), AT, OWNER)
    assert 3 not in self_phase['betaReport']['rounds'][2].get('leaks', {})
    assist = session.update(sample(2, 5, reportEvidence={'escapeContext': {'items': [aid]}}), LATER, OWNER)
    round_info = assist['betaReport']['rounds'][2]
    assert round_info['leaks'][3] == 1
    assert round_info['leak_minimums'][3] == 1
    assert round_info['assists'][2] == 1
    costs = session.update(sample(3, 3, reportEvidence={'hpCosts': {'3': 0}}), LATER, OWNER)
    assert costs['betaReport']['rounds'][2]['hp_costs']['3'] == 0


def test_token_escapes_do_not_invalidate_the_verified_ordinary_leak_count():
    session = PcMemorySession()
    own = {'seat': 1, 'finished': True, 'total': 18, 'killed': 18, 'escaped': 3,
           'escapedIds': [], 'escapedTokenIds': [101, 102, 103]}
    peer = {**own, 'seat': 3, 'escapedTokenIds': []}
    report = session.update(sample(8, 4, reportEvidence={'selfBattle': own, 'selfBattles': [peer]}),
                            AT, OWNER)['betaReport']
    row = report['rounds'][8]
    assert row['leaks'] == {1: 0}
    assert row['wave_power']['confirmed_players'] == [1]
    assert row['local_result']['escapedTokenIds'] == [101, 102, 103]
    next_sample = sample(8, 7, reportEvidence={'selfBattle': {**own, 'escapedTokenIds': []}})
    settled = session.update(next_sample, LATER, OWNER)['betaReport']['rounds'][8]
    assert settled['leaks'] == {1: 0}
    assert settled['local_result']['escapedTokenIds'] == [101, 102, 103]


def test_archive_projects_corroborated_token_only_zero_without_changing_saved_evidence(tmp_path):
    store = GarrisonReportStore(tmp_path)
    session = 'a' * 32
    row = {'phase': 'settle', 'hp_costs': {'1': 3, '2': 5},
           'protocol_self_leaks': {'1': 0}, 'wave_power': {'confirmed_players': [], 'rows': []},
           'local_result': {'seat': 1, 'round': 8, 'finished': True, 'escaped': 3,
                            'escapedIds': [], 'escapedTokenIds': [101, 102, 103]}}
    store.save({'captureSessionId': session, 'capture': {'self': 1, 'transport': 'pc_memory'},
                'players': {'1': '甲', '2': '乙'}, 'rounds': {'8': row}, 'pcEscapeEvidence': {}}, finished=True)
    with store.archive.transaction() as db:
        raw = db.execute('SELECT payload FROM reports WHERE session=?', (session,)).fetchone()[0]
    restored = store.read(session)['rounds']['8']
    assert restored['leaks'] == {'1': 0}
    assert restored['wave_power']['confirmed_players'] == [1]
    assert restored['hp_costs'] == row['hp_costs']
    with store.archive.transaction() as db:
        assert db.execute('SELECT payload FROM reports WHERE session=?', (session,)).fetchone()[0] == raw


def test_protocol_forecast_and_assist_require_the_same_match_owner_and_roster():
    scope = MatchScope('wire-session', 'mode_multi', 'act_test_level', 2, 3, 1, stage_seed=925)
    roster = tuple((player['seat'], player['_accountDigest']) for player in ROSTER)
    enemy = dict(enemyId='enemy_1325_cbgpro', round=2, count=3, actionIndex=1, typeCode=1)
    aid = dict(owner=3, killer=2, instance=42, token=False)
    reports = {1:{'protocol_phase':'assist', 'protocol_leak_totals':{1:0,2:0,3:1},
                  'protocol_active_seats':(1,2,3), 'protocol_assists':[aid], 'protocol_help_final':((3,42,2),)}}
    wire = ProtocolEvidence(scope, roster, OWNER, [{**enemy, 'source':'scene_sync'}],
                            [{**enemy, 'round':3, 'source':'protocol_opening'}], reports, AT)
    session = PcMemorySession()
    scene = sample(2, 3, enemyPreview=[{**enemy, 'count':1}])
    rejected = session.update(scene, LATER, (OWNER[0] + 1, OWNER[1]), wire=wire)
    assert rejected['enemyPreview'][0]['count'] == 1
    assert 1 not in rejected['betaReport']['rounds'] and 3 not in rejected['enemyPlan']['byRound']
    other = {**scene, 'players':[{**p, '_accountDigest':'de' * 32} if p['seat'] == 3 else p for p in ROSTER]}
    assert session.update(other, LATER, OWNER, wire=wire)['enemyPreview'][0]['count'] == 1

    accepted = session.update(scene, LATER, OWNER, wire=wire)
    assert accepted['enemyPreview'][0]['count'] == 1  # Independently valid memory wins a disagreement.
    assert accepted['fieldStates']['enemyPreview']['source'] == 'pc_scene'
    assert accepted['fieldStates']['enemyPreview']['observedAt'] == LATER
    assert accepted['enemyPlan']['byRound'][3][0]['source'] == 'protocol_opening'
    round_one = accepted['betaReport']['rounds'][1]
    assert round_one['leaks'][3] == 1
    assert round_one['assists'] == {1:0,2:1,3:0}
    held = session.update(scene, LATER, OWNER)
    assert held['enemyPreview'][0]['count'] == 1
    assert held['fieldStates']['enemyPreview']['collectionState'] == 'current'
    assert 'enemyPreview' in project_garrison_game_topic(held)
    next_round = session.update(sample(3, 3, enemyPreview=[{**enemy,'count':1}]), LATER, OWNER)
    assert next_round['enemyPreview'][0]['count'] == 1


def test_all_round_forecast_survives_protocol_only_fallback_and_memory_recovery() -> None:
    session = PcMemorySession()
    opening = [dict(round=number, enemyId='enemy_1325_cbgpro', count=2, actionIndex=1,
                    typeCode=1, source='level_manager') for number in (1, 2, 3, 5)]
    memory = session.update(sample(1, 1, enemyForecast={'items': opening}), AT, OWNER)
    assert set(memory['enemyPlan']['byRound']) == {1, 2, 3, 5}

    scope = MatchScope('wire-session', 'mode_multi', 'act_test_level', 2, 3, 1, stage_seed=925)
    roster = tuple((player['seat'], player['_accountDigest']) for player in ROSTER)
    protocol_row = dict(enemyId='enemy_1169_duphlx', count=3, actionIndex=1, typeCode=1, source='scene_sync')
    wire = ProtocolEvidence(scope, roster, OWNER, None, None, {}, LATER, business={
        **sample(2, 3), 'status': 'active', 'captureSessionId': scope.session, 'meta': {},
        'enemyPlan': {'rounds': [2, 4], 'byRound': {2: [protocol_row], 4: [protocol_row]}, 'bosses': {}},
    })
    fallback = session.update_protocol(wire, OWNER)
    assert fallback['enemyPlan']['rounds'] == [1, 2, 3, 4, 5]
    assert fallback['enemyPlan']['byRound'][2] == memory['enemyPlan']['byRound'][2]
    assert fallback['enemyPlan']['byRound'][4] == [protocol_row]
    assert set(wire.business['enemyPlan']['byRound']) == {2, 4}

    recovered = session.update(sample(3, 3), LATER, OWNER)
    assert recovered['enemyPlan']['byRound'] == fallback['enemyPlan']['byRound']
    assert recovered['enemyPlan']['roundStates'][4]['state'] == 'last_known'
    spectator = session.update(sample(3, 3, observedSeatCode=2), LATER, OWNER)
    assert spectator['enemyPlan']['byRound'] == {}
    own_board = session.update(sample(3, 3), LATER, OWNER)
    assert own_board['enemyPlan']['byRound'] == recovered['enemyPlan']['byRound']
    new_match = session.update({**sample(1, 1), 'stageSeed': 926}, LATER, OWNER)
    assert new_match['enemyPlan']['byRound'] == {}


def test_round_zero_pages_are_retained_only_for_verified_self_and_same_match():
    session = PcMemorySession()
    shared = dict(round=5, enemyId='public_enemy', count=2, actionIndex=1, source='level_manager')
    unscoped = dict(round=6, enemyId='unscoped_enemy', count=3, actionIndex=1, source='scene_sync')
    assert session.update(sample(0, 1, observedSeatCode=-1, enemyForecast={
        'items': [shared, unscoped], 'roundStates': {
            5: {'state': 'complete'}, 6: {'state': 'partial', 'source': 'scene_sync'}
        }
    }), AT, OWNER) is None
    assert session.snapshot() is None
    assert session.update(sample(0, 1, enemyForecast={'items': [{**shared, 'round': 8}]}), AT, OWNER) is None
    view = session.update(sample(), LATER, OWNER)
    assert set(view['enemyPlan']['byRound']) == {5, 8}
    assert view['enemyPlan']['roundStates'][5]['observedAt'] == AT
    assert 0 not in view['betaReport']['rounds']
    spectator = session.update(sample(observedSeatCode=2), LATER, OWNER)
    assert spectator['enemyPlan']['byRound'] == {}

    next_process = PcMemorySession()
    next_process.update(sample(0, 1, enemyForecast={'items': [shared]}), AT, OWNER)
    changed = next_process.update(sample(), LATER, (OWNER[0], OWNER[1] + 60))
    assert 5 not in changed['enemyPlan']['byRound']


def test_closed_opening_only_forecast_supplies_native_without_overwriting_complete_or_empty():
    scope = MatchScope('wire-session', 'mode_multi', 'act_test_level', 0, 1, 1, stage_seed=925)
    roster = tuple((p['seat'], p['_accountDigest']) for p in ROSTER)
    row = dict(enemyId='enemy_protocol', count=3, actionIndex=3, typeCode=1, source='protocol_opening')
    wire = ProtocolEvidence(scope, roster, OWNER, None, None, {}, AT, closed=True, business={
        'enemyPlan': {'rounds': [1, 2, 9], 'byRound': {1: [row], 2: [row], 9: [row]}, 'bosses': {}}
    })
    lane = PcProtocolLane(None)
    lane._retain_closed(wire)
    assert lane.snapshot(sample(), OWNER) is wire
    session = PcMemorySession()
    live = session.update(sample(enemyForecast={
        'rounds': [1, 2], 'items': [{**row, 'round': 1, 'count': 5, 'source': 'level_manager'}],
        'roundStates': {1: {'state': 'complete'}, 2: {'state': 'empty'}},
    }), LATER, OWNER)
    assert live['enemyPlan']['byRound'][2] == []
    refreshed = session.refresh_forecast(sample(), OWNER, wire)
    assert refreshed['betaReport'] is live['betaReport']
    plan = refreshed['enemyPlan']
    assert plan['byRound'][1][0]['count'] == 5
    assert plan['byRound'][2] == []
    assert plan['byRound'][9] == [row]
    assert plan['roundStates'][9]['state'] == 'last_known'
    assert plan['roundStates'][9]['observedAt'] == AT
    assert project_garrison_game_topic(refreshed)['enemyPlan'] == plan


def test_identical_reconnected_forecast_recovers_current_provenance():
    scope = MatchScope('wire-session', 'mode_multi', 'act_test_level', 1, 3, 1, stage_seed=925)
    roster = tuple((p['seat'], p['_accountDigest']) for p in ROSTER)
    row = dict(enemyId='enemy_protocol', count=3, actionIndex=3, typeCode=1, source='protocol_opening')

    def evidence(at, state, closed):
        return ProtocolEvidence(scope, roster, OWNER, None, None, {}, at, closed=closed, business={
            'enemyPlan': {'rounds': [9], 'byRound': {9: [row]}, 'roundStates': {9: {'state': state}} if state else {}},
        })

    wire = _combine(evidence(AT, 'partial', True), evidence(LATER, 'complete', False))
    assert wire.business['enemyPlan']['roundStates'][9]['state'] == 'complete'
    assert wire.business['enemyPlan']['roundStates'][9]['observedAt'] == LATER
    legacy = _combine(evidence(AT, 'partial', True), evidence(LATER, '', False))
    assert legacy.business['enemyPlan']['roundStates'][9]['state'] == 'last_known'
    assert legacy.business['enemyPlan']['roundStates'][9]['observedAt'] == AT
    session = PcMemorySession()
    initial = session.update(sample(), LATER, OWNER, wire=wire)
    assert initial['enemyPlan']['byRound'][9] == [row]

    withdrawn = session.refresh_forecast(sample(), OWNER, None)
    assert withdrawn['enemyPlan']['byRound'][9] == [row]
    assert withdrawn['enemyPlan']['roundStates'][9]['state'] == 'last_known'
    assert withdrawn['enemyPlan']['roundStates'][9]['observedAt'] == LATER
    assert withdrawn['betaReport'] is initial['betaReport']


def test_forecast_checkpoint_is_restored_from_sqlite_with_original_provenance(tmp_path):
    store = GarrisonReportStore(tmp_path)
    session = PcMemorySession()
    row = dict(round=12, enemyId='enemy_future', count=2, source='level_manager', actionIndex=1)
    view = session.update(sample(enemyForecast={'items': [row], 'roundStates': {12: {'state': 'complete'}}}), AT, OWNER)
    report = session.archive_report(view['betaReport'])
    store.save(report, finished=False)
    sid = view['captureSessionId']
    assert store.read(sid)['forecastCheckpoint']['version'] == 1
    resumed = PcMemorySession(resume_report=store.pc_memory_history).update(sample(2), LATER, OWNER)
    assert resumed['captureSessionId'] == sid
    assert resumed['enemyPlan']['byRound'][12][0]['count'] == 2
    assert resumed['enemyPlan']['roundStates'][12]['state'] == 'last_known'
    assert resumed['enemyPlan']['roundStates'][12]['observedAt'] == AT
    other = PcMemorySession(resume_report=store.pc_memory_history).update(sample(2), LATER, (OWNER[0] + 1, OWNER[1]))
    assert 12 not in other['enemyPlan']['byRound']


def test_checkpoint_does_not_restore_protocol_supplement_as_memory(tmp_path):
    store = GarrisonReportStore(tmp_path)
    scope = MatchScope('wire-session', 'mode_multi', 'act_test_level', 1, 3, 1, stage_seed=925)
    roster = tuple((player['seat'], player['_accountDigest']) for player in ROSTER)
    native = dict(round=12, enemyId='enemy_native', count=2, source='level_manager', actionIndex=1)
    supplemental = dict(enemyId='enemy_protocol', count=3, source='protocol_opening', actionIndex=2)

    def evidence(rows, state, version):
        return ProtocolEvidence(scope, roster, OWNER, None, None, {}, AT, version=version, business={
            'enemyPlan': {'rounds': [12], 'byRound': {12: rows}, 'roundStates': {12: {'state': state}}},
        })

    session = PcMemorySession()
    view = session.update(sample(enemyForecast={'items': [native]}), AT, OWNER,
                          wire=evidence([supplemental], 'complete', 1))
    assert [row['enemyId'] for row in view['enemyPlan']['byRound'][12]] == ['enemy_native', 'enemy_protocol']
    store.save(session.archive_report(view['betaReport']), finished=False)

    resumed = PcMemorySession(resume_report=store.pc_memory_history)
    restored = resumed.update(sample(2), LATER, OWNER)
    assert restored['enemyPlan']['byRound'][12] == view['enemyPlan']['byRound'][12]
    updated = resumed.update(sample(2), LATER, OWNER, wire=evidence([], 'empty', 2))
    assert [row['enemyId'] for row in updated['enemyPlan']['byRound'][12]] == ['enemy_native']


def test_archived_assists_become_exact_only_with_full_per_owner_coverage():
    roster = frozenset({1, 2, 3})
    row = {'phase':'settle', 'leaks':{'1':0,'2':0,'3':2}, 'leaks_status':'reported',
           'assists':{'2':2}, 'assists_others':{'2':2}, 'assists_status':'observed',
           'assists_others_status':'observed', 'assist_pairs':[{'owner':3,'killer':2,'count':2}],
           'hp_costs':{'1':0,'2':0,'3':0}}
    history = BattleReportHistory()
    history.set_resume({'capture':{'stageId':'act_test_level','stageSeed':925,'transport':'pc_memory'},
                        'rounds':{'11':row, '12':{**row, 'leaks':{'1':0,'2':0}},
                                  '13':{**row, 'leaks':{'1':0,'2':2,'3':0}}}})
    resumed = history.observe('session', sample(14, 3), seed=925, pc_seats=roster)['rounds']
    assert resumed[11]['assists_others'] == {1:0, 2:2, 3:0}
    assert resumed[11]['assists_others_status'] == 'reported'
    for number in (12,13):
        assert resumed[number]['assists_others_status'] == 'observed'


def test_dropped_branches_keep_their_observation_and_never_enter_live_ws():
    session = PcMemorySession()
    first = session.update(sample(5, 4, battleClock={'sourceFrame': 14},
                                  battleEnemies={'sourceFrame': 14, 'seat': 1, 'items': []}), AT, OWNER)
    later = session.update(sample(5, 4, battleEnemies={'sourceFrame': 13, 'seat': 1, 'items': []}), LATER, OWNER)
    assert later['battleEnemies'] is first['battleEnemies']
    assert later['fieldStates']['battleEnemies'] == {'collectionState': 'last_known', 'source': 'pc_scene',
                                                     'sourceFrame': 14, 'observedAt': AT}
    assert later['meta']['sourceFrame'] is None
    assert 'battleEnemies' not in project_garrison_game_topic(later)
    assert session.interrupt() is later and session.snapshot() is None
    mismatch = session.update(sample(6, 4, battleEnemies={'sourceFrame': 4, 'seat': 2, 'items': []}), LATER, OWNER)
    assert mismatch['fieldStates']['battleEnemies']['collectionState'] == 'unavailable'
    assert mismatch['captureSessionId'] == first['captureSessionId']


def test_checkpoint_resumes_old_rows_and_shop_counts_for_the_same_game_only(tmp_path):
    store = GarrisonReportStore(tmp_path)
    session = PcMemorySession(resume_report=store.pc_memory_history, shop_history=store.shop_history)
    session.update(sample(shop=shop(7)), AT, OWNER)
    initial = session.update(sample(shop=shop(8, free=0)), LATER, OWNER)
    original = initial['captureSessionId']
    assert initial['shop']['freeRefreshUsedCount'] == 1
    store.save(store.with_shop_history(initial['betaReport']), finished=False)
    continued = PcMemorySession(resume_report=store.pc_memory_history, shop_history=store.shop_history)
    assert continued.update(sample(0, 1), AT, OWNER) is None
    resumed = continued.update(sample(shop=shop(10, free=0)), LATER, OWNER)
    assert resumed['captureSessionId'] == original
    assert resumed['shop']['freeRefreshUsedCount'] == 1
    assert resumed['shop']['unclassifiedRefreshCount'] == 2
    assert [row['seq'] for row in store.shop_history.snapshot(original)] == [7, 8, 10]
    assert store.find_resumable('act_test_level', 925, seat=1) is None

    absent = sample(3, 4, players=[{'seat': 1, 'name': '甲'}])
    assert continued.update(absent, LATER, OWNER) is None
    other = continued.update(sample(3, 4), LATER, (OWNER[0], OWNER[1] + 1))
    assert other['captureSessionId'] != original
    assert list(other['betaReport']['rounds']) == [3]
    assert [view['captureSessionId'] for view in continued.drain_closed()] == [original]


def test_archived_generation_and_terminal_settlement_do_not_reopen_matches(tmp_path):
    store = GarrisonReportStore(tmp_path)
    session = PcMemorySession(resume_report=store.pc_memory_history)
    first = session.update(sample(5, 6), AT, OWNER)
    strong = session.update(sample(5, 7, _serverMatchDigest='11' * 32,
                                   reportEvidence={'bossDamage': {'1': 100, '2': 0}}), LATER, OWNER)
    assert strong['captureSessionId'] == first['captureSessionId']
    end = session.update(sample(0, 8, _serverMatchDigest='11' * 32,
                                reportEvidence={'settlement': {'round': 5, 'terminal': True},
                                                'bossDamage': {'3': 4}}), LATER, OWNER)
    assert end['finished'] and end['round'] == 5
    assert end['betaReport']['rounds'][5]['boss_settlement'] == {1: 100, 2: 0, 3: 4}
    assert session.update(sample(5, 7), LATER, OWNER) is None
    capture = end['betaReport']['capture']
    store.save(end['betaReport'], finished=True)
    assert store.pc_memory_history(capture['memoryMatchKey'], 5, capture['serverMatchKey']) is None
    change = session.update(sample(1, 3, _serverMatchDigest='22' * 32), LATER, OWNER)
    assert change['captureSessionId'] != end['captureSessionId']
    assert list(change['betaReport']['rounds']) == [1]


def test_shared_shop_history_survives_parking_and_switching_capture_mode(tmp_path):
    store = GarrisonReportStore(tmp_path)
    session = PcMemorySession(shop_history=store.shop_history)
    first = session.update(sample(shop=shop(7)), AT, OWNER)
    session.interrupt()
    store.shop_history.observe('other-sample', sample(shop=shop(1)))
    store.shop_history.observe('next-sample', sample(shop=shop(1)))
    resumed = session.update(sample(shop=shop(8, free=0)), LATER, OWNER)
    assert resumed['captureSessionId'] == first['captureSessionId']
    assert [row['seq'] for row in store.shop_history.snapshot(resumed['captureSessionId'])] == [7, 8]
    assert resumed['shop']['unclassifiedRefreshCount'] == 1


def test_archive_requires_resolved_server_generation_if_two_matches_share_base_evidence(tmp_path):
    store = GarrisonReportStore(tmp_path)
    session = PcMemorySession()
    earlier = session.update(sample(3, 4, _serverMatchDigest='11' * 32), AT, OWNER)['betaReport']
    latter = session.update(sample(1, 3, _serverMatchDigest='22' * 32), LATER, OWNER)['betaReport']
    store.save(earlier, finished=False)
    store.save(latter, finished=False)
    for report in (earlier, latter):
        capture = report['capture']
        assert store.pc_memory_history(capture['memoryMatchKey'], 3) is None
        resolved = store.pc_memory_history(capture['memoryMatchKey'], 3, capture['serverMatchKey'])
        assert resolved['captureSessionId'] == report['captureSessionId']


def test_archive_holds_last_published_phase_when_restart_reads_an_earlier_step(tmp_path):
    store = GarrisonReportStore(tmp_path)
    session = PcMemorySession()
    archived = session.update(sample(3, 5), AT, OWNER)['betaReport']
    store.save(archived, finished=False)
    reopened = PcMemorySession(resume_report=store.pc_memory_history)
    assert reopened.update(sample(3, 4), LATER, OWNER) is None
    resumed = reopened.update(sample(3, 5), LATER, OWNER)
    assert resumed['captureSessionId'] == archived['captureSessionId']
    assert reopened.update(sample(3, 9), LATER, OWNER)['betaReport']['capture']['pcScenePhase'] == 5
    assert reopened.update(sample(3, 4), LATER, OWNER) is None

def test_finished_instances_survive_cleared_client_list_and_checkpointed_assists_union(tmp_path):
    store = GarrisonReportStore(tmp_path)
    session = PcMemorySession(resume_report=store.pc_memory_history)
    result = {'seat': 3, 'finished': True, 'escaped': 2, 'escapedIds': [40, 41], 'escapedTokenIds': []}
    session.update(sample(2, 4, reportEvidence={'selfBattles': [result]}), AT, OWNER)
    kill = lambda instance: {'owner': 3, 'killer': 2, 'token': False, 'instance': instance}
    first = session.update(sample(2, 5, reportEvidence={'selfBattles': [{**result, 'escapedIds': []}],
                            'escapes': [kill(40)]}), LATER, OWNER)['betaReport']
    assert first['rounds'][2]['leaks'][3] == 2
    assert first['rounds'][2]['peer_results'][3]['escapedIds'] == [40, 41]
    saved = session.archive_report(first)
    assert 'pcEscapeEvidence' not in first
    store.save(saved, finished=False)
    assert 'pcEscapeEvidence' not in store.read(first['captureSessionId'])
    resumed = PcMemorySession(resume_report=store.pc_memory_history)
    second = resumed.update(sample(2, 5, reportEvidence={'escapes': [kill(41)]}), LATER, OWNER)['betaReport']
    assert second['rounds'][2]['assists_others'] == {2: 2}
    assert second['rounds'][2]['assists_others_status'] == 'observed'
    again = resumed.update(sample(2, 5, reportEvidence={'escapes': [kill(40), kill(41)]}), LATER, OWNER)
    assert again['betaReport']['rounds'][2]['assists_others'] == {2: 2}


def test_synchronized_help_requires_new_revision_and_matching_live_identities():
    players = [{**player, 'gameFinished': False} for player in ROSTER]
    versions = lambda sequence: (120, 400, sequence)
    def observe(session, phase, evidence, number=2):
        return session.update(sample(number, phase, players=players, reportEvidence=evidence), LATER, OWNER)['betaReport']
    aid = {'owner': 3, 'killer': 2, 'token': False, 'instance': 42}
    def help(sequence, ids):
        return {'syncHelpVersion': versions(sequence), 'syncHelpInstances': ids, 'escapes': [aid]}
    session = PcMemorySession()
    observe(session, 4, {'syncHelpVersion': versions(7)})
    for seq, ids in ((7, [(3, 42, False)]), (8, [(3, 41, False)])):
        partial = observe(session, 5, help(seq, ids))['rounds'][2]
        assert 3 not in partial.get('leaks', {})
    row = observe(session, 5, help(8, [(3, 42, False)]))['rounds'][2]
    assert row['leaks'] == {1: 0, 2: 0, 3: 1}
    prior = observe(session, 3, {'hpCosts': {'3': 0}}, number=3)['rounds'][2]
    assert prior['assists_others_status'] == 'reported' and prior['assists_others'][2] == 1
    # A partial rejoin cannot borrow a revision witness from the preceding round.
    following = observe(session, 5, help(8, [(3, 42, False)]), number=3)['rounds'][3]
    assert 3 not in following.get('leaks', {})

def test_peer_zero_does_not_erase_verified_leak_or_prevent_assist_settlement(tmp_path):
    store = GarrisonReportStore(tmp_path)
    players = [{**p, 'gameFinished': False, 'connectionCode': 1} for p in ROSTER]
    peer_zero = {'seat': 2, 'finished': True, 'escaped': 0, 'escapedIds': [], 'escapedTokenIds': []}
    hit = {'owner': 2, 'instance': 42, 'token': False, 'killer': 3}
    tracker = PcMemorySession()
    tracker.update(sample(6, 4, players=players, reportEvidence={
        'syncHelpVersion': (120, 400, 7), 'selfBattles': [peer_zero],
    }), AT, OWNER)
    tracker.update(sample(6, 5, players=players, reportEvidence={
        'syncHelpVersion': (120, 400, 8), 'syncHelpInstances': [(2, 42, False)], 'escapes': [hit],
    }), LATER, OWNER)
    report = tracker.update(sample(6, 7, players=players), LATER, OWNER)['betaReport']
    row = report['rounds'][6]
    assert row['leaks'] == {1: 0, 2: 1, 3: 0}
    assert row['assists_others'] == {1: 0, 2: 0, 3: 1}
    assert row['assists_others_status'] == 'reported'

    # Older checkpoints lost the verified total while preserving its witnesses.
    legacy = tracker.archive_report(report)
    old = {**row, 'leaks': {1: 0, 3: 0}, 'assists': {3: 1}, 'assists_others': {3: 1},
           'assists_status': 'observed', 'assists_others_status': 'observed'}
    legacy['rounds'] = {6: old}
    store.save(legacy, finished=False)
    reopened = PcMemorySession(resume_report=store.pc_memory_history)
    restored = reopened.update(sample(7, 3, players=players), LATER, OWNER)['betaReport']['rounds'][6]
    assert restored['leaks'] == row['leaks']
    assert restored['assists_others'] == row['assists_others']
    assert restored['assists_others_status'] == 'reported'


def test_report_handoff_stays_on_previous_round_and_rejects_foreign_roster():
    s = PcMemorySession()
    s.update(sample(4, 4), AT, OWNER)
    kept = sample(4, 4, reportEvidence={'selfBattle': {'seat': 1, 'finished': True, 'escapedIds': [42]}})
    foreign = {**kept, 'players': [{**ROSTER[0], '_accountDigest': 'ef' * 32}, *ROSTER[1:]],
               'reportEvidence': {'selfBattles': [{'seat': 3, 'finished': True, 'escapedIds': [99]}]}}
    live = s.update(sample(5, 3, _reportTransitions=[kept, foreign]), LATER, OWNER)
    assert live['betaReport']['rounds'][4]['leaks'] == {1: 1}
    assert 'leaks' not in live['betaReport']['rounds'][5] and '_reportTransitions' not in live
    assert live['phase'] == 3 and live['round'] == 5


def test_invalid_queued_report_does_not_discard_the_live_scene_or_valid_sibling():
    tracker = PcMemorySession()
    tracker.update(sample(4, 4), AT, OWNER)
    kept = sample(4, 4, reportEvidence={'selfBattle': {'seat': 1, 'finished': True, 'escapedIds': [42]}})
    partial = {key: value for key, value in kept.items() if key != 'round'}
    invalid = [None, partial, {**kept, 'players': [None]}, {**kept, 'round': '4'}]
    live = tracker.update(sample(5, 3, _reportTransitions=[*invalid, kept]), LATER, OWNER)
    assert live['round'] == 5
    assert live['betaReport']['rounds'][4]['leaks'] == {1: 1}


def test_queued_older_settlement_cannot_finish_a_verified_new_round(tmp_path):
    store = GarrisonReportStore(tmp_path)
    tracker = PcMemorySession()
    tracker.update(sample(4, 4), AT, OWNER)
    old = sample(4, 7, reportEvidence={'settlement': {'round': 4, 'terminal': True}})
    live = tracker.update(sample(5, 3, _reportTransitions=[old]), LATER, OWNER)
    assert not live.get('finished') and not tracker.drain_closed()
    report = live['betaReport']
    assert report['settlement']['round'] == 4 and report['settlement']['terminal'] is False
    # A previous version could persist a stale marker inside an unfinished checkpoint.
    store.save({**report, 'settlement': {**report['settlement'], 'terminal': True}}, finished=False)
    reopened = PcMemorySession(resume_report=store.pc_memory_history)
    assert reopened.update(sample(5, 4), LATER, OWNER)['captureSessionId'] == live['captureSessionId']


def test_queued_phases_follow_game_order_when_a_late_self_result_arrives_last():
    tracker = PcMemorySession()
    players = [{**p, 'gameFinished': False} for p in ROSTER]
    tracker.update(sample(4, 3, players=players), AT, OWNER)
    own = sample(4, 4, players=players, reportEvidence={'syncHelpVersion': (120, 400, 7)})
    assist = sample(4, 5, players=players, reportEvidence={
        'syncHelpVersion': (120, 400, 8), 'syncHelpInstances': [(3, 42, False)],
        'escapes': [{'owner': 3, 'killer': 2, 'token': False, 'instance': 42}],
    })
    live = tracker.update(sample(5, 3, players=players, _reportTransitions=[assist, own]), LATER, OWNER)
    assert live['betaReport']['rounds'][4].get('leaks') == {1: 0, 2: 0, 3: 1}


def test_protocol_reconnect_cannot_downgrade_a_complete_round_or_invent_zero():
    from app.services.garrison_report_evidence import merge_protocol_round
    hit = {'owner': 2, 'instance': 40, 'token': False, 'killer': 1}
    final = {'protocol_assists': [hit], 'protocol_active_seats': (1, 2),
             'protocol_help_final': ((2, 40, 1),), 'protocol_leak_totals': {1: 0, 2: 1}}
    partial = {'protocol_assists': [{k: v for k, v in hit.items() if k != 'killer'}], 'protocol_phase': 'settle'}
    joined = merge_protocol_round(final, partial)
    assert joined['protocol_help_final'] == final['protocol_help_final']
    assert joined['protocol_assists'] == (hit,)
    conflict = merge_protocol_round(joined, {'protocol_help_final': ()})
    assert conflict['protocol_help_final'] is None
    assert merge_protocol_round(conflict, final)['protocol_help_final'] is None

def test_conflicting_killer_stays_unknown_until_verified_protocol_final():
    from app.services.garrison_report_evidence import merge_protocol_round
    hit = {'owner': 3, 'instance': 40, 'token': False}
    original = {**hit, 'killer': 1}
    disputed = {**hit, 'killer': 2}
    prior = {'protocol_leak_totals': {1: 0, 2: 0, 3: 1}, 'protocol_active_seats': (1, 2, 3),
             'protocol_assists': [original], 'protocol_phase': 'assist'}
    partial = {'protocol_assists': [disputed]}
    merged = merge_protocol_round(prior, partial)
    assert merged['protocol_assists'][0].get('killer') is None and merged['protocol_assists'][0]['killerConflict']
    s = PcMemorySession()
    scope = MatchScope('wire-session', 'mode_multi', 'act_test_level', 2, 3, 1, stage_seed=925)
    accounts = tuple((p['seat'], p['_accountDigest']) for p in ROSTER)
    def observe(fields):
        source = ProtocolEvidence(scope, accounts, OWNER, None, None, {1: fields}, AT)
        return s.update(sample(2, 3, reportEvidence={'hpCosts': {'3': 0}}), LATER, OWNER, wire=source)['betaReport']['rounds'][1]
    observe(prior)
    midway = observe(partial)
    assert midway.get('assists_others_status') == 'observed' and not midway['assists_others']
    row = observe({'protocol_help_final': ((3, 40, 2),)})
    assert row['assists_others_status'] == 'reported' and row['assists_others'] == {1: 0, 2: 1, 3: 0}
    reversed_final = observe({'protocol_help_final': ((3, 40, 1),)})
    assert reversed_final['assist_final_conflict'] and reversed_final['assists_others_status'] == 'observed'

def test_verified_next_round_closes_previous_without_synthetic_costs():
    session = PcMemorySession()
    first = session.update(sample(7, 4, reportEvidence={
        'selfBattle': {'seat': 1, 'finished': True, 'escapedIds': []},
        'selfBattles': [{'seat': seat, 'finished': True, 'escapedIds': []} for seat in (2, 3)],
    }), AT, OWNER)
    latest = session.update(sample(8, 4), LATER, OWNER)
    prior = latest['betaReport']['rounds'][7]
    assert prior['phase'] == 'settle' and prior['assists_others'] == {1: 0, 2: 0, 3: 0}
    assert 'hp_costs' not in prior and first['betaReport']['rounds'][7]['phase'] == 'self'
