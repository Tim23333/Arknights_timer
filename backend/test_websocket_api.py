# -*- coding: utf-8 -*-
import asyncio
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import websockets

from backend.app.services.websocket_api import WebSocketApi
from core.pc.pc_battle import PcBattleSample


def test_publication_survives_a_loop_closed_during_handoff():
    from backend.app.services.websocket_api import _Client

    def close_loop(*_args):
        raise RuntimeError('Event loop is closed')

    api = WebSocketApi(enabled=False, app_version='test')
    loop = SimpleNamespace(is_running=lambda: True, is_closed=lambda: True, call_soon_threadsafe=close_loop)
    client = _Client(SimpleNamespace(), 'game')
    client.subscriptions['garrison'] = {'rateHz': 10}
    api._loop = loop
    api._clients.add(client)
    api.publish_garrison({'status': 'degraded', 'captureSessionId': 'test-capture'})
    assert api.local_snapshot({'garrison'})['garrison']['captureSessionId'] == 'test-capture'
    assert 'garrison' not in api._scheduled_topics
    assert api.stop(timeout=0)


def test_busy_topic_yields_to_pending_network_work(monkeypatch):
    from backend.app.services.websocket_api import _Client

    async def exercise():
        api = WebSocketApi(enabled=False, app_version='test')
        topic = 'garrison'
        api.publish_garrison({'status': 'degraded'})
        api._clients.add(_Client(SimpleNamespace(), 'game'))
        ready = asyncio.Event()
        deliveries = []
        local_version = api.local_versions()[topic]

        async def emit(_client, _topic, _data):
            deliveries.append(ready.is_set())
            if len(deliveries) < 3:
                api._publish(topic, api._snapshots[topic], notify_local=False)

        async def network_work():
            ready.set()

        monkeypatch.setattr(api, '_emit', emit)
        await asyncio.gather(api._broadcast_latest(topic), network_work())
        assert deliveries == [False, True, True]
        assert api.local_versions()[topic] == local_version

    asyncio.run(exercise())


def test_outbound_latest_topic_replacement_and_unsubscribe_release_budget():
    from backend.app.services.websocket_api import _Client

    async def exercise():
        api = WebSocketApi(enabled=False, app_version='test')
        client = _Client(SimpleNamespace(close=AsyncMock()), 'game')
        await api._queue(client, 'battle.updated', {'frame': 1}, reliable=False)
        reserved = api._delivery_budget.stats()['reserved']
        await api._queue(client, 'battle.updated', {'frame': 2}, reliable=False)
        assert client.dropped == 1
        assert api._delivery_budget.stats()['reserved'] == reserved
        await api._command(client, json.dumps({'type': 'unsubscribe', 'topics': ['battle']}))
        assert api._delivery_budget.stats()['reserved'] == client.buffered_bytes == 0

    asyncio.run(exercise())


def test_outbound_oversized_reliable_value_closes_peer_without_partial_reply(monkeypatch):
    from backend.app.services import websocket_api

    async def exercise():
        api = WebSocketApi(enabled=False, app_version='test')
        client = websocket_api._Client(SimpleNamespace(close=AsyncMock()), 'game')
        monkeypatch.setattr(websocket_api, '_MAX_MESSAGE_BYTES', 16)
        await api._queue(client, 'deploy.updated', {'events': [{'message': 'sample data'}]})
        assert client.queue.empty() and client.closing
        client.websocket.close.assert_awaited_once_with(code=1013, reason='outbound message budget exceeded')
        assert api._delivery_budget.stats()['reserved'] == 0

    asyncio.run(exercise())


def test_connection_budget_releases_owned_slot_on_disconnect(monkeypatch):
    from backend.app.services import websocket_api
    from websockets.exceptions import InvalidHandshake

    monkeypatch.setattr(websocket_api, '_MAX_CONNECTIONS', 1)
    api = WebSocketApi(enabled=True, app_version='test', port=0)
    api.start_if_enabled()
    started = time.monotonic() + 3
    try:
        while not (port := api.status_snapshot()['port']):
            assert time.monotonic() < started
            time.sleep(.01)

        async def exercise():
            url = f'ws://127.0.0.1:{port}/v2/game'
            async with websockets.connect(url, proxy=None) as first:
                assert json.loads(await first.recv())['type'] == 'game.ready'
                with pytest.raises((InvalidHandshake, OSError)):
                    async with websockets.connect(url, proxy=None):
                        pytest.fail('Handshake budget admitted a second connection')
            async with websockets.connect(url, proxy=None) as next_client:
                assert json.loads(await next_client.recv())['type'] == 'game.ready'

        asyncio.run(exercise())
    finally:
        api.stop()


