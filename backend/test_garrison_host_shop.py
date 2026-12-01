"""Replay shop evidence through the PC capture path, independently of the board."""
from struct import pack

import pytest

from backend.test_garrison_host_session import Replay, frame, full, scene
from backend.test_garrison_scene_fields import preparation


OFFERS = [(3, 4, 220, 0), (4, 2, 311, 1)]
BOARD_CONFLICT = [(114, -65535, 0), (114, -65534, 0)]


def scene_with_preparation(*rows):
    return scene(8, 3)[:-20] + bytes(4) + pack('!H', len(rows)) + b''.join(rows) + bytes(14)


@pytest.mark.parametrize('message', (300, 302, 306, 354))
def test_shop_does_not_require_consistent_board_and_is_archived(message):
    trace = Replay()
    trace.send(frame(300, full(42, 8, 3)))
    body = preparation(BOARD_CONFLICT, offers=OFFERS)
    if message == 300:
        body = full(42, 8, 3)[:-len(scene(8, 3))] + scene_with_preparation(body)
    elif message == 302:
        body = scene_with_preparation(body)
    elif message == 354:
        body = bytes(6) + bytes([1]) + body
    trace.send(frame(message, body))
    state = trace.session.snapshot()
    assert state.get('preparationInventory') is None
    assert state['fieldStates']['shop']['collectionState'] == 'current'
    shop = state['shop']
    assert (shop['round'], shop['phase'], shop['seat']) == (8, 3, 2)
    assert [(i['slotId'], i['templateId']) for i in shop['items']] == [(3, 220), (4, 311)]
    assert shop['observedAt']
    trace.send(b'', flags=1)
    report = trace.session.take_closed()[0]['betaReport']
    history = report['shopHistory']['rows']
    assert len(history) == 1 and len(history[0]['items']) == 2


def test_sparse_scene_preserves_observation_and_explicit_invalid_rows_clear_it():
    trace = Replay()
    trace.send(frame(300, full(42, 8, 3)))
    local = preparation(BOARD_CONFLICT, offers=OFFERS)
    trace.send(frame(306, local))
    shop = trace.session.snapshot()['shop']
    for sparse in (scene(8, 3), scene_with_preparation(bytes([1]) + local[1:])):
        trace.send(frame(302, sparse))
        assert trace.session.snapshot()['shop'] == shop
    trace.send(frame(302, scene_with_preparation(local, local)))
    assert trace.session.snapshot()['fieldStates']['shop']['collectionState'] == 'unavailable'
    trace.send(frame(306, preparation([], offers=OFFERS)))
    trace.send(frame(306, preparation([], offers=OFFERS[:1] * 2)))
    state = trace.session.snapshot()
    assert state['preparationInventory'] and state.get('shop') is None


@pytest.mark.parametrize('message', (302, 306, 354))
def test_damaged_preparation_section_withdraws_shop_without_a_later_message(message):
    trace = Replay()
    trace.send(frame(300, full(42, 8, 3)))
    local = preparation([], offers=OFFERS)
    trace.send(frame(306, local))
    if message == 302:
        damaged = scene_with_preparation(local)[:-40]
    elif message == 354:
        damaged = bytes(6) + bytes([1]) + local[:-1]
    else:
        damaged = local[:-1]
    assert trace.send(frame(message, damaged))
    state = trace.session.snapshot()
    assert state.get('shop') is None and state.get('preparationInventory') is None
    assert state['fieldStates']['shop']['collectionState'] == 'unavailable'


def test_valid_empty_shop_expires_on_phase_or_round_change():
    for number, phase in ((8, 4), (9, 3)):
        trace = Replay()
        trace.send(frame(300, full(42, 8, 3)))
        trace.send(frame(306, preparation(BOARD_CONFLICT)))
        empty = trace.session.snapshot()
        assert empty['shop']['items'] == [] and empty['fieldStates']['shop']['collectionState'] == 'current'
        trace.send(frame(302, scene(number, phase)))
        next_state = trace.session.snapshot()
        assert next_state.get('shop') is None
        assert next_state['fieldStates']['shop']['collectionState'] == 'unavailable'


def test_reconnect_resumes_report_and_waits_for_local_shop_evidence():
    trace = Replay()
    trace.send(frame(300, full(42, 8, 3)))
    trace.send(frame(306, preparation(BOARD_CONFLICT, offers=OFFERS)))
    session = trace.session.snapshot()['captureSessionId']
    trace.send(b'', flags=1)
    assert len(trace.session.take_closed()[0]['betaReport']['shopHistory']['rows']) == 1
    trace.send(frame(300, full(42, 8, 3)))
    recovered = trace.session.snapshot()
    assert recovered['captureSessionId'] == session
    assert recovered.get('shop') is None
    trace.send(frame(306, preparation(BOARD_CONFLICT, offers=OFFERS[:1])))
    assert len(trace.session.snapshot()['shop']['items']) == 1
