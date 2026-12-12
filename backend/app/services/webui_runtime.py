"""Local Web UI host: Qt command dispatch, immutable state and app lifecycle.

HTTP threads never call widgets directly. A queued Qt signal executes each
command on the owner thread; timed-out requests are cancelled before execution.
"""
from __future__ import annotations

from concurrent.futures import CancelledError, Future, ThreadPoolExecutor, wait
import copy
import logging
import threading
import time
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal, Slot, Qt

from ..desktop_paths import renderer_root
from ..errors import BY_CODE, UiError, code_for_reason, code_of
from ..event_scope import command_scope, event_scope
from ..field_policy import FIELD_REGISTRY, collection_record, project_snapshot
from ..logging_setup import RateLimiter
from ..models.enemy import ENEMY_COLUMN_DEFS, format_column_value
from ..models.character import CHARACTER_COLUMN_DEFS, format_character_column, build_character_overview
from ..version import VERSION, VERSION_LABEL
from ..enemy_buff_descriptions import (
    describe_blackboard, buff_chinese_name, describe_active_buff,
    global_buff_chinese_name, describe_global_buff, describe_buff_def,
)
from .webui_server import WebUiServer, request_trace
from .adb_selection import AdbSelection
from .runtime_diagnostics import RuntimeDiagnostics
from .webui_stream import LatestStream
from .websocket_api import _public_pathing, _safe, _validate_pathing_frame
from core.emulator.enemy_health.memcore import probe_adb_presence
from core.emulator.enemy_health.frame_metrics import CaptureRate
from core.pc.pc_domains import ENEMY_CORE_FIELDS
from core.pc.pc_pathing import PATH_FIELDS
from core.emulator.stage_global_state.profiling import StageProfiler


_LOG = logging.getLogger(__name__)
_COMMAND_TIMEOUT = 4.0
_PC_LIVE_FIELDS = {
    'enemy_skills_live': ('enemy', ('skill',)),
    'enemy_paths_live': ('enemy', tuple(PATH_FIELDS.values())),
    'enemy_buffs_live': ('enemy_detail', ('buffs', 'specialShield')),
    'enemy_global_buffs_live': ('enemy_detail', ('globalBuffs',)),
}


def _record_late_command(completed: Future, *, scope=None) -> None:
    error = completed.exception()
    if error is not None:
        _LOG.error("超时的界面操作执行失败", exc_info=request_trace(error),
                   extra={"evt": "webui.command.late", "code": code_of(error, "UI.ACTION_FAILED"), "scope": scope})
    else:
        _LOG.info("超时的界面操作已完成", extra={"evt": "webui.command.late", "scope": scope})


def _local_detail_diagnostics(entity, domain, policy):
    """Native diagnostic addresses are local-only, never sent to public WS.

    Called on the Qt owner thread for the already identity-validated selected
    detail. No memory IO or access to a retired object's pointers occurs here.
    Heavy diagnostic rows require the matching heavy field's read evidence.
    """
    rows = [{'key': 'instance', 'label': '实例地址', 'value': hex(entity.addr),
             'fieldId': domain + '.name'}]
    for key, source in (('buffs', 'buffs'), ('global_buffs', 'globalBuffs'),
                        ('dynamic_abilities', 'dynamicAbilities'), ('module_settings', 'equipment')):
        field_id = f'{domain}_detail.{source}'
        record = entity.field_states.get(field_id, {})
        if (not policy.enabled(field_id) or not policy.enabled(field_id, 'display')
                or record.get('collectionState') not in {'current', 'static', 'historical'}):
            continue
        for index, item in enumerate(getattr(entity, key, ())):
            addresses = {name: hex(value) for name, value in item.items()
                         if name.endswith(('addr', 'ptr', 'address')) and isinstance(value, int) and value}
            if addresses:
                rows.append({'key': f'{key}.{index}', 'label': f'{source} #{index + 1} · 诊断地址',
                             'value': addresses, 'fieldId': field_id})
            if 'blackboard' in item:
                rows.append({'key': f'{key}.{index}.blackboard', 'label': f'{source} #{index + 1} · 参数说明',
                             'value': describe_blackboard(item['blackboard']), 'fieldId': field_id})
    return rows


