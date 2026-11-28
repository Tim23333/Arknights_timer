"""Serialize archive writes outside the capture lock, retaining the latest revision per match."""
import logging
from copy import deepcopy
from threading import Event, Lock, Thread
from ..errors import TimelineError


class ArchiveWriter:
    def __init__(self, store):
        self.store = store
        self._lock = Lock()
        self._pending = {}
        self._worker = None
        self._active = None
        self._idle = Event()
        self._idle.set()

    def submit(self, report, finished, revision, *, after_unlock=None):
        session = report['captureSessionId']
        # Readers can still be drawing the published report while the next sample arrives.
        snapshot = self.store.with_shop_history(deepcopy(report))
        start_failure = None
        with self._lock:
            pending = self._pending.get(session)
            active = self._active if self._active and self._active[0]['captureSessionId'] == session else None
            if any(entry and (entry[2] >= revision or (entry[1] and not finished)) for entry in (active, pending)):
                return
            self._pending[session] = snapshot, finished, revision
            if self._worker is not None:
                return
            self._worker = Thread(target=self._drain, name='garrison-archive', daemon=True)
            self._idle.clear()
            try:
                self._worker.start()
            except RuntimeError as error:
                start_failure = error
        if start_failure is not None:
            # This caller owns the drain. Concurrent submitters only enqueue, as usual.
            logging.getLogger(__name__).warning('归档线程启动失败，将同步保存待写战报', exc_info=start_failure,
                                                extra={'evt': 'garrison.archive.start', 'code': 'STORAGE.ARCHIVE_SYNC_FALLBACK'})
            if after_unlock is None:
                self._drain()
            else:
                after_unlock(self._drain)

    def _drain(self):
        while True:
            with self._lock:
                if not self._pending:
                    self._worker = None
                    self._idle.set()
                    return
                self._active = self._pending.pop(next(iter(self._pending)))
                report, finished, revision = self._active
            try:
                self.store.save(report, finished=finished, revision=revision)
            except Exception as error:
                code = error.code if isinstance(error, TimelineError) else 'STORAGE.WRITE_FAILED'
                logging.getLogger(__name__).exception('卫戍战报归档失败 (revision=%s, finished=%s)', revision, finished,
                                                      extra={'evt': 'garrison.archive.save', 'code': code})

            finally:
                with self._lock:
                    self._active = None

    def latest_match(self, stage, seed, *, seat=None):
        if not stage or type(seed) is not int:
            return None
        with self._lock:
            candidates = list(self._pending.values())
            if self._active:
                candidates.append(self._active)
            matches = [entry for entry in candidates if entry[0]['capture'].get('stageId') == stage
                       and entry[0]['capture'].get('stageSeed') == seed
                       and (seat is None or entry[0]['capture'].get('self') == seat)]
            if matches:
                report, finished, _ = max(matches, key=lambda item: item[2])
                return {**report, 'archive': {'finished': finished}}
        return None

    def flush(self, timeout=None):
        return self._idle.wait(timeout)
