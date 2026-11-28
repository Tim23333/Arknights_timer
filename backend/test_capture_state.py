"""P2 contract: one decision point turns failures into states and codes.

The capture loop must not let two layers interpret the same failure differently.
These tests pin the translation (``outcome_for``) and the transition record that
makes state changes auditable in the structured log.
"""
import unittest

from backend.app.errors import DeviceError
from backend.app.services.garrison_capture import (
    CaptureOutcome, capture_meta, classify_sample_error, outcome_for, transition_of,
)


class OutcomeTests(unittest.TestCase):
    def test_typed_error_keeps_its_code_and_retryability(self):
        outcome = outcome_for(DeviceError('ADB.ROOT_MISSING', uid='2000'))
        self.assertEqual(outcome.state, 'unavailable')
        self.assertEqual(outcome.reason, 'read_failed', 'legacy reason must not change')
        self.assertEqual(outcome.code, 'ADB.ROOT_MISSING')
        self.assertTrue(outcome.retry)

    def test_untyped_error_uses_the_classifier(self):
        outcome = outcome_for(RuntimeError('缺少卫戍私有内存服务，请先构建设备端程序'))
        self.assertEqual(outcome.code, 'ENGINE.BINARY_MISSING')
        self.assertEqual(outcome.reason, 'read_failed')

    def test_unknown_error_falls_back_to_read_failed_code(self):
        self.assertEqual(outcome_for(RuntimeError('???')).code, 'CAPTURE.READ_FAILED')

    def test_scene_pending_is_a_waiting_state_not_a_failure(self):
        outcome = outcome_for(RuntimeError('empty binding'))
        self.assertEqual(outcome.code, 'CAPTURE.SCENE_PENDING')
        self.assertEqual(outcome.state, 'waiting')
        self.assertEqual(outcome.reason, 'scene_pending')
        self.assertTrue(outcome.retry)

    def test_repeated_crashes_switch_to_a_long_backoff(self):
        outcome = outcome_for(RuntimeError('boom'), failure_streak=3)
        self.assertEqual(outcome.code, 'ENGINE.WORKER_CRASH_LOOP')
        self.assertFalse(outcome.retry)
        self.assertGreater(outcome.delay, 20.0)

    def test_crash_loop_code_never_short_cycles(self):
        outcome = outcome_for(RuntimeError('boom'), failure_streak=9)
        self.assertEqual(outcome.delay, 300.0)

    def test_non_retryable_catalog_codes_are_reported_as_such(self):
        outcome = outcome_for(RuntimeError('卫戍私有内存服务不支持该 Android 架构'))
        self.assertEqual(outcome.code, 'ENGINE.ARCH_UNSUPPORTED')
        self.assertFalse(outcome.retry)
        self.assertEqual(outcome.delay, 20.0, 'still retried slowly: the device can be switched')


class SampleErrorTests(unittest.TestCase):
    """回归：切场瞬间的单次绑定错误曾被直接写成"版本不匹配"（现已取消该核验）。"""

    def test_transient_binding_error_is_scene_pending(self):
        reason, code = classify_sample_error('empty binding', False)
        self.assertEqual((reason, code), ('scene_pending', 'CAPTURE.SCENE_PENDING'))

    def test_persistent_binding_error_falls_back_to_generic_read_failure(self):
        reason, code = classify_sample_error('empty binding', True)
        self.assertEqual((reason, code), ('read_failed', 'CAPTURE.READ_FAILED'))

    def test_offset_messages_are_transient_not_version_claims(self):
        reason, code = classify_sample_error('offset mismatch in generated_offsets', False)
        self.assertEqual((reason, code), ('scene_pending', 'CAPTURE.SCENE_PENDING'))

    def test_unrelated_error_stays_read_failed(self):
        self.assertEqual(classify_sample_error('boom', False), ('read_failed', 'CAPTURE.READ_FAILED'))

    def test_escalation_window_is_seconds_not_attempts(self):
        from backend.app.services import garrison_capture
        self.assertGreaterEqual(garrison_capture._SCENE_PENDING_ESCALATE_SECONDS, 3.0)


class TransitionTests(unittest.TestCase):
    def test_same_state_and_code_is_not_a_transition(self):
        before = {'meta': capture_meta('unavailable', 'read_failed', 'ADB.ROOT_MISSING')}
        after = {'meta': capture_meta('unavailable', 'read_failed', 'ADB.ROOT_MISSING')}
        self.assertIsNone(transition_of(before, after))

    def test_code_change_is_a_transition(self):
        before = {'meta': capture_meta('unavailable', 'read_failed', 'ADB.ROOT_MISSING')}
        after = {'meta': capture_meta('unavailable', 'read_failed', 'CAPTURE.READ_FAILED')}
        self.assertEqual(transition_of(before, after),
                         ('unavailable', 'ADB.ROOT_MISSING', 'unavailable', 'CAPTURE.READ_FAILED'))

    def test_recovery_is_a_transition(self):
        before = {'meta': capture_meta('unavailable', 'read_failed')}
        after = {'meta': capture_meta('current', None)}
        self.assertEqual(transition_of(before, after), ('unavailable', 'CAPTURE.READ_FAILED', 'current', None))

    def test_missing_meta_does_not_crash(self):
        self.assertEqual(transition_of({}, {'meta': capture_meta('waiting', 'engine_missing')}),
                         ('unknown', None, 'waiting', 'ENGINE.BINARY_MISSING'))


def test_protocol_worker_failure_is_visible_without_a_live_device():
    from backend.app.services.garrison_protocol_capture import GarrisonProtocolCapture

    def fail(target, *, tool):
        raise RuntimeError('collector unavailable')

    protocol = GarrisonProtocolCapture(lambda: (None, None), capture_factory=fail)
    protocol._target = ('test', 'test')
    with unittest.TestCase().assertLogs('backend.app.services.garrison_protocol_capture') as logs:
        protocol._run()
    status = protocol.snapshot('test')['capture']
    assert protocol.status_meta() == status
    assert status['protocol_status'] == 'worker_failed'
    assert logs.records[0].code == status['protocol_code'] == 'ENGINE.WORKER_CRASH_LOOP'
    assert logs.records[0].exc_info[0] is RuntimeError


if __name__ == '__main__':
    unittest.main()
