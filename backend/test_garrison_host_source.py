"""Offline coverage of host capture selection, link formats and lifecycle."""
import socket
import struct
from types import SimpleNamespace

import psutil
import pytest

from backend.app.services import garrison_host_source as host
from backend.app.services.garrison_host_source import HostSource, Target, discover_target
from backend.app.services.garrison_npcap import Observed, SourceError
from backend.app.services.garrison_packets import Endpoint, Flow, decode_segment


FLOW = Flow(Endpoint('127.0.0.1', 50123), Endpoint('127.0.0.2', 6101))


def ipv4(flow=FLOW, *, reverse=False, port=None, data=b'game'):
    src, dst = (flow.remote, flow.local) if reverse else (flow.local, flow.remote)
    tcp = struct.pack('!HHIIHHHH', src.port, port or dst.port, 42, 0, 0x5018, 0, 0, 0)
    return struct.pack('!BBHHHBBH4s4s', 0x45, 0, 40 + len(data), 0, 0, 64, 6, 0,
                       socket.inet_aton(src.address), socket.inet_aton(dst.address)) + tcp + data


@pytest.mark.parametrize('link,prefix', [
    (0, struct.pack('<I', 2)), (108, struct.pack('!I', 2)), (101, b''), (228, b''),
    (1, bytes(12) + bytes.fromhex('88a8 0001 8100 0002 0800')),
])
def test_loopback_raw_and_vlan(link, prefix):
    assert decode_segment(link, prefix + ipv4()).payload == b'game'
    assert decode_segment(link, prefix) is None


def test_ipv6_loopback_and_unknown_link():
    tcp = ipv4()[20:]
    packet = struct.pack('!IHBB16s16s', 6 << 28, len(tcp), 6, 64, bytes(16), bytes(16)) + tcp
    assert decode_segment(0, struct.pack('<I', 24) + packet).payload == b'game'
    assert decode_segment(3, packet) is None
    assert decode_segment(228, packet) is None


def process(pid, name):
    return SimpleNamespace(pid=pid, is_running=lambda: True, create_time=lambda: 3.,
                           name=lambda: name, info={'name': name})


def install_processes(monkeypatch, processes):
    monkeypatch.setattr(psutil, 'process_iter', lambda *_: processes)
    monkeypatch.setattr(host, '_list_processes_toolhelp',
                        lambda: [(p.name(), p.pid, '') for p in processes] + [('toolkit.exe', 94, '')])
    monkeypatch.setattr(psutil, 'Process', lambda pid: next(p for p in processes if p.pid == pid))


def conn(pid, remote=6101):
    return SimpleNamespace(pid=pid, type=socket.SOCK_STREAM, status='ESTABLISHED',
                           laddr=FLOW.local, raddr=(FLOW.remote.address, remote))


def test_selection_is_pid_owned_and_pc_is_independent(monkeypatch):
    processes = [process(4, 'ARKNIGHTS.EXE'), process(5, 'MuMuVMMHeadless.exe')]
    connections = [conn(1, 6150), conn(4, 443), conn(5), conn(5, 80)]
    install_processes(monkeypatch, processes)
    monkeypatch.setattr(psutil, 'net_connections', lambda **_: connections)
    assert discover_target(False).flows == frozenset({FLOW})
    assert {f.remote.port for f in discover_target(True).flows} == {443}
    assert discover_target(True).state == 'waiting_match'
    processes.append(process(6, 'Arknights.exe'))
    assert discover_target(True).state == 'ambiguous_target'
    processes[:] = [process(5, 'MuMuVMMHeadless.exe')]
    assert discover_target(True).state == 'waiting_game'


def test_socket_enumeration_denial(monkeypatch):
    install_processes(monkeypatch, [process(1, 'Arknights.exe')])
    def denied(**_):
        raise psutil.AccessDenied()
    monkeypatch.setattr(psutil, 'net_connections', denied)
    target = discover_target(True)
    assert target.state == 'discovery_unavailable'
    assert target.discovery_error == 'socket_table.AccessDenied'


def test_pc_host_source_keeps_opening_and_closing_connections_owned_by_the_game(monkeypatch):
    game = process(4, 'ARKNIGHTS.EXE')
    candidate = conn(game.pid, 443)
    unrelated = conn(27, 6001)
    install_processes(monkeypatch, [game])
    monkeypatch.setattr(psutil, 'net_connections', lambda **_: [candidate, unrelated])
    for state in ('SYN_SENT', 'SYN_RECV', 'ESTABLISHED', 'CLOSE_WAIT'):
        candidate.status = state
        assert {flow.remote.port for flow in discover_target(True).flows} == {443}
    candidate.status = 'CLOSED'
    assert discover_target(True).state == 'waiting_connection'


def test_pc_target_ignores_exited_candidates_and_rechecks_after_socket_scan(monkeypatch):
    exited, game = process(4, 'Arknights.exe'), process(5, 'Arknights.exe')
    exited.is_running = lambda: False
    install_processes(monkeypatch, [exited, game])
    monkeypatch.setattr(psutil, 'net_connections', lambda **_: [conn(game.pid)])
    assert discover_target(True).state == 'waiting_match'

    def race(**_):
        game.is_running = lambda: False
        return [conn(game.pid)]

    monkeypatch.setattr(psutil, 'net_connections', race)
    assert discover_target(True).state == 'waiting_game'


