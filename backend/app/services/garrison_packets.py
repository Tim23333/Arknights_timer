"""Bounded PCAP and TCP processing for the selected AutoChess connection."""
from dataclasses import dataclass
from ipaddress import ip_address
from struct import Struct, unpack_from
from typing import BinaryIO, NamedTuple


_MAGIC = {b'\xd4\xc3\xb2\xa1': '<', b'\xa1\xb2\xc3\xd4': '>',
          b'\x4d\x3c\xb2\xa1': '<', b'\xa1\xb2\x3c\x4d': '>'}
_MASK = (1 << 32) - 1
_WINDOW = 512 * 1024
_MAX_PENDING = 128
_GAP_SECONDS = 1.5
SUPPORTED_LINKS = frozenset({0, 1, 12, 101, 108, 113, 228, 229, 276})


class Endpoint(NamedTuple):
    address: str
    port: int


def canonical_address(value: str | bytes) -> str:
    address = ip_address(value)
    mapped = getattr(address, 'ipv4_mapped', None)
    return str(mapped or address)


@dataclass(frozen=True)
class Flow:
    local: Endpoint
    remote: Endpoint

    def direction(self, packet: 'Segment') -> str | None:
        if (packet.src, packet.dst) == (self.local, self.remote):
            return 'up'
        if (packet.src, packet.dst) == (self.remote, self.local):
            return 'down'
        return None


@dataclass(frozen=True)
class Segment:
    src: Endpoint
    dst: Endpoint
    sequence: int
    flags: int
    payload: bytes

    @property
    def syn(self) -> bool:
        return bool(self.flags & 2)


class PcapError(ValueError):
    pass


def _read(stream: BinaryIO, length: int) -> bytes:
    data = stream.read(length)
    if len(data) != length:
        raise PcapError('capture_truncated')
    return data


class PcapReader:
    def __init__(self, stream: BinaryIO):
        self.stream = stream
        header = _read(stream, 24)
        endian = _MAGIC.get(header[:4])
        if endian is None:
            raise PcapError('capture_header')
        major, minor, _, _, snap, link = unpack_from(endian + 'HHIIII', header, 4)
        self.link = link & 0xffff
        if (major, minor) != (2, 4) or not 1 <= snap <= 262144 or self.link not in SUPPORTED_LINKS:
            raise PcapError('capture_format')
        self.snap = snap
        self.record = Struct(endian + 'IIII')

    def packets(self):
        while first := self.stream.read(1):
            _, _, captured, original = self.record.unpack(first + _read(self.stream, 15))
            if not 0 < captured <= min(original, self.snap):
                raise PcapError('capture_packet_size')
            payload = _read(self.stream, captured)
            yield (decode_segment(self.link, payload) if captured == original else None), captured != original


def _network_offset(link: int, data: bytes) -> tuple[int, int] | None:
    if link in (0, 108):
        if len(data) < 4:
            return None
        # NULL uses the capturing host's byte order; LOOP uses network order.
        family = int.from_bytes(data[:4], 'big')
        if link == 0 and family > 255:
            family = int.from_bytes(data[:4], 'little')
        if family == 2:
            return 0x0800, 4
        if family in (10, 23, 24, 28, 30):
            return 0x86dd, 4
        return None
    if link in (12, 101, 228, 229):
        version = data[0] >> 4 if data else 0
        if version == 4 and link != 229:
            return 0x0800, 0
        if version == 6 and link != 228:
            return 0x86dd, 0
        return None
    offsets = {1: (12, 14), 113: (14, 16), 276: (0, 20)}
    if link not in offsets:
        return None
    protocol_at, offset = offsets[link]
    if len(data) < offset:
        return None
    protocol, = unpack_from('!H', data, protocol_at)
    for _ in range(2):
        if protocol not in (0x8100, 0x88a8) or offset + 4 > len(data):
            break
        protocol, = unpack_from('!H', data, offset + 2)
        offset += 4
    return protocol, offset


