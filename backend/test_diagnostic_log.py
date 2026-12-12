# -*- coding: utf-8 -*-
import os
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from backend.app.diagnostic_log import DiagnosticLogManager
from backend.app.version import VERSION_LABEL


class DiagnosticLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_package_contains_session_and_runtime_context(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = DiagnosticLogManager(temp_dir)
            manager.set_context_provider(lambda: {
                'adb_path': '',
                'adb_serial': '127.0.0.1:16384',
                'reader': {'resolved_ids': 3, 'resolved_attributes': 2},
            })
            manager.log('测试诊断行', 123)
            output = manager.build_package(Path(temp_dir) / 'diagnostics.zip')
            manager.close()

            self.assertTrue(output.is_file())
            with zipfile.ZipFile(output) as archive:
                self.assertTrue(
                    {'session.log', 'diagnostics.txt', 'runtime_context.json'}
                    .issubset(set(archive.namelist())))
                session = archive.read('session.log').decode('utf-8')
                report = archive.read('diagnostics.txt').decode('utf-8')
                context = archive.read('runtime_context.json').decode('utf-8')
            self.assertIn('测试诊断行 123', session)
            self.assertIn(
                f'微风的工具包 {VERSION_LABEL} 诊断信息', report)
            self.assertIn('resolved_ids', context)

    def test_log_subscriber_can_disconnect_and_reconnect_without_losing_history(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = DiagnosticLogManager(temp_dir)
            manager.log('窗口启动前日志')
            visible = []
            manager.line_added.connect(visible.append)
            manager.log('第一条订阅日志')
            manager.line_added.disconnect(visible.append)
            manager.log('窗口隐藏后日志')
            self.assertEqual(len(visible), 1)
            self.assertIn('窗口隐藏后日志', '\n'.join(manager.snapshot_lines()))
            manager.close()
            manager.close()


    def test_sequence_stays_contiguous_when_stdlib_logging_is_mixed_in(self):
        """桥接记录必须进同一个环形缓冲，否则界面里的序号会空洞。"""
        import logging
        with tempfile.TemporaryDirectory() as temp_dir:
            manager = DiagnosticLogManager(temp_dir)
            manager.log('一')
            logging.getLogger('core.emulator.enemy_health.memcore').warning('二')
            manager.emit('info', 'app.log', '三')
            page = manager.snapshot()
            manager.close()

        seqs = [item['seq'] for item in page['items']]
        self.assertEqual(seqs, list(range(seqs[0], seqs[0] + len(seqs))))
        self.assertEqual(len(seqs), 3)
        self.assertIn('二', page['items'][1]['text'])

    def test_old_logs_are_pruned_on_startup(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            old_files = [
                root / 'session_20000101_000000_1.log',
                root / 'fault_20000101_000000_1.log',
                root / '微风的工具包_v9.9.9_diagnostics_20000101_000000.zip',
                root / 'ArknightsTimeline_v9.9.9_diagnostics_20000101_000000.zip',
            ]
            recent = root / 'session_20990101_000000_2.log'
            for path in (*old_files, recent):
                path.write_text('x', encoding='utf-8')
            old_time = time.time() - 30 * 86400
            for path in old_files:
                os.utime(path, (old_time, old_time))

            manager = DiagnosticLogManager(temp_dir)
            manager.close()

            for path in old_files:
                self.assertFalse(path.exists(), path.name)
            self.assertTrue(recent.exists())

    def test_export_service_bounds_workers_and_captures_context_on_owner_thread(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from backend.app.services.runtime_diagnostics import RuntimeDiagnostics
        from backend.app.toast import ToastManager
        with tempfile.TemporaryDirectory() as directory:
            manager = DiagnosticLogManager(directory)
            entered, release = threading.Event(), threading.Event()
            contexts, calls = [], []
            owner_thread = threading.get_ident()
            owner = SimpleNamespace(_diagnostic_logger=manager, _toast=ToastManager(),
                _diagnostic_context=lambda: contexts.append(threading.get_ident()) or {'test': True})
            service = RuntimeDiagnostics(owner)
            contexts.clear()
            def build(path, *, context=None):
                calls.append((context, threading.get_ident()))
                entered.set()
                release.wait(1)
                return Path(directory) / 'result.zip'
            try:
                with patch.object(manager, 'build_package', build):
                    job = service.command('logs-export', {})
                    self.assertTrue(entered.wait(1))
                    with self.assertRaises(ValueError):
                        service.command('logs-environment', {})
                    self.assertEqual(calls[0][0], {'test': True})
                    self.assertNotEqual(calls[0][1], owner_thread)
                    self.assertTrue(all(thread == owner_thread for thread in contexts))
                    release.set()
                    deadline = time.monotonic() + 2
                    while service.command('logs-job', {'id': job['id']})['status'] == 'running' and time.monotonic() < deadline:
                        self.app.processEvents()
                        time.sleep(.005)
                    self.assertEqual(service.command('logs-job', {'id': job['id']})['status'], 'done')
            finally:
                release.set()
                service.close()
                manager.close()


    def test_report_only_includes_recognized_launch_modes(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            manager = DiagnosticLogManager(directory)
            try:
                with patch('sys.argv', ['app.exe', '--webui', '--desktop-host',
                                        'https://example.test/?token=canary-private', '--custom=canary-private']):
                    report = manager.diagnostic_report({})
                    self.assertIn('--desktop-host', report)
                    self.assertIn('--webui', report)
                    self.assertNotIn('canary-private', report)
            finally:
                manager.close()


if __name__ == '__main__':
    unittest.main()
