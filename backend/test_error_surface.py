"""GAR-04 contract: root-missing is a code, not a generic read failure.

Covers the four places the new error model touches: the transport that detects
the missing root, the snapshot meta that carries the code, the bubble notifier
that must stay quiet on repeats, and the health endpoint operators query.
"""
import json
import threading
import unittest
from urllib.request import urlopen

from backend.app.errors import DeviceError
from backend.app.services.error_notice import ErrorNotifier
from backend.app.services.garrison_capture import capture_meta
from backend.app.services.garrison_transport import GarrisonMemory
from backend.app.services.webui_server import WebUiServer


class _FakeToast:
    def __init__(self):
        self.items = []

    def show(self, text, level='info', semantic='', title='', duration=None, *, code=None, modes=None):
        self.items.append({'text': text, 'level': level, 'semantic': semantic, 'code': code, 'modes': modes})
        return None


class RootDetectionTests(unittest.TestCase):
    def test_root_missing_raises_typed_error_without_restarting_adbd(self):
        memory = object.__new__(GarrisonMemory)
        memory.adb_serial = '127.0.0.1:16416'
        calls = []

        def shell(command, timeout=5):
            calls.append(command)
            return '2000\n'

        memory.shell = shell
        with self.assertRaises(DeviceError) as raised:
            memory._ensure_root()
        error = raised.exception
        self.assertEqual(error.code, 'ADB.ROOT_MISSING')
        self.assertEqual(error.state, 'unavailable')
        self.assertTrue(error.retryable)
        self.assertEqual(calls, ['id -u'], 'must never run adb root implicitly')
        self.assertEqual(error.context['uid'], '2000')

    def test_root_present_passes_and_still_does_not_restart(self):
        memory = object.__new__(GarrisonMemory)
        memory.adb_serial = '127.0.0.1:16416'
        calls = []
        memory.shell = lambda command, timeout=5: (calls.append(command), '0\n')[1]
        memory._ensure_root()
        self.assertEqual(calls, ['id -u'])


class CaptureMetaTests(unittest.TestCase):
    def test_legacy_reason_keeps_value_and_gains_code(self):
        meta = capture_meta('unavailable', 'read_failed')
        self.assertEqual(meta['reason'], 'read_failed')
        self.assertEqual(meta['code'], 'CAPTURE.READ_FAILED')

    def test_explicit_code_wins_for_typed_failures(self):
        meta = capture_meta('unavailable', 'read_failed', 'ADB.ROOT_MISSING')
        self.assertEqual(meta['reason'], 'read_failed')
        self.assertEqual(meta['code'], 'ADB.ROOT_MISSING')

    def test_active_snapshot_has_no_code(self):
        meta = capture_meta('current', None, observed='2026-11-22T13:00:00+08:00')
        self.assertIsNone(meta['code'])
        self.assertIsNone(meta['reason'])

    def test_unknown_reason_does_not_invent_a_code(self):
        meta = capture_meta('unavailable', 'brand_new_reason')
        self.assertIsNone(meta['code'])


