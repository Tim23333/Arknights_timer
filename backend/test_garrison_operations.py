"""Regression cases for the local-seat operation ledger, using offline game observations."""

import pytest
from backend.app.services.garrison_operations import LocalOperations, operation_catalog
from backend.app.services.garrison_report import BattleReportHistory


SESSION = 'first'
MODE = 'mode_multi_normal'
STAGE = 'act3autochess_m01'
MATERIAL = 'chess_char_2_01_a'
GOLD = 'chess_char_2_01_b'
EQUIPMENT = 'chess_item_3_03_e_a'
GOLD_EQUIPMENT = 'chess_item_3_03_e_b'


def test_two_card_recipe_is_recorded_as_an_operator_fusion():
    operations = LocalOperations()
    operations.scope = (SESSION, 1, 2)
    result = []
    material = {'material': MATERIAL, 'count': 2}
    item = {'kind': 'operator', 'id': 42, 'chessId': GOLD}

    def emit(category, action, piece, **details):
        result.append({'category': category, 'type': action, 'kind': piece['kind'],
                       'instanceId': piece['id'], 'chessId': piece['chessId'], 'round': 2, 'seat': 1, **details})

    operations._fusion(item, material, emit)
    operations._fusion(item, material, emit)
    assert [row['type'] for row in result] == ['卡牌二连合成']
    restored = LocalOperations()
    assert restored._accept_archived_receipt(result[0])
    assert not restored._accept_archived_receipt(result[0])


def piece(i, template=0, kind='operator', area='hand', **fields):
    return {'id': i, 'templateId': template, 'kind': kind, 'area': area, **fields}


def template_number(chess):
    return next(int(number) for number, name in operation_catalog()['season']['templates'].items() if name == chess)


def sample(pieces, *, coin=10, offers=(), seq=1, seat=1, round_=2, ready=False, **extra):
    catalog = operation_catalog()['season']['templates']
    inventory = {
        'session': SESSION,
        'source': 'protocol_preparation',
        'round': round_,
        'seat': 1,
        'phase': 3,
        'refreshSeq': seq,
        'goodsType': 0,
        'pieces': pieces,
        'hand': [],
        'offers': [{'slotId': s, 'templateId': t, 'price': p} for s, t, p in offers],
    }
    shop = {
        'coin': coin,
        'refreshSeq': seq,
        'goodsType': 0,
        'level': 2,
        'frozen': False,
        'items': [{'slotId': s, 'chessId': catalog[str(t)], 'price': p} for s, t, p in offers],
    }
    return {
        'selfSeat': 1,
        'observedSeatCode': seat,
        'round': round_,
        'phase': 3,
        'stageId': STAGE,
        'modeId': MODE,
        'preparationInventory': inventory,
        'players': [{'seat': 1, 'ready': ready}],
        'shop': shop,
        **extra,
    }


def actions(rows):
    return [r['type'] for r in rows]


@pytest.mark.parametrize(
    'kind,normal,golden,total,label',
    [('operator', MATERIAL, GOLD, 3, '卡牌三连合成'),
     ('equipment', EQUIPMENT, GOLD_EQUIPMENT, 2, '装备二连合成')],
)
def test_purchase_immediately_combines_and_persists_once(kind, normal, golden, total, label):
    normal, golden = template_number(normal), template_number(golden)
    log = LocalOperations()
    materials = [piece(i, normal, kind) for i in range(total - 1)]
    log.observe(SESSION, sample(materials, offers=[(1, normal, 2)]))
    after = sample([piece(0, golden, kind)], coin=8)
    rows = log.observe(SESSION, after)
    assert actions(rows) == ['商店购买', label]
    assert rows[1]['count'] == total
    assert log.observe(SESSION, after) is rows
    report = BattleReportHistory().observe(SESSION, {**after, 'records': rows}, seed=19)
    assert report['records'] == rows
    other = LocalOperations()
    other.resume('resume', report, STAGE, 20)
    assert other.records == ()
    other.resume('resume', report, STAGE, 19)
    other.resume('resume', report, STAGE, 19)
    assert other.records == rows
    before = sample(materials, offers=[(1, normal, 2)])
    for snapshot in (before, after):
        snapshot['preparationInventory']['session'] = 'resume'
        other.observe('resume', snapshot)
    assert other.records == rows


def test_complete_recipe_with_board_material_and_instance_reuse():
    log = LocalOperations()
    log.observe(SESSION, sample([piece(1), piece(2), piece(3, area='board', x=2, y=3, direction=0)]))
    rows = log.observe(SESSION, sample([piece(3, 1)]))
    assert actions(rows) == ['卡牌三连合成']
    assert rows[0]['chessId'] == GOLD and rows[0]['material'] == MATERIAL


