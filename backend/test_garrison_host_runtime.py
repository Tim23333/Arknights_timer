"""Exercise desktop commands and host capture using an in-process packet adapter."""
from queue import Empty, Queue
from threading import Event
from time import monotonic, sleep
from urllib.error import HTTPError
from unittest.mock import Mock

import pytest

from backend.app.services.garrison_host_capture import HostCapture
from backend.app.services.garrison_host_source import HostSource, Target
from backend.app.services.garrison_npcap import Observed, SourceError
from backend.app.services.garrison_packets import Endpoint, Flow, Segment
from backend.app.services.garrison_report_store import GarrisonReportStore
from backend.test_garrison_host_session import FLOW, OTHER, frame, full, scene


class ReplayAdapter:
    def __init__(self):
        self.frames = Queue()
        self.flows = {FLOW}
        self.requests = []
        self.closed = Event()
        self.sequence = 100

    def discover(self, pc):
        self.requests.append(pc)
        return Target('waiting_match', (10, 1.0), frozenset(self.flows))

    def devices(self):
        return {b'replay'}

    def open(self, name):
        assert name == b'replay'
        return self

    def send(self, data, flags=16):
        packet = Segment(FLOW.remote, FLOW.local, self.sequence, flags, data)
        self.sequence += len(data)
        self.frames.put(Observed(self.sequence, packet))

    def read(self):
        try:
            return self.frames.get_nowait()
        except Empty:
            return None

    def lost(self):
        return 0

    def close(self):
        self.closed.set()

    def source(self, pc):
        return HostSource(pc, discover=self.discover, pcap_factory=lambda: self)


def wait_for(check, *, pump=lambda: None):
    until = monotonic() + 3
    while True:
        pump()
        if value := check():
            return value
        if monotonic() >= until:
            raise AssertionError('Expected capture transition did not occur')
        sleep(.01)


def test_terminal_packet_before_first_publication_is_visible_and_archived(tmp_path):
    adapter = ReplayAdapter()
    store = GarrisonReportStore(tmp_path)
    host = HostCapture(notify=lambda: None, report_store=store, source=adapter.source)
    try:
        host.configure('emulator')
        wait_for(lambda: host.status_meta()['protocol_status'] == 'waiting_match')
        adapter.send(frame(300, full(101, 14, 6)) + frame(302, scene(14, 8)), flags=17)
        last = wait_for(lambda: host.snapshot().get('lastBattle'))
        assert last['finished'] and last['round'] == 14
        assert last['betaReport']['rounds'][14]['boss_settlement'] == {1: 72, 2: 28}
        session = last['captureSessionId']
    finally:
        wait_for(host.close)
    assert adapter.closed.is_set() and set(adapter.requests) == {False}
    archived = store.read(session, strict=True)
    assert archived['archive']['finished']
    assert archived['rounds']['14']['boss_settlement'] == {'1': 72, '2': 28}


def test_pc_cold_restart_restores_rounds_and_advances_existing_archive_revision(tmp_path):
    def collect(number):
        adapter = ReplayAdapter()
        host = HostCapture(notify=lambda: None, report_store=GarrisonReportStore(tmp_path), source=adapter.source)
        try:
            host.configure('pc')
            adapter.send(frame(300, full(77, number, 4, accounts=('seat-one', 'seat-two'))))
            wait_for(lambda: host.snapshot().get('status') == 'active')
            return host.snapshot()['captureSessionId']
        finally:
            wait_for(host.close)

    first = collect(1)
    store = GarrisonReportStore(tmp_path)
    revision = store.read(first)['archive']['revision']
    assert collect(2) == first
    report = store.read(first)
    assert report['rounds'].keys() >= {'1', '2'}
    assert report['archive']['revision'] > revision
    cap = report['capture']
    identity = tuple(cap[key] for key in ('modeId', 'stageId', 'stageSeed', 'self'))
    assert store.host_history(identity, {1: '另一席', 2: '本席'}, 2) is None
    assert store.host_history(identity, {1: '第一席', 2: '本席'}, 1) is None