def test_roguelike_unrecognized_or_empty_failure_has_stable_code():
    api = WebSocketApi(enabled=False, app_version='test')
    api.publish_pc_roguelike({'runId': 'old'}, '')
    for reason in ('', 'new_source_reason'):
        api.publish_pc_roguelike({}, reason)
        sample = api.local_snapshot()['roguelike']
        assert 'runId' not in sample
        assert sample['meta']['reason'] == (reason or 'source_unavailable')
        assert sample['meta']['code'] == 'CAPTURE.SOURCE_UNAVAILABLE'


def test_roguelike_publication_rejects_samples_from_a_retired_policy_generation():
    api = WebSocketApi(enabled=False, app_version='test')
    generation = api._policy_provider().generation
    api.publish_pc_roguelike({'runId': 'current'}, '', policy_generation=generation)
    api.publish_pc_roguelike({'runId': 'stale'}, '', policy_generation=generation - 1)
    api.publish_pc_roguelike({}, 'read_failed', policy_generation=generation - 1)
    sample = api.local_snapshot()['roguelike']
    assert sample['runId'] == 'current'
    assert sample['meta']['policyGeneration'] == generation


def test_pc_clock_and_stage_use_existing_topics_and_clear_on_unavailable():
    api = WebSocketApi(enabled=False, app_version='test')
    level = 'Obt/Main/level_main_05-10'
    sample = PcBattleSample((100, 200, level), level, 84, 2.8, 2.79, 2, 1)
    assert api.publish_pc_battle(sample, publish_stage=True)
    state = api.local_snapshot()
    clock = state['battle']
    assert clock['meta']['captureSource'] == 'pc'
    assert clock['meta']['sourceFrame'] == clock['fixedFrame'] == 84
    assert clock['state'] == 'playing' and clock['speedLevel'] == 1
    assert clock['realPlayTime'] == 2.79 and 'isPaused' not in clock
    assert state['stage']['stage'] == {'levelId': level}
    assert state['stage']['meta']['sessionId'] == clock['meta']['sessionId']

    assert api.publish_pc_battle(None, reason='pc_waiting_battle', publish_stage=True)
    state = api.local_snapshot()
    assert state['battle']['meta']['collectionState'] == 'unavailable'
    assert 'fixedFrame' not in state['battle']
    assert 'stage' not in state['stage']