def test_windows_pc_target_finds_game_reusing_a_pid_cached_under_another_name(monkeypatch):
    cached_other = process(17, 'launcher.exe')
    game = process(17, 'Arknights.exe')
    current = [cached_other]
    install_processes(monkeypatch, current)
    monkeypatch.setattr(psutil, 'WINDOWS', True)
    monkeypatch.setattr(psutil, 'process_iter', lambda *_: [cached_other])
    monkeypatch.setattr(psutil, 'net_connections', lambda **_: [conn(17)])
    assert discover_target(True).state == 'waiting_game'
    current[:] = [game]
    assert discover_target(True).state == 'waiting_match'
    # PID recycled again between the naming snapshot and opening the candidate.
    monkeypatch.setattr(psutil, 'Process', lambda _: cached_other)
    assert discover_target(True).state == 'waiting_game'


def test_windows_process_snapshot_failure_distinct_from_game_missing(monkeypatch):
    monkeypatch.setattr(psutil, 'WINDOWS', True)
    monkeypatch.setattr(host, '_list_processes_toolhelp', lambda: [])
    assert discover_target(True).state == 'discovery_unavailable'


def test_ipv6_link_local_different_owners_on_different_adapters_is_ambiguous(monkeypatch):
    first, second = conn(5), conn(7)
    first.laddr, first.raddr = ('fe80::1%6', 53003), ('fe80::2%6', 6101)
    second.laddr, second.raddr = ('fe80::1%7', 53003), ('fe80::2%7', 6101)
    install_processes(monkeypatch, [process(5, 'MuMuNxDevice.exe')])
    monkeypatch.setattr(psutil, 'net_connections', lambda **_: [first, second])
    assert discover_target(False) == Target('ambiguous_target')


class ClockStop:
    def __init__(self, until=.15):
        self.now = 0.
        self.until = until

    def is_set(self):
        return self.now >= self.until

    def wait(self, delay):
        self.now += max(delay, .001)
        return self.is_set()


class Adapter:
    def __init__(self, packets, drops=0):
        self.packets = iter(p if isinstance(p, Observed) else Observed(i, p) for i, p in enumerate(packets))
        self.closed = False
        self.drops = drops

    def read(self):
        return next(self.packets, None)

    def lost(self):
        return self.drops

    def close(self):
        self.closed = True


def test_host_reads_only_target_both_directions_deduplicates_and_cleans_up():
    stop = ClockStop()
    up, down, unrelated = [decode_segment(101, raw) for raw in (ipv4(), ipv4(reverse=True), ipv4(port=443))]
    first = Adapter([up, down, unrelated])
    second = Adapter([up, down])
    cap = SimpleNamespace(devices=lambda: {'a', 'b'}, open=lambda name: {'a': first, 'b': second}[name])
    target = Target('waiting_match', (4, 3.), frozenset({FLOW}))
    source = HostSource(True, discover=lambda _: target, pcap_factory=lambda: cap, clock=lambda: stop.now)
    received, states, losses = [], [], []
    source.run(stop, lambda flow, packet, now: received.append((flow, packet)), states.append, lambda: losses.append(1))
    assert received == [(FLOW, up), (FLOW, down)]
    assert states == ['waiting_match'] and not losses
    assert first.closed and second.closed


def test_driver_missing_is_actionable_and_does_not_fallback():
    def missing():
        raise SourceError('npcap_missing')
    stop = ClockStop()
    source = HostSource(False, discover=lambda _: Target('waiting_connection', (5, 1.)),
                        pcap_factory=missing, clock=lambda: stop.now)
    statuses = []
    source.run(stop, lambda *_: pytest.fail('unexpected traffic'), statuses.append, lambda: None)
    assert statuses == ['npcap_missing']



def test_new_socket_rechecked_before_accepting_opening_bytes():
    stop = ClockStop()
    host = (5, 3.)
    first = Target('waiting_connection', host)
    second = Target('waiting_match', host, frozenset({FLOW}))
    choices = iter((first, second))
    packet = decode_segment(101, ipv4())
    handle = Adapter([packet])
    dep = SimpleNamespace(devices=lambda: {'eth'}, open=lambda _: handle)
    received = []
    HostSource(False, discover=lambda _: next(choices, second), pcap_factory=lambda: dep,
               clock=lambda: stop.now).run(stop, lambda f, p, _: received.append((f, p)),
                                          lambda _: None, lambda: None)
    assert received == [(FLOW, packet)] and handle.closed


def test_owner_change_flushes_queued_packets_and_closes_handles():
    stop = ClockStop(.7)
    host = (5, 3.)
    scopes = iter((Target('waiting_match', host, frozenset({FLOW})), Target('ambiguous_target')))
    handle = Adapter([decode_segment(101, ipv4())])
    dep = SimpleNamespace(devices=lambda: {'eth'}, open=lambda _: handle)
    statuses, losses = [], []
    HostSource(False, discover=lambda _: next(scopes, Target('waiting_game')), pcap_factory=lambda: dep,
               clock=lambda: stop.now).run(stop, lambda *_: None, statuses.append, lambda: losses.append(1))
    assert statuses == ['waiting_match', 'ambiguous_target', 'waiting_game']
    assert losses == [1] and handle.closed