def test_socket_disappearance_with_another_pc_connection_still_open(tmp_path):
    adapter = ReplayAdapter()
    unrelated = Flow(Endpoint('127.0.0.1', 50100), Endpoint('127.0.0.2', 443))
    adapter.flows.add(unrelated)
    store = GarrisonReportStore(tmp_path)
    host = HostCapture(notify=lambda: None, report_store=store, source=adapter.source)
    reports = []
    host.record_operations = reports.append
    try:
        host.configure('pc')
        adapter.send(frame(300, full(102, 14, 6)))
        wait_for(lambda: host.snapshot().get('status') == 'active')
        session = host.snapshot()['captureSessionId']
        assert host.operations_report()['mode'] == 'listening'
        assert reports[-1]['segmentId'] == host.operations_report()['segmentId']
        adapter.flows = {unrelated}
        last = wait_for(lambda: host.snapshot().get('lastBattle'))
        assert not last['finished'] and last['captureSessionId'] == session
        assert host.snapshot()['status'] == 'waiting'
        assert host.operations_report() is None and reports[-1] is None
    finally:
        wait_for(host.close)
    assert store.read(session, strict=True)['archive']['finished'] is False


def test_pc_socket_replacement_keeps_both_boss_results_in_one_archive(tmp_path):
    adapter = ReplayAdapter()
    store = GarrisonReportStore(tmp_path)
    host = HostCapture(notify=lambda: None, report_store=store, source=adapter.source)
    try:
        host.configure('pc')
        adapter.send(frame(300, full(102, 14, 6)) + frame(302, scene(14, 7, (81, 19))))
        wait_for(lambda: host.snapshot().get('phase') == 7)
        match = host.snapshot()['captureSessionId']
        adapter.flows = {OTHER}
        wait_for(lambda: host.snapshot().get('lastBattle'))
        payload = frame(300, full(102, 15, 6)) + frame(302, scene(15, 8, (33, 67)))
        adapter.frames.put(Observed(999, Segment(OTHER.remote, OTHER.local, 900, 17, payload)))
        wait_for(lambda: (host.snapshot().get('lastBattle') or {}).get('finished'))
    finally:
        wait_for(host.close)
    assert {entry['session'] for entry in store.archive.catalog()} == {match}
    archive = store.read(match, strict=True)
    assert archive['archive']['finished']
    assert archive['rounds']['14']['boss_settlement'] == {'1': 81, '2': 19}
    assert archive['rounds']['15']['boss_settlement'] == {'1': 33, '2': 67}


def test_manual_pc_retry_reopens_missing_driver_and_recovers_parked_worker(monkeypatch):
    from backend.app.services import garrison_host_source

    monkeypatch.setattr(garrison_host_source, '_ADAPTER_POLL', 60.)
    adapter = ReplayAdapter()
    driver = Mock(side_effect=[RuntimeError('worker failed'), SourceError('npcap_missing'), adapter])
    host = HostCapture(notify=lambda: None, report_store=None,
                       source=lambda pc: HostSource(pc, discover=adapter.discover, pcap_factory=driver))
    try:
        assert not host.request_pc_reconnect()
        host.configure('pc')
        wait_for(lambda: host.status_meta()['protocol_status'] == 'worker_failed')
        assert host.request_pc_reconnect()
        wait_for(lambda: host.status_meta()['protocol_status'] == 'npcap_missing')
        assert host.request_pc_reconnect()
        wait_for(lambda: host.status_meta()['protocol_status'] == 'waiting_match')
        assert driver.call_count == 3
        assert set(adapter.requests) == {True}
        driver.side_effect = lambda: adapter
        host.configure('emulator')
        assert not host.request_pc_reconnect()
    finally:
        wait_for(host.close)
    assert not host.request_pc_reconnect()


