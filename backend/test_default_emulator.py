"""Default-emulator discovery: absence parsing and default-address listening.

Regression for the reported sequence "Timeline started first, then the emulator":
the watcher must scan Timeline's known emulator addresses (not only the stale
configured one), and adb's "not found" error must never be read as an online
device.
"""
import unittest
from unittest.mock import patch

from core.emulator.enemy_health.memcore import KNOWN_MUMU_SERIALS, parse_adb_state, probe_default_emulators


class ParseAdbStateTests(unittest.TestCase):
    def test_online_device(self):
        self.assertEqual(parse_adb_state('device\n'), 'device')
        self.assertEqual(parse_adb_state('* daemon started successfully *\ndevice\n'), 'device')
        self.assertEqual(parse_adb_state('device still authorizing'), 'absent')

    def test_not_found_error_is_not_an_online_device(self):
        # 关键回归：错误文本里含 "device"，过去被误判成在线。
        self.assertEqual(parse_adb_state("error: device '127.0.0.1:16384' not found"), 'absent')

    def test_connection_refused_is_absent(self):
        self.assertEqual(parse_adb_state('cannot connect to 127.0.0.1:16384: 由于目标计算机积极拒绝'), 'absent')
        self.assertEqual(parse_adb_state('Connection refused'), 'absent')

    def test_offline_and_unauthorized_are_not_ready(self):
        for text in ('offline', 'device offline', 'unauthorized'):
            self.assertEqual(parse_adb_state(text), 'offline', text)

    def test_empty_output_is_absent(self):
        self.assertEqual(parse_adb_state(''), 'absent')
        self.assertEqual(parse_adb_state(None), 'absent')


class DefaultEmulatorProbeTests(unittest.TestCase):
    def setUp(self):
        self.adb = 'adb.exe'
        self.patch_exists = patch('core.emulator.enemy_health.memcore.os.path.isfile', return_value=True)
        self.patch_run = patch('core.emulator.enemy_health.memcore.subprocess.run')
        self.patch_exists.start()
        self.run_mock = self.patch_run.start()

    def tearDown(self):
        self.patch_run.stop()
        self.patch_exists.stop()

    def test_preferred_serial_wins_when_online(self):
        rows = [{'serial': '127.0.0.1:16384', 'state': 'device'},
                {'serial': '127.0.0.1:16416', 'state': 'device'}]
        with patch('core.emulator.enemy_health.memcore.query_adb_devices', return_value=rows):
            found = probe_default_emulators(self.adb, preferred='127.0.0.1:16416')
        self.assertEqual(found, '127.0.0.1:16416')

    def test_unrelated_online_device_is_never_adopted(self):
        rows = [{'serial': 'usb-device', 'state': 'device'}]
        with patch('core.emulator.enemy_health.memcore.query_adb_devices', return_value=rows):
            self.assertIsNone(probe_default_emulators(self.adb))
            rows.append({'serial': KNOWN_MUMU_SERIALS[0], 'state': 'device'})
            self.assertEqual(probe_default_emulators(self.adb), KNOWN_MUMU_SERIALS[0])
            self.assertEqual(probe_default_emulators(self.adb, preferred='usb-device'), 'usb-device')

    def test_other_default_address_is_adopted(self):
        rows = [{'serial': '127.0.0.1:16416', 'state': 'device'}]
        with patch('core.emulator.enemy_health.memcore.query_adb_devices', return_value=rows):
            found = probe_default_emulators(self.adb, preferred='127.0.0.1:16384')
        self.assertEqual(found, '127.0.0.1:16416', 'stale configured serial must not block adoption')

    def test_no_online_device_returns_none(self):
        with patch('core.emulator.enemy_health.memcore.query_adb_devices', return_value=[]):
            self.assertIsNone(probe_default_emulators(self.adb))

    def test_known_ports_are_actually_tried(self):
        with patch('core.emulator.enemy_health.memcore.query_adb_devices', return_value=[]):
            probe_default_emulators(self.adb)
        tried = [call.args[0][2] for call in self.run_mock.call_args_list if len(call.args) > 0
                 and isinstance(call.args[0], list) and call.args[0][1] == 'connect']
        for serial in KNOWN_MUMU_SERIALS:
            self.assertIn(serial, tried)

    def test_missing_adb_returns_none_without_scanning(self):
        with patch('core.emulator.enemy_health.memcore.os.path.isfile', return_value=False):
            self.assertIsNone(probe_default_emulators(self.adb))
        self.run_mock.assert_not_called()


if __name__ == '__main__':
    unittest.main()