def test_expired_battle_socket_is_closed_while_same_process_https_socket_survives():
    stop = ClockStop(.6)
    https = Flow(FLOW.local, Endpoint(FLOW.remote.address, 443))
    owner = (5, 3.)
    active = Target('waiting_match', owner, frozenset({FLOW, https}))
    surviving = Target('waiting_match', owner, frozenset({https}))
    scopes = iter((active, surviving))
    handle = Adapter([])
    dep = SimpleNamespace(devices=lambda: {'eth'}, open=lambda _: handle)
    states, lost, retired = [], [], []
    HostSource(True, discover=lambda _: next(scopes, surviving), pcap_factory=lambda: dep,
               clock=lambda: stop.now).run(stop, lambda *_: None, states.append, lambda: lost.append(1),
                                          on_flow_closed=retired.append)
    assert retired == [FLOW] and not lost and states == ['waiting_match']


@pytest.mark.parametrize('after,expected', [
    (Target('waiting_match', (5, 3.), frozenset({FLOW})), None),
    (Target('waiting_match', (5, 4.), frozenset({FLOW})), 'process_changed'),
    (Target('waiting_connection', (5, 3.)), 'owned_flows_empty'),
    (Target('waiting_game'), 'process_exited'),
    (Target('ambiguous_target'), 'target_ambiguous'),
])
def test_ownership_interruption_blocks_traffic_until_rechecked(after, expected):
    stop = ClockStop(.7)
    original = Target('waiting_match', (5, 3.), frozenset({FLOW}))
    outage = Target('discovery_unavailable', discovery_error='socket_table.AccessDenied')
    answers = iter((original, outage))
    packet = decode_segment(101, ipv4())
    old, new = Adapter([packet]), Adapter([packet])
    handles = iter((old, new))
    dep = SimpleNamespace(devices=lambda: {'eth'}, open=lambda _: next(handles))
    received, states, losses = [], [], []
    HostSource(True, discover=lambda _: next(answers, after), pcap_factory=lambda: dep,
               clock=lambda: stop.now).run(stop, lambda _, p, when: received.append(when), states.append,
                                           lambda: pytest.fail(), on_source_loss=losses.append)
    assert old.closed and states[:2] == ['waiting_match', 'discovery_unavailable']
    assert losses[0] == host.SourceLoss('ownership_discovery_failed', preserve_transport=True,
                                       previous_flows=1, discovery_error='socket_table.AccessDenied')
    assert [e.reason for e in losses[1:]] == ([expected] if expected else [])
    assert all(not e.preserve_transport for e in losses[1:])
    assert received[0] == 0.
    if after.flows:
        assert len(received) == 2 and received[1] >= .25 + host._OWNERSHIP_RETRY
    else:
        assert len(received) == 1


def test_long_failure_expires_transport_even_if_same_owner_returns(monkeypatch):
    monkeypatch.setattr(host, '_OWNERSHIP_GRACE', .5)
    stop = ClockStop(1.3)
    owner = Target('waiting_match', (4, 3.), frozenset({FLOW}))
    outage = Target('discovery_unavailable')
    dep = SimpleNamespace(devices=lambda: {'eth'}, open=lambda _: Adapter([]))
    losses, states = [], []
    HostSource(True, discover=lambda _: outage if .2 < stop.now < 1. else owner, pcap_factory=lambda: dep,
               clock=lambda: stop.now).run(stop, lambda *_: None, states.append, lambda: pytest.fail(),
                                           on_source_loss=losses.append)
    assert states == ['waiting_match', 'discovery_unavailable', 'waiting_match']
    assert [(e.reason, e.preserve_transport) for e in losses] == [
        ('ownership_discovery_failed', True), ('ownership_discovery_timeout', False)]


@pytest.mark.parametrize('owner_changed', [True, False])
def test_contributing_adapter_read_error_rechecks_owner_before_delivering_other_frames(owner_changed):
    packet = decode_segment(101, ipv4())
    stop = ClockStop(.12)
    queued = decode_segment(101, ipv4(data=b'last successful read'))
    first, second = Adapter([packet]), Adapter([decode_segment(101, ipv4(data=b'followup'))])
    original_read = first.read
    last_read = [queued]
    def failing_read():
        if stop.now > .02:
            if last_read:
                return Observed(2, last_read.pop())
            raise SourceError('capture_unavailable')
        return original_read()
    first.read = failing_read
    second_read = second.read
    second.read = lambda: second_read() if stop.now > .02 else None
    dep = SimpleNamespace(devices=lambda: {'a', 'b'}, open=lambda n: {'a': first, 'b': second}[n])
    scope = Target('waiting_match', (123, 2.), frozenset({FLOW}))
    replaced = Target('waiting_match', (123, 3.), frozenset({FLOW}))
    https = Flow(Endpoint('127.0.0.1', 51500), Endpoint('127.0.0.2', 443))
    expanded = Target('waiting_match', scope.owner, frozenset({FLOW, https}))
    received, losses = [], []
    def discover(_):
        if losses:
            return replaced if owner_changed else expanded
        return scope
    HostSource(True, discover=discover, pcap_factory=lambda: dep, clock=lambda: stop.now).run(
        stop, lambda _, __, when: received.append(when), lambda _: None, lambda: pytest.fail(),
        on_source_loss=losses.append)
    assert losses[0].reason == 'adapter_read_failed' and losses[0].driver_status == 'capture_unavailable'
    assert losses[0].preserve_transport and first.closed
    assert [e.reason for e in losses[1:]] == (['process_changed'] if owner_changed else [])
    assert len(received) == (1 if owner_changed else 3)


