from concurrent.futures import Future
from pathlib import PureWindowsPath
from threading import Event, RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.app.runtime.pc_capture import PcCapture
from backend.app.runtime.pc_capture import PcCaptureResult
from core.pc.pc_battle import NoPcBattle


def test_roguelike_section_fault_survives_idle_polls_until_an_actual_recovery():
    capture = PcCapture()
    try:
        capture.configure(True)
        def report(roguelike):
            result = PcCaptureResult('waiting_battle', '', roguelike=roguelike)
            return capture.report(capture._revision, result, 'game', 0, None)
        fault = report(({'sectionIssues': {'formation':'CAPTURE.DETAIL_READ_FAILED'}}, ''))
        assert fault['failedScopes']['roguelike']['sections'] == {'formation':'CAPTURE.DETAIL_READ_FAILED'}
        assert report(None) is None
        lost = report(({}, 'source_unavailable'))
        assert lost['failedScopes']['roguelike']['code'] == 'CAPTURE.SOURCE_UNAVAILABLE'
        assert report(({'formation': []}, ''))['failedScopes'] == {}
    finally:
        capture.close()


def test_garrison_prepares_its_reader_with_pc_general_sampling_disabled():
    capture = PcCapture()
    try:
        capture.configure(True)
        capture._seen_revision = capture._revision
        capture.enable_garrison_scene(True)
        capture._reader = Mock()
        capture._garrison_requested = True
        capture._prepare_garrison = Mock()
        assert capture.poll(SimpleNamespace(generation=1), 0, general_epoch=None) is None
        capture._prepare_garrison.assert_called_once_with(capture._revision)
        capture._reader.read.assert_not_called()
        capture.enable_garrison_scene(False)
        assert capture.poll(SimpleNamespace(generation=1), 0, general_epoch=None) is None
        assert capture._reader is None
    finally:
        capture.close()


def test_switching_pc_general_does_not_retire_garrison_or_publish_stale_work():
    from backend.app.runtime.engine import EngineRuntime

    runtime = SimpleNamespace(
        _closing=False, _capture_source='pc', _pc_source_lock=RLock(), _pc_general_epoch=4,
        _pc_general_enabled=True, _general_enabled=False, _garrison_enabled=True,
        _pc_capture=Mock(), _pc_mapped_operations={'events': []}, _webui=Mock(), _provider=Mock(),
        _websocket_api=Mock(), _pc_notice_timer=Mock(), _pc_error_notices=Mock(),
        _sync_exploration_mode=Mock(), _field_policy=Mock(),
    )
    runtime._set_pc_general_enabled = lambda enabled: EngineRuntime._set_pc_general_enabled(runtime, enabled)
    EngineRuntime._set_engine_enabled(runtime, 'general', False)
    assert not EngineRuntime._general_capture_enabled(runtime)
    runtime._websocket_api.publish_pc_battle.assert_called_once_with(
        None, reason='general_engine_disabled', publish_stage=True)
    runtime._webui.bind_pc_enemy_fast.assert_called_once_with(None)
    runtime._pc_capture.configure.assert_not_called()
    assert runtime._garrison_enabled

    EngineRuntime._set_engine_enabled(runtime, 'general', True)
    assert EngineRuntime._general_capture_enabled(runtime)
    api = runtime._websocket_api
    api.reset_mock()
    EngineRuntime._publish_pc_reading(runtime, 1, SimpleNamespace(generation=1), PcCaptureResult('current', ''), 4)
    assert not api.mock_calls


