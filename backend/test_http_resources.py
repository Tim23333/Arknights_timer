from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace
from unittest.mock import Mock
import socket
import subprocess
import sys
import threading
from time import monotonic, sleep
from urllib.parse import urlsplit
from urllib.request import urlopen

import pytest

from backend.app.resource_control.budget import ByteBudget
from backend.app.resource_control.lifecycle import DataRootOwner
from backend.app.services.http_resources import HttpResources
from backend.app.services.webui_server import WebUiServer
from backend.app.services.webui_stream import LatestStream


def eventually(predicate):
    end = monotonic() + 6
    while not predicate():
        if monotonic() >= end:
            pytest.fail('HTTP worker did not reach the expected state')
        sleep(.005)


def test_dense_json_is_aggregated_into_bounded_blocks_and_released():
    transport = HttpResources(256 * 1024)
    value = list(range(15000)) + ['→路径😀' * 300]
    expected = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    with transport.encoded(value) as encoded:
        assert encoded == expected
        stats = transport.budget.stats()
        assert stats['reserved'] >= len(encoded)
        assert stats['peak'] < len(encoded) + 3 * 65536
    assert transport.budget.stats()['reserved'] == 0


def test_sse_retains_a_consumer_packet_until_write_exit_and_refuses_whole_oversize():
    stream = LatestStream(packet_limit=256, stream_limit=512)
    assert stream.publish('clock', {'frame': 3})
    budget = ByteBudget(1024)
    with stream.reserved_after({}, budget, timeout=0) as packets:
        assert len(packets) == 1
        assert budget.stats()['reserved'] >= len(packets[0][2])
        cursor = {'clock': packets[0][0]}
        assert not stream.publish('clock', {'frame': 4, 'new': '大' * 300})
        invalidation, = stream.read_after(cursor, timeout=0)
        assert json.loads(invalidation[2])['data'] is None
        assert json.loads(invalidation[2])['control'] == 'budget'
        assert not stream.publish('clock', {'frame': 5, 'new': '大' * 300})
        assert stream.read_after({'clock': invalidation[0]}, timeout=0) == []
        assert stream.stats()['retainedBytes'] == len(invalidation[2])
        assert stream.stats()['rejectedPackets'] == 2
        assert json.loads(packets[0][2])['data'] == {'frame': 3}
    assert budget.stats()['reserved'] == 0
    assert stream.publish('clock', {'frame': 5})
    assert json.loads(stream.read_after({}, timeout=0)[0][2])['data'] == {'frame': 5}


def test_clock_sse_delivers_when_ordinary_http_has_no_budget(tmp_path, monkeypatch):
    monkeypatch.setenv('BREEZE_DATA_ROOT', str(tmp_path / 'data'))
    monkeypatch.setenv('BREEZE_ART_ROOT', str(tmp_path / 'art'))
    clock = LatestStream()
    clock.publish('garrison_clock', {'battleClock': {'sourceFrame': 17, 'seconds': 2.5}})
    server = WebUiServer(dict, dict, None, None, None, streams={'clock': clock})
    try:
        with server._transport.budget.reserve(server._transport.budget.limit):
            with urlopen(server.start() + 'api/stream/clock', timeout=3) as response:
                packet = json.loads(response.readline().removeprefix(b'data: '))
                assert packet['data']['battleClock']['sourceFrame'] == 17
    finally:
        server.stop()


def test_open_sse_client_clears_a_rejected_topic_and_receives_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv('BREEZE_DATA_ROOT', str(tmp_path / 'data'))
    monkeypatch.setenv('BREEZE_ART_ROOT', str(tmp_path / 'art'))
    stream = LatestStream(packet_limit=256)
    stream.publish('stage_map', {'sourceFrame': 3, 'tiles': []})
    server = WebUiServer(dict, dict, None, None, None, streams={'modules': stream})

    def next_event(response):
        while (line := response.readline()):
            if line.startswith(b'data: '):
                return json.loads(line.removeprefix(b'data: '))
        pytest.fail('SSE ended before delivering the topic')

    try:
        with urlopen(server.start() + 'api/stream/modules', timeout=3) as response:
            assert next_event(response)['data']['sourceFrame'] == 3
            assert not stream.publish('stage_map', {'sourceFrame': 4, 'tiles': ['x' * 1024]})
            invalidated = next_event(response)
            assert invalidated['topic'] == 'stage_map'
            assert invalidated['control'] == 'budget' and invalidated['data'] is None
            assert not stream.publish('stage_map', {'sourceFrame': 5, 'tiles': ['x' * 1024]})
            assert stream.publish('stage_map', {'sourceFrame': 6, 'tiles': []})
            recovered = next_event(response)
            assert recovered['sequence'] == invalidated['sequence'] + 1
            assert recovered['data']['sourceFrame'] == 6
    finally:
        server.stop()


