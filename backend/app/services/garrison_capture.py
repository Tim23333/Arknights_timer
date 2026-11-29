"""Own the optional garrison capture worker and its process-local IPC."""
import json
import logging
import os
import subprocess
import threading
from collections import Counter, deque
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from time import monotonic, perf_counter
from uuid import uuid4

from tools.enemy_health.enemy_db import load_enemy_db
from tools.enemy_health.frame_metrics import CaptureRate
from ..errors import ContractError, EngineError, TimelineError, code_for_reason, spec_for
from .garrison_archive_writer import ArchiveWriter
from .garrison_scene_contract import (CONNECTION_LABELS as _CONNECTION, FIELD_DOMAINS as _DOMAINS,
                                     PHASE_LABELS as _PHASES)
from .garrison_binding import BindingDiscovery
from .garrison_events import COMBAT_PHASES, PREPARATION_PHASES, CombatFrames, source_frame
from .garrison_operations import LocalOperations
from .garrison_forecast import EnemyForecast
from .garrison_protocol_capture import GarrisonProtocolCapture, GuestProcess
from .garrison_protocol_report import MatchScope, OPENING_WAIT_SECONDS, opening_signature
from .garrison_report import BattleReportHistory
from .garrison_shop import RefreshCounts, decorate_shop, load_garrison_catalog, local_preparation_inventory
from .garrison_transport import GarrisonMemory
from .engine_errors import classify_failure
from .device_watch import EmulatorWatch


_LOG = logging.getLogger(__name__)
_LAST_BATTLE_KEYS = ('captureSessionId', 'stageId', 'modeId', 'round', 'selfSeat',
                     'players', 'records', 'recordsVersion', 'enemyPlan', 'betaReport')
_RETRY_DELAY = 0.05
_REDISCOVERY_INTERVAL = 20
_CRASH_LOOP_THRESHOLD = 3
_CRASH_LOOP_DELAY = 300.0
_SCENE_PENDING_ESCALATE_SECONDS = 5.0
_OPENING_IDLE_POLL = 0.5
_OPENING_ACTIVE_POLL = 0.2
_TERMINAL_PROTOCOL_SECONDS = 3.0
_TERMINAL_DIAGNOSTICS_SECONDS = 5.0
_PROTOCOL_SCOPE_SECONDS = 2.0
_PROTOCOL_TRANSIENT_SECONDS = 6.0


def capture_meta(state, reason, code=None, observed=None, extra=None):
    """快照 meta 的唯一构造点。

    ``reason`` 保持历史取值不变（旧客户端继续可用），``code`` 由码表推导，
    两者同时发布；未登记的 reason 只保留 reason，不臆造 code。
    ``extra`` 只放附加状态（如监听剩余秒数），不覆盖既有键。
    """
    meta = {'collectionState': state, 'reason': reason,
            'code': code or code_for_reason(reason),
            'sourceFrame': None, 'observedAt': observed}
    for key, value in (extra or {}).items():
        if value is not None and key not in meta:
            meta[key] = value
    return meta


@dataclass(frozen=True)
class CaptureOutcome:
    """决策点唯一产物：状态、兼容 reason、稳定 code 与下一次重试间隔。

    传输层仍用异常表达"读失败"，但只在采集循环边界翻译一次；循环内部不靠
    ``try/except`` 决定业务状态，避免同一失败在不同层得到不同解释。
    """

    state: str
    reason: str | None
    code: str | None
    retry: bool = True
    delay: float = _REDISCOVERY_INTERVAL


def outcome_for(exc: BaseException, failure_streak: int = 0) -> CaptureOutcome:
    if isinstance(exc, TimelineError):
        code, retry = exc.code, exc.retryable
    else:
        code = classify_failure(str(exc))
        try:
            retry = spec_for(code).retryable
        except KeyError:
            retry = True
    if failure_streak >= _CRASH_LOOP_THRESHOLD and code == 'CAPTURE.READ_FAILED':
        # 连续崩溃时不再每 20 秒重试，避免日志风暴掩盖首个堆栈。
        return CaptureOutcome('unavailable', 'read_failed',
                              'ENGINE.WORKER_CRASH_LOOP', retry=False,
                              delay=_CRASH_LOOP_DELAY)
    if code == 'ENGINE.WORKER_CRASH_LOOP':
        return CaptureOutcome('unavailable', 'read_failed', code,
                              retry=False, delay=_CRASH_LOOP_DELAY)
    if code == 'CAPTURE.SCENE_PENDING':
        # 切场/进局瞬间绑定对象未就绪：等待态，不当作失败。
        return CaptureOutcome('waiting', 'scene_pending', code, retry=True)
    return CaptureOutcome('unavailable', 'read_failed', code, retry=retry)


def classify_sample_error(message, persistent: bool) -> tuple[str, str]:
    """单次样本错误 → (reason, code)。

    不核验游戏版本：切场/进局瞬间的绑定类错误先按"载入中"处理，同一类错误
    持续超过 ``_SCENE_PENDING_ESCALATE_SECONDS`` 才升级为通用的"读取失败"。
    """
    code = classify_failure(str(message))
    if code == 'CAPTURE.SCENE_PENDING':
        if persistent:
            return 'read_failed', 'CAPTURE.READ_FAILED'
        return 'scene_pending', code
    return 'read_failed', code


def transition_of(previous: dict, current: dict) -> tuple | None:
    """状态或错误码发生变化时返回 (旧状态, 旧码, 新状态, 新码)。"""
    before = previous.get('meta') or {}
    after = current.get('meta') or {}
    if (before.get('collectionState'), before.get('code')) == (
            after.get('collectionState'), after.get('code')):
        return None
    return (before.get('collectionState') or 'unknown', before.get('code'),
            after.get('collectionState') or 'unknown', after.get('code'))