def test_pc_notice_keeps_deadline_when_other_scopes_change_and_resolves_between_battles():
    from backend.app.runtime.engine import EngineRuntime

    controller = SimpleNamespace(
        _closing=False, _diagnostic_logger=Mock(), _pc_capture=Mock(), _pc_general_enabled=True,
        _pc_notice_timer=Mock(), _pc_error_notices=Mock(), _pc_section_key=None,
    )
    controller._log_pc_capture_status = lambda status: EngineRuntime._log_pc_capture_status(controller, status)
    controller._pc_capture.is_current.return_value = True
    status = dict(revision=3, sessionId="session", state="waiting_battle",
                  code="CAPTURE.NOT_IN_MATCH", message="等待进入战斗", previousState="waiting_battle",
                  policyGeneration=0, lastAcceptedFrame=None)
    fault = {"code": "CAPTURE.DETAIL_READ_FAILED"}

    def publish(scopes):
        sample = dict(status, failedScopes=scopes)
        controller._pc_capture.status.return_value = sample
        EngineRuntime._on_pc_capture_changed(controller, sample)

    publish({"roguelike": fault})
    logged = controller._diagnostic_logger.emit.call_args
    assert logged.args[:2] == ('warn', 'capture.pc.state')
    assert logged.kwargs['code'] == fault['code']
    assert logged.kwargs['failedScopes'] == {'roguelike': fault}
    publish({"roguelike": fault, "stage_enemy_preview": fault})
    controller._pc_notice_timer.start.assert_called_once_with(1000)
    publish({})
    controller._pc_notice_timer.stop.assert_called_once()
    controller._pc_error_notices.resolve.assert_called_once()


def test_pc_status_coalesces_qt_wakeup_without_erasing_fault_diagnostics():
    from backend.app.runtime.engine import EngineRuntime

    controller = SimpleNamespace(
        _pc_pending_status=None, _pc_pending_diagnostics={}, _pc_status_overflow=0,
        _pc_source_lock=RLock(), _closing=False, _diagnostic_logger=Mock(),
        _log_pc_capture_status=Mock(), _on_pc_capture_changed=Mock(), pcCaptureChanged=Mock())
    status = dict(revision=1, sessionId='session', state='current', code=None,
                  policyGeneration=2, battleScope='roguelike')
    for frame in range(20):
        failed = {'stage_enemy_preview': {'code': 'CAPTURE.DETAIL_READ_FAILED'}} if frame % 2 == 0 else {}
        EngineRuntime._queue_pc_capture_status(controller, dict(status, failedScopes=failed, lastAcceptedFrame=frame))
    controller.pcCaptureChanged.emit.assert_called_once_with()
    EngineRuntime._consume_pc_capture_status(controller)
    applied, = controller._on_pc_capture_changed.call_args.args
    assert applied['lastAcceptedFrame'] == 19 and not applied['failedScopes']
    calls = controller._log_pc_capture_status.call_args_list
    assert [call.args[0]['lastAcceptedFrame'] for call in calls] == [0, 18, 1, 19]
    assert calls[0].kwargs['coalesced'] == calls[2].kwargs['coalesced'] == 9


@pytest.mark.parametrize(('error', 'reason'), [
    (RuntimeError('unexpected helper error'), 'authorization_ipc_failed'),
    (TimeoutError('helper deadline'), 'authorization_timeout'),
    (EOFError('helper exited'), 'authorization_ipc_failed'),
])
def test_authorization_failure_finishes_and_allows_a_fresh_request(monkeypatch, error, reason):
    from backend.app.runtime import pc_authorization as module

    connection = Mock()
    start = Mock(side_effect=[error, (connection, b'test-key')])
    monkeypatch.setattr(module, '_connect', start)
    monkeypatch.setattr(module, '_same_identity', lambda _: True)
    access = module.PcReadAuthorization()
    image = PureWindowsPath('C:/game/Arknights.exe')
    target = {'pid': 1, 'created': 1., 'name': image.name}
    try:
        access.authorize(target, image)
        access._future.result(timeout=2)
        assert access.status() == 'error'
        assert access.failure_reason() == reason
        access.authorize(target, image)
        access._future.result(timeout=2)
        assert access.status() == 'granted'
        assert access.failure_reason() is None
    finally:
        assert access.close()