def test_http_shutdown_drains_a_command_waiting_for_qt_without_running_it(tmp_path, monkeypatch):
    from backend.app.services import webui_runtime

    monkeypatch.setenv('BREEZE_DATA_ROOT', str(tmp_path / 'data'))
    monkeypatch.setenv('BREEZE_ART_ROOT', str(tmp_path / 'art'))
    monkeypatch.setattr(webui_runtime, '_COMMAND_TIMEOUT', .2)
    ready, queued = threading.Event(), []

    def enqueue(request):
        queued.append(request)
        ready.set()

    runtime = SimpleNamespace(request=SimpleNamespace(emit=enqueue), _command=Mock())
    server = WebUiServer(dict, dict, None, lambda action, params: webui_runtime.WebUiRuntime.call(
        runtime, action, params), None)
    address = urlsplit(server.start())
    raw = b'{"action":"hold"}'
    headers = (f'POST /api/command HTTP/1.1\r\nHost: {address.netloc}\r\n'
               f'Content-Type: application/json\r\nContent-Length: {len(raw)}\r\n\r\n').encode()
    try:
        with socket.create_connection((address.hostname, address.port), timeout=2) as client:
            client.sendall(headers + raw)
            assert ready.wait(2)
            server.stop()  # The Qt owner cannot dispatch slots while stopping the HTTP service.
        request, = queued
        assert request['future'].cancelled()
        webui_runtime.WebUiRuntime._execute(runtime, request)
        runtime._command.assert_not_called()
    finally:
        server.stop()


def test_stop_interrupts_stalled_upload_and_preserves_directory_ownership_until_writer_exits(tmp_path, monkeypatch):
    root = tmp_path / 'data'
    monkeypatch.setenv('BREEZE_DATA_ROOT', str(root))
    monkeypatch.setenv('BREEZE_ART_ROOT', str(tmp_path / 'art'))
    writing, stopped, finish = threading.Event(), threading.Event(), threading.Event()

    def command(_, __):
        writing.set()
        assert finish.wait(10)
        (root / 'committed').write_text('durable', encoding='utf-8')
        return {'ok': True}

    server = WebUiServer(dict, dict, None, command, None)

    def shutdown():
        server.stop()
        stopped.set()

    def request(address, path, content, declared, content_type='application/json'):
        client = socket.create_connection(('127.0.0.1', address.port), timeout=2)
        header = (f'POST {path} HTTP/1.1\r\nHost: {address.netloc}\r\n'
                  f'Content-Type: {content_type}\r\n'
                  f'Content-Length: {declared}\r\n\r\n').encode()
        client.sendall(header + content)
        return client

    def second_owner():
        program = (
            'from pathlib import Path\nimport sys\n'
            'from backend.app.resource_control.lifecycle import DataRootOwner, DataRootBusy\n'
            'try:\n    with DataRootOwner(Path(sys.argv[1])):\n        pass\n'
            'except DataRootBusy:\n    raise SystemExit(23)\n'
        )
        return subprocess.run([sys.executable, '-c', program, str(root)], capture_output=True,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=3)

    with DataRootOwner(root), ThreadPoolExecutor(max_workers=1) as pool:
        address = urlsplit(server.start())
        raw = b'{"action":"hold"}'
        with request(address, '/api/resources/install', b'{', 1000, 'application/octet-stream') as stalled, \
                request(address, '/api/command', raw, len(raw)):
            try:
                assert writing.wait(3)
                active = server._server
                eventually(lambda: len(active._active) == 2)
                eventually(lambda: bool(server._resources._uploads))
                shutting = pool.submit(shutdown)
                eventually(lambda: active._draining and len(active._active) == 1)
                try:
                    assert stalled.recv(1) == b''
                except (ConnectionResetError, ConnectionAbortedError):
                    pass
                assert not stopped.is_set()
                assert second_owner().returncode == 23
            finally:
                finish.set()
            shutting.result(5)
            assert not server._resources._uploads
            assert (root / 'committed').read_text(encoding='utf-8') == 'durable'
    with DataRootOwner(root):
        assert stopped.is_set()
    assert second_owner().returncode == 0


def test_static_response_larger_than_budget_streams_in_bounded_chunks(tmp_path, monkeypatch):
    root = tmp_path / 'assets'
    root.mkdir()
    payload = bytes(range(256)) * 2048
    (root / 'sample.bin').write_bytes(payload)
    monkeypatch.setenv('BREEZE_DATA_ROOT', str(tmp_path / 'data'))
    monkeypatch.setenv('BREEZE_ART_ROOT', str(tmp_path / 'art'))
    server = WebUiServer(dict, dict, None, None, None, asset_dir=root)
    server._transport = HttpResources(96 * 1024)
    try:
        with urlopen(server.start() + 'sample.bin', timeout=4) as response:
            assert int(response.headers['Content-Length']) == len(payload)
            assert response.read() == payload
        eventually(lambda: server._transport.budget.stats()['reserved'] == 0)
        assert server._transport.budget.stats()['peak'] < len(payload)
    finally:
        server.stop()