class ErrorNotifierTests(unittest.TestCase):
    def test_one_bubble_per_code_inside_cooldown(self):
        from backend.app.errors import spec_for
        toast = _FakeToast()
        now = [0.0]
        notifier = ErrorNotifier(toast, cooldown=90.0, clock=lambda: now[0])
        self.assertTrue(notifier.notify('ADB.ROOT_MISSING'))
        self.assertFalse(notifier.notify('ADB.ROOT_MISSING'))
        self.assertEqual(len(toast.items), 1)
        self.assertEqual(toast.items[0]['text'], spec_for('ADB.ROOT_MISSING').label)
        self.assertEqual(toast.items[0]['level'], 'error')

    def test_bubble_carries_no_code_stack_or_hint(self):
        """气泡只讲结论；码、堆栈与处置细节留在面板和日志里。"""
        from backend.app.errors import spec_for
        toast = _FakeToast()
        notifier = ErrorNotifier(toast, clock=lambda: 0.0)
        for code in ('ENGINE.WORKER_CRASH_LOOP', 'ADB.ROOT_MISSING',
                     'CONTRACT.SCHEMA_INVALID', 'DATA.OFFSETS_MISMATCH'):
            toast.items.clear()
            notifier._last.clear()
            self.assertTrue(notifier.notify(code), code)
            text = toast.items[0]['text']
            spec = spec_for(code)
            self.assertNotIn('\n', text, code)
            self.assertNotIn(code, text, code)
            self.assertEqual(text, spec.label)
            self.assertNotIn(spec.hint, text, code)
            self.assertEqual(toast.items[0]['code'], code)

    def test_recovery_keeps_the_scope_of_the_failure(self):
        from backend.app.event_scope import event_scope

        toast = _FakeToast()
        notifier = ErrorNotifier(toast)
        with event_scope('roguelike'):
            notifier.notify('CAPTURE.READ_FAILED')
        with event_scope('overview'):
            notifier.resolve()
        self.assertEqual([item['modes'] for item in toast.items], [('roguelike',), ('roguelike',)])

    def test_every_public_label_is_bubble_sized(self):
        from backend.app.errors import SPECS
        for spec in SPECS:
            if not spec.public:
                continue
            self.assertLessEqual(len(spec.label), 14, spec.code)
            self.assertNotIn('；', spec.label, spec.code)
            self.assertNotIn('\n', spec.label, spec.code)

    def test_info_level_status_never_becomes_a_bubble(self):
        """等待类状态（进入对局、载入中）只进面板和日志，不打扰用户。"""
        toast = _FakeToast()
        notifier = ErrorNotifier(toast, clock=lambda: 0.0)
        for code in ('CAPTURE.NOT_IN_MATCH', 'CAPTURE.SCENE_PENDING',
                     'CAPTURE.SCENE_FINISHED', 'CAPTURE.NOT_COLLECTED'):
            self.assertFalse(notifier.notify(code), code)
        self.assertEqual(toast.items, [])

    def test_warn_and_error_codes_still_bubble(self):
        toast = _FakeToast()
        notifier = ErrorNotifier(toast, clock=lambda: 0.0)
        self.assertTrue(notifier.notify('ADB.ROOT_MISSING'))
        self.assertFalse(notifier.notify('CAPTURE.FRAME_INCONSISTENT'))
        self.assertTrue(notifier.notify('CAPTURE.READ_TIMEOUT'))
        self.assertEqual(len(toast.items), 2)

    def test_detail_read_failure_never_becomes_a_bubble(self):
        from backend.app.event_scope import EVENT_SCOPES

        toast = _FakeToast()
        notifier = ErrorNotifier(toast)
        for scope in EVENT_SCOPES:
            self.assertFalse(notifier.notify('CAPTURE.DETAIL_READ_FAILED', modes=(scope,)), scope)
        self.assertEqual(toast.items, [])

    def test_recovery_is_announced_once_after_an_error(self):
        toast = _FakeToast()
        notifier = ErrorNotifier(toast, clock=lambda: 0.0)
        notifier.notify('ADB.ROOT_MISSING')
        self.assertTrue(notifier.resolve())
        self.assertFalse(notifier.resolve())
        self.assertEqual('已恢复正常', toast.items[-1]['text'])
        self.assertTrue(notifier.notify('ADB.ROOT_MISSING'))

    def test_new_target_or_verified_recovery_allows_same_code_again(self):
        toast = _FakeToast()
        notifier = ErrorNotifier(toast, clock=lambda: 0.0)
        notifier.notify('ADB.ROOT_MISSING')
        notifier.notify('ADB.DEVICE_OFFLINE')
        notifier.reset()
        self.assertFalse(notifier.resolve())
        self.assertTrue(notifier.notify('ADB.ROOT_MISSING'))
        self.assertTrue(notifier.notify('ADB.DEVICE_OFFLINE'))

    def test_warn_codes_do_not_announce_recovery(self):
        toast = _FakeToast()
        notifier = ErrorNotifier(toast, clock=lambda: 0.0)
        notifier.notify('CAPTURE.FRAME_INCONSISTENT')
        self.assertFalse(notifier.resolve())

    def test_notifier_survives_a_toast_manager_that_raises(self):
        class Broken:
            def show(self, *args, **kwargs):
                raise RuntimeError('bubble backend down')
        notifier = ErrorNotifier(Broken(), clock=lambda: 0.0)
        with self.assertRaises(RuntimeError):
            notifier.notify('ADB.ROOT_MISSING')


class HealthEndpointTests(unittest.TestCase):
    def setUp(self):
        self.payload = {'status': 'degraded', 'errors': [{'code': 'ADB.ROOT_MISSING', 'count': 2}]}
        self.server = WebUiServer(lambda: {}, lambda: {}, lambda *_: {}, lambda *_: {},
                                  lambda *_: '', health=lambda: self.payload)
        self.url = self.server.start()

    def tearDown(self):
        self.server.stop()

    def test_health_reports_codes_without_touching_the_device(self):
        with urlopen(self.url + 'api/health', timeout=5) as response:
            body = json.loads(response.read().decode('utf-8'))
        self.assertEqual(body['status'], 'degraded')
        self.assertEqual(body['errors'][0]['code'], 'ADB.ROOT_MISSING')

    def test_state_still_served_when_health_is_default(self):
        plain = WebUiServer(lambda: {'ok': True}, lambda: {}, lambda *_: {}, lambda *_: {},
                            lambda *_: '')
        url = plain.start()
        try:
            with urlopen(url + 'api/health', timeout=5) as response:
                self.assertEqual(json.loads(response.read().decode('utf-8')), {'status': 'ok'})
        finally:
            plain.stop()


if __name__ == '__main__':
    unittest.main()
