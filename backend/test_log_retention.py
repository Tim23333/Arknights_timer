"""Directory-wide quota through the production logger and export paths."""
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import ZipFile

import pytest

from backend.app.diagnostic_log import DiagnosticLogManager


def stored(root, name, size, age):
    path = root / name
    path.write_bytes(b'x' * size)
    when = time.time() - age
    os.utime(path, (when, when))
    return path


def test_startup_expires_then_evicts_in_fifo_order(tmp_path, monkeypatch):
    monkeypatch.setattr(DiagnosticLogManager, 'LOG_MAX_BYTES', 100_000)
    expired = stored(tmp_path, 'fault_old.log', 5000, 8 * 86400)
    legacy = stored(tmp_path, 'session_retired.jsonl.gz', 5000, 8 * 86400)
    a = stored(tmp_path, 'session_z.1.jsonl', 20_000, 100)
    b = stored(tmp_path, 'session_export_part.log', 30_000, 80)
    c = stored(tmp_path, 'diagnostics_part.zip', 90_000, 60)
    personal = stored(tmp_path, 'notes.log', 110_000, 30 * 86400)
    manager = DiagnosticLogManager(tmp_path)
    try:
        assert not any(path.exists() for path in (expired, legacy, a, b))
        assert c.exists() and personal.exists()
        assert manager.log_path.is_file()
    finally:
        manager.close()


def test_write_crossing_exact_limit_trims_before_next_start(tmp_path, monkeypatch):
    monkeypatch.setattr(DiagnosticLogManager, 'LOG_MAX_BYTES', 5000)
    oldest = stored(tmp_path, 'session_one.jsonl', 2000, 100)
    latest = stored(tmp_path, 'fault_two.log', 3000, 50)
    manager = DiagnosticLogManager(tmp_path)
    try:
        assert oldest.exists() and latest.exists()
        manager.log('quota boundary')
        assert not oldest.exists() and latest.exists()
        assert 'quota boundary' in manager.log_path.read_text(encoding='utf8')
    finally:
        manager.close()


@pytest.mark.parametrize('kind', ['text', 'zip'])
def test_managed_export_competes_for_same_quota(tmp_path, monkeypatch, kind):
    manager = DiagnosticLogManager(tmp_path)
    try:
        manager.log('recent diagnostics')
        external = tmp_path.parent / (tmp_path.name + '.reference.' + kind)
        if kind == 'zip':
            manager.build_package(external, context={})
        else:
            manager.export_session(external)
        size = external.stat().st_size
        # Leave room for the next session record, but not another export.
        old = stored(tmp_path, 'session_export_history.log', 24_000, 100)
        monkeypatch.setattr(manager._retention, 'limit', 24_000 + manager.log_path.stat().st_size + size // 2)
        if kind == 'zip':
            output = manager.build_package(tmp_path / 'diagnostics_new.zip', context={})
            with ZipFile(output) as archive:
                assert 'session.jsonl' in archive.namelist()
        else:
            output = manager.export_session(tmp_path / 'session_export_new.log')
            assert 'recent diagnostics' in output.read_text(encoding='utf8')
        assert external.is_file() and not old.exists()
        assert sum(p.stat().st_size for p in tmp_path.iterdir() if p.is_file()) <= manager._retention.limit
    finally:
        manager.close()


def test_real_300_mb_limit_and_oldest_first_on_first_append(tmp_path):
    oldest = stored(tmp_path, 'fault_retired.log', 4096, 100)
    recent = tmp_path / 'session_export_recent.log'
    with recent.open('wb') as out:
        out.truncate(300_000_000 - 4096)
    manager = DiagnosticLogManager(tmp_path)
    try:
        assert manager.summary()['retention']['limitBytes'] == 300_000_000
        assert oldest.exists()
        manager.log('another record')
        assert not oldest.exists() and recent.exists()
        assert manager.summary()['retention']['capacityEvictions'] == 1
        assert recent.stat().st_size + manager.log_path.stat().st_size <= 300_000_000
    finally:
        manager.close()


def test_locked_oldest_then_next_and_no_space_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(DiagnosticLogManager, 'LOG_MAX_BYTES', 4500)
    locked = stored(tmp_path, 'session_locked.jsonl', 3000, 100)
    next_oldest = stored(tmp_path, 'session_old.jsonl.1', 1500, 90)
    original = Path.unlink
    def deny_locked(path, *args, **kwargs):
        if path == locked:
            raise PermissionError('fixture: locked')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', deny_locked)
    manager = DiagnosticLogManager(tmp_path)
    try:
        manager.log('first row')
        assert locked.exists() and not next_oldest.exists()
        initial = manager.log_path.read_bytes()
        manager.log('x' * 2300)
        assert manager.log_path.read_bytes() == initial
        assert manager.summary()['dropped'] == 1
        from backend.app.logging_setup import MESSAGE_LIMIT
        assert manager.snapshot_lines()[-1].endswith('x' * MESSAGE_LIMIT + '…')
    finally:
        manager.close()


def test_concurrent_sessions_share_budget_and_protect_base_files(tmp_path, monkeypatch):
    monkeypatch.setattr(DiagnosticLogManager, 'LOG_MAX_BYTES', 15_000)
    monkeypatch.setattr('backend.app.diagnostic_log.time.monotonic_ns', lambda: 1000)
    older = stored(tmp_path, 'session_old.2.jsonl', 5000, 100)
    first, second = (DiagnosticLogManager(tmp_path) for _ in range(2))
    try:
        assert first.log_path != second.log_path
        assert first.fault_path != second.fault_path

        def append(manager):
            for i in range(100):
                manager.log('write', i)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(append, [first, second]))
        assert not older.exists()
        assert first.log_path.is_file() and second.log_path.is_file()
        assert first.log_path.stat().st_size + second.log_path.stat().st_size <= 15_000
        assert first.summary()['dropped'] + second.summary()['dropped'] > 0
    finally:
        first.close()
        second.close()


