"""Diagnostic lifecycle and export contracts; only external environment I/O is stubbed."""
import threading
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from backend.app.diagnostic_log import DiagnosticLogManager
from backend.app.services.runtime_diagnostics import RuntimeDiagnostics
from backend.app.toast import ToastManager


def test_reading_a_slow_session_does_not_block_live_writes_or_lose_rotated_bytes(diagnostics, monkeypatch, tmp_path):
    _, _, logger = diagnostics
    logger.log('before boundary')
    import io
    entered, release = threading.Event(), threading.Event()
    output = tmp_path / 'bounded.log'
    errors = []

    class SlowReader:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.stream.close()
        def fileno(self):
            return self.stream.fileno()
        def read(self, *args):
            entered.set()
            if not release.wait(3):
                raise TimeoutError('blocked live log write')
            return self.stream.read(*args)

    real_open = io.open
    def slow_open(file, mode='r', *args, **kwargs):
        stream = real_open(file, mode, *args, **kwargs)
        return SlowReader(stream) if mode == 'rb' and Path(file) == logger.log_path else stream
    monkeypatch.setattr(io, 'open', slow_open)
    def export():
        try:
            logger.export_session(output)
        except Exception as error:
            errors.append(error)
    worker = threading.Thread(target=export)
    worker.start()
    try:
        assert entered.wait(1)
        logger._sink._max_bytes = 1
        writer = threading.Thread(target=logger.log, args=('after boundary',))
        writer.start()
        writer.join(1)
        assert not writer.is_alive()
        assert logger._sink.rotations == 1
    finally:
        release.set()
        worker.join(3)
    assert errors == []
    assert 'before boundary' in output.read_text('utf-8')
    assert 'after boundary' not in output.read_text('utf-8')


def test_late_webui_logger_uses_same_portable_default(monkeypatch, tmp_path):
    import backend.app.diagnostic_log as logging_module
    QApplication.instance() or QApplication([])
    monkeypatch.delenv('TIMELINE_LOG_DIR', raising=False)
    monkeypatch.setattr(logging_module, 'data_root', lambda: tmp_path / 'program-data')
    window = SimpleNamespace(_diagnostic_logger=None, _toast=ToastManager(),
                             _custom_options=SimpleNamespace(_path=tmp_path / 'preferences' / 'options.json'),
                             _diagnostic_context=lambda: {'test_build': False})
    service = RuntimeDiagnostics(window)
    try:
        assert service.logger.log_root == tmp_path / 'program-data' / 'logs'
    finally:
        service.close()