def test_native_pc_domains_preserve_per_field_and_frame_evidence():
    api = WebSocketApi(enabled=False, app_version='test')
    level = 'Obt/Main/level_main_05-10'
    sample = PcBattleSample((100, 200, level), level, 1473, 49.1, 38.5, 2, 2)
    domains = {
        'enemies': {'value': [({'id': 'pc-enemy-1', 'enemyId': 'enemy_1507_mephi',
                               'hp': 25698.76, 'lifecycle': 'active', 'alive': True,
                               'position': {'x': 2.0, 'y': 1.0}}, {'eid', 'hp', 'life_status', 'pos'})]},
        'characters': {'value': [({'id': 'pc-character-2', 'characterId': 'char_401_elysm',
                                  'hp': 1819, 'position': {'row': 4, 'col': 5}}, {'cid', 'hp', 'pos'})]},
        'enemy_detail': {'value': {'pc-enemy-1': {'rawAttributes': {0: 28000}, 'buffs': []}}},
        'stage_info': {'value': {'levelId': level, 'stageId': 'main_05-10', 'name': '长夜终尽'}},
        'deployment': {'value': {'events': [{'op': 0, 'charId': 'char_401_elysm'}],
                                 'squad': [{'charId': 'char_401_elysm'}]}},
        'rng': {'value': None, 'reason': 'rng_layout_unverified'},
        'pause': {'value': False},
        'timeScale': {'value': 2.0},
        'total_enemies': {'value': 73},
    }
    assert api.publish_pc_battle(sample, domains=domains)
    payload = api.local_snapshot()
    assert payload['battle']['isPaused'] is False and payload['battle']['timeScale'] == 2.0
    enemy = payload['enemies']['items'][0]
    assert enemy['hp'] == 25698.76 and 'maxHp' not in enemy
    assert enemy['fieldStates']['enemy.hp']['acceptedFrame'] == 1473
    assert enemy['fieldStates']['enemy.skill']['collectionState'] == 'unavailable'
    assert payload['characters']['items'][0]['hp'] == 1819
    assert payload['characters']['items'][0]['fieldStates']['character.cid']['collectionState'] == 'current'
    detail = payload['enemy_detail']['items'][0]
    assert detail['id'] == enemy['id'] and detail['rawAttributes']['0'] == 28000
    assert detail['fieldStates']['enemy_detail.buffs']['collectionState'] == 'current'
    assert detail['fieldStates']['enemy_detail.globalBuffs']['collectionState'] == 'unavailable'
    assert payload['stage']['stage']['levelId'] == level and len(payload['stage']['squad']) == 1
    assert payload['deploy']['events'][0]['op'] == 0 and 'journal' not in payload['deploy']
    assert payload['rng']['meta']['reason'] == 'rng_layout_unverified'
    assert payload['stage_global']['runtime']['totalEnemies'] == 73
    assert payload['stage_global']['identity']['stageName'] == '长夜终尽'
    assert payload['stage_units']['allyLayout'][0]['grid'] == {'row': 4, 'col': 5}

    assert api.publish_pc_battle(sample, domains={
        'enemies': {'value': None, 'reason': 'frame_inconsistent'},
        'characters': {'value': []},
    })
    payload = api.local_snapshot()
    assert payload['enemies']['items'] == [] and payload['enemies']['meta']['sourceFrame'] is None
    assert payload['characters']['items'] == [] and payload['characters']['meta']['sourceFrame'] == 1473


def test_native_pc_publishes_independent_domain_frames_without_restamping():
    api = WebSocketApi(enabled=False, app_version='test')
    level = 'Obt/Main/level_main_05-10'
    sample = PcBattleSample((100, 200, level), level, 104, 3.47, None, 2, 1)
    assert api.publish_pc_battle(sample, domains={
        'enemies': {'value': [({'id': 'foe', 'enemyId': 'enemy_1', 'hp': 7, 'lifecycle': 'active',
                               'position': {'x': 2, 'y': 3}}, {'eid', 'hp', 'life_status', 'pos'})], 'sourceFrame': 100},
        'characters': {'value': [], 'sourceFrame': 101},
        'total_enemies': {'value': 73, 'sourceFrame': 102},
        'pause': {'value': False, 'sourceFrame': 104},
    })
    state = api.local_snapshot()
    assert state['battle']['fixedFrame'] == 104
    assert state['enemies']['meta']['sourceFrame'] == 100
    assert state['enemies']['meta']['latestKnownFrame'] == 104
    assert state['enemies']['items'][0]['fieldStates']['enemy.hp']['acceptedFrame'] == 100
    assert state['characters']['meta']['sourceFrame'] == 101
    assert state['stage_global']['meta']['runtimeFrame'] is None
    assert state['stage_global']['fieldStates']['stage_global.totalEnemies']['sourceFrame'] == 102
    assert state['stage_units']['fieldStates']['stage_global.enemyLayout']['sourceFrame'] == 100


