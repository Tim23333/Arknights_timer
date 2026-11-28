"""ADB root job lifecycle: the worker must always publish a terminal state.

Regression: the root branch returned early without emitting ``completed``, so the
job stayed "running" forever and blocked every later ADB operation.
"""
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QObject

from backend.app.services.adb_selection import AdbSelection


class AdbRootJobTests(unittest.TestCase):
    def setUp(self):
        self.selection = AdbSelection(QObject())
        self.emitted = []
        self.selection.completed.connect(self.emitted.append)

    def tearDown(self):
        self.selection.close()

    @staticmethod
    def job():
        return {'id': 'job-1', 'operation': 'root', 'status': 'running',
                'message': '', 'result': None}

    def test_success_publishes_completion(self):
        with patch('backend.app.services.adb_selection.memcore.request_adb_root',
                   return_value=(True, '已获取 Root 权限')):
            self.selection._read(self.job(), 'adb.exe', '127.0.0.1:16384', threading.Event())
        self.assertEqual(len(self.emitted), 1, 'root job never reported completion')
        published = self.emitted[0]
        self.assertEqual(published['message'], '已获取 Root 权限')
        self.assertTrue(published['result']['adbRoot'])

    def test_worker_launch_failure_finishes_job_and_a_new_job_can_start(self):
        sel = self.selection
        sel.window._enemy_reader = SimpleNamespace(mc=SimpleNamespace(adb_path='', adb_serial=''))
        with patch.object(threading.Thread, 'start', side_effect=RuntimeError('private-path')), self.assertLogs(
                'backend.app.services.adb_selection', level='WARNING') as logs:
            job = sel.start('devices', {})
        self.assertEqual((job['status'], job['code']), ('error', 'UI.CALLBACK_FAILED'))
        self.assertNotIn('private-path', job['message'] + '\n'.join(logs.output))
        with patch.object(threading.Thread, 'start'):
            following = sel.start('devices', {})
        self.assertNotEqual(following['id'], job['id'])

    def test_closing_selection_cancels_a_pollable_job_and_ignores_late_completion(self):
        sel = self.selection
        sel._job = self.job()
        sel.close()
        sel._complete({**self.job(), 'result': {}})
        self.assertEqual(sel.snapshot('job-1')['status'], 'cancelled')

    def test_backend_picker_request_finishes_without_leaving_selection_busy(self):
        sel = self.selection
        sel.window._enemy_reader = SimpleNamespace(mc=SimpleNamespace(adb_path='', adb_serial=''))
        job = sel.start('browse', {})
        self.assertEqual(job['status'], 'done')
        self.assertTrue(job['result']['requiresNativePicker'])
        self.assertFalse(sel.switching)


    def test_failure_publishes_the_reason(self):
        with patch('backend.app.services.adb_selection.memcore.request_adb_root',
                   return_value=(False, '该模拟器不允许 adb root')):
            self.selection._read(self.job(), 'adb.exe', '127.0.0.1:16384', threading.Event())
        self.assertEqual(len(self.emitted), 1)
        self.assertIn('adb root', self.emitted[0]['error'])

    def test_cancel_prevents_publication(self):
        cancel = threading.Event()
        cancel.set()
        with patch('backend.app.services.adb_selection.memcore.request_adb_root',
                   return_value=(True, '已获取 Root 权限')):
            self.selection._read(self.job(), 'adb.exe', '127.0.0.1:16384', cancel)
        self.assertEqual(self.emitted, [])

    def test_unexpected_worker_error_reaches_the_pollable_result_without_raw_device_detail(self):
        job = self.job()
        self.selection._job = job.copy()
        with patch('backend.app.services.adb_selection.memcore.request_adb_root',
                   side_effect=OSError('private-device-path')), self.assertLogs(
                       'backend.app.services.adb_selection', level='WARNING') as logs:
            self.selection._read(job, 'adb.exe', 'test-device', threading.Event())
            self.selection._complete(self.emitted[0])
        result = self.selection.snapshot(job['id'])
        self.assertEqual(result['status'], 'error')
        self.assertEqual(result['code'], 'ADB.PROBE_FAILED')
        self.assertNotIn('private-device-path', result['message'])
        self.assertNotIn('private-device-path', '\n'.join(logs.output))

    def test_reconnect_failure_preserves_successful_root_and_identifies_the_callback(self):
        job = {**self.job(), 'result': {'adbRoot': True}, 'message': '已获取 Root'}
        self.selection._job = self.job()
        with patch.object(self.selection.window, '_sync_garrison_device', create=True,
                          side_effect=RuntimeError('private-detail')), self.assertLogs(
                              'backend.app.services.adb_selection', level='WARNING') as logs:
            self.selection._complete(job)
        result = self.selection.snapshot(job['id'])
        self.assertTrue(result['result']['adbRoot'])
        self.assertEqual(logs.records[0].code, 'UI.CALLBACK_FAILED')
        self.assertNotIn('private-detail', '\n'.join(logs.output))

    def test_apply_callback_failure_restores_auto_refresh_and_finishes_job(self):
        sel = self.selection
        job = {**self.job(), 'operation': 'apply', 'result': {}}
        sel._job = job.copy()
        sel._epoch = 0
        sel.window._auto_refresh_enabled = True
        sel.window._auto_refresh_wait_gen = sel.window._stage_reset_wait_gen = 0
        with patch.object(sel.window, '_adb_scan_is_running', create=True, return_value=False), patch.object(
                sel.window, '_cache_current_deploy', create=True, side_effect=RuntimeError('private detail')):
            sel._complete(job)
        result = sel.snapshot(job['id'])
        self.assertEqual((result['status'], result['code']), ('error', 'UI.CALLBACK_FAILED'))
        self.assertTrue(sel.window._auto_refresh_enabled)
        self.assertIsNone(sel._resume_auto)


if __name__ == '__main__':
    unittest.main()
