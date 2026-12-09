"""One bounded archive owner; acknowledge immutable row versions only after COMMIT."""
import json
import logging
from copy import deepcopy
from threading import Condition, Event, Lock, Thread
from contextlib import nullcontext
from time import monotonic
from ..errors import TimelineError, StorageError, storage_is_full
from ..resource_control.budget import BudgetExceeded, StorageCapacityExceeded
from .garrison_shop_history import _memory_weight

_LOG = logging.getLogger(__name__)
MAX_PENDING_BYTES = 16 * 1024 * 1024
MAX_PENDING_SESSIONS = 4
_PRIVATE_PREFIXES = ('_shop', '_evidence')


def _failure_code(error):
    from .garrison_report_store import ArchiveVersionChanged
    if storage_is_full(error):
        return 'STORAGE.CAPACITY_EXCEEDED'
    if isinstance(error, ArchiveVersionChanged):
        return 'UI.REQUEST_REJECTED'
    return error.code if isinstance(error, (TimelineError, BudgetExceeded)) else 'STORAGE.WRITE_FAILED'


def _barrier_failure(error):
    """Keep retry semantics without retaining capture/JSON frames via traceback."""
    from .garrison_report_store import ArchiveVersionChanged
    if isinstance(error, TimelineError):
        code = _failure_code(error)
        kind = StorageError if isinstance(error, StorageError) else TimelineError
        return kind(code, error.message if code == error.code else None, scope=error.scope, **error.context)
    if storage_is_full(error):
        return StorageError('STORAGE.CAPACITY_EXCEEDED')
    if isinstance(error, StorageCapacityExceeded):
        return StorageCapacityExceeded(str(error))
    if isinstance(error, BudgetExceeded):
        return BudgetExceeded(str(error))
    if isinstance(error, ArchiveVersionChanged):
        return ArchiveVersionChanged(str(error))
    return StorageError('STORAGE.WRITE_FAILED', '商店历史保存失败，请检查日志后重试')


def _weight(report):
    public = {key: value for key, value in report.items() if not key.startswith(_PRIVATE_PREFIXES)}
    retained = _memory_weight(public)
    if retained > MAX_PENDING_BYTES:
        return retained
    return retained + 2 * len(json.dumps(public, ensure_ascii=False, allow_nan=False).encode('utf-8'))


