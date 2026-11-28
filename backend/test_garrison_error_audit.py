import io
import json
import logging
from pathlib import Path
import subprocess
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.app.errors import TimelineError
from backend.app.services import garrison_capture, garrison_protocol_capture, garrison_report_power, garrison_shop, garrison_transport


def test_fatal_engine_stderr_survives_exit_without_exposing_private_header(monkeypatch):
    real_popen = subprocess.Popen
    key = 'd7' * 32
    script = ("import sys; header=sys.stdin.readline().strip(); "
              "sys.stderr.write('private header: '+header+'\\nengine fixture failed\\n');sys.exit(9)")
    monkeypatch.setattr(garrison_capture.subprocess, 'Popen',
                        lambda args, **kwargs: real_popen([sys.executable, '-c', script], **kwargs))
    capture = garrison_capture.GarrisonCapture(Path('unused'))
    with pytest.raises(TimelineError) as caught:
        capture._read_samples(0, (12, key), (0, [(), ()], ()), ('boot', 1))
    assert caught.value.code == 'ENGINE.IPC_FAILED'
    assert 'engine fixture failed' in str(caught.value)
    assert key not in str(caught.value)


@pytest.mark.parametrize('raw', ['[]', 'bad json', '{}', '{"error":{ "bogus":1 }}',
                                  '{"identity":1,"sceneId":"scene","phase":[],"round":1,"stageId":"s","modeId":"m"}'])
def test_malformed_engine_payload_is_a_contract_error_with_no_fake_sample(raw):
    owner = garrison_capture.GarrisonCapture(Path('unused'))
    process = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(raw + '\n'))
    with pytest.raises(TimelineError) as caught:
        owner._poll_process(0, process, ('boot', 1), False)
    assert caught.value.code == 'CONTRACT.SCHEMA_INVALID'
    assert owner.snapshot()['status'] == 'disabled'


def test_reject_log_keeps_rust_detail_and_legacy_reason(caplog, monkeypatch):
    owner = garrison_capture.GarrisonCapture(Path('unused'))
    row = json.dumps({'error': 'binding_invalid', 'detail': 'fixture guard mismatch'})
    process = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(row+'\n'))
    monkeypatch.setattr(owner, '_delay', lambda *_: False)
    with caplog.at_level(logging.INFO, logger=garrison_capture.__name__):
        owner._poll_process(0, process, ('boot', 1), False)
    records = [r for r in caplog.records if getattr(r, 'evt', '') == 'garrison.sample']
    assert len(records) == 1 and records[0].code == 'CAPTURE.SCENE_PENDING'
    assert 'fixture guard mismatch' in records[0].getMessage()


@pytest.mark.parametrize(('content','code'), [('[]','CONTRACT.SCHEMA_INVALID'), ('{','CONTRACT.SCHEMA_INVALID'),
                                              (None,'STORAGE.READ_FAILED')])
def test_optional_power_catalog_distinguishes_io_from_format_without_spam(monkeypatch, tmp_path, caplog, content, code):
    path = tmp_path / 'power.json'
    if content is not None:
        path.write_text(content, encoding='utf-8')
    monkeypatch.setattr(garrison_report_power, 'catalog_path', lambda _: path)
    garrison_report_power.load_power_catalog.cache_clear()
    try:
        for _ in range(3):
            assert garrison_report_power.load_power_catalog() == {}
        records = [r for r in caplog.records if getattr(r, 'evt', '') == 'garrison.power.catalog']
        assert len(records) == 1 and records[0].code == code and records[0].exc_info
    finally:
        garrison_report_power.load_power_catalog.cache_clear()


@pytest.mark.parametrize(('content', 'code'), [('{', 'CONTRACT.SCHEMA_INVALID'), (None, 'STORAGE.READ_FAILED')])
def test_required_shop_catalog_preserves_typed_cause(tmp_path, monkeypatch, content, code):
    path = tmp_path / 'catalog.json'
    if content is not None:
        path.write_text(content, encoding='utf-8')
    monkeypatch.setattr(garrison_shop, 'catalog_path', lambda _: path)
    garrison_shop.load_garrison_catalog.cache_clear()
    with pytest.raises(TimelineError) as caught:
        garrison_shop.load_garrison_catalog()
    assert caught.value.code == code and caught.value.__cause__ is not None


@pytest.mark.parametrize('failure', [FileNotFoundError('fixture adb missing'), subprocess.TimeoutExpired('fixture', 3),
                                    subprocess.CalledProcessError(1, 'fixture', stderr=b'adb: device offline')])
