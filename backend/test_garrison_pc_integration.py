"""Offline regressions for PC capture, transport switches and saved reports."""

from unittest.mock import Mock
from threading import Event

from backend.app.services.garrison_host_capture import HostCapture
from backend.app.services.garrison_pc_poll import PcScenePoll
from backend.app.services.garrison_report_store import GarrisonReportStore
from backend.app.services.garrison_scene_contract import project_garrison_game_topic
from backend.test_garrison_host_runtime import ReplayAdapter, wait_for
from backend.test_garrison_host_session import frame, full, scene
from backend.test_garrison_pc_fusion import native, shop, trace_for
from backend.test_garrison_pc_poll import Jobs
from core.pc.test_pc_garrison import SceneMemory
from core.pc.pc_battle import InconsistentPcFrame


_OWNER = (1, (10, 1., 1))


def test_verified_match_holds_historical_data_through_phase_change_but_expires_a_loss():
    roster = [{'seat': 2, 'name': 'local', '_accountDigest': 'ab' * 32}]
    sample = {**native(players=roster), 'battleClock': {'sourceFrame': 180}}
    events = []

    def read(_owner):
        if sample is None:
            raise InconsistentPcFrame('阶段切换')
        return sample or None

    def notified():
        events.append(host.take_pending_snapshot())

    host = HostCapture(notify=notified, report_store=None, read_pc_scene=read, pc_scene_owner=lambda: _OWNER)
    try:
        host.configure('pc', enhanced=True)
        match = wait_for(lambda: host.snapshot().get('captureSessionId'))
        sample = None
        hold = wait_for(lambda: host.snapshot() if host.snapshot().get('status') == 'old' else None)
        assert host.lifecycle_status() == ('capturing', match)
        assert hold['fieldStates']['battleClock']['collectionState'] == 'last_known'
        assert hold['fieldStates']['battleClock']['sourceFrame'] == 180
        assert 'battleClock' not in project_garrison_game_topic(hold)
        sample = {**native(players=roster), 'phase': 4, 'battleClock': {'sourceFrame': 1}}
        wait_for(lambda: host.snapshot().get('phase') == 4)
        assert host.snapshot()['captureSessionId'] == match

        sample = {}
        wait_for(lambda: host.snapshot().get('status') == 'old')
        sample = {**native(players=roster), 'round': host.snapshot()['round'] + 1}
        wait_for(lambda: host.snapshot().get('phase') == 3)
        assert host.lifecycle_status() == ('capturing', match)
        assert not any(event['meta'].get('reason') == 'waiting_match' for event in events)

        sample = None
        wait_for(lambda: host.snapshot().get('status') == 'old')
        wait_for(lambda: host.lifecycle_status() == ('waiting_match', None))
        assert host.snapshot()['lastBattle']['captureSessionId'] == match
    finally:
        wait_for(host.close)


def test_native_layout_launches_enhanced_capture_without_packet_or_battle_clock():
    memory = SceneMemory()
    roster = memory.wrapper(0x18, 'AutoChessScenePlayerStaticData', 'ScenePlayerStaticData')
    player = memory.obj('StaticScenePlayerData')
    memory.put(player, 0x10, '<i4xQ', 2, memory.string('sample-account'))
    card = memory.link(player, 0x38, 'PlayerCard')
    memory.put(card, 0x10, '<Q', memory.string('样本'))
    memory.put(roster, 0x10, '<Q', memory.vector('<i4xQ', [(2, player)], 'ListDict`2'))
    runtime = memory.wrapper(0x30, 'AutoChessBattleScenePlayerRunTimeData', 'ScenePlayerRunTimeData')
    memory.put(runtime, 0x10, '<Q', memory.vector('<i4xQ', [], 'ListDict`2'))
    reader = memory.capture()
    source = Mock(side_effect=AssertionError('enhanced must never construct a packet source'))
    host = HostCapture(notify=lambda: None, report_store=None, source=source,
                       read_pc_scene=lambda _owner: reader.read(), pc_scene_owner=lambda: _OWNER)
    try:
        host.configure('pc', enhanced=True)
        wait_for(lambda: host.snapshot().get('shop'))
        view = host.snapshot()
        assert view['meta']['sceneStatus'] == 'current'
        assert view['shop']['coin'] == 0 and view['shop']['refreshPrice'] == 2
        assert view['shop']['items'][0]['chessId'] == 'chess_test'
        assert view['fieldStates']['shop']['source'] == 'pc_scene'
        assert view['players'][0]['name'] == '样本' and '_accountDigest' not in view['players'][0]
        assert view.get('battleClock') is None
        source.assert_not_called()
    finally:
        wait_for(host.close)