@pytest.mark.parametrize('fault', [None, 'prior_pending', 'pending_conflict', 'first_batch', 'later_full',
                                   'owner_changed', 'owner_raced', 'socket_restarted', 'sequence_gap', 'queue_full'])
def test_live_arrivals_during_ownership_outage_are_isolated_then_replayed(fault, monkeypatch):
    from collections import deque
    from backend.app.services.garrison_host_quarantine import HeldFlow
    from backend.app.services.garrison_host_session import HostSession
    from backend.app.services.garrison_message_rate import HostMessageRate
    from backend.app.services.garrison_packets import Segment
    from backend.test_garrison_host_session import FLOW as MATCH, OTHER, frame, full, scene

    opening, next_round = frame(300, full(822, 5, 6)), frame(302, scene(6, 3))
    start = 500 + len(opening) + (7 if fault == 'sequence_gap' else 0)
    schedule = [
        (.02, Segment(MATCH.remote, MATCH.local, 500, 16, opening)),
        (.27, Segment(MATCH.remote, MATCH.local, start, 16, next_round[:10])),
        (.28, Segment(OTHER.remote, OTHER.local, 314, 16, frame(300, full(999, 1, 3)))),
        (.32, Segment(MATCH.remote, MATCH.local, start + 10, 16, next_round[10:])),
    ]
    if fault == 'socket_restarted':
        schedule.insert(3, (.3, Segment(MATCH.local, MATCH.remote, 50, 2, b'')))
    if fault in ('prior_pending', 'pending_conflict'):
        schedule[1] = (.27, Segment(MATCH.remote, MATCH.local, start, 16,
                                    next_round[:4] + (b'XX' if fault == 'pending_conflict' else b'')))
        schedule.insert(1, (.10, Segment(MATCH.remote, MATCH.local, start + 4, 16, next_round[4:10])))
    if fault in ('first_batch', 'later_full'):
        schedule.insert(1, (.02, Segment(OTHER.local, OTHER.remote, 80, 2, b'')))
        if fault == 'later_full':
            schedule.append((.57, Segment(MATCH.remote, MATCH.local, start + len(next_round), 16,
                                          frame(300, full(822, 6, 3)))))
    if fault == 'queue_full':
        monkeypatch.setattr(HeldFlow, 'MAX_PACKETS', 1)
    pending = deque(schedule)
    snapshots, reset_events, statuses, received, lost = [], [], [], [], []
    class LiveAdapter(ClockStop):
        def __init__(self):
            super().__init__(.8)
            self.handle = None

        def open(self, _):
            frames = deque()
            def close():
                self.handle = None
                frames.clear()
            self.handle = frames
            return SimpleNamespace(read=lambda: frames.popleft() if frames else None, lost=lambda: 0, close=close)

        def wait(self, delay):
            stopped = super().wait(delay)
            while pending and pending[0][0] <= self.now:
                ts, packet = pending.popleft()
                if self.handle is None:
                    lost.append(ts)
                else:
                    self.handle.append(Observed(int(ts * 1_000_000), packet))
            return stopped
    adapter = LiveAdapter()
    before = Target('waiting_match', (20, 1.), frozenset({MATCH}))
    after = Target('waiting_match', (20, 2. if fault == 'owner_changed' else 1.), frozenset({MATCH, OTHER}))
    checks_after_outage = []
    def discover(_):
        begin = .015 if fault in ('first_batch', 'later_full') else .24
        if begin <= adapter.now < .38:
            return Target('discovery_unavailable')
        if adapter.now < .24:
            return before
        checks_after_outage.append(adapter.now)
        if fault == 'owner_raced' and len(checks_after_outage) >= 2:
            return Target('waiting_match', (20, 2.), after.flows)
        return after
    rate = HostMessageRate(lambda report: None, clock=lambda: adapter.now)
    session = HostSession(message_rate=rate)
    def receive(flow, packet, now):
        received.append(flow)
        if session.offer(flow, packet, now):
            view = session.snapshot()
            if view is not None:
                snapshots.append((now, view['round'], view['captureSessionId']))
    def interrupt(loss):
        reset_events.append(loss.reason)
        session.reset(loss.reason, preserve_transport=loss.preserve_transport)
        return session.suspended_transport
    pcap = SimpleNamespace(devices=lambda: {b'local'}, open=adapter.open)
    def buffer_release(active):
        rate.releasing_buffer = active
    HostSource(True, discover=discover, pcap_factory=lambda: pcap, clock=lambda: adapter.now).run(
        adapter, receive, statuses.append, lambda: pytest.fail(), on_source_loss=interrupt, on_flow_closed=session.drop,
        on_buffer_release=buffer_release)
    assert statuses[:2] == ['waiting_match', 'discovery_unavailable']
    assert snapshots[0][1] == 5 and OTHER not in received
    assert reset_events[0] == 'ownership_discovery_failed'
    if fault in (None, 'prior_pending', 'first_batch', 'later_full'):
        assert not lost and reset_events == ['ownership_discovery_failed']
        assert len(snapshots) >= 2 and .38 <= snapshots[1][0] < .57
        assert snapshots[1][1:] == (6, snapshots[0][2])
        adapter.now += 3.
        rate.tick()
        assert rate.latest['catchUp'] and rate.latest['messageHz'] > 0
    else:
        expected = {'owner_changed': 'process_changed', 'owner_raced': 'process_changed',
                    'socket_restarted': 'paused_socket_restarted',
                    'sequence_gap': 'ownership_buffer_sequence_gap', 'queue_full': 'ownership_buffer_limit',
                    'pending_conflict': 'ownership_buffer_conflicting_bytes'}
        assert expected[fault] in reset_events and len(snapshots) == 1 and session.snapshot() is None
        assert rate.latest is None