class ArchiveWriter:
    def __new__(cls, store, **_options):
        gate = getattr(store, '__dict__', {}).get('_writer_lock')
        if gate is None:
            return super().__new__(cls)
        with gate:
            if store._writer is None:
                store._writer = super().__new__(cls)
            return store._writer

    def __init__(self, store, *, byte_limit=MAX_PENDING_BYTES, session_limit=MAX_PENDING_SESSIONS):
        with getattr(store, '__dict__', {}).get('_writer_lock', nullcontext()):
            if getattr(self, '_initialized', False):
                return
            self._initialize(store, byte_limit, session_limit)
            self._initialized = True

    def _initialize(self, store, byte_limit, session_limit):
        self.store = store
        self._lock = Lock()
        self._changed = Condition(self._lock)
        self._pending, self._failed, self._barriers = {}, {}, {}
        self._worker = self._active = None
        self._idle = Event()
        self._idle.set()
        self._byte_limit, self._session_limit = byte_limit, session_limit
        self._capacity_failures = 0
        self._budget = getattr(store, 'work_budget', None)
        if hasattr(type(store), 'barrier'):
            store._writer = self

    def _entries(self):
        entries = [*self._pending.values(), *self._failed.values()]
        if self._active:
            entries.append(self._active)
        return entries

    @staticmethod
    def _versions(entries):
        return {id(item): item for entry in entries for field in ('_shopBatch', '_evidenceBatch')
                for item in entry[0].get(field, ())}.values()

    def _usage(self):
        entries = self._entries()
        return sum(entry[3] for entry in entries) + sum(item.memory_bytes for item in self._versions(entries))

    def metrics(self):
        with self._lock:
            return {'pendingBytes': self._usage(), 'pendingSessions': len(self._pending),
                    'failedSessions': len(self._failed), 'capacityFailures': self._capacity_failures}

    def _start(self):
        """Called with the writer lock. Return synchronous fallback work."""
        if self._worker is not None:
            return False
        self._worker = Thread(target=self._drain, name='garrison-archive', daemon=True)
        self._idle.clear()
        try:
            self._worker.start()
            return False
        except RuntimeError as error:
            _LOG.warning('归档线程启动失败，将同步保存待写战报', exc_info=error,
                         extra={'evt': 'garrison.archive.start', 'code': 'STORAGE.ARCHIVE_SYNC_FALLBACK'})
            return True

    def submit(self, report, finished, revision, *, after_unlock=None, owner=None):
        session = report['captureSessionId']
        # Domain rows are already immutable serialized versions. They are attached
        # after copying the bounded report and are never deep-copied per checkpoint.
        prepared = self.store.with_shop_history(report)
        weight = _weight(prepared)
        fallback = False
        with self._lock:
            previous = self._pending.get(session) or self._failed.get(session)
            active = self._active if self._active and self._active[0]['captureSessionId'] == session else None
            if any(entry and (entry[2] >= revision or entry[1] and not finished) for entry in (active, previous)):
                return
            sessions = set(self._pending) | set(self._failed)
            if self._active:
                sessions.add(self._active[0]['captureSessionId'])
            prospective = [entry for entry in self._entries() if entry is not previous]
            prospective.append((prepared, finished, revision, weight, owner))
            versions = tuple(self._versions(prospective))
            report_bytes = sum(entry[3] for entry in prospective)
            if (len(sessions | {session}) > self._session_limit
                    or report_bytes + sum(item.memory_bytes for item in versions) > self._byte_limit
                    or self._budget and not self._budget.replace('writer',
                        report_bytes, versions, (entry[0]['captureSessionId'] for entry in prospective))):
                self._capacity_failures += 1
                rejected = True
            else:
                rejected = False
                # Admission precedes the report copy. Immutable row versions are
                # shared between history, pending and active checkpoints.
                snapshot = deepcopy({key: value for key, value in prepared.items() if not key.startswith(_PRIVATE_PREFIXES)})
                snapshot.update({key: value for key, value in prepared.items() if key.startswith(_PRIVATE_PREFIXES)})
                self._failed.pop(session, None)
                self._pending[session] = snapshot, finished, revision, weight, owner
                self._changed.notify_all()
                fallback = self._start()
        if rejected:
            if journal := prepared.get('_evidenceOwner'):
                journal.failed()
            _LOG.warning('卫戍归档待写容量已满，尚未确认保存', extra={
                'evt': 'garrison.archive.capacity', 'code': 'UI.CAPACITY_EXCEEDED', 'revision': revision})
            return
        if fallback:
            (after_unlock or (lambda callback: callback()))(self._drain)

    def _drain(self):
        while True:
            with self._lock:
                if self._pending:
                    key = next(iter(self._pending))
                    self._active = self._pending.pop(key)
                    report, finished, revision, _weight_bytes, _owner = self._active
                    barrier = None
                elif self._barriers:
                    barrier = next(iter(self._barriers))
                    report = None
                else:
                    self._worker = self._active = None
                    self._idle.set()
                    self._changed.notify_all()
                    return
            if barrier is not None:
                session, watermark = barrier
                try:
                    self.store.flush_shop(session)
                    success = self.store.shop_history.committed(session) >= watermark
                except Exception as error:
                    success = _barrier_failure(error)
                    _LOG.exception('商店历史保存屏障失败', extra={
                        'evt': 'garrison.archive.barrier', 'code': _failure_code(error)})
                with self._lock:
                    event, result = self._barriers.pop(barrier)
                    result.append(success)
                    event.set()
                continue
            try:
                self.store.save(report, finished=finished, revision=revision)
            except Exception as error:
                if journal := report.get('_evidenceOwner'):
                    journal.failed()
                code = _failure_code(error)
                _LOG.exception('卫戍战报归档失败 (revision=%s, finished=%s)', revision, finished,
                               extra={'evt': 'garrison.archive.save', 'code': code})
                with self._lock:
                    session = report['captureSessionId']
                    if session not in self._pending:
                        self._failed[session] = self._active
            finally:
                with self._lock:
                    report = None
                    self._active = None
                    if self._budget:
                        entries = self._entries()
                        self._budget.replace('writer', sum(entry[3] for entry in entries), self._versions(entries),
                                             (entry[0]['captureSessionId'] for entry in entries))
                    self._changed.notify_all()

    def barrier(self, session, watermark, *, timeout=2.0):
        if self.store.shop_history.committed(session) >= watermark and not self.store.shop_history.sources(session):
            return True
        key = session, watermark
        with self._lock:
            if key not in self._barriers and len(self._barriers) >= 64:
                raise BudgetExceeded('商店历史保存请求过多，请稍后重试')
            event, result = self._barriers.setdefault(key, (Event(), []))
            fallback = self._start()
        if fallback:
            self._drain()
        if not event.wait(timeout):
            return False
        if result and isinstance(result[0], Exception):
            # Multiple waiters may share this event. Raise a fresh copy so the
            # stored outcome never acquires another request's traceback.
            raise _barrier_failure(result[0]) from None
        return bool(result and result[0])

    def latest_match(self, stage, seed, *, seat=None):
        if not stage or type(seed) is not int:
            return None
        with self._lock:
            candidates = [*self._pending.values(), *self._failed.values()]
            if self._active:
                candidates.append(self._active)
            matches = [entry for entry in candidates if entry[0]['capture'].get('stageId') == stage
                       and entry[0]['capture'].get('stageSeed') == seed
                       and (seat is None or entry[0]['capture'].get('self') == seat)]
            if not matches:
                return None
            report, finished, _revision, _bytes, _owner = max(matches, key=lambda item: item[2])
            saved = {key: value for key, value in report.items() if not key.startswith(_PRIVATE_PREFIXES)}
        history = getattr(self.store, 'shop_history', None)
        if history is not None and hasattr(type(history), 'resume_state'):
            session = report['captureSessionId']
            saved.update(_shopResumeRows=history.resume_state(session),
                         _shopSourceSession=session, _shopSources=(session,),
                         _shopRowRevision=history.watermark(session))
        return {**saved, 'archive': {'finished': finished}}

    def flush(self, timeout=None, *, owner=None):
        """Wait for write attempts to drain, not a durability acknowledgement.

        Failed snapshots remain bounded in ``_failed`` and are visible through
        ``metrics()['failedSessions']`` plus structured STORAGE errors. Domain
        row watermarks advance only in store.save after a successful COMMIT.
        """
        if owner is None:
            return self._idle.wait(timeout)
        deadline = None if timeout is None else monotonic() + timeout
        with self._changed:
            while any(entry[4] == owner for entry in [*self._pending.values(), *([self._active] if self._active else [])]):
                remaining = None if deadline is None else deadline - monotonic()
                if remaining is not None and remaining <= 0:
                    return False
                self._changed.wait(remaining)
            return True