def test_buffered_changes_record_return_plus_swap_without_polling_each_move():
    log = LocalOperations()
    start = [piece(1, area='board', x=2, y=3, direction=0), piece(2, area='board', x=4, y=3, direction=1)]
    swapped = [dict(start[0], x=4), dict(start[1], x=2)]
    returned = [piece(1), swapped[1]]
    a, b, c = [sample(p) for p in (start, swapped, returned)]
    queue = [(i, v['preparationInventory']) for i, v in enumerate((a, b, c), 1)]
    log.observe(SESSION, a, queue[:1])
    rows = log.observe(SESSION, c, queue)
    assert actions(rows) == ['棋子换位', '放回手牌区']
    assert log.observe(SESSION, c, queue) is rows


def test_unknown_or_interrupted_observations_do_not_create_actions():
    log = LocalOperations()
    a = sample([piece(1), piece(2), piece(3)])
    log.observe(SESSION, a)
    log.observe(SESSION, sample([], seat=2))
    assert not log.observe(SESSION, sample([piece(1, 1)]))
    assert not log.observe(SESSION, sample([], round_=3))
    log.observe(SESSION, a, [(10, a['preparationInventory'])])
    c = sample([piece(1, 1)])
    assert not log.observe(SESSION, c, [(13, c['preparationInventory'])])
    assert not log.observe(SESSION, sample([]))


def test_unrelated_economy_delta_and_missing_offer():
    log = LocalOperations()
    log.observe(SESSION, sample([], offers=[(0, 0, 2), (1, 2, 3)]))
    rows = log.observe(SESSION, sample([], coin=6, offers=[(1, 2, 3)]))
    assert rows == ()
    assert actions(log.observe(SESSION, sample([], coin=6, offers=[(1, 2, 3)], ready=True))) == ['准备就绪']


def test_equipment_transfers_require_stable_identity_and_holder():
    log = LocalOperations()
    item = piece(55, template_number(EQUIPMENT), 'equipment')
    log.observe(SESSION, sample([piece(7), item]))
    equipped = dict(item, area='attached', holder=7)
    assert actions(log.observe(SESSION, sample([piece(7), equipped]))) == ['装备穿戴']
    assert actions(log.observe(SESSION, sample([piece(7), item]))) == ['装备穿戴', '卸下装备']


def test_combat_start_is_one_formation_and_clock_reset_is_a_baseline():
    log = LocalOperations()
    formation = [{'id': i, 'chessId': MATERIAL, 'position': {'x': i, 'y': 2}} for i in (1, 2)]
    log.observe(SESSION, sample([], preparationLineup={'items': formation}))
    deployed = [{'id': i, 'entityUid': 100 + i, 'x': i, 'y': 2, 'chessId': MATERIAL, 'seat': 1} for i in (1, 2)]

    def combat(frame, items, epoch=0):
        return log.observe(
            SESSION,
            dict(sample([]), phase=4, chessState={'sourceFrame': frame, 'deployed': items}, _clockEpoch=epoch),
        )

    first = combat(1, deployed[:1])
    both = combat(2, deployed)
    assert actions(both) == ['开战阵容'] and len(both[0]['items']) == 2
    assert len(first[0]['items']) == 1
    assert combat(3, [dict(deployed[0], x=5), deployed[1]]) is both
    assert combat(1, [], 1) is both
    assert combat(2, deployed, 1) is both
    assert actions(combat(3, [dict(deployed[0], entityUid=201), deployed[1]], 1)) == ['开战阵容', '重新部署']


def test_confirmed_removal_matches_an_accepted_local_intent():
    from struct import pack
    from backend.app.services.garrison_wire import decode
    from backend.app.services.garrison_protocol_report import MatchScope, ProtocolAnalysis

    analysis = ProtocolAnalysis()
    scope = MatchScope(SESSION, MODE, STAGE, round=2, phase=3, seat=1, stage_seed=7)
    analysis.synchronize(scope)
    log = LocalOperations()
    cards = [piece(10), piece(33, template_number(EQUIPMENT), 'equipment')]
    a = sample(cards)

    def consume(value, initial=False):
        inv = value['preparationInventory']
        if initial:
            analysis._event(
                {'kind': 'scope', 'round': 2, 'phase': 3, 'seats': (1, 2), 'scene_inventories': [inv]}
            )
        else:
            analysis._event({'kind': 'preparation_pieces', 'round': 2, 'seat': 1, 'rows': [], 'inventory': inv})
        view = analysis.snapshot('connected')
        return log.observe(
            SESSION, {**value, 'preparationInventory': view['preparationInventory']}, view['inventoryChanges']
        )

    assert not consume(a, True)
    analysis._event(decode('up', 323, pack('!iiBi', 10, 33, 0, -1)))
    assert actions(consume(sample(cards[:1]))) == ['使用装备']
    analysis._event(decode('up', 325, pack('!iB', 10, 0)))
    assert actions(consume(sample([], coin=12))) == ['使用装备', '出售']