def test_failed_managed_export_preserves_existing_file_and_removes_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(DiagnosticLogManager, 'LOG_MAX_BYTES', 1800)
    manager = DiagnosticLogManager(tmp_path)
    try:
        out = tmp_path / 'diagnostics_existing.zip'
        out.write_bytes(b'existing export')
        with pytest.raises(OSError):
            with manager._retention.output(out) as stream:
                stream.write(b'x' * 1000)
                stream.write(b'x' * 1000)
        assert out.read_bytes() == b'existing export'
        assert not list(tmp_path.glob('*_pending_*'))
    finally:
        manager.close()


def test_live_handle_size_and_concurrent_growth_rollback(tmp_path, monkeypatch):
    monkeypatch.setattr(DiagnosticLogManager, 'LOG_MAX_BYTES', 2000)
    manager = DiagnosticLogManager(tmp_path)
    try:
        manager.log('first record')
        before = manager.log_path.read_bytes()
        stream = manager._sink._stream
        original = stream.write
        def backend_and_crash_log(data):
            result = original(data)
            manager.fault_path.write_bytes(b'x' * (2000 - len(before)))
            return result
        monkeypatch.setattr(stream, 'write', backend_and_crash_log)
        manager.log('cannot fit after peer write')
        assert manager.log_path.read_bytes() == before
        assert manager.fault_path.stat().st_size + len(before) == 2000
        assert manager.summary()['dropped'] == 1
    finally:
        manager.close()


def test_package_success_record_cannot_evict_the_package_just_returned(tmp_path, monkeypatch):
    manager = DiagnosticLogManager(tmp_path)
    out = tmp_path / 'diagnostics_requested.zip'
    original_log = manager.log
    def at_capacity(*parts):
        used = sum(p.stat().st_size for p in tmp_path.iterdir() if p.is_file())
        monkeypatch.setattr(manager._retention, 'limit', used)
        manager._retention.prune()
        return original_log(*parts)
    monkeypatch.setattr(manager, 'log', at_capacity)
    try:
        assert manager.build_package(out, context={}) == out
        assert out.is_file()
    finally:
        manager.close()


def test_two_backend_processes_account_for_each_others_open_handles(tmp_path):
    # Keep both files open until all writes finish, including on Windows where
    # directory enumeration may return stale sizes and modification times.
    script = """
import sys
from backend.app.diagnostic_log import DiagnosticLogManager
DiagnosticLogManager.LOG_MAX_BYTES = 30_000
log = DiagnosticLogManager(sys.argv[1])
try:
    print('ready', flush=True)
    input()
    for i in range(100):
        log.log('simultaneous writer', i)
    print('done', flush=True)
    input()
finally:
    log.close()
"""
    args = [sys.executable, '-B', '-c', script, str(tmp_path)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = []
        try:
            for _ in range(2):
                workers.append(subprocess.Popen(args, cwd=Path(__file__).resolve().parents[1],
                                                text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE))
            for process in workers:
                assert pool.submit(process.stdout.readline).result(timeout=15).strip() == 'ready'
            for process in workers:
                process.stdin.write('\n')
                process.stdin.flush()
            for process in workers:
                assert pool.submit(process.stdout.readline).result(timeout=20).strip() == 'done'
            files = list(tmp_path.glob('session_*.jsonl'))
            assert len(files) == 2
            assert 0 < sum(path.stat().st_size for path in files) <= 30_000
            for process in workers:
                process.stdin.write('\n')
                process.stdin.flush()
                assert process.wait(timeout=10) == 0
        finally:
            for process in workers:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=10)
                process.stdin.close()
                process.stdout.close()


def test_failed_external_export_preserves_existing_file(tmp_path):
    manager = DiagnosticLogManager(tmp_path / 'logs')
    destination = tmp_path / 'personal.zip'
    destination.write_bytes(b'previous export')
    try:
        with pytest.raises(OSError):
            with manager._retention.output(destination) as out:
                out.write(b'incomplete')
                raise OSError('disk full')
        assert destination.read_bytes() == b'previous export'
        assert set(tmp_path.iterdir()) == {manager.log_root, destination}
    finally:
        manager.close()
