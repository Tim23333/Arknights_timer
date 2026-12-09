"""Offline FULL_STATE and PC scene observations through the production session."""
from copy import deepcopy

import pytest

from backend.test_garrison_host_session import Replay, frame, full, scene
from backend.test_garrison_scene_fields import preparation


def trace_for(phase=3):
    trace = Replay()
    trace.send(frame(300, full(42, 8, phase)))
    return trace


def native(phase=3, **fields):
    return {'stageId': 'act3autochess_m05', 'stageSeed': 42, 'modeId': 'mode_multi_normal',
            'selfSeat': 2, 'round': 8, 'phase': phase, 'observedSeatCode': 2, **fields}


def shop(seq, gold, free):
    return dict(refreshSeq=seq, coin=gold, freeRefreshRemaining=free, refreshPrice=2,
                specialRefresh=False, items=[], goodsType=0, level=4, frozen=None)


def wire_shop(trace, seq):
    data = bytearray(preparation([]))
    data[8], data[13] = 0, seq
    trace.send(frame(306, data))


def test_live_hand_receives_equipment_only_from_same_seat_instance_and_template():
    trace = trace_for()
    cards = [dict(id=i, chessId='chess_char_a', seat=2) for i in range(1, 5)]
    rows = [dict(cards[0], equipment=['chess_equip_a']), dict(cards[1], equipment=[]),
            dict(cards[2], chessId='chess_char_b', equipment=['chess_equip_b'])]
    cards[3]['seat'] = 1
    rows.append(dict(id=4, chessId='chess_char_a', equipment=['chess_equip_a']))
    assert trace.session.apply_pc_scene(native(chessState={'hand': cards}, lineup=rows))
    assert [r.get('equipment') for r in trace.session.snapshot()['chessState']['hand']] == [
        ['chess_equip_a'], [], None, None]


def test_sequence_economy_reaches_live_counts_and_late_shop_history():
    trace = trace_for()
    for seq, gold, free in ((12, 10, 1), (13, 10, 0), (14, 8, 0)):
        wire_shop(trace, seq)
        assert trace.session.snapshot()['shop']['coin'] is None
        assert trace.session.apply_pc_scene(native(shop=shop(seq, gold, free)))
        value = trace.session.snapshot()
        assert value['shop']['coin'] == gold
    assert (value['shop']['freeRefreshUsedCount'], value['shop']['paidRefreshCount']) == (1, 1)
    rows = trace.session._shops.snapshot(value['captureSessionId'])
    assert [(r['kind'], r['coin']) for r in rows] == [('baseline', 10), ('free', 10), ('paid', 8)]
    assert rows[-1]['freeAfter'] == 0
    assert [r['type'] for r in value['records'] if '刷新' in r['type']] == ['免费刷新', '付费刷新']
    assert trace.session.apply_pc_scene(None)
    fallback = trace.session.snapshot()['shop']
    assert fallback['coin'] is None and fallback['observedRefreshCount'] == 2
    assert not trace.session.pc_scene_current


def test_resumed_shop_without_offer_prices_cannot_gain_a_later_board():
    from backend.app.services.garrison_shop_history import ShopHistory
    history = ShopHistory()
    old = {'round': 8, 'phase': 3, 'seat': 2, 'goodsType': 0, 'seq': 14, 'kind': 'unknown',
           'items': [{'slotId': 1, 'chessId': 'known'}]}
    history.resume('resumed', {'capture': {'stageId': 'stage', 'stageSeed': 42},
                               'shopHistory': {'schema': 1, 'rows': [old]}}, 'stage', 42, seat=2)
    sample = native(stageId='stage', shop={**shop(14, 10, 0), 'economySource': 'pc_scene',
                                           'economyObservedAt': 'now',
                                           'items': [{'slotId': 1, 'chessId': 'known', 'price': 2}]},
                    chessState={'hand': []}, preparationLineup={'items': []})
    history.observe('resumed', sample)
    assert history.snapshot('resumed') == (old,)


