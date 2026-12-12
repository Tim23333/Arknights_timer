"""Milestones seen by the desktop and WebUI, with a deterministic monotonic clock."""
import pytest

from backend.app.services.garrison_lifecycle import GarrisonLifecycle


def sample(status, reason=None, *, session=None, code=None, state='unavailable', **meta):
    return {'status': status, 'captureSessionId': session, 'meta': {
        'collectionState': state, 'reason': reason, 'code': code, **meta}}


def current(session='a'):
    return sample('active', session=session, state='current')


@pytest.fixture
def notices():
    return GarrisonLifecycle()


def update(notices, snap, t=0, protocol='disabled', owner=None):
    result = notices.observe(snap, protocol, owner, now=t)
    return f'{result.title}\n{result.text}' if result else ''


def test_fast_start_skips_preparation_and_repeated_samples(notices):
    assert not update(notices, sample('locating'))
    assert update(notices, sample('waiting', 'scene_unbound'), .5) == '卫戍引擎已就绪\n进局后自动采集。'
    assert not update(notices, sample('waiting', 'scene_unbound'), 3)
    assert update(notices, current(), 4) == '已连通本局\n正在采集本局数据。'
    assert not update(notices, current(), 8)


@pytest.mark.parametrize(('target', 'display'), [('pc', 'PC 客户端'), ('emulator', '模拟器')])
def test_host_discovery_milestones_use_the_selected_target(notices, target, display):
    waiting = sample('waiting', 'waiting_game', source='host_protocol', target=target)
    assert display in update(notices, waiting, protocol='waiting_game')
    assert not update(notices, waiting, 5, 'waiting_game')
    ready = sample('waiting', 'waiting_match', source='host_protocol', target=target)
    assert '网卡' in update(notices, ready, 6, 'waiting_match')
    assert not update(notices, ready, 7, 'waiting_match')


def test_safe_capture_announces_only_a_verified_protocol_session(notices):
    active = sample('active', session='one', state='current', source='host_protocol', target='pc')
    assert not update(notices, active, protocol='capturing', owner='other')
    assert not update(notices, active, 6, protocol='capturing', owner='other')
    linked = update(notices, active, 7, protocol='capturing', owner='one')
    assert '本机网卡' in linked and '内存' not in linked


def test_pc_enhanced_lifecycle_uses_the_memory_source_and_keeps_frame_jitter_quiet(notices):
    def enhanced(status, reason=None, **meta):
        return sample(status, reason, source='pc_scene', target='pc', captureMode='enhanced', **meta)

    waiting = enhanced('waiting', 'waiting_match')
    assert update(notices, waiting, protocol='waiting_match') == '卫戍引擎已就绪\n进入卫戍对局后会自动采集。'
    active = enhanced('active', state='current', session='a')
    assert update(notices, active, 1, 'capturing', 'a') == '已连通本局\nPC 只读内存采集已接入。'
    jitter = enhanced('waiting', 'waiting_match', sceneCode='CAPTURE.FRAME_INCONSISTENT')
    assert not update(notices, jitter, 2, 'waiting_match')
    assert notices.deadline is None
    assert not update(notices, jitter, 6, 'waiting_match')
    assert not update(notices, active, 7, 'capturing', 'a')
    assert not update(notices, {**active, 'phase': 8, 'finished': True}, 8, 'finished', 'a')
    finished = {**waiting, 'lastBattle': {'captureSessionId': 'a', 'finished': True}}
    assert not update(notices, finished, 9, 'waiting_match')


@pytest.mark.parametrize('saw_final_packet', [True, False])
def test_safe_settlement_is_quiet_even_when_final_and_disconnect_arrive_together(notices, saw_final_packet):
    active = sample('active', session='a', state='current', source='host_protocol')
    assert update(notices, active, protocol='capturing', owner='a')
    if saw_final_packet:
        assert not update(notices, {**active, 'phase': 8}, 1, 'capturing', 'a')
    waiting = {**sample('waiting', 'waiting_match', source='host_protocol'),
               'lastBattle': {'captureSessionId': 'a', 'finished': True}}
    assert not update(notices, waiting, 2, 'waiting_match')
    assert not update(notices, waiting, 6, 'waiting_match')
    assert '网卡' in update(notices, {**active, 'captureSessionId': 'b'}, 8, 'capturing', 'b')


