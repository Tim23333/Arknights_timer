"""Discover a local game process and deliver only its owned TCP segments."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from hashlib import blake2s
import logging
import socket
from threading import Event
from time import monotonic

import psutil

from tools.timer.process_scan import EMULATOR_PROCESS_NAMES, _list_processes_toolhelp

from .garrison_npcap import Npcap, SourceError
from .garrison_host_quarantine import HeldFlow
from .garrison_packets import Endpoint, Flow, Segment, canonical_address


_GAME_PORTS = {6001, 6101}
_PC_EXECUTABLE = 'arknights.exe'
_LIVE_STATES = {'ESTABLISHED', 'SYN_SENT', 'SYN_RECV', 'CLOSE_WAIT'}
_EMULATORS = frozenset(name.casefold() for name in EMULATOR_PROCESS_NAMES)
_LOG = logging.getLogger(__name__)
_POLL = .25
_ADAPTER_POLL = 2.
_OWNERSHIP_GRACE = 5.
_OWNERSHIP_RETRY = .05
_BURST = 64


@dataclass(frozen=True)
class Target:
    state: str
    owner: tuple[int, float] | None = None
    flows: frozenset[Flow] = frozenset()
    discovery_error: str | None = None


@dataclass(frozen=True)
class SourceLoss:
    reason: str
    preserve_transport: bool = False
    adapter: str | None = None
    drops_before: int | None = None
    drops_after: int | None = None
    previous_flows: int | None = None
    current_flows: int | None = None
    driver_status: str | None = None
    discovery_error: str | None = None
    exception_type: str | None = None
    buffered_packets: int | None = None
    buffered_bytes: int | None = None


def _endpoint(address: tuple) -> Endpoint:
    return Endpoint(canonical_address(address[0].partition('%')[0]), address[1])


def _owned_connections(connections: list, pid: int, pc_only: bool,
                       established_only: bool) -> tuple[frozenset[Flow], bool]:
    # IPv6 link-local scopes disappear in an IP packet. Two owners with identical
    # canonical tuples on different interfaces cannot be separated by that packet.
    owners = {}
    conflicts = set()
    established = set()
    for conn in connections:
        if (conn.pid != pid or conn.type != socket.SOCK_STREAM or not conn.laddr or not conn.raddr
                or conn.status not in _LIVE_STATES
                or (not pc_only and conn.raddr[1] not in _GAME_PORTS)):
            continue
        flow = Flow(_endpoint(conn.laddr), _endpoint(conn.raddr))
        raw_pair = (tuple(conn.laddr), tuple(conn.raddr))
        if owners.setdefault(flow, raw_pair) != raw_pair:
            conflicts.add(flow)
        if established_only and conn.status == psutil.CONN_ESTABLISHED:
            established.add(flow)
    local_ports = {flow.local.port for flow in owners}
    for conn in connections:
        if (conn.pid != pid and conn.laddr and conn.raddr and conn.laddr[1] in local_ports
                and conn.type == socket.SOCK_STREAM and conn.status in _LIVE_STATES):
            key = Flow(_endpoint(conn.laddr), _endpoint(conn.raddr))
            if key in owners:
                conflicts.add(key)
    # A loopback connection with both ends owned by this process has no unique uplink.
    conflicts.update(flow for flow in owners if Flow(flow.remote, flow.local) in owners)
    eligible = established if established_only else owners.keys()
    return frozenset(eligible - conflicts), bool(eligible & conflicts)


def _matching_processes(pc_only: bool) -> list[psutil.Process]:
    if not pc_only or not psutil.WINDOWS:
        names = {_PC_EXECUTABLE} if pc_only else _EMULATORS
        return [process for process in psutil.process_iter(['name'])
                if (process.info['name'] or '').casefold() in names and (not pc_only or process.is_running())]
    # On Windows process_iter may retain a previous occupant's cached name after PID reuse.
    # One OS snapshot finds all candidate names without opening every process.
    snapshot = _list_processes_toolhelp()
    if not snapshot:
        raise OSError('Windows process snapshot unavailable')
    matches = []
    for name, pid, _ in snapshot:
        if name.casefold() != _PC_EXECUTABLE:
            continue
        try:
            candidate = psutil.Process(pid)
            if candidate.name().casefold() == _PC_EXECUTABLE and candidate.is_running():
                matches.append(candidate)
        except psutil.NoSuchProcess:
            continue
    return matches


def discover_target(pc_only: bool, *, established_only: bool = False) -> Target:
    step = 'process_snapshot'
    try:
        matches = _matching_processes(pc_only)
        if not matches:
            return Target('waiting_game')
        if len(matches) != 1:
            return Target('ambiguous_target')
        process = matches[0]
        step = 'process_birth'
        birth = process.create_time()
        step = 'socket_table'
        flows, conflicting = _owned_connections(psutil.net_connections(kind='tcp'), process.pid,
                                                pc_only, established_only)
        step = 'owner_recheck'
        if not process.is_running():
            return Target('waiting_game')
        if not flows and conflicting:
            return Target('ambiguous_target')
        return Target('waiting_match' if flows else 'waiting_connection', (process.pid, birth), flows)
    except psutil.NoSuchProcess:
        return Target('waiting_game')
    except (psutil.Error, OSError, ValueError) as exc:
        # Avoid exception text, which can include usernames, paths or addresses.
        return Target('discovery_unavailable', discovery_error=f'{step}.{type(exc).__name__}')


def detect_pc_status() -> str:
    """Verify an established socket owned by the PC game without touching Npcap."""
    return discover_target(True, established_only=True).state


class _RecentCopies:
    """Discard mirrored observations on different adapters; TCP handles retransmits."""
    def __init__(self):
        self.seen = OrderedDict()

    def is_copy(self, adapter: bytes, packet: Segment, now: float) -> bool:
        while self.seen and (now - next(iter(self.seen.values()))[1] > .2):
            self.seen.popitem(last=False)
        key = (packet.src, packet.dst, packet.sequence, packet.flags, len(packet.payload),
               blake2s(packet.payload, digest_size=12).digest())
        entry = self.seen.get(key)
        if entry and adapter != entry[0]:
            return True
        self.seen[key] = (adapter, now)
        self.seen.move_to_end(key)
        if len(self.seen) > 4096:
            self.seen.popitem(last=False)
        return False


class _Adapters:
    def __init__(self, pcap: Npcap, on_loss: Callable[[SourceLoss], None]):
        self.pcap, self.on_loss = pcap, on_loss
        self.handles = {}
        self.drops = {}
        self.contributors = set()
        self.generation = 0
        self.enumeration_failed = False
        self.busy = False
        self.failures = frozenset()

    def remove(self, name: bytes) -> None:
        self.handles.pop(name).close()
        self.drops.pop(name, None)
        self.contributors.discard(name)

    def _loss(self, name: bytes, reason: str, **detail) -> None:
        if name in self.contributors:
            self.generation += 1
            raw_name = name if isinstance(name, bytes) else name.encode()
            adapter = blake2s(raw_name, digest_size=6).hexdigest()
            self.on_loss(SourceLoss(reason, preserve_transport=True, adapter=adapter, **detail))

    def close(self) -> None:
        for name in tuple(self.handles):
            self.remove(name)

    def refresh(self) -> str | None:
        try:
            names = self.pcap.devices()
        except SourceError as exc:
            if not self.handles or str(exc) == 'npcap_permission':
                raise
            # A transient enumeration error does not invalidate existing handles.
            if not self.enumeration_failed:
                _LOG.warning('卫戍网卡列表刷新失败，将重试', extra={
                    'evt': 'garrison.protocol.adapters', 'code': 'CAPTURE.SOURCE_UNAVAILABLE'})
            self.enumeration_failed = True
            return None
        self.enumeration_failed = False
        for name in self.handles.keys() - names:
            self._loss(name, 'adapter_removed')
            self.remove(name)
        failures = set()
        for name in sorted(names - self.handles.keys()):
            try:
                self.handles[name] = self.pcap.open(name)
                self.drops[name] = 0
            except SourceError as exc:
                failures.add(str(exc))
        if self.handles:
            if failures and failures != self.failures:
                _LOG.warning('部分卫戍网卡待重连，可用 %d，原因 %s', len(self.handles), ','.join(sorted(failures)),
                             extra={'evt': 'garrison.protocol.adapters', 'code': 'CAPTURE.SOURCE_UNAVAILABLE'})
            self.failures = frozenset(failures)
            return None
        return next((s for s in ('npcap_permission', 'capture_unavailable') if s in failures), 'waiting_adapter')

    def check_loss(self) -> None:
        for name, handle in tuple(self.handles.items()):
            try:
                count = handle.lost()
            except SourceError as exc:
                self._loss(name, 'adapter_stats_failed', driver_status=str(exc))
                self.remove(name)
                continue
            if count is None:
                continue
            previous = self.drops[name]
            if count != previous:
                self.drops[name] = count
                self._loss(name, 'adapter_drop_count_changed', drops_before=previous, drops_after=count)

    def packets(self, stop: Event):
        self.busy = False
        for name, handle in tuple(self.handles.items()):
            for _ in range(_BURST):
                if stop.is_set():
                    return
                try:
                    packet = handle.read()
                except SourceError as exc:
                    self._loss(name, 'adapter_read_failed', driver_status=str(exc))
                    self.remove(name)
                    break
                if packet is None:
                    break
                if packet is not False:
                    yield name, packet
            else:
                self.busy = True


class HostSource:
    def __init__(self, pc_only: bool, *, discover: Callable[[bool], Target] = discover_target,
                 pcap_factory: Callable[[], Npcap] = Npcap, clock: Callable[[], float] = monotonic):
        self.pc_only, self.discover = pc_only, discover
        self.pcap_factory, self.clock = pcap_factory, clock

    def run(self, stop: Event, on_segment: Callable[[Flow, Segment, float], None],
            on_status: Callable[[str], None], on_loss: Callable[[], None], *,
            on_tick: Callable[[float], None] | None = None,
            on_flow_closed: Callable[[Flow], None] | None = None, refresh: Event | None = None,
            on_source_loss: Callable[[SourceLoss], tuple[Flow, int | None, int, tuple] | None] | None = None,
            on_buffer_release: Callable[[bool], None] | None = None) -> None:
        """An optional refresh event wakes the reader on a rescan or shutdown."""
        published = None
        wait = (refresh or stop).wait

        def report_loss(event: SourceLoss):
            if on_source_loss is None:
                on_loss()
            else:
                if event.preserve_transport and not self.pc_only:
                    event = replace(event, preserve_transport=False)
                return on_source_loss(event)

        def status(value: str):
            nonlocal published
            if value != published:
                published = value
                on_status(value)

        while not stop.is_set():
            if refresh is not None:
                refresh.clear()
                if stop.is_set():
                    return
            try:
                adapters = _Adapters(self.pcap_factory(), report_loss)
            except SourceError as exc:
                status(str(exc))
                wait(_ADAPTER_POLL)
                continue
            try:
                self._capture(stop, adapters, on_segment, status, report_loss, on_tick, on_flow_closed, refresh,
                              on_buffer_release)
            except SourceError as exc:
                report_loss(SourceLoss('adapter_enumeration_failed', driver_status=str(exc)))
                status(str(exc))
            finally:
                adapters.close()
            if not stop.is_set():
                wait(_ADAPTER_POLL)

    def _capture(self, stop, adapters, on_segment, status, on_loss, on_tick, on_flow_closed, refresh,
                 on_buffer_release=None):
        target = Target('waiting_game')
        by_tuple = {}
        copies = _RecentCopies()
        next_scan = next_adapters = next_stats = urgent_scan = 0.
        adapter_error = None
        ownership_paused_at = None
        held = None
        verified_generation = adapters.generation
        wait = (refresh or stop).wait

        def discard_held(reason):
            nonlocal held
            loss = SourceLoss(reason, previous_flows=len(target.flows),
                              buffered_packets=len(held.rows) if held is not None else None,
                              buffered_bytes=held.size if held is not None else None)
            adapters.close()
            held = None
            on_loss(loss)

        def hold_selected(selected):
            if held is not None:
                for micros, name, _, packet, _ in selected:
                    held.add(micros, name, packet)

        def deliver(rows, now, reverified=frozenset()):
            for _, name, flow, packet, generation in sorted(rows, key=lambda entry: entry[0]):
                if stop.is_set():
                    break
                if ((flow in reverified or generation == adapters.generation) and flow in target.flows
                        and not copies.is_copy(name, packet, now)):
                    on_segment(flow, packet, now)

        def update(candidate: Target):
            nonlocal target, by_tuple, copies, next_adapters, adapter_error, ownership_paused_at, held
            now = self.clock()
            if (held is not None and now - ownership_paused_at < _OWNERSHIP_GRACE
                    and candidate.owner == target.owner and held.flow in candidate.flows):
                adapters.check_loss()
                held.read(adapters, stop, drain=True)
                if not held.error and not stop.is_set():
                    # The bounded backlog drain can span a process exit or socket
                    # replacement. Check the table again just before releasing it.
                    candidate = self.discover(True)
                    now = self.clock()
            if ownership_paused_at is not None and now - ownership_paused_at >= _OWNERSHIP_GRACE:
                discard_held('ownership_discovery_timeout')
                target = Target('discovery_unavailable')
                ownership_paused_at = None
            if self.pc_only and candidate.state == 'discovery_unavailable' and target.owner:
                if ownership_paused_at is None:
                    ownership_paused_at = now
                    by_tuple = {}
                    anchor = on_loss(SourceLoss('ownership_discovery_failed', preserve_transport=True,
                                                previous_flows=len(target.flows),
                                                discovery_error=candidate.discovery_error))
                    if anchor is not None and anchor[0] in target.flows:
                        held = HeldFlow(*anchor, adapters.generation)
                    else:
                        adapters.close()
                return
            resumed = ownership_paused_at is not None
            ownership_paused_at = None
            if resumed:
                next_adapters = 0.
            if held is not None:
                if candidate.owner != target.owner or held.flow not in candidate.flows:
                    if candidate.owner == target.owner and target.flows & candidate.flows:
                        discard_held('paused_flow_retired')
                    else:
                        adapters.close()
                        held = None
                else:
                    if not held.error:
                        held.verify()
                    if held.error:
                        discard_held(held.error)
                    else:
                        if on_buffer_release is not None:
                            on_buffer_release(True)
                        try:
                            for name, packet in held.packets():
                                if stop.is_set():
                                    break
                                if not copies.is_copy(name, packet, now):
                                    on_segment(held.flow, packet, now)
                        finally:
                            if on_buffer_release is not None:
                                on_buffer_release(False)
                        held = None
            if candidate.owner != target.owner:
                # Discard queued frames when the process exits or the PID is reused.
                if target.owner is not None:
                    adapters.close()
                    reason = {'ambiguous_target': 'target_ambiguous', 'waiting_game': 'process_exited',
                              'discovery_unavailable': 'ownership_discovery_failed'}.get(
                                  candidate.state, 'process_changed')
                    on_loss(SourceLoss(reason, previous_flows=len(target.flows), current_flows=len(candidate.flows),
                                       discovery_error=candidate.discovery_error))
                copies = _RecentCopies()
                next_adapters = 0.
                adapter_error = None
            elif target.flows and candidate.flows.isdisjoint(target.flows):
                copies = _RecentCopies()
                adapters.contributors.clear()
                reason = 'owned_flows_disjoint' if candidate.flows else 'owned_flows_empty'
                on_loss(SourceLoss(reason, previous_flows=len(target.flows), current_flows=len(candidate.flows)))
            elif on_flow_closed is not None:
                # A web/lobby socket can outlive a match even when its FIN was missed.
                for retired in target.flows - candidate.flows:
                    on_flow_closed(retired)
            if resumed or candidate != target:
                by_tuple = {}
                for flow in candidate.flows:
                    by_tuple[(flow.local, flow.remote)] = flow
                    by_tuple[(flow.remote, flow.local)] = flow
            target = candidate

        while not stop.is_set():
            if refresh is not None and refresh.is_set():
                refresh.clear()
                if stop.is_set():
                    return
                next_scan = next_adapters = 0.
            now = self.clock()
            if on_tick is not None:
                on_tick(now)
            if now >= next_scan:
                update(self.discover(self.pc_only))
                next_scan = self.clock() + (_OWNERSHIP_RETRY if ownership_paused_at is not None else _POLL)
            if ownership_paused_at is not None:
                status('discovery_unavailable')
                if held is not None:
                    held.read(adapters, stop)
                    if held.error:
                        discard_held(held.error)
                wait(.01)
                continue
            if target.owner is None:
                status(target.state)
                wait(_POLL)
                continue
            if now >= next_adapters:
                adapter_error = adapters.refresh()
                next_adapters = now + _ADAPTER_POLL
            if now >= next_stats:
                adapters.check_loss()
                next_stats = now + 1.
            status(adapter_error or (target.state if adapters.handles else 'waiting_adapter'))
            selected = []
            batch_target = target
            reverified_flows = frozenset()
            for name, observed in adapters.packets(stop):
                packet = observed.segment
                endpoints = (packet.src, packet.dst)
                flow = by_tuple.get(endpoints)
                if flow is None and now >= urgent_scan and (
                        packet.src.port in _GAME_PORTS or packet.dst.port in _GAME_PORTS
                        or (self.pc_only and packet.syn)):
                    # A new battle socket can send its opening message before the next poll.
                    # Check OS ownership before passing even the first byte to the decoder.
                    if self.pc_only and selected and adapters.generation == verified_generation:
                        # These packets already matched the verified table before this
                        # new socket appeared. Its probe must not erase their first FULL.
                        deliver(selected, now)
                        selected.clear()
                    urgent_scan = now + .05
                    previous = target
                    update(self.discover(self.pc_only))
                    if target.owner != previous.owner or ownership_paused_at is not None:
                        hold_selected(selected)
                        selected.clear()
                        next_scan = min(next_scan, self.clock() + _OWNERSHIP_RETRY)
                        break
                    if not previous.flows <= target.flows:
                        selected = [row for row in selected if row[2] in target.flows]
                    flow = by_tuple.get(endpoints)
                if flow:
                    adapters.contributors.add(name)
                    selected.append((observed.micros, name, flow, packet, adapters.generation))
            # A contributor loss can occur while draining handles. Verify the owner and
            # socket table again before offering any post-loss bytes to the retained stream.
            if self.pc_only and adapters.generation != verified_generation:
                verified_generation = adapters.generation
                previous_owner = target.owner
                update(self.discover(True))
                if target.owner != previous_owner or ownership_paused_at is not None:
                    hold_selected(selected)
                    selected.clear()
                    next_scan = min(next_scan, self.clock() + _OWNERSHIP_RETRY)
                elif target.owner == batch_target.owner:
                    # A read error can follow a successful read on the same handle.
                    # Keep those bytes when ownership held across the entire batch;
                    # discarding them here could create a real downstream TCP gap.
                    reverified_flows = target.flows & batch_target.flows
            deliver(selected, now, reverified_flows)
            if not adapters.busy:
                wait(.01 if adapters.handles else _POLL)