def test_enemy_frame_trace_separates_detection_validation_and_publication():
    capture = PcCapture()
    try:
        capture.configure(True)
        current = capture._revision, 'process', 'battle', 1, 'session'
        for frame in (10, 12, 13, 14, 15):
            capture.trace_enemy_frame(current, 'observed', frame, 1.)
        for frame in (10, 13, 14):
            capture.trace_enemy_frame(current, 'validated', frame, 1.1)
        for frame in (10, 14):
            capture.trace_enemy_frame(current, 'published', frame, 1.2)
        assert capture._summarize_enemy_trace(2.) == dict(firstFrame=10, lastFrame=14, expected=5,
            observed=4, validated=3, published=2, missedBeforeRead=1, missedValidation=1, missedPublication=1)
        capture.trace_enemy_frame((*current[:-1], 'new-session'), 'observed', 0, 2.)
        assert capture._summarize_enemy_trace(2.) == {}
    finally:
        capture.close()


def test_roster_gets_frame_priority_without_starving_slower_groups():
    capture = PcCapture()
    policy = SimpleNamespace(generation=1, enabled=lambda _field: False)
    clock = SimpleNamespace(identity=('battle',), frame=100)
    try:
        assert capture._scopes(clock, policy, 1., False) == ['enemy', 'character', 'waves', 'clock']
        capture._roster_frame = 100
        capture._next_scope['roster'] = 1. + 1 / 30
        assert capture._scopes(clock, policy, 1.01, False) == ['rng']
        clock.frame = 101
        assert capture._scopes(clock, policy, 1.02, False) == ['enemy', 'character', 'spawn']
        assert capture._scopes(clock, policy, 1.03, False) == ['enemy', 'character']

        policy.generation = 2
        policy.enabled = lambda field: field == 'character.unattributed_damage'
        assert capture._scopes(clock, policy, 1.04, False) == ['roster', 'waves', 'clock']
    finally:
        capture.close()


def test_exploration_is_sampled_without_a_current_battle():
    capture = PcCapture()
    capture.configure(True)
    capture._seen_revision = capture._revision
    state = {'topicId': 'rogue_6', 'runId': 'run'}
    capture._reader = Mock()
    capture._roguelike_reader = Mock()
    capture._roguelike_reader.read.return_value = (state, '')
    capture._reader.read.side_effect = NoPcBattle
    try:
        _, reading = capture.poll(SimpleNamespace(generation=1), 0)
        assert reading.state == 'waiting_battle'
        assert reading.roguelike is None
        capture._roguelike_work[1].result(timeout=2)
        capture._retry_at = 0.
        _, reading = capture.poll(SimpleNamespace(generation=1), 0)
        assert reading.roguelike == (state, '')
    finally:
        capture.close()


def test_exploration_discards_completed_work_from_a_retired_connection():
    capture = PcCapture()
    capture.configure(True)
    retired = Mock()
    pending = Future()
    pending.set_result(({'topicId': 'rogue_6', 'runId': 'retired'}, ''))
    capture._roguelike_work = retired, pending, float('inf')
    capture._roguelike_reader = Mock()
    capture._next_roguelike = float('inf')
    try:
        assert capture._poll_roguelike(capture._revision) is None
        assert capture._roguelike_work is None
    finally:
        capture.close()


def test_switching_modes_discards_inflight_formation_and_its_warning():
    capture = PcCapture()
    capture.configure(True)
    reader = capture._roguelike_reader = Mock()
    future = Future()
    future.set_running_or_notify_cancel()
    capture._roguelike_work = reader, future, float('inf')
    failed = PcCaptureResult('waiting_battle', '', roguelike=({'sectionIssues': {
        'formation': 'CAPTURE.READ_FAILED'}}, ''))
    try:
        capture.report(capture._revision, failed, 'game', 1, None)
        capture.enable_exploration(False)
        assert 'roguelike' not in capture.status()['failedScopes']
        assert capture._poll_roguelike(capture._revision) is None
        reader.read.assert_not_called()
        assert not capture.accepts_exploration(failed)
        assert capture.report(capture._revision, failed, 'game', 1, None) is None
        future.set_result(failed.roguelike)
        capture.enable_exploration(True)
        assert not capture.accepts_exploration(failed)
        assert capture._poll_roguelike(capture._revision) is None
        capture._roguelike_work[1].result(timeout=2)
        reader.interrupt.assert_called_once()
        reader.read.assert_called_once()
    finally:
        capture.close()


