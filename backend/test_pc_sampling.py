from concurrent.futures import Future
from pathlib import PureWindowsPath
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.app.runtime.pc_capture import PcCapture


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
        work = capture._world_work
        for frame in range(101, 105):
            clock = SimpleNamespace(identity=('battle',), frame=frame)
            reading = capture.poll(policy, 0)[1]
            assert reading.domains == {'enemies': {'value': [], 'sourceFrame': frame}}
            assert capture._world_work is work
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
        old_work = capture._world_generation, future
        capture._world_work = old_work
        assert capture._poll_world(capture._revision, clock, policy, 1.) == {}
        assert capture._world_work == old_work

        clock.frame = 2
        capture._scopes(clock, policy, 1.1, False)
        assert capture._poll_world(capture._revision, clock, policy, 1.1) == {}
        assert capture._world_work is None
    finally:
        capture.close()


def test_world_read_failure_withdraws_only_previously_observed_world_topics():
    capture = PcCapture()
    policy = SimpleNamespace(generation=1, enabled=lambda _field: False)
    clock = SimpleNamespace(identity=('battle',), frame=99)
    try:
        capture._scopes(clock, policy, 1., False)
        success = Future()
        success.set_result((clock, {'lifePoints': {'value': 3, 'sourceFrame': 99}}))
        capture._world_work = capture._world_generation, success
        assert capture._poll_world(capture._revision, clock, policy, 1.)['lifePoints']['value'] == 3
        reader = Mock()
        reader.read.side_effect = OSError('private path D:/game/Arknights.exe')
        failure = Future()
        failure.set_result(capture._read_world(reader, capture._revision, clock, policy))
        capture._world_work = capture._world_generation, failure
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