def test_legacy_resume_only_keeps_confirmed_own_shop_rows():
    archive = {
        'capture': {'stageId': STAGE, 'stageSeed': 42, 'self': 1},
        'shopHistory': {
            'rows': [
                {'round': 2, 'seat': seat, 'seq': 3, 'goodsType': 0, 'kind': kind}
                for seat, kind in ((1, 'baseline'), (1, 'paid'), (2, 'free'))
            ]
        },
    }
    log = LocalOperations()
    log.resume(SESSION, archive, STAGE, 42)
    assert actions(log.records) == ['付费刷新']


def test_resume_keeps_local_legacy_deployments_once_and_rejects_foreign_or_incomplete_rows():
    legacy = {'round': 2, 'seat': 1, 'type': '部署', 'id': 1, 'chessId': MATERIAL,
              'position': {'x': 3, 'y': -1}, 'sourceFrame': 12}
    modern = {'round': 2, 'seat': 1, 'type': '准备就绪', 'id': 'ready', 'category': '准备'}
    archive = {'capture': {'stageId': STAGE, 'stageSeed': 42, 'self': 1},
               'records': [legacy, modern, dict(legacy), dict(modern), {**modern, 'seat': 2, 'id': 'foreign'},
                           {**legacy, 'id': 2, 'sourceFrame': None}, {**legacy, 'id': 3, 'type': '命中'}]}
    log = LocalOperations()
    log.resume(SESSION, archive, STAGE, 42)
    assert log.records == (legacy, modern)


def test_unidentified_legacy_shop_cannot_restore_unattributed_purchase():
    log = LocalOperations()
    archive = {'capture': {'stageId': STAGE, 'stageSeed': 42},
               'shopHistory': {'rows': [{'round': 2, 'seq': 1, 'goodsType': 0, 'kind': 'paid'}]}}
    log.resume(SESSION, archive, STAGE, 42)
    assert log.records == ()


def test_resumed_formation_same_id_uses_its_last_published_revision():
    log = LocalOperations()
    first = {'id': 'formation', 'round': 2, 'seat': 1, 'category': '作战', 'type': '开战阵容', 'items': []}
    last = {**first, 'items': [{'chessId': MATERIAL, 'instanceId': 3}]}
    log.resume(SESSION, {'capture': {'stageId': STAGE, 'stageSeed': 42, 'self': 1},
                         'records': [first, last]}, STAGE, 42)
    assert log.records == (last,)


@pytest.mark.parametrize('seat,expected', [(1, True), (2, False)])
def test_resume_waits_for_current_seat_before_importing_player_scoped_history(seat, expected):
    from pathlib import Path
    from unittest.mock import Mock
    from backend.app.services.garrison_capture import GarrisonCapture

    capture = GarrisonCapture(Path('unused'))
    capture._session = SESSION
    capture.report_store = Mock()
    capture._archive_writer = Mock()
    row = {'id': 'ready', 'round': 2, 'seat': 1, 'category': '准备', 'type': '准备就绪'}
    stored = {'capture': {'self': 1, 'stageId': STAGE, 'stageSeed': 42},
              'archive': {'finished': False}, 'records': [row]}
    capture._archive_writer.latest_match.return_value = stored
    capture._set(0, 'active', session=SESSION, value=sample([], selfSeat=None, stageSeed=42))
    capture._set(0, 'active', session=SESSION, value=sample([], selfSeat=None, stageSeed=None))
    assert capture._operations.records == ()
    capture._archive_writer.submit.assert_not_called()
    capture._set(0, 'active', session=SESSION, value=sample([], selfSeat=seat, stageSeed=42))
    assert capture._operations.records == ((row,) if expected else ())
    assert capture._archive_writer.latest_match.call_count == (1 if expected else 2)


def test_saved_archive_preserves_operation_rows_after_reload(tmp_path):
    from backend.app.services.garrison_report_store import GarrisonReportStore

    session = '0123456789abcdef' * 2
    store = GarrisonReportStore(tmp_path)
    operations = LocalOperations()
    a, b = sample([]), sample([], ready=True)
    operations.observe(session, a)
    rows = operations.observe(session, b)
    report = BattleReportHistory().observe(session, {**b, 'records': rows}, seed=22)
    store.save(report, finished=False, revision=1)
    archive = store.read(session)
    assert archive['records'] == list(rows)
    resumed = LocalOperations()
    resumed.resume('new', archive, STAGE, 22)
    assert actions(resumed.records) == ['准备就绪']