def test_quarantine_orders_close_after_missing_prefix_and_rejects_contradictory_retransmission():
    from backend.app.services.garrison_host_quarantine import HeldFlow
    from backend.app.services.garrison_packets import Segment, TcpStream
    held = HeldFlow(FLOW, 24, 0xfffffffe, (), 1)
    def add(ts, seq, data, flags):
        held.add(ts, b'eth', Segment(FLOW.remote, FLOW.local, seq, flags, data))
    add(1, 0xfffffffd, b'', 4)  # Stale RST behind the old sequence anchor.
    add(2, 0, b'cd', 17)       # Terminal suffix precedes its prefix in capture time.
    add(3, 0xfffffffe, b'ab', 16)
    held.add(4, b'eth', Segment(FLOW.local, FLOW.remote, 24, 16, b'after the peer closed'))
    held.verify()
    assert not held.error
    stream = TcpStream()
    stream.next_sequence = 0xfffffffe
    delivered, closed = b'', False
    for _, packet in held.packets():
        assert not closed
        delivered += stream.offer(packet, 0.).data
        closed = bool(packet.flags & 5)
    assert delivered == b'abcd' and closed
    add(4, 0xffffffff, b'Xc', 16)
    held.verify()
    assert held.error == 'ownership_buffer_conflicting_bytes'


def test_mirrored_frames_follow_capture_time_and_same_adapter_retransmits_survive():
    stop = ClockStop()
    up, down = decode_segment(101, ipv4()), decode_segment(101, ipv4(reverse=True))
    a, b = Adapter([Observed(3, up), Observed(5, up)]), Adapter([Observed(2, down), Observed(4, up)])
    dep = SimpleNamespace(devices=lambda: {'a', 'b'}, open=lambda n: {'a': a, 'b': b}[n])
    scope = Target('waiting_match', (5, 3.), frozenset({FLOW}))
    received = []
    HostSource(True, discover=lambda _: scope, pcap_factory=lambda: dep,
               clock=lambda: stop.now).run(stop, lambda _, p, __: received.append(p), lambda _: None, lambda: None)
    assert received == [down, up, up]


def test_reenumeration_hotplug_and_drop_counts():
    from backend.app.services.garrison_host_source import _Adapters
    a, b = Adapter([], 3), Adapter([], 4)
    answers = iter(({'a'}, None, {'b'}))
    def devices():
        names = next(answers)
        if names is None:
            raise SourceError('capture_unavailable')
        return names
    dep = SimpleNamespace(devices=devices, open=lambda n: {'a': a, 'b': b}[n])
    losses = []
    readers = _Adapters(dep, losses.append)
    assert readers.refresh() is None
    readers.contributors.add('a')
    readers.check_loss()
    readers.check_loss()
    assert [e.reason for e in losses] == ['adapter_drop_count_changed']
    assert (losses[0].drops_before, losses[0].drops_after) == (0, 3)
    assert losses[0].preserve_transport and losses[0].adapter != 'a'
    assert readers.refresh() is None and not a.closed
    assert readers.refresh() is None and a.closed
    readers.check_loss()
    assert [e.reason for e in losses] == ['adapter_drop_count_changed', 'adapter_removed']
    assert readers.handles == {'b': b}
    readers.close()
    assert b.closed