def test_pc_world_failure_preserves_original_field_frame_and_does_not_clear_roster():
    from dataclasses import replace

    api = WebSocketApi(enabled=False, app_version='test')
    level = 'Obt/Main/level_main_05-10'
    sample = PcBattleSample((100, 200, level), level, 104, 3.47, None, 2, 1)
    assert api.publish_pc_battle(sample, domains={
        'lifePoints': {'value': 3, 'sourceFrame': 100},
        'enemies': {'value': []},
    }, partial=True)
    after = replace(sample, frame=110)
    assert api.publish_pc_battle(after, domains={'lifePoints': {'value': None, 'reason': 'read_failed'}}, partial=True)
    state = api.local_snapshot()
    evidence = state['stage_global']['fieldStates']['stage_global.lifePoints']
    assert evidence['sourceFrame'] == 100
    assert evidence['latestKnownFrame'] == 110
    assert evidence['collectionState'] == 'unavailable'
    assert evidence['code'] == 'CAPTURE.READ_FAILED'
    assert 'lifePoints' not in state['stage_global']['runtime']
    assert state['enemies']['meta']['collectionState'] == 'current'

    assert api.publish_pc_battle(after, domains={'lifePoints': {'value': 2, 'sourceFrame': 109}}, partial=True)
    state = api.local_snapshot()
    assert state['stage_global']['runtime']['lifePoints'] == 2
    assert state['stage_global']['fieldStates']['stage_global.lifePoints']['sourceFrame'] == 109


def test_pc_clock_overtakes_slow_but_valid_domain_work_and_keeps_its_source():
    from dataclasses import replace

    api = WebSocketApi(enabled=False, app_version='test')
    level = 'Obt/Main/level_main_05-10'
    clock = PcBattleSample((100, 200, level), level, 100, 3.33, None, 2, 1)
    assert api.publish_pc_battle(clock, partial=True, domains={
        'total_enemies': {'value': 73, 'sourceFrame': 100},
        'stage_info': {'value': {'levelId': level, 'stageId': 'main_05-10'}, 'sourceFrame': 100},
    })
    advanced = replace(clock, frame=104, game_time=3.47)
    assert api.publish_pc_battle(advanced, clock_only=True,
                                domains={'pause': {'value': False, 'sourceFrame': 104}})
    assert not api.publish_pc_battle(clock, clock_only=True)
    assert api.publish_pc_battle(replace(clock, frame=102), partial=True, domains={
        'enemies': {'value': [({'id': 'foe', 'enemyId': 'enemy_1', 'hp': 7, 'lifecycle': 'active',
                               'skills': [{'name': 'example', 'remaining': 1.5}],
                               'pathing': {'available': True, 'sample_frame': 102,
                                           'next_waypoint': {'x': 2, 'y': 3}}},
                              {'eid', 'hp', 'life_status', 'skill', 'next_waypoint'})], 'sourceFrame': 102},
        'enemy_detail': {'value': {'foe': {'buffs': [{'key': 'example_buff'}]}}, 'sourceFrame': 102},
    })
    state = api.local_snapshot()
    assert state['battle']['fixedFrame'] == 104 and state['battle']['isPaused'] is False
    assert state['enemies']['meta']['sourceFrame'] == 102
    assert state['enemies']['meta']['latestKnownFrame'] == 104
    enemy = state['enemies']['items'][0]
    assert enemy['fieldStates']['enemy.skill']['sourceFrame'] == 102
    assert enemy['fieldStates']['enemy.next_waypoint']['sourceFrame'] == 102
    assert state['enemy_pathing']['items'][0]['pathing']['sampleFrame'] == 102
    detail = state['enemy_detail']['items'][0]
    assert detail['fieldStates']['enemy_detail.skills']['sourceFrame'] == 102
    assert detail['fieldStates']['enemy_detail.buffs']['sourceFrame'] == 102
    assert state['stage']['stage']['stageId'] == 'main_05-10'
    assert state['stage_global']['fieldStates']['stage_global.totalEnemies']['sourceFrame'] == 100
    assert state['stage_global']['fieldStates']['stage_global.fixedFrame']['sourceFrame'] == 104

    api.begin_session()
    assert api.publish_pc_battle(clock, partial=True, domains={'enemies': {'value': [], 'sourceFrame': 100}})
    assert 'totalEnemies' not in api.local_snapshot()['stage_global']['runtime']


