"""Own the host capture lifetime, desktop snapshot and existing report archive."""
import logging
from dataclasses import asdict
from itertools import count
from threading import Event, RLock, Thread
from time import monotonic

from .garrison_archive_writer import ArchiveWriter
from .garrison_host_session import HostSession
from .garrison_host_source import HostSource, SourceLoss, detect_pc_status
from .garrison_message_rate import HostMessageRate


_LOG = logging.getLogger(__name__)
_CODES = {'npcap_missing': 'CAPTURE.NPCAP_MISSING', 'npcap_permission': 'CAPTURE.NPCAP_PERMISSION',
          'discovery_unavailable': 'CAPTURE.SOURCE_UNAVAILABLE', 'host_capture_unavailable': 'CAPTURE.SOURCE_UNAVAILABLE',
          'worker_failed': 'ENGINE.WORKER_CRASH_LOOP'}
_INTENTIONAL_STOPS = {'capture_reconfigured', 'capture_disabled', 'application_closed'}


class HostCapture:
    """One reader at a time, including during mode changes and shutdown."""

    def __init__(self, *, notify, report_store, source=HostSource, detect=detect_pc_status, diagnostic=None):
        self.report_store = report_store
        self._notify, self._source, self._detect = notify, source, detect
        self._diagnostic = diagnostic
        self.record_operations = None
        self._message_rate = HostMessageRate(self._record_operations)
        self._writer = ArchiveWriter(report_store) if report_store else None
        self._revision = count()
        self._lock = RLock()
        self._thread = self._session = self._stop = self._refresh = self._config = None
        self._closed = self._pending = self._dirty = False
        self._last_battle = None
        self._last_loss = None
        self._parked_pc = None
        self._status = 'disabled'
        self._view = {'status': 'disabled', 'meta': {'collectionState': 'disabled'}}

    @property
    def protocol(self):
        return self

    def status_meta(self):
        with self._lock:
            return {'protocol_status': self._status, 'protocol_code': _CODES.get(self._status)}

    def lifecycle_status(self):
        with self._lock:
            return self._status, self._view.get('captureSessionId')

    def snapshot(self):
        with self._lock:
            return self._view

    def take_pending_snapshot(self):
        with self._lock:
            self._pending = False
            return self._view

    def operations_metrics(self):
        return None

    def _record_operations(self, report):
        if self.record_operations is not None:
            self.record_operations(report)

    def operations_report(self):
        with self._lock:
            return dict(self._message_rate.latest) if self._message_rate.latest is not None else None

    def _publish(self, view, status):
        self._status, self._view = status, view
        if not self._pending:
            self._pending = True
            self._notify()

    def _source_meta(self):
        safe, pc = self._config
        return {'source': 'host_protocol' if safe else 'pc_detection',
                'target': 'pc' if pc else 'emulator'}

    def _waiting(self, status):
        source = self._source_meta()
        if (status == self._status and self._view.get('lastBattle') is self._last_battle
                and all(self._view['meta'].get(k) == v for k, v in source.items())):
            return
        code = _CODES.get(status)
        state = 'unavailable' if code else 'waiting'
        view = {'status': state, 'meta': {**source, 'collectionState': state,
                                          'reason': status, 'code': code}}
        if self._last_battle:
            view['lastBattle'] = self._last_battle
        self._publish(view, status)

    def _archive(self, view):
        if self._writer and view.get('betaReport'):
            report = view['betaReport']
            report = {**report, 'capture': {**report['capture'], **self._source_meta()}}
            self._writer.submit(report, view.get('finished') is True or view.get('phase') == 8, next(self._revision))

    def _drain_closed(self):
        for view in self._session.take_closed():
            self._archive(view)
            self._last_battle = {**view, 'finished': view.get('finished') is True or view.get('phase') == 8}

    def _log_reset(self, loss, active, preserve):
        last = self._last_battle or {}
        view = active or ({} if last.get('finished') else last)
        session_id = view.get('captureSessionId')
        key = (loss.reason, preserve, session_id, loss.adapter, loss.driver_status, loss.discovery_error)
        if active or key != self._last_loss:
            detail = {k: v for k, v in asdict(loss).items() if v is not None}
            detail.update(self._source_meta(), preserve_transport=preserve,
                          was_active=bool(active), capture_session_id=session_id,
                          round=view.get('round'), phase=view.get('phase'))
            if self._diagnostic is not None:
                level = 'info' if loss.reason in _INTENTIONAL_STOPS else 'warn'
                try:
                    self._diagnostic(level, 'garrison.host.source_reset', '卫戍主机采集源重置', **detail)
                except Exception:
                    _LOG.warning('卫戍采集源重置诊断写入失败 %s', detail, exc_info=True,
                                 extra={'evt': 'garrison.host.source_reset'})
            else:
                _LOG.info('卫戍主机采集源重置 %s', detail, extra={'evt': 'garrison.host.source_reset'})
            self._last_loss = key

    def _reset_session(self, loss):
        self._dirty = False
        self._message_rate.releasing_buffer = False
        self._message_rate.disconnect()
        if self._session is None:
            return
        active = self._view if self._status == 'capturing' else None
        preserve = bool(self._config and self._config[1] and loss.preserve_transport)
        try:
            active = self._session.snapshot()
            self._session.reset(loss.reason, preserve_transport=preserve)
            self._drain_closed()
        except Exception:
            # A decoder failure can recur while projecting its closing checkpoint.
            # Retain the last good view, retire that decoder and allow a clean retry.
            self._session = None
            preserve = False
            if active:
                self._last_battle = {**active, 'finished': active.get('phase') == 8}
            _LOG.exception('卫戍采集会话无法完成归档，将重新核验战局身份', extra={
                'evt': 'garrison.host.session_failed', 'code': 'ENGINE.WORKER_CRASH_LOOP'})
            if loss.reason not in _INTENTIONAL_STOPS and loss.reason != 'worker_failed':
                raise
        finally:
            self._log_reset(loss, active, preserve)

    def configure(self, config, *, stop_reason='capture_disabled'):
        """config is (capture_packets, pc_only), or None when dormant."""
        with self._lock:
            if self._closed or config == self._config:
                return
            if self._stop:
                self._stop.set()
                self._refresh.set()
            self._reset_session(SourceLoss(stop_reason if config is None else 'capture_reconfigured'))
            if (self._config == (True, True) and self._session is not None and self._last_battle
                    and not self._last_battle['finished']):
                # reset() cleared every decoder. A new owned FULL_STATE must prove the
                # match and roster before this report can be published as active again.
                self._parked_pc = self._session, self._last_battle
            self._session = None
            self._last_loss = None
            self._config = config
            self._last_battle = None
            if config is None:
                self._publish({'status': 'disabled', 'meta': {'collectionState': 'disabled'}}, 'disabled')
                return
            if config == (True, True) and self._parked_pc is not None:
                self._session, self._last_battle = self._parked_pc
                self._parked_pc = None
                last = self._last_battle
                if self.report_store and self.report_store.shop_history.session != last['captureSessionId']:
                    # Another capture mode may have used the shared shop history while
                    # this one was inactive. Restore only this report's own saved rows.
                    self.report_store.shop_history.resume(last['captureSessionId'], last['betaReport'],
                                                          last['stageId'], last['stageSeed'], seat=last['selfSeat'])
            self._stop = Event()
            self._refresh = Event()
            self._waiting('waiting_game')
            if self._thread is None:
                self._thread = Thread(target=self._run, name='garrison-host', daemon=True)
                self._thread.start()

    def request_pc_reconnect(self) -> bool:
        """Wake only the current PC reader; keep its sockets and session if still valid."""
        with self._lock:
            if self._closed or self._config is None or not self._config[1]:
                return False
            self._refresh.set()
            return True

    def _run(self):
        retry_delay = 1.
        while True:
            with self._lock:
                if self._config is None or self._closed:
                    self._thread = None
                    return
                safe, pc = self._config
                stop, refresh = self._stop, self._refresh
                refresh.clear()
            started = monotonic()
            try:
                if safe:
                    self._capture(pc, stop, refresh)
                else:
                    while not stop.is_set():
                        refresh.clear()
                        if stop.is_set():
                            break
                        state = self._detect()
                        self._on_status(stop, 'pc_connected' if state == 'waiting_match' else state)
                        refresh.wait(1.)
            except Exception as exc:
                if not stop.is_set():
                    _LOG.exception('卫戍主机采集线程异常', extra={
                        'evt': 'garrison.host.worker', 'code': 'ENGINE.WORKER_CRASH_LOOP'})
                    with self._lock:
                        if not stop.is_set():
                            self._reset_session(SourceLoss('worker_failed', exception_type=type(exc).__name__))
                            self._waiting('worker_failed')
                    if safe and pc:
                        if monotonic() - started >= 30.:
                            retry_delay = 1.
                        refresh.wait(retry_delay)
                        retry_delay = min(15., 2 * retry_delay)
                        continue
            if not stop.is_set():
                refresh.wait()

    def _on_status(self, stop, status):
        with self._lock:
            if not stop.is_set() and self._status != 'capturing':
                self._waiting('host_capture_unavailable' if status == 'capture_unavailable' else status)

    def _capture(self, pc, stop, refresh):
        with self._lock:
            if stop.is_set():
                return
            if self._session is None:
                self._session = HostSession(shop_history=self.report_store.shop_history if self.report_store else None,
                                            message_rate=self._message_rate)
            session = self._session
        next_publish = next_archive = 0.
        checkpoint = None

        def loss(event=SourceLoss('source_reset')):
            with self._lock:
                if not stop.is_set():
                    self._reset_session(event)
                    if self._status == 'capturing':
                        self._waiting('waiting_match')
                    return session.suspended_transport

        def tick(now):
            nonlocal next_publish, next_archive, checkpoint
            with self._lock:
                if stop.is_set():
                    return
                self._message_rate.tick()
                if not self._dirty or now < next_publish:
                    return
                self._dirty = False
                next_publish = now + .12
                view = session.snapshot()
                if not view:
                    self._waiting('waiting_match')
                    return
                view = {**view, 'meta': {**view['meta'], **self._source_meta()}}
                self._publish(view, 'capturing')
                key = (view['captureSessionId'], view['round'], view['phase'])
                if checkpoint != key or now >= next_archive:
                    self._archive(view)
                    checkpoint, next_archive = key, now + 15.

        def receive(flow, segment, now):
            with self._lock:
                if stop.is_set() or not session.offer(flow, segment, now):
                    return
                self._dirty = True
                self._drain_closed()
            tick(now)

        def flow_closed(flow):
            with self._lock:
                if not stop.is_set() and session.drop(flow):
                    self._drain_closed()
                    # The next source tick publishes either the promoted socket or the waiting state.
                    self._dirty = True

        def buffer_release(active):
            with self._lock:
                if not stop.is_set():
                    self._message_rate.releasing_buffer = active

        self._source(pc).run(stop, receive, lambda state: self._on_status(stop, state), loss,
                             on_tick=tick, on_flow_closed=flow_closed, refresh=refresh if pc else None,
                             on_source_loss=loss, on_buffer_release=buffer_release)

    def close(self):
        with self._lock:
            self.configure(None, stop_reason='application_closed')
            self._parked_pc = None
            self._closed = True
            stopped = self._thread is None
        return stopped and (self._writer is None or self._writer.flush(timeout=0))