def test_two_export_requests_reserve_only_one_worker(diagnostics, monkeypatch):
    service, window, logger = diagnostics
    requests = threading.Barrier(2)
    release = threading.Event()
    monkeypatch.setattr(window, '_diagnostic_context', lambda: (requests.wait(3), {})[1])
    monkeypatch.setattr(logger, 'append_environment_snapshot', lambda context: release.wait(4))
    results = []

    def run():
        try:
            results.append(service.command('logs-environment', {})['status'])
        except ValueError:
            results.append('busy')

    threads = [threading.Thread(target=run) for _ in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(3)
        assert sorted(results) == ['busy', 'running']
    finally:
        release.set()


def test_worker_start_failure_has_code_and_frees_the_slot(diagnostics, monkeypatch):
    from backend.app.errors import UiError
    service, _, _ = diagnostics
    with monkeypatch.context() as patch:
        def fail_start(thread):
            raise RuntimeError('thread unavailable')
        patch.setattr(threading.Thread, 'start', fail_start)
        with pytest.raises(UiError) as caught:
            service.command('logs-export', {'format': 'text'})
    assert caught.value.code == 'UI.EXPORT_FAILED'
    assert not service._jobs and not service._working
    assert completed(service, service.command('logs-export', {'format': 'text'}))['status'] == 'done'


@pytest.fixture
def diagnostics(tmp_path):
    app = QApplication.instance() or QApplication([])
    logger = DiagnosticLogManager(tmp_path)
    window = SimpleNamespace(_diagnostic_logger=logger, _toast=ToastManager(),
                             _diagnostic_context=lambda: {'test_build': True, 'adb_path': ''})
    service = RuntimeDiagnostics(window)
    yield service, window, logger
    service.close()
    if service._thread:
        service._thread.join(3)
    logger.close()


def completed(service, job):
    service._thread.join(3)
    assert not service._thread.is_alive()
    result = service.command('logs-job', {'id': job['id']})
    assert result['status'] != 'running'
    return result


def test_keyed_notification_preserves_duration_and_original_expiry(diagnostics):
    import time
    service, window, _ = diagnostics
    start = int(time.time() * 1000)
    first = window._toast.show('准备', key='garrison-engine', duration=2222)
    window._toast.show('其他通知')
    second = window._toast.show('联通', key='garrison-engine', duration=3333)
    assert [item.text for item in window._toast.items] == ['联通', '其他通知']
    assert first.seq < second.seq
    first_event, ordinary, updated = service.notifications()['items']
    assert first_event['key'] == updated['key'] == 'garrison-engine'
    assert 'key' not in ordinary
    assert start + ordinary['duration'] <= ordinary['expiresAt'] <= int(time.time() * 1000) + ordinary['duration']
    assert start + 3333 <= updated['expiresAt'] <= int(time.time() * 1000) + 3333


def test_late_subscriber_gets_only_live_keyed_item_with_original_expiry(monkeypatch):
    now = [1000]
    monkeypatch.setattr('backend.app.toast.time.time_ns', lambda: now[0] * 1_000_000)
    manager = ToastManager(options={'duration_ms': {'info': 750}})
    manager.show('前一状态', key='engine')
    manager.show('旧状态', key='expired', duration=1)
    manager.show('普通消息')
    now[0] += 5
    newest = manager.show('新状态', key='engine')
    now[0] += 200
    seen = []
    manager.subscribe(seen.append, replay_keyed=True)
    assert seen == [newest] and seen[0].expires_at == 1755
    manager.update_options({'enabled': False})
    assert manager.show('不显示', key='engine') is None
    newer_subscriber = []
    manager.subscribe(newer_subscriber.append, replay_keyed=True)
    assert not newer_subscriber


def test_keyed_notifications_accept_worker_updates_and_preserve_other_items():
    manager = ToastManager(max_toasts=2)
    first = manager.show('等待', key='engine')
    other = manager.show('其他通知')
    worker = threading.Thread(target=lambda: manager.show('本局已联通', key='engine', semantic='success'))
    worker.start()
    worker.join(2)
    assert not worker.is_alive()
    new, kept = manager.items
    assert kept is other and new.text == '本局已联通'
    manager.dismiss(first)
    assert manager.items == [new, other]
    manager.dismiss(new)
    assert manager.items == [other]



def test_export_failure_retains_traceback_and_exposes_code(diagnostics, monkeypatch):
    service, _, logger = diagnostics
    def fail(*args, **kwargs):
        raise OSError('simulated disk failure')
    monkeypatch.setattr(logger, 'build_package', fail)
    result = completed(service, service.command('logs-export', {'format': 'zip'}))
    assert result['status'] == 'error' and result['code'] == 'UI.EXPORT_FAILED'
    rows = [json.loads(line) for line in logger.log_path.read_text(encoding='utf-8').splitlines()]
    records = [row for row in rows if row['evt'] == 'diagnostics.export']
    assert len(records) == 1 and records[0]['code'] == result['code']
    assert 'OSError: simulated disk failure' in records[0]['exc']['stack']


def test_reuses_test_mode_logger_and_tracks_enabled_backend_notifications(diagnostics):
    service, window, logger = diagnostics
    assert service.logger is logger
    assert service.metadata()['testMode'] is True
    window._toast.show('成功', semantic='success', duration=1234)
    item = service.notifications()['items'][-1]
    assert item['text'] == '成功'
    assert item['duration'] == 1234
    assert item['semantic'] == 'success'
    assert '成功' in service.command('logs-read', {})['items'][-1]['text']
    window._toast.update_options({'enabled': False})
    window._toast.show('不可见')
    assert service.notifications()['lastSeq'] == 1
    service.close()
    window._toast.update_options({'enabled': True})
    window._toast.show('已取消订阅')
    assert service.notifications()['lastSeq'] == 1
    logger.log('共享日志不会被服务关闭')
    assert '共享日志' in logger.snapshot_lines()[-1]


def test_cursor_gap_full_text_and_zip_preserve_history(diagnostics):
    service, _, logger = diagnostics
    logger.log('最早的日志')
    for index in range(10005):
        logger.log('日志', index)
    page = logger.snapshot(1, 5)
    assert page['gap'] is True
    assert len(page['items']) == 5
    assert len(logger.snapshot()['items']) == 10000
    export = completed(service, service.command('logs-export', {'format': 'text'}))
    path = service.download(export['id'])
    assert '最早的日志' in path.read_text(encoding='utf-8')
    archive_job = completed(service, service.command('logs-export', {'format': 'zip'}))
    with zipfile.ZipFile(service.download(archive_job['id'])) as archive:
        assert '最早的日志' in archive.read('session.log').decode('utf-8')
        assert 'test_build' in archive.read('runtime_context.json').decode('utf-8')
        assert 'diagnostics.txt' in archive.namelist()


@pytest.mark.parametrize('params', [{'after': -1}, {'after': True}, {'limit': 0}, {'limit': 10001}, {'limit': '5'}])
def test_rejects_invalid_cursors_and_sizes(diagnostics, params):
    service, _, _ = diagnostics
    with pytest.raises(ValueError):
        service.command('logs-read', params)


def test_unknown_jobs_formats_commands_and_paths_are_rejected(diagnostics):
    service, _, _ = diagnostics
    for action, params in [('logs-job', {'id': 'missing'}), ('logs-export', {'format': 'html'}), ('logs-unknown', {})]:
        with pytest.raises(ValueError):
            service.command(action, params)
    with pytest.raises(ValueError):
        service.download('../session.log')


def test_log_folder_uses_local_system_opener(diagnostics, monkeypatch):
    service, _, logger = diagnostics
    calls = []
    if os.name == 'nt':
        monkeypatch.setattr(os, 'startfile', calls.append)
    else:
        monkeypatch.setattr('backend.app.services.runtime_diagnostics.subprocess.Popen', calls.append)
    result = service.command('logs-folder', {})
    assert result['accepted'] is True
    assert str(logger.log_root) in str(calls[0])


def test_old_export_job_handles_are_bounded(diagnostics):
    service, _, _ = diagnostics
    first = completed(service, service.command('logs-export', {'format': 'text'}))
    for _ in range(32):
        completed(service, service.command('logs-export', {'format': 'text'}))
    with pytest.raises(ValueError):
        service.command('logs-job', {'id': first['id']})


def test_environment_work_is_bounded_and_does_not_block_reading(diagnostics, monkeypatch):
    service, _, logger = diagnostics
    entered, release = threading.Event(), threading.Event()
    def environment(context):
        entered.set()
        assert release.wait(3)
        logger.log('环境信息已就绪')
    monkeypatch.setattr(logger, 'append_environment_snapshot', environment)
    job = service.command('logs-environment', {})
    assert entered.wait(1)
    try:
        with pytest.raises(ValueError, match='尚未结束'):
            service.command('logs-export', {})
        logger.log('后台工作期间仍可写入')
        assert '仍可写入' in service.command('logs-read', {})['items'][-1]['text']
        with pytest.raises(ValueError):
            service.download(job['id'])
    finally:
        release.set()
    assert completed(service, job)['status'] == 'done'
    assert '环境信息已就绪' in logger.snapshot_lines()[-1]


def test_export_errors_are_reported_and_owned_logger_closes_after_worker(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = SimpleNamespace(_toast=ToastManager(), _custom_options=SimpleNamespace(_path=tmp_path / 'options.json'),
                             _diagnostic_context=lambda: {'test_build': False})
    service = RuntimeDiagnostics(window)
    def fail(path):
        raise OSError('测试磁盘错误')
    export_session = service.logger.export_session
    monkeypatch.setattr(service.logger, 'export_session', fail)
    job = completed(service, service.command('logs-export', {'format': 'text'}))
    assert job['status'] == 'error'
    assert job['message'] == '导出失败' and job['code'] == 'UI.EXPORT_FAILED'
    record = service.logger.snapshot()['items'][-1]['record']
    assert '测试磁盘错误' in record['exc']['stack']
    monkeypatch.setattr(service.logger, 'export_session', export_session)
    entered, release = threading.Event(), threading.Event()
    def environment(context):
        entered.set(); release.wait(3)
    monkeypatch.setattr(service.logger, 'append_environment_snapshot', environment)
    service.command('logs-environment', {})
    assert entered.wait(1)
    service.close()
    release.set(); service._thread.join(3)
    with pytest.raises(RuntimeError):
        service.logger.export_session(tmp_path / 'closed.log')


def test_slow_export_disk_does_not_lock_out_realtime_logging(diagnostics, monkeypatch, tmp_path):
    # ROOT CAUSE: holding the manager lock while copying the whole session made
    # a slow export stall Qt/reader log calls. Only a completed byte boundary is
    # locked now; the public export runs its slow writes after releasing it.
    service, _, logger = diagnostics
    logger.log('导出边界之前')
    entered, release, logged = threading.Event(), threading.Event(), threading.Event()
    output = tmp_path / 'slow.log'
    from contextlib import contextmanager
    original_output = logger._retention.output

    @contextmanager
    def slow_output(*args, **kwargs):
        with original_output(*args, **kwargs) as stream:
            class SlowWriter:
                def write(self, value):
                    entered.set()
                    assert release.wait(3)
                    return stream.write(value)
            yield SlowWriter()

    monkeypatch.setattr(logger._retention, 'output', slow_output)
    exporter = threading.Thread(target=logger.export_session, args=(output,))
    exporter.start()
    assert entered.wait(1)
    def write_live():
        logger.log('导出期间的新行')
        logged.set()
    writer = threading.Thread(target=write_live)
    writer.start()
    try:
        assert logged.wait(1)
    finally:
        release.set(); exporter.join(3); writer.join(3)
    text = output.read_text(encoding='utf-8')
    assert '边界之前' in text
    assert '期间的新行' not in text