def test_exploration_withdraws_a_stalled_sample_and_discards_its_late_result(monkeypatch):
    import backend.app.runtime.pc_capture as module

    monkeypatch.setattr(module, 'perf_counter', lambda: 5.)
    capture = PcCapture()
    capture.configure(True)
    pending = Future()
    capture._roguelike_reader = Mock()
    capture._roguelike_work = capture._roguelike_reader, pending, 4.
    capture._next_roguelike = float('inf')
    try:
        assert capture._poll_roguelike(capture._revision) == ({}, 'read_failed')
        assert capture._poll_roguelike(capture._revision) is None
        pending.set_result(({'topicId': 'rogue_6', 'runId': 'late'}, ''))
        assert capture._poll_roguelike(capture._revision) is None
    finally:
        capture.close()


def test_blocked_world_read_does_not_hold_roster_and_keeps_source_frame(monkeypatch):
    import backend.app.runtime.pc_capture as module

    capture = PcCapture()
    policy = SimpleNamespace(generation=1, enabled=lambda _field: False)
    world_started, world_can_finish = Event(), Event()
    clock = SimpleNamespace(identity=('battle',), frame=100)
    monkeypatch.setattr(module, 'perf_counter', lambda: 1.)

    def read(_policy):
        return clock

    def read_world(sample, _policy, _predict, *, scopes, observe):
        assert scopes == ('world', 'map')
        world_started.set()
        assert world_can_finish.wait(2.)
        return sample, {'lifePoints': {'value': 3, 'sourceFrame': sample.frame}}

    def read_roster(sample, _policy, _predict, _details, *, scopes, observe):
        assert 'world' not in scopes and 'map' not in scopes
        return sample, {'enemies': {'value': [], 'sourceFrame': sample.frame}}

    world = SimpleNamespace(read=read, read_domains=read_world)
    capture.configure(True)
    capture._seen_revision = capture._revision
    capture._reader = SimpleNamespace(read=read, read_domains=read_roster, fork=lambda: world,
                                      refresh_enemy_catalog=lambda _policy: None)
    try:
        assert capture.poll(policy, 0)[1].domains['enemies']['sourceFrame'] == 100
        assert world_started.wait(2.)
        work = capture._world.work
        for frame in range(101, 105):
            clock = SimpleNamespace(identity=('battle',), frame=frame)
            reading = capture.poll(policy, 0)[1]
            assert reading.domains == {'enemies': {'value': [], 'sourceFrame': frame}}
            assert capture._world.work is work
        world_can_finish.set()
        work[1].result(timeout=2.)
        clock = SimpleNamespace(identity=('battle',), frame=105)
        assert capture.poll(policy, 0)[1].domains == {
            'enemies': {'value': [], 'sourceFrame': 105},
            'lifePoints': {'value': 3, 'sourceFrame': 100},
        }
    finally:
        world_can_finish.set()
        capture.close()


def test_world_completion_waits_for_foreground_and_drops_on_frame_rollback():
    capture = PcCapture()
    policy = SimpleNamespace(generation=1, enabled=lambda _field: False)
    clock = SimpleNamespace(identity=('battle',), frame=100)
    try:
        capture._scopes(clock, policy, 1., False)
        future = Future()
        future.set_result((SimpleNamespace(identity=clock.identity, frame=101),
                           {'mapRuntime': {'value': {}, 'sourceFrame': 101}}))
        old_work = capture._world.generation, future
        capture._world.work = old_work
        assert capture._poll_world(capture._revision, clock, policy, 1.) == {}
        assert capture._world.work == old_work

        clock.frame = 2
        capture._scopes(clock, policy, 1.1, False)
        assert capture._poll_world(capture._revision, clock, policy, 1.1) == {}
        assert capture._world.work is None
    finally:
        capture.close()