def test_manual_pc_retry_rechecks_target_and_adapters_in_place_mid_battle(tmp_path, monkeypatch):
    from backend.app.services import garrison_host_source

    monkeypatch.setattr(garrison_host_source, '_POLL', 60.)
    monkeypatch.setattr(garrison_host_source, '_ADAPTER_POLL', 60.)
    adapter = ReplayAdapter()
    enumerate_adapters = Mock(wraps=adapter.devices)
    monkeypatch.setattr(adapter, 'devices', enumerate_adapters)
    store = GarrisonReportStore(tmp_path)
    host = HostCapture(notify=lambda: None, report_store=store, source=adapter.source)
    try:
        host.configure('pc')
        adapter.send(frame(300, full(102, 14, 6)) + frame(302, scene(14, 7, (81, 19))))
        wait_for(lambda: host.snapshot().get('phase') == 7)
        match = host.snapshot()['captureSessionId']
        samples = len(adapter.requests), enumerate_adapters.call_count
        assert host.request_pc_reconnect()
        wait_for(lambda: len(adapter.requests) > samples[0] and enumerate_adapters.call_count > samples[1])
        assert not adapter.closed.is_set()
        assert host.snapshot()['captureSessionId'] == match
        adapter.send(frame(300, full(102, 15, 6)) + frame(302, scene(15, 8, (33, 67))), flags=17)
        wait_for(lambda: (host.snapshot().get('lastBattle') or {}).get('finished'))
    finally:
        wait_for(host.close)
    assert {entry['session'] for entry in store.archive.catalog()} == {match}
    archive = store.read(match, strict=True)
    assert archive['rounds']['14']['boss_settlement'] == {'1': 81, '2': 19}
    assert archive['rounds']['15']['boss_settlement'] == {'1': 33, '2': 67}


def test_http_global_source_switch_keeps_pc_and_emulator_safe_sessions_separate(monkeypatch):
    # Reuse the existing real localhost HTTP -> queued Qt command harness.
    from backend import test_webui_runtime as bridge
    from backend.app.services import webui_runtime
    from core.emulator.enemy_health import memcore

    probe = Mock(return_value='absent')
    monkeypatch.setattr(webui_runtime, 'probe_adb_presence', probe)
    monkeypatch.setattr(memcore, 'find_mumu_adb', lambda: None)
    monkeypatch.setattr(memcore, 'load_adb_config', lambda: {})
    harness = bridge.WebUiRuntimeTests()
    harness.setUp()
    window = harness.window
    host = window._host_garrison
    adapter = ReplayAdapter()
    monkeypatch.setattr(host, '_source', adapter.source)
    select_device = Mock()
    monkeypatch.setattr(window._device_garrison, 'configure', select_device)

    def setting(engine, key, value):
        assert harness.adb_command('capture-engine', engine=engine, key=key, value=value)['accepted']

    try:
        setting('general', 'enabled', False)
        setting('protocol', 'tool', 'safe')
        for action, params in (
            ('capture-engine', {'engine': 'garrison', 'key': 'pc_only', 'value': True}),
            ('pc-reconnect', {}),
            ('pc-redetect', {}),
            ('garrison-reconnect', {}),
        ):
            with pytest.raises(HTTPError) as rejected:
                harness.adb_command(action, **params)
            assert rejected.value.code == 400
            rejected.value.close()
        assert harness.adb_command('capture-source', source='pc')['source'] == 'pc'
        passive = harness.request('api/state')['captureEngines']
        assert not passive['garrison_enabled']
        assert passive['source'] == 'pc' and passive['protocol_tool'] == 'safe'
        assert passive['pc_capture']['state'] != 'idle'
        assert {'garrison_pc_only', 'pc_check'}.isdisjoint(passive)
        assert not adapter.requests
        with pytest.raises(HTTPError) as rejected:
            harness.adb_command('garrison-reconnect')
        assert rejected.value.code == 400
        rejected.value.close()
        setting('garrison', 'enabled', True)
        memory = window._enemy_reader.mc
        monkeypatch.setattr(memory, 'adb_path', 'D:/offline/saved-adb.exe')
        monkeypatch.setattr(memory, 'adb_serial', '127.0.0.1:11111')
        harness.runtime.refresh()
        state = harness.request('api/state')
        assert state['garrison']['meta']['target'] == 'pc'
        assert probe.call_count == 0
        adapter.send(frame(300, full(103, 8, 3)))
        wait_for(lambda: host.snapshot().get('status') == 'active', pump=harness.app.processEvents)
        first = host.snapshot()['captureSessionId']
        harness.runtime.refresh()
        state = harness.request('api/state')
        assert state['captureEngines']['protocol_tool'] == 'safe'
        assert state['garrison']['betaReport']['capture']['source'] == 'host_protocol'
        assert harness.adb_command('garrison-reconnect')['accepted']
        recheck = harness.adb_command('pc-redetect')
        assert recheck['accepted']
        binding = harness.request('api/state')['captureEngines']['pc_capture']['connection']
        if recheck['requestId'] is not None:
            assert binding['requestId'] == recheck['requestId']
        assert host.snapshot()['captureSessionId'] == first
        assert set(adapter.requests) == {True}
        assert all(call.args == (None,) for call in select_device.call_args_list)
        assert harness.adb_command('capture-source', source='emulator')['source'] == 'emulator'
        wait_for(lambda: False in adapter.requests, pump=harness.app.processEvents)
        adapter.send(frame(302, scene(9, 3)))
        assert host.snapshot().get('captureSessionId') is None
        adapter.send(frame(300, full(104, 9, 3)))
        wait_for(lambda: host.snapshot().get('status') == 'active', pump=harness.app.processEvents)
        assert host.snapshot()['captureSessionId'] != first
        assert host.snapshot()['meta']['target'] == 'emulator'
        setting('garrison', 'enabled', False)
        assert host.snapshot()['status'] == 'disabled'
        assert window._custom_options.get('capture_engines')['protocol_tool'] == 'safe'
    finally:
        wait_for(host.close, pump=harness.app.processEvents)
        harness.tearDown()