@pytest.mark.parametrize('wrong', [
    {'round': 7}, {'phase': 5}, {'selfSeat': 1}, {'modeId': 'mode_multi_funny'},
    {'stageId': 'different_stage'}, {'stageSeed': None}, {'stageSeed': False},
    {'observedSeatCode': None}, {'selfSeat': 2.0},
])
def test_mismatched_sample_cannot_contribute_to_any_domain(wrong):
    trace = trace_for()
    baseline = trace.session.snapshot()
    assert not trace.session.apply_pc_scene(native(shop=shop(12, 2, 0)) | wrong)
    assert trace.session.snapshot() is baseline


def test_source_frame_withdraw_scope_change_and_immutable_snapshots():
    trace = trace_for(4)
    sample = native(4, battleEnemies={'sourceFrame': 3, 'items': []},
                    battleClock={'sourceFrame': 3, 'seconds': 0.1})
    assert trace.session.apply_pc_scene(sample)
    previous = trace.session.snapshot()
    assert previous['fieldStates']['battleEnemies']['sourceFrame'] == 3
    assert previous['fieldStates']['battleEnemies']['source'] == 'pc_scene'
    sample['battleEnemies']['items'].append({'id': 99})
    assert previous['battleEnemies']['items'] == []
    trace.send(frame(302, scene(8, 5)))
    new = trace.session.snapshot()
    assert 'battleEnemies' not in new
    assert previous['battleClock']['seconds'] == 0.1
    assert not trace.session.pc_scene_current
    assert not trace.session.apply_pc_scene(native(4, map={}))


def test_combat_withdrawal_holds_only_clock_epoch_and_preparation_stays_historical():
    trace = trace_for()
    trace.session.apply_pc_scene(native(shop=shop(12, 3, 1)))
    trace.send(frame(302, scene(8, 4)))
    trace.session.apply_pc_scene(native(4, battleClock={'sourceFrame': 7}, battleEnemies={'sourceFrame': 7, 'items': []}))
    active = trace.session.snapshot()
    assert active['lastPreparation']['coin'] == 3 and 'shop' not in active
    trace.session.apply_pc_scene(None)
    gap = trace.session.snapshot()
    assert gap['_clockEpoch'] == active['_clockEpoch'] and 'battleEnemies' not in gap
    trace.session.apply_pc_scene(native(4, battleClock={'sourceFrame': 2}))
    assert trace.session.snapshot()['_clockEpoch'] != active['_clockEpoch']


def test_remote_observer_does_not_join_local_shop_or_plan_to_another_seat():
    trace = trace_for()
    wire_shop(trace, 12)
    trace.session.apply_pc_scene(native(shop=shop(12, 5, 1), observedSeatCode=1,
                                        chessState={'hand': [{'id': 43}]}))
    value = trace.session.snapshot()
    assert value['observedSeatCode'] == 1
    assert value.get('shop') is None and value.get('preparationInventory') is None
    assert value.get('lineup') is None and value.get('enemyPreview') is None
    assert 'chessState' not in value


def test_delayed_empty_enemy_sample_cannot_clear_a_newer_self_battle_frame():
    from backend.app.services.garrison_scene_contract import project_garrison_game_topic

    session = trace_for(4).session

    def update(clock, frame, items, seat=2):
        assert session.apply_pc_scene(native(
            4, observedSeatCode=seat, battleClock={'sourceFrame': clock},
            battleEnemies={'sourceFrame': frame, 'items': items},
            chessState={'sourceFrame': clock, 'deployed': [], 'hand': []}))
        return session.snapshot()

    enemy = {'id': '71', 'enemyId': 'enemy_100', 'hp': 12.5, 'position': {'x': 2.5, 'y': 1.25}}
    first = update(101, 100, [enemy])
    assert project_garrison_game_topic(first)['battleEnemies']['items'] == [enemy]
    assert session.apply_pc_scene(None)
    late = update(103, 99, [])
    assert late['fieldStates']['battleEnemies']['collectionState'] != 'current'
    assert 'battleEnemies' not in project_garrison_game_topic(late)
    assert late['chessState']['sourceFrame'] == 103
    fresh = update(104, 104, [])
    assert project_garrison_game_topic(fresh)['battleEnemies'] == {'sourceFrame': 104, 'items': []}
    reset = update(5, 4, [enemy])
    assert reset['_clockEpoch'] != first['_clockEpoch']
    assert project_garrison_game_topic(reset)['battleEnemies'] == {'sourceFrame': 4, 'items': [enemy]}
    assert update(6, 1, [], seat=1)['battleEnemies']['sourceFrame'] == 1