def test_permission_status_and_close_on_setup_failure():
    from unittest.mock import Mock
    from backend.app.services.garrison_npcap import Npcap
    lib = Mock()
    lib.pcap_create.return_value = 99
    for name in ('pcap_set_snaplen', 'pcap_set_promisc', 'pcap_set_timeout', 'pcap_set_immediate_mode', 'pcap_set_buffer_size'):
        getattr(lib, name).return_value = 0
    lib.pcap_activate.return_value = -8
    cap = object.__new__(Npcap)
    cap._lib = lib
    with pytest.raises(SourceError, match='npcap_permission'):
        cap.open(b'fake-adapter')
    lib.pcap_close.assert_called_once_with(99)
    lib.pcap_set_promisc.assert_called_once_with(99, 0)


def test_native_read_returns_timestamp_and_skips_truncated_or_non_tcp():
    import ctypes as c
    from backend.app.services import garrison_npcap as native
    data = ipv4()
    backing = c.create_string_buffer(data)
    header = native._Header(1, 123, len(data), len(data))
    def receive(handle, hptr, dptr):
        c.cast(hptr, c.POINTER(native._HeaderPtr))[0] = c.pointer(header)
        c.cast(dptr, c.POINTER(native._Bytes))[0] = c.cast(backing, native._Bytes)
        return 1
    adapter = native.NativeAdapter(SimpleNamespace(pcap_next_ex=receive), 99, 101)
    frame = adapter.read()
    assert frame.micros == 1_000_123 and frame.segment.payload == b'game'
    header.wirelen += 1
    assert adapter.read() is False


def test_socket_pid_reuse_fails_closed(monkeypatch):
    stale = process(17, 'Arknights.exe')
    stale.is_running = lambda: False
    install_processes(monkeypatch, [stale])
    monkeypatch.setattr(psutil, 'net_connections', lambda **_: [conn(17)])
    assert discover_target(True) == Target('waiting_game')


def test_discard_pending_preserves_sequence_epoch_across_match_boundary():
    from dataclasses import replace
    from backend.app.services.garrison_packets import TcpStream
    conn = TcpStream()
    packet = decode_segment(101, ipv4())
    conn.discard_pending()
    assert conn.next_sequence is None
    assert conn.offer(replace(packet, sequence=0xfffffffc, payload=b'a'), 0).data == b'a'
    assert not conn.offer(replace(packet, sequence=2, payload=b'old'), .1).data
    conn.discard_pending()
    assert conn.pending_bytes == 0 and conn.next_sequence == (1 << 32) + 5
    assert conn.offer(replace(packet, sequence=2, payload=b'old'), .2).duplicate
    assert conn.offer(replace(packet, sequence=5, payload=b'new'), .3).data == b'new'


def test_npcap_local_devices_only_and_native_lifecycle(monkeypatch):
    import ctypes as c
    from unittest.mock import Mock
    from backend.app.services import garrison_npcap as native
    lib = Mock()
    lib.pcap_lib_version.return_value = b'Npcap 1.x'
    monkeypatch.setattr(native, '_system_dll', lambda: lib)
    monkeypatch.setattr(native, '_check_access', lambda: None)
    api = native.Npcap()
    assert c.sizeof(native._Stats) == 6 * c.sizeof(c.c_uint32)
    second = native._Device(name=b'rpcap://other-machine/adapter')
    loopback = rb'\Device\NPF_Loopback'
    first = native._Device(name=loopback, next=c.pointer(second))
    def devices(pointer, error):
        c.cast(pointer, c.POINTER(native._DevicePtr))[0] = c.pointer(first)
        return 0
    lib.pcap_findalldevs.side_effect = devices
    assert api.devices() == {loopback}
    lib.pcap_freealldevs.assert_called_once()
    lib.pcap_create.return_value = 55
    for name in ('pcap_set_snaplen', 'pcap_set_promisc', 'pcap_set_timeout', 'pcap_set_immediate_mode',
                 'pcap_activate', 'pcap_datalink', 'pcap_setnonblock', 'pcap_set_buffer_size', 'pcap_compile', 'pcap_setfilter'):
        getattr(lib, name).return_value = 0
    handle = api.open(loopback)
    def stats(h, pointer):
        counters = c.cast(pointer, c.POINTER(native._Stats)).contents
        counters.drop, counters.ifdrop = 3, 4
        return 0
    lib.pcap_stats.side_effect = stats
    assert handle.lost() == 7
    lib.pcap_stats.side_effect = None
    lib.pcap_stats.return_value = -1
    assert handle.lost() is None
    lib.pcap_next_ex.return_value = 0
    assert handle.read() is None
    lib.pcap_next_ex.return_value = -1
    with pytest.raises(SourceError, match='capture_unavailable'):
        handle.read()
    handle.close()
    handle.close()
    lib.pcap_close.assert_called_once_with(55)
    lib.pcap_lib_version.return_value = b'WinPcap'
    with pytest.raises(SourceError, match='npcap_missing'):
        native.Npcap()


def test_no_handles_without_unique_target():
    stop = ClockStop()
    dep = SimpleNamespace(devices=lambda: pytest.fail('ambiguous owner started capture'))
    statuses = []
    HostSource(True, discover=lambda _: Target('ambiguous_target'), pcap_factory=lambda: dep,
               clock=lambda: stop.now).run(stop, lambda *_: None, statuses.append, lambda: None)
    assert statuses == ['ambiguous_target']