def _addresses(protocol: int, packet: bytes, offset: int) -> tuple | None:
    if protocol == 0x0800 and len(packet) >= offset + 20 and packet[offset] >> 4 == 4:
        size = (packet[offset] & 15) * 4
        total, = unpack_from('!H', packet, offset + 2)
        fragment, = unpack_from('!H', packet, offset + 6)
        if size >= 20 and total >= size + 20 and not fragment & 0x3fff and packet[offset + 9] == 6:
            return (packet[offset + 12:offset + 16], packet[offset + 16:offset + 20],
                    offset + size, offset + total)
    if protocol == 0x86dd and len(packet) >= offset + 40 and packet[offset] >> 4 == 6:
        length, next_header = unpack_from('!HB', packet, offset + 4)
        cursor = offset + 40
        end = cursor + length
        for _ in range(8):
            if next_header == 6:
                return packet[offset + 8:offset + 24], packet[offset + 24:offset + 40], cursor, end
            if next_header not in (0, 43, 60) or cursor + 2 > min(end, len(packet)):
                break
            next_header, size = unpack_from('!BB', packet, cursor)
            cursor += (size + 1) * 8
    return None


def decode_segment(link: int, packet: bytes) -> Segment | None:
    header = _network_offset(link, packet)
    network = _addresses(header[0], packet, header[1]) if header else None
    if network is None:
        return None
    src, dst, cursor, end = network
    if not cursor + 20 <= end <= len(packet):
        return None
    sport, dport, seq, _, flags = unpack_from('!HHIIH', packet, cursor)
    data = cursor + ((flags >> 12) * 4)
    if not cursor + 20 <= data <= end:
        return None
    return Segment(Endpoint(canonical_address(src), sport), Endpoint(canonical_address(dst), dport),
                   seq, flags & 0x1ff, packet[data:end])


@dataclass(frozen=True)
class StreamOutput:
    data: bytes = b''
    gap: int = 0
    duplicate: bool = False


class TcpStream:
    def __init__(self):
        self.next_sequence: int | None = None
        self._pending: dict[int, tuple[float, bytes]] = {}

    @property
    def pending_bytes(self) -> int:
        return sum(len(data) for _, data in self._pending.values())

    def pending_segments(self) -> tuple[tuple[int, bytes], ...]:
        """Snapshot the buffered sequence intervals without copying their payloads."""
        return tuple((start, data) for start, (_, data) in self._pending.items())

    def resume_gap_wait(self, now: float) -> None:
        """Allow queued bytes to be filled after the capture source was temporarily paused."""
        self._pending = {start: (now, data) for start, (_, data) in self._pending.items()}

    def discard_pending(self) -> None:
        """Retire buffered bytes from the previous match, including later retransmits."""
        if self._pending:
            high_water = max(start + len(data) for start, (_, data) in self._pending.items())
            self.next_sequence = max(self.next_sequence, high_water)
            self._pending.clear()

    def sequence_offset(self, sequence: int) -> int:
        """Signed distance from the next expected byte, zero for an unobserved stream."""
        if self.next_sequence is None:
            return 0
        return ((sequence - self.next_sequence + (1 << 31)) & _MASK) - (1 << 31)

    def offer(self, segment: Segment, now: float) -> StreamOutput:
        payload = segment.payload
        sequence = (segment.sequence + segment.syn) & _MASK
        if self.next_sequence is None:
            if not payload and not segment.syn:
                return StreamOutput()
            self.next_sequence = sequence
        if not payload:
            return StreamOutput()
        start = self.next_sequence + self.sequence_offset(sequence)
        end = start + len(payload)
        if end <= self.next_sequence:
            return StreamOutput(duplicate=True)
        if start > self.next_sequence:
            old = self._pending.get(start)
            if old is None or len(payload) > len(old[1]):
                self._pending[start] = (old[0] if old else now, payload)
            return self.expire(now)
        return StreamOutput(self._extend(start, payload))

    def _extend(self, start: int, payload: bytes) -> bytes:
        pieces = [payload[self.next_sequence - start:]]
        self.next_sequence = start + len(payload)
        while self._pending:
            start = min(self._pending)
            if start > self.next_sequence:
                break
            _, payload = self._pending.pop(start)
            end = start + len(payload)
            if end > self.next_sequence:
                pieces.append(payload[self.next_sequence - start:])
                self.next_sequence = end
        return b''.join(pieces)

    def expire(self, now: float) -> StreamOutput:
        if not self._pending:
            return StreamOutput()
        if (len(self._pending) <= _MAX_PENDING and sum(len(data) for _, data in self._pending.values()) <= _WINDOW
                and now - min(heard for heard, _ in self._pending.values()) < _GAP_SECONDS):
            return StreamOutput()
        start = min(self._pending)
        missing = start - self.next_sequence
        self.next_sequence = start
        _, data = self._pending.pop(start)
        return StreamOutput(self._extend(start, data), gap=missing)