def test_protocol_probe_preserves_device_error_once_per_status_transition(monkeypatch, caplog, failure):
    module = garrison_protocol_capture
    source = module.GuestCapture(('adb', 'fixture'), tool='builtin')
    monkeypatch.setattr(source, '_should_install_bundled', lambda: False)
    def fail(_):
        raise failure
    monkeypatch.setattr(source, '_shell', fail)
    process = module.GuestProcess(7, ('boot', 1))
    owner = module.GarrisonProtocolCapture(lambda: (process, None))
    for _ in range(3):
        state, _, _ = owner._update_capture(0, source, process, owner._analysis, None, False)
        owner._publish(0, owner._analysis, state)
    assert owner.status_meta() == {'protocol_status': 'device_error', 'protocol_code': 'ADB.PROBE_FAILED'}
    events = [r for r in caplog.records if getattr(r, 'evt', '') == 'garrison.protocol.state']
    assert len(events) == 1 and events[0].exc_info[1] is failure


def test_tool_unavailable_remains_distinct_from_device_error(monkeypatch):
    source = garrison_protocol_capture.GuestCapture(('adb', 'fixture'), tool='builtin')
    def unavailable(_):
        raise subprocess.CalledProcessError(1, 'fixture')
    monkeypatch.setattr(source, '_shell', unavailable)
    assert source._probe() is False


def test_invalid_archive_stream_preserves_bounded_parser_reason_only():
    module = garrison_protocol_capture
    proc = SimpleNamespace(stdout=io.BytesIO(b'not-a-real-pcap-header!!'),
                           stdin=io.BytesIO(), stderr=io.BytesIO(), poll=lambda: 0)
    stream = module.PcapCapture(proc, verify_transport=False)
    assert stream.done.wait(1)
    analysis = module.ProtocolAnalysis()
    state, remaining = module.GarrisonProtocolCapture._read_capture(analysis, stream, 0.)
    assert state == 'invalid_capture' and remaining is None
    last_close = analysis.snapshot(state)['capture']['capture_last_close']
    assert last_close['read_error'] == 'capture_header'
    assert 'not-a-real' not in repr(last_close)


def test_transport_initialization_keeps_original_failure_if_cleanup_also_fails(monkeypatch, caplog):
    process, memory = Mock(), Mock()
    memory.pid = 4
    memory.process_instance = ('12345678-1234-1234-1234-123456789012', 1)
    first = BrokenPipeError('fixture input closed')
    process.stdin.write.side_effect = first
    process.stdin.close.side_effect = OSError('fixture cleanup')
    monkeypatch.setattr(garrison_transport.subprocess, 'Popen', lambda *args, **kwargs: process)
    with pytest.raises(BrokenPipeError) as error:
        garrison_transport.GuestListener(memory, bytes(32), Mock())
    assert error.value is first
    process.kill.assert_called_once()
    process.wait.assert_called_once()
    process.stdout.close.assert_called_once()
    records = [r for r in caplog.records if getattr(r, 'evt', '') == 'garrison.transport.cleanup']
    assert len(records) == 1 and records[0].code == 'ENGINE.IPC_FAILED'


def test_protocol_target_change_during_worker_failure_runs_new_target(caplog):
    started, resume, observed = Event(), Event(), Event()
    def source(target, *, tool):
        if target[1] == 'old':
            started.set()
            assert resume.wait(2)
            raise RuntimeError('old target failed')
        observed.set()
        owner.configure(None, enabled=False)
    owner = garrison_protocol_capture.GarrisonProtocolCapture(lambda: (None, None), capture_factory=source)
    owner.configure(('fixture', 'old'), enabled=True)
    try:
        assert started.wait(2)
        worker = owner._thread
        owner.configure(('fixture', 'new'), enabled=True)
        resume.set()
        worker.join(2)
        assert observed.is_set() and not worker.is_alive()
        assert owner.status() == 'disabled'
        assert not any(getattr(r, 'code', '') == 'ENGINE.WORKER_CRASH_LOOP' for r in caplog.records)
    finally:
        resume.set()
        owner.close()


def test_memory_target_change_during_worker_failure_runs_new_target(tmp_path, monkeypatch, caplog):
    started, resume, observed = Event(), Event(), Event()
    fixture = tmp_path / 'fixture'
    fixture.touch()
    owner = garrison_capture.GarrisonCapture(fixture)
    def collect(_generation, target):
        if target[1] == 'old':
            started.set()
            assert resume.wait(2)
            raise TypeError('old capture failed')
        observed.set()
        owner.configure(None)
        return True
    monkeypatch.setattr(owner, '_capture', collect)
    owner.configure(('fixture', 'old'))
    try:
        assert started.wait(2)
        worker = owner._thread
        owner.configure(('fixture', 'new'))
        resume.set()
        worker.join(2)
        assert observed.is_set() and not worker.is_alive()
        assert not any(getattr(r, 'code', '') == 'ENGINE.WORKER_CRASH_LOOP' for r in caplog.records)
    finally:
        resume.set()
        owner.close()


def test_closed_capture_input_still_reaps_child():
    process = Mock()
    process.stdout, process.stderr = io.BytesIO(b''), io.BytesIO(b'')
    process.stdin.close.side_effect = BrokenPipeError('fixture pipe closed')
    process.poll.side_effect = [None, 0]
    capture = garrison_protocol_capture.PcapCapture(process, verify_transport=False)
    closed = capture.close()
    process.wait.assert_called_once()
    assert closed['exit_code'] == 0
