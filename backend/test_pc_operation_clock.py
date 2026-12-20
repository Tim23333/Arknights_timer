"""Offline PC operation clock checks. No process, network or game input."""
from unittest.mock import patch

import pytest

from backend.app.runtime.deploy import DeployRuntime
from backend.app.runtime.engine import EngineRuntime
from backend.app.services.timer_provider import TimerDataProvider
from core.pc.pc_battle import PcBattleSample


class _Runtime(EngineRuntime, DeployRuntime):
    def __init__(self):
        self._pc_timeline_frame = None
        self._provider = TimerDataProvider()


@pytest.fixture
def runtime():
    with patch('backend.app.services.timer_provider.AKMemoryReader'):
        return _Runtime()


def sample(frame, fixed, log):
    return PcBattleSample((1, 2, 'stage'), 'stage', frame, fixed, None, 2, 1, log)


@pytest.mark.parametrize('frame,fixed,log,timestamp', [
    (81, 2.6999974250793457, 2.699997, 2.699997),
    (388, 12.933320999145508, 12.933250, 12.933321),
    (2660, 88.66658210754395, 88.665428, 88.666580),
    # At one hour the float32 projection can differ by far more than 5 us.
    (108000, 3600.0002, 3599.9, 3600.000244),
])
def test_first_packet_matches_fixed_time_at_log_precision(runtime, frame, fixed, log, timestamp):
    runtime._record_pc_timeline(sample(frame, fixed, log))
    event, = runtime._attach_deploy_frames([{'timestamp': timestamp}], [])
    assert event['frame'] == frame
    assert event['frameSource'] == 'timerCacheExact'
    assert event['frameSampleTime'] == timestamp
    assert abs(event['frameTimeDelta']) <= 0.000005
    if abs(log - timestamp) > 0.000005:
        assert runtime._provider.get_frame_for_game_time(log) is None


def test_missing_sample_waits_then_interpolates_without_overwriting_history(runtime):
    runtime._record_pc_timeline(sample(40, 1., 0.99))
    packet = [{'timestamp': 1.05, 'op': 0}]
    initial = runtime._attach_deploy_frames(packet, [])
    assert initial[0]['frame'] is None and 'frameSource' not in initial[0]
    runtime._record_pc_timeline(sample(44, 1.1, 1.09))
    resolved = runtime._attach_deploy_frames([dict(packet[0])], initial)
    assert (resolved[0]['frame'], resolved[0]['frameSource']) == (42, 'timerCacheInterpolated')
    runtime._record_pc_timeline(sample(42, 1.05, 1.04))
    assert runtime._provider.get_frame_timeline_stats()['size'] == 2
    assert runtime._attach_deploy_frames([{'timestamp': 1.05, 'op': 0}], resolved) == resolved


def test_ordered_held_actions_and_session_boundary(runtime):
    observed = sample(850, 28.333306312561035, 28.333015)
    runtime._record_pc_timeline(observed)
    withdrawal = {'timestamp': 28.333305, 'op': 1, 'uniqueId': 11}
    spawn = {'timestamp': 28.333305, 'op': 0, 'uniqueId': 12}
    previous = runtime._attach_deploy_frames([dict(withdrawal)], [])
    runtime._record_pc_timeline(observed)
    both = runtime._attach_deploy_frames([withdrawal, spawn], previous)
    assert [(e['op'], e['frame'], e['frameSource']) for e in both] == [
        (1, 850, 'timerCacheExact'), (0, 850, 'timerCacheExact')]
    assert runtime._provider.get_frame_timeline_stats()['size'] == 1
    runtime._provider.begin_battle_session()
    runtime._pc_timeline_frame = None
    runtime._record_pc_timeline(sample(900, 30., 30.))
    assert runtime._provider.get_frame_for_game_time(28.333305) is None


def test_incomplete_clock_does_not_consume_frame_or_relax_tolerance(runtime):
    runtime._record_pc_timeline(sample(0, 0., None))
    assert runtime._provider.get_frame_timeline_stats()['size'] == 0
    runtime._record_pc_timeline(sample(0, 0., 0.))
    assert runtime._provider.get_frame_for_game_time(0.)['frame'] == 0
    assert runtime._provider.get_frame_for_game_time(0.000006) is None
