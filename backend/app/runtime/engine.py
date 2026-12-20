"""EngineRuntime orchestration, independent of native window controls."""

from __future__ import annotations

from ..custom_options import GARRISON_TOOL_CHOICES
from ..errors import BY_CODE
from ..event_scope import current_scope, event_scope, valid_scope
from ..models.character import CHARACTER_COLUMN_DEFS
from ..models.enemy import ENEMY_COLUMN_DEFS
from ..models.notifications import GARRISON_TOAST_MODES
from ..services.websocket_api import WebSocketApi
from ..services.error_notice import frame_jitter_only
from ..version import VERSION
from .common import _tlog
from .pc_capture import PcCaptureResult
import math
import struct
import time


_PC_FRAME_GRACE = 1.0
_PC_LOG_TIMESTAMP = struct.Struct('<f')
_PC_GLOBAL_NOTICE_STATES = frozenset({
    'needs_authorization', 'authorization_cancelled', 'authorization_timeout', 'authorization_ipc_failed',
    'platform_unsupported', 'unsupported_layout',
})


def _pc_section_fault(status):
    if status.get('state') in ('current', 'waiting_battle'):
        scopes = status.get('failedScopes') or {}
        for key in ('roguelike', 'stage_enemy_preview'):
            if key in scopes and not frame_jitter_only(scopes[key]['code'], scopes[key].get('sections')):
                return key, scopes[key]['code']
    return None


def _pc_event_scope(status, battle_scope):
    if status['state'] in _PC_GLOBAL_NOTICE_STATES or status['state'] == 'authorizing':
        return 'global'
    fault = _pc_section_fault(status)
    return 'roguelike' if fault and fault[0] == 'roguelike' else battle_scope