def attach_preview_details(plan, evidence):
    """Join confirmed preview objects without assigning stats to ambiguous plan rows."""
    if not evidence or not evidence['items']:
        return plan
    plan_rows = plan or ()
    counts = Counter(row['enemyId'] for row in plan_rows)
    preview_counts = Counter(row['enemyId'] for row in evidence['items'])
    fields = ('hp', 'maxHp', 'attack', 'defense', 'resistance', 'skills')
    by_id = {
        row['enemyId']: {'sourceFrame': evidence['sourceFrame'],
                         **{key: row[key] for key in fields if key in row}}
        for row in evidence['items'] if preview_counts[row['enemyId']] == 1
    }
    result = [
        {**row, 'preview': by_id[row['enemyId']]}
        if counts[row['enemyId']] == 1 and row['enemyId'] in by_id else row
        for row in plan_rows
    ]
    result.extend({'enemyId': enemy_id, 'preview': detail}
                  for enemy_id, detail in by_id.items() if enemy_id not in counts)
    return result or plan


def _apply_formation(value: dict) -> None:
    if value['phase'] not in PREPARATION_PHASES:
        return
    formation = (value.get('chessState') or {}).pop('formation', None)
    if not isinstance(formation, list):
        return
    lineup = value.get('lineup')
    if lineup is None:
        value['preparationLineup'] = {'items': formation, 'placedOnly': True}
        return
    placed = {item['id']: item for item in formation}
    rows = []
    for row in lineup:
        piece = placed.pop(row['id'], None)
        if piece and piece['chessId'] == row['chessId']:
            row = {**row, **piece}
        else:
            row = {**row, 'onBoard': False}
        rows.append(row)
    value['preparationLineup'] = {'items': [*rows, *placed.values()], 'placedOnly': False}


def executable_path(runtime_root, bundled):
    suffix = '.exe' if os.name == 'nt' else ''
    path = Path(runtime_root)
    directory = ('tools/garrison_engine' if bundled else 'backend/build/garrison_engine/release')
    return path / directory / ('timeline-garrison' + suffix)