def test_pc_short_roster_delivers_earlier_verified_frame_and_marks_other_fields_unavailable():
    api = WebSocketApi(enabled=False, app_version='test')
    level = 'Obt/Main/level_main_05-10'
    clock = PcBattleSample((100, 200, level), level, 105, 3.5, None, 2, 1)
    readings = {'enemies': {'core': True, 'sourceFrame': 103, 'value': [
        ({'id': 'foe', 'hp': 12, 'position': {'x': 2, 'y': 3}}, {'hp', 'pos'})],
        'departures': [({'id': 'departed', 'hp': 7, 'skills': [], 'endFrame': 103, 'lifecycle': 'departed'},
                       {'hp', 'skill', 'life_status', 'end_frame'}, {'hp': 102, 'skill': 99})]}}
    assert api.publish_pc_battle(clock, domains=readings, partial=True)
    topic = api.local_snapshot()['enemies']
    live, departed = topic['items']
    assert (topic['meta']['sourceFrame'], topic['meta']['latestKnownFrame']) == (103, 105)
    assert live['hp'] == 12 and live['fieldStates']['enemy.hp']['sourceFrame'] == 103
    assert live['fieldStates']['enemy.skill']['collectionState'] == 'unavailable'
    assert departed['fieldStates']['enemy.hp']['sourceFrame'] == 102
    assert departed['fieldStates']['enemy.skill']['sourceFrame'] == 99


def test_invalid_unsubscribe_is_rejected_before_any_subscription_is_changed():
    from unittest.mock import AsyncMock, patch
    api = WebSocketApi(enabled=False, app_version='test')
    client = SimpleNamespace(subscriptions={'battle': {}}, pending={})
    with patch.object(api, '_queue', new_callable=AsyncMock) as reply:
        asyncio.run(api._command(client, json.dumps({'type': 'unsubscribe', 'topics': ['battle', None]})))
    assert 'battle' in client.subscriptions
    assert reply.await_args.args[2]['code'] == 'INVALID_UNSUBSCRIBE'


def test_finished_broadcast_cannot_clear_the_next_producers_scheduled_marker():
    api = WebSocketApi(enabled=False, app_version='test')
    topic = 'battle'
    api._scheduled_topics.add(topic)
    class PublishAfterUnlock:
        scheduled = False
        def __enter__(self):
            return self
        def __exit__(self, *_):
            if not self.scheduled and topic not in api._scheduled_topics:
                self.scheduled = True
                api._scheduled_topics.add(topic)
    api._lock = PublishAfterUnlock()
    asyncio.run(api._broadcast_latest(topic))
    assert api._lock.scheduled and topic in api._scheduled_topics


def test_websocket_service_failure_has_same_code_in_status_and_log():
    from unittest.mock import AsyncMock, patch
    api = WebSocketApi(enabled=True, app_version='test', port=0)
    with patch.object(api, '_serve', AsyncMock(side_effect=OSError('port in use'))):
        with unittest.TestCase().assertLogs('backend.app.services.websocket_api') as logs:
            api._run()
    status = api.status_snapshot()
    assert status['state'] == 'failed' and status['code'] == 'UI.WEBSOCKET_FAILED'
    assert logs.records[0].code == status['code'] and logs.records[0].exc_info[0] is OSError


def test_garrison_error_code_survives_general_session_change():
    api = WebSocketApi(enabled=False, app_version="test", port=0)
    api.publish_garrison({"status": "degraded", "captureSessionId": "capture-1",
                          "meta": {"collectionState": "unavailable", "reason": "read_failed",
                                   "code": "ADB.ROOT_MISSING"}})
    for _ in range(2):
        value = api.local_snapshot({"garrison"})["garrison"]
        assert value["captureSessionId"] == "capture-1"
        assert value["meta"]["code"] == "ADB.ROOT_MISSING"
        assert value["meta"]["reason"] == "read_failed"
        api.begin_session()


