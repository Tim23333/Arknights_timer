"""Bound packets held while the original game socket's OS ownership is unknown."""
from dataclasses import replace

from .garrison_packets import Flow, Segment, TcpStream


class HeldFlow:
    MAX_PACKETS = 1024
    MAX_BYTES = 2 * 1024 * 1024

    def __init__(self, flow: Flow, up_next: int | None, down_next: int, pending_segments, generation: int):
        self.flow = flow
        self.anchors = {'up': TcpStream(), 'down': TcpStream()}
        self.anchors['up'].next_sequence, self.anchors['down'].next_sequence = up_next, down_next
        self.pending = pending_segments
        self.generation = generation
        self.rows = []
        self._replay = []
        self.size = 0
        self.error = None

    def add(self, micros: int, adapter: bytes, packet: Segment):
        direction = self.flow.direction(packet)
        if self.error or direction is None or not (packet.payload or packet.flags & 7):
            return
        if packet.syn:
            self.error = 'paused_socket_restarted'
            return
        if self.anchors[direction].next_sequence is None:
            if packet.flags & 5:
                self.error = 'paused_socket_unverified_close'
            return
        size = self.size + len(packet.payload)
        if len(self.rows) >= self.MAX_PACKETS or size > self.MAX_BYTES:
            self.error = 'ownership_buffer_limit'
            return
        self.size = size
        self.rows.append((micros, adapter, packet, direction))

    def read(self, adapters, stop, *, drain=False):
        # On recovery consume the pre-verification backlog before resuming ordinary
        # selection. Sustained unrelated traffic must not make this drain unbounded.
        for _ in range(8 if drain else 1):
            for adapter, observed in adapters.packets(stop):
                self.add(observed.micros, adapter, observed.segment)
            if self.error or not adapters.busy or stop.is_set():
                break
        if drain and adapters.busy and not self.error:
            self.error = 'ownership_buffer_backlog'
        if adapters.generation != self.generation:
            self.error = 'ownership_buffer_adapter_loss'

    def verify(self):
        """Only release bytes that extend the old stream, even for an in-buffer FULL."""
        self._replay.clear()
        sides = {'up': [], 'down': []}
        closing_side = None
        for row in sorted(self.rows, key=lambda item: item[0]):
            _, _, packet, side = row
            start = self.anchors[side].sequence_offset(packet.sequence)
            end = start + len(packet.payload)
            closed = bool(packet.flags & 5)
            if closed and end < 0:
                continue
            if closing_side is not None and side != closing_side:
                continue
            if closed:
                closing_side = side
            self._replay.append(row)
            sides[side].append((start, end, closed, packet.payload))
        for direction, intervals in sides.items():
            # An earlier out-of-order read can already occupy the middle of a frame.
            # Use those bytes to verify continuity, without injecting them a second time.
            high = max((end for _, end, _, _ in intervals), default=0)
            for side, sequence, payload in self.pending:
                if side == direction:
                    start = sequence - self.anchors[side].next_sequence
                    if start < high:
                        payload = payload[:high - start]
                        intervals.append((start, start + len(payload), False, payload))
            covered = bytearray()
            terminal = None
            for start, end, closed, payload in sorted(intervals, key=lambda row: (row[0], row[1])):
                if start > len(covered) or (terminal is not None and end > terminal):
                    self.error = 'ownership_buffer_sequence_gap'
                    return
                overlap = max(0, start)
                end_overlap = min(len(covered), end)
                if (end_overlap > overlap and
                        covered[overlap:end_overlap] != payload[overlap - start:end_overlap - start]):
                    self.error = 'ownership_buffer_conflicting_bytes'
                    return
                if end > len(covered):
                    covered.extend(payload[len(covered) - start:])
                if closed and end >= 0:
                    if end < len(covered):
                        self.error = 'paused_socket_restarted'
                        return
                    terminal = end

    def packets(self):
        # Preserve each TCP stream's sequence order, and never advance a packet
        # across directions to a time before its missing prefix was observed.
        ready = []
        for side, anchor in self.anchors.items():
            observed = ((idx, row) for idx, row in enumerate(self._replay) if row[3] == side)
            release_at = (-1, -1)
            for idx, (micros, adapter, packet, _) in sorted(
                    observed, key=lambda item: anchor.sequence_offset(item[1][2].sequence)):
                release_at = max(release_at, (micros, idx))
                ready.append((release_at, adapter, packet))
        # A FIN can be observed before an earlier segment on a mirrored adapter.
        terminal = None
        for _, adapter, packet in sorted(ready, key=lambda row: row[0]):
            if packet.flags & 5:
                end = (packet.sequence + len(packet.payload)) & 0xffffffff
                if terminal is None:
                    terminal = adapter, replace(packet, sequence=end, payload=b'')
                if packet.payload:
                    yield adapter, replace(packet, flags=packet.flags & ~5)
            else:
                yield adapter, packet
        if terminal:
            yield terminal
