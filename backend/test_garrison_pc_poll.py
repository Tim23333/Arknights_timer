"""Exercise selection, ownership and late reads without opening a PC process."""
from concurrent.futures import Future
from threading import Event
import pytest
from unittest.mock import Mock
from backend.app.services.garrison_scene_notice import SceneNotice
from core.pc.pc_battle import InconsistentPcFrame, UnsupportedPcLayout

from backend.app.services.garrison_pc_poll import PcScenePoll
from backend.app.services.garrison_host_capture import HostCapture
from backend.app.services.garrison_report_store import GarrisonReportStore
from backend.test_garrison_host_runtime import ReplayAdapter, wait_for
from backend.test_garrison_host_session import frame, full


class Session:
    def __init__(self):
        self.view = dict(captureSessionId='match', stageId='stage', stageSeed=0, modeId='mode',
                         selfSeat=2, round=1, phase=3, status='active')
        self.scenes = []

    @property
    def pc_scene_scope(self):
        return tuple(self.view.values())

    def apply_pc_scene(self, scene):
        self.scenes.append(scene)
        self.pc_scene_current = scene is not None
        return True


class Jobs:
    def __init__(self):
        self.jobs = []

    def submit(self, reader, owner):
        job = Future()
        self.jobs.append((owner, job))
        return job

    def shutdown(self, **_kwargs):
        pass


def test_last_scene_success_belongs_to_current_owner_and_survives_a_read_error():
    jobs, session = Jobs(), Session()
    poll = PcScenePoll(None, executor=jobs)
    poll.tick(session, 'A', 0.)
    jobs.jobs[-1][1].set_result({'shop': {}})
    poll.tick(session, 'A', .3)
    accepted = poll.last_success_at
    assert accepted
    jobs.jobs[-1][1].set_exception(InconsistentPcFrame())
    poll.tick(session, 'A', .6)
    assert poll.last_success_at == accepted
    poll.tick(session, 'B', .7)
    assert poll.last_success_at is None


@pytest.mark.parametrize(('error', 'code'), [
    (UnsupportedPcLayout(), 'DATA.OFFSETS_MISMATCH'),
    (InconsistentPcFrame(), 'CAPTURE.FRAME_INCONSISTENT'),
    (OSError(), 'CAPTURE.READ_FAILED'),
])
def test_scene_fault_has_a_stable_code_and_recovers(error, code):
    jobs, session = Jobs(), Session()
    poll = PcScenePoll(None, executor=jobs)
    poll.tick(session, (10, 1.), 1.)
    jobs.jobs[-1][1].set_exception(error)
    poll.tick(session, (10, 1.), 1.3)
    assert poll.code == code
    jobs.jobs[-1][1].set_result({'shop': {}, 'sceneIssues': {'map':'CAPTURE.DETAIL_READ_FAILED'}})
    poll.tick(session, (10, 1.), 1.6)
    assert poll.status == 'partial' and poll.issues == {'map':'CAPTURE.DETAIL_READ_FAILED'}
    jobs.jobs[-1][1].set_result({'shop': {}})
    poll.tick(session, (10, 1.), 1.9)
    assert poll.status == 'current' and poll.code is None and not poll.issues


def test_a_late_scene_cannot_cross_rounds_or_processes():
    executor, session = Jobs(), Session()
    poll = PcScenePoll(lambda owner: None, executor=executor)
    poll.tick(session, (10, 1.), 10.)
    owner, first = executor.jobs[0]
    assert owner == (10, 1.)
    session.view['round'] = 2
    first.set_result({'old': True})
    poll.tick(session, (10, 1.), 10.3)
    assert {'old': True} not in session.scenes
    executor.jobs[-1][1].set_result({'new': True})
    assert poll.tick(session, (10, 1.), 10.4)
    assert session.scenes[-1] == {'new': True}
    poll.tick(session, (10, 2.), 11.)
    assert session.scenes[-1] is None
    assert executor.jobs[-1][0] == (10, 2.)


def test_stalled_sampler_withdraws_scene_and_discards_its_late_result():
    executor, session = Jobs(), Session()
    poll = PcScenePoll(lambda owner: None, executor=executor)
    poll.tick(session, (10, 1.), 1.)
    executor.jobs[0][1].set_result({'value': 4})
    poll.tick(session, (10, 1.), 1.1)
    poll.tick(session, (10, 1.), 1.8)
    delayed = executor.jobs[-1][1]
    assert not delayed.done()
    poll.tick(session, (10, 1.), 9.)
    assert session.scenes[-1] is None
    assert poll.code == 'CAPTURE.READ_TIMEOUT'
    delayed.set_result({'value': 99})
    poll.tick(session, (10, 1.), 9.1)
    assert {'value': 99} not in session.scenes