class WebUiRuntime(QObject):
    """Serve the new UI while existing workers own game memory and sampling."""
    request = Signal(object)
    sourceChanged = Signal()

    def __init__(self, window, *, port=8768):
        super().__init__(window)
        self.window = window
        self._profiler = StageProfiler()
        self.adb_selection = AdbSelection(window)
        self._adb_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='webui-adb-status')
        self._adb_probe = None
        self._adb_target = None
        self._adb_checked_at = 0.0
        self._adb_presence = 'unknown'
        self.diagnostics = RuntimeDiagnostics(window)
        self._lock = threading.RLock()
        self._state = {}
        self._capture_report = None
        self._presentation_revision = 0
        self._detail_targets = {}
        self._streams = {key: LatestStream() for key in ('clock', 'modules', 'enemy-fast')}
        self._stream_stop = threading.Event()
        self._module_pending = threading.Event()
        self._stream_threads = []
        self._pc_enemy_lock = threading.Lock()
        self._pc_enemy_context = None
        self._pc_enemy_ids = frozenset()
        self._pc_enemy_field_frames = {}
        self._pc_enemy_field_failures = {}
        self._pc_scope_log_limiter = RateLimiter()
        self._pc_logged_failures = set()
        self._values = {}
        self._values_signature = None
        self._versions = {}
        # A restarted backend must explicitly clear every previously visible
        # source even before scanning. Otherwise reconnect retains the old map.
        self._source_keys = {'stage', 'enemies', 'enemy_pathing', 'characters',
                             'enemy_detail', 'character_detail', 'deploy', 'rng', 'quality',
                             'stage_global', 'stage_map', 'stage_units', 'stage_enemy_preview', 'roguelike'}
        self._module_keys = set(self._source_keys)
        self._columns = {"enemy": self._column_defs("enemy", ENEMY_COLUMN_DEFS),
                         "character": self._column_defs("character", CHARACTER_COLUMN_DEFS)}
        self.request.connect(self._execute, Qt.ConnectionType.QueuedConnection)
        self.sourceChanged.connect(self._refresh_source, Qt.ConnectionType.QueuedConnection)
        self.server = WebUiServer(
            self.state, self.policy,
            lambda fields, generation: self.call("policy", {"fields": fields, "generation": generation}),
            lambda action, params: self.call(action, params), self.docs, port=port,
            download=self.diagnostics.download,
            streams=self._streams, stream_allowed=window._presentation.stream_allowed,
            report_store=getattr(getattr(window, '_garrison', None), 'report_store', None),
            health=self.health, operations=window._operations_history.snapshot,
            workspace_sources=self._workspace_sources)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def _detail_context(self):
        api = self.window._websocket_api
        return (getattr(self.window, '_source_epoch', 0), api.session_id if api is not None else None)

    def _workspace_sources(self):
        window = self.window
        with window._pc_source_lock:
            api = window._websocket_api
            snapshots = api.accepted_sources(
                ('roguelike', 'stage', 'stage_global', 'stage_enemy_preview')) if api is not None else {}
            return window._capture_source, window._field_policy.snapshot().generation, snapshots

    @property
    def pc_enemy_fast_context(self):
        return self._pc_enemy_context if self.window._presentation.web_active else None

    def publish_garrison_enemies(self, patch: dict | None) -> None:
        # Use the existing PC fast SSE socket so a report or map packet on the
        # modules socket cannot delay a newly validated enemy sample.
        self._streams['enemy-fast'].publish('garrison_enemies', patch)

    def publish_garrison_clock(self, sample: dict | None) -> None:
        self._streams['clock'].publish('garrison_clock', sample)

    def bind_pc_enemy_fast(self, context):
        if context == self._pc_enemy_context:
            return
        with self._pc_enemy_lock:
            if context != self._pc_enemy_context:
                self._pc_enemy_context = context
                self._pc_enemy_ids = frozenset()
                self._pc_enemy_field_frames.clear()
                self._pc_enemy_field_failures.clear()
                self._pc_scope_log_limiter = RateLimiter()
                self._pc_logged_failures.clear()
                self._streams['enemy-fast'].publish('enemy_fast', None)
                for topic in _PC_LIVE_FIELDS:
                    self._streams['enemy-fast'].publish(topic, None)

    def publish_pc_enemy_fast(self, context, policy, sample, reading):
        frame, rows = reading.get('sourceFrame'), reading.get('value')
        valid = rows is not None and frame is not None
        enabled = ENEMY_CORE_FIELDS & policy.collected_ids
        records = {key: collection_record(frame, sample.frame, policy.generation, 'current', accepted_frame=frame)
                   for key in enabled}
        missing = collection_record(None, sample.frame, policy.generation, 'unavailable', 'pc_field_unverified')
        items = [project_snapshot('enemy', {**values, 'fieldStates': {
            key: record if key[6:] in usable else missing for key, record in records.items()
        }}, policy, 'display') for values, usable in rows or ()]
        session_id, session_origin, session_ordinal = context[-1]
        payload = {'items': items, 'meta': {'sessionId': session_id, 'sessionOrigin': session_origin,
            'sessionOrdinal': session_ordinal, 'policyGeneration': policy.generation,
            'captureSource': 'pc', 'sourceFrame': frame if valid else None,
            'latestKnownFrame': sample.frame, 'collectionState': 'current' if valid else 'unavailable',
            'reason': reading.get('reason', ''), 'code': code_for_reason(reading.get('reason'))}}
        stream = self._streams['enemy-fast']
        encoded = stream.encode(payload)
        with self._pc_enemy_lock:
            if context != self._pc_enemy_context or not self.window._presentation.web_active:
                return False
            if valid:
                self._pc_enemy_ids = frozenset(row['id'] for row in items)
            return stream.publish_encoded('enemy_fast', encoded)

    def publish_pc_enemy_fields(self, context, policy, topic, sample, reading):
        frame, rows = reading.get('sourceFrame'), reading.get('value')
        valid = rows is not None and frame is not None
        domain, keys = _PC_LIVE_FIELDS[topic]
        enabled = tuple(key for key in keys if policy.enabled(domain + '.' + key, 'display'))
        current = collection_record(frame, frame, policy.generation, 'current', accepted_frame=frame)
        missing = collection_record(None, frame, policy.generation, 'unavailable', 'pc_field_unverified')
        items = []
        observed = {}
        for values, usable in rows or ():
            row = {'id': values['id']}
            if topic == 'enemy_paths_live' and 'pathing' in values:
                path = _validate_pathing_frame(_public_pathing(values['pathing']), frame)
                if path['available']:
                    row['pathing'] = path
                else:
                    usable = set()
            else:
                row.update(values)
                row.pop('enemyId', None)
            row['fieldStates'] = {domain + '.' + key: current if key in usable else missing for key in enabled}
            for key in keys:
                if key in usable:
                    name = domain + '.' + key
                    observed[name] = observed.get(name, 0) + 1
            items.append(project_snapshot(domain, _safe(row), policy, 'display'))
        session_id, session_origin, session_ordinal = context[-1]
        reason = '' if valid else reading.get('reason') or 'source_unavailable'
        payload = {'items': items, 'meta': {'sessionId': session_id, 'sessionOrigin': session_origin,
            'sessionOrdinal': session_ordinal, 'policyGeneration': policy.generation,
            'captureSource': 'pc', 'sourceFrame': frame if valid else None,
            'latestKnownFrame': sample.frame if sample is not None else None,
            'collectionState': 'current' if valid else 'unavailable', 'observedFields': observed,
            'reason': reason, 'code': code_for_reason(reason) or ('CAPTURE.SOURCE_UNAVAILABLE' if reason else None)}}
        stream = self._streams['enemy-fast']
        encoded = stream.encode(payload) if valid else None
        with self._pc_enemy_lock:
            if context != self._pc_enemy_context or not self.window._presentation.web_active:
                return False
            previous = self._pc_enemy_field_failures.get(topic)
            log_transition, suppressed = False, 0
            if not valid:
                if previous and previous['reason'] == reason:
                    return False
                payload['meta']['sourceFrame'] = self._pc_enemy_field_frames.get(topic)
                if sample is None:
                    payload['meta']['latestKnownFrame'] = payload['meta']['sourceFrame']
                published = stream.publish(topic, payload)
                if published:
                    self._pc_enemy_field_failures[topic] = {'reason': reason, 'code': payload['meta']['code']}
                    log_transition, suppressed = self._pc_scope_log_limiter.allow(
                        f"{topic}:{payload['meta']['code']}", time.monotonic())
                    if log_transition:
                        self._pc_logged_failures.add(topic)
            else:
                published = stream.publish_encoded(topic, encoded)
                if published:
                    self._pc_enemy_field_frames[topic] = frame
                    self._pc_enemy_field_failures.pop(topic, None)
                    log_transition = topic in self._pc_logged_failures
                    self._pc_logged_failures.discard(topic)
        if log_transition:
            self.diagnostics.logger.emit('info' if valid else 'warn', 'capture.pc.scope',
                'PC 局部字段读取恢复' if valid else 'PC 局部字段读取失败', code=payload['meta']['code'],
                limit=False, suppressed=suppressed or None, topic=topic, scope='overview', reason=reason, revision=context[0], sessionId=session_id,
                policyGeneration=policy.generation, lastAcceptedFrame=payload['meta']['sourceFrame'])
        return published

    def _pc_status(self, *, include_metrics=False):
        status = self.window._pc_capture.status(include_metrics=include_metrics)
        with self._pc_enemy_lock:
            context = self.pc_enemy_fast_context
            if (context and context[0] == status.get('revision') and context[3] == status.get('policyGeneration')
                    and context[-1][0] == status.get('sessionId') and self._pc_enemy_field_failures):
                status['failedScopes'] = {**status.get('failedScopes', {}), **self._pc_enemy_field_failures}
        return status

    def _expire_detail_targets(self):
        now = time.monotonic()
        self._detail_targets = {client: owner for client, owner in self._detail_targets.items()
                                if now - owner['seen'] < 10.0}

    def detail_requests(self):
        """Worker-safe web demand, separate from desktop selected targets."""
        with self._lock:
            self._expire_detail_targets()
            context = self._detail_context()
            result = {}
            for kind in ('enemy', 'character'):
                ids = {target[0] for owner in self._detail_targets.values()
                       if (target := owner['targets'].get(kind)) and target[1] == context}
                result[kind + '_detail'] = {'rateHz': 60.0 if ids else 0.0,
                                            'scopeAll': False, 'ids': ids}
            return result

    @staticmethod
    def _column_defs(domain, definitions):
        return [{**column, "path": FIELD_REGISTRY[f"{domain}.{column['key']}"].paths[0]
                 if f"{domain}.{column['key']}" in FIELD_REGISTRY
                 and FIELD_REGISTRY[f"{domain}.{column['key']}"].paths else column['key']}
                for column in definitions]

    def start(self):
        url = self.server.start()
        if not self._stream_threads:
            for channel in ('clock', 'modules'):
                thread = threading.Thread(target=self._watch_source, args=(channel,),
                                          name='webui-' + channel, daemon=True)
                self._stream_threads.append(thread)
                thread.start()
        self.timer.start()
        return url

    def stop(self):
        self.timer.stop()
        with self._lock:
            self._detail_targets.clear()
        self._stream_stop.set()
        for thread in self._stream_threads:
            thread.join(timeout=1.5)
        self._adb_pool.shutdown(wait=False, cancel_futures=True)
        self.adb_selection.close()
        self.diagnostics.close()
        self.server.stop()

    def _watch_source(self, channel):
        """Observe existing accepted batches; never add game IO or touch widgets."""
        revision = 0
        retry_delay = 0.
        api = self.window._websocket_api
        if api is None:
            return
        while not self._stream_stop.is_set():
            if not self.window._presentation.web_active:
                self._stream_stop.wait(.25)
                continue
            presentation_revision = self._presentation_revision
            try:
                current, data = api.wait_local_update(channel, revision, timeout=.25)
                if current != revision and not self._stream_stop.is_set():
                    if channel == 'clock':
                        # A wait can finish after desktop ownership changed.
                        with self._lock:
                            if (self.window._presentation.web_active
                                    and presentation_revision == self._presentation_revision):
                                self._streams[channel].publish('clock', data)
                    elif not self._module_pending.is_set():
                        self._module_pending.set()
                        try:
                            self.sourceChanged.emit()
                        except Exception:
                            self._module_pending.clear()
                            raise
                    revision = current
                retry_delay = 0.
            except Exception:
                if self._stream_stop.is_set():
                    return
                if not retry_delay:
                    _LOG.exception('界面数据通知失败，等待重试',
                                   extra={'evt': 'webui.source', 'code': 'UI.CALLBACK_FAILED'})
                retry_delay = min(5., retry_delay * 2 or .25)
                self._stream_stop.wait(retry_delay)

    @Slot()
    def _refresh_source(self):
        self._module_pending.clear()
        if not self._stream_stop.is_set():
            self.refresh()

    def state(self):
        with self._lock:
            if not self.window._presentation.web_active:
                return {'presentationWaiting': True}
            result = copy.deepcopy(self._state)
        result['enemyFastStream'] = True
        api = self.window._websocket_api
        if api is not None:
            result['clock'] = api.wait_local_update('clock', -1, timeout=0)[1] or {}
        return result

    @staticmethod
    def _root():
        return Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[3]

    def policy(self):
        return {**self.window._field_policy.to_dict(),
                "registry": [spec.to_dict() for spec in FIELD_REGISTRY.values() if spec.domain != "internal"]}

    def health(self):
        """Cheap, side-effect-free operator snapshot; never probes the device here.

        HTTP handlers run on the server thread, so a health read must not block
        on adb, IPC or disk. Everything reported is already in memory.
        """
        window = self.window
        meta = (window._garrison.snapshot() or {}).get('meta') or {}
        pc_active = window._capture_source == 'pc' and window._general_capture_enabled()
        pc = self._pc_status() if pc_active else {}
        errors = self.diagnostics.error_counts(10)
        with self._lock:
            capture = CaptureRate.for_display(self._capture_report, time.perf_counter())
        spec = BY_CODE.get(meta.get('code') or code_for_reason(meta.get('reason')))
        degraded = (window._garrison_enabled and meta.get('collectionState') == 'unavailable'
                    and not meta.get('listening') and (spec is None or spec.severity != 'info'))
        pc_spec = BY_CODE.get(pc.get('code'))
        pc_degraded = bool(pc_spec and pc['state'] != 'authorizing' and pc_spec.severity != 'info')
        pc_degraded |= any(scope['code'] in {'CAPTURE.READ_FAILED', 'CAPTURE.FRAME_INCONSISTENT'}
                           for scope in pc.get('failedScopes', {}).values())
        degraded = degraded or pc_degraded
        return {
            'status': 'degraded' if degraded else 'ok',
            'capture': 'error' if degraded else 'ok',
            'sessionId': self.diagnostics.metadata().get('sessionId'),
            'logFormat': 'jsonl',
            'subsystems': {
                'garrison': {'enabled': self.window._garrison_enabled,
                             'state': meta.get('collectionState'),
                             'code': meta.get('code'), 'reason': meta.get('reason'),
                             'listening': bool(meta.get('listening')),
                             'listenSecondsLeft': meta.get('listenSecondsLeft')},
                'general': {'enabled': window._general_capture_enabled(),
                            'metrics': capture},
                'pc': {'enabled': pc_active, 'degraded': pc_degraded, **pc},
                'adb': {'serial': self.window._enemy_reader.mc.adb_serial,
                        'root': getattr(self, '_adb_root', None)},
                'logs': self.diagnostics.summary(),
            },
            'errors': errors,
        }

    def _character_overview(self, values, snapshot, policy):
        """Project the desktop's cumulative overview, including retired operators.

        History is deliberately last-known cumulative data, not a current HP or
        position. An invalidated source/generation must never revive it as live.
        Only local display policy applies; WS publishing is independent.
        """
        meta = values.get('characters', {}).get('meta', {})
        available = (meta.get('collectionState') == 'current'
                     and meta.get('policyGeneration') == policy.generation)
        enabled = lambda key: policy.enabled('character.' + key) and policy.enabled('character.' + key, 'display')
        result = {'available': available, 'meta': copy.deepcopy(meta), 'rows': [],
                  'damageAvailable': available and enabled('damage_total'),
                  'healingAvailable': available and enabled('healing_total'),
                  'globalTotal': None}
        if not available:
            return result
        history = self.window._character_stats_history
        characters = snapshot.get('characters', ())
        rows = build_character_overview([*characters, *history])
        metrics = {}
        for key, metric in (('damage_total', 'damage'), ('healing_total', 'healing')):
            eligible = [character for character in characters
                        if getattr(character, 'field_states', {}).get('character.' + key, {}).get(
                            'collectionState') in {'current', 'historical'}]
            eligible_history = [character for character in history
                                if getattr(character, 'field_states', {}).get('character.' + key, {}).get(
                                    'collectionState') == 'historical']
            metrics[metric] = {row['cid'] or row['name']: row[metric]
                               for row in build_character_overview([*eligible, *eligible_history])}
        for index, row in enumerate(rows):
            key = row['cid'] or row['name']
            result['rows'].append({'id': str(index),
                'name': row['name'] if enabled('name') else f'干员 {index + 1}',
                'damage': metrics['damage'].get(key) if result['damageAvailable'] else None,
                'healing': metrics['healing'].get(key) if result['healingAvailable'] else None})
        if enabled('global_total_damage'):
            summary = values.get('characters', {}).get('globalDamageSummary') or {}
            result['globalTotal'] = summary.get('globalDamageSummary')
        return result

    def refresh(self):
        try:
            return self._profiler.call('webui_refresh', self._refresh)
        except Exception:
            _LOG.exception('界面状态刷新失败', extra={'evt': 'webui.refresh', 'code': 'UI.CALLBACK_FAILED'})
        finally:
            self._profiler.report(print)

    def _adb_status(self, path: str, serial: str, *, probe_allowed=True) -> dict:
        # Poll the selected transport once per backend, independent of game state
        # or browser count. Never reconnect a device from a status indicator.
        target = (path, serial) if probe_allowed else None
        now = time.monotonic()
        if target != self._adb_target:
            if self._adb_probe is not None:
                self._adb_probe.cancel()
            self._adb_probe = None
            self._adb_target = target
            self._adb_presence = 'unknown'
            self._adb_checked_at = 0.0
        if self._adb_probe is not None and self._adb_probe.done():
            completed, self._adb_probe = self._adb_probe, None
            try:
                self._adb_presence = completed.result()
            except CancelledError:
                self._adb_presence = 'unknown'
            except Exception as exc:
                self._adb_presence = 'unknown'
                _LOG.warning('设备状态探测失败，等待重试 (%s)', type(exc).__name__,
                             extra={'evt': 'adb.probe', 'code': 'ADB.PROBE_FAILED'})
        if now - self._adb_checked_at > 6:
            self._adb_presence = 'unknown'
        if (probe_allowed and path and serial and not self._stream_stop.is_set() and self._adb_probe is None
                and (not self._adb_checked_at or now - self._adb_checked_at >= 3)):
            self._adb_checked_at = now
            self._adb_probe = self._adb_pool.submit(probe_adb_presence, path, serial, connect=False, timeout=1.5)
        return {'path': path, 'serial': serial, 'presence': self._adb_presence}

    def _refresh(self):
        window = self.window
        if not window._presentation.web_active:
            return
        api = window._websocket_api
        policy = window._field_policy.snapshot()
        versions = api.local_versions() if api is not None else {}
        signature = (policy.generation, repr(window._enemy_dec), repr(window._character_dec))
        configuration_changed = signature != self._values_signature
        updated = {key for key in versions.keys() | self._versions.keys()
                   if configuration_changed or versions.get(key) != self._versions.get(key)}
        values = dict(self._values)
        for key in updated:
            values.pop(key, None)
        if updated and api is not None:
            values.update(api.local_snapshot(updated))
        ws = api.status_snapshot() if api is not None else {"state": "stopped", "enabled": False}
        ws["gameUrl"] = f"ws://127.0.0.1:{ws.get('port') or 8765}/v2/game"
        snapshot = getattr(window, '_webui_runtime_snapshot', {})
        from .websocket_api import entity_public_id
        local_requests = self.detail_requests()
        for domain in ('enemy', 'character'):
            topic = domain + '_detail'
            if topic not in updated:
                continue
            selected_rows = [row for row in snapshot.get('external_' + domain + '_details', ())
                             if entity_public_id(domain, row, 1) in local_requests[topic]['ids']]
            selected = snapshot.get('detail_' + domain)
            if selected is not None and all(getattr(row, 'addr', None) != selected.addr for row in selected_rows):
                selected_rows.append(selected)
            if snapshot.get('frame_consistent') is False:
                continue
            for selected in selected_rows:
                identity = entity_public_id(domain, selected, 1)
                for item in values.get(topic, {}).get('items', ()):
                    if item.get('id') == identity:
                        item['localDiagnostics'] = _local_detail_diagnostics(selected, domain, policy)
                        # Native semantic descriptions are presentation metadata,
                        # not new fields added to external buff objects. Copy each
                        # row before decoration; accepted WS sources stay immutable.
                        for key, attr in (('buffs', 'buffs'), ('globalBuffs', 'global_buffs')):
                            raw_buffs = getattr(selected, attr, ())
                            decorated = []
                            for raw_buff, public_buff in zip(raw_buffs, item.get(key, ())):
                                if key == 'buffs':
                                    extra = {'displayName': buff_chinese_name(raw_buff),
                                             'displayDescription': describe_active_buff(raw_buff)}
                                else:
                                    description = describe_global_buff(raw_buff, selected)
                                    if domain == 'character':
                                        description = description.replace('当前选中敌人', '当前干员')
                                    extra = {'displayName': global_buff_chinese_name(raw_buff),
                                             'displayDescription': description,
                                             'displayBuffDefinitions': [describe_buff_def(value)
                                                for value in (raw_buff.get('buff_defs') or ())]}
                                decorated.append({**public_buff, **extra})
                            if key in item:
                                item[key] = decorated
        for domain, key, formatter in (("enemy", "enemies", format_column_value),
                                       ("character", "characters", format_character_column)):
            if key not in updated:
                continue
            rows = values.get(key, {}).get("items", [])
            raw_rows = snapshot.get(key, ())
            from .websocket_api import entity_public_id
            by_id = {entity_public_id(domain, entity, index): entity
                     for index, entity in enumerate(raw_rows, 1)}
            for row in rows:
                entity = by_id.get(row.get("id"))
                if entity is None:
                    continue
                row["columns"] = {}
                for col in self._columns[domain]:
                    field_id = f"{domain}.{col['key']}"
                    if col['key'] in {"row", "detail"}:
                        continue
                    if not policy.enabled(field_id, "display") or not policy.enabled(field_id):
                        continue
                    record = getattr(entity, 'field_states', {}).get(field_id, {})
                    if record and record.get("state", record.get("collectionState")) not in {"current", "static", "historical"}:
                        row["columns"][col['key']] = "未采集" if not policy.enabled(field_id) else "不可用"
                        continue
                    decimals = window._enemy_dec if domain == "enemy" else window._character_dec
                    row["columns"][col['key']] = formatter(col['key'], entity, decimals)
        # Status values are copied on the Qt owner thread. HTTP only sees these
        # plain dictionaries, including when the WS service is disabled.
        engines = window._effective_capture_engines()
        host_only = window._capture_source == "pc" or engines["protocol_tool"] == "safe"
        result = {**values, "clock": values.get("battle", {}), "version": VERSION,
                  "characterOverview": self._character_overview(values, snapshot, policy)
                      if 'characters' in updated or configuration_changed
                      else self._state.get('characterOverview', {}),
                  "columns": self._columns, "policyGeneration": policy.generation,
                  "garrison": window._garrison.snapshot(),
                  "captureEngines": {
                      **engines,
                      "source": window._capture_source,
                      "pc_capture": self._pc_status(include_metrics=True),
                      "general_enabled": window._general_capture_enabled(),
                      "garrison_enabled": window._garrison_enabled,
                      "protocol_enabled": window._garrison_enabled,
                      "protocol_default": engines.get("garrison_default") is True,
                      **window._garrison.protocol.status_meta(),
                  },
                  "notifications": self.diagnostics.notifications(),
                  "service": {"ws": ws,
                    "operationsRevision": window._operations_history.revision,
                    "operationsSessionId": window._operations_history.session_id,
                    "logs": {**self.diagnostics.metadata(),
                             "summary": self.diagnostics.summary(),
                             "errors": self.diagnostics.error_counts(10)},
                    "autoRefresh": copy.deepcopy(window._auto_refresh_status),
                    "enemy": window.status['enemy'],
                    "captureMetrics": CaptureRate.for_display(snapshot.get('capture_metrics'), time.perf_counter())
                        if window._general_enabled else None,
                    "garrisonMetrics": window._garrison.operations_metrics(),
                    "character": window.status['character'],
                    "deploy": window.status['deploy'],
                    "rng": window.status['rng'],
                    "adb": self._adb_status(window._enemy_reader.mc.adb_path,
                                            window._enemy_reader.mc.adb_serial,
                                            probe_allowed=window._general_enabled or not host_only)},
                  "options": {key: window._custom_options.get(key) for key in
                              ("toast", "auto_detect_stage_change", "auto_addressing", "websocket_api")}}
        # Modules are independently versioned; only changed encoded values go
        # over the wire. Never send the clock/battle via this bulky channel.
        modules = {key: value for key, value in result.items() if key not in {'clock', 'battle'}}
        for key in self._module_keys | modules.keys():
            if key in self._source_keys and key not in updated and not configuration_changed:
                continue
            if key == 'characterOverview' and 'characters' not in updated and not configuration_changed:
                continue
            self._streams['modules'].publish(key, modules.get(key))
        self._values, self._values_signature = values, signature
        self._versions = versions
        self._module_keys = set(modules) | self._source_keys
        with self._lock:
            self._state = result
            self._capture_report = snapshot.get('capture_metrics') if window._general_enabled else None

    def call(self, action, params):
        future = Future()
        deadline = time.monotonic() + _COMMAND_TIMEOUT
        scope = command_scope(action, params)
        self.request.emit({"action": action, "params": params, "future": future, "deadline": deadline, "scope": scope})
        wait([future], timeout=max(0.0, deadline - time.monotonic()))
        if not future.done():
            if future.cancel():
                raise TimeoutError("操作尚未开始，请重试")
            if not future.done():
                future.add_done_callback(lambda finished: _record_late_command(finished, scope=scope))
                raise UiError("UI.COMMAND_OUTCOME_UNKNOWN", scope=scope)
        return future.result()

    @Slot(object)
    def _execute(self, request):
        future = request["future"]
        if not future.set_running_or_notify_cancel():
            return
        if time.monotonic() >= request["deadline"]:
            future.set_exception(TimeoutError("操作尚未开始，请重试"))
            return
        try:
            with event_scope(request.get("scope")):
                result = self._command(request["action"], request["params"])
        except Exception as exc:
            future.set_exception(exc)
            return
        future.set_result(result)
        self.refresh()

    def _command(self, action, params):
        w = self.window
        if action == "capture-source":
            if self.adb_selection.busy:
                raise ValueError("ADB 操作尚未结束，请等待完成后切换来源")
            w._set_capture_source(params.get("source"))
            return {"accepted": True, "source": w._capture_source}
        if action == "pc-redetect":
            return {"accepted": True, "requestId": w._redetect_pc()}
        if action == "pc-scan":
            w._rescan_pc()
            return {"accepted": True}
        if action in {
            "enemy-scan", "character-scan", "deploy-scan", "rng-scan", "timer", "mini",
            "full-refresh", "auto-address-once", "cache", "stage-export", "deploy-export",
            "rng-export", "adb-detect", "adb-devices", "adb-browse", "adb-root",
        } or (action == "adb" and params.get("path") is not None):
            w._require_emulator_source()
        if action == 'frontend':
            target = params.get('target')
            result = w._switch_frontend(target, params.get('token'), params.get('clientId'))
            if target == 'page-status':
                if 'workbenchMode' in params:
                    mode = params['workbenchMode']
                    if mode not in ('overview', 'roguelike', 'garrison'):
                        raise ValueError('未知工作台模式')
                    if mode != w._workbench_mode:
                        w._workbench_mode = mode
                        w._sync_exploration_mode()
                with self._lock:
                    owner = self._detail_targets.get(params.get('clientId'))
                    if owner is not None:
                        owner['seen'] = time.monotonic()
            if target in {'status', 'page-status'}:
                result['streams'] = self.server.stream_counts()
            return result
        if action.startswith('logs-'):
            return self.diagnostics.command(action, params)
        if action == "policy":
            if params.get("generation") != w._field_policy.snapshot().generation:
                raise ValueError("策略已被其他窗口更新，请刷新后重试")
            w._field_policy.commit(params["fields"])
            return self.policy()
        if action == "garrison-reconnect":
            if w._capture_source != "pc" or not w._host_garrison.request_pc_reconnect():
                raise ValueError("请在 PC 端开启卫戍引擎后重试")
            return {"accepted": True}
        if action == "capture-engine":
            if self.adb_selection.switching:
                raise ValueError("正在切换 ADB，请完成后再修改采集引擎")
            engine, key, value = params.get("engine"), params.get("key"), params.get("value")
            if engine not in ("general", "garrison", "protocol") or key not in ("enabled", "default", "tool"):
                raise ValueError("不支持的采集引擎选项")
            if key in ("enabled", "tool") and params.get("source", w._capture_source) != w._capture_source:
                raise ValueError("采集来源已切换，请按当前来源重新选择")
            if key == "tool":
                if engine != "protocol":
                    raise ValueError("不支持的卫戍采集方式")
                w._set_protocol_tool(value)
                return {"accepted": True}
            if engine == "protocol":
                raise ValueError("协议启停与启动偏好请使用卫戍引擎设置")
            if type(value) is not bool:
                raise ValueError("不支持的采集引擎选项")
            if key == "default":
                w._custom_options.set("capture_engines", engine + "_default", value)
            else:
                w._set_engine_enabled(engine, value)
            return {"accepted": True}
        if action == 'manual-addressing':
            return w.manual_addressing(params.get('operation'), params)
        if action == 'rng-export':
            return {'payload': w.build_rng_export(params.get('role')), 'filename': 'rng.json'}
        handlers = {"enemy-scan": w._on_enemy_scan, "character-scan": w._on_character_scan,
                    "enemy-stop": w._stop_enemy_poll, "character-stop": w._stop_enemy_poll,
                    "deploy-scan": w._on_deploy_scan, "deploy-stop": w._on_deploy_stop,
                    "rng-scan": w._on_rng_scan, "rng-stop": w._on_rng_stop,
                    "timer": w._on_open_timer_tool, "mini": w._enter_enemy_mini_mode}
        if action in handlers:
            if action.endswith("-scan"):
                if not w._general_enabled:
                    raise ValueError("通用引擎已关闭")
                if self.adb_selection.switching:
                    raise ValueError("正在切换 ADB，请等待旧监控停止完成")
                path = w._enemy_reader.mc.adb_path
                if not path or not Path(path).is_file():
                    raise ValueError("请先设置有效的 ADB 路径，再启动扫描")
            result = handlers[action]()
            if isinstance(result, dict):
                return result
            return {"accepted": True, "message": "命令已交给微风的工具包；扫描结果请查看模块状态"}
        if action == "full-refresh":
            if self.adb_selection.switching:
                raise ValueError("正在切换 ADB，请等待切换完成后再刷新")
            path = w._enemy_reader.mc.adb_path
            if not path or not Path(path).is_file():
                raise ValueError("请先设置有效的 ADB 路径，再启动扫描")
            w._run_auto_refresh(manual=True)
            return {"accepted": True, "message": "已启动全量刷新：关卡与操作 → 敌人与干员 → 随机数"}
        if action == "auto-address-once":
            if self.adb_selection.switching:
                raise ValueError("正在切换 ADB，请等待切换完成后再寻址")
            w._start_guest_addressing_once()
            return {"accepted": True, "message": "已启动单次自动寻址；结果请查看游戏时钟和气泡提示"}
        if action == "timeline":
            if not (self.server._assets / 'timeline-tool' / 'index.html').is_file():
                raise ValueError("排轴工具资源尚未构建，请构建 Electron 前端")
            return {"accepted": True, "url": "/timeline-tool/", "message": "排轴工具已打开"}
        if action in {"cache", "stage-export", "deploy-export"}:
            if action == "cache":
                payload = w._battle_cache.bundle()
            elif action == "stage-export":
                payload = w._battle_cache.stage_export()
                if not payload:
                    raise ValueError("尚无已采集的关卡数据，请先扫描关卡")
            else:
                payload = w._build_deploy_export_payload(w._deploy_events, w._deploy_stage_info)
            return {"payload": payload, "filename": action + ".json"}
        if action == "detail":
            kind = params.get("kind")
            if kind not in {"enemy", "character"}:
                raise ValueError("未知对象类型")
            client = params.get('clientId', 'legacy-web')
            w._presentation._validate_client(client)
            identity = params.get('id')
            if identity is not None:
                topic = 'enemies' if kind == 'enemy' else 'characters'
                if getattr(w, '_capture_source', 'emulator') == 'pc':
                    api = w._websocket_api
                    payload = api.local_snapshot().get(topic, {}) if api is not None else {}
                    present = payload.get('meta', {}).get('collectionState') == 'current' and any(
                        row.get('id') == identity for row in payload.get('items', ()))
                    if not present and kind == 'enemy' and api is not None:
                        session = api.session_id
                        with self._pc_enemy_lock:
                            context = self._pc_enemy_context
                            present = context is not None and context[-1][0] == session and identity in self._pc_enemy_ids
                else:
                    from .websocket_api import entity_public_id
                    rows = getattr(w, '_webui_runtime_snapshot', {}).get(topic, ())
                    present = w._enemy_poll is not None and any(entity_public_id(kind, row, index) == identity
                                                               for index, row in enumerate(rows, 1))
                if not present:
                    raise ValueError("对象已离场或监控未启动")
            with self._lock:
                self._expire_detail_targets()
                if client not in self._detail_targets and len(self._detail_targets) >= 128:
                    raise ValueError('网页详情数量已达上限')
                owner = self._detail_targets.setdefault(client, {'seen': time.monotonic(), 'targets': {}})
                owner['seen'] = time.monotonic()
                if identity is None:
                    owner['targets'].pop(kind, None)
                else:
                    owner['targets'][kind] = (identity, self._detail_context())
                if not owner['targets']:
                    self._detail_targets.pop(client, None)
            return {"accepted": True}
        if action == "precision":
            kind, places = params.get("kind"), params.get("places")
            if kind not in {"enemy", "character"} or isinstance(places, bool) or not isinstance(places, int) or not 0 <= places <= 6:
                raise ValueError("小数位数必须为 0–6 的整数")
            decimals = w._enemy_dec if kind == "enemy" else w._character_dec
            decimals.update({key: places for key in decimals})
            decimals["default"] = places
            return {"accepted": True}
        if action == "ws-toggle":
            enabled = params.get("enabled")
            if not isinstance(enabled, bool):
                raise ValueError("enabled 必须为布尔值")
            w._on_websocket_api_toggled(enabled)
            return {"accepted": True}
        if action == "rng-count":
            count = params.get("count")
            if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 500:
                raise ValueError("预测数必须为 1–500 的整数")
            w.set_rng_predict_count(count)
            return {"accepted": True}
        if action == "setting":
            if self.adb_selection.switching:
                raise ValueError("正在切换 ADB，请完成后再修改运行设置")
            section, key, value = params.get("section"), params.get("key"), params.get("value")
            toggles = {"auto_detect_stage_change": w._on_auto_refresh_toggled,
                       "auto_addressing": w._on_auto_addressing_toggled,
                       "toast": w._on_toast_enabled_toggled}
            if key == "enabled" and section in toggles and isinstance(value, bool):
                toggles[section](value)
                return {"accepted": True}
            if section == "toast" and key == "duration_ms" and isinstance(value, dict):
                from ..toast import LEVELS
                if set(value) - set(LEVELS) or any(isinstance(n, bool) or not isinstance(n, int)
                                                  or not 10 <= n <= 120000 for n in value.values()):
                    raise ValueError("气泡时长必须为 10–120000 毫秒")
                current = (w._custom_options.get("toast") or {}).get("duration_ms", {})
                w._custom_options.set(section, key, {**current, **value})
                return {"accepted": True}
            raise ValueError("未知运行设置")
        if action == "adb":
            if params.get("path") is None:
                return {"path": w._enemy_reader.mc.adb_path, "serial": w._enemy_reader.mc.adb_serial}
            return self.adb_selection.start("apply", params)
        if action in {"adb-detect", "adb-devices", "adb-browse"}:
            return self.adb_selection.start(action.removeprefix("adb-"), params)
        if action == "adb-root":
            # 显式提权：会重启 adbd，只能由用户点击触发。
            return self.adb_selection.start("root", params)
        if action == "adb-job":
            return self.adb_selection.snapshot(params.get("id"))
        if action == "adb-cancel":
            return self.adb_selection.cancel(params.get("id"))
        raise ValueError(f"未知命令：{action}")

    def docs(self, name):
        if name == "guide":
            path = self._root() / "docs" / "新手使用教程.md"
            return path.read_text(encoding="utf-8") if path.is_file() else "# 使用教程\n\n教程文件尚未安装。"
        if name == "announcements":
            directory = renderer_root().parent if getattr(sys, "frozen", False) else self._root() / "docs"
            path = directory / f"RELEASE_NOTES_{VERSION_LABEL}.md"
            return path.read_text(encoding="utf-8") if path.is_file() else ""
        from .websocket_docs import api_documentation
        return api_documentation()