class WebSocketApiTests(unittest.TestCase):
    def setUp(self):
        self.api = WebSocketApi(enabled=True, app_version="test", port=0)
        self.api.start_if_enabled()
        deadline = time.monotonic() + 3
        while self.api.port == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertNotEqual(self.api.port, 0)

    def tearDown(self):
        self.api.stop()

    def test_game_subscription_receives_versioned_battle_message(self):
        async def scenario():
            async with websockets.connect(
                f"ws://127.0.0.1:{self.api.port}/v2/game") as websocket:
                ready = json.loads(await websocket.recv())
                self.assertEqual(ready["type"], "game.ready")
                await websocket.send(json.dumps({
                    "type": "subscribe", "topics": {"battle": {"rateHz": 60}},
                }))
                updated = json.loads(await websocket.recv())
                self.assertEqual(updated["type"], "subscription.updated")
                self.api.publish_timer({"connected": True, "game_time": 12.5, "frame_count": 750})
                message = json.loads(await websocket.recv())
                self.assertEqual(message["type"], "battle.updated")
                self.assertEqual(message["schemaVersion"], 2)
                self.assertEqual(message["data"]["gameTime"], 12.5)

        asyncio.run(scenario())

    def test_ops_endpoint_rejects_game_topics(self):
        async def scenario():
            async with websockets.connect(
                f"ws://127.0.0.1:{self.api.port}/v2/ops") as websocket:
                status = json.loads(await websocket.recv())
                self.assertEqual(status["type"], "ops.status")
                self.assertNotIn("port", status["data"])
                self.assertEqual(status["data"]["service"]["protocolVersion"], 2)
                await websocket.send(json.dumps({
                    "type": "subscribe", "topics": {"battle": {"rateHz": 20}},
                }))
                updated = json.loads(await websocket.recv())
                self.assertEqual(updated["type"], "subscription.updated")
                self.assertEqual(updated["data"]["topics"]["battle"]["error"], "unsupported topic")

        asyncio.run(scenario())

    def test_ops_heartbeat_runs_without_game_frames(self):
        async def scenario():
            async with websockets.connect(
                f"ws://127.0.0.1:{self.api.port}/v2/ops") as websocket:
                await websocket.recv()
                await websocket.send(json.dumps({
                    "type": "subscribe", "topics": {"ops.heartbeat": {"rateHz": 2}},
                }))
                await websocket.recv()
                message = json.loads(await asyncio.wait_for(websocket.recv(), timeout=1.5))
                self.assertEqual(message["type"], "ops.heartbeat")

        asyncio.run(scenario())

    def test_disabling_releases_listener(self):
        self.api.set_enabled(False)
        self.assertFalse(self.api.status_snapshot()["enabled"])
        self.assertEqual(self.api.port, 0)

    def test_detail_target_filter_never_returns_unrequested_entities(self):
        data = {"items": [{"id": "enemy-1"}, {"id": "enemy-2"}]}
        projected = WebSocketApi._topic_data(
            "enemy_detail", data, {"scope": "selected", "ids": ["enemy-2"]})
        self.assertEqual(projected["items"], [{"id": "enemy-2"}])

    def test_selected_detail_subscription_requires_ids(self):
        async def scenario():
            async with websockets.connect(
                f"ws://127.0.0.1:{self.api.port}/v2/game") as websocket:
                await websocket.recv()
                await websocket.send(json.dumps({
                    "type": "subscribe",
                    "topics": {"enemy_detail": {"scope": "selected"}},
                }))
                updated = json.loads(await websocket.recv())
                self.assertEqual(
                    updated["data"]["topics"]["enemy_detail"]["error"],
                    "selected scope requires an ids array",
                )

        asyncio.run(scenario())

    def test_battle_snapshot_keeps_timer_clock_when_runtime_arrives_later(self):
        self.api.publish_runtime({
            "frame_consistent": True, "state": 2, "play_time": 15.0,
            "fixed_frame": 450, "speed_level": 2, "time_scale": 2.0,
            "paused_snapshot": False, "enemies": [], "characters": [],
        })
        self.api.publish_timer({
            "connected": True, "configured": True, "game_time": 15.1,
            "frame_count": 453, "source": "guest", "last_refresh": "now",
            "message": "ok",
        })
        self.api.publish_runtime({
            "frame_consistent": True, "state": 2, "play_time": 99.0,
            "fixed_frame": 2970, "speed_level": 2, "time_scale": 2.0,
            "paused_snapshot": False, "enemies": [], "characters": [],
        })
        battle = self.api._snapshots["battle"]
        self.assertEqual(battle["state"], "playing")
        self.assertEqual(battle["stateCode"], 2)
        self.assertEqual(battle["gameTime"], 15.1)
        self.assertEqual(battle["fixedFrame"], 453)
        self.assertEqual(battle["speedLevel"], 2)
        self.assertEqual(battle["clockSource"], "guest")
        self.assertTrue(battle["frameConsistent"])

    def test_runtime_exports_enemy_pos_x_and_pos_y(self):
        enemy = SimpleNamespace(
            eid="enemy-1", name="enemy", pos_x=3.25, pos_y=7.5,
            hp=100.0, max_hp=100.0, alive=True, lifecycle="active",
        )
        self.api.publish_runtime({
            "frame_consistent": True, "state": 2, "enemies": [enemy], "characters": [],
        })

        position = self.api._snapshots["enemies"]["items"][0]["position"]
        self.assertEqual(position, {"x": 3.25, "y": 7.5})

    def test_quality_uses_nested_io_metrics(self):
        self.api.publish_runtime({
            "frame_consistent": True, "state": 2, "enemies": [], "characters": [],
            "io_metrics": {"io_ms": 12.5},
        })

        self.assertEqual(self.api._snapshots["quality"]["ioMs"], 12.5)

    def test_rng_payload_excludes_process_and_address_fields(self):
        engine = {
            "id": 1, "role": "imp", "history": [0.1], "predictions": [0.2],
            "status": "engine=0x7991c196b000",
            "obj": "0x1234", "array": "0x5678", "process": "0x9999",
        }
        self.api.publish_rng({
            "status": "BattleController=0x7994bd87d5e8", "process": "0x1111", "via": "pointer-chain",
            "engines": [engine], "selected": engine, "selected_id": 1,
            "by_role": {"imp": engine},
        })

        payload = self.api._snapshots["rng"]
        self.assertEqual(payload["by_role"]["imp"]["history"], [0.1])
        self.assertEqual(payload["selected"]["predictions"], [0.2])
        self.assertNotIn("process", json.dumps(payload))
        self.assertNotIn("via", json.dumps(payload))
        self.assertNotIn("obj", json.dumps(payload))
        self.assertNotIn("array", json.dumps(payload))
        self.assertNotIn("0x7994bd87d5e8", json.dumps(payload))
        self.assertNotIn("0x7991c196b000", json.dumps(payload))
        self.assertIn("[redacted-address]", payload["status"])

    def test_rng_payload_redacts_default_runtime_object_representation(self):
        engine = {"id": 1, "role": "imp", "label": object()}
        self.api.publish_rng({"status": "ok", "selected": engine, "by_role": {"imp": engine}})

        self.assertNotIn("0x", json.dumps(self.api._snapshots["rng"]))

    def test_sequence_is_independent_for_each_client(self):
        async def scenario():
            async with websockets.connect(
                    f"ws://127.0.0.1:{self.api.port}/v2/game") as first, \
                    websockets.connect(
                    f"ws://127.0.0.1:{self.api.port}/v2/game") as second:
                first_ready = json.loads(await first.recv())
                second_ready = json.loads(await second.recv())
                command = json.dumps({
                    "type": "subscribe", "topics": {"battle": {"rateHz": 60}},
                })
                await first.send(command)
                await second.send(command)
                first_sub = json.loads(await first.recv())
                second_sub = json.loads(await second.recv())
                self.api.publish_timer({
                    "connected": True, "game_time": 1.0, "frame_count": 30,
                })
                first_update = json.loads(await first.recv())
                second_update = json.loads(await second.recv())
                self.assertEqual([
                    first_ready["sequence"], first_sub["sequence"],
                    first_update["sequence"],
                ], [1, 2, 3])
                self.assertEqual([
                    second_ready["sequence"], second_sub["sequence"],
                    second_update["sequence"],
                ], [1, 2, 3])

        asyncio.run(scenario())

    def test_begin_session_rotates_id_and_clears_previous_battle_topics(self):
        from backend.app.services.websocket_api import _Client

        self.api.publish_runtime({
            "frame_consistent": True, "state": 2,
            "enemies": [], "characters": [],
        })
        client = _Client(websocket=object(), kind="game")
        client.last_sent["battle"] = time.monotonic()
        with self.api._lock:
            self.api._clients.add(client)
        before = self.api._session_id
        after = self.api.begin_session()
        self.assertNotEqual(after, before)
        self.assertNotIn("enemies", self.api._snapshots)
        self.assertNotIn("characters", self.api._snapshots)
        self.assertEqual(self.api.status_snapshot()["resyncCount"], 1)
        self.assertEqual(client.last_sent, {})
        with self.api._lock:
            self.api._clients.discard(client)

    def test_ops_endpoint_cannot_request_deploy_history(self):
        async def scenario():
            async with websockets.connect(
                    f"ws://127.0.0.1:{self.api.port}/v2/ops") as websocket:
                await websocket.recv()
                await websocket.send(json.dumps({"type": "deploy.get_history"}))
                message = json.loads(await websocket.recv())
                self.assertEqual(message["type"], "error")
                self.assertEqual(message["data"]["code"], "ENDPOINT_FORBIDDEN")

        asyncio.run(scenario())

    def test_game_endpoint_can_request_deploy_history_without_subscription(self):
        async def scenario():
            self.api.publish_deploy(
                [{"op": 0}], {"stageId": "test"}, [], [])
            async with websockets.connect(
                    f"ws://127.0.0.1:{self.api.port}/v2/game") as websocket:
                await websocket.recv()
                await websocket.send(json.dumps({"type": "deploy.get_history"}))
                message = json.loads(await websocket.recv())
                self.assertEqual(message["type"], "deploy.updated")
                self.assertEqual(message["data"]["events"], [{"op": 0}])

        asyncio.run(scenario())

    def test_non_object_command_and_invalid_unsubscribe_return_errors(self):
        async def scenario():
            async with websockets.connect(
                    f"ws://127.0.0.1:{self.api.port}/v2/game") as websocket:
                await websocket.recv()
                await websocket.send("[]")
                first = json.loads(await websocket.recv())
                self.assertEqual(first["data"]["code"], "INVALID_COMMAND")
                await websocket.send(json.dumps({
                    "type": "unsubscribe", "topics": "battle",
                }))
                second = json.loads(await websocket.recv())
                self.assertEqual(second["data"]["code"], "INVALID_UNSUBSCRIBE")

        asyncio.run(scenario())

    def test_detail_requests_preserve_selected_scope_and_cap_all_sampling(self):
        from backend.app.services.websocket_api import _Client

        selected = _Client(websocket=object(), kind="game")
        selected.subscriptions["enemy_detail"] = {
            "scope": "selected", "ids": ["enemy-2"], "rateHz": 60.0,
        }
        all_units = _Client(websocket=object(), kind="game")
        all_units.subscriptions["character_detail"] = {
            "scope": "all", "rateHz": 60.0,
        }
        with self.api._lock:
            self.api._clients.update((selected, all_units))
        requests = self.api.detail_requests()
        self.assertEqual(requests["enemy_detail"]["ids"], {"enemy-2"})
        self.assertFalse(requests["enemy_detail"]["scopeAll"])
        self.assertEqual(requests["enemy_detail"]["rateHz"], 60.0)
        self.assertTrue(requests["character_detail"]["scopeAll"])
        self.assertEqual(requests["character_detail"]["rateHz"], 5.0)
        with self.api._lock:
            self.api._clients.difference_update((selected, all_units))

    def test_stop_timeout_keeps_running_thread_reference(self):
        class ThreadProbe:
            def __init__(self):
                self.join_calls = []

            def join(self, timeout=None):
                self.join_calls.append(timeout)

            def is_alive(self):
                return True

        self.api.stop()
        probe = ThreadProbe()
        self.api._thread = probe
        self.api._bound_port = 8765
        self.assertFalse(self.api.stop(timeout=0))
        self.assertIs(self.api._thread, probe)
        self.assertEqual(self.api.port, 8765)
        self.api._thread = None
        self.api._bound_port = 0

    def test_safe_redacts_address_suffixes_and_non_finite_numbers(self):
        from backend.app.services.websocket_api import _safe

        payload = _safe({
            "time_address": "0x12345678", "nativePointer": "0x87654321",
            "value": float("nan"),
        })
        self.assertNotIn("time_address", payload)
        self.assertNotIn("nativePointer", payload)
        self.assertIsNone(payload["value"])
