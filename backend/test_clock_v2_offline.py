"""Public clock contract. Synthetic snapshots only, no network, game or service."""
import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend.app.services import websocket_api as ws
from core.pc.pc_battle import PcBattleSample


@pytest.fixture
def clock(monkeypatch):
    api = ws.WebSocketApi(enabled=False, app_version='offline')
    now = SimpleNamespace(ms=0)
    monkeypatch.setattr(ws, 'time', SimpleNamespace(
        monotonic=lambda: 10 + now.ms / 1000, time=lambda: 1000 + now.ms / 1000))
    sample = PcBattleSample((1, 2, 'test'), 'test', 1800, 59.99994, 66.8822, 2, 1)

    def fast(ms, paused=True, scale=0., *, reading=sample):
        now.ms = ms
        return api.publish_pc_battle(reading, clock_only=True, domains={
            'pause': {'value': paused, 'sourceFrame': reading.frame},
            'timeScale': {'value': scale, 'sourceFrame': reading.frame}})

    return api, sample, now, fast


def test_partial_does_not_replace_live_paused_clock_but_publishes_counters(clock):
    api, sample, now, fast = clock
    fast(0)
    before = api._snapshots['battle']
    assert not fast(240)
    now.ms = 260
    counters = {'currentCost': 8, 'killedEnemies': 10, 'missedEnemies': 0,
                'total_enemies': 42, 'lifePoints': 3}
    assert api.publish_pc_battle(sample, partial=True, domains={
        k: {'value': v, 'sourceFrame': 1798} for k, v in counters.items()})
    assert api._snapshots['battle'] is before
    assert before['isPaused'] is True and before['timeScale'] == 0
    stage = api._snapshots['stage_global']
    for k, v in counters.items():
        name = 'totalEnemies' if k == 'total_enemies' else k
        assert stage['runtime'][name] == v
        record = stage['fieldStates']['stage_global.' + name]
        assert record['collectionState'] == 'current'
        assert record['sourceFrame'] == record['acceptedFrame'] == 1798
        assert record['latestKnownFrame'] == 1800
    assert fast(265)
    assert api._snapshots['battle']['meta']['clockSampleSeq'] == 2
    # Stop the fast worker: the normal clock can take over, never restamp old fields.
    now.ms = 530
    assert api.publish_pc_battle(sample, partial=True, domains={})
    data = api._snapshots['battle']
    assert data['fixedFrame'] == 1800 and 'isPaused' not in data and 'timeScale' not in data
    state = data['fieldStates']['battle.isPaused']
    assert state['reason'] == 'not_sampled' and state['sourceFrame'] is None
    assert state['changeKind'] == 'lost' and state['changedAtFrame'] is None
    assert fast(531)
    assert api._snapshots['battle']['fieldStates']['battle.isPaused']['changeKind'] == 'recovered'


def test_failed_clock_and_mismatched_readings_do_not_inherit_evidence(clock):
    api, sample, now, fast = clock
    fast(0)
    now.ms = 10
    assert api.publish_pc_battle(sample, clock_only=True, domains={
        'pause': {'value': None, 'reason': 'read_failed'},
        'timeScale': {'value': .2, 'sourceFrame': 1799}})
    data = api._snapshots['battle']
    assert 'timeScale' not in data and 'isPaused' not in data
    assert data['fieldStates']['battle.isPaused']['code'] == 'CAPTURE.READ_FAILED'
    assert data['fieldStates']['battle.timeScale']['code'] == 'CAPTURE.FRAME_INCONSISTENT'
    assert not fast(11, reading=replace(sample, frame=1799))
    assert fast(12)
    assert api.publish_pc_battle(None, reason='pc_waiting_battle', publish_stage=True)
    assert 'fixedFrame' not in api._snapshots['battle']
    api.begin_session()
    assert fast(20)
    data = api._snapshots['battle']
    assert data['meta']['clockSampleSeq'] == 1
    assert data['fieldStates']['battle.timeScale']['changeSeq'] == 0