def test_slow_start_has_one_deadline_and_updates_to_armed(notices):
    locating = sample('locating')
    assert not update(notices, locating, 5)
    assert not update(notices, locating, 5.9)
    assert update(notices, locating, 6) == '卫戍引擎准备中\n正在连接模拟器。'
    assert not update(notices, locating, 8)
    waiting = sample('waiting', 'scene_unbound')
    assert '卫戍引擎已就绪' in update(notices, waiting, 9, 'waiting_match')
    assert update(notices, waiting, 10, 'opening_armed') == '卫戍引擎已就绪\n开局监听已开启，可以进局。'
    assert not update(notices, waiting, 11, 'opening_armed')


def test_memory_and_verified_protocol_are_merged_for_the_same_match(notices):
    assert not update(notices, current(), 0, 'connected')
    assert not update(notices, current(), .25, 'capturing', 'prior')
    msg = update(notices, {**current(), 'round': 4}, .8, 'capturing', 'a')
    assert msg == '已连通本局\n第 4 回合 · 内存和协议数据已接入。'
    assert not update(notices, current(), 2, 'capturing', 'a')


def test_protocol_can_arrive_after_the_first_bubble(notices):
    assert not update(notices, current(), 1, 'capturing', None)
    msg = update(notices, current(), 2, 'connected')
    assert '已连通本局' in msg and '协议' not in msg
    assert update(notices, current(), 5, 'capturing', 'a').startswith('本局实时协议已接入\n')
    assert not update(notices, current(), 9, 'capturing', 'a')


def test_debounce_interruptions_and_restore_only_the_same_session(notices):
    old = sample('old', 'read_failed', code='CAPTURE.READ_FAILED', session='a', state='last_known')
    assert not update(notices, old, 0)
    assert update(notices, current(), 1)
    assert not update(notices, old, 2)
    assert not update(notices, current(), 4)
    assert not update(notices, old, 5)
    assert update(notices, old, 8) == '卫戍采集中断\n正在重连，本局记录已保留。'
    assert not update(notices, old, 10)
    assert update(notices, {**current(), 'round': 8}, 12) == '卫戍采集已恢复\n继续记录第 8 回合。'
    assert not update(notices, current(), 13)
    assert not update(notices, old, 14)
    assert '中断' in update(notices, old, 17)
    assert '连通' in update(notices, current('b'), 19)


def test_settlement_and_intentional_stop_are_quiet(notices):
    assert update(notices, current(), 2)
    finished = sample('waiting', 'scene_finished')
    assert not update(notices, finished, 3)
    assert not update(notices, sample('waiting', 'scene_unbound'), 4)
    assert not update(notices, sample('disabled', state='disabled'), 5)
    assert not update(notices, sample('old', session='a', state='last_known'), 9)


def test_pre_match_protocol_state_changes_wake_consumers_without_report():
    from backend.app.services.garrison_protocol_capture import GarrisonProtocolCapture
    from backend.app.services.garrison_protocol_report import ProtocolAnalysis
    events = []
    reports = []
    capture = GarrisonProtocolCapture(lambda: (None, None), notify_status=lambda: events.append(
        capture.lifecycle_status()), notify=lambda *args: reports.append(args))
    analysis = ProtocolAnalysis()
    capture._publish(0, analysis, 'opening_armed')
    capture._publish(0, analysis, 'opening_armed')
    capture._publish(-1, analysis, 'connected')
    assert events == [('opening_armed', None)]
    assert reports == []