def test_http_pc_enhanced_routes_only_enabled_pc_garrison_and_keeps_emulator_preference(monkeypatch):
    from backend import test_webui_runtime as bridge
    from backend.app.services import webui_runtime

    monkeypatch.setattr(webui_runtime, 'probe_adb_presence', lambda *_: 'absent')
    harness = bridge.WebUiRuntimeTests()
    harness.setUp()
    window = harness.window
    configure = Mock()
    monkeypatch.setattr(window._host_garrison, 'configure', configure)
    monkeypatch.setattr(window._device_garrison, 'configure', Mock())
    monkeypatch.setattr(window._device_garrison, 'enable_protocol', Mock())
    monkeypatch.setattr(window, '_start_auto_addressing_if_checked', Mock())
    monkeypatch.setattr(window._enemy_reader.mc, 'resume_adb_discovery', Mock())

    def tool(value, source):
        return harness.adb_command('capture-engine', engine='protocol', key='tool', value=value, source=source)

    try:
        assert tool('builtin', 'emulator')['accepted']
        assert harness.adb_command('capture-source', source='pc')['accepted']
        assert tool('enhanced', 'pc')['accepted']
        configure.assert_called_with(None)
        assert harness.adb_command('capture-engine', engine='garrison', key='enabled', value=True)['accepted']
        configure.assert_called_with('pc', enhanced=True)
        assert harness.request('api/state')['captureEngines']['protocol_tool'] == 'enhanced'
        def exploration_enabled():
            return window._pc_capture.status(include_metrics=False)['explorationEnabled']

        def visit(mode):
            return harness.adb_command('frontend', target='page-status', clientId='workbench-test', workbenchMode=mode)

        assert not exploration_enabled()
        visit('roguelike')
        assert exploration_enabled()
        visit('garrison')
        assert not exploration_enabled()
        harness.adb_command('frontend', target='page-status', clientId='web-observer')
        assert not exploration_enabled()
        assert window._custom_options.get('capture_engines', 'protocol_tool') == 'builtin'
        with pytest.raises(HTTPError) as stale:
            tool('safe', 'emulator')
        assert stale.value.code == 400
        stale.value.close()
        assert harness.adb_command('capture-source', source='emulator')['accepted']
        assert harness.request('api/state')['captureEngines']['protocol_tool'] == 'builtin'
        with pytest.raises(HTTPError) as invalid:
            tool('enhanced', 'emulator')
        assert invalid.value.code == 400
        invalid.value.close()
        assert harness.adb_command('capture-source', source='pc')['accepted']
        configure.assert_called_with('pc', enhanced=True)
        assert tool('safe', 'pc')['accepted']
        configure.assert_called_with('pc')
    finally:
        harness.tearDown()