class GarrisonCapture:
    def __init__(self, executable, *, notify=None, report_store=None, notify_protocol_status=None):
        self._executable = executable
        self._notify = notify
        self._notification_pending = False
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._thread = None
        self._process = None
        self._memory = None
        self._closed = False
        self._target = None
        self._generation = 0
        self._identity = None
        self._session = None
        self._names = None
        self._refresh_counts = RefreshCounts()
        self._metrics = None
        self._capture_rate = CaptureRate()
        self.record_operations = None
        self._operations = LocalOperations()
        self._frames = CombatFrames()
        self._forecast = EnemyForecast(self._enemy_name)
        self._report = BattleReportHistory()
        self.report_store = report_store
        self._archive_writer = ArchiveWriter(report_store) if report_store is not None else None
        self._archive_revisions = count()
        self._last_battle = None
        self._protocol_terminal = None
        self._protocol_stage_seed: int | None = None
        self._protocol_opening_until = 0.
        self._protocol_scope_until = 0.
        self._protocol_loading = False
        self._protocol_loading_scene = None
        self._chess_retry_scope = None
        self._preview_retry_scope = None
        self._shop_retry_scope = None
        self._snapshot = {'status': 'disabled', 'meta': {'collectionState': 'disabled'}}
        self._scene_pending_since = None
        self._report_resume_key = None
        self._pending_resume = None
        self._report_saved_rounds = -1
        self._report_saved_at = 0.0
        self._watch = EmulatorWatch()
        self._guest_process = None
        self._protocol_enabled = False
        self.protocol = GarrisonProtocolCapture(self._protocol_context, opening=self._protocol_opening,
                                                retain=self._retain_protocol_capture,
                                                notify=self._protocol_report_updated, notify_status=notify_protocol_status)

    def snapshot(self):
        with self._lock:
            return self._snapshot

    def take_pending_snapshot(self) -> dict:
        """Acknowledge one queued notification and take the latest snapshot."""
        with self._lock:
            self._notification_pending = False
            return self._snapshot

    def operations_report(self):
        with self._lock:
            return dict(self._metrics) if self._metrics is not None else None

    def operations_metrics(self):
        with self._lock:
            return CaptureRate.for_display(self._metrics, perf_counter())

    def configure(self, target):
        """Set the selected ADB tuple, or None to stop all dedicated requests."""
        with ExitStack() as deferred, self._lock:
            if self._closed or target == self._target:
                return
            if report := self._snapshot.get('betaReport'):
                previous = self._snapshot
                session = previous.get('captureSessionId')
                if session and self._session == session:
                    updated = self._report.refresh_protocol(report, self.protocol.snapshot(session), previous.get('enemyPlan'))
                    previous = {**previous, 'betaReport': updated}
                self._save_report(previous, self._settlement_finished(previous), next(self._archive_revisions), deferred)
            self._target = target
            if self._memory is not None:
                self._memory.cancelled.set()
            self._guest_process = None
            self.protocol.configure(target, enabled=self._protocol_enabled)
            self._generation += 1
            self._identity = self._session = self._metrics = None
            self._operations = LocalOperations()
            self._frames = CombatFrames()
            self._forecast = EnemyForecast(self._enemy_name)
            self._report = BattleReportHistory()
            self._last_battle = None
            self._protocol_terminal = None
            self._protocol_stage_seed = None
            self._protocol_opening_until = 0.
            self._protocol_scope_until = 0.
            self._protocol_loading = False
            self._protocol_loading_scene = None
            self._chess_retry_scope = None
            self._preview_retry_scope = None
            self._shop_retry_scope = None
            self._scene_pending_since = None
            self._set(self._generation, 'locating' if target else 'disabled')
            self._wake.set()
            self._stop_process()
            if target and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._run, name='ak-garrison', daemon=True)
                self._thread.start()

    def enable_protocol(self, enabled: bool, tool: str | None = None) -> None:
        with self._lock:
            if self._closed:
                return
            self._protocol_enabled = enabled
            self.protocol.configure(self._target, enabled=enabled, tool=tool)

    def _protocol_context(self) -> tuple[GuestProcess | None, MatchScope | None]:
        with self._lock:
            current = self._snapshot
            process = self._guest_process
            if process is not None and self._identity is not None and self._identity[0] == process.birth:
                if (monotonic() < self._protocol_scope_until and current.get('status') == 'active'
                        and current.get('captureSessionId') == self._session):
                    seat = current.get('selfSeat')
                    rows = ()
                    if (current['round'] == 1 and current['modeId'].startswith('mode_single_')
                            and current.get('observedSeatCode') in (-1, seat)):
                        rows = opening_signature(current.get('enemyPreview') or ())
                    return process, MatchScope(self._session, current['modeId'], current['stageId'],
                                               current['round'], current['phase'], seat, rows, self._identity[1],
                                               self._protocol_stage_seed)
                if self._protocol_terminal is not None and monotonic() < self._protocol_terminal[0]:
                    return process, self._protocol_terminal[1]
            return process, None

    def _protocol_opening(self) -> int | None:
        with self._lock:
            if self._guest_process is not None and monotonic() < self._protocol_opening_until:
                return self._protocol_loading_scene
            return None

    def _retain_protocol_capture(self, process: GuestProcess, session: str) -> bool:
        with self._lock:
            return (self._guest_process == process and self._identity is not None and self._identity[0] == process.birth
                    and self._session == session
                    and self._snapshot.get('status') == 'old' and self._snapshot.get('captureSessionId') == session
                    and monotonic() < self._protocol_scope_until + _PROTOCOL_TRANSIENT_SECONDS)

    def _mark_protocol_loading(self, generation: int, discovery: BindingDiscovery) -> None:
        loading = discovery.opening_loading
        scene = getattr(getattr(discovery, 'opening', None), 'scene_address', None) if loading else None
        with self._lock:
            if self._cancelled(generation):
                return
            if scene is not None and (not self._protocol_loading or scene != self._protocol_loading_scene):
                self._protocol_opening_until = monotonic() + OPENING_WAIT_SECONDS
                self._protocol_loading_scene = scene
            self._protocol_loading = loading

    def _protocol_report_updated(self, session: str, protocol: dict) -> None:
        with ExitStack() as deferred, self._lock:
            if self._closed or session != self._session or session != protocol.get('session'):
                return
            live = self._snapshot.get('captureSessionId') == session
            previous = self._snapshot if live else self._last_battle
            if not previous or previous.get('captureSessionId') != session or not previous.get('betaReport'):
                return
            old_report = previous['betaReport']
            # A protocol drain can follow the final usable memory sample.
            stream_stopped = protocol.get('capture', {}).get('protocol_status') in (
                'waiting_game', 'waiting_match', 'disabled', 'worker_failed')
            ongoing_boss = (previous.get('round') if live and previous.get('status') == 'active'
                            and previous.get('phase') in (6, 104) and not stream_stopped else None)
            if not self._has_new_boss_result(old_report['rounds'], protocol.get('rounds', {}), ongoing_boss):
                if live or not self._protocol_terminal:
                    return
                remaining = self._protocol_terminal[0] - monotonic()
                if remaining <= 0 and (remaining < -_TERMINAL_DIAGNOSTICS_SECONDS
                                       or not protocol.get('capture', {}).get('capture_last_close')):
                    return
            report = self._report.refresh_protocol(old_report, protocol, previous.get('enemyPlan'))
            if report == old_report:
                return
            latest = {**previous, 'betaReport': report}
            if live:
                self._snapshot = latest
                finished = self._settlement_finished(latest)
            else:
                self._last_battle = latest
                finished = latest['finished']
                if self._snapshot.get('lastBattle') is previous:
                    self._snapshot = {**self._snapshot, 'lastBattle': latest}
            self._save_report(latest, finished, next(self._archive_revisions), deferred)
            notify = self._queue_notification()
        self._deliver_notification(notify)

    @staticmethod
    def _has_new_boss_result(previous: dict, incoming: dict, ongoing: int | None) -> bool:
        """Checkpoint late hits and changed official results even without another memory frame."""
        for number, source in incoming.items():
            row = previous.get(number, {})
            if number != ongoing and len(source.get('boss_uplink_rows', ())) > len(row.get('boss_uplink_rows', ())):
                return True
            totals = row.get('boss_settlement')
            if totals and row.get('boss_settlement_source') != 'protocol_scene':
                continue
            if 'protocol_boss_settlement' in source and source['protocol_boss_settlement'] != totals:
                return True
        return False

    def close(self):
        self.configure(None)
        protocol_closed = self.protocol.close()
        with self._lock:
            self._closed = True
            self._wake.set()
            stopped = self._thread is None or not self._thread.is_alive()
        if self._archive_writer:
            self._archive_writer.flush()
        return protocol_closed and stopped

    def _stop_process(self):
        if self._process is not None and self._process.poll() is None:
            try:
                self._process.terminate()
            except OSError:
                if self._process.poll() is None:
                    _LOG.warning('卫戍引擎退出请求失败', exc_info=True,
                                 extra={'evt': 'garrison.stop', 'code': 'ENGINE.IPC_FAILED'})

    def _cancelled(self, generation):
        with self._lock:
            return self._closed or generation != self._generation

    def _delay(self, seconds, generation):
        return not self._cancelled(generation) and not self._wake.wait(seconds)

    @staticmethod
    def _settlement_finished(value: dict) -> bool:
        settlement = (value.get('betaReport') or {}).get('settlement') or {}
        return settlement.get('round') == value.get('round') and settlement.get('terminal') is True

    def _save_report(self, value: dict, finished: bool, revision: int, deferred) -> None:
        report = value.get('betaReport')
        if self._archive_writer and report:
            self._archive_writer.submit(report, finished, revision, after_unlock=deferred.callback)

    def _prepare_report_resume(self, generation, session, stage_id, seed, self_seat=None) -> None:
        """Resolve a new match once. Cold archive reads must not hold the publisher lock."""
        key = (session, stage_id, seed)
        seat_known = type(self_seat) is int and self_seat in (1, 2, 3, 4)
        with self._lock:
            if self._cancelled(generation) or session != self._session:
                return
            if (self._report_resume_key and self._report_resume_key[:2] == (session, stage_id)
                    and type(seed) is not int and self._pending_resume is not None):
                return
            lookup = key != self._report_resume_key
            stored = None if lookup else self._pending_resume
            if not lookup and (stored is None or not seat_known):
                return
            if stored and seat_known and (stored.get('capture') or {}).get('self') != self_seat:
                lookup = True
        if lookup and self.report_store is not None and stage_id and type(seed) is int:
            try:
                scope = {'seat': self_seat} if seat_known else {}
                stored = self._archive_writer.latest_match(stage_id, seed, **scope)
                if stored is None:
                    stored = self.report_store.find_resumable(stage_id, seed, **scope)
                elif stored['archive']['finished'] and seat_known:
                    stored = None
            except (OSError, ValueError):
                _LOG.warning('卫戍历史战报续接失败', exc_info=True,
                             extra={'evt': 'garrison.archive.resume', 'code': 'STORAGE.READ_FAILED'})
                stored = None
        with self._lock:
            if self._cancelled(generation) or session != self._session:
                return
            self._report_resume_key = key
            self._report_saved_rounds = -1
            self._pending_resume = None
            archived_seat = (stored.get('capture') or {}).get('self') if stored else None
            if stored and not seat_known:
                # The same co-op match shares its seed across all four devices.
                self._pending_resume = stored
                return
            if archived_seat is not None and (type(archived_seat) is not int or archived_seat != self_seat):
                stored = None
            if stored and (stored.get('archive') or {}).get('finished'):
                stored = None
            self._report.set_resume(stored)
            self._operations.resume(session, stored, stage_id, seed)
            if self.report_store is not None:
                self.report_store.shop_history.resume(session, stored, stage_id, seed, seat=self_seat)

    def _checkpoint_report(self, value: dict, deferred) -> None:
        """回合数变化或每 15 秒落盘一次，保证重启后还能续上已采集回合。"""
        if self.report_store is None or self._pending_resume is not None:
            return
        report = value.get('betaReport') or {}
        rounds = len(report.get('rounds') or {})
        if not rounds:
            return
        now = monotonic()
        if rounds == self._report_saved_rounds and now - self._report_saved_at < 15.0:
            return
        self._report_saved_rounds = rounds
        self._report_saved_at = now
        self._save_report(value, False, next(self._archive_revisions), deferred)

    def _set(self, generation, status, *, reason=None, code=None, value=None,
             session=None, metric_round=None, meta_extra=None):
        archive = None
        if value is not None:
            self._prepare_report_resume(generation, session, value.get('stageId'), value.get('stageSeed'),
                                        value.get('selfSeat'))
        with ExitStack() as deferred, self._lock:
            if self._cancelled(generation):
                return
            previous = self._snapshot
            if value is None:
                self._operations.interrupt(transient=(
                    status == 'unavailable' and reason == 'scene_pending' and code == 'CAPTURE.SCENE_PENDING'
                    and previous.get('captureSessionId') == self._operations.session
                ))
            if value is None and self.report_store is not None:
                self.report_store.shop_history.interrupt()
            if metric_round is None:
                self._capture_rate.interrupt(self.record_operations)
                self._metrics = None
            else:
                self._metrics = self._capture_rate.observe_round(**metric_round, on_report=self.record_operations)
            if value is not None:
                seed = value.pop('stageSeed', None)
                self._protocol_stage_seed = seed if type(seed) is int else None
                protocol = self.protocol.snapshot(session)
                inventory = local_preparation_inventory(session, value, protocol.get('preparationInventory'))
                if inventory is not None:
                    value['preparationInventory'] = {
                        key: entry for key, entry in inventory.items() if key not in ('pieces', 'offers', 'purchaseResult')
                    }
                if self.report_store is not None:
                    self.report_store.shop_history.observe(session, value)
                value['records'] = self._operations.observe(
                    session, value, protocol.get('inventoryChanges', ()), inventory)
                value['recordsVersion'] = self._operations.version
                value['enemyPlan'] = self._forecast.observe(session, value, protocol.get('opening'))
                value['betaReport'] = self._report.observe(
                    session, value, protocol=protocol, seed=self._protocol_stage_seed)
                self._checkpoint_report(value, deferred)
                for player in value.get('players') or ():
                    player.pop('gameFinished', None)
            if value is not None and reason != 'scene_finished':
                self._protocol_scope_until = monotonic() + _PROTOCOL_SCOPE_SECONDS
                current = {**value, 'status': 'active', 'captureSessionId': session,
                           'phaseLabel': _PHASES.get(value['phase'], f"阶段 {value['phase']}")}
                state = 'current'
                observed = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
                current['fieldStates'] = {
                    key: {'collectionState': 'current' if current.get(key) is not None else 'unavailable',
                          'sourceFrame': (current.get(key) or {}).get('sourceFrame')
                          if key in ('battleClock', 'battleEnemies', 'chessState') else None}
                    for key in _DOMAINS}
                self._hold_branches(current, previous, observed)
            elif status == 'unavailable' and previous['status'] in {'active', 'old'}:
                current = {k: v for k, v in previous.items() if k not in ('meta', 'preparationInventory')}
                current['status'] = 'old'
                current['fieldStates'] = {
                    key: {**record, 'collectionState': 'last_known'}
                    if current.get(key) is not None else record
                    for key, record in current.get('fieldStates', {}).items()
                }
                state = 'last_known'
                observed = previous['meta']['observedAt']
            else:
                current = {'status': status}
                if reason in ('scene_finished', 'scene_unbound'):
                    final = previous
                    if value is not None:
                        base = previous if previous.get('captureSessionId') == session else {}
                        final = {**base, **{key: item for key, item in value.items() if item is not None},
                                 'captureSessionId': session}
                        report = final.get('betaReport')
                        if report:
                            final['round'] = report['capture']['round']
                    if final.get('captureSessionId') and (
                            reason == 'scene_finished' or final.get('betaReport')):
                        finished = reason == 'scene_finished' or self._settlement_finished(final)
                        if finished and final.get('phase') in (7, 8) and self._protocol_terminal is None:
                            self._protocol_terminal = (
                                monotonic() + _TERMINAL_PROTOCOL_SECONDS,
                                MatchScope(final['captureSessionId'], final['modeId'], final['stageId'],
                                           final['round'], final['phase'], final.get('selfSeat')))
                        self._last_battle = {key: final.get(key) for key in _LAST_BATTLE_KEYS}
                        if report := self._last_battle.get('betaReport'):
                            self._last_battle['betaReport'] = self._report.refresh_protocol(
                                report, self.protocol.snapshot(final['captureSessionId']), final.get('enemyPlan'))
                        self._last_battle['finished'] = finished
                        archive = self._last_battle, finished, next(self._archive_revisions)
                if status == 'waiting' and self._last_battle is not None:
                    current['lastBattle'] = self._last_battle
                state = 'disabled' if status == 'disabled' else 'unavailable'
                observed = None
            next_snapshot = {**current, 'meta': capture_meta(state, reason, code, observed, meta_extra)}
            if archive is not None:
                self._save_report(*archive, deferred)
            if self._same_evidence(previous, next_snapshot):
                return
            self._snapshot = next_snapshot
            transition = transition_of(previous, next_snapshot)
            notify = self._queue_notification()
        if transition is not None:
            # 一条记录说明"从哪个状态因为哪个码变成什么状态"，文件 IO 在锁外。
            _LOG.info('卫戍状态迁移 %s(%s) -> %s(%s)', *transition,
                      extra={'evt': 'garrison.transition', 'code': transition[3]})
        self._deliver_notification(notify)

    def _queue_notification(self):
        """Coalesce notifications while the caller holds the snapshot lock."""
        if self._notification_pending or self._notify is None:
            return None
        self._notification_pending = True
        return self._notify

    def _deliver_notification(self, notify):
        if notify is not None:
            try:
                notify()
            except Exception:
                with self._lock:
                    self._notification_pending = False
                _LOG.exception('卫戍采集状态通知失败',
                               extra={'evt': 'garrison.notify', 'code': 'UI.CALLBACK_FAILED'})

    @staticmethod
    def _same_evidence(before, after):
        def without_time(value):
            meta = {k: v for k, v in value.get('meta', {}).items() if k != 'observedAt'}
            states = {key: ({k: v for k, v in state.items() if k != 'observedAt'}
                            if state.get('collectionState') == 'current' else state)
                      for key, state in value.get('fieldStates', {}).items()}
            return {**value, 'meta': meta, 'fieldStates': states}
        return without_time(before) == without_time(after)

    @staticmethod
    def _hold_branches(current, previous, observed):
        same_scope = all(current.get(key) == previous.get(key)
                         for key in ('captureSessionId', 'round', 'phase', 'selfSeat', 'observedSeatCode'))
        same_clock = current.get('_clockEpoch') == previous.get('_clockEpoch')
        for key, state in current['fieldStates'].items():
            if state['collectionState'] == 'current':
                state['observedAt'] = observed
            elif (same_scope and previous.get(key) is not None
                  and (same_clock or key not in ('battleClock', 'battleEnemies', 'chessState',
                                                 'map', 'lineup', 'preparationLineup'))):
                record = previous.get('fieldStates', {}).get(key, {})
                current[key] = previous[key]
                state.update(collectionState='last_known', observedAt=record.get('observedAt'),
                             sourceFrame=record.get('sourceFrame'))

    def _run(self):
        try:
            while True:
                with self._lock:
                    if self._closed or self._target is None:
                        self._thread = None
                        return
                    generation = self._generation
                try:
                    self._run_loop(generation)
                except Exception as exc:
                    with self._lock:
                        if self._cancelled(generation):
                            continue
                        self._thread = None
                    _LOG.error('卫戍采集线程异常退出：%s', type(exc).__name__, exc_info=True,
                               extra={'evt': 'garrison.worker', 'code': 'ENGINE.WORKER_CRASH_LOOP'})
                    try:
                        self._set(generation, 'unavailable', reason='read_failed', code='ENGINE.WORKER_CRASH_LOOP',
                                  meta_extra={'crash': type(exc).__name__})
                    except Exception:
                        _LOG.warning('卫戍采集线程退出后写状态失败', exc_info=True,
                                     extra={'evt': 'garrison.notify', 'code': 'UI.CALLBACK_FAILED'})
                    return
        finally:
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None

    def _run_loop(self, generation):
        failure_streak = 0
        while True:
            with self._lock:
                if self._cancelled(generation):
                    return
                target = self._target
                self._wake.clear()
            delay = _REDISCOVERY_INTERVAL
            # 监听窗口内先看 Timeline 认识的默认模拟器地址；发现即自动接手。
            discovered = self._probe_emulator(target) if self._watch.active else None
            effective = (target[0], discovered) if discovered else target
            if discovered and discovered != target[1]:
                _LOG.info('卫戍自动接入默认模拟器地址 %s', discovered,
                          extra={'evt': 'garrison.device'})
            try:
                if not self._executable.is_file():
                    self._set(generation, 'waiting', reason='engine_missing')
                elif self._watch.active and discovered is None:
                    # 只做轻量探测：完整采集会试 7 个端口（约 20 秒），
                    # 会把倒计时和自动接入拖慢。
                    status = self._watch.status()
                    self._set(generation, 'waiting', reason='device_not_running',
                              code='ADB.EMULATOR_NOT_RUNNING',
                              meta_extra={'listening': True,
                                          'listenSecondsLeft': status.seconds_left,
                                          'defaultSerials': True})
                    delay = self._watch.poll_delay()
                elif self._capture(generation, effective):
                    failure_streak = 0
                    self._watch.observe_success()
                    continue
            except TimelineError as exc:
                if self._cancelled(generation):
                    continue
                failure_streak += 1
                outcome = outcome_for(exc, failure_streak)
                self._report_failure(exc, outcome.code, generation)
                self._set(generation, outcome.state, reason=outcome.reason, code=outcome.code)
                delay = outcome.delay
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                if self._cancelled(generation):
                    continue
                failure_streak += 1
                watch = self._watch.observe_failure(str(exc))
                if watch.listening:
                    # 先开 Timeline 再开模拟器属预期等待：不报失败，保持监听。
                    self._report_failure(exc, 'ADB.EMULATOR_NOT_RUNNING', generation, waiting=True)
                    self._set(generation, 'waiting', reason='device_not_running',
                              code='ADB.EMULATOR_NOT_RUNNING',
                              meta_extra={'listening': True,
                                          'listenSecondsLeft': watch.seconds_left})
                    delay = self._watch.poll_delay()
                else:
                    outcome = outcome_for(exc, failure_streak)
                    self._report_failure(exc, outcome.code, generation)
                    self._set(generation, outcome.state, reason=outcome.reason,
                              code=outcome.code,
                              meta_extra=({'listening': False,
                                           'manualSelectionRequired': True}
                                          if watch.expired else None))
                    delay = outcome.delay
            else:
                # 本轮没有抛异常（等待设备/未开局/已结算）：一次成功迭代不该继续
                # 累积"连续崩溃"计数，否则跨很久的偶发失败会被误判成崩溃循环。
                failure_streak = 0
            self._delay(delay, generation)

    def _probe_emulator(self, target) -> str | None:
        """监听窗口内的轻量探测：扫默认模拟器地址，返回在线序列号。

        不读内存、不重启 adbd；发现非配置地址时由调用方直接采用，实现
        "先开 Timeline 再开模拟器"的自动接入。
        """
        from tools.enemy_health.memcore import probe_default_emulators
        adb_path, adb_serial = target
        return probe_default_emulators(adb_path, preferred=adb_serial, timeout=0.4)

    def _report_failure(self, exc: BaseException, code: str, generation, *, waiting: bool = False) -> None:
        """限频记录失败；首个堆栈保留在结构化日志里，供诊断包直接定位。"""
        if self._cancelled(generation):
            return
        spec = spec_for(code)
        level = logging.INFO if waiting else logging.getLevelName(spec.severity.upper())
        _LOG.log(level, '卫戍采集状态：%s', spec.label,
                 exc_info=exc if level >= logging.WARNING else None,
                 extra={'evt': 'garrison.wait' if waiting else 'garrison.capture', 'code': code})

    def _capture(self, generation, target):
        adb_path, adb_serial = target
        if not adb_path or not adb_serial:
            self._set(generation, 'waiting', reason='device_not_selected')
            return False
        memory = GarrisonMemory(adb_path=adb_path, adb_serial=adb_serial)
        try:
            with self._lock:
                if self._cancelled(generation):
                    return False
                self._memory = memory
            memory.connect()
            if not memory.process_instance:
                raise ValueError('卫戍引擎无法确认游戏进程实例')
            with self._lock:
                if self._cancelled(generation):
                    return False
                process = GuestProcess(memory.pid, memory.process_instance)
                if process != self._guest_process:
                    self._protocol_opening_until = self._protocol_scope_until = 0.
                    self._protocol_loading = False
                    self._protocol_loading_scene = None
                self._guest_process = process
            discovery = BindingDiscovery(memory, lambda: self._cancelled(generation))
            layout = discovery.locate()
            self._mark_protocol_loading(generation, discovery)
            if layout is None:
                self._set(generation, 'waiting', reason='scene_unbound')
                if discovery.opening is None:
                    return False
                # Keep this process-scoped, independent channel warm between
                # cold discoveries so brief loading screens remain observable.
                layout = self._wait_opening(generation, discovery)
                if layout is None:
                    return True
            last_recovery_observation = object()
            while not self._cancelled(generation):
                channel = memory.channel()
                credentials = channel.rust_credentials()
                channel.close()
                if not self._read_samples(generation, credentials, layout, memory.process_instance):
                    return False
                # A transient scene change often leaves the process and its opening
                # service intact. Revalidate the live scene before a full rediscovery.
                # If the replacement never yields a fresh sample, fall back once.
                observed = self.snapshot().get('meta', {}).get('observedAt')
                if self._cancelled(generation):
                    return True
                if (discovery.opening is None or observed == last_recovery_observation
                        or not self._same_opening_process(memory)):
                    break
                last_recovery_observation = observed
                memory.channel()  # Restore the discovery reader after handing its connection to Rust.
                started = monotonic()
                try:
                    layout, _ = discovery.locate_opening()
                except ValueError:
                    _LOG.info('卫戍场景重新校验失败，转入完整定位', exc_info=True,
                              extra={'evt': 'garrison.rebind', 'code': 'CAPTURE.SCENE_PENDING'})
                    break
                self._mark_protocol_loading(generation, discovery)
                if layout is None or not self._same_opening_process(memory):
                    break
                _LOG.info('卫戍场景重新校验通过，用时 %.3f 秒', monotonic() - started,
                          extra={'evt': 'garrison.rebind'})
            # A brief rejection gets an immediate full discovery. With continuous
            # rejected samples, use the existing interruptible rediscovery backoff.
            pending = self._scene_pending_since
            return pending is None or monotonic() - pending < _SCENE_PENDING_ESCALATE_SECONDS
        finally:
            try:
                memory.close()
            except (OSError, RuntimeError, subprocess.SubprocessError):
                _LOG.warning('释放卫戍专用连接失败', exc_info=True,
                             extra={'evt': 'garrison.close', 'code': 'ENGINE.IPC_FAILED'})
            finally:
                with self._lock:
                    if self._memory is memory:
                        self._memory = None

    def _wait_opening(self, generation: int, discovery: BindingDiscovery) -> tuple | None:
        deadline = monotonic() + _REDISCOVERY_INTERVAL
        interval = _OPENING_ACTIVE_POLL if discovery.opening_loading else _OPENING_IDLE_POLL
        while (remaining := deadline - monotonic()) > 0:
            if not self._delay(min(interval, remaining), generation) or monotonic() >= deadline:
                break
            layout, _ = discovery.locate_opening()
            self._mark_protocol_loading(generation, discovery)
            if layout is not None:
                return layout if self._same_opening_process(discovery.memory) else None
            interval = _OPENING_ACTIVE_POLL if discovery.opening_loading else _OPENING_IDLE_POLL
        if (discovery.opening_loading and not self._cancelled(generation)
                and self._same_opening_process(discovery.memory)):
            return discovery.locate(force_cold=True)
        return None

    @staticmethod
    def _same_opening_process(memory: GarrisonMemory) -> bool:
        try:
            pid = int(memory.pid)
            current = memory.shell(f'cat /proc/sys/kernel/random/boot_id /proc/{pid}/stat', timeout=2)
            boot, stat = current.strip().split('\n', 1)
            birth = int(stat.rsplit(')', 1)[1].split()[19])
            return stat.split(' ', 1)[0] == str(pid) and (boot.strip(), birth) == memory.process_instance
        except (OSError, RuntimeError, ValueError, IndexError):
            return False

    def _read_samples(self, generation, credentials, layout, process_instance):
        port, key = credentials
        root, classes, controller = layout
        with self._lock:
            if self._cancelled(generation):
                return False
            process = subprocess.Popen(
                [str(self._executable)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, encoding='ascii', errors='replace',
                creationflags=GarrisonMemory._NO_WINDOW)
            self._process = process
        # Drain concurrently so enough stderr cannot prevent the child from
        # closing stdout. Only a bounded, process-local tail is retained.
        tail = deque(maxlen=8)
        def drain_errors():
            with process.stderr as errors:
                try:
                    for part in iter(lambda: errors.read(256), ''):
                        tail.append(part)
                except OSError:
                    _LOG.warning('读取卫戍引擎诊断输出失败', exc_info=True,
                                 extra={'evt': 'garrison.stderr', 'code': 'ENGINE.IPC_FAILED'})
        reader = threading.Thread(target=drain_errors, name='garrison-stderr', daemon=True)
        reader.start()
        try:
            header = [f'{port} {key}', str(root), ' '.join(map(str, controller)),
                      *(' '.join(map(str, row)) for row in classes)]
            process.stdin.write('\n'.join(header) + '\n')
            return self._poll_process(generation, process, process_instance, bool(classes[1]))
        except (BrokenPipeError, EOFError) as error:
            if self._cancelled(generation):
                return True
            reader.join(timeout=1)
            detail = ''.join(tuple(tail)).replace(key, '[redacted]') if key else ''.join(tuple(tail))
            detail = ' '.join(detail.split())[-512:]
            message = f'卫戍引擎 IPC 已关闭（exit={process.poll()}）'
            raise EngineError('ENGINE.IPC_FAILED', message + (f'：{detail}' if detail else '')) from error
        finally:
            with self._lock:
                self._stop_process()
                self._process = None
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass  # The child already closed its input.
            finally:
                process.stdout.close()
                process.wait(timeout=3)
                reader.join(timeout=1)

    def _poll_process(self, generation, process, process_instance, enemy_bound):
        rejected = 0
        incomplete_since = missing_preview_since = missing_chess_since = None
        chess_scope = preview_scope = shop_scope = None
        refreshes = self._refresh_counts
        refreshes.break_observation()
        # A relaunched sampler begins a separate observation segment, including when
        # it binds to the same live process and its frame watermark can be retained.
        connection = object()
        while not self._cancelled(generation):
            started = perf_counter()
            process.stdin.write('sample\n')
            process.stdin.flush()
            raw = process.stdout.readline(2 * 1024 * 1024)
            if not raw:
                raise EOFError('卫戍引擎已关闭输出')
            try:
                value = json.loads(raw)
            except (ValueError, RecursionError) as error:
                raise ContractError('CONTRACT.SCHEMA_INVALID', '卫戍引擎输出了无效 JSON') from error
            if not isinstance(value, dict):
                raise ContractError('CONTRACT.SCHEMA_INVALID', '卫戍引擎样本必须为对象')
            if 'error' in value:
                if not isinstance(value['error'], str) or not value['error']:
                    raise ContractError('CONTRACT.SCHEMA_INVALID', '卫戍引擎错误样本原因无效')
            elif (type(value.get('identity')) not in (int, str)
                  or any(not isinstance(value.get(field), str) for field in ('sceneId', 'stageId', 'modeId'))
                  or any(type(value.get(field)) is not int for field in ('phase', 'round'))):
                raise ContractError('CONTRACT.SCHEMA_INVALID', '卫戍引擎样本身份或回合字段无效')
            if value.get('error'):
                refreshes.break_observation()
                if self._scene_pending_since is None:
                    self._scene_pending_since = monotonic()
                persistent = monotonic() - self._scene_pending_since >= _SCENE_PENDING_ESCALATE_SECONDS
                reason, code = classify_sample_error(value['error'], persistent)
                level = logging.INFO if reason == 'scene_pending' else logging.WARNING
                detail = value.get('detail') if isinstance(value.get('detail'), str) else None
                _LOG.log(level, '卫戍引擎拒绝本次样本：%s', (detail or str(value['error']))[:200],
                         extra={'evt': 'garrison.sample', 'code': code})
                self._set(generation, 'unavailable', reason=reason, code=code)
                rejected += 1
                if rejected >= 4:
                    return True
                if not self._delay(_RETRY_DELAY, generation):
                    break
                continue
            else:
                rejected = 0
                self._scene_pending_since = None
                key = (process_instance, value.pop('identity'), value.pop('sceneId'))
                replaced = None
                with ExitStack() as deferred, self._lock:
                    if self._cancelled(generation):
                        return True
                    if key != self._identity:
                        if self._session and self._snapshot.get('captureSessionId') == self._session:
                            archived = self._snapshot
                            if report := archived.get('betaReport'):
                                archived = {**archived, 'betaReport': self._report.refresh_protocol(
                                    report, self.protocol.snapshot(self._session), archived.get('enemyPlan'))}
                            replaced = archived, self._settlement_finished(archived), next(self._archive_revisions)
                        self._session, self._identity = uuid4().hex, key
                        self._last_battle = None
                        self._protocol_terminal = None
                    session = self._session
                    self._frames.update(session, value)
                    _apply_formation(value)
                    # CombatFrames scopes display caches by phase. The same seat's
                    # guarded battle clock can continue across pause/resume.
                    scope = (session, value['round'], value.get('observedSeatCode'))
                    if replaced is not None:
                        self._save_report(*replaced, deferred)
                metric_round = None
                phase = value['phase']
                if enemy_bound and phase in COMBAT_PHASES:
                    enemies = value.get('battleEnemies')
                    metric_round = dict(
                        identity=scope, policy=(connection, phase), mode='combat',
                        clock_epoch=value['_clockEpoch'], clock_frame=source_frame(value.get('battleClock')),
                        started=started, finished=perf_counter(), frame=source_frame(enemies),
                        consistent=enemies is not None, usable=enemies is not None, paused=None)
                elif phase not in COMBAT_PHASES:
                    phase_mode = ('preparation' if phase in PREPARATION_PHASES else
                                  {0: 'waiting', 1: 'waiting', 7: 'settlement', 8: 'finished',
                                   9: 'paused', 100: 'waiting'}.get(phase, 'unknown'))
                    metric_round = dict(
                        identity=scope, policy=(connection, phase), mode=phase_mode, frame_expected=False,
                        started=started, finished=perf_counter(), frame=None,
                        consistent=False, usable=False, paused=None)
                if value['phase'] == 8:
                    self._decorate(value)
                    self._set(generation, 'waiting', reason='scene_finished', value=value, session=session,
                              metric_round=metric_round)
                    return False
                retry_optional = False
                if value['phase'] in PREPARATION_PHASES and value.get('previewUnits') is None:
                    current_scope = session, value['round'], value['phase'], value.get('observedSeatCode')
                    now = monotonic()
                    if missing_preview_since is None or current_scope != preview_scope:
                        missing_preview_since, preview_scope = now, current_scope
                    elif (now - missing_preview_since >= _REDISCOVERY_INTERVAL
                          and self._preview_retry_scope != current_scope):
                        self._preview_retry_scope = current_scope
                        retry_optional = True
                else:
                    missing_preview_since = None
                seat = value.get('selfSeat')
                observed_seat = value.get('observedSeatCode')
                lineup_missing = (value['phase'] in PREPARATION_PHASES and seat is not None
                                  and seat == observed_seat and value.get('lineup') is None)
                if value['phase'] in PREPARATION_PHASES | COMBAT_PHASES and (
                        value.get('chessState') is None or lineup_missing):
                    current_scope = session, value['round'], value['phase'], observed_seat
                    now = monotonic()
                    if missing_chess_since is None or current_scope != chess_scope:
                        missing_chess_since, chess_scope = now, current_scope
                    elif (now - missing_chess_since >= _REDISCOVERY_INTERVAL
                          and self._chess_retry_scope != current_scope):
                        self._chess_retry_scope = current_scope
                        retry_optional = True
                else:
                    missing_chess_since = None
                self._decorate(value)
                refreshes.observe(session, value)
                self._set(generation, 'active', value=value, session=session, metric_round=metric_round)
                if retry_optional:
                    return True
                if not enemy_bound and value['phase'] in COMBAT_PHASES:
                    self._delay(2, generation)
                    return True
                if value['phase'] in (3, 102) and value.get('shop') is None:
                    current_scope = session, value['round'], value['phase'], value.get('observedSeatCode')
                    now = monotonic()
                    if incomplete_since is None or current_scope != shop_scope:
                        incomplete_since, shop_scope = now, current_scope
                    elif (now - incomplete_since >= _REDISCOVERY_INTERVAL
                          and self._shop_retry_scope != current_scope):
                        self._shop_retry_scope = current_scope
                        return True
                else:
                    incomplete_since = None
                if (value['phase'] in COMBAT_PHASES and value.get('battleEnemies') is None
                        and not self._delay(_RETRY_DELAY, generation)):
                    break
        return True

    def _enemy_name(self, enemy_id: str) -> str | None:
        if self._names is None:
            self._names = load_enemy_db()
        return self._names.get(enemy_id, {}).get('name')

    def _decorate(self, value):
        catalog = load_garrison_catalog()
        decorate_shop(value, catalog)
        detail = value.pop('previewUnits', None)
        if detail:
            value['enemyPreview'] = attach_preview_details(value.get('enemyPreview'), detail)
        enemy_rows = (value.get('enemyPreview') or []) + (value.get('battleEnemies') or {}).get('items', [])
        enemy_rows += (value.get('enemyForecast') or {}).get('items', [])
        for row in enemy_rows:
            row['name'] = self._enemy_name(row['enemyId'])
        if value.get('players'):
            for player in value['players']:
                code = player.get('gameStateCode')
                player['ready'] = code == 3 if code in (2, 3) else None
                player['connection'] = _CONNECTION.get(player.get('connectionCode'))
                if value['stageId'].startswith(catalog.get('activity', '') + '_'):
                    player['strategyName'] = catalog.get('strategyNames', {}).get(player.get('bandId'))