def test_pc_same_frame_edges_survive_coalescing_without_mutating_other_views(clock):
    api, sample, now, fast = clock
    assert fast(0)
    first = api._snapshots['battle']
    assert fast(8, False, .2)
    assert fast(12)
    assert not fast(24)
    assert fast(270)
    data = api._snapshots['battle']
    assert data['meta']['clockSampleSeq'] == 4
    for key in ('battle.isPaused', 'battle.timeScale'):
        state = data['fieldStates'][key]
        assert state['changeSeq'] == 2 and state['changeKind'] == 'value'
        assert state['changedAtFrame'] == 1800 and state['changedAtSampleSeq'] == 3
        assert first['fieldStates'][key]['changeSeq'] == 0
        assert 'changeSeq' not in api._source_snapshots['battle']['fieldStates'][key]
        assert 'changeSeq' not in api.local_snapshot()['battle']['fieldStates'][key]
    assert fast(275, reading=replace(sample, real_play_time=66.89))
    assert api._snapshots['battle']['realPlayTime'] == 66.89
    assert api._snapshots['battle']['fieldStates']['battle.isPaused']['changeSeq'] == 2


def test_policy_change_hides_value_and_edge_history(clock):
    api, sample, now, fast = clock
    fast(0)
    fast(10, False, .2)
    api._default_policy.commit({'battle.timeScale': {'publish': False}})
    api.policy_changed()
    assert fast(15)
    result = api._snapshots['battle']
    assert 'timeScale' not in result and 'changeSeq' not in result['fieldStates']['battle.timeScale']
    assert result['fieldStates']['battle.isPaused']['changeSeq'] == 0
    assert not api.publish_pc_battle(sample, policy_generation=0, clock_only=True)
    assert api._snapshots['battle'] is result


def test_throttled_pause_sent_at_next_slot_without_new_input(clock):
    api, _, now, fast = clock

    async def run():
        client = ws._Client(None, 'game', subscriptions={'battle': {'rateHz': 60}})
        fast(0, False, .2)
        await api._emit(client, 'battle', api._snapshots['battle'])
        old = client.pending.pop('battle.updated')
        api._release_delivery(client, old)
        fast(8)
        await api._emit(client, 'battle', api._snapshots['battle'])
        task = client.battle_flush
        assert task and not client.pending
        assert not fast(16)
        now.ms = 17
        await task
        data = json.loads(client.pending['battle.updated']['encoded'])
        assert data['isPaused'] is True and data['meta']['clockSampleSeq'] == 2
        assert client.battle_flush is None
        assert not fast(25)
        api._discard_pending_topic(client, 'battle')
        assert api._delivery_budget.stats()['reserved'] == 0

    asyncio.run(run())


@pytest.mark.parametrize('action', ['latest', 'unsubscribe', 'resubscribe', 'session', 'policy', 'close'])
def test_one_deferred_delivery_per_peer_and_no_retired_snapshot(clock, action):
    api, _, now, fast = clock

    async def run():
        client = ws._Client(None, 'game', subscriptions={'battle': {'rateHz': 60}})
        api._clients.add(client)
        fast(0)
        client.last_sent['battle'] = 10.
        fast(8, False, .2)
        await api._broadcast_latest('battle')
        task = client.battle_flush
        fast(12)
        await api._broadcast_latest('battle')
        assert task and client.battle_flush is task
        if action == 'unsubscribe':
            await api._command(client, '{"type":"unsubscribe","topics":["battle"]}')
        elif action == 'resubscribe':
            await api._command(client, '{"type":"subscribe","topics":{"battle":{"rateHz":1}}}')
            assert client.queue.qsize() == 2
            while not client.queue.empty():
                api._release_delivery(client, client.queue.get_nowait())
        elif action == 'session':
            api.begin_session()
        elif action == 'policy':
            api._default_policy.commit({'battle.timeScale': {'publish': False}})
            api.policy_changed()
        elif action == 'close':
            client.closing = True
            api._cancel_battle_flush(client)
        now.ms = 17
        await asyncio.wait([task])
        if not task.cancelled():
            task.result()
        assert client.battle_flush is None
        if action == 'latest':
            data = json.loads(client.pending['battle.updated']['encoded'])
            assert data['isPaused'] is True
            assert data['fieldStates']['battle.isPaused']['changeSeq'] == 2
            api._discard_pending_topic(client, 'battle')
        assert not client.pending and client.buffered_bytes == 0

    asyncio.run(run())


def test_emulator_runtime_merge_does_not_advance_clock_sequence():
    api = ws.WebSocketApi(enabled=False, app_version='offline')
    assert api.publish_timer({'source': 'guest', 'connected': True, 'frame_count': 0, 'game_time': 0.})
    api.publish_runtime({'frame_consistent': True, 'state': 2, 'fixed_frame': 3,
                         'paused_snapshot': False, 'enemies': [], 'characters': []})
    data = api._snapshots['battle']
    assert data['meta']['clockSampleSeq'] == 1 and data['fixedFrame'] == 0
    assert data['fieldStates']['battle.isPaused']['sourceFrame'] == 3
    assert 'changeSeq' not in data['fieldStates']['battle.isPaused']
    assert api.publish_timer({'source': 'guest', 'connected': False})
    assert api._snapshots['battle']['meta']['clockSampleSeq'] == 2
    assert 'fixedFrame' not in api._snapshots['battle']