class EngineRuntime:

    def _start_websocket_api(self) -> None:
        """按已加载的持久化开关创建本机 WebSocket 服务。"""
        enabled = bool(
            self._custom_options.get("websocket_api", "enabled")
        )
        self._websocket_api = WebSocketApi(
            enabled=enabled,
            app_version=VERSION,
            status_listener=self.websocketServiceStatus.emit,
            policy_provider=self._field_policy.snapshot,
        )
        self._publish_garrison()
        self._websocket_api.start_if_enabled()

    def _sync_exploration_mode(self):
        # Headless consumers keep their existing feed when the garrison engine is off.
        enabled = self._pc_general_enabled and (
            self._workbench_mode == 'roguelike' if self._workbench_mode in ('roguelike', 'garrison')
            else not self._garrison_enabled)
        with self._pc_source_lock:
            if not self._pc_capture.enable_exploration(enabled):
                return
            if not enabled and self._capture_source == 'pc':
                if self._websocket_api is not None:
                    self._websocket_api.publish_pc_roguelike({}, 'not_collected')
                status = self._pc_capture.status(include_metrics=False)
                if self._pc_section_key is not None and not _pc_section_fault(status):
                    self._pc_section_key = None
                    self._pc_notice_timer.stop()
                    self._pc_error_notices.reset()

    def _sync_garrison_device(self) -> None:
        self._sync_exploration_mode()
        source = self._capture_source
        tool = self._effective_capture_engines()["protocol_tool"]
        host = source == "pc" or tool == "safe"
        enabled = self._garrison_enabled and not self._closing
        target = None
        if enabled and not host:
            memory = self._enemy_reader.mc
            memory.resume_adb_discovery()
            target = (memory.adb_path, memory.adb_serial)
        route = (enabled, source, tool, target)
        if route != self._garrison_notice_target:
            self._garrison_notice_timer.stop()
            self._garrison_lifecycle.reset()
            self._error_notices.reset()
            self._protocol_crash_visible = False
            self._garrison_notice_target = route
        selected = self._host_garrison if host else self._device_garrison
        switched = selected is not self._garrison
        if switched:
            self._garrison.configure(None)
            self._garrison.take_pending_snapshot()
            self._garrison = selected
        if enabled and tool == "enhanced":
            selected.configure("pc", enhanced=True)
        elif host:
            selected.configure(source if enabled else None)
        else:
            selected.enable_protocol(enabled, tool=tool)
            selected.configure(target)
        if switched:
            self._on_garrison_snapshot_changed()

    def _refresh_garrison_notice(self, snapshot: dict | None = None) -> None:
        if self._closing or not self._garrison_enabled:
            self._garrison_notice_timer.stop()
            self._scene_notice.observe({})
            return
        if snapshot is None:
            snapshot = self._garrison.snapshot()
        self._scene_notice.observe(snapshot)
        protocol, owner = self._garrison.protocol.lifecycle_status()
        lifecycle = self._garrison_lifecycle
        now = time.monotonic()
        notice = lifecycle.observe(snapshot, protocol, owner, now=now)
        timer = self._garrison_notice_timer
        if lifecycle.deadline is None:
            timer.stop()
        else:
            timer.start(max(1, math.ceil((lifecycle.deadline - now) * 1000)))
        meta = snapshot.get("meta") or {}
        code = meta.get("code")
        catalog_error = BY_CODE.get(code) if not lifecycle.owns_error(meta) else None
        protocol_crash = (
            protocol == "worker_failed"
            and (not lifecycle.manual_selection(meta))
            and (not (catalog_error and catalog_error.severity == "error"))
        )
        if catalog_error and (not protocol_crash):
            self._error_notices.notify(code)
        if notice is not None:
            if notice.semantic == 'success':
                self._error_notices.reset()
            self._toast.show(
                notice.text,
                level=notice.level,
                semantic=notice.semantic,
                title=notice.title,
                key="garrison-engine",
                modes=GARRISON_TOAST_MODES,
            )
        if protocol_crash and (not self._protocol_crash_visible):
            self._protocol_errors.notify("ENGINE.WORKER_CRASH_LOOP")
        self._protocol_crash_visible = protocol_crash

    def _publish_garrison(self) -> None:
        api = self._websocket_api
        if api is not None:
            api.publish_garrison(self._garrison.snapshot())

    def _on_garrison_enemies_changed(self) -> None:
        changed, patch = self._host_garrison.take_pending_enemies()
        if changed and self._webui is not None:
            self._webui.publish_garrison_enemies(patch if self._garrison is self._host_garrison else None)

    def _publish_garrison_clock(self, sample: dict | None) -> None:
        webui = self._webui
        if webui is not None:
            webui.publish_garrison_clock(sample)

    def _on_garrison_snapshot_changed(self) -> None:
        snapshot = self._garrison.take_pending_snapshot()
        api = self._websocket_api
        if api is not None:
            api.publish_garrison(snapshot)
        self._refresh_garrison_notice(snapshot)
        meta = snapshot.get("meta") or {}
        code = meta.get("code")
        state = (
            snapshot.get("captureSessionId"),
            snapshot.get("status"),
            meta.get("collectionState"),
            code,
            meta.get("reason"),
        )
        if self._diagnostic_logger is not None and state != self._last_garrison_state:
            self._last_garrison_state = state
            spec = BY_CODE.get(code)
            self._diagnostic_logger.emit(
                (
                    "warn"
                    if code and (spec is None or spec.severity != "info")
                    else "info"
                ),
                "garrison.state",
                f"卫戍状态 {meta.get('collectionState')}",
                code=code,
                state=meta.get("collectionState"),
                reason=meta.get("reason"),
            )

    def _effective_capture_engines(self) -> dict:
        options = self._custom_options.get("capture_engines") or {}
        key = "pc_protocol_tool" if self._capture_source == "pc" else "protocol_tool"
        choices = GARRISON_TOOL_CHOICES[key]
        tool = options.get(key)
        return {**options, "protocol_tool": tool if tool in choices else choices[0]}

    def _general_capture_enabled(self) -> bool:
        return self._pc_general_enabled if self._capture_source == 'pc' else self._general_enabled

    def _require_emulator_source(self) -> None:
        if self._capture_source == "pc":
            raise ValueError("当前选择 PC 版，此操作仅适用于模拟器采集")

    def _set_capture_source(self, source: str) -> None:
        if source not in ("emulator", "pc"):
            raise ValueError("不支持的采集来源")
        with self._pc_source_lock:
            previous_source = self._capture_source
            if source == previous_source:
                return
            self._pc_last_sample = None
            self._pc_main_at = self._pc_clock_at = self._pc_rejected_since = None
            self._pc_timeline_frame = None
            self._pc_stage_key = None
            self._pc_mapped_operations.clear()
            if self._webui is not None:
                self._webui.bind_pc_enemy_fast(None)
            if source == "pc":
                self._general_before_pc = self._general_enabled
                self._capture_source = source
                self._general_enabled = False
                self._suspend_general_capture(reason="capture_source_changed")
                self._manual_addressing.call("cancel", {})
                self._provider.close_host_reader()
                self._provider.begin_battle_session()
                self._pc_capture.configure(True)
                if not self._pc_general_enabled:
                    self._pc_capture.reset_status(False)
            else:
                self._pc_capture.configure(False)
                self._source_epoch += 1
                if self._websocket_api is not None:
                    self._websocket_api.publish_pc_roguelike({}, 'source_stopped')
                    self._websocket_api.begin_session()
                self._capture_source = source
                self._set_engine_enabled("general", self._general_before_pc)
        self._sync_garrison_device()
        self._publish_garrison()
        self._pc_notice_timer.stop()
        self._pc_section_key = None
        self._pc_error_notices.reset()
        label = 'PC端' if source == 'pc' else '模拟器'
        message = '已切换至' + label
        if self._diagnostic_logger is not None:
            self._diagnostic_logger.emit('info', 'capture.source_changed', message, previousSource=previous_source,
                                         source=source, sourceEpoch=self._source_epoch)
        self._toast.show(message, level='info', semantic='success', key='capture-source')

    def _queue_pc_capture_status(self, status: dict) -> None:
        # Called with the source lock held. Only the presentation wakeup is
        # replaceable. Retain first and last diagnostic evidence per state.
        wake = self._pc_pending_status is None
        self._pc_pending_status = status
        scopes = tuple(sorted((name, item['code'], tuple(sorted(item.get('sections', {}).items())))
                              for name, item in status['failedScopes'].items()))
        key = (status['revision'], status['sessionId'], status['policyGeneration'],
               status['state'], status['code'], status['battleScope'], scopes)
        pending = self._pc_pending_diagnostics
        if key in pending:
            first, _, count = pending[key]
            pending[key] = first, status, count + 1
        elif len(pending) < 64:
            pending[key] = status, status, 1
        else:
            self._pc_status_overflow += 1
        if wake:
            self.pcCaptureChanged.emit()

    def _consume_pc_capture_status(self) -> None:
        with self._pc_source_lock:
            status, self._pc_pending_status = self._pc_pending_status, None
            pending, self._pc_pending_diagnostics = self._pc_pending_diagnostics, {}
            overflow, self._pc_status_overflow = self._pc_status_overflow, 0
        if status is None or self._closing:
            return
        diagnostic = self._diagnostic_logger
        if diagnostic is not None:
            for first, last, count in pending.values():
                self._log_pc_capture_status(first, coalesced=count - 1, last_observed=last)
                if count > 1:
                    self._log_pc_capture_status(last)
            if overflow:
                diagnostic.emit('warn', 'capture.pc.state', 'PC 采集状态过于频繁，部分诊断已合并',
                                code='CAPTURE.READ_FAILED', coalesced=overflow)
        self._on_pc_capture_changed(status, log_status=False)

    def _log_pc_capture_status(self, status, *, coalesced=0, last_observed=None) -> None:
        if self._closing or not self._pc_general_enabled or not self._pc_capture.is_current(status['revision']):
            return
        code, scopes = status['code'], status['failedScopes']
        battle_scope = valid_scope(status.get('battleScope')) or 'overview'
        scope = _pc_event_scope(status, battle_scope)
        fault = _pc_section_fault(status)
        diagnostic = self._diagnostic_logger
        if diagnostic is not None:
            spec = BY_CODE.get(code)
            level = 'warn' if scopes or (spec and spec.severity != 'info' and status['state'] != 'authorizing') else 'info'
            issue = code
            if scopes and (not spec or spec.severity == 'info'):
                issue = fault[1] if fault else next(iter(scopes.values()))['code']
            diagnostic.emit(level, 'capture.pc.state', status['message'], code=issue, scope=scope, state=status['state'],
                previousState=status['previousState'],
                revision=status['revision'], sessionId=status['sessionId'], policyGeneration=status['policyGeneration'],
                lastAcceptedFrame=status['lastAcceptedFrame'], failedScopes=scopes, coalesced=coalesced,
                lastCoalescedFrame=(last_observed or {}).get('lastAcceptedFrame') if coalesced else None)

    def _on_pc_capture_changed(self, status: dict, *, log_status=True) -> None:
        if self._closing or not self._pc_general_enabled or not self._pc_capture.is_current(status['revision']):
            return
        if log_status:
            self._log_pc_capture_status(status)
        scope = _pc_event_scope(status, valid_scope(status.get('battleScope')) or 'overview')
        fault = _pc_section_fault(status)
        current = self._pc_capture.status(include_metrics=False)
        if any(current.get(k) != status.get(k)
               for k in ('revision', 'state', 'sessionId', 'policyGeneration', 'failedScopes')):
            return
        self._pc_notice_scope = scope
        if fault:
            key = status['revision'], status['sessionId'], *fault
            if key != self._pc_section_key:
                self._pc_section_key = key
                self._pc_notice_timer.start(1000)
            return
        had_section = self._pc_section_key is not None
        self._pc_section_key = None
        self._pc_notice_timer.stop()
        if status['state'] == 'current' or (had_section and status['state'] == 'waiting_battle'):
            self._pc_error_notices.resolve()
        elif status['state'] == 'read_failed':
            self._pc_notice_timer.start(1000)
        else:
            self._refresh_pc_notice()

    def _refresh_pc_notice(self) -> None:
        if self._closing or self._capture_source != 'pc' or not self._pc_general_enabled:
            return
        status = self._pc_capture.status(include_metrics=False)
        fault = _pc_section_fault(status)
        code = fault[1] if fault else status.get('code')
        if code and status['state'] != 'authorizing':
            scope = getattr(self, '_pc_notice_scope', None) or _pc_event_scope(status, 'overview')
            self._pc_error_notices.notify(code, modes=(scope,))

    def _redetect_pc(self) -> int | None:
        with self._pc_source_lock:
            if self._closing or self._capture_source != 'pc':
                raise ValueError('请先切换至 PC 端')
            if not self._pc_general_enabled and not self._garrison_enabled:
                raise ValueError('请先开启通用或卫戍引擎')
            enhanced = self._garrison_enabled and self._effective_capture_engines()['protocol_tool'] == 'enhanced'
            request = self._pc_capture.request_redetect() if self._pc_general_enabled or enhanced else None
        if self._garrison_enabled and not self._host_garrison.request_pc_reconnect() and request is None:
            raise ValueError('卫戍协议采集当前不可用，请检查引擎状态')
        return request

    def _rescan_pc(self):
        with self._pc_source_lock:
            if self._capture_source != "pc":
                raise ValueError("请先切换至 PC 端")
            self._pc_capture.configure(True)
            self._pc_last_sample = None
            self._pc_main_at = self._pc_clock_at = self._pc_rejected_since = None
            self._pc_timeline_frame = None
            self._pc_stage_key = None
            self._pc_mapped_operations.clear()
            if self._webui is not None:
                self._webui.bind_pc_enemy_fast(None)
            self._provider.begin_battle_session()
            if self._websocket_api is not None:
                self._websocket_api.begin_session()
                self._websocket_api.publish_pc_roguelike({}, 'pc_scanning')
                self._websocket_api.publish_pc_battle(None, reason="pc_scanning", publish_stage=True)

    def _poll_pc(self):
        scope = 'roguelike' if self._workbench_mode == 'roguelike' else 'overview'
        with event_scope(scope):
            with self._pc_source_lock:
                epoch = self._pc_general_epoch if self._pc_general_enabled else None
            policy = self._field_policy.snapshot()
            details = self._shared_detail_requests() if epoch is not None else None
            result = self._pc_capture.poll(policy, self._rng_predict_count, details, general_epoch=epoch)
            if result is None or epoch is None:
                return
            revision, reading = result
            try:
                self._publish_pc_reading(revision, policy, reading, epoch)
            except Exception:
                self._publish_pc_reading(revision, policy, PcCaptureResult('read_failed', 'PC 读取失败，正在重试'), epoch)
                raise

    def _publish_pc_reading(self, revision, policy, reading, epoch):
        with self._pc_source_lock:
            api = self._websocket_api
            if (self._closing or self._capture_source != "pc" or api is None
                    or not self._pc_general_enabled or epoch != self._pc_general_epoch
                    or self._field_policy.snapshot().generation != policy.generation
                    or not self._pc_capture.is_current(revision)):
                return
            if reading.roguelike is not None and self._pc_capture.accepts_exploration(reading):
                api.publish_pc_roguelike(*reading.roguelike, policy_generation=policy.generation)
            sample, previous = reading.sample, self._pc_last_sample
            now = time.monotonic()
            token = revision, policy.generation
            preserve_clock = False
            if reading.state == 'frame_inconsistent':
                if self._pc_rejected_since is None or self._pc_rejected_since[0] != token:
                    self._pc_rejected_since = token, now
                last_main = self._pc_main_at
                since = last_main[1] if last_main is not None and last_main[0] == token else self._pc_rejected_since[1]
                if now - since < _PC_FRAME_GRACE:
                    return
                last_clock = self._pc_clock_at
                preserve_clock = (previous is not None and last_clock is not None and last_clock[0] == token
                                  and now - last_clock[1] < _PC_FRAME_GRACE)
            else:
                self._pc_rejected_since = None
            new_session = False
            if previous is not None and (
                reading.state in {"waiting_game", "waiting_battle"}
                or (sample is not None and (reading.process != previous.process
                                            or sample.identity != previous.sample.identity
                                            or sample.frame < previous.sample.frame))
            ):
                if self._webui is not None:
                    self._webui.bind_pc_enemy_fast(None)
                api.begin_session()
                self._pc_last_sample = None
                self._pc_main_at = self._pc_clock_at = None
                self._pc_timeline_frame = None
                self._pc_stage_key = None
                self._pc_mapped_operations.clear()
                self._provider.begin_battle_session()
                new_session = True
            if sample is not None:
                self._record_pc_timeline(sample)
                domains = reading.domains or {}
                if new_session:
                    domains.pop('enemy_detail', None)
                    domains.pop('character_detail', None)
                deployment = domains.get('deployment', {}).get('value')
                journal = domains.get('journal', {}).get('value')
                if deployment is not None and 'events' in deployment:
                    deployment['events'] = self._attach_deploy_frames(
                        deployment['events'], self._pc_mapped_operations.get('events', ()))
                    self._pc_mapped_operations['events'] = deployment['events']
                if journal is not None:
                    journal = self._attach_deploy_frames(journal, self._pc_mapped_operations.get('journal', ()))
                    domains['journal']['value'] = journal
                    self._pc_mapped_operations['journal'] = journal
            reason = reading.reason
            stage_key = (sample.level_id if sample else None, reason, policy.generation, preserve_clock)
            publish_stage = stage_key != self._pc_stage_key
            if sample is not None or publish_stage:
                started = time.perf_counter()
                published = api.publish_pc_battle(sample, reason=reason, publish_stage=publish_stage,
                                                  message=reading.message, policy_generation=policy.generation,
                                                  domains=reading.domains, partial=True, preserve_clock=preserve_clock)
                if published:
                    self._pc_stage_key = stage_key
                    if sample is not None:
                        self._pc_last_sample = reading
                        self._pc_main_at = token, now
                    if self._webui is not None:
                        context = (revision, reading.process, sample.identity, policy.generation, api.session_marker()) if sample else None
                        self._webui.bind_pc_enemy_fast(context)
                    if reading.domains:
                        elapsed = time.perf_counter() - started
                        for topic in ('enemies', 'characters'):
                            if topic in reading.domains:
                                domain = reading.domains[topic]
                                frame = domain.get('sourceFrame') if domain.get('value') is not None else None
                                self._pc_capture.observe(revision, topic + '_publish', elapsed, 0, 0, frame)
                else:
                    return
            accepted = self._pc_last_sample
            last_frame = accepted.sample.frame if accepted is not None else None
            status = self._pc_capture.report(revision, reading, api.session_id, policy.generation, last_frame)
            if status is not None:
                self._queue_pc_capture_status({**status, 'battleScope': current_scope()})

    def _record_pc_timeline(self, sample):
        if sample.log_time is None:
            return
        if self._pc_timeline_frame is not None and sample.frame <= self._pc_timeline_frame:
            return
        # Match LogItem.timestamp at its float32 precision. PC recordings show
        # the separate float clock drifting away from the fixed play time.
        timestamp, = _PC_LOG_TIMESTAMP.unpack(_PC_LOG_TIMESTAMP.pack(sample.game_time))
        self._provider.record_external_frame(timestamp, sample.frame)
        self._pc_timeline_frame = sample.frame

    def _poll_pc_enemy_fast(self):
        webui = self._webui
        if webui is None:
            return
        context = webui.pc_enemy_fast_context
        if context is None:
            return
        policy = self._field_policy.snapshot()
        result = self._pc_capture.poll_enemy_fast(context, policy)
        if (result is not None and self._pc_capture.is_current(context[0])
                and self._field_policy.snapshot().generation == policy.generation):
            sample, reading = result
            started = time.perf_counter()
            if webui.publish_pc_enemy_fast(context, policy, sample, reading):
                self._pc_capture.trace_enemy_frame(context, 'published', reading.get('sourceFrame'), time.perf_counter())
                self._pc_capture.observe(context[0], 'enemy_fast_publish', time.perf_counter() - started, 0, 0,
                    reading.get('sourceFrame') if reading.get('value') is not None else None)

    def _poll_pc_enemy_fields(self, topic):
        webui = self._webui
        context = webui.pc_enemy_fast_context if webui is not None else None
        if context is None:
            return
        policy = self._field_policy.snapshot()
        request = webui.detail_requests()['enemy_detail'] if 'buffs' in topic else {}
        result = self._pc_capture.poll_enemy_fields(context, policy, topic, request)
        if (result is not None and self._pc_capture.is_current(context[0])
                and self._field_policy.snapshot().generation == policy.generation):
            sample, reading = result
            webui.publish_pc_enemy_fields(context, policy, topic, sample, reading)

    def _poll_pc_clock(self):
        if not self._pc_general_enabled:
            return
        epoch = self._pc_general_epoch
        policy = self._field_policy.snapshot()
        reading = self._pc_capture.poll_clock(policy)
        if reading is None or not self._pc_source_lock.acquire(blocking=False):
            return
        try:
            revision, process, sample, domains = reading
            api, previous = self._websocket_api, self._pc_last_sample
            if (self._closing or self._capture_source != 'pc' or not self._pc_general_enabled
                    or epoch != self._pc_general_epoch
                    or api is None or previous is None
                    or previous.process != process or previous.sample.identity != sample.identity
                    or sample.frame < previous.sample.frame
                    or self._field_policy.snapshot().generation != policy.generation
                    or not self._pc_capture.is_clock_current(revision, process)):
                return
            token = revision, policy.generation
            last = self._pc_clock_at
            if last is not None and last[0] == token and sample.frame < last[2]:
                return
            self._pc_clock_at = token, time.monotonic(), sample.frame
            started = time.perf_counter()
            if api.publish_pc_battle(sample, message='PC 战局采集中', policy_generation=policy.generation,
                                     domains=domains, clock_only=True):
                self._pc_capture.observe(revision, 'clock_publish', time.perf_counter() - started, 0, 0, sample.frame)
                self._record_pc_timeline(sample)
        finally:
            self._pc_source_lock.release()

    def _set_protocol_tool(self, tool: str) -> None:
        source = self._capture_source
        key = "pc_protocol_tool" if source == "pc" else "protocol_tool"
        if tool not in GARRISON_TOOL_CHOICES[key]:
            if source == "pc":
                raise ValueError("当前选择 PC 版，可选安全模式或增强模式")
            raise ValueError("当前模拟器不支持该采集方式")
        previous = self._effective_capture_engines()["protocol_tool"]
        if previous == tool:
            return
        self._custom_options.set("capture_engines", key, tool)
        self._sync_garrison_device()
        if self._diagnostic_logger is not None:
            self._diagnostic_logger.emit("info", "garrison.mode_changed", "卫戍采集方式已切换",
                                         source=source, previousMode=previous, mode=tool)

    def _set_engine_enabled(self, engine, enabled) -> None:
        if engine == "garrison":
            self._garrison_enabled = enabled
            self._sync_garrison_device()
            return
        if self._capture_source == 'pc':
            self._set_pc_general_enabled(enabled)
            return
        if enabled == self._general_enabled:
            return
        self._general_enabled = enabled
        if enabled:
            self._enemy_reader.mc.resume_adb_discovery()
            self._start_auto_addressing_if_checked()
            return
        self._suspend_general_capture()

    def _set_pc_general_enabled(self, enabled: bool) -> None:
        with self._pc_source_lock:
            if enabled == self._pc_general_enabled:
                return
            self._pc_general_enabled = enabled
            self._pc_general_epoch += 1
            self._pc_last_sample = None
            self._pc_main_at = self._pc_clock_at = self._pc_rejected_since = None
            self._pc_timeline_frame = self._pc_stage_key = None
            self._pc_mapped_operations.clear()
            if self._webui is not None:
                self._webui.bind_pc_enemy_fast(None)
            self._provider.begin_battle_session()
            if self._websocket_api is not None:
                self._websocket_api.begin_session()
                reason = 'pc_scanning' if enabled else 'general_engine_disabled'
                self._websocket_api.publish_pc_roguelike({}, reason)
                self._websocket_api.publish_pc_battle(None, reason=reason, publish_stage=True)
            self._pc_capture.reset_status(enabled)
            self._pc_notice_timer.stop()
            self._pc_section_key = None
            self._pc_error_notices.reset()
            self._sync_exploration_mode()

    def _suspend_general_capture(self, *, reason="general_engine_disabled") -> None:
        self._source_epoch += 1
        self._operations_history.end('general')
        self._webui_runtime_snapshot = {}
        self._auto_refresh_wait_gen += 1
        self._stage_reset_wait_gen += 1
        self._guest_addressing_gen += 1
        self._guest_addressing_active = False
        self._abort_auto_refresh("已切换至PC端" if reason == "capture_source_changed" else "通用引擎已关闭")
        for kind in ("guest", "deploy", "enemy", "rng"):
            self._request_scan_worker_stop(kind)
        self._stop_enemy_poll()
        self._on_deploy_stop()
        self._on_rng_stop()
        clock, self._guest_clock = (self._guest_clock, None)
        if clock is not None:
            clock.close()
        self._provider.clear_guest()
        if self._websocket_api is not None:
            if reason == "capture_source_changed":
                self._websocket_api.begin_session()
            self._websocket_api.invalidate_domains(
                (
                    "battle",
                    "stage",
                    "enemies",
                    "characters",
                    "enemy_pathing",
                    "enemy_detail",
                    "character_detail",
                    "deploy",
                    "rng",
                    "quality",
                    "stage_global",
                    "stage_map",
                    "stage_units",
                ),
                reason,
            )

    def _on_field_policy_changed(self, policy) -> None:
        """Synchronize projections; workers apply collection at their next boundary."""
        history = getattr(self, "_departure_history", None)
        if history is not None:
            history.discard_disabled(policy)
        if self._websocket_api is not None:
            self._websocket_api.policy_changed()
        for domain, definitions, attr in (
            ("enemy", ENEMY_COLUMN_DEFS, "_enemy_visible_cols"),
            ("character", CHARACTER_COLUMN_DEFS, "_character_visible_cols"),
        ):
            setattr(
                self,
                attr,
                {
                    col["key"]
                    for col in definitions
                    if col["key"] in ("row", "detail")
                    or policy.enabled(f"{domain}.{col['key']}", "display")
                },
            )
        self._enemy_precise_position_enabled = policy.enabled("enemy.precise_pos")
        if self._enemy_poll is None:
            self._enemy_reader.set_capture_policy(policy)
            self._character_reader.set_capture_policy(policy)
        self._webui_runtime_snapshot = {}
        self._provider.set_capture_policy(policy)
        if self._deploy_reader is not None:
            self._deploy_reader.set_capture_policy(policy)
        if self._rng_svc is not None:
            self._rng_svc.set_capture_policy(policy)

    def open_webui(self, port=8768, *, open_browser=True) -> str:
        """Start the local Web UI lazily, keeping game workers on their owner threads."""
        import webbrowser
        from app.services.webui_runtime import WebUiRuntime

        if isinstance(port, bool):
            port = 8768
        if self._webui is None:
            self._webui = WebUiRuntime(self, port=port)
        url = self._webui.start()
        if open_browser:
            webbrowser.open(url)
        return url

    def _shared_detail_requests(self):
        """Merge bounded web selections with WS demand; no game IO here."""
        api = self._websocket_api
        result = api.detail_requests() if api is not None else {}
        webui = self._webui
        local = webui.detail_requests() if webui is not None else {}
        for topic, request in local.items():
            external = result.get(topic, {})
            result[topic] = {
                "rateHz": max(float(external.get("rateHz", 0)), request["rateHz"]),
                "scopeAll": bool(external.get("scopeAll")),
                "ids": set(external.get("ids", ())) | request["ids"],
            }
        return result

    def _on_websocket_api_toggled(self, checked: bool) -> None:
        self._custom_options.set("websocket_api", "enabled", bool(checked))
        if self._websocket_api is not None:
            if checked and self._toast is not None:
                self._toast.show(
                    "正在启动本机 WebSocket 服务…", level="info", semantic="info"
                )
            self._websocket_api.set_enabled(bool(checked))

    def _on_websocket_service_status(self, status: dict) -> None:
        """在 Qt 主线程把服务生命周期状态显示为现有的气泡提示。"""
        if self._closing or self._toast is None:
            return
        enabled = bool(status.get("enabled"))
        port = int(status.get("port") or 0)
        error = str(status.get("error") or "")
        key = (enabled, port, error)
        if key == self._ws_toast_state:
            return
        self._ws_toast_state = key
        if not enabled:
            self._toast.show("本机 WebSocket 服务已关闭", level="info", semantic="info")
        elif error:
            _tlog("WebSocket 服务启动失败:", error, scope='global')
            self._toast.show("WS 服务启动失败", level="error", semantic="error")
        elif port:
            self._toast.show(
                f"本机 WebSocket 服务已启动：ws://127.0.0.1:{port}",
                level="info",
                semantic="success",
            )
