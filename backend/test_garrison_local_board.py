"""Regression cases from a live match for the local-seat operation recorder."""
from backend.app.services.garrison_operations import LocalOperations


def roster(round_no, positions, hand=()):
    def chess(ident):
        return {'id': ident, 'chessId': f'chess_char_{ident}'}
    return {'round': round_no, 'phase': 3, 'observedSeatCode': 1, 'selfSeat': 1,
            'chessState': {'hand': [chess(i) for i in hand]},
            'preparationLineup': {'items': [{**chess(i), 'position': {'x': x, 'y': y, 'directionCode': 1}}
                                             for i, x, y in positions]}}


def test_memory_coordinate_rebase_preserves_later_real_swap():
    ledger = LocalOperations()
    local = [(282, 5, 4), (396, 4, 4), (279, 3, 5)]
    distant = [(i, x + 17, y + 7) for i, x, y in local]
    ledger.observe('game', roster(12, distant))
    ledger.observe('game', roster(12, local))
    swapped = [(282, 4, 4), (396, 5, 4), local[2]]
    events = ledger.observe('game', roster(12, swapped))
    assert [r['type'] for r in events] == ['棋子换位']
    assert {events[0]['instanceId'], events[0]['other']['instanceId']} == {282, 396}
    # A single long drag in a large map is still an action.
    moved = [(282, 18, 15), *swapped[1:]]
    assert ledger.observe('game', roster(12, moved))[-1]['type'] == '移动棋子'


def test_known_hand_instance_reappearing_after_round_transition_is_not_a_new_card():
    ledger = LocalOperations()
    ledger.observe('game', roster(8, [], [662]))
    ledger.observe('game', roster(9, [], []))
    events = ledger.observe('game', roster(9, [], [662, 780]))
    assert [(r['type'], r['instanceId']) for r in events] == [('卡牌入手', 780)]
    ledger.observe('second', roster(1, [], []))
    assert ledger.observe('second', roster(1, [], [662]))[0]['instanceId'] == 662


def combat(frame, ids, epoch=1):
    pos = {279: (3, 5), 396: (4, 4)}
    return {'selfSeat': 1, 'observedSeatCode': 1, 'round': 6, 'phase': 4, '_clockEpoch': epoch,
            'chessState': {'sourceFrame': frame, 'deployed': [
                {'id': i, 'seat': 1, 'entityUid': i + 100, 'chessId': f'chess_char_{i}',
                 'x': pos[i][0], 'y': pos[i][1]} for i in ids]} if frame is not None else None}


def test_partial_opening_frames_reconcile_only_confirmed_prepared_positions():
    ledger = LocalOperations()
    ledger.observe('game', roster(6, [(279, 3, 5), (396, 4, 4)]))
    ledger.observe('game', combat(1, []))
    ledger.observe('game', combat(None, []))
    ledger.observe('game', combat(13, [279]))
    ledger.observe('game', combat(None, []))
    events = ledger.observe('game', combat(48, [279, 396]))
    assert [r['type'] for r in events] == ['开战阵容']
    assert {p['instanceId'] for p in events[0]['items']} == {279, 396}
    assert ledger.observe('game', combat(49, [279, 396])) is events


def test_late_or_restarted_segment_cannot_reconstruct_the_opening():
    for frame, epoch in [(1710, 1), (20, 2)]:
        ledger = LocalOperations()
        ledger.observe('game', roster(6, [(279, 3, 5)]))
        ledger.observe('game', combat(15, []))
        ledger.observe('game', combat(None, []))
        assert ledger.observe('game', combat(frame, [279], epoch)) == ()
    late = LocalOperations()
    late.observe('game', roster(6, [(279, 3, 5)]))
    assert late.observe('game', combat(1710, [279])) == ()


def test_shared_translation_inside_confirmed_local_map_keeps_the_moves():
    ledger = LocalOperations()
    local = [(1, 3, 4), (2, 3, 5), (3, 4, 6)]
    board = {'originX': 0, 'originY': 0, 'rows': 9, 'cols': 11}
    ledger.observe('game', dict(roster(10, local), map=board))
    moved = [(i, x + 3, y) for i, x, y in local]
    rows = ledger.observe('game', dict(roster(10, moved), map=board))
    assert [row['type'] for row in rows] == ['移动棋子'] * 3


def test_missing_lineup_and_hand_cannot_be_taken_for_an_empty_board():
    ledger = LocalOperations()
    value = roster(6, [(279, 3, 5)])
    ledger.observe('game', value)
    ledger.observe('game', {**value, 'preparationLineup': None, 'chessState': None})
    assert ledger.observe('game', value) == ()

