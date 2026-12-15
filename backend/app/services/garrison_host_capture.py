"""Own the host capture lifetime, desktop snapshot and existing report archive."""
import logging
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timezone
from threading import Event, RLock, Thread
from time import monotonic
from uuid import uuid4

from .garrison_archive_writer import ArchiveWriter
from .garrison_clock import PcGarrisonClock
from .garrison_enemy_lane import PcEnemyLane
from .garrison_host_session import HostSession
from .garrison_host_source import HostSource, SourceLoss
from .garrison_message_rate import HostMessageRate
from .garrison_pc_poll import PcScenePoll
from .garrison_pc_protocol import PcProtocolLane
from .garrison_pc_session import PcMemorySession
from .garrison_evidence import EvidenceWorkBudget
from ..errors import StorageError


_LOG = logging.getLogger(__name__)
_CODES = {'npcap_missing': 'CAPTURE.NPCAP_MISSING', 'npcap_permission': 'CAPTURE.NPCAP_PERMISSION',
          'discovery_unavailable': 'CAPTURE.SOURCE_UNAVAILABLE', 'host_capture_unavailable': 'CAPTURE.SOURCE_UNAVAILABLE',
          'worker_failed': 'ENGINE.WORKER_CRASH_LOOP'}
_INTENTIONAL_STOPS = {'capture_reconfigured', 'capture_disabled', 'application_closed'}
_PC_PHASE_SWITCH_GRACE = 2.5
_PC_PHASE_TRANSIENT_CODES = frozenset({
    'CAPTURE.FRAME_INCONSISTENT', 'CAPTURE.READ_FAILED', 'CAPTURE.READ_TIMEOUT', 'CAPTURE.SOURCE_UNAVAILABLE',
})


class _MemoryScene:
    """Feed completed scene reads through the same timeout and error handling as before."""

    pc_scene_scope = None

    def __init__(self) -> None:
        self.sample = None
        self.pc_scene_current = False

    def apply_pc_scene(self, sample: dict | None) -> bool:
        self.sample = sample
        current = sample is not None
        changed = current or self.pc_scene_current
        self.pc_scene_current = current
        return changed


