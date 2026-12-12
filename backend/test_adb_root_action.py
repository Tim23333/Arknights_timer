"""Explicit ADB root action: parse outcomes and verify the escalated session.

Timeline never restarts adbd on its own (that breaks sibling engines sharing the
device); the user triggers it from "选择 ADB → 获取 Root". These tests pin the
output parsing and the success/failure contract of that one action.
"""
import subprocess
import unittest
from unittest.mock import patch

from core.emulator.enemy_health.memcore import parse_adb_root_output, request_adb_root


def test_passive_root_probe_distinguishes_unknown_uid_from_denied(tmp_path, monkeypatch):
    from core.emulator.enemy_health.memcore import probe_adb_root
    adb = tmp_path / 'adb.exe'
    adb.touch()
    for response, expected in [(b'error: closed', None), (b'', None), (b'2000\n', False), (b'0\n', True)]:
        monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: result(response))
        assert probe_adb_root(str(adb), 'local') is expected


def result(stdout=b'', returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, b'')


class ParseAdbRootTests(unittest.TestCase):
    def test_restarted_and_already_are_recognised(self):
        self.assertEqual(parse_adb_root_output('restarting adbd as root'), 'restarted')
        self.assertEqual(parse_adb_root_output('adbd is already running as root'), 'already')

    def test_production_builds_are_reported_as_unsupported(self):
        self.assertEqual(
            parse_adb_root_output('adbd cannot run as root in production builds'),
            'unsupported')

    def test_unknown_output_stays_unknown(self):
        self.assertEqual(parse_adb_root_output(''), 'unknown')
        self.assertEqual(parse_adb_root_output('error: no devices/emulators found'), 'unknown')


class RequestAdbRootTests(unittest.TestCase):
    def setUp(self):
        self.exists = patch('core.emulator.enemy_health.memcore.os.path.isfile', return_value=True)
        self.exists.start()

    def tearDown(self):
        self.exists.stop()

    def test_restart_then_uid_zero_reports_success(self):
        calls = [result(b'restarting adbd as root\n'), result(b''), result(b'0\n')]
        with patch('core.emulator.enemy_health.memcore.subprocess.run', side_effect=calls):
            ok, message = request_adb_root('adb.exe', '127.0.0.1:16384', timeout=2)
        self.assertTrue(ok)
        self.assertIn('Root', message)

    def test_already_root_is_not_an_error(self):
        calls = [result(b'adbd is already running as root\n'), result(b''), result(b'0\n')]
        with patch('core.emulator.enemy_health.memcore.subprocess.run', side_effect=calls):
            ok, message = request_adb_root('adb.exe', '127.0.0.1:16384', timeout=2)
        self.assertTrue(ok)
        self.assertIn('已经', message)

    def test_failed_confirmation_cannot_report_root_from_partial_stdout(self):
        calls = [result(b'restarting adbd as root'), result(), result(b'0', returncode=1)]
        with patch('core.emulator.enemy_health.memcore.subprocess.run', side_effect=calls), \
             patch('core.emulator.enemy_health.memcore.time.monotonic', side_effect=[0, 0, 5]), \
             patch('core.emulator.enemy_health.memcore.time.sleep'):
            ok, _ = request_adb_root('adb.exe', 'local', timeout=2)
        self.assertFalse(ok)

    def test_unsupported_build_points_at_the_mumu_setting(self):
        calls = [result(b'adbd cannot run as root in production builds\n')]
        with patch('core.emulator.enemy_health.memcore.subprocess.run', side_effect=calls):
            ok, message = request_adb_root('adb.exe', '127.0.0.1:16384', timeout=2)
        self.assertFalse(ok)
        self.assertIn('MuMu', message)

    def test_missing_adb_or_serial_is_rejected_without_running_anything(self):
        with patch('core.emulator.enemy_health.memcore.subprocess.run') as run:
            self.assertFalse(request_adb_root('', '127.0.0.1:16384')[0])
            self.assertFalse(request_adb_root('adb.exe', '')[0])
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
