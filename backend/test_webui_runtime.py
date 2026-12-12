"""Real Qt/HTTP bridge tests; no game process or emulator is read.

Run --serve for browser QA against the actual window/controller with source
workers disabled. This is deliberately an unavailable-data test, not fake game
telemetry. Temporary preferences and output stay on the repository's D: volume.
"""
import concurrent.futures
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import ExitStack, contextmanager
import threading
from urllib.request import Request, urlopen
from urllib.error import HTTPError

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QSettings, QEvent, QTimer
from backend import desktop_app
from backend.app.services.webui_runtime import WebUiRuntime
from backend.app.services.websocket_api import WebSocketApi
from backend.app.version import VERSION_LABEL


class CaptureEngineCommandTests(unittest.TestCase):
    def test_enabling_an_engine_keeps_the_requested_capture_source(self):
        window = SimpleNamespace(_capture_source="pc", _set_engine_enabled=Mock())
        runtime = SimpleNamespace(window=window, adb_selection=SimpleNamespace(switching=False))
        request = {"engine": "garrison", "key": "enabled", "value": True}
        with self.assertRaisesRegex(ValueError, "采集来源已切换"):
            WebUiRuntime._command(runtime, "capture-engine", {**request, "source": "emulator"})
        window._set_engine_enabled.assert_not_called()
        self.assertEqual(WebUiRuntime._command(runtime, "capture-engine", {**request, "source": "pc"}),
                         {"accepted": True})
        window._set_engine_enabled.assert_called_once_with("garrison", True)


class SourceWatcherTests(unittest.TestCase):
    def test_failed_qt_wakeup_retries_the_same_revision_without_leaving_it_pending(self):
        runtime = SimpleNamespace(_presentation_revision=1, _module_pending=threading.Event(),
                                  _stream_stop=Mock(), sourceChanged=Mock())
        attempts = []
        backoffs = []
        def wake():
            attempts.append(1)
            if len(attempts) < 8:
                raise RuntimeError('queued receiver is unavailable')
        provider = Mock()
        provider.wait_local_update.return_value = (4, {})
        runtime.window = SimpleNamespace(_presentation=SimpleNamespace(web_active=True), _websocket_api=provider)
        runtime.sourceChanged.emit.side_effect = wake
        runtime._stream_stop.is_set.side_effect = lambda: len(attempts) >= 8
        runtime._stream_stop.wait.side_effect = backoffs.append
        with self.assertLogs(WebUiRuntime.__module__, level='WARNING') as logs:
            WebUiRuntime._watch_source(runtime, 'modules')
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].code, 'UI.CALLBACK_FAILED')
        self.assertTrue(all(args.args[1] == 0 for args in provider.wait_local_update.call_args_list))
        self.assertEqual(len(backoffs), 7)
        self.assertLessEqual(max(backoffs), 5)
        self.assertTrue(runtime._module_pending.is_set())


class WebUiRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.app.setQuitOnLastWindowClosed(False)
        scratch_root = Path(__file__).resolve().parents[1] / 'desktop/out/dev-scratch'
        candidate = Path(tempfile.gettempdir()).resolve()
        test_root = candidate if candidate.is_relative_to(scratch_root) else scratch_root
        test_root.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix="webui-test-", dir=test_root)
        self.stack = ExitStack()
        options = desktop_app.CustomOptions(Path(self.directory.name) / 'options.json')
        settings = QSettings(str(Path(self.directory.name) / "qt.ini"), QSettings.Format.IniFormat)
        self.stack.enter_context(patch.dict(os.environ, {'BREEZE_DATA_ROOT': str(Path(self.directory.name) / 'data')}))
        logger = desktop_app.DiagnosticLogManager(Path(self.directory.name) / 'logs')
        self.stack.callback(logger.close)
        self.window = desktop_app.BackendRuntime(options=options, settings=settings,
            diagnostic_logger=logger, start_services=False)
        self.stack.callback(self.window._departure_history.close)
        self.stack.callback(self.window._manual_addressing.close)
        self.stack.callback(lambda: self.window._emulator_pool.shutdown(wait=False, cancel_futures=True))
        self.window._websocket_api = WebSocketApi(False, "test", policy_provider=self.window._field_policy.snapshot)
        self.window._websocket_api.publish_timer({"connected": False, "configured": False, "message": "QA: source workers disabled"})
        self.runtime = WebUiRuntime(self.window, port=0)
        self.url = self.runtime.start()

    def tearDown(self):
        self.runtime.stop()
        for timer in self.window.findChildren(QTimer):
            timer.stop()
        self.window.deleteLater()
        # processEvents() alone does not deliver DeferredDelete outside exec().
        # Dispose the QObject-owned HTTP bridge before restoring test patches.
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.stack.close()
        self.directory.cleanup()

    def request(self, path, data=None):
        request = Request(self.url + path, data=json.dumps(data).encode() if data is not None else None,
                          headers={"Content-Type": "application/json"} if data is not None else {})
        def read_response():
            with urlopen(request, timeout=6) as response:
                return json.load(response)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(read_response)
            deadline = time.monotonic() + 7
            while not future.done() and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.005)
            return future.result(timeout=1)

    def test_exploration_reaches_local_http_and_survives_battle_session_change(self):
        api = self.window._websocket_api
        snapshot = {'topicId': 'rogue_6', 'runId': 'run', 'resources': {'gold': 0},
                    'selectedNode': None, 'items': [], 'tickets': []}
        api.publish_pc_roguelike(snapshot, '')
        snapshot['resources']['gold'] = 100
        api.begin_session()
        self.runtime.refresh()
        current = self.request('api/state')['roguelike']
        self.assertEqual(current['runId'], 'run')
        self.assertEqual(current['resources'], {'gold': 0})
        self.assertIsNone(current['selectedNode'])
        self.assertEqual(current['tickets'], [])
        self.assertEqual(current['meta']['collectionState'], 'current')

        api.publish_pc_roguelike({}, 'source_stopped')
        self.runtime.refresh()
        expired = self.request('api/state')['roguelike']
        self.assertEqual(expired['meta']['collectionState'], 'unavailable')
        self.assertEqual(expired['meta']['code'], 'CAPTURE.SOURCE_STOPPED')
        self.assertNotIn('runId', expired)

    def test_operations_history_reaches_local_http_without_game_ws(self):
        from core.emulator.enemy_health.frame_metrics import CaptureRate

        history = self.window._operations_history
        self.assertFalse(any(self.request('api/operations/metrics')['series'].values()))
        write = history.bind('general')
        rate = CaptureRate()
        base = time.perf_counter() - 11
        for start, end, frame, paused in [(0, 3, 100, False), (3, 4, 100, False),
                                          (4, 5, 101, False), (5, 6, 105, False),
                                          (6, 8, 105, True), (8, 11, 105, False)]:
            rate.observe_round('battle', started=base + start, finished=base + end, frame=frame,
                               consistent=True, usable=True, paused=paused, on_report=write)
        rate.interrupt(write)
        self.runtime.refresh()
        state = self.request('api/state')['service']
        history = self.request('api/operations/metrics')
        self.assertEqual(state['operationsSessionId'], history['sessionId'])
        self.assertEqual(state['operationsRevision'], history['revision'])
        points = history['series']['general']
        rates = [p['effectiveHz'] for p in points if p.get('seconds', 0) > 0]
        self.assertEqual(rates, [0.33, 0.67, None, 0.0])
        self.assertEqual(points[-1]['mode'], 'gap')
        with self.window._diagnostic_logger.log_path.open(encoding='utf-8') as log:
            windows = [record['ctx'] for line in log if (record := json.loads(line))['evt'] == 'operations.window']
        self.assertEqual([(row['source'], row['count'], row['rate']) for row in windows],
                         [('general', 1, 0.33), ('general', 0, 0)])

    def test_health_uses_current_capture_and_keeps_past_warnings_as_history(self):
        raw = {'measuredAt': time.perf_counter(), 'rounds': 25, 'sampleHz': 8.3}
        self.window._general_enabled = True
        self.window._webui_runtime_snapshot = {'capture_metrics': raw}
        self.window._diagnostic_logger.emit('warn', 'test.past', code='UI.REQUEST_REJECTED')
        self.runtime.refresh()
        result = self.request("api/health")
        self.assertEqual(result['capture'], 'ok')
        self.assertEqual(result['subsystems']['general']['metrics']['rounds'], 25)
        self.assertTrue(any(row['code'] == 'UI.REQUEST_REJECTED' for row in result['errors']))
        raw['measuredAt'] -= 60
        self.runtime.refresh()
        self.assertIsNone(self.request("api/health")['subsystems']['general']['metrics'])

    def test_health_distinguishes_waiting_for_a_match_from_missing_root(self):
        self.window._garrison_enabled = True
        for reason, code, status in [('scene_unbound', 'CAPTURE.NOT_IN_MATCH', 'ok'),
                                     ('root_missing', 'ADB.ROOT_MISSING', 'degraded')]:
            snapshot = {'meta': {'collectionState': 'unavailable', 'reason': reason, 'code': code}}
            with patch.object(self.window._garrison, 'snapshot', return_value=snapshot):
                health = self.runtime.health()
                self.assertEqual(health['status'], status)
                self.assertEqual(health['subsystems']['garrison']['code'], code)

    def test_client_mode_switch_logs_and_notifies_once_per_transition(self):
        window = self.window
        window._general_enabled = False
        for source in ('pc', 'pc', 'emulator', 'emulator'):
            self.assertEqual(self.adb_command('capture-source', source=source)['source'], source)
        state = self.request('api/state')
        events = [item for item in state['notifications']['items'] if item.get('key') == 'capture-source']
        self.assertEqual([item['text'] for item in events], ['已切换至PC端', '已切换至模拟器'])
        self.assertEqual([item['modes'] for item in events], [['global'], ['global']])
        self.assertTrue(all(item['semantic'] == 'success' for item in events))
        records = [row['record'] for row in window._diagnostic_logger.snapshot()['items']]
        switches = [row['ctx'] for row in records if row['evt'] == 'capture.source_changed']
        self.assertEqual([(row['previousSource'], row['source']) for row in switches], [('emulator', 'pc'), ('pc', 'emulator')])
        self.assertLess(switches[0]['sourceEpoch'], switches[1]['sourceEpoch'])

    def test_pc_capture_expires_only_failed_scopes_and_recovers_on_same_paused_frame(self):
        from backend.app.runtime.pc_capture import PcCaptureResult
        from core.pc.pc_battle import PcBattleSample

        window = self.window
        window._general_enabled = False
        self.adb_command('capture-source', source='pc')
        api, capture = window._websocket_api, window._pc_capture
        revision = capture._revision
        level = 'level_test'
        sample = PcBattleSample((100, 200, level), level, 84, 2.8, 2.79, 2, 1)
        process = (123, 4.5, 1)
        good = PcCaptureResult('current', 'PC 战局采集中', sample, process, {'enemies': {'value': []}})
        rejected = PcCaptureResult('frame_inconsistent', 'PC 采样未通过帧一致性校验')
        now = 10.
        reading = good
        clock = SimpleNamespace(monotonic=lambda: now, perf_counter=time.perf_counter)

        def state(topic):
            return api.accepted_sources((topic,)).get(topic, {})

        with patch(f'{window._poll_pc.__module__}.time', clock), \
                patch.object(capture, 'poll', side_effect=lambda *_, **_options: (revision, reading)), \
                patch.object(capture, 'poll_clock', side_effect=lambda _: (revision, process, sample, {})), \
                patch.object(capture, 'is_clock_current', return_value=True):
            window._poll_pc()
            self.assertTrue(state('battle')['connected'])
            self.assertEqual(state('enemies')['meta']['sourceFrame'], 84)

            now = 10.5
            reading = rejected
            window._poll_pc()
            self.assertTrue(state('battle')['connected'])
            self.assertEqual(state('enemies')['meta']['collectionState'], 'current')

            now = 11.2
            window._poll_pc_clock()
            window._poll_pc()
            self.assertTrue(state('battle')['connected'])
            self.assertEqual(state('enemies')['meta']['collectionState'], 'unavailable')
            self.assertEqual(state('enemies')['meta']['latestKnownFrame'], 84)
            self.assertEqual(state('enemies')['meta']['code'], 'CAPTURE.FRAME_INCONSISTENT')
            self.assertEqual(self.runtime.health()['status'], 'degraded')

            now = 12.4
            for _ in range(10):
                window._poll_pc()
            self.assertFalse(state('battle')['connected'])
            self.assertEqual(state('battle')['meta']['latestKnownFrame'], 84)
            self.assertEqual(state('battle')['meta']['code'], 'CAPTURE.FRAME_INCONSISTENT')
            self.app.processEvents()
            notices = self.runtime.diagnostics.notifications()['items']
            self.assertFalse(any(item.get('key') == 'pc-capture' for item in notices))

            now = 12.5
            reading = good
            window._poll_pc()
            self.assertTrue(state('battle')['connected'])
            self.assertEqual(state('enemies')['meta']['sourceFrame'], 84)
            self.assertEqual(self.runtime.health()['status'], 'ok')

            reading = PcCaptureResult('read_failed', 'PC 读取失败，正在重试')
            window._poll_pc()
            self.app.processEvents()
            self.assertTrue(window._pc_notice_timer.isActive())
            window._refresh_pc_notice()
            window._refresh_pc_notice()
            reading = good
            window._poll_pc()
            self.app.processEvents()
            notices = [item for item in self.runtime.diagnostics.notifications()['items'] if item.get('key') == 'pc-capture']
            self.assertEqual([item['text'] for item in notices[-2:]], ['读取失败', '已恢复正常'])
            self.assertEqual([item['scope'] for item in notices[-2:]], ['overview', 'overview'])
            self.assertEqual(sum(item['text'] == '读取失败' for item in notices), 1)

            self.adb_command('capture-source', source='emulator')
            self.adb_command('capture-source', source='pc')
            window._poll_pc()
            self.assertNotIn('fixedFrame', state('battle') or {})

    def test_garrison_same_capture_state_is_logged_only_once(self):
        window = self.window
        with patch.object(window._garrison, "take_pending_snapshot",
                             return_value={'status': 'active', 'meta': {'collectionState': 'current'}}):
            for _ in range(4):
                window._on_garrison_snapshot_changed()
        events = [row for row in window._diagnostic_logger.snapshot()['items']
                  if row['record']['evt'] == 'garrison.state']
        self.assertEqual(len(events), 1)

    def test_engine_notice_uses_real_qt_timer_and_updates_web_journal_without_a_new_frame(self):
        window = self.window
        window._garrison_enabled = True
        snap = {'status': 'active', 'captureSessionId': 'match', 'round': 3, 'meta': {'collectionState': 'current'}}
        with patch.object(window._garrison, 'snapshot', return_value=snap), \
                patch.object(window._garrison.protocol, 'lifecycle_status', return_value=('connected', None)):
            window._refresh_garrison_notice()
            self.assertTrue(window._garrison_notice_timer.isActive())
            end = time.monotonic() + 2
            while not any(item.key == 'garrison-engine' for item in window._toast.items) and time.monotonic() < end:
                self.app.processEvents()
                time.sleep(.005)
            self.assertFalse(window._garrison_notice_timer.isActive())
        self.runtime.refresh()
        items = self.request('api/state')['notifications']['items']
        match = [row for row in items if row.get('key') == 'garrison-engine']
        self.assertEqual(len(match), 1)
        self.assertEqual((match[0]['title'], match[0]['text']), ('已连通本局', '正在采集第 3 回合数据。'))
        self.assertEqual(match[0]['modes'], ['garrison'])
        item = next(item for item in window._toast.items if item.key == 'garrison-engine')
        self.assertEqual((item.title, item.text), (match[0]['title'], match[0]['text']))

    def test_actionable_root_and_other_severe_errors_have_one_owner(self):
        window = self.window
        window._garrison_enabled = window._webui_only = True
        def observe(code):
            window._refresh_garrison_notice({'status': 'unavailable',
                'meta': {'code': code, 'collectionState': 'unavailable', 'reason': 'read_failed'}})
        with patch.object(window._enemy_reader.mc, 'adb_serial', 'test-device'):
            observe('ADB.ROOT_MISSING')
        observe('ENGINE.ARCH_UNSUPPORTED')
        observe('ENGINE.ARCH_UNSUPPORTED')
        window._refresh_garrison_notice({'status': 'active', 'captureSessionId': 'verified',
                                         'meta': {'collectionState': 'current'}})
        rows = self.runtime.diagnostics.notifications()['items']
        keyed = [row for row in rows if row.get('key') == 'garrison-engine']
        self.assertEqual([row['semantic'] for row in keyed], ['error', 'error', 'success'])
        self.assertEqual(keyed[0]['code'], 'ADB.ROOT_MISSING')
        self.assertEqual(keyed[1]['code'], 'ENGINE.ARCH_UNSUPPORTED')
        self.assertIn('架构', keyed[1]['text'])

    def test_persistent_protocol_crash_has_priority_over_delayed_connection(self):
        window = self.window
        window._garrison_enabled = True
        current = {'status': 'active', 'captureSessionId': 'a', 'meta': {'collectionState': 'current'}}
        with patch.object(window._garrison.protocol, 'lifecycle_status', return_value=('worker_failed', None)), \
                patch('app.runtime.engine.time.monotonic', side_effect=[4., 5.2, 100.]):
            for _ in range(3):
                window._refresh_garrison_notice(current)
        keyed = [row for row in self.runtime.diagnostics.notifications()['items'] if row.get('key')]
        self.assertEqual([(row['title'], row['semantic']) for row in keyed], [('卫戍协议', 'error')])
        self.assertFalse(window._garrison_notice_timer.isActive())
        with patch.object(window._garrison.protocol, 'lifecycle_status', return_value=('capturing', 'a')):
            window._refresh_garrison_notice(current)
        self.assertEqual(window._toast.items[-1].semantic, 'success')
        with patch.object(window._garrison.protocol, 'lifecycle_status', return_value=('worker_failed', None)):
            window._refresh_garrison_notice(current)
            window._refresh_garrison_notice(current)
        keyed = [row for row in self.runtime.diagnostics.notifications()['items'] if row.get('key')]
        self.assertEqual([row['semantic'] for row in keyed], ['error', 'success', 'error'])

    def test_emulator_wait_runs_off_qt_thread_and_stop_discards_pending_result(self):
        window = self.window
        started, release = threading.Event(), threading.Event()
        callers = []

        def delayed(*args, **kwargs):
            callers.append(threading.get_ident())
            started.set()
            release.wait(0.5)
            return "preview-device"

        window._emulator_watch.observe_failure("device offline")
        with patch("core.emulator.enemy_health.memcore.probe_default_emulators", side_effect=delayed), \
                patch.object(window, "_on_enemy_scan") as scan:
            window._start_emulator_wait()
            try:
                window._poll_emulator()
                self.assertTrue(started.wait(2))
                self.assertNotEqual(callers, [threading.get_ident()])
                window._poll_emulator()
                self.assertEqual(len(callers), 1)
                window._stop_enemy_poll()
                release.set()
                self.app.processEvents()
                scan.assert_not_called()
                self.assertFalse(window._emulator_timer.isActive())
            finally:
                release.set()
                window._stop_emulator_wait()

    def test_real_window_registry_and_unavailable_clock(self):
        policy = self.request("api/policy")
        self.assertGreater(len(policy["registry"]), 150)
        self.assertIn("enemy.hp", policy["fields"])
        state = self.request("api/state")
        self.assertFalse(state["clock"]["connected"])
        self.assertIsNone(state["clock"].get("gameTime"))

    def test_sse_clock_updates_without_qt_processing_or_external_ws(self):
        # ROOT CAUSE: /api/state polling waited for Qt's 100ms refresh plus the
        # complete entity response. A paused Qt loop must not delay this channel.
        with urlopen(self.url + 'api/stream/clock', timeout=2) as response:
            def read_packet():
                while line := response.readline():
                    if line.startswith(b'data: '):
                        return json.loads(line[6:])
                self.fail('SSE closed without a snapshot')
            self.assertEqual(response.headers['Content-Type'], 'text/event-stream; charset=utf-8')
            first = read_packet()
            self.assertFalse(first['data']['connected'])
            self.window._websocket_api.publish_timer({'connected': True, 'game_time': 2, 'frame_count': 60})
            packet = read_packet()
            self.assertGreater(packet['sequence'], first['sequence'])
            self.assertEqual(packet['data']['fixedFrame'], 60)
            self.assertEqual(packet['data']['gameTime'], 2)
            self.assertFalse(self.window._websocket_api.status_snapshot()['enabled'])

    def test_rng_update_cannot_reformat_an_unpublished_enemy_value(self):
        from core.emulator.enemy_health.enemy_reader import EnemyInfo
        enemy = EnemyInfo(0x1000)
        enemy.hp, enemy.max_hp = 123, 500
        enemy.field_states['enemy.hp'] = {'collectionState': 'current'}
        snapshot = {'ok': True, 'fixed_frame': 100, 'enemies': [enemy], 'characters': []}
        self.window._webui_runtime_snapshot = snapshot
        self.window._websocket_api.publish_runtime(snapshot)
        self.runtime.refresh()
        # Another producer must not reinterpret mutable scanner objects as a
        # new accepted enemy batch. Only a new enemies revision permits this.
        enemy.hp = 99
        self.window._websocket_api.publish_rng({})
        self.runtime.refresh()
        self.assertEqual(self.runtime.state()['enemies']['items'][0]['columns']['hp'], '123.00/500.00')

    def test_webui_hp_and_sp_columns_keep_successful_values_and_zero(self):
        from core.emulator.enemy_health.enemy_reader import EnemyInfo
        from core.emulator.character_status.character_reader import CharacterInfo
        enemy = EnemyInfo(0x1000)
        enemy.hp, enemy.max_hp = 123.25, 500.0
        character = CharacterInfo(addr=0x2000, hp=1631.0, max_hp=1631.0, sp=0.0, max_sp=15)
        enemy.field_states['enemy.hp'] = {'collectionState': 'current'}
        character.field_states = {'character.hp': {'collectionState': 'current'},
                                  'character.sp': {'collectionState': 'current'}}
        snapshot = {'ok': True, 'character_ok': True, 'frame_consistent': True,
                    'fixed_frame': 100, 'enemies': [enemy], 'characters': [character]}
        self.window._webui_runtime_snapshot = snapshot
        self.window._websocket_api.publish_runtime(snapshot)
        self.runtime.refresh()
        state = self.request('api/state')
        self.assertEqual(state['enemies']['items'][0]['columns']['hp'], '123.25/500.00')
        self.assertEqual(state['characters']['items'][0]['columns']['hp'], '1631.00/1631.00')
        self.assertEqual(state['characters']['items'][0]['columns']['sp'], '0.00/15.00')
        self.assertEqual(state["clock"]["fieldStates"]["battle.gameTime"]["collectionState"], "unavailable")
        self.assertIn("/v2/game", state["service"]["ws"]["gameUrl"])

    def test_policy_command_executes_on_qt_thread_and_persists(self):
        policy = self.request("api/policy")
        result = self.request("api/policy", {"generation": policy["generation"], "fields": {"enemy.name": {"publish": False}}})
        self.assertFalse(result["fields"]["enemy.name"]["publish"])
        self.assertFalse(self.window._field_policy.snapshot().enabled("enemy.name", "publish"))
        self.assertTrue((Path(self.directory.name) / "options.json").is_file())

    def test_precision_and_detail_close_are_real_commands(self):
        result = self.request("api/command", {"action": "precision", "params": {"kind": "enemy", "places": 4}})
        self.assertTrue(result["accepted"])
        self.assertEqual(self.window._enemy_dec["default"], 4)
        result = self.request("api/command", {"action": "detail", "params": {"kind": "enemy", "id": None}})
        self.assertTrue(result["accepted"])

    def test_manual_auto_address_runs_once_without_enabling_persistent_setting(self):
        self.window._custom_options.set('auto_addressing', 'enabled', False)
        # ROOT CAUSE: the existing auto-address checkbox is a persistent retry
        # mode. A one-shot toolbar action must start the same guest locator
        # without silently changing that mode or spawning duplicate workers.
        with patch('app.runtime.addressing.GuestAddressWorker') as worker_class, \
             patch.object(self.window, '_connect_scan_worker'):
            result = self.request('api/command', {'action': 'auto-address-once', 'params': {}})
            self.assertTrue(result['accepted'])
            self.assertTrue(self.window._guest_addressing_active)
            self.assertFalse(self.window._auto_addressing_enabled)
            self.assertFalse(self.window._custom_options.get('auto_addressing', 'enabled'))
            worker_class.return_value.start.assert_called_once_with()
            with self.assertRaises(HTTPError) as failure:
                self.request('api/command', {'action': 'auto-address-once', 'params': {}})
            self.assertEqual(failure.exception.code, 400)
            failure.exception.close()
        self.window._guest_worker = None
        self.window._guest_addressing_active = False

    def test_guest_success_requires_a_current_published_pair_and_accepts_paused_zero(self):
        clock = Mock()
        clock.last_read_reason = 'scene_pending'
        clock.verification_status.return_value = 'no_active_battle'
        clock.read_battle_clock.return_value = None
        gen = self.window._guest_addressing_gen
        with patch.object(self.window._toast, 'show') as notice:
            self.window._on_guest_addressed(gen, True, '', clock, once=True)
            self.assertEqual(notice.call_args.kwargs['semantic'], 'info')
            self.window._provider.set_capture_policy(self.window._field_policy.snapshot())
            self.assertFalse(self.window._provider.refresh_sample()['ok'])
            api = self.window._websocket_api
            api.publish_timer(self.window._provider.get_game_data())
            self.window._confirm_guest_clock(gen, clock, api.session_id)
            self.assertNotEqual(notice.call_args.kwargs['semantic'], 'success')
            for reason in ('no_active_battle', 'awaiting_clock_publication', 'short_read'):
                with self.subTest(reason=reason), self.assertLogs('app.runtime.addressing', level='INFO') as events:
                    clock.verification_status.return_value = reason
                    self.window._guest_verification_timeout(gen, clock)
                    expected = 'CAPTURE.READ_FAILED' if reason == 'short_read' else 'CAPTURE.SCENE_PENDING'
                    self.assertEqual(events.records[-1].code, expected)
                    self.assertEqual(notice.call_args.kwargs['code'], expected)
                    self.assertEqual(notice.call_args.kwargs['semantic'], 'warn' if reason == 'short_read' else 'info')
            disconnected = {'meta': {'sessionId': api.session_id}, 'connected': False,
                            'gameTime': 0., 'fixedFrame': 0}
            with patch.object(api, 'wait_local_update', return_value=(1, disconnected)):
                self.window._confirm_guest_clock(gen, clock, api.session_id)
            self.assertEqual(self.window._guest_verifying_gen, gen)
            clock.read_battle_clock.return_value = (0, 0.0)
            self.window._confirm_guest_clock(gen, clock, 'stale-session')
            self.window._confirm_guest_clock(gen, object(), api.session_id)
            self.window._confirm_guest_clock(gen - 1, clock, api.session_id)
            self.assertNotEqual(notice.call_args.kwargs['semantic'], 'success')
            # Exercise the actual memory-worker -> accepted local clock -> queued
            # Qt confirmation. The API check must work with the external WS off.
            stop = Mock()
            stop.is_set.side_effect = (False, True)
            with patch.object(self.window, '_stop_event', stop):
                worker = threading.Thread(target=self.window._memory_worker)
                worker.start()
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive())
            public = self.request('api/state')['clock']
            self.assertEqual((public['gameTime'], public['fixedFrame']), (0.0, 0))
            self.assertEqual(notice.call_args.kwargs['semantic'], 'success')
            self.window._confirm_guest_clock(gen, clock, api.session_id)
            self.assertEqual(sum(c.kwargs['semantic'] == 'success' for c in notice.call_args_list), 1)

    def test_guest_clock_diagnostics_follow_reason_across_message_changes(self):
        clock = Mock()
        clock.read_battle_clock.return_value = None
        clock.last_error = '诊断说明已经更新'
        provider = self.window._provider
        provider.configure_guest(clock)
        provider.set_capture_policy(self.window._field_policy.snapshot())
        clock.last_read_reason = 'scene_pending'
        with self.assertNoLogs('app.services.timer_provider', level='WARNING'):
            self.assertFalse(provider.refresh_sample()['ok'])
        clock.last_read_reason = 'short_read'
        with self.assertLogs('app.services.timer_provider', level='WARNING') as events:
            self.assertFalse(provider.refresh_sample()['ok'])
            self.assertFalse(provider.refresh_sample()['ok'])
        self.assertEqual([(entry.evt, entry.code) for entry in events.records],
                         [('runtime.clock.read', 'CAPTURE.READ_FAILED')])

    def test_manual_auto_address_failure_preserves_existing_auto_mode(self):
        # A failed manual retry must not turn off the user's persistent mode
        # or discard a clock already adopted by an earlier successful scan.
        self.window._auto_addressing_enabled = True
        self.window._custom_options.set('auto_addressing', 'enabled', True)
        old_clock = object()
        self.window._guest_clock = old_clock
        self.window._on_guest_addressed(self.window._guest_addressing_gen, False,
                                        '测试失败', None, once=True)
        self.runtime.refresh()
        notification = self.request('api/state')['notifications']['items'][-1]
        self.assertEqual((notification['text'], notification['code']), ('自动寻址失败', 'CAPTURE.SOURCE_UNAVAILABLE'))
        self.assertTrue(self.window._auto_addressing_enabled)
        self.assertTrue(self.window._custom_options.get('auto_addressing', 'enabled'))
        self.assertIs(self.window._guest_clock, old_clock)
        self.window._guest_clock = None

    def test_failed_automatic_addressing_preserves_startup_preference(self):
        stale_clock = Mock()
        self.window._guest_addressing_active = True
        self.window._on_guest_addressed(self.window._guest_addressing_gen - 1, True, '', stale_clock)
        stale_clock.close.assert_called_once()
        self.assertTrue(self.window._guest_addressing_active)
        self.window._on_guest_addressed(self.window._guest_addressing_gen, False, '未连接', None)
        self.assertTrue(self.window._custom_options.get('auto_addressing', 'enabled'))
        with patch('app.runtime.addressing.GuestAddressWorker') as worker, \
             patch.object(self.window, '_connect_scan_worker'):
            self.window._start_auto_addressing_if_checked()
            worker.return_value.start.assert_called_once_with()
        self.window._guest_worker = None

    def test_character_overview_merges_retired_history_and_obeys_policy(self):
        # ROOT CAUSE: the WebUI overview was raw JSON and omitted the desktop
        # reader's retired-operator history. Reuse its peak merge, not a sum of
        # duplicated instances; collection/display remain independently gated.
        from core.emulator.character_status.character_reader import CharacterInfo
        self.window._field_policy.commit({'character.healing_total': {'display': True}})
        live = CharacterInfo(addr=10, cid='char_a', name='甲', damage_total=100, healing_total=5)
        live.field_states = {f'character.{key}': {'collectionState': 'current'}
                             for key in ('damage_total', 'healing_total')}
        history = CharacterInfo(addr=0, cid='char_a', name='甲', damage_total=90, healing_total=7)
        retired = CharacterInfo(addr=0, cid='char_b', name='乙', damage_total=20, healing_total=0)
        for item in (history, retired):
            item.field_states = {f'character.{key}': {'collectionState': 'historical'}
                                 for key in ('damage_total', 'healing_total')}
        token = CharacterInfo(addr=11, cid='token_a', name='召唤物', is_token=True, damage_total=999)
        self.window._character_stats_history = [history, retired]
        self.window._webui_runtime_snapshot = {'characters': [live, token]}
        self.window._websocket_api.publish_runtime({'ok': True, 'character_ok': True,
            'frame_consistent': True, 'fixed_frame': 100, 'characters': [live, token]})
        self.runtime.refresh()
        overview = self.request('api/state')['characterOverview']
        self.assertTrue(overview['available'])
        self.assertEqual(len(overview['rows']), 2)
        self.assertEqual(overview['rows'][0]['damage'], 100)
        self.assertEqual(overview['rows'][0]['healing'], 7)
        self.assertEqual(overview['rows'][1]['damage'], 20)
        self.window._field_policy.commit({'character.healing_total': {'display': False}})
        # Supply a fresh-generation envelope after policy invalidation.
        self.window._webui_runtime_snapshot = {'characters': [live, token]}
        self.window._websocket_api.publish_runtime({'ok': True, 'character_ok': True,
            'policy_generation': self.window._field_policy.snapshot().generation,
            'frame_consistent': True, 'fixed_frame': 101, 'characters': [live, token]})
        self.runtime.refresh()
        overview = self.request('api/state')['characterOverview']
        self.assertFalse(overview['healingAvailable'])
        self.assertIsNone(overview['rows'][0]['healing'])

    def test_character_overview_does_not_revive_unverified_retired_metric(self):
        from core.emulator.character_status.character_reader import CharacterInfo
        self.window._field_policy.commit({'character.healing_total': {'display': True}})
        retired = CharacterInfo(addr=0, cid='char_b', name='乙', damage_total=20, healing_total=7)
        retired.field_states = {
            'character.damage_total': {'collectionState': 'unavailable'},
            'character.healing_total': {'collectionState': 'historical'}}
        self.window._character_stats_history = [retired]
        self.window._webui_runtime_snapshot = {'characters': []}
        self.window._websocket_api.publish_runtime({'ok': True, 'character_ok': True,
            'frame_consistent': True, 'fixed_frame': 100, 'characters': []})
        self.runtime.refresh()
        overview = self.request('api/state')['characterOverview']
        self.assertTrue(overview['available'])
        self.assertEqual(overview['rows'][0]['name'], '乙')
        self.assertIsNone(overview['rows'][0]['damage'])
        self.assertEqual(overview['rows'][0]['healing'], 7)

    def test_character_overview_cannot_revive_values_after_stop(self):
        self.window._websocket_api.invalidate_domains(('characters',), 'source_stopped')
        self.runtime.refresh()
        overview = self.request('api/state')['characterOverview']
        self.assertFalse(overview['available'])
        self.assertEqual(overview['rows'], [])

    def test_character_overview_missing_read_evidence_is_not_zero_or_stale_value(self):
        from core.emulator.character_status.character_reader import CharacterInfo
        missing = CharacterInfo(addr=10, cid='char_a', name='甲', damage_total=123)
        failed = CharacterInfo(addr=11, cid='char_b', name='乙', damage_total=456,
            field_states={'character.damage_total': {'collectionState': 'unavailable'}})
        self.window._webui_runtime_snapshot = {'characters': [missing, failed]}
        self.window._websocket_api.publish_runtime({'ok': True, 'character_ok': True,
            'frame_consistent': True, 'fixed_frame': 100, 'characters': [missing, failed]})
        self.runtime.refresh()
        overview = self.request('api/state')['characterOverview']
        self.assertEqual(len(overview['rows']), 2)
        self.assertIsNone(overview['rows'][0]['damage'])
        self.assertIsNone(overview['rows'][1]['damage'])

    def test_character_overview_name_and_global_total_follow_local_display_policy(self):
        from core.emulator.character_status.character_reader import CharacterInfo
        self.window._field_policy.commit({'character.name': {'display': False}})
        live = CharacterInfo(addr=10, cid='char_a', name='甲', damage_total=123,
            field_states={'character.damage_total': {'collectionState': 'current'}})
        summary = CharacterInfo(addr=0, is_global_damage_summary=True, global_total_damage=321,
            field_states={'character.global_total_damage': {'collectionState': 'current'}})
        snapshot = {'ok': True, 'character_ok': True, 'frame_consistent': True,
            'fixed_frame': 100, 'characters': [live], 'global_damage_summary': summary}
        self.window._webui_runtime_snapshot = snapshot
        self.window._websocket_api.publish_runtime(snapshot)
        self.runtime.refresh()
        overview = self.request('api/state')['characterOverview']
        self.assertEqual(overview['rows'][0]['name'], '干员 1')
        self.assertEqual(overview['rows'][0]['damage'], 123)
        self.assertEqual(overview['globalTotal'], 321)
        self.window._field_policy.commit({'character.global_total_damage': {'display': False}})
        self.window._websocket_api.publish_runtime(snapshot)
        self.runtime.refresh()
        self.assertIsNone(self.request('api/state')['characterOverview']['globalTotal'])

    def test_damage_quick_switch_uses_existing_collection_policy_and_real_checkbox(self):
        policy = self.request('api/policy')
        self.assertFalse(self.window._field_policy.snapshot().enabled('character.unattributed_damage'))
        result = self.request('api/policy', {'generation': policy['generation'],
            'fields': {'character.unattributed_damage': {'collect': True}}})
        self.assertTrue(result['fields']['character.unattributed_damage']['collect'])
        self.assertTrue(self.window._field_policy.snapshot().enabled('character.unattributed_damage'))
        result = self.request('api/policy', {'generation': result['generation'],
            'fields': {'character.unattributed_damage': {'collect': False},
                       'character.global_total_damage': {'collect': False}}})
        self.assertFalse(result['fields']['character.global_total_damage']['collect'])
        self.assertFalse(self.window._field_policy.snapshot().enabled('character.unattributed_damage'))

    def test_active_planned_enemy_attributes_reach_local_http(self):
        from core.emulator.enemy_health.enemy_reader import EnemyInfo, EnemyReader
        reader = EnemyReader(mc=SimpleNamespace())
        reader.set_capture_policy(self.window._field_policy.snapshot())
        enemy = EnemyInfo(0x2000)
        reader._copy_plan_metadata(enemy, {'roster_id': 1, 'spawn_order': 1}, 'active')
        enemy.eid, enemy.name = 'enemy_test', '测试敌人'
        enemy.hp, enemy.max_hp = 21000, 28000
        enemy.attributes = {0: 28000, 1: 500}
        reader._stamp_fields(enemy, 100)
        snapshot = {'ok': True, 'character_ok': True, 'frame_consistent': True,
                    'fixed_frame': 100, 'enemies': [enemy]}
        self.window._webui_runtime_snapshot = snapshot
        self.window._websocket_api.publish_runtime(snapshot)
        self.runtime.refresh()
        row = self.request('api/state')['enemies']['items'][0]
        self.assertEqual(row['hp'], 21000)
        self.assertEqual(row['maxHp'], 28000)
        self.assertEqual(row['attributes']['1'], 500)
        self.assertEqual(row['fieldStates']['enemy.hp']['collectionState'], 'current')
        self.assertEqual(row['columns']['attr_1'], '500.00')

    def test_global_total_column_reaches_http_without_unattributed_tracking(self):
        from core.emulator.character_status.character_reader import CharacterInfo
        live = CharacterInfo(addr=10, cid='char_a', name='甲', damage_total=123,
            global_total_damage=321, unattributed_tracking_enabled=False,
            field_states={f'character.{key}': {'collectionState': 'current'}
                          for key in ('damage_total', 'global_total_damage')})
        snapshot = {'ok': True, 'character_ok': True, 'frame_consistent': True,
                    'fixed_frame': 100, 'characters': [live]}
        self.window._webui_runtime_snapshot = snapshot
        self.window._websocket_api.publish_runtime(snapshot)
        self.runtime.refresh()
        row = self.request('api/state')['characters']['items'][0]
        self.assertEqual(row['globalDamageSummary'], 321)
        self.assertEqual(row['columns']['global_total_damage'], '321.00')
        self.assertFalse(self.window._field_policy.snapshot().enabled('character.unattributed_damage'))

    def test_one_toast_duration_update_preserves_other_levels(self):
        self.window._custom_options.set("toast", "duration_ms", {"info": 111, "warn": 12345, "error": 999})
        self.request("api/command", {"action": "setting", "params": {"section": "toast", "key": "duration_ms", "value": {"info": 222}}})
        durations = self.window._custom_options.get("toast")["duration_ms"]
        self.assertEqual(durations["info"], 222)
        self.assertEqual(durations["warn"], 12345)

    def test_builtin_docs_and_release_announcement_are_readable(self):
        self.assertIn("选择 ADB", self.request("api/docs/guide")["markdown"])
        doc = self.request("api/docs/api")["markdown"]
        self.assertIn("enemy.checkpoint_countdown", doc)
        self.assertIn("/v2/game", doc)
        announcement = self.request("api/docs/announcements")["markdown"]
        release_notes = Path(__file__).resolve().parents[1] / "docs" / f"RELEASE_NOTES_{VERSION_LABEL}.md"
        self.assertTrue(announcement.strip())
        self.assertEqual(announcement, release_notes.read_text(encoding="utf-8"))

    def test_queued_enemy_wake_cannot_restore_current_values_after_stop(self):
        # A Qt signal can already be queued when stop invalidates the source.
        # While the worker is still unwinding, its saved snapshot must not be
        # consumed again and replace the unavailable envelope with an old frame.
        api = self.window._websocket_api
        api.invalidate_domains(("enemies", "characters"), "source_stopped")
        with patch.object(self.window, "_on_enemy_snapshot") as consume:
            self.window._enemy_poll = SimpleNamespace(
                isInterruptionRequested=lambda: True,
                take_latest_snapshot=lambda: {"ok": True, "fixed_frame": 100})
            try:
                self.window._on_enemy_snapshot_ready({})
                consume.assert_not_called()
            finally:
                self.window._enemy_poll = None
        state = api.local_snapshot()
        self.assertEqual(state["enemies"]["meta"]["collectionState"], "unavailable")
        self.assertEqual(state["enemies"]["items"], [])

    def test_selected_detail_reaches_local_http_without_ws_clients(self):
        # UI-selected heavy data uses the worker's detail_enemy key, independent
        # from external detail subscription tasks. The WS service remains off.
        detail = SimpleNamespace(addr=123, eid="enemy_review", name="QA",
                                 buffs=[{"name": "QA buff"}], raw_attributes={1: 10},
                                 attributes={1: 10}, field_states={})
        self.window._websocket_api.publish_runtime({
            "ok": True, "character_ok": True, "frame_consistent": True,
            "enemies": [], "characters": [], "fixed_frame": 100,
            "detail_enemy": detail})
        self.runtime.refresh()
        state = self.request("api/state")
        self.assertFalse(state["service"]["ws"]["enabled"])
        self.assertEqual(state["enemy_detail"]["items"][0]["buffs"], [{"name": "QA buff"}])

    def test_adb_switch_during_scan_is_rejected_before_preferences_write(self):
        # Only file validation is simulated; the real HTTP/Qt bridge executes the
        # scan guard. No process, reader switch or preference file is touched.
        with patch("pathlib.Path.is_file", return_value=True), \
                patch.object(self.window, "_adb_scan_is_running", return_value=True), \
                patch("core.emulator.enemy_health.memcore.save_adb_config") as persist, \
                patch.object(self.window, "_activate_adb_path") as activate:
            with self.assertRaises(HTTPError) as failure:
                self.request("api/command", {"action": "adb", "params": {
                    "path": "D:/unused/adb.exe", "serial": "test-device"}})
            self.assertEqual(failure.exception.code, 400)
            failure.exception.close()
            persist.assert_not_called()
            activate.assert_not_called()

    def test_adb_detection_is_a_pollable_job_not_a_blocking_http_request(self):
        # ROOT CAUSE: the Web UI only edited two strings and had no equivalent
        # of the desktop emulator discovery/device picker. Slow process and ADB
        # calls must not run on the Qt thread or outlive a synchronous RPC.
        with patch("core.emulator.enemy_health.memcore.find_running_emulator_adbs", return_value=[]):
            result = self.request("api/command", {"action": "adb-detect", "params": {}})
            self.assertIn("id", result)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                job = self.request("api/command", {"action": "adb-job", "params": {"id": result["id"]}})
                if job["status"] != "running":
                    break
            self.assertEqual(job["status"], "error")
            self.assertIn("未", job["message"])

    def adb_command(self, action, **params):
        return self.request("api/command", {"action": action, "params": params})

    def test_webui_receives_backend_toasts_and_auto_refresh_progress(self):
        self.window._toast.show('自动刷新完成', semantic='success')
        self.runtime.refresh()
        state = self.request('api/state')
        self.assertEqual(state['notifications']['items'][-1]['text'], '自动刷新完成')
        self.assertIn('autoRefresh', state['service'])
        with patch.object(self.window, '_wait_guest_ready_then_refresh'):
            self.adb_command('setting', section='auto_detect_stage_change', key='enabled', value=True)
            self.assertTrue(self.window._auto_refresh_enabled)
            self.assertEqual(self.request('api/state')['service']['autoRefresh']['state'], 'waiting_source')

    def test_webui_log_read_has_cursor_and_export_preserves_all_lines(self):
        self.runtime.diagnostics.logger.log('下载验证行')
        result = self.adb_command('logs-read', after=0, limit=100)
        self.assertIn('sessionId', result)
        self.assertIsInstance(result['items'], list)
        result = self.adb_command('logs-export', format='text')
        job = self.wait_log_job(result)
        self.assertEqual(job['status'], 'done')
        self.assertIn('url', job['result'])
        with urlopen(self.runtime.server.url.rstrip('/') + job['result']['url']) as response:
            self.assertEqual(response.status, 200)
            self.assertIn('attachment', response.headers['Content-Disposition'])
            self.assertIn('下载验证行', response.read().decode('utf-8'))
        with self.assertRaises(HTTPError) as failure:
            urlopen(self.runtime.server.url + 'api/logs/download?id=../options.json')
        self.assertEqual(failure.exception.code, 404)
        failure.exception.close()

    def wait_log_job(self, job):
        deadline = time.monotonic() + 3
        while job['status'] == 'running' and time.monotonic() < deadline:
            job = self.adb_command('logs-job', id=job['id'])
        self.assertNotEqual(job['status'], 'running')
        return job

    def wait_adb_job(self, job, timeout=3):
        deadline = time.monotonic() + timeout
        while job['status'] in {'running', 'stopping'} and time.monotonic() < deadline:
            job = self.adb_command('adb-job', id=job['id'])
        self.assertNotIn(job['status'], {'running', 'stopping'}, job)
        return job

    @contextmanager
    def adb_io(self, rows=None):
        # Only external I/O and the reader-replacement boundary are mocked.
        # Tests still exercise the real HTTP, Qt queue and job lifecycle.
        with ExitStack() as stack:
            probe = stack.enter_context(patch('core.emulator.enemy_health.memcore.probe_adb_executable', return_value=(True, 'ADB version test')))
            query = stack.enter_context(patch('core.emulator.enemy_health.memcore.query_adb_devices', return_value=rows if rows is not None else [{'serial': 'device-a', 'state': 'device'}]))
            # Root probing is a read-only side query; unit tests never touch a
            # device, so it must be mocked like every other external call.
            stack.enter_context(patch('core.emulator.enemy_health.memcore.probe_adb_root', return_value=None))
            persist = stack.enter_context(patch('core.emulator.enemy_health.memcore.save_adb_config', return_value=True))
            activate = stack.enter_context(patch.object(self.window, '_activate_adb_path', return_value=True))
            yield SimpleNamespace(probe=probe, query=query, persist=persist, activate=activate)

    def test_adb_detect_and_device_refresh_do_not_switch_or_save(self):
        candidate = {'adb_path': 'D:/emulator/adb.exe', 'process_name': 'MuMu', 'process_path': 'D:/emulator/MuMu.exe'}
        with self.adb_io() as io, patch('core.emulator.enemy_health.memcore.find_running_emulator_adbs', return_value=[candidate]):
            job = self.wait_adb_job(self.adb_command('adb-detect', path='', serial=''))
            self.assertEqual(job['status'], 'done')
            self.assertEqual(job['result']['candidates'][0]['process_name'], 'MuMu')
            self.assertEqual(job['result']['serial'], 'device-a')
            self.assertEqual(job['result']['devices'][0]['state'], 'device')
            job = self.wait_adb_job(self.adb_command('adb-devices', path=candidate['adb_path'], serial='manual-address'))
            self.assertEqual(job['result']['serial'], 'manual-address')
            io.query.assert_called_with(os.path.normpath(candidate['adb_path']), connect_known=True, connect_serial='manual-address')
            io.activate.assert_not_called()
            io.persist.assert_not_called()

    def test_adb_invalid_version_never_queries_or_switches(self):
        with self.adb_io() as io:
            io.probe.return_value = (False, '执行 adb version 超时')
            job = self.wait_adb_job(self.adb_command('adb', path='D:/unused/adb.exe', serial='device-a'))
            self.assertEqual(job['status'], 'error')
            self.assertIn('超时', job['message'])
            io.query.assert_not_called()
            io.activate.assert_not_called()
            io.persist.assert_not_called()

    def test_adb_offline_unauthorized_empty_and_ambiguous_devices_rejected(self):
        for rows, serial in [([], ''), ([{'serial': 'a', 'state': 'offline'}], 'a'),
                             ([{'serial': 'a', 'state': 'unauthorized'}], 'a'),
                             ([{'serial': 'a', 'state': 'device'}, {'serial': 'b', 'state': 'device'}], ''),
                             ([{'serial': 'a', 'state': 'device'}], 'offline-target')]:
            with self.subTest(rows=rows, serial=serial), self.adb_io(rows) as io:
                job = self.wait_adb_job(self.adb_command('adb', path='D:/unused/adb.exe', serial=serial))
                self.assertEqual(job['status'], 'error')
                io.activate.assert_not_called()
                io.persist.assert_not_called()

    def test_adb_single_online_device_autofills_and_persists_after_switch(self):
        order = []
        with self.adb_io() as io:
            io.activate.side_effect = lambda *args: order.append(('activate', args)) or True
            io.persist.side_effect = lambda *args: order.append(('save', args)) or True
            job = self.wait_adb_job(self.adb_command('adb', path='D:/unused/adb.exe', serial=''))
            self.assertEqual(job['status'], 'done')
            self.assertTrue(job['result']['persisted'])
            self.assertEqual([item[0] for item in order], ['activate', 'save'])
            self.assertEqual(order[0][1][1], 'device-a')

    def test_adb_failed_activation_does_not_persist_and_save_failure_is_visible(self):
        with self.adb_io() as io:
            io.activate.return_value = False
            job = self.wait_adb_job(self.adb_command('adb', path='D:/unused/adb.exe', serial='device-a'))
            self.assertEqual(job['status'], 'error')
            io.persist.assert_not_called()
        with self.adb_io() as io:
            io.persist.return_value = False
            job = self.wait_adb_job(self.adb_command('adb', path='D:/unused/adb.exe', serial='device-a'))
            self.assertEqual(job['status'], 'done')
            self.assertFalse(job['result']['persisted'])
            self.assertIn('保存失败', job['message'])

    def test_adb_slow_query_keeps_http_clock_responsive_and_cancel_ignores_late_result(self):
        entered, release = threading.Event(), threading.Event()
        def slow_query(*args, **kwargs):
            entered.set()
            release.wait(3)
            return [{'serial': 'device-a', 'state': 'device'}]
        with self.adb_io() as io:
            io.query.side_effect = slow_query
            try:
                job = self.adb_command('adb', path='D:/unused/adb.exe', serial='device-a')
                self.assertTrue(entered.wait(1))
                self.assertIn('clock', self.request('api/state'))
                cancelled = self.adb_command('adb-cancel', id=job['id'])
                self.assertEqual(cancelled['status'], 'cancelled')
                with self.assertRaises(HTTPError) as failure:
                    self.adb_command('adb-devices', path='D:/unused/adb.exe', serial='')
                self.assertEqual(failure.exception.code, 400)
                failure.exception.close()
            finally:
                release.set()
                self.runtime.adb_selection._thread.join(1)
                self.app.processEvents()
            io.activate.assert_not_called()
            io.persist.assert_not_called()
            self.assertEqual(self.adb_command('adb-job', id=job['id'])['status'], 'cancelled')

    def test_adb_source_change_during_validation_rejects_old_result(self):
        release = threading.Event()
        with self.adb_io() as io:
            def changed_query(*args, **kwargs):
                # The device changed on the owner while an I/O result was in
                # flight. Only the result is simulated; epoch validation is real.
                release.wait(3)
                return [{'serial': 'device-a', 'state': 'device'}]
            io.query.side_effect = changed_query
            try:
                job = self.adb_command('adb', path='D:/unused/adb.exe', serial='device-a')
                self.window._source_epoch += 1
            finally:
                release.set()
            job = self.wait_adb_job(job)
            self.assertEqual(job['status'], 'error')
            io.activate.assert_not_called()
            io.persist.assert_not_called()

    def test_adb_waits_for_old_monitors_and_restores_auto_refresh(self):
        self.window._auto_refresh_enabled = True
        with self.adb_io() as io, patch.object(self.window, '_stop_enemy_poll', side_effect=[False, True]):
            job = self.wait_adb_job(self.adb_command('adb', path='D:/unused/adb.exe', serial='device-a'))
            self.assertEqual(job['status'], 'done')
            self.assertTrue(self.window._auto_refresh_enabled)
            io.activate.assert_called_once()

    def test_adb_cancel_while_stopping_restores_preference_but_never_switches(self):
        self.window._auto_refresh_enabled = True
        with (self.adb_io() as io, patch.object(self.window, '_stop_enemy_poll', return_value=False),
              patch.object(self.window, '_enemy_poll', object())):
            job = self.adb_command('adb', path='D:/unused/adb.exe', serial='device-a')
            deadline = time.monotonic() + 3
            while job['status'] == 'running' and time.monotonic() < deadline:
                job = self.adb_command('adb-job', id=job['id'])
            self.assertEqual(job['status'], 'stopping')
            self.assertFalse(self.window._auto_refresh_enabled)
            with self.assertRaises(HTTPError) as failure:
                self.adb_command('enemy-scan')
            failure.exception.close()
            self.assertEqual(self.adb_command('adb-cancel', id=job['id'])['status'], 'cancelled')
            self.assertTrue(self.window._auto_refresh_enabled)
            io.activate.assert_not_called()
            io.persist.assert_not_called()

    def test_adb_shutdown_while_validation_is_pending_never_applies(self):
        release = threading.Event()
        with self.adb_io() as io:
            def query(*args, **kwargs):
                release.wait(3)
                return [{'serial': 'device-a', 'state': 'device'}]
            io.query.side_effect = query
            try:
                job = self.adb_command('adb', path='D:/unused/adb.exe', serial='device-a')
                self.window._closing = True
            finally:
                release.set()
            job = self.wait_adb_job(job)
            self.assertEqual(job['status'], 'cancelled')
            io.activate.assert_not_called()
            io.persist.assert_not_called()

    def test_command_acknowledged_before_state_publication(self):
        future = concurrent.futures.Future()
        request = dict(action='frontend', params={}, deadline=time.monotonic() + 4,
                       future=future)
        state_during_refresh = []
        with patch.object(self.runtime, '_command', return_value={'accepted': True}), patch.object(
                self.runtime, 'refresh', side_effect=lambda: state_during_refresh.append(future.done())):
            self.runtime._execute(request)
        self.assertEqual(future.result(), {'accepted': True})
        self.assertEqual(state_during_refresh, [True])

    def test_timed_out_queued_command_never_executes(self):
        runtime = SimpleNamespace(request=Mock(), _command=Mock(), refresh=Mock())
        with patch(WebUiRuntime.__module__ + '.wait'):
            with self.assertRaises(TimeoutError):
                WebUiRuntime.call(runtime, 'export', {})
        WebUiRuntime._execute(runtime, runtime.request.emit.call_args.args[0])
        runtime._command.assert_not_called()

    def test_running_command_timeout_preserves_late_result_and_logs_failure(self):
        from backend.app.errors import StorageError, UiError
        runtime = SimpleNamespace(request=Mock())
        runtime.request.emit.side_effect = lambda request: request['future'].set_running_or_notify_cancel()
        with patch(WebUiRuntime.__module__ + '.wait'), self.assertRaises(UiError) as failure:
            WebUiRuntime.call(runtime, 'export', {})
        self.assertEqual(failure.exception.code, 'UI.COMMAND_OUTCOME_UNKNOWN')
        with self.assertLogs(WebUiRuntime.__module__, level='ERROR') as logs:
            runtime.request.emit.call_args.args[0]['future'].set_exception(
                StorageError('STORAGE.WRITE_FAILED', 'private-file-name'))
        self.assertEqual(logs.records[0].evt, 'webui.command.late')
        self.assertEqual(logs.records[0].code, 'STORAGE.WRITE_FAILED')
        self.assertNotIn('private-file-name', logs.output[0])

    def test_pc_enemy_fast_packets_use_their_own_lane_and_reject_retired_session(self):
        policy = self.window._field_policy.snapshot()
        context = (1, (1, 0., 1), (1, 2, 'level'), policy.generation, ('session', 'origin', 1))
        self.runtime.bind_pc_enemy_fast(context)
        sample = SimpleNamespace(frame=105)
        reading = {'value': [({'id': 'foe', 'hp': 13}, {'hp'})], 'sourceFrame': 103}
        self.assertTrue(self.runtime.publish_pc_enemy_fast(context, policy, sample, reading))
        packets = self.runtime._streams['enemy-fast'].read_after({}, timeout=0)
        streams = {topic: json.loads(packet)['data'] for _, topic, packet in packets}
        self.assertIsNone(streams['enemy_skills_live'])
        self.assertIsNone(streams['enemy_paths_live'])
        self.assertIsNone(streams['enemy_buffs_live'])
        data = streams['enemy_fast']
        self.assertEqual(data['meta']['sourceFrame'], 103)
        self.assertEqual(data['meta']['latestKnownFrame'], 105)
        self.assertEqual(data['items'][0]['fieldStates']['enemy.hp']['sourceFrame'], 103)
        self.assertNotIn('enemy_fast', [item[1] for item in self.runtime._streams['modules'].read_after({}, timeout=0)])
        buffs = {'value': [({'id': 'foe', 'buffs': [{'key': 'buff'}]}, {'buffs'})], 'sourceFrame': 104}
        self.assertTrue(self.runtime.publish_pc_enemy_fields(context, policy, 'enemy_buffs_live', sample, buffs))
        packets = self.runtime._streams['enemy-fast'].read_after({}, timeout=0)
        payload = next(json.loads(packet)['data'] for _, topic, packet in packets if topic == 'enemy_buffs_live')
        self.assertEqual(payload['items'][0]['fieldStates']['enemy_detail.buffs']['sourceFrame'], 104)
        self.assertEqual(payload['items'][0]['buffs'], [{'key': 'buff'}])
        self.assertTrue(self.runtime.publish_pc_enemy_fields(context, policy, 'enemy_buffs_live', sample,
                                                             {'value': None, 'reason': 'frame_inconsistent'}))
        packets = self.runtime._streams['enemy-fast'].read_after({}, timeout=0)
        payload = next(json.loads(packet)['data'] for _, topic, packet in packets if topic == 'enemy_buffs_live')
        self.assertEqual(payload['items'], [])
        self.assertEqual(payload['meta']['sourceFrame'], 104)
        self.assertEqual(payload['meta']['collectionState'], 'unavailable')
        self.assertEqual(payload['meta']['code'], 'CAPTURE.FRAME_INCONSISTENT')
        self.runtime.bind_pc_enemy_fast(None)
        self.assertFalse(self.runtime.publish_pc_enemy_fast(context, policy, sample, reading))
        self.assertFalse(self.runtime.publish_pc_enemy_fields(context, policy, 'enemy_buffs_live', sample, buffs))
        self.assertTrue(all(json.loads(packet)['data'] is None for _, _, packet in self.runtime._streams['enemy-fast'].read_after({}, timeout=0)))

    def test_pc_repeated_field_jitter_publishes_every_transition_with_one_log_pair(self):
        policy = self.window._field_policy.snapshot()
        context = (1, (1, 0., 1), (1, 2, 'level'), policy.generation, ('session', 'origin', 1))
        self.runtime.bind_pc_enemy_fast(context)
        publish = self.runtime.publish_pc_enemy_fields
        with patch.object(self.runtime.diagnostics.logger, 'emit') as emit:
            for frame in range(1, 9):
                sample = SimpleNamespace(frame=frame)
                self.assertTrue(publish(context, policy, 'enemy_buffs_live', sample,
                                        {'value': None, 'reason': 'frame_inconsistent'}))
                self.assertTrue(publish(context, policy, 'enemy_buffs_live', sample,
                                        {'value': [], 'sourceFrame': frame}))
            self.assertEqual([call.args[0] for call in emit.call_args_list], ['warn', 'info'])
            self.assertEqual(emit.call_args.kwargs['lastAcceptedFrame'], 1)
            self.assertEqual(self.runtime._pc_enemy_field_frames['enemy_buffs_live'], 8)

    def test_failed_publication_retries_the_same_versions(self):
        self.runtime._values_signature = None
        stream = self.runtime._streams['modules']
        with patch.object(stream, 'publish', side_effect=ValueError('invalid publication')):
            with self.assertRaises(ValueError):
                self.runtime._refresh()
        self.assertIsNone(self.runtime._values_signature)
        self.runtime._refresh()
        self.assertIsNotNone(self.runtime._values_signature)

    def test_adb_stopping_timeout_never_switches_and_only_requests_stop_once(self):
        # A genuinely owned old poll worker is not released, simulating a slow
        # socket unwind. Let the real 15 s stop deadline expire; no fake clock.
        old_poll = SimpleNamespace()
        self.window._enemy_poll = old_poll
        try:
            with self.adb_io() as io, patch.object(self.window, '_stop_enemy_poll', return_value=False) as stop:
                job = self.wait_adb_job(self.adb_command('adb', path='D:/unused/adb.exe', serial='device-a'), timeout=17)
                self.assertEqual(job['status'], 'error')
                self.assertIn('尚未完全退出', job['message'])
                stop.assert_called_once()
                io.activate.assert_not_called()
                io.persist.assert_not_called()
        finally:
            self.window._enemy_poll = None

    def test_adb_rechecks_shutdown_and_source_epoch_while_old_worker_is_stopping(self):
        for change in ('closing', 'epoch'):
            with self.subTest(change=change):
                self.window._enemy_poll = SimpleNamespace()
                try:
                    with self.adb_io() as io, patch.object(self.window, '_stop_enemy_poll', return_value=False):
                        job = self.adb_command('adb', path='D:/unused/adb.exe', serial='device-a')
                        deadline = time.monotonic() + 3
                        while job['status'] == 'running' and time.monotonic() < deadline:
                            job = self.adb_command('adb-job', id=job['id'])
                        self.assertEqual(job['status'], 'stopping')
                        if change == 'closing':
                            self.window._closing = True
                        else:
                            self.window._source_epoch += 1
                        job = self.wait_adb_job(job)
                        self.assertEqual(job['status'], 'cancelled' if change == 'closing' else 'error')
                        io.activate.assert_not_called()
                        io.persist.assert_not_called()
                finally:
                    self.window._enemy_poll = None
                    self.window._closing = False

    def test_backend_browse_requests_native_picker_without_applying_a_device(self):
        with self.adb_io() as io:
            job = self.adb_command('adb-browse', path='D:/unused/adb.exe', serial='')
            self.assertEqual(job['status'], 'done')
            self.assertTrue(job['result']['requiresNativePicker'])
            self.assertEqual(Path(job['result']['path']), Path('D:/unused/adb.exe'))
            io.activate.assert_not_called()
            io.persist.assert_not_called()


    def test_adb_rejects_stale_job_and_invalid_types(self):
        for action, params in [('adb-job', {'id': 'expired'}), ('adb-cancel', {'id': 'expired'}),
                               ('adb-devices', {'path': [], 'serial': ''}),
                               ('adb-devices', {'path': 'adb.exe', 'serial': 'a' * 257})]:
            with self.subTest(action=action), self.assertRaises(HTTPError) as failure:
                self.adb_command(action, **params)
            self.assertEqual(failure.exception.code, 400)
            failure.exception.close()


if __name__ == "__main__":
    if "--serve" in sys.argv:
        fixture = WebUiRuntimeTests()
        fixture.setUp()
        print(json.dumps({"url": fixture.url, "mode": "real-window-no-source-workers"}), flush=True)
        try:
            fixture.app.exec()
        finally:
            fixture.tearDown()
    else:
        unittest.main()