class HostCapture:
    """One reader at a time, including during mode changes and shutdown."""

    def __init__(self, *, notify, report_store, source=HostSource, diagnostic=None, read_pc_scene=None,
                 pc_scene_owner=None, enable_pc_scene=None, pc_protocol_source=None,
                 read_pc_enemies=None, notify_pc_enemies=None, read_pc_clock=None, publish_pc_clock=None):
        self.report_store = report_store
        self._notify, self._source = notify, source
        self._diagnostic = diagnostic
        self._scene_poll = PcScenePoll(read_pc_scene) if read_pc_scene is not None else None
        self._pc_scene_owner = pc_scene_owner
        self._enemy_lane = (PcEnemyLane(read_pc_enemies, pc_scene_owner, notify_pc_enemies, self._name_enemies)
                            if read_pc_enemies and notify_pc_enemies and pc_scene_owner else None)
        self._clock_lane = (PcGarrisonClock(read_pc_clock, pc_scene_owner, publish_pc_clock)
                            if read_pc_clock and publish_pc_clock and pc_scene_owner else None)
        self._enable_pc_scene = enable_pc_scene
        self._pc_protocol_source = pc_protocol_source
        self._enhanced = False
        self.record_operations = None
        self._message_rate = HostMessageRate(self._record_operations)
        self._archive_owner = uuid4().hex
        self._writer = ArchiveWriter(report_store) if report_store else None
        self._evidence_budget = EvidenceWorkBudget(report_store.work_budget if report_store else None)
        self._revision = 0
        self._failed_checkpoint = None
        self._lock = RLock()
        self._thread = self._session = self._stop = self._refresh = self._config = None
        self._closed = self._pending = self._dirty = False
        self._last_battle = None
        self._last_loss = None
        self._parked_pc = None
        self._pc_memory = None
        self._parked_memory = None
        self._status = 'disabled'
        self._view = {'status': 'disabled', 'meta': {'collectionState': 'disabled'}}
        from .garrison_runtime import reliability_build
        self._build = reliability_build()
        _LOG.info('卫戍可靠性合同 v1，已加载代码 %s', self._build['fingerprint'],
                  extra={'evt': 'garrison.runtime.loaded'})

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

    def _name_enemies(self, rows):
        return self._pc_memory.name_enemy_rows(rows)

    def take_pending_enemies(self):
        return self._enemy_lane.take_pending() if self._enemy_lane else (False, None)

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
        meta = {'source': 'host_protocol', 'target': self._config, 'reliabilityBuild': self._build}
        if self._enhanced:
            meta.update(source='pc_scene', captureMode='enhanced', transport='pc_memory',
                        sceneStatus=self._scene_poll.status if self._scene_poll else 'unavailable')
            meta['sceneCode'] = self._scene_poll.code if self._scene_poll else 'CAPTURE.SOURCE_UNAVAILABLE'
            meta['sceneLastSuccessAt'] = self._scene_poll.last_success_at if self._scene_poll else None
            if self._scene_poll and self._scene_poll.issues:
                meta['sceneIssues'] = dict(self._scene_poll.issues)
        return meta

    def _waiting(self, status):
        source = self._source_meta()
        if (status == self._status and self._view.get('lastBattle') is self._last_battle
                and self._view['meta'].get('captureMode') == source.get('captureMode')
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
            source = self._source_meta()
            if self._enhanced:
                source['source'] = 'timeline_memory'
                if self._pc_memory is not None:
                    report = self._pc_memory.archive_report(report)
            if view.get('meta', {}).get('transport') == 'host_protocol':
                source.update(source='host_protocol', transport='host_protocol')
            report = {**report, 'capture': {**report['capture'], **source}}
            self._revision += 1
            self._writer.submit(report, view.get('finished') is True or view.get('phase') == 8, self._revision,
                                owner=self._archive_owner)

    def _resume_report(self, identity, names, number):
        return self._restore_report(self.report_store.host_history, identity, names, number)

    def _resume_memory_report(self, match_key: str, number: int, server_match_key: str | None = None) -> dict | None:
        return self._restore_report(self.report_store.pc_memory_history, match_key, number, server_match_key)

    def _restore_report(self, find_report, *args) -> dict | None:
        try:
            saved = find_report(*args)
        except (StorageError, OSError, ValueError):
            _LOG.warning('卫戍战报续接失败', exc_info=True,
                         extra={'evt': 'garrison.archive.resume', 'code': 'STORAGE.READ_FAILED'})
            return None
        if saved and saved['captureSessionId'] == self._failed_checkpoint:
            return None
        if saved:
            revision = saved['archive'].get('revision')
            if type(revision) is int:
                self._revision = max(self._revision, revision)
        return saved

    def _drain_closed(self):
        views = self._pc_memory.drain_closed() if self._enhanced else self._session.take_closed()
        for view in views:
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
        preserve = self._config == 'pc' and loss.preserve_transport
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
                self._failed_checkpoint = active.get('captureSessionId')
                self._last_battle = {**active, 'finished': active.get('phase') == 8}
            _LOG.exception('卫戍采集会话无法完成归档，将重新核验战局身份', extra={
                'evt': 'garrison.host.session_failed', 'code': 'ENGINE.WORKER_CRASH_LOOP'})
            if loss.reason not in _INTENTIONAL_STOPS and loss.reason != 'worker_failed':
                raise
        finally:
            self._log_reset(loss, active, preserve)

    def configure(self, config: str | None, *, stop_reason='capture_disabled', enhanced=False):
        """Use the PC or emulator target, or stop when the source is None."""
        with self._lock:
            enhanced = config == 'pc' and enhanced
            if self._closed or (config == self._config and enhanced == self._enhanced):
                return
            if self._stop:
                self._stop.set()
                self._refresh.set()
            self._stop_route(stop_reason if config is None else 'capture_reconfigured')
            if enhanced != self._enhanced and self._enable_pc_scene is not None:
                self._enable_pc_scene(enhanced)
            self._session = None
            self._last_loss = None
            self._config = config
            self._enhanced = enhanced
            self._last_battle = None
            if config is None:
                self._publish({'status': 'disabled', 'meta': {'collectionState': 'disabled'}}, 'disabled')
                return
            self._restore_route(config, enhanced)
            self._stop = Event()
            self._refresh = Event()
            connected = enhanced and self._pc_scene_owner is not None and self._pc_scene_owner() is not None
            self._waiting('waiting_match' if connected else 'waiting_game')
            if self._thread is None:
                self._thread = Thread(target=self._run, name='garrison-host', daemon=True)
                self._thread.start()

    def _stop_route(self, reason: str) -> None:
        if self._enhanced:
            self._interrupt_memory(checkpoint=True)
            self._parked_memory = self._last_battle
            if self._scene_poll is not None:
                self._scene_poll.invalidate()
            return
        self._reset_session(SourceLoss(reason))
        if (self._config == 'pc' and self._session is not None and self._last_battle
                and not self._last_battle['finished']):
            # Another owned FULL_STATE must confirm the match before the parked decoder can go live.
            self._parked_pc = self._session, self._last_battle

    def _restore_route(self, config: str, enhanced: bool) -> None:
        if enhanced:
            self._last_battle, self._parked_memory = self._parked_memory, None
        elif config == 'pc' and self._parked_pc is not None:
            self._session, self._last_battle = self._parked_pc
            self._parked_pc = None
            last = self._last_battle
            if self.report_store and self.report_store.shop_history.session != last['captureSessionId']:
                self.report_store.shop_history.resume(last['captureSessionId'], last['betaReport'],
                                                      last['stageId'], last['stageSeed'], seat=last['selfSeat'])

    def request_pc_reconnect(self) -> bool:
        """Wake the active PC transport while retaining its verified session."""
        with self._lock:
            if self._closed or self._config != 'pc':
                return False
            if self._enhanced and self._scene_poll is not None:
                self._scene_poll.request_read()
            self._refresh.set()
            return True

    def _run(self):
        while True:
            with self._lock:
                if self._config is None or self._closed:
                    self._thread = None
                    return
                pc = self._config == 'pc'
                enhanced = self._enhanced
                stop, refresh = self._stop, self._refresh
                refresh.clear()
            self._run_route(pc, enhanced, stop, refresh)

    def _run_route(self, pc: bool, enhanced: bool, stop: Event, refresh: Event) -> None:
        # Opening evidence may arrive only once. Keep the protocol consumer
        # alive across scene retries, but never beyond this route's stop event.
        with ExitStack() as transport:
            protocol = None
            retry_delay = 1.
            while not stop.is_set():
                started = monotonic()
                try:
                    if enhanced:
                        if protocol is None and self._pc_protocol_source:
                            protocol = transport.enter_context(PcProtocolLane(
                                self._pc_protocol_source, budget=self._evidence_budget, diagnostic=self._diagnostic))
                        self._capture_memory(stop, refresh, protocol)
                    else:
                        self._capture(pc, stop, refresh)
                except Exception as exc:
                    if stop.is_set():
                        return
                    self._worker_failed(stop, enhanced, exc)
                    if pc:
                        if monotonic() - started >= 30.:
                            retry_delay = 1.
                        refresh.wait(retry_delay)
                        refresh.clear()
                        retry_delay = min(15., 2 * retry_delay)
                        continue
                if not stop.is_set():
                    refresh.wait()
                return

    def _worker_failed(self, stop: Event, enhanced: bool, exc: Exception) -> None:
        _LOG.exception('卫戍主机采集线程异常', extra={
            'evt': 'garrison.host.worker', 'code': 'ENGINE.WORKER_CRASH_LOOP'})
        with self._lock:
            if stop.is_set():
                return
            if enhanced:
                self._interrupt_memory(checkpoint=True)
                if self._scene_poll is not None:
                    self._scene_poll.invalidate()
            else:
                self._reset_session(SourceLoss('worker_failed', exception_type=type(exc).__name__))
            self._waiting('worker_failed')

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
                                            message_rate=self._message_rate,
                                            resume_report=self._resume_report if pc and self.report_store else None)
            session = self._session
        next_publish = next_archive = 0.
        checkpoint = None
        source = self._source(pc)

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

        source.run(stop, receive, lambda state: self._on_status(stop, state), loss,
                             on_tick=tick, on_flow_closed=flow_closed, refresh=refresh if pc else None,
                             on_source_loss=loss, on_buffer_release=buffer_release)

    def _interrupt_memory(self, *, checkpoint: bool = False) -> None:
        if self._clock_lane:
            self._clock_lane.bind(None)
        if self._enemy_lane:
            self._enemy_lane.bind(None)
        if self._pc_memory is None:
            return
        if view := self._pc_memory.interrupt():
            self._last_battle = {**view, 'finished': view.get('finished') is True or view.get('phase') == 8}
        if checkpoint and self._last_battle:
            self._archive(self._last_battle)

    def _hold_memory_transition(self, view: dict) -> None:
        if self._clock_lane:
            self._clock_lane.bind(None)
        if self._enemy_lane:
            self._enemy_lane.bind(None)
        fields = {
            key: {**state, 'collectionState': 'last_known'} if state['collectionState'] == 'current' else state
            for key, state in view['fieldStates'].items()
        }
        meta = {**view['meta'], **self._source_meta(), 'collectionState': 'last_known', 'reason': 'scene_transition'}
        self._publish({**view, 'status': 'old', 'fieldStates': fields, 'meta': meta}, 'capturing')

    def _checkpoint_closed_protocol(self, protocol, anchor, applied):
        if protocol is None or anchor is None:
            return applied
        sample, owner = anchor
        wire = protocol.closed_snapshot(sample, owner)
        if wire is None:
            return applied
        covered = max((number for number in wire.rounds if number <= sample['round']), default=0)
        if not covered or applied is not None and wire is applied[0] and covered == applied[1]:
            return applied
        view = self._pc_memory.refresh_closed_protocol(sample, owner, wire)
        if view is None:
            return applied
        self._archive(view)
        session, report = view['captureSessionId'], view['betaReport']
        _LOG.info('卫戍已接收关闭连接的协议战报', extra={
            'evt': 'garrison.pc.protocol_checkpoint', 'capture_session': session, 'round': covered})
        if self._last_battle and self._last_battle.get('captureSessionId') == session:
            self._last_battle = {**self._last_battle, 'betaReport': report}
        if self._view.get('captureSessionId') == session:
            self._publish({**self._view, 'betaReport': report}, self._status)
        elif (self._view.get('lastBattle') or {}).get('captureSessionId') == session:
            self._publish({**self._view, 'lastBattle': self._last_battle}, self._status)
        return wire, covered

    def _capture_memory(self, stop: Event, refresh: Event, protocol=None) -> None:
        with self._lock:
            if stop.is_set():
                return
            if self._scene_poll is None or self._pc_scene_owner is None:
                self._waiting('host_capture_unavailable')
                return
            if self._pc_memory is None:
                self._pc_memory = PcMemorySession(
                    shop_history=self.report_store.shop_history if self.report_store else None,
                    resume_report=self._resume_memory_report if self.report_store else None,
                    work_budget=self._evidence_budget,
                    diagnostic=self._diagnostic,
                )
        memory_scene = _MemoryScene()
        checkpoint, next_archive, next_regular_archive = None, 0., 0.
        verified_owner, transition_until = None, None
        report_anchor = applied_protocol = None
        protocol_revision = None
        archived_forecast, next_forecast_archive = None, 0.
        while not stop.is_set():
            with self._lock:
                if stop.is_set():
                    return
                refresh.clear()
                owner = self._pc_scene_owner()
                now = monotonic()
                applied_protocol = self._checkpoint_closed_protocol(protocol, report_anchor, applied_protocol)
                persisted = self._pc_memory.persistence_view()
                if persisted:
                    session_id = persisted['captureSessionId']
                    if self._view.get('captureSessionId') == session_id:
                        self._publish({**self._view, 'betaReport': persisted['betaReport']}, self._status)
                    if self._last_battle and self._last_battle.get('captureSessionId') == session_id:
                        self._last_battle = {**self._last_battle, 'betaReport': persisted['betaReport']}
                scene_changed = self._scene_poll.tick(memory_scene, owner, now)
                sample = memory_scene.sample
                wire = protocol.snapshot(sample, owner[1][:2]) if protocol is not None and owner else None
                wire_revision = (wire.owner, wire.scope.session, wire.version, wire.closed) if wire is not None else None
                protocol_changed = wire_revision != protocol_revision
                if (protocol_changed and not scene_changed and owner and sample
                        and owner == self._pc_scene_owner() and verified_owner == owner):
                    protocol_revision = wire_revision
                    view = self._pc_memory.refresh_forecast(sample, owner[1][:2], wire)
                    if view and view['captureSessionId'] == self._view.get('captureSessionId'):
                        self._publish({**self._view, 'enemyPlan': view['enemyPlan']}, self._status)
                fallback_changed = protocol_changed and sample is None and wire is not None
                if (scene_changed or fallback_changed) and owner == self._pc_scene_owner():
                    observed_at = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
                    if protocol is not None:
                        applied_protocol = self._checkpoint_closed_protocol(protocol, report_anchor, applied_protocol)
                        protocol.offer_scene(sample, owner[1][:2] if owner else None)
                    protocol_revision = wire_revision
                    view = self._pc_memory.update(sample, observed_at, owner[1][:2], wire=wire) if owner and sample else None
                    protocol_fallback = view is None and owner and wire is not None and (
                        sample is None or sample['round'] > 0)
                    if protocol_fallback:
                        view = self._pc_memory.update_protocol(wire, owner[1][:2])
                    if owner != self._pc_scene_owner():
                        verified_owner, transition_until = None, None
                        self._interrupt_memory()
                        self._waiting('waiting_game')
                        continue
                    self._drain_closed()
                    if view:
                        verified_owner, transition_until = owner, None
                        if protocol is not None and sample:
                            report_anchor = {**sample, 'round': view['round']}, owner[1][:2]
                        meta = {**self._source_meta(), **view['meta']}
                        view = {**view, 'meta': meta}
                        if self._enemy_lane and not protocol_fallback:
                            guard = sample.get('_enemyScope')
                            roster = tuple(sorted((p['seat'], p['_accountDigest']) for p in sample['players']))
                            view = self._enemy_lane.project(owner, (guard, roster) if guard else None, view)
                            self._pc_memory.retain_enemy_projection(view)
                        if self._clock_lane and not protocol_fallback:
                            view = self._clock_lane.synchronize(owner, sample.get('_clockScope'), view)
                        status = 'finished' if view.get('finished') is True else 'capturing'
                        self._publish(view, status)
                        key = view['captureSessionId'], view['round'], view['phase']
                        evidence = view.get('betaReport', {}).get('evidenceState', {})
                        pending_evidence = evidence.get('evidenceWatermark', 0) > evidence.get('committedWatermark', 0)
                        if checkpoint != key or now >= next_regular_archive or pending_evidence and now >= next_archive:
                            self._archive(view)
                            archived_forecast, next_forecast_archive = self._pc_memory.forecast_revision(), now + 3.
                            checkpoint, next_archive, next_regular_archive = key, now + (
                                5. if evidence.get('persistenceState') == 'failed' else .25), now + 15.
                    else:
                        previous = self._pc_memory.snapshot()
                        transient = self._scene_poll.status in ('waiting', 'current', 'partial') or (
                            self._scene_poll.code in _PC_PHASE_TRANSIENT_CODES)
                        if previous and verified_owner == owner and owner and self._status == 'capturing' and transient:
                            if transition_until is None:
                                transition_until = now + _PC_PHASE_SWITCH_GRACE
                                self._hold_memory_transition(previous)
                        else:
                            verified_owner, transition_until = None, None
                            if self._status == 'capturing':
                                self._interrupt_memory(checkpoint=self._scene_poll.status != 'unavailable')
                            self._waiting('waiting_match' if owner else 'waiting_game')
                forecast_revision = self._pc_memory.forecast_revision()
                if forecast_revision != archived_forecast and now >= next_forecast_archive:
                    current = self._pc_memory.snapshot()
                    if current and current.get('betaReport') and owner == verified_owner and self._writer:
                        self._archive(current)
                        archived_forecast, next_forecast_archive = forecast_revision, now + 3.
                if transition_until is not None and (now >= transition_until or owner != verified_owner):
                    verified_owner, transition_until = None, None
                    self._interrupt_memory(checkpoint=self._scene_poll.status != 'unavailable')
                    self._waiting('waiting_match' if owner else 'waiting_game')
            refresh.wait(.05)

    def close(self):
        with self._lock:
            self.configure(None, stop_reason='application_closed')
            self._parked_pc = None
            if self._pc_memory is not None:
                self._pc_memory.close()
            self._pc_memory = self._parked_memory = None
            self._closed = True
            stopped = self._thread is None
        scene_stopped = self._scene_poll is None or self._scene_poll.close()
        enemy_stopped = self._enemy_lane is None or self._enemy_lane.close()
        clock_stopped = self._clock_lane is None or self._clock_lane.close()
        return stopped and scene_stopped and enemy_stopped and clock_stopped and (
            self._writer is None or self._writer.flush(timeout=0, owner=self._archive_owner))
