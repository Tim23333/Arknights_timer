"""Immutable, bounded key evidence shared with the existing single archive writer."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import logging
import sys
from threading import RLock
from ..storage.garrison_budget import ArchiveWorkBudget


_LOG = logging.getLogger(__name__)
PENDING_LIMIT = 2 * 1024 * 1024
RECORD_LIMIT = 1024
MATCH_LIMIT = 8 * 1024 * 1024


class EvidenceWorkBudget(ArchiveWorkBudget):
    """One allowance for pending protocol transactions AND journal versions."""

    def __init__(self, parent=None):
        super().__init__(PENDING_LIMIT, session_limit=4)
        self.parent = parent

    def replace(self, owner, amount, versions=(), sessions=()):
        versions, sessions = tuple(versions), tuple(sessions)
        with self._lock:
            before = dict(self._owners)
            if not super().replace(owner, amount, versions, sessions):
                return False
            unique = {key: value for _, items, _ in self._owners.values() for key, value in items.items()}
            size = sum(value for value, _, _ in self._owners.values())
            groups = {session for _, _, group in self._owners.values() for session in group}
            if (len(unique) > RECORD_LIMIT or self.parent and not self.parent.replace(
                    ('garrison-key-evidence', id(self)), size, unique.values(), groups)):
                self._owners = before
                return False
            return True


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    event_id: str
    revision: int
    payload: str
    size: int

    @property
    def memory_bytes(self):
        return sys.getsizeof(self) + sys.getsizeof(self.payload) + sys.getsizeof(self.event_id) + 96


class EvidenceJournal:
    def __init__(self, match, *, budget=None):
        self.match, self.budget = match, budget
        self._lock = RLock()
        self._pending, self._last = {}, {}
        self.revision = self.committed = self.gaps = 0
        self._total = 0
        self.failure = False
        self._retired = False

    def record(self, number, metric, source, value, observed_at='', source_frame=None):
        identity = self.match, number, metric, source
        content = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        digest = sha256((json.dumps(identity, separators=(',', ':')) + content).encode('utf-8')).hexdigest()
        with self._lock:
            if self._last.get(identity) == digest:
                return True
            document = {'contractVersion': 1, 'eventId': digest, 'match': self.match, 'round': number,
                        'metric': metric, 'source': source, 'observedAt': observed_at,
                        'sourceFrame': source_frame, 'value': value, 'revision': self.revision + 1}
            payload = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            entry = EvidenceRecord(digest, self.revision + 1, payload, len(payload.encode('utf-8')))
            records = (*self._pending.values(), entry)
            last_weight = sum(sys.getsizeof(key) + sys.getsizeof(value) + 192 for key, value in self._last.items()) + 256
            persistent_full = self._total + entry.size > MATCH_LIMIT
            if (len(records) > RECORD_LIMIT or sum(row.memory_bytes for row in records) > PENDING_LIMIT
                    or persistent_full
                    or self.budget and not self.budget.replace(('evidence', self.match), last_weight, records, (self.match,))):
                self.gaps += 1
                if self.gaps == 1 or self.gaps % 100 == 0:
                    _LOG.error('卫戍关键证据容量不足，尚未确认保存', extra={
                        'evt': 'garrison.evidence.capacity', 'match': self.match, 'round': number,
                        'metric': metric, 'gaps': self.gaps,
                        'code': 'STORAGE.CAPACITY_EXCEEDED' if persistent_full else 'UI.CAPACITY_EXCEEDED'})
                return False
            self.revision += 1
            self._total += entry.size
            self._pending[digest] = entry
            self._last[identity] = digest
            if len(self._last) > 4096:
                self._last.pop(next(iter(self._last)))
            return True

    def checkpoint(self):
        with self._lock:
            return {'_evidenceBatch': tuple(self._pending.values()), '_evidenceOwner': self,
                    '_evidenceWatermark': self.revision}

    def acknowledge(self, watermark):
        with self._lock:
            self.committed = max(self.committed, watermark)
            self._pending = {key: row for key, row in self._pending.items() if row.revision > watermark}
            self.failure = False
            if self.budget:
                # The de-duplication index is bounded and retained by this owner.
                weight = sum(sys.getsizeof(key) + sys.getsizeof(value) + 192 for key, value in self._last.items())
                self.budget.replace(('evidence', self.match), weight, self._pending.values(),
                                    (self.match,) if weight or self._pending else ())

    def retire(self):
        with self._lock:
            self._retired = True
            self._last.clear()
            if self.budget:
                self.budget.replace(('evidence', self.match), 0, self._pending.values(),
                                    (self.match,) if self._pending else ())

    def close(self):
        with self._lock:
            self._last.clear()
            if self.budget:
                self.budget.replace(('evidence', self.match), 0)

    def restore(self, state):
        with self._lock:
            watermark = state.get('committedWatermark')
            if type(watermark) is int and watermark >= 0:
                gaps, size = state.get('evidenceGaps', 0), state.get('evidenceBytes', 0)
                if any(type(value) is not int or value < 0 for value in (gaps, size)):
                    raise ValueError('证据历史缺口计数无效')
                self.committed = self.revision = watermark
                self._total = size
                self.gaps = max(self.gaps, gaps)

    def failed(self):
        with self._lock:
            self.failure = True

    def state(self):
        with self._lock:
            return {'persistenceState': 'failed' if self.failure or self.gaps else 'committed' if self.committed >= self.revision else 'pending',
                    'evidenceWatermark': self.revision, 'committedWatermark': self.committed,
                    'evidenceGaps': self.gaps, 'evidenceBytes': self._total, 'contractVersion': 1}