def test_preview_uses_own_reader_and_stalled_result_leaves_map_live():
    capture = PcCapture()
    preview_started, release = Event(), Event()
    clock = SimpleNamespace(identity=('battle',), frame=100)
    policy = SimpleNamespace(generation=1, enabled=lambda _field: True)

    def read_world(sample, _policy, _predict, *, scopes, observe):
        assert scopes == ('world', 'map')
        return sample, {'mapRuntime': {'value': {}, 'sourceFrame': sample.frame}}

    def read_preview(sample, _policy, _predict, *, scopes, observe):
        assert scopes == ('enemy_preview',)
        preview_started.set()
        assert release.wait(3)
        return sample, {'stage_enemy_preview': {'value': {}, 'sourceFrame': sample.frame}}

    readers = iter(SimpleNamespace(read=lambda _: clock, read_domains=func)
                   for func in (read_world, read_preview))
    capture.configure(True)
    capture._reader = SimpleNamespace(fork=lambda: next(readers))
    try:
        revision = capture._revision
        assert not capture._poll_world(revision, clock, policy, 0.)
        assert preview_started.wait(2)
        preview_work = capture._preview.work
        capture._world.work[1].result(timeout=2)
        assert capture._poll_world(revision, clock, policy, 0.) == {
            'mapRuntime': {'value': {}, 'sourceFrame': 100}}

        clock = SimpleNamespace(identity=('battle',), frame=101)
        assert not capture._poll_world(revision, clock, policy, .1)
        capture._world.work[1].result(timeout=2)
        assert capture._poll_world(revision, clock, policy, .1)['mapRuntime']['sourceFrame'] == 101
        assert capture._preview.work is preview_work
        release.set()
        preview_work[1].result(timeout=2)
        assert capture._poll_world(revision, clock, policy, .11)['stage_enemy_preview']['sourceFrame'] == 100
    finally:
        release.set()
        capture.close()


def test_world_read_failure_withdraws_only_previously_observed_world_topics():
    capture = PcCapture()
    policy = SimpleNamespace(generation=1, enabled=lambda _field: False)
    clock = SimpleNamespace(identity=('battle',), frame=99)
    try:
        capture._scopes(clock, policy, 1., False)
        success = Future()
        success.set_result((clock, {'lifePoints': {'value': 3, 'sourceFrame': 99}}))
        capture._world.work = capture._world.generation, success
        assert capture._poll_world(capture._revision, clock, policy, 1.)['lifePoints']['value'] == 3
        reader = Mock()
        reader.read.side_effect = OSError('private path D:/game/Arknights.exe')
        failure = Future()
        failure.set_result(capture._read_world(reader, capture._revision, clock, policy))
        capture._world.work = capture._world.generation, failure
        assert capture._poll_world(capture._revision, clock, policy, 1.1) == {
            'lifePoints': {'value': None, 'reason': 'read_failed'},
        }
    finally:
        capture.close()


def test_metrics_count_unique_game_frames_and_discard_old_revision(monkeypatch):
    import backend.app.runtime.pc_capture as module

    capture = PcCapture()
    now = 10.
    monkeypatch.setattr(module, 'perf_counter', lambda: now)
    try:
        capture.configure(True)
        previous_revision = capture._revision
        for now, frame in ((10., 100), (10.1, 100), (10.2, None), (10.3, 101)):
            capture.observe(previous_revision, 'clock_poll', .001, 5, 0, frame)
        stats = capture.status()['metrics']['clock_poll']
        assert stats['attempts'] == 4 and stats['accepted'] == 3 and stats['readCalls'] == 20
        assert stats['attemptHz'] == 10. and stats['uniqueFrameHz'] == 3.3

        capture.configure(True)
        capture.observe(previous_revision, 'clock_poll', .001, 5, 0, 102)
        assert capture.status()['metrics'] == {}
    finally:
        capture.close()