def test_invalid_diagnostic_payload_does_not_reach_the_protocol_projection():
    jobs, session = Jobs(), Session()
    poll = PcScenePoll(None, executor=jobs)
    poll.tick(session, (10, 1.), 1.)
    jobs.jobs[-1][1].set_result({'sceneIssues': {'shop': 'UNREGISTERED'}})
    assert poll.tick(session, (10, 1.), 1.3)
    assert poll.code == 'CONTRACT.SCHEMA_INVALID' and session.scenes[-1] is None
    jobs.jobs[-1][1].set_result(None)
    poll.tick(session, (10, 1.), 1.6)
    assert poll.status == 'waiting' and poll.code is None


def memory_scene(round_number: int = 1, stage: str = 'example') -> dict:
    return {'stageId': stage, 'modeId': 'actExample', 'stageSeed': 123, 'selfSeat': 1, 'observedSeatCode': 1,
            'round': round_number, 'phase': 2,
            'players': [{'seat': 1, '_accountDigest': 'ab' * 32, 'name': 'local', 'isSelf': True}]}


def test_safe_capture_stops_its_source_then_restores_its_verified_session_when_selected():
    adapter, called = ReplayAdapter(), Event()
    source = Mock(side_effect=adapter.source)
    binding = (1, (10, 1., 1))

    def read(owner):
        assert owner == binding
        called.set()
        return memory_scene()

    host = HostCapture(source=source, read_pc_scene=read, pc_scene_owner=lambda: binding,
                       notify=lambda: None, report_store=None)
    try:
        host.configure('pc')
        adapter.send(frame(300, full(101, 8, 3)))
        live = wait_for(lambda: host.snapshot().get('captureSessionId'))
        assert not called.is_set()
        host.configure('pc', enhanced=True)
        wait_for(called.is_set)
        assert adapter.closed.is_set()
        memory_view = wait_for(lambda: host.snapshot() if host.snapshot().get('captureSessionId') else None)
        assert memory_view['captureSessionId'] != live
        assert memory_view['meta']['captureMode'] == 'enhanced'
        assert source.call_count == 1
        host.configure('pc')
        assert host.snapshot().get('captureSessionId') is None
        adapter.send(frame(300, full(101, 9, 3)))
        assert wait_for(lambda: host.snapshot().get('captureSessionId')) == live
        assert host.snapshot()['meta'].get('captureMode') != 'enhanced'
        assert source.call_count == 2
    finally:
        wait_for(host.close)


def test_enhanced_uses_only_memory_and_discards_a_late_read_after_process_replacement():
    first, second = (1, (10, 1., 1)), (1, (10, 2., 2))
    binding = first
    blocked, release = Event(), Event()
    source = Mock(side_effect=AssertionError('enhanced must never construct a packet source'))

    def read(owner):
        if owner == first:
            blocked.set()
            assert release.wait(2)
            return memory_scene(stage='expired')
        assert owner == second
        return memory_scene(stage='current')

    stages = []
    host = HostCapture(source=source, read_pc_scene=read, pc_scene_owner=lambda: binding,
                       notify=lambda: stages.append(host.take_pending_snapshot().get('stageId')), report_store=None)
    try:
        host.configure('pc', enhanced=True)
        assert blocked.wait(2)
        binding = second
        release.set()
        wait_for(lambda: host.snapshot().get('stageId') == 'current')
        assert 'expired' not in stages
        assert host.snapshot()['meta']['source'] == 'pc_scene'
        assert host.request_pc_reconnect()
        source.assert_not_called()
    finally:
        release.set()
        wait_for(host.close)


def test_enhanced_retains_rounds_across_reader_loss_and_desktop_restart(tmp_path):
    binding = (1, (10, 1., 1))
    sample = memory_scene()
    source = Mock(side_effect=AssertionError('enhanced must never construct a packet source'))

    def capture():
        return HostCapture(source=source, read_pc_scene=lambda _owner: sample,
                           pc_scene_owner=lambda: binding, notify=lambda: None,
                           report_store=GarrisonReportStore(tmp_path))

    first = capture()
    try:
        first.configure('pc', enhanced=True)
        session = wait_for(lambda: first.snapshot().get('captureSessionId'))
        assert wait_for(lambda: first.report_store.read(session))['capture']['source'] == 'timeline_memory'
        sample = None
        last = wait_for(lambda: first.snapshot().get('lastBattle'))
        assert last['captureSessionId'] == session and last['finished'] is False
    finally:
        wait_for(first.close)

    sample = memory_scene(round_number=2)
    # The connection generation changes on a reconnect, the unchanged game process and match do not.
    binding = (2, (10, 1., 2))
    second = capture()
    try:
        second.configure('pc', enhanced=True)
        assert wait_for(lambda: second.snapshot().get('captureSessionId')) == session
        rounds = second.snapshot()['betaReport']['rounds']
        assert set(map(int, rounds)) == {1, 2}
        assert wait_for(lambda: (saved := second.report_store.read(session)) and saved['capture']['round'] == 2)
        source.assert_not_called()
    finally:
        wait_for(second.close)