@pytest.mark.parametrize('snap', [sample('locating'), sample('waiting', 'scene_pending', code='CAPTURE.SCENE_PENDING')])
def test_listener_can_arm_before_memory_finishes_locating(notices, snap):
    assert '开局' in update(notices, snap, protocol='opening_armed')
    assert not update(notices, snap, t=3, protocol='opening_armed')
    assert notices.deadline is None


def test_unrelated_retained_sample_cannot_interrupt_current_session(notices):
    assert update(notices, current('new'))
    previous = sample('old', session='previous', state='last_known', code='CAPTURE.READ_FAILED')
    assert not update(notices, previous, 2)
    assert not update(notices, previous, 8)


def test_protocol_publication_tracks_verified_owner_separately_from_global_capture_status():
    from backend.app.services.garrison_protocol_capture import GarrisonProtocolCapture
    from backend.app.services.garrison_protocol_report import MatchScope, ProtocolAnalysis
    observed = []
    capture = GarrisonProtocolCapture(lambda: (None, None), notify_status=lambda: observed.append(
        capture.lifecycle_status()))
    analysis = ProtocolAnalysis()
    analysis.synchronize(MatchScope('match', 'mode', 'stage', 2, 3, 2))
    capture._publish(0, analysis, 'connected')
    analysis._event({'kind': 'scope', 'seats': (1, 2), 'phase': 3, 'round': 2})
    capture._publish(0, analysis, 'connected')
    analysis._identity_conflict = True
    capture._publish(0, analysis, 'connected')
    assert observed == [('connected', None), ('capturing', 'match'), ('capturing', None)]


def test_memory_success_waits_while_protocol_worker_error_is_current(notices):
    assert not update(notices, current(), protocol='worker_failed')
    assert not update(notices, current(), 5, protocol='worker_failed')
    assert notices.deadline is None
    assert '协议' in update(notices, current(), 10, 'capturing', 'a')


def test_manual_adb_selection_overrides_emulator_watch_and_only_fires_once(notices):
    waiting = sample('waiting', 'device_not_running', code='ADB.EMULATOR_NOT_RUNNING', listening=True)
    assert '等待模拟器' in update(notices, waiting)
    assert not update(notices, waiting, 30)
    required = sample('unavailable', 'read_failed', code='ADB.DEVICE_OFFLINE', manualSelectionRequired=True)
    assert notices.owns_error(required['meta'])
    assert update(notices, required, 180) == '需要选择 ADB 设备\n点击「模拟器」选择 ADB 设备。'
    assert not update(notices, required, 210)


def test_severe_error_bypasses_loss_debounce_and_owns_no_second_bubble(notices):
    assert update(notices, current())
    broken = sample('old', 'read_failed', code='ENGINE.WORKER_CRASH_LOOP', state='last_known', session='a')
    assert not update(notices, broken, 2)
    assert not notices.owns_error(broken['meta'])
    assert notices.deadline is None
    assert '恢复' in update(notices, current(), 3)


def test_starting_mid_settlement_or_with_archived_report_never_announces_connection(notices):
    old = sample('old', session='a', state='last_known')
    assert not update(notices, old, protocol='capturing', owner='a')
    waiting = {**sample('waiting', 'scene_finished'), 'lastBattle': {'captureSessionId': 'a', 'finished': True}}
    assert not update(notices, waiting, protocol='capturing', owner='a')
    assert not update(notices, sample('active', session='a', state='last_known'), 5)
    assert not update(notices, sample('active', state='current'), 6)


def test_reset_cancels_timers_and_distinguishes_connections_after_device_switch(notices):
    assert not update(notices, current(), protocol='waiting_game')
    assert notices.deadline == 1
    notices.reset()
    assert notices.deadline is None
    assert not update(notices, sample('locating'), 4)
    assert '连通' in update(notices, current(), 4.5)


@pytest.mark.parametrize('round_number', [None, 0, -1, True, 1.5, '7'])
def test_connection_only_includes_a_positive_integer_from_the_current_sample(notices, round_number):
    snap = {**current(), 'round': round_number, 'lastBattle': {'round': 12}}
    assert update(notices, snap) == '已连通本局\n正在采集本局数据。'
