"""Emulator-absence handling: waiting state + bounded 3 minute listening window.

Regression for the reported bug: Timeline started before the emulator used to be
reported as a read failure. Absence must open the listening window, keep the
public state as waiting with a countdown, and only escalate after 3 minutes.
"""
import unittest

from backend.app.services.device_watch import (
    LISTEN_POLL_SECONDS, RETRY_SECONDS, WINDOW_SECONDS, EmulatorWatch,
    looks_absent,
)
from backend.app.services.engine_errors import classify_failure
from backend.app.services.garrison_capture import capture_meta


class LooksAbsentTests(unittest.TestCase):
    def test_memcore_absence_messages_are_recognized(self):
        for message in ('ADB 目标 127.0.0.1:16384 不在线；当前设备: 无',
                        'ADB 未发现在线模拟器；请在“选择 ADB”中选择与 MAA 相同的连接地址',
                        "error: device '127.0.0.1:16384' not found",
                        'cannot connect to 127.0.0.1:16384: 由于目标计算机积极拒绝，无法连接。',
                        'device offline', 'Connection refused'):
            self.assertTrue(looks_absent(message), message)

    def test_other_failures_do_not_open_the_window(self):
        for message in ('缺少卫戍私有内存服务，请先构建设备端程序',
                        'area grid set bounds',
                        '卫戍内存会话已取消', ''):
            self.assertFalse(looks_absent(message), message)


class WatchWindowTests(unittest.TestCase):
    def make(self):
        now = [0.0]
        return EmulatorWatch(clock=lambda: now[0]), now

    def test_absence_starts_a_three_minute_window(self):
        watch, now = self.make()
        status = watch.observe_failure('ADB 目标 127.0.0.1:16384 不在线')
        self.assertTrue(status.listening)
        self.assertAlmostEqual(status.remaining, WINDOW_SECONDS)
        self.assertEqual(status.seconds_left, 180)

    def test_countdown_does_not_restart_on_repeated_failures(self):
        watch, now = self.make()
        watch.observe_failure('不在线')
        now[0] = 30.0
        status = watch.observe_failure('不在线')
        self.assertAlmostEqual(status.remaining, WINDOW_SECONDS - 30.0)

    def test_window_expires_and_becomes_actionable(self):
        watch, now = self.make()
        watch.observe_failure('不在线')
        now[0] = WINDOW_SECONDS + 1
        status = watch.observe_failure('不在线')
        self.assertFalse(status.listening)
        self.assertTrue(status.expired)
        self.assertEqual(status.seconds_left, 0)

    def test_success_resets_the_window(self):
        watch, now = self.make()
        watch.observe_failure('不在线')
        watch.observe_success()
        self.assertFalse(watch.active)
        status = watch.status()
        self.assertFalse(status.engaged)

    def test_expiry_closes_the_active_window(self):
        watch, now = self.make()
        watch.observe_failure('不在线')
        self.assertTrue(watch.active)
        now[0] = WINDOW_SECONDS + 1
        self.assertFalse(watch.active, 'expired window must not keep listening')

    def test_non_absence_failure_never_engages_the_watch(self):
        watch, now = self.make()
        status = watch.observe_failure('area grid set bounds')
        self.assertFalse(status.engaged)
        self.assertFalse(watch.active)

    def test_non_absence_failure_does_not_reuse_an_open_window(self):
        """监听到一半设备上线但缺 Root：必须立刻转为真正的错误，不能继续报等待。"""
        watch, now = self.make()
        watch.observe_failure('ADB 目标 127.0.0.1:16384 不在线')
        self.assertTrue(watch.active)
        now[0] = 10.0
        status = watch.observe_failure('adbd 以 UID 2000 运行')
        self.assertFalse(status.listening)
        self.assertFalse(status.expired)
        self.assertTrue(status.engaged)
        self.assertFalse(watch.active)
        self.assertEqual(watch.poll_delay(), RETRY_SECONDS)

    def test_poll_cadence_is_fast_while_listening_and_slow_after(self):
        watch, now = self.make()
        self.assertEqual(watch.poll_delay(), RETRY_SECONDS)
        watch.observe_failure('不在线')
        self.assertLessEqual(watch.poll_delay(), LISTEN_POLL_SECONDS)
        now[0] = WINDOW_SECONDS + 5
        self.assertEqual(watch.poll_delay(), RETRY_SECONDS)


class AbsenceClassificationTests(unittest.TestCase):
    def test_absence_messages_map_to_the_dedicated_code(self):
        for message in ('ADB 目标 127.0.0.1:16384 不在线；当前设备: 无',
                        'ADB 未发现在线模拟器',
                        "device '127.0.0.1:16384' not found",
                        'cannot connect to 127.0.0.1:16384'):
            self.assertEqual(classify_failure(message), 'ADB.EMULATOR_NOT_RUNNING', message)

    def test_absence_code_keeps_waiting_state_and_compat_reason(self):
        meta = capture_meta('waiting', 'device_not_running',
                            'ADB.EMULATOR_NOT_RUNNING', extra={'listenSecondsLeft': 42})
        self.assertEqual(meta['collectionState'], 'waiting')
        self.assertEqual(meta['reason'], 'device_not_running')
        self.assertEqual(meta['code'], 'ADB.EMULATOR_NOT_RUNNING')
        self.assertEqual(meta['listenSecondsLeft'], 42)

    def test_reason_alone_derives_the_same_code(self):
        meta = capture_meta('waiting', 'device_not_running')
        self.assertEqual(meta['code'], 'ADB.EMULATOR_NOT_RUNNING')

    def test_extra_cannot_override_reserved_meta_keys(self):
        meta = capture_meta('waiting', 'device_not_running',
                            extra={'collectionState': 'current', 'code': 'X.Y'})
        self.assertEqual(meta['collectionState'], 'waiting')
        self.assertEqual(meta['code'], 'ADB.EMULATOR_NOT_RUNNING')


if __name__ == '__main__':
    unittest.main()
