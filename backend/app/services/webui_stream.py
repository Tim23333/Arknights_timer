"""Bounded latest-only SSE snapshots, encoded once and shared by local clients.

Each topic owns one slot, not a queue. A slow socket can skip superseded frames;
it cannot delay a producer or retain an unbounded history. Clock and modules use
separate instances/connections so entity packets never precede a clock packet.
"""
import json
import logging
import threading
from contextlib import contextmanager
from time import monotonic
import uuid

from ..resource_control.budget import BudgetExceeded
from .http_resources import HttpResources

_LOG = logging.getLogger(__name__)
_CONTROL_PACKET_LIMIT = 1024


class LatestStream:
    """Own the local stream's sequence, deduplication and shutdown lifecycle."""

    def __init__(self, *, packet_limit=8 * 1024 * 1024, stream_limit=64 * 1024 * 1024, topic_limit=32):
        self._condition = threading.Condition()
        self._id = uuid.uuid4().hex
        self._sequence = 0
        self._slots = {}
        self._retained = self._rejected = 0
        self._control_retained = 0
        self._last_notice = -float('inf')
        self._packet_limit, self._stream_limit, self._topic_limit = packet_limit, stream_limit, topic_limit
        self._encoding = HttpResources(8 * packet_limit + 131072)
        self.closed = False

    def encode(self, data):
        # Encode outside the condition: socket writers never hold up producers.
        try:
            with self._encoding.encoded(data, compact=True, max_bytes=self._packet_limit, passthrough=False,
                                        fast_limit=self._packet_limit) as encoded:
                return encoded
        except BudgetExceeded:
            return None

    def publish(self, topic, data):
        return self.publish_encoded(topic, self.encode(data))

    def publish_encoded(self, topic, encoded):
        if not isinstance(topic, str) or len(topic) > 64:
            raise ValueError('实时消息主题无效')
        with self._condition:
            previous = self._slots.get(topic)
            if self.closed:
                return False
            if isinstance(encoded, str):
                encoded = encoded.encode('utf-8') if len(encoded) <= self._packet_limit else None
            if encoded is not None and previous and memoryview(previous[2])[previous[1]:-1] == encoded:
                return False
            sequence = self._sequence + 1
            prefix = (json.dumps({'streamId': self._id, 'sequence': sequence, 'topic': topic},
                                 separators=(',', ':'))[:-1] + ',"data":').encode('utf-8')
            weight = len(prefix) + len(encoded) + 1 if encoded is not None else 0
            old_weight = len(previous[2]) if previous and not previous[3] else 0
            if (encoded is None or weight > self._packet_limit or self._retained - old_weight + weight > self._stream_limit
                    or previous is None and len(self._slots) >= self._topic_limit):
                self._invalidate(topic, previous, old_weight)
                self._rejected += 1
                now = monotonic()
                if now - self._last_notice >= 30:
                    self._last_notice = now
                    _LOG.warning('实时消息超过传输预算，已拒绝整条消息',
                                 extra={'evt': 'webui.stream.capacity', 'code': BudgetExceeded.code})
                return False
            packet = b''.join((prefix, encoded, b'}'))
            self._sequence = sequence
            self._retained += weight - old_weight
            if previous and previous[3]:
                self._control_retained -= len(previous[2])
            self._slots[topic] = (sequence, len(prefix), packet, False)
            self._condition.notify_all()
            return True

    def _invalidate(self, topic, previous, old_weight):
        # Deliver one small tombstone instead of letting an already connected
        # viewer hold the previous sample indefinitely. The same bounded topic
        # slots hold controls, with at most 1 KiB of reserved overhead per slot.
        if ((previous is not None and previous[3])
                or (previous is None and len(self._slots) >= self._topic_limit)):
            return
        sequence = self._sequence + 1
        prefix = (json.dumps({'streamId': self._id, 'sequence': sequence, 'topic': topic,
                             'control': 'budget'}, separators=(',', ':'))[:-1] + ',"data":').encode('utf-8')
        packet = prefix + b'null}'
        if len(packet) > _CONTROL_PACKET_LIMIT:
            raise ValueError('实时消息失效标记超过控制容量')
        self._sequence = sequence
        self._retained -= old_weight
        self._control_retained += len(packet)
        self._slots[topic] = (sequence, len(prefix), packet, True)
        self._condition.notify_all()

    def _read_locked(self, cursor, timeout):
        self._condition.wait_for(lambda: self.closed or any(
            slot[0] > cursor.get(topic, 0) for topic, slot in self._slots.items()), timeout)
        return sorted((slot[0], topic, slot[2]) for topic, slot in self._slots.items()
                      if slot[0] > cursor.get(topic, 0))

    def read_after(self, cursor, timeout=1):
        """Return only newer latest slots; an empty cursor bootstraps/reconnects."""
        with self._condition:
            return self._read_locked(cursor, timeout)

    @contextmanager
    def reserved_after(self, cursor, budget, timeout=1):
        """Charge a consumer before publishers can replace its references."""
        with self._condition:
            packets = self._read_locked(cursor, timeout)
            hold = budget.reserve(sum(len(packet) + 128 for _, _, packet in packets))
        try:
            yield packets
        finally:
            packets.clear()
            hold.release()

    def stats(self):
        with self._condition:
            return {'retainedBytes': self._retained + self._control_retained, 'rejectedPackets': self._rejected}

    def close(self):
        with self._condition:
            self.closed = True
            self._slots.clear()
            self._retained = self._control_retained = 0
            self._condition.notify_all()