def test_invalid_pc_clock_retires_previous_frame_even_during_suppression(clock):
    api, _, now, fast = clock
    fast(0)
    now.ms = 8
    assert api.publish_pc_battle(None, clock_only=True, reason='pc_read_failed')
    data = api._snapshots['battle']
    assert data['connected'] is False and 'fixedFrame' not in data
    assert data['meta']['clockSampleSeq'] == 2
    assert data['fieldStates']['battle.isPaused']['code'] == 'CAPTURE.READ_FAILED'
    assert fast(10)
    assert api._snapshots['battle']['fieldStates']['battle.isPaused']['changeSeq'] == 0


def test_deferred_clock_is_scoped_to_each_rate_and_does_not_relabel_events(clock):
    api, _, now, fast = clock

    async def run():
        quick, slow = [ws._Client(None, 'game', subscriptions={'battle': {'rateHz': hz}})
                       for hz in (60, 5)]
        for peer in (quick, slow):
            peer.last_sent['battle'] = 10.
            api._clients.add(peer)
        fast(8)
        await api._broadcast_latest('battle')
        now.ms = 17
        await quick.battle_flush
        assert 'battle.updated' in quick.pending and not slow.pending
        fast(210, False, 1.)
        old = slow.battle_flush
        await api._broadcast_latest('battle')
        await asyncio.wait([old])
        assert old.cancelled()
        for peer in (quick, slow):
            data = json.loads(peer.pending['battle.updated']['encoded'])
            assert data['isPaused'] is False
            assert data['fieldStates']['battle.isPaused']['changedAtSampleSeq'] == 2
            api._discard_pending_topic(peer, 'battle')
        assert api._delivery_budget.stats()['reserved'] == 0

    asyncio.run(run())


def test_independent_cost_and_same_frame_order_survive_partial_update(clock):
    api, sample, now, fast = clock
    fast(0)
    events = [{'timestamp': 28.3333, 'frame': 850, 'opName': name,
               'frameSource': 'timerCacheInterpolated'} for name in ('WITHDRAW', 'SPAWN')]
    api.publish_pc_battle(sample, partial=True, domains={
        'deployment': {'value': {'events': events}, 'sourceFrame': 1799},
        'currentCost': {'value': 0, 'sourceFrame': 1796},
        'killedEnemies': {'value': 3, 'sourceFrame': 1797}})
    assert api._snapshots['deploy']['events'] == events
    stage = api._snapshots['stage_global']
    assert stage['meta']['runtimeFrame'] is None
    assert stage['runtime']['currentCost'] == 0
    assert stage['fieldStates']['stage_global.currentCost']['sourceFrame'] == 1796
    assert stage['fieldStates']['stage_global.killedEnemies']['sourceFrame'] == 1797
    api.publish_pc_battle(sample, partial=True, domains={
        'currentCost': {'value': None, 'reason': 'read_failed'}})
    stage = api._snapshots['stage_global']
    assert 'currentCost' not in stage['runtime']
    assert stage['fieldStates']['stage_global.currentCost']['collectionState'] == 'unavailable'
    assert stage['runtime']['killedEnemies'] == 3
    api._default_policy.commit({'stage_global.killedEnemies': {'publish': False}})
    api.policy_changed()
    assert 'killedEnemies' not in api._snapshots['stage_global']['runtime']


def test_real_event_loop_flushes_latest_without_socket_or_additional_producer():
    async def run():
        api = ws.WebSocketApi(enabled=False, app_version='offline')
        client = ws._Client(None, 'game', subscriptions={'battle': {'rateHz': 60}})
        api._clients.add(client)
        api._loop = asyncio.get_running_loop()
        sample = PcBattleSample((1, 2, 'test'), 'test', 560, 18.67, 20., 2, 1)
        client.last_sent['battle'] = ws.time.monotonic()
        api.publish_pc_battle(sample, clock_only=True, domains={'pause': {'value': True}})
        await asyncio.wait_for(client.wake.wait(), timeout=1)
        assert client.battle_flush is None
        assert json.loads(client.pending['battle.updated']['encoded'])['isPaused'] is True
        api._discard_pending_topic(client, 'battle')
        assert api._delivery_budget.stats()['reserved'] == 0

    asyncio.run(run())