@pytest.mark.parametrize('emulator_tool', ['auto', 'builtin'])
def test_main_source_switch_replays_pc_and_rejects_emulator_requests(monkeypatch, emulator_tool):
    from backend import test_webui_runtime as bridge
    from backend.app.services import webui_runtime

    probe = Mock(return_value='absent')
    monkeypatch.setattr(webui_runtime, 'probe_adb_presence', probe)
    harness = bridge.WebUiRuntimeTests()
    harness.setUp()
    window = harness.window
    api = window._websocket_api
    host = window._host_garrison
    adapter = ReplayAdapter()
    monkeypatch.setattr(host, '_source', adapter.source)
    device_protocol = Mock()
    monkeypatch.setattr(window._device_garrison, 'enable_protocol', device_protocol)
    device_config = Mock()
    monkeypatch.setattr(window._device_garrison, 'configure', device_config)
    restart = Mock()
    monkeypatch.setattr(window, '_start_auto_addressing_if_checked', restart)
    memory = window._enemy_reader.mc
    monkeypatch.setattr(memory, 'adb_path', 'D:/offline/saved-adb.exe')
    monkeypatch.setattr(memory, 'adb_serial', '127.0.0.1:11111')
    discover = Mock()
    monkeypatch.setattr(memory, 'resume_adb_discovery', discover)
    try:
        assert harness.adb_command('capture-engine', engine='protocol', key='tool', value=emulator_tool)['accepted']
        prior = api.session_id
        assert api.publish_timer({'connected': True, 'game_time': 2, 'frame_count': 60})
        assert harness.request('api/state')['clock']['fixedFrame'] == 60
        before = harness.request('api/state')['captureEngines']
        assert before['source'] == 'emulator' and before['general_enabled']
        probes_before = probe.call_count

        result = harness.adb_command('capture-source', source='pc')
        assert result == {'accepted': True, 'source': 'pc'}
        assert api.session_id != prior
        assert not api.publish_timer({'connected': True, 'game_time': 3, 'frame_count': 90},
                                     source_session_id=prior)
        state = harness.request('api/state')
        engines = state['captureEngines']
        assert engines['source'] == 'pc' and engines['general_enabled']
        assert engines['protocol_tool'] == 'safe'
        assert 'fixedFrame' not in state['clock']
        assert window._provider.peek_frame_count() is None
        for action, params in (
            ('full-refresh', {}), ('enemy-scan', {}), ('character-scan', {}), ('deploy-scan', {}),
            ('rng-scan', {}), ('stage-export', {}), ('adb-root', {}),
            ('manual-addressing', {'operation': 'start'}),
            ('capture-engine', {'engine': 'protocol', 'key': 'tool', 'value': 'auto'}),
        ):
            with pytest.raises(HTTPError) as rejected:
                harness.adb_command(action, **params)
            assert rejected.value.code == 400
            assert '当前选择 PC 版' in rejected.value.read().decode('utf-8')
            rejected.value.close()
        assert harness.adb_command('capture-engine', engine='garrison', key='enabled', value=True)['accepted']
        adapter.send(frame(300, full(103, 8, 3)))

        def active_garrison():
            snapshot = harness.request('api/state')['garrison']
            if snapshot.get('status') == 'active':
                return snapshot

        garrison = wait_for(active_garrison)
        assert garrison['meta']['target'] == 'pc'
        assert garrison['betaReport']['capture']['source'] == 'host_protocol'
        home = garrison['captureSessionId']
        assert harness.adb_command('capture-engine', engine='general', key='enabled', value=False)['accepted']
        stopped = harness.request('api/state')
        assert not stopped['captureEngines']['general_enabled']
        assert stopped['garrison']['captureSessionId'] == home
        assert stopped['garrison']['status'] == 'active'
        assert set(adapter.requests) == {True}
        assert probe.call_count <= probes_before + 1  # An already submitted emulator probe can finish.
        discover.assert_not_called()

        assert harness.adb_command('capture-source', source='emulator')['source'] == 'emulator'
        restored = harness.request('api/state')['captureEngines']
        assert restored['general_enabled'] and restored['source'] == 'emulator'
        assert restored['protocol_tool'] == before['protocol_tool'] == emulator_tool
        restart.assert_called_once()
        device_config.assert_called_with((memory.adb_path, memory.adb_serial))
        device_protocol.assert_called_with(True, tool=emulator_tool)
    finally:
        wait_for(host.close, pump=harness.app.processEvents)
        harness.tearDown()