def test_restricted_driver_prompts_are_avoided_by_reporting_permission(monkeypatch):
    import sys
    from contextlib import nullcontext
    from backend.app.services import garrison_npcap as native
    fake = SimpleNamespace(HKEY_LOCAL_MACHINE=1, OpenKey=lambda *_: nullcontext('key'),
                           QueryValueEx=lambda *_: (1, 4))
    monkeypatch.setitem(sys.modules, 'winreg', fake)
    monkeypatch.setattr(native.c, 'windll', SimpleNamespace(shell32=SimpleNamespace(IsUserAnAdmin=lambda: 0)),
                        raising=False)
    with pytest.raises(SourceError, match='npcap_permission'):
        native._check_access()
    fake.QueryValueEx = lambda *_: (0, 4)
    native._check_access()


@pytest.mark.parametrize('checkpoint_failed', [False, True])
def test_pc_worker_retries_automatically_and_logs_interruption_against_original_report(
        tmp_path, monkeypatch, checkpoint_failed):
    import json
    from threading import Event
    from backend.app.logging_setup import JsonlSink, TimelineLogger
    from backend.app.services.garrison_host_capture import HostCapture
    from backend.app.services.garrison_packets import Segment
    from backend.app.services.garrison_report_store import GarrisonReportStore
    from backend.test_garrison_host_runtime import wait_for
    from backend.test_garrison_host_session import FLOW as MATCH, OTHER, frame, full, scene

    if checkpoint_failed:
        from backend.app.services import garrison_host_capture as capture_module
        class BrokenCheckpoint(capture_module.HostSession):
            def reset(self, reason='source_reset', **kwargs):
                if reason == 'worker_failed':
                    raise RuntimeError('offline checkpoint failed')
                super().reset(reason, **kwargs)
        monkeypatch.setattr(capture_module, 'HostSession', BrokenCheckpoint)
    attempts, delivered = [], Event()
    store = GarrisonReportStore(tmp_path / 'reports')
    sink = JsonlSink(tmp_path / 'diagnostic.jsonl')
    logger = TimelineLogger(sink, 'offline-test')
    def replay(stop, receive, status, loss, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            first = frame(300, full(421, 5, 6))
            receive(MATCH, Segment(MATCH.remote, MATCH.local, 100, 16, first), .1)
            raise RuntimeError('offline capture worker fault')
        final = frame(300, full(421, 6, 6)) + frame(302, scene(6, 8))
        receive(OTHER, Segment(OTHER.remote, OTHER.local, 800, 17, final), 2.)
        delivered.set()
        stop.wait(5)
    capture = HostCapture(notify=lambda: None, report_store=store,
                          source=lambda pc: SimpleNamespace(run=replay), diagnostic=logger.emit)
    try:
        capture.configure('pc')
        paused = wait_for(lambda: capture.snapshot().get('lastBattle'))
        original = paused['captureSessionId']
        assert not paused['finished']
        if not checkpoint_failed:
            assert paused['betaReport']['capture']['capture_last_close']['reason'] == 'worker_failed'
        assert delivered.wait(3)
        final = capture.snapshot()['lastBattle']
        assert final['finished'] and final['round'] == 6
        assert (final['captureSessionId'] != original) == checkpoint_failed
        assert len(attempts) == 2
    finally:
        wait_for(capture.close)
        sink.close()
    assert store.read(original, strict=True)['archive']['finished'] != checkpoint_failed
    rows = [json.loads(line) for line in sink.path.read_text(encoding='utf-8').splitlines()]
    failures = [row for row in rows if row['evt'] == 'garrison.host.source_reset'
                and row['ctx']['reason'] == 'worker_failed']
    assert len(failures) == 1
    context = failures[0]['ctx']
    assert context['target'] == 'pc' and context['source'] == 'host_protocol'
    assert context['was_active'] and not context['preserve_transport']
    assert context['exception_type'] == 'RuntimeError'
    assert (context['capture_session_id'], context['round'], context['phase']) == (original, 5, 6)


def test_pc_engine_toggle_hard_resets_transport_but_keeps_its_own_report(tmp_path):
    from queue import Queue
    from backend.app.services.garrison_host_capture import HostCapture
    from backend.app.services.garrison_packets import Segment
    from backend.app.services.garrison_report_store import GarrisonReportStore
    from backend.test_garrison_host_runtime import wait_for
    from backend.test_garrison_host_session import FLOW as MATCH, frame, full, preparation, scene

    readers = Queue()
    def start_reader(pc):
        def run(stop, receive, status, loss, **kwargs):
            seq = 50
            def send(data, flags=16):
                nonlocal seq
                receive(MATCH, Segment(MATCH.remote, MATCH.local, seq, flags, data), float(seq))
                seq += len(data)
            status('waiting_match')
            readers.put((pc, send))
            stop.wait(8)
        return SimpleNamespace(run=run)
    store = GarrisonReportStore(tmp_path)
    host = HostCapture(notify=lambda: None, report_store=store, source=start_reader)
    try:
        host.configure('pc')
        mode, send = readers.get(timeout=3)
        assert mode
        send(frame(300, full(522, 8, 3)) + frame(306, preparation([(114, 1, 0)]))
             + frame(302, scene(14, 6)) + frame(302, scene(14, 7, (51, 49))))
        pc_id = host.snapshot()['captureSessionId']
        host.configure(None)
        assert host.snapshot()['status'] == 'disabled'
        host.configure('emulator')
        mode, send = readers.get(timeout=3)
        assert not mode
        send(frame(302, scene(15, 6)))
        assert 'lastBattle' not in host.snapshot() and 'captureSessionId' not in host.snapshot()
        send(frame(300, full(522, 15, 6)))
        other_id = host.snapshot()['captureSessionId']
        assert other_id != pc_id
        host.configure('pc')
        mode, send = readers.get(timeout=3)
        assert mode
        send(frame(302, scene(15, 6)))
        assert host.snapshot()['status'] == 'waiting'
        assert host.snapshot()['lastBattle']['captureSessionId'] == pc_id
        send(frame(300, full(522, 15, 6)) + frame(302, scene(15, 8, (21, 79))), flags=17)
        final = host.snapshot()['lastBattle']
        assert final['finished'] and final['captureSessionId'] == pc_id
    finally:
        wait_for(host.close)
    pc_report = store.read(pc_id, strict=True)
    assert pc_report['rounds']['14']['boss_settlement'] == {'1': 51, '2': 49}
    assert pc_report['rounds']['15']['boss_settlement'] == {'1': 21, '2': 79}
    assert pc_report['shopHistory']['rows'][0]['round'] == 8
    assert pc_report['capture']['target'] == 'pc'
    other_report = store.read(other_id, strict=True)
    assert other_report['capture']['target'] == 'emulator'
    assert '14' not in other_report['rounds']


@pytest.mark.parametrize('link,prefix', [(101, b''), (0, struct.pack('<I', 2)),
                                         (1, bytes(12) + bytes.fromhex('0800')),
                                         (1, bytes(12) + bytes.fromhex('88a8 0001 8100 0002 0800'))])
def test_npcap_queue_filter_keeps_game_tcp_and_skips_toolkit_traffic(tmp_path, link, prefix):
    import ctypes as c
    from backend.app.services import garrison_npcap as native
    try:
        api = native.Npcap()
    except SourceError as exc:
        if str(exc) == 'npcap_missing':
            pytest.skip('Npcap not installed')
        raise
    ui = Flow(Endpoint('127.0.0.1', 53105), Endpoint('127.0.0.1', 5220))
    outside = Flow(Endpoint('192.0.2.1', 53105), Endpoint('192.0.2.2', 5220))
    packets = [prefix + ipv4(flow, data=payload) for flow, payload in
               ((ui, b'ui'), (FLOW, b'game'), (outside, b'same-port'))]
    udp = bytearray(ipv4(FLOW, data=b'unrelated'))
    udp[9] = 17
    packets.insert(0, prefix + udp)
    file = tmp_path / 'queue.pcap'
    file.write_bytes(struct.pack('<IHHIIII', 0xa1b2c3d4, 2, 4, 0, 0, 65535, link) +
                     b''.join(struct.pack('<IIII', 1, 0, len(p), len(p)) + p for p in packets))
    opening = api._lib.pcap_open_offline
    opening.argtypes, opening.restype = [c.c_char_p, native._CharBuffer], native._Handle
    handle = opening(str(file).encode('mbcs'), c.create_string_buffer(256))
    assert handle
    reader = native.NativeAdapter(api._lib, handle, link)
    try:
        native._filter_capture_queue(api._lib, handle, link, [5220])
        # Tagged frames go through the full existing decoder, including nested VLANs.
        if len(prefix) > 14:
            assert reader.read() is False
            assert reader.read().segment.payload == b'ui'
        assert reader.read().segment.payload == b'game'
        assert reader.read().segment.payload == b'same-port'
    finally:
        reader.close()


def test_installed_npcap_header_abi_with_offline_capture(tmp_path):
    """Exercise the real Windows DLL, when available, without opening a network interface."""
    import ctypes as c
    from backend.app.services import garrison_npcap as native
    try:
        api = native.Npcap()
    except SourceError as exc:
        if str(exc) == 'npcap_missing':
            pytest.skip('Npcap not installed on this host')
        raise
    data = ipv4()
    file = tmp_path / 'test.pcap'
    file.write_bytes(struct.pack('<IHHIIII', 0xa1b2c3d4, 2, 4, 0, 0, 65535, 101)
                     + struct.pack('<IIII', 1700000000, 67000, len(data), len(data)) + data)
    opening = api._lib.pcap_open_offline
    opening.argtypes = [c.c_char_p, native._CharBuffer]
    opening.restype = native._Handle
    errors = c.create_string_buffer(256)
    handle = opening(str(file).encode('mbcs'), errors)
    assert handle, errors.value
    reader = native.NativeAdapter(api._lib, handle, api._lib.pcap_datalink(handle))
    try:
        result = reader.read()
        assert result == Observed(1700000000067000, decode_segment(101, data))
    finally:
        reader.close()
