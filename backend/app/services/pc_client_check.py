"""Read-only PC availability, independent of the selected capture engine."""
from collections.abc import Callable
from itertools import count
import logging
from threading import Event, Lock, Thread
from time import monotonic, time

from .garrison_host_source import detect_pc_status


_LOG = logging.getLogger(__name__)
_MAX_AGE_SECONDS = 8.


class PcClientCheck:
    def __init__(self, detect: Callable[[], str] = detect_pc_status, *, interval: float = 2.) -> None:
        self._detect = detect
        self._interval = interval
        self._lock = Lock()
        self._session: Event | None = None
        self._worker: Thread | None = None
        self._state = 'disabled'
        self._checked_at_ms = 0
        self._expires_at = 0.
        self._requests = count(1)
        self._revision = 0

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            if enabled == (self._session is not None):
                return
            self._replace_session(enabled, revision=0)
            if enabled and self._worker is None:
                self._worker = Thread(target=self._run, name='pc-client-check', daemon=True)
                self._worker.start()

    def _replace_session(self, enabled: bool, revision: int) -> None:
        """With the lock held, wake the worker and invalidate its old result."""
        if self._session is not None:
            self._session.set()
        self._session = Event() if enabled else None
        self._state = 'checking' if enabled else 'disabled'
        self._checked_at_ms = 0
        self._revision = revision

    def request_check(self) -> int:
        """Start a fresh observation, sharing an outstanding click across windows."""
        with self._lock:
            if self._session is None:
                raise ValueError('请先开启「仅检测 PC」')
            if not (self._revision and self._state == 'checking'):
                self._replace_session(True, revision=next(self._requests))
            return self._revision

    def _run(self) -> None:
        while True:
            with self._lock:
                session = self._session
                if session is None:
                    self._worker = None
                    return
            started = monotonic()
            checked_at_ms = int(time() * 1000)
            try:
                state = self._detect()
            except Exception:
                _LOG.exception('PC 端连接核查失败，将自动重试', extra={
                    'evt': 'pc.check.failed', 'code': 'CAPTURE.SOURCE_UNAVAILABLE'})
                state = 'discovery_unavailable'
            with self._lock:
                if self._session is session:
                    self._state = 'connected' if state == 'waiting_match' else state
                    self._checked_at_ms = checked_at_ms
                    self._expires_at = started + _MAX_AGE_SECONDS
            session.wait(self._interval)

    def snapshot(self) -> dict:
        with self._lock:
            if self._checked_at_ms and monotonic() >= self._expires_at:
                return {'state': 'checking', 'checked_at_ms': 0, 'revision': self._revision}
            return {'state': self._state, 'checked_at_ms': self._checked_at_ms, 'revision': self._revision}

    def protocol_state(self) -> str:
        """Share the same OS observation with the host's detection-only mode."""
        state = self.snapshot()['state']
        if state == 'connected':
            return 'waiting_match'
        if state in ('checking', 'disabled'):
            return 'waiting_device'
        return state