def test_inflight_sample_cannot_span_a_phase_change_back_to_original_in_one_segment():
    trace = trace_for()
    jobs = Jobs()
    poll = PcScenePoll(lambda owner: None, executor=jobs)
    owner = (10, 1.)
    poll.tick(trace.session, owner, 10.)
    stale = jobs.jobs[0][1]
    trace.send(frame(302, scene(8, 9)) + frame(302, scene(8, 3)))
    assert trace.session.snapshot()['phase'] == 3
    stale.set_result(native(shop=shop(14, 111, 0)))
    poll.tick(trace.session, owner, 10.3)
    assert trace.session.snapshot().get('shop') is None
    assert not trace.session.pc_scene_current


def test_enhanced_to_safe_archives_memory_economy_and_requires_independent_wire_proof(tmp_path):
    adapter = ReplayAdapter()
    source = Mock(side_effect=adapter.source)
    store = GarrisonReportStore(tmp_path)
    roster = [{'seat': 2, 'name': 'local', '_accountDigest': 'ab' * 32}]
    sample = native(shop=shop(12, 10, 1), players=roster)
    host = HostCapture(notify=lambda: None, report_store=store, source=source,
                       read_pc_scene=lambda _owner: sample, pc_scene_owner=lambda: _OWNER)
    try:
        host.configure('pc', enhanced=True)
        wait_for(lambda: (host.snapshot().get('shop') or {}).get('coin') == 10)
        match = host.snapshot()['captureSessionId']
        sample = native(shop=shop(13, 10, 0), players=roster)
        wait_for(lambda: (host.snapshot().get('shop') or {}).get('freeRefreshUsedCount') == 1)
        source.assert_not_called()
        host.configure('pc')
        assert host.snapshot().get('captureSessionId') is None
        adapter.send(frame(300, full(42, 8, 3)))
        safe_match = wait_for(lambda: host.snapshot().get('captureSessionId'))
        assert safe_match != match and host.snapshot()['meta']['source'] == 'host_protocol'
        assert host.snapshot().get('shop') is None
        adapter.send(frame(302, scene(8, 7)) + frame(302, scene(8, 8)), flags=17)
        wait_for(lambda: host.snapshot().get('lastBattle'))
    finally:
        wait_for(host.close)
    saved = store.read(match, strict=True)
    assert saved['capture']['transport'] == 'pc_memory'
    rows = saved['shopHistory']['rows']
    assert [(row['seq'], row['kind'], row['coin']) for row in rows] == [(12, 'baseline', 10), (13, 'free', 10)]
    assert [row['type'] for row in saved['records'] if '刷新' in row['type']] == ['免费刷新']
def test_host_enemies_delivered_while_slow_report_read_is_blocked():
    slow_entered, release = Event(), Event()
    reads, patches = [], []
    sample = native(4, players=[{'seat': 2, 'name': 'local', '_accountDigest': 'ab' * 32}],
                    battleClock={'sourceFrame': 100}, _enemyScope='verified')
    def read_scene(owner):
        if reads:
            slow_entered.set()
            release.wait(2)
        reads.append(owner)
        return sample

    def read_enemies(owner, target):
        assert owner == _OWNER and target == ('verified', ((2, 'ab' * 32),))
        frame_no = len(patches) + 101
        return {'latestKnownFrame': frame_no, 'battleEnemies': {'sourceFrame': frame_no, 'items': [], 'seat': 2}}

    host = HostCapture(notify=lambda: None, report_store=None, read_pc_scene=read_scene, pc_scene_owner=lambda: _OWNER,
                       notify_pc_enemies=lambda: patches.append(host.take_pending_enemies()),
                       read_pc_enemies=read_enemies)
    try:
        host.configure('pc', enhanced=True)
        assert slow_entered.wait(2)
        original = host.snapshot()
        before = len(patches)
        wait_for(lambda: len(patches) >= before + 3)
        assert all(patch['captureSessionId'] == original['captureSessionId']
                   and patch['battleEnemies']['items'] == [] for _, patch in patches)
        assert host.snapshot() is original
    finally:
        release.set()
        wait_for(host.close)


