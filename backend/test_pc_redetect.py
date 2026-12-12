from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.app.runtime.engine import EngineRuntime
from backend.app.runtime.pc_capture import PcCapture, PcCaptureResult


@pytest.mark.parametrize('rate, ids', [(0., set()), (60., {'enemy-1'})])
def test_detail_demand_does_not_complete_or_trigger_a_redetect(rate, ids):
    from backend.app.services.webui_stream import LatestStream

    capture = PcCapture()
    try:
        capture.configure(True)
        capture._seen_revision = capture._revision
        capture._reader = Mock(roguelike=None)
        sample = SimpleNamespace(frame=50, identity=123)
        capture._reader.read.return_value = sample
        capture._reader.read_domains.return_value = sample, {}
        capture._poll_world = Mock(return_value={})
        capture._redetect_binding = Mock()
        policy = Mock(generation=1)
        demand = {'enemy_detail': {'rateHz': rate, 'scopeAll': False, 'ids': ids}}
        for _ in range(2):
            capture.poll(policy, 0, demand)
        capture._redetect_binding.assert_not_called()
        status = capture.status(include_metrics=False)
        assert status['connection']['completedId'] == 0
        assert LatestStream().publish('captureEngines', {'pc_capture': status})
        request = capture.request_redetect()
        assert request == 1
        capture.poll(policy, 0, demand)
        capture._redetect_binding.assert_called_once()
        assert capture.status()['connection']['completedId'] == request
    finally:
        capture.release()
        capture.close()


def test_manual_check_preserves_verified_binding_and_coalesces(monkeypatch):
    capture = PcCapture()
    try:
        capture.configure(True)
        capture.enable_garrison_scene(True)
        capture._seen_revision = capture._revision
        capture._seen_general_epoch = None
        capture._process = (42, 10., 7)
        capture._garrison_authorized_owner = (capture._revision, capture._process)
        capture._reader = reader = Mock()
        process = Mock()
        process.create_time.return_value = 10.
        monkeypatch.setattr('backend.app.runtime.pc_capture.psutil.Process', lambda pid: process)
        capture._retry_at = float('inf')
        request = capture.request_redetect()
        assert request == capture.request_redetect()
        assert capture.status()['connection']['completedId'] < request
        assert capture.poll(None, 0, general_epoch=None) is None
        status = capture.status()['connection']
        assert status['verified'] and status['completedId'] == request
        assert capture._reader is reader and capture.garrison_owner()[1] == (42, 10., 7)
        reader.read.assert_not_called()
        process.create_time.assert_called_once()
    finally:
        capture.release()
        capture.close()


def test_cancelled_authorization_waits_for_explicit_recheck():
    capture = PcCapture()
    try:
        capture.configure(True)
        capture.enable_garrison_scene(True)
        capture._seen_revision = capture._revision
        capture._prompted = True
        capture._connect = Mock(return_value=(None, PcCaptureResult('authorization_cancelled', '只读授权已取消')))
        capture.poll(None, 0, general_epoch=None)
        assert capture.status()['connection']['state'] == 'authorization_cancelled'
        assert capture._prompted
        request = capture.request_redetect()
        capture.poll(None, 0, general_epoch=None)
        assert not capture._prompted and capture._connect.call_count == 2
        assert capture.status()['connection']['completedId'] == request
        assert not capture.status()['connection']['verified']
    finally:
        capture.close()


def test_redetect_same_pid_with_different_creation_time_retires_old_owner(monkeypatch):
    capture = PcCapture()
    try:
        capture.configure(True)
        capture.enable_garrison_scene(True)
        capture._seen_revision = capture._revision
        capture._process = (42, 10., 1)
        capture._garrison_authorized_owner = capture._revision, capture._process
        capture._reader = Mock()
        capture._connect = Mock(return_value=(None, PcCaptureResult('waiting_game', '等待重连')))
        monkeypatch.setattr('backend.app.runtime.pc_capture.psutil.Process', lambda pid: SimpleNamespace(create_time=lambda: 11.))
        request = capture.request_redetect()
        capture.poll(None, 0, general_epoch=None)
        assert capture.garrison_owner() is None
        assert capture.status()['connection'] == dict(state='waiting_game', message='等待重连', verified=False,
                                                       requestId=request, completedId=request)
        capture._connect.assert_called_once()
    finally:
        capture.close()


def test_manual_authorization_retry_retires_only_the_failed_grant():
    from backend.app.runtime.pc_authorization import PcReadAuthorization

    access = PcReadAuthorization()
    connection = Mock()
    try:
        access._state = 'pending'
        access.reset_failed_grant()
        assert access.status() == 'pending'
        access._scope = 'old-install'
        access._session = connection, b'session'
        access._state = 'granted'
        access.reset_failed_grant()
        connection.close.assert_called_once()
        assert access.status() == 'idle' and access._scope is None and access._session is None
    finally:
        access.close()


def test_command_routes_only_to_enabled_engines():
    runtime = SimpleNamespace(_closing=False, _capture_source='pc', _pc_source_lock=RLock(),
                              _pc_general_enabled=False, _garrison_enabled=False, _pc_capture=Mock(),
                              _host_garrison=Mock(), _effective_capture_engines=lambda: {'protocol_tool': 'safe'})
    with pytest.raises(ValueError):
        EngineRuntime._redetect_pc(runtime)
    runtime._garrison_enabled = True
    assert EngineRuntime._redetect_pc(runtime) is None
    runtime._host_garrison.request_pc_reconnect.assert_called_once()
    runtime._pc_capture.request_redetect.assert_not_called()
    runtime._host_garrison.request_pc_reconnect.return_value = False
    with pytest.raises(ValueError, match='卫戍协议采集当前不可用'):
        EngineRuntime._redetect_pc(runtime)
    runtime._host_garrison.request_pc_reconnect.return_value = True
    runtime._effective_capture_engines = lambda: {'protocol_tool': 'enhanced'}
    runtime._pc_capture.request_redetect.return_value = 7
    assert EngineRuntime._redetect_pc(runtime) == 7
    runtime._garrison_enabled = False
    runtime._pc_general_enabled = True
    assert EngineRuntime._redetect_pc(runtime) == 7
    assert runtime._host_garrison.request_pc_reconnect.call_count == 3
    runtime._capture_source = 'emulator'
    with pytest.raises(ValueError):
        EngineRuntime._redetect_pc(runtime)