def test_transient_scene_fault_is_quiet_and_a_persistent_fault_recovers_once():
    clock, notifier, logger, timer = Mock(), Mock(), Mock(), Mock()
    notice = SceneNotice(notifier, logger, timer, clock)
    def observe(at, status, code=None):
        clock.return_value = at
        notice.observe({'captureSessionId':'a', 'meta':{
            'captureMode':'enhanced', 'sceneStatus':status, 'sceneCode':code}})
    observe(0., 'unavailable', 'DATA.OFFSETS_MISMATCH')
    observe(.25, 'current')
    notifier.notify.assert_not_called()
    observe(1., 'unavailable', 'DATA.OFFSETS_MISMATCH')
    observe(2., 'unavailable', 'DATA.OFFSETS_MISMATCH')
    observe(3., 'unavailable', 'DATA.OFFSETS_MISMATCH')
    notifier.notify.assert_called_once_with('DATA.OFFSETS_MISMATCH')
    assert logger.emit.call_count == 1
    observe(4., 'current')
    observe(5., 'current')
    observe(6., 'current')
    notifier.resolve.assert_called_once()


def test_enhanced_bind_logs_a_persistent_layout_failure_before_match_identity():
    clock, notifier, logger, timer = Mock(), Mock(), Mock(), Mock()
    notice = SceneNotice(notifier, logger, timer, clock)

    def observe(at, status, code=None):
        clock.return_value = at
        notice.observe({'meta': {'captureMode': 'enhanced', 'transport': 'pc_memory', 'target': 'pc',
                                 'sceneStatus': status, 'sceneCode': code}})

    observe(0., 'waiting')
    observe(1., 'unavailable', 'CAPTURE.FRAME_INCONSISTENT')
    observe(2., 'unavailable', 'CAPTURE.FRAME_INCONSISTENT')
    notifier.notify.assert_not_called()
    observe(3., 'unavailable', 'DATA.OFFSETS_MISMATCH')
    notifier.notify.assert_not_called()
    observe(4., 'unavailable', 'DATA.OFFSETS_MISMATCH')
    notifier.notify.assert_called_once_with('DATA.OFFSETS_MISMATCH')
    assert logger.emit.call_args.kwargs['sessionId'] is None
    assert logger.emit.call_count == 2
    notice.observe({})
    assert notice.owner is None


def test_frame_only_detail_issues_are_logged_without_a_bubble():
    clock, toast, logger = Mock(), Mock(), Mock()
    from backend.app.services.error_notice import ErrorNotifier
    notifier = ErrorNotifier(toast)
    notice = SceneNotice(notifier, logger, Mock(), clock)
    frame = 'CAPTURE.FRAME_INCONSISTENT'
    assert notifier.notify(frame) is False
    view = {'captureSessionId':'a', 'meta':{'captureMode':'enhanced', 'sceneStatus':'partial',
            'sceneCode':'CAPTURE.DETAIL_READ_FAILED', 'sceneIssues':{'chessState':frame}}}
    for instant in (0, 2):
        clock.return_value = instant
        notice.observe(view)
    logger.emit.assert_called_once()
    toast.show.assert_not_called()
    view['meta']['sceneIssues']['shop'] = 'CAPTURE.READ_FAILED'
    clock.return_value = 3
    notice.observe(view)
    assert logger.emit.call_args_list[1].args[1] == 'garrison.pc.detail_field'
    assert logger.emit.call_args_list[1].kwargs['field'] == 'shop'
    clock.return_value = 5
    notice.observe(view)
    assert logger.emit.call_count == 3
    toast.show.assert_not_called()


@pytest.mark.parametrize(('issue', 'event'), [
    ('reportEvidence_selfBattle_escapedIds', 'garrison.pc.report_field'),
    ('battleEnemies_unitKind', 'garrison.pc.enemy_field'),
])
def test_field_failure_survives_short_observation_without_bubbles(issue, event):
    toast, logger = Mock(), Mock()
    notice = SceneNotice(toast, logger, Mock(), lambda: 0.)
    meta = {'captureMode': 'enhanced', 'sceneStatus': 'partial', 'sceneCode': 'CAPTURE.DETAIL_READ_FAILED',
            'sceneIssues': {issue: 'CAPTURE.READ_FAILED', 'reportEvidence_escapes': 'CAPTURE.FRAME_INCONSISTENT'}}
    view = {'captureSessionId': 'verified', 'round': 12, 'phase': 5, 'meta': meta}
    notice.observe(view)
    notice.observe({**view, 'meta': {'captureMode': 'enhanced', 'sceneStatus': 'current'}})
    notice.observe(view)
    assert logger.emit.call_count == 1
    assert logger.emit.call_args.args[1] == event
    assert logger.emit.call_args.kwargs['field'] == issue
    notice.observe({**view, 'round': 13})
    assert logger.emit.call_count == 2
    toast.notify.assert_not_called()