@pytest.mark.parametrize('resume', ['general', 'device'])
def test_host_only_cold_start_preserves_adb_selection_until_a_device_engine_needs_it(
        tmp_path, monkeypatch, resume):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    from backend import desktop_app
    from app.services import garrison_capture, garrison_host_capture
    from core.emulator.enemy_health import memcore
    from core.emulator.timer.ak_memory_reader import AKMemoryReader

    app = QApplication.instance() or QApplication([])
    options = desktop_app.CustomOptions(tmp_path / 'options.json')
    options.replace_section('capture_engines', {'general_default': False, 'garrison_default': True,
                                               'protocol_tool': 'safe'})
    settings = QSettings(str(tmp_path / 'qt.ini'), QSettings.Format.IniFormat)
    saved = str(tmp_path / 'previous-install' / 'adb.exe')
    current = str(tmp_path / 'current-adb.exe')
    detect = Mock(return_value=current)
    connect = Mock(side_effect=AssertionError('Unexpected clock process connection'))
    adb = Mock(side_effect=AssertionError('Unexpected ADB command'))
    device_config = Mock()
    host_config = Mock()
    monkeypatch.setenv('BREEZE_DATA_ROOT', str(tmp_path / 'data'))
    monkeypatch.setattr(memcore, 'load_adb_config', lambda: {'adb_path': saved, 'adb_serial': 'saved-serial'})
    monkeypatch.setattr(memcore, 'find_mumu_adb', detect)
    monkeypatch.setattr(memcore.MemCore, '_adb_result', adb)
    monkeypatch.setattr(AKMemoryReader, 'connect', connect)
    monkeypatch.setattr(garrison_capture.GarrisonCapture, 'configure', device_config)
    monkeypatch.setattr(garrison_host_capture.HostCapture, 'configure', host_config)
    monkeypatch.setattr(desktop_app.BackendRuntime, '_start_hook_server', lambda self: None)
    monkeypatch.setattr(desktop_app.BackendRuntime, '_start_websocket_api', lambda self: None)
    runtime = desktop_app.BackendRuntime(options=options, settings=settings)
    try:
        detect.assert_not_called()
        adb.assert_not_called()
        connect.assert_not_called()
        memory = runtime._enemy_reader.mc
        assert (memory.adb_path, memory.adb_serial) == (saved, 'saved-serial')
        host_config.assert_called_with('emulator')
        if resume == 'general':
            runtime._set_engine_enabled('general', True)
            runtime._set_engine_enabled('general', True)
        else:
            runtime._set_protocol_tool('auto')
            runtime._sync_garrison_device()
            device_config.assert_called_with((current, 'saved-serial'))
        detect.assert_called_once_with()
        assert memory.adb_path == current
        connect.assert_not_called()
        adb.assert_not_called()
    finally:
        wait_for(runtime.close, pump=app.processEvents)
