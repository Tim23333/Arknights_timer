"""Offline receipts from the local preparation shop and owned chess instances."""
import pytest

from backend.app.services.garrison_operations import LocalOperations


STAGE = 'act3autochess_m12'
MATERIAL = 'chess_char_2_11_a'
PRODUCT = 'chess_char_2_11_b'
OTHER = 'chess_char_2_10_a'


def observed(seq, coins, offers, board=(), hand=(), goods=0):
    return {
        'stageId': STAGE, 'modeId': 'mode_multi_hard', 'round': 6, 'phase': 3,
        'selfSeat': 1, 'observedSeatCode': 1,
        'shop': {'goodsType': goods, 'refreshSeq': seq, 'coin': coins, 'level': 2,
                 'items': [{'slotId': slot, 'chessId': chess, 'price': price}
                           for slot, chess, price in offers]},
        'preparationLineup': {'items': [
            {'id': i, 'chessId': chess, 'position': {'x': n, 'y': 1}} for n, (i, chess) in enumerate(board)]},
        'chessState': {'hand': [{'id': i, 'chessId': chess, 'seat': 1} for i, chess in hand]},
    }


def test_reward_window_closes_the_missing_material_purchase_and_three_card_merge():
    ops = LocalOperations()
    material = [(217, MATERIAL), (390, MATERIAL)]
    remaining = [(1, OTHER, 2)]
    before = observed(17, 3, [(0, MATERIAL, 3), *remaining], material)
    reward = observed(18, 0, [(0, OTHER, 0)], [(396, PRODUCT)], goods=1)
    returned = observed(19, 0, remaining, [(396, PRODUCT)], [(397, OTHER)])
    ops.observe('a', before)
    ops.observe('a', reward)
    assert not [r for r in ops.records if r['type'] in ('商店购买', '卡牌三连合成')]
    ops.observe('a', returned)
    ops.observe('a', returned)
    records = [r for r in ops.records if r['type'] in ('商店购买', '卡牌三连合成')]
    assert [(r['type'], r['chessId']) for r in records] == [('商店购买', MATERIAL), ('卡牌三连合成', PRODUCT)]
    assert records[1]['instanceId'] == 396 and records[1]['count'] == 3


def test_late_seed_keeps_live_purchase_and_fusion_ids_without_duplicating_archived_receipts():
    ops = LocalOperations()
    remaining = [(1, OTHER, 2)]
    for row in (observed(17, 3, [(0, MATERIAL, 3), *remaining], [(217, MATERIAL), (390, MATERIAL)]),
                observed(18, 0, [(0, OTHER, 0)], [(396, PRODUCT)], goods=1),
                observed(19, 0, remaining, [(396, PRODUCT)])):
        ops.observe('a', row)
    live = tuple(row for row in ops.records if row['type'] in ('商店购买', '卡牌三连合成'))
    assert len(live) == 2
    archive = {'capture': {'stageId': STAGE, 'stageSeed': 77, 'self': 1},
               'records': [{**row, 'id': 'older-' + row['id']} for row in live]}
    ops.resume('a', archive, STAGE, 77)
    assert tuple(row['id'] for row in ops.records if row['type'] in ('商店购买', '卡牌三连合成')) == tuple(row['id'] for row in live)


def test_reward_and_gold_card_alone_cannot_identify_missing_material():
    ops = LocalOperations()
    before = observed(17, 3, [(0, MATERIAL, 3), (1, OTHER, 2)], [(217, MATERIAL), (390, MATERIAL)])
    reward = observed(18, 0, [(0, OTHER, 0)], [(396, PRODUCT)], goods=1)
    unchanged_offers = observed(19, 0, [(0, MATERIAL, 3), (1, OTHER, 2)], [(396, PRODUCT)])
    for row in (before, reward, unchanged_offers):
        ops.observe('a', row)
    assert not [r for r in ops.records if r['type'] in ('商店购买', '卡牌三连合成')]


def test_transient_receipt_needs_new_owned_instance_and_same_offers():
    before = observed(11, 13, [(0, OTHER, 1), (3, MATERIAL, 3)])
    after = observed(11, 10, [(0, OTHER, 1)], hand=[(274, MATERIAL)])
    ops = LocalOperations()
    ops.observe('a', before)
    ops.interrupt(transient=True)
    ops.observe('a', after)
    ops.observe('a', after)
    bought = [r for r in ops.records if r['type'] == '商店购买']
    assert len(bought) == 1 and bought[0]['chessId'] == MATERIAL
    ops = LocalOperations()
    ops.observe('a', {**before, 'chessState': after['chessState']})
    ops.interrupt(transient=True)
    ops.observe('a', after)
    assert not [r for r in ops.records if r['type'] == '商店购买']


def test_paid_item_slot_is_a_shop_receipt_even_without_an_equipment_inventory():
    item = 'chess_item_1_07_e_a'
    before = observed(17, 4, [(1, OTHER, 2), (4, item, 1)])
    after = observed(17, 3, [(1, OTHER, 2)])
    ops = LocalOperations()
    for sample in (before, after):
        sample.pop('chessState')
        sample.pop('preparationLineup')
        ops.observe('a', sample)
        ops.interrupt(transient=True)
    ops.observe('a', after)
    assert [(row['type'], row['chessId']) for row in ops.records] == [('商店购买', item)]
    assert 'instanceId' not in ops.records[0] and 'holder' not in ops.records[0]
    receipt = ops.records[0]
    assert (receipt['refreshSeq'], receipt['goodsType'], receipt['slotId'], receipt['price']) == (17, 0, 4, 1)


@pytest.mark.parametrize('boundary', ['timeout', 'hard_stop', 'changed_offer', 'wrong_cost', 'stale_shop'])
def test_paid_slot_fails_closed_across_untrustworthy_changes(boundary, monkeypatch):
    item = 'chess_item_1_07_e_a'
    before = observed(17, 4, [(1, OTHER, 2), (4, item, 1)])
    after = observed(17, 2 if boundary == 'wrong_cost' else 3,
                     [(1, OTHER, 3 if boundary == 'changed_offer' else 2)])
    now = [100.]
    monkeypatch.setattr('backend.app.services.garrison_operations.monotonic', lambda: now[0])
    ops = LocalOperations()
    ops.observe('a', before)
    ops.interrupt(transient=boundary != 'hard_stop')
    now[0] += 21 if boundary == 'timeout' else 1
    if boundary == 'stale_shop':
        after['fieldStates'] = {'shop': {'collectionState': 'last_known'}}
    ops.observe('a', after)
    assert not ops.records