def test_enhanced_report_evidence_reaches_same_protocol_match():
    trace = trace_for(6)
    evidence = {'bossBoard': [{'player': 2, 'identifier': 20, 'damage': 0}]}
    sample = native(6, reportEvidence=evidence)
    original = deepcopy(sample)
    assert trace.session.apply_pc_scene(sample)
    report = trace.session.snapshot()['betaReport']
    assert report['rounds'][8]['boss_official'][0]['damage'] == 0
    assert trace.session.apply_pc_scene(None)
    assert trace.session.snapshot()['betaReport']['rounds'][8]['boss_official'][0]['identifier'] == 20
    assert original == sample


def test_newer_native_shelf_is_independent_and_matching_wire_cannot_rewrite_old_snapshot():
    trace = trace_for()
    wire_shop(trace, 11)
    assert trace.session.apply_pc_scene(native(shop=shop(12, 0, 0)))
    early = trace.session.snapshot()
    assert early['shop']['refreshSeq'] == 12 and early['shop']['coin'] == 0
    assert 'preparationInventory' not in early
    wire_shop(trace, 12)
    confirmed = trace.session.snapshot()
    assert confirmed['preparationInventory']['refreshSeq'] == 12 and 'preparationInventory' not in early
    wire_shop(trace, 13)
    latest = trace.session.snapshot()
    assert latest['shop']['refreshSeq'] == 13 and latest['shop']['coin'] is None


def test_expiry_withholds_only_native_current_fields_and_ignores_future_frame(monkeypatch):
    from backend.app.services import garrison_host_session, garrison_pc_fusion
    now = [100.]
    monkeypatch.setattr(garrison_pc_fusion, 'monotonic', lambda: now[0])
    monkeypatch.setattr(garrison_host_session, 'monotonic', lambda: now[0])
    trace = trace_for(4)
    sample = native(4, battleClock={'sourceFrame': 12, 'seconds': .4},
                    battleEnemies={'sourceFrame': 13, 'items': []})
    trace.session.apply_pc_scene(sample)
    assert trace.session.snapshot()['fieldStates']['battleEnemies']['collectionState'] == 'unavailable'
    now[0] += 4.
    value = trace.session.snapshot()
    assert not trace.session.pc_scene_current and 'battleClock' not in value
    assert value['status'] == 'active' and len(value['players']) == 2


def test_pc_roster_keeps_matching_wire_equipment_and_rejects_other_instance_equipment():
    trace = trace_for()
    trace.send(frame(306, preparation([(114, 0x10002, 0), (87, -65534, 1)])))
    placed, = trace.session.snapshot()['lineup']
    row = {k: placed[k] for k in ('id', 'chessId', 'position')}
    assert trace.session.apply_pc_scene(native(lineup=[row, {**row, 'id': 999}]))
    verified, other = trace.session.snapshot()['lineup']
    assert verified['equipmentTemplates'] == [310] and verified['onBoard']
    assert 'equipmentTemplates' not in other
    assert trace.session.apply_pc_scene(native(lineup=[{**row, 'position': {'x': 3, 'y': 1, 'directionCode': 0}}]))
    moved, = trace.session.snapshot()['lineup']
    assert moved['templateId'] == placed['templateId'] and 'equipmentTemplates' not in moved
