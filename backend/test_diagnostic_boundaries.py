"""Cross-process diagnostics contract verified through the real loopback endpoint."""
import json
import socket
import threading
import zipfile
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from backend.app.diagnostic_log import DiagnosticLogManager
from backend.app.logging_setup import render
from backend.app.services.webui_server import WebUiServer
from backend.app.services.webui_runtime import WebUiRuntime


@pytest.fixture
def log(tmp_path):
    manager = DiagnosticLogManager(tmp_path)
    yield manager
    manager.close()


def test_loopback_failure_contract(log, tmp_path):
    def broken_command(action, params):
        raise ConnectionResetError("mock transport unavailable")

    server = WebUiServer(dict, dict, lambda *_: {}, broken_command, lambda *_: "",
                         pet_root=tmp_path / 'pet', background_root=tmp_path / 'art')
    base = server.start()

    def post(path, data):
        req = Request(base + path, data=json.dumps(data).encode(), headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(req, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    try:
        status, body = post('api/command', {'action': 'opaque-value', 'params': {}})
        assert status == 500 and body['code'] == 'UI.ACTION_FAILED'
        record = log.snapshot()['items'][-1]['record']
        assert record['code'] == body['code'] and record['ctx']['http_status'] == status
        assert record['evt'] == 'webui.command.post' and 'broken_command' in record['exc']['stack']
        assert 'opaque-value' not in json.dumps(record)

        route = 'api/diagnostics/event'
        fallback = {'event': 'garrison.assist.display_fallback', 'field': 'count',
                    'session': 'a' * 32, 'rounds': {'4': [1, 4]}}
        assert post(route, fallback)[0] == 200
        record = log.snapshot()['items'][-1]['record']
        assert record['evt'] == fallback['event'] and record['scope'] == 'garrison'
        assert '界面显示 —，实际值未知' in record['msg'] and '第 4 回合席位 1、4' in record['msg']
        assert post(route, {**fallback, 'rounds': {'4': [True]}})[0] == 400
        assert post(route, {**fallback, 'field': 'pair', 'rounds': {'4': [21, 24]}})[0] == 200
        assert '第 4 回合席位 2→1、2→4' in log.snapshot()['items'][-1]['record']['msg']
        assert post(route, {**fallback, 'field': 'pair', 'rounds': {'4': [22]}})[0] == 400
        missing = {**fallback, 'event': 'garrison.settlement.display_fallback',
                   'field': 'power', 'rounds': {'8': [1, 2, 4]}}
        assert post(route, missing)[0] == 200
        record = log.snapshot()['items'][-1]['record']
        assert record['evt'] == missing['event'] and record['scope'] == 'garrison'
        assert '漏怪战力证据不足' in record['msg'] and '第 8 回合席位 1、2、4' in record['msg']
        for data in ({**missing, 'field': 'pair'}, {**missing, 'field': []},
                     {**missing, 'rounds': {'8': [12]}}):
            assert post(route, data)[0] == 400
        assert post(route, {'event': 'ui.export_failed', 'stack': 'report.mjs:12:7'}) == (200, {'ok': True})
        record = log.snapshot()['items'][-1]['record']
        assert record['lvl'] == 'error' and record['code'] == 'UI.EXPORT_FAILED'
        assert record['exc']['stack'] == 'report.mjs:12:7'
        recovered = {'event': 'desktop.failure', 'code': 'UI.DESKTOP_WINDOW_FAILED',
                     'action': 'renderer-reload', 'stack': 'main.js:1:1', 'systemCode': 'EACCES'}
        for _ in range(2):
            assert post(route, recovered)[0] == 200
        matches = [r['record'] for r in log.snapshot()['items'] if r['record']['evt'] == 'desktop.renderer-reload']
        assert len(matches) == 1 and matches[0]['lvl'] == 'warn' and matches[0]['exc'] is None
        assert matches[0]['ctx']['systemCode'] == 'EACCES'
        for action, code in [('floating-note', 'UI.DESKTOP_WINDOW_FAILED'),
                             ('floating-note-position', 'STORAGE.WRITE_FAILED'),
                             ('workbench-zoom', 'STORAGE.WRITE_FAILED')]:
            failure = {**recovered, 'action': action, 'code': code}
            assert post(route, failure)[0] == 200
            record = log.snapshot()['items'][-1]['record']
            assert record['evt'] == 'desktop.' + action and record['code'] == code
        for data, expected in [({**recovered, 'systemCode': 'private-path'}, 400),
                               ({**recovered, 'systemCode': []}, 400),
                               ({'event': 'ui.export_failed', 'systemCode': 'EIO'}, 400),({**recovered, 'action': 'private-path'}, 400),
                               ({'event': 'ui.export_failed', 'stack': '/private-path/token.js:1:2'}, 400),
                               ({'event': 'ui.export_failed', 'message': 'private-path'}, 400),
                               ({'event': 'private-path' * 300}, 413)]:
            status, body = post(route, data)
            assert status == expected and body['code'] == 'UI.REQUEST_REJECTED'
        assert 'private-path' not in json.dumps(log.snapshot())

        slots = server._server._slots
        held = 0
        try:
            while slots.acquire(blocking=False):
                held += 1
            # Wait for the previous handler's slot before occupying all 16.
            while held < 16 and slots.acquire(timeout=1):
                held += 1
            assert held == 16
            status, body = post(route, {'event': 'ui.action_failed'})
            assert status == 503 and body['code'] == 'UI.CAPACITY_EXCEEDED'
            assert log.snapshot()['items'][-1]['record']['evt'] == 'webui.capacity'
            with socket.create_connection(server._server.server_address, timeout=2) as idle:
                # Rejection must reach a client still preparing its request, without holding admission.
                assert idle.recv(64).startswith(b'HTTP/1.1 503')
                slots.release()
                held -= 1
                assert post(route, {'event': 'ui.preference_unavailable'}) == (200, {'ok': True})
        finally:
            for _ in range(held):
                slots.release()
    finally:
        server.stop()


def test_ring_eviction_and_zip_rotation(log, tmp_path):
    log._records = deque(maxlen=2)
    log._sink._max_bytes = 600
    log.emit('warn', 'fixture.warning', 'warning', code='ADB.PROBE_FAILED')
    for index in range(18):
        log.log("row", index)
    assert any(row['code'] == 'ADB.PROBE_FAILED' for row in log.error_counts())
    assert len(log.snapshot()['items']) == 2
    with zipfile.ZipFile(log.build_package(tmp_path / 'bundle.zip', context={})) as archive:
        rows = [json.loads(raw) for raw in archive.read('session.jsonl').splitlines()]
        assert len(rows) > 2 and [r['seq'] for r in rows] == sorted(r['seq'] for r in rows)
        assert archive.read('session.log').decode().splitlines() == [render(row) for row in rows]
        assert json.loads(archive.read('error_summary.json'))['counts'][0]['count'] == 1


def test_concurrent_readers_get_ordered_records(log):
    def send(index):
        log.log(index)
        return [item['seq'] for item in log.snapshot()['items']]

    with ThreadPoolExecutor(max_workers=6) as pool:
        for seq in pool.map(send, range(60)):
            assert seq == sorted(set(seq))
    assert len(log.snapshot()['items']) == 60


def test_expired_command_reports_timeout_and_probe_can_recover(log):
    req = {'deadline': 0, 'future': Future()}
    WebUiRuntime._execute(None, req)
    assert req['future'].done() and isinstance(req['future'].exception(), TimeoutError)

    failed, next_probe = Future(), Future()
    failed.set_exception(RuntimeError('probe interrupted'))
    state = SimpleNamespace(_adb_probe=failed, _adb_presence='online', _adb_checked_at=0,
                            _adb_target=('adb', 'local'), _adb_pool=SimpleNamespace(submit=lambda *a, **k: next_probe),
                            _stream_stop=threading.Event())
    assert WebUiRuntime._adb_status(state, 'adb', 'local')['presence'] == 'unknown'
    assert log.snapshot()['items'][-1]['code'] == 'ADB.PROBE_FAILED'
    next_probe.set_result('online')
    assert WebUiRuntime._adb_status(state, 'adb', 'local')['presence'] == 'online'


@pytest.mark.parametrize(('method', 'source', 'event'), [
    ('_lifecycle_worker', 'emulator', 'runtime.lifecycle.poll'),
    ('_memory_worker', 'emulator', 'runtime.memory.refresh'),
    ('_memory_worker', 'pc', 'runtime.pc.refresh'),
])
def test_polling_failure_is_logged_once_until_recovery(method, source, event, caplog):
    from unittest.mock import Mock
    from backend.app.runtime.lifecycle import LifecycleRuntime
    stop = Mock()
    stop.is_set.side_effect = [False] * 4 + [True]
    outcomes = [RuntimeError('first'), RuntimeError('repeat'), (), RuntimeError('again')]
    clock = SimpleNamespace(poll_lifecycle=Mock(side_effect=outcomes))
    provider = Mock()
    provider.refresh_sample.side_effect = outcomes
    runtime = SimpleNamespace(_stop_event=stop, _general_enabled=True, _pc_general_enabled=True,
                              _auto_addressing_enabled=False,
                              _guest_clock=clock, _provider=provider, _field_policy=Mock(), _websocket_api=None,
                              _capture_source=source, _pc_capture=Mock(), _poll_pc=Mock(side_effect=outcomes))
    runtime._run_memory_worker = LifecycleRuntime._run_memory_worker.__get__(runtime)
    getattr(LifecycleRuntime, method)(runtime)
    if method == '_memory_worker':
        runtime._pc_capture.release.assert_called_once_with()
    records = [record for record in caplog.records if getattr(record, 'evt', '') == event]
    assert [str(record.exc_info[1]) for record in records] == ['first', 'again']
    assert all(record.code == 'CAPTURE.READ_FAILED' for record in records)


def test_address_settings_require_two_strings():
    from backend.app.runtime.lifecycle import _decode_hook
    for value in ([], None, {'process_name': 'process', 'time_address': 7}):
        with pytest.raises(ValueError):
            _decode_hook(json.dumps(value).encode())
    assert _decode_hook(b'{"process_name":" process ","time_address":" 123 "}') == ('process', '123')
