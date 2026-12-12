"""Own the PC connection and isolate clock, roster and world reads."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
import logging
import os
from secrets import token_bytes
import sys
from threading import Lock
from time import perf_counter

import psutil

from .. import storage_paths
from ..errors import BY_CODE, CaptureError, code_for_reason
from core.pc.pc_battle import (PC_IMAGE, InconsistentPcFrame, NoPcBattle, PcBattleReader,
                             PcBattleSample, UnsupportedPcLayout)
from core.pc.pc_memory import WindowsProcessMemory, query_process_image
from core.pc.pc_domains import ENEMY_LIVE_SCOPES
from core.pc.pc_pathing import PATH_FIELDS

from .host_access import close_handle
from .pc_authorization import PcAuthorizationDisconnected, PcReadAuthorization

PcGarrisonOwner = tuple[int, tuple[int, float, int]]

PC_CLOCK_PERIOD = 1 / 120
PC_ENEMY_FAST_PERIOD = 1 / 240
_WORLD_PERIOD = 1 / 12
_PREVIEW_PERIOD = .33
_ROGUELIKE_PERIOD = .25
_ROGUELIKE_TIMEOUT = 2.
_DOMAIN_PERIOD = {'waves': 1 / 12, 'rng': 1 / 30, 'spawn': 1 / 8}


def _make_garrison_reader(battle_reader):
    from core.pc.pc_garrison import PcGarrisonReader
    return PcGarrisonReader.from_battle(battle_reader)


def _make_garrison_scene_worker(battle_reader):
    from .garrison_scene_worker import SceneWorker
    _make_garrison_reader(battle_reader)  # Verify the scene profile before launching a worker.
    return SceneWorker(battle_reader)


def _roguelike_settings_key() -> bytes | None:
    path = storage_paths.data_root() / 'config' / 'roguelike-key'
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open('xb') as stream:
                stream.write(token_bytes(32))
        except FileExistsError:
            pass
        with path.open('rb') as stream:
            key = stream.read(33)
        if len(key) != 32:
            raise ValueError('invalid roguelike settings key')
        return key
    except (OSError, ValueError):
        logging.getLogger(__name__).warning('肉鸽条件标识密钥不可用，本次可按当前连接保存', exc_info=True)
        return None


@dataclass(frozen=True, slots=True)
class PcCaptureResult:
    state: str
    message: str
    sample: PcBattleSample | None = None
    process: tuple[int, float, int] | None = None
    domains: dict | None = None
    roguelike: tuple[dict, str] | None = None
    exploration_generation: int = 0

    @property
    def reason(self):
        return '' if self.sample is not None else 'pc_' + self.state


@dataclass
class _ReadLane:
    name: str
    scopes: tuple[str, ...]
    period: float
    executor: ThreadPoolExecutor = field(init=False)
    work_lock: Lock = field(default_factory=Lock)
    work: tuple | None = None
    reader: object | None = None
    memory: object | None = None
    generation: int = 0
    topics: set = field(default_factory=set)
    due: float = 0.

    def __post_init__(self):
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='pc-' + self.name)

    def reset(self, now=0.):
        self.topics.clear()
        self.reader = None
        self.due = now
        with self.work_lock:
            work = self.work
            job = work[1] if work is not None and work[0] == self.generation else None
            self.generation += 1
        if job is not None:
            job.add_done_callback(self._discard_retired)

    def _discard_retired(self, job):
        with self.work_lock:
            work = self.work
            if work is not None and work[1] is job and work[0] != self.generation:
                self.work = None


class PcCapture:
    def __init__(self):
        self._access = PcReadAuthorization()
        self._lock = Lock()
        self._revision = 0
        self._active = False
        self._status = {'state': 'idle', 'message': ''}
        self._connection_status = self._initial_status(False)
        self._redetect_requested = self._redetect_completed = 0
        # Only the memory worker accesses the connection and retry variables.
        self._seen_revision = None
        self._seen_general_epoch = 0
        self._garrison_check_at = 0.
        self._prompted = False
        self._retry_at = 0.
        self._connection = ExitStack()
        self._reader = None
        self._next_roguelike = 0.
        self._roguelike_reader = None
        self._roguelike_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='pc-roguelike')
        self._roguelike_work = None
        self._exploration_enabled = True
        self._exploration_generation = 0
        self._exploration_interrupted = False
        self._process = None
        self._binding_generation = 0
        self._detail_schedule = {}
        self._clock_binding = None
        self._garrison_enabled = False
        self._garrison_lane = ExitStack()
        self._garrison_open_failed = False
        self._garrison_requested = False
        self._garrison_binding = self._garrison_reader = None
        self._garrison_enemy_reader = self._garrison_clock_reader = None
        self._garrison_authorized_owner = None
        self._enemy_fast_binding = None
        self._enemy_fields_bindings = {}
        self._enemy_fields_last = {}
        self._enemy_fast_frame = None
        self._schedule_key = None
        self._schedule_frame = None
        self._roster_frame = None
        self._next_scope = {}
        self._world = _ReadLane('world', ('world', 'map'), _WORLD_PERIOD)
        self._preview = _ReadLane('preview', ('enemy_preview',), _PREVIEW_PERIOD)
        self._background_lanes = (self._world, self._preview)
        self._closed = False
        self._metrics = {}
        self._profile_at = 0.
        self._profile = {}
        self._enemy_trace_key = None
        self._enemy_trace = {}
        self._enemy_trace_profile = {}

    def configure(self, active):
        with self._lock:
            self._active = active
            self._revision += 1
            self._metrics.clear()
            self._profile_at = 0.
            self._profile = {}
            self._enemy_trace.clear()
            self._enemy_trace_key = None
            self._enemy_trace_profile = {}
            self._status = self._initial_status(active)
            self._connection_status = self._initial_status(active)
            self._redetect_completed = self._redetect_requested

    def request_redetect(self) -> int:
        """Queue a single check on the memory owner without changing its binding revision."""
        with self._lock:
            if not self._active or self._closed:
                raise ValueError('当前 PC 采集已停止')
            if self._redetect_requested == self._redetect_completed:
                self._redetect_requested += 1
            return self._redetect_requested

    @staticmethod
    def _initial_status(active: bool) -> dict[str, str]:
        return {'state': 'scanning', 'message': '正在扫描 PC 客户端…'} if active else {'state': 'idle', 'message': ''}

    def reset_status(self, active: bool) -> None:
        """Clear general status while preserving the shared PC connection."""
        with self._lock:
            self._status = self._initial_status(active)

    def status(self, *, include_metrics=True):
        with self._lock:
            owner = self._garrison_authorized_owner
            verified = bool(self._active and not self._closed and owner and owner[0] == self._revision)
            connection = {'state': 'connected', 'message': '已连接 PC 客户端'} if verified else self._connection_status
            data = {**self._status, 'explorationEnabled': self._exploration_enabled,
                    'connection': {**connection, 'verified': verified, 'requestId': self._redetect_requested,
                                   'completedId': self._redetect_completed}}
            if not include_metrics:
                return data
            now = perf_counter()
            if now >= self._profile_at:
                self._profile = self._summarize(now)
                self._enemy_trace_profile = self._summarize_enemy_trace(now)
                self._profile_at = now + 1.
            return {**data, 'metrics': self._profile, 'enemyFrameTrace': self._enemy_trace_profile}

    def report(self, revision, reading, session, generation, last_frame):
        """Record accepted publication evidence and return noteworthy transitions."""
        with self._lock:
            if not self._active or revision != self._revision:
                return None
            previous = self._status
            same_session = previous.get('sessionId') == session and previous.get('policyGeneration') == generation
            scopes = dict(previous.get('failedScopes', {})) if same_session and reading.sample is not None else {}
            if (same_session and reading.roguelike is None and reading.state == 'waiting_battle'
                    and 'roguelike' in previous.get('failedScopes', {})):
                scopes['roguelike'] = previous['failedScopes']['roguelike']
            for name, domain in (reading.domains or {}).items():
                reason = domain.get('reason', '')
                if domain.get('value') is None and reason and reason not in {'not_collected', 'not_provided'}:
                    scopes[name] = {'reason': reason, 'code': code_for_reason(reason) or 'CAPTURE.SOURCE_UNAVAILABLE'}
                else:
                    scopes.pop(name, None)
                    if name == 'stage_enemy_preview' and isinstance(domain.get('value'), dict):
                        issues = {key: code_for_reason(reason) or 'CAPTURE.DETAIL_READ_FAILED'
                                  for key, reason in (domain['value'].get('issues') or {}).items()}
                        if issues:
                            scopes[name] = {'code': 'CAPTURE.DETAIL_READ_FAILED', 'sections': issues}
            if (reading.roguelike is not None and self._exploration_enabled
                    and reading.exploration_generation == self._exploration_generation):
                values, reason = reading.roguelike
                issues = values.get('sectionIssues') or {}
                scopes.pop('roguelike', None)
                if issues:
                    scopes['roguelike'] = {'code': 'CAPTURE.DETAIL_READ_FAILED', 'sections': dict(issues)}
                elif reason and reason != reading.reason:
                    section_code = code_for_reason(reason) or 'CAPTURE.READ_FAILED'
                    if BY_CODE[section_code].severity != 'info':
                        scopes['roguelike'] = {'reason': reason, 'code': section_code}
            status = {'state': reading.state, 'message': reading.message, 'reason': reading.reason,
                      'code': code_for_reason(reading.reason), 'revision': revision, 'sessionId': session,
                      'policyGeneration': generation, 'lastAcceptedFrame': last_frame, 'failedScopes': scopes}
            self._status = status
            if (not same_session or previous.get('state') != status['state']
                    or previous.get('failedScopes', {}) != scopes):
                return {**status, 'previousState': previous.get('state')}
            return None

    def trace_enemy_frame(self, context, stage, frame, at):
        if type(frame) is not int:
            return
        with self._lock:
            if not self._active or context[0] != self._revision:
                return
            if context != self._enemy_trace_key:
                self._enemy_trace.clear()
                self._enemy_trace_key = context
            record = self._enemy_trace.setdefault(frame, {})
            record.setdefault(stage, at)
            if len(self._enemy_trace) > 512:
                del self._enemy_trace[min(self._enemy_trace)]

    def _summarize_enemy_trace(self, now):
        records = {frame: row for frame, row in self._enemy_trace.items()
                   if row.get('observed', 0) >= now - 4.}
        if len(records) < 2:
            return {}
        start, newest = min(records), max(records)
        # Exclude the newest observed frame. It may still be in projection or publication.
        records.pop(newest)
        expected = newest - start
        observed = len(records)
        valid = sum('validated' in row for row in records.values())
        published = sum('published' in row and 'validated' in row for row in records.values())
        return dict(firstFrame=start, lastFrame=newest - 1, expected=expected, observed=observed,
                    validated=valid, published=published, missedBeforeRead=expected - observed,
                    missedValidation=observed - valid, missedPublication=valid - published)

    def _summarize(self, now):
        output = {}
        for name, entries in self._metrics.items():
            samples = [entry for entry in entries if entry[0] >= now - 4.]
            if not samples:
                continue
            times = sorted(entry[1] for entry in samples)
            accepted = [entry[4] for entry in samples if entry[4] is not None]
            span = now - samples[0][0]
            output[name] = {'attempts': len(samples), 'accepted': len(accepted),
                            'retries': sum(entry[3] for entry in samples),
                            'readCalls': sum(entry[2] for entry in samples),
                            'p50Ms': round(times[(len(times) - 1) // 2] * 1000, 2),
                            'p95Ms': round(times[int((len(times) - 1) * .95)] * 1000, 2),
                            'attemptHz': round((len(samples) - 1) / span, 1) if span >= .25 else None,
                            'acceptedHz': round(len(accepted) / span, 1) if span >= .25 else None,
                            'uniqueFrameHz': round(max(0, len(set(accepted)) - 1) / span, 1) if span >= .25 else None}
        return output

    def observe(self, revision, name, elapsed, calls, retries, frame):
        with self._lock:
            if self._active and revision == self._revision:
                if name not in self._metrics:
                    self._metrics[name] = deque(maxlen=512)
                self._metrics[name].append((perf_counter(), elapsed, calls, retries, frame))

    def _scopes(self, sample, policy, now, detail_due):
        key = (sample.identity, policy.generation)
        fresh = key != self._schedule_key or (self._schedule_frame is not None and sample.frame < self._schedule_frame)
        if fresh:
            self._schedule_key, self._roster_frame = key, None
            self._next_scope = dict.fromkeys(_DOMAIN_PERIOD, now)
            for lane in self._background_lanes:
                lane.reset(now)
        self._schedule_frame = sample.frame
        scopes = []
        if sample.frame != self._roster_frame or detail_due or now >= self._next_scope.get('roster', now):
            scopes.extend(('roster',) if policy.enabled('character.unattributed_damage') else ('enemy', 'character'))
        due = [name for name in _DOMAIN_PERIOD if now >= self._next_scope[name]]
        if due:
            selected = min(due, key=self._next_scope.get)
            scopes.append(selected)
            self._next_scope[selected] = now + _DOMAIN_PERIOD[selected]
        if fresh:
            scopes.append('clock')
        return scopes

    def _read_world(self, reader, revision, origin, policy, scopes=('world', 'map')):
        try:
            sample = reader.read(policy)
            if sample.identity != origin.identity or sample.frame < origin.frame:
                return None
            return reader.read_domains(sample, policy, 0, scopes=scopes,
                observe=lambda name, *stats: self.observe(revision, name, *stats))
        except InconsistentPcFrame:
            return origin, 'frame_inconsistent'
        except (OSError, ValueError, KeyError):
            return origin, 'read_failed'
        except Exception:
            logging.getLogger(__name__).exception('PC 地图或关卡读取失败', extra={
                'evt': 'runtime.pc.world', 'code': 'CAPTURE.READ_FAILED', 'scopes': scopes})
            return origin, 'read_failed'

    def _poll_world(self, revision, sample, policy, now):
        domains = self._poll_read_lane(self._world, revision, sample, policy, now)
        if policy.enabled('stage_global.map') and policy.enabled('enemy.eid'):
            domains.update(self._poll_read_lane(self._preview, revision, sample, policy, now))
        return domains

    def _poll_read_lane(self, lane, revision, sample, policy, now):
        # At most one job may be in flight. Readings keep their original
        # sourceFrame when the foreground publisher sends them on a later frame.
        domains = {}
        with lane.work_lock:
            work = lane.work
        if work is not None:
            generation, job = work
            if not job.done():
                return domains
            with lane.work_lock:
                lane.work = None
            if generation == lane.generation and not job.cancelled():
                result = job.result()
                if result is not None:
                    end, readings = result
                    if end.identity == sample.identity:
                        if end.frame > sample.frame:
                            with lane.work_lock:
                                lane.work = generation, job
                            return domains
                        if isinstance(readings, str):
                            domains = dict.fromkeys(lane.topics, {'value': None, 'reason': readings})
                        else:
                            domains = readings
                            lane.topics.update(readings)
        if now >= lane.due:
            with self._lock:
                if self._active and revision == self._revision and not self._closed:
                    if lane.reader is None:
                        lane.reader = self._reader.fork(lane.memory) if lane.memory is not None else self._reader.fork()
                    job = lane.executor.submit(self._read_world, lane.reader, revision, sample, policy, lane.scopes)
                    with lane.work_lock:
                        lane.work = lane.generation, job
                    lane.due = now + lane.period
        return domains

    def release(self):
        with self._lock:
            self._clock_binding = None
            self._garrison_authorized_owner = None
            self._reset_garrison_lane()
            self._enemy_fast_binding = None
            self._enemy_fields_bindings = {}
        self._reader = None
        self._roguelike_reader = None
        self._next_roguelike = 0.
        self._process = None
        self._garrison_check_at = 0.
        self._detail_schedule.clear()
        self._schedule_key = None
        for lane in self._background_lanes:
            lane.reset()
            lane.memory = None
        self._connection.close()

    def suspend_worker(self):
        if self._seen_revision is not None:
            self.release()
            self._seen_revision = None

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                for lane in self._background_lanes:
                    lane.executor.shutdown(wait=False, cancel_futures=True)
                self._roguelike_executor.shutdown(wait=False, cancel_futures=True)
            jobs = [work[1] for lane in self._background_lanes if (work := lane.work) is not None]
            if self._roguelike_work is not None:
                jobs.append(self._roguelike_work[1])
        return self._access.close() and all(job.done() for job in jobs)

    def is_current(self, revision):
        with self._lock:
            return self._active and revision == self._revision

    def is_clock_current(self, revision, process):
        with self._lock:
            return (self._active and revision == self._revision and self._clock_binding is not None
                    and self._clock_binding[:2] == (revision, process))

    def _reset_garrison_lane(self):
        self._garrison_requested = self._garrison_open_failed = False
        self._garrison_binding = self._garrison_reader = None
        self._garrison_enemy_reader = self._garrison_clock_reader = None
        self._garrison_lane.close()

    def enable_garrison_scene(self, enabled):
        with self._lock:
            self._garrison_enabled = enabled
            if not enabled:
                self._reset_garrison_lane()

    def garrison_owner(self) -> PcGarrisonOwner | None:
        """Return the verified PC connection even when no battle clock exists."""
        with self._lock:
            return self._current_garrison_owner()

    def _current_garrison_owner(self) -> PcGarrisonOwner | None:
        owner = self._garrison_authorized_owner
        if self._closed or not self._active or not self._garrison_enabled or owner is None or owner[0] != self._revision:
            return None
        return owner

    def _prepare_garrison(self, revision):
        with self._lock:
            owner = self._current_garrison_owner()
            if owner is None or owner[0] != revision or not self._garrison_requested:
                return
            self._garrison_requested = False
            try:
                with ExitStack() as lane:
                    memory = lane.enter_context(self._reader.parallel_memory())
                    reader = self._reader.fork(memory)
                    self._garrison_lane = lane.pop_all()
            except Exception:
                if not self._garrison_open_failed:
                    logging.getLogger(__name__).exception('卫戍专用读取器初始化失败', extra={
                        'evt': 'garrison.pc.reader_failed', 'code': 'CAPTURE.READ_FAILED'})
                self._garrison_open_failed = True
                return
            self._garrison_open_failed = False
            self._garrison_binding = owner, reader

    def read_garrison_scene(self, owner: PcGarrisonOwner) -> dict | None:
        """Run on the single scene worker, borrowing the existing PC read-only authorization."""
        with self._lock:
            if owner is None or owner != self._current_garrison_owner():
                return None
            binding = self._garrison_binding
            if binding is None:
                self._garrison_requested = True
                if self._garrison_open_failed:
                    raise CaptureError('CAPTURE.READ_FAILED')
                return None
            reader = self._garrison_reader
        if reader is None:
            reader = _make_garrison_scene_worker(binding[1])
            with self._lock:
                if self._garrison_binding is not binding or owner != self._current_garrison_owner():
                    reader.close()
                    return None
                self._garrison_reader = reader
                self._garrison_lane.callback(reader.close)
        with self._lock:
            reader.separate_enemies = self._garrison_enemy_reader is not None
        started, calls = perf_counter(), reader.calls
        scene = reader.read()
        with self._lock:
            if self._garrison_binding is not binding or owner != self._current_garrison_owner():
                return None
        if type(calls) is int:
            current = scene or {}
            frame = (current.get('battleClock') or {}).get('sourceFrame')
            self.observe(owner[0], 'garrison_scene', perf_counter() - started, reader.calls - calls, 0, frame)
            for name, (elapsed, read_calls) in reader.sample_metrics.items():
                value = current.get(name)
                source = value.get('sourceFrame', frame) if isinstance(value, dict) else frame if name == 'battle_fields' else None
                self.observe(owner[0], 'garrison_' + name, elapsed, read_calls, 0, source)
        return scene

    def read_garrison_clock(self, owner: PcGarrisonOwner, guard: str) -> dict | None:
        """Use a dedicated reader with the existing verified garrison connection."""
        with self._lock:
            binding = self._garrison_binding
            if owner != self._current_garrison_owner() or not binding or binding[0] != owner:
                return None
            reader = self._garrison_clock_reader
            if reader is None:
                with ExitStack() as owned:
                    memory = owned.enter_context(binding[1].parallel_memory())
                    reader = _make_garrison_reader(binding[1].fork(memory))
                    self._garrison_lane.enter_context(owned.pop_all())
                self._garrison_clock_reader = reader
        value = reader.read_clock(guard)
        with self._lock:
            if self._garrison_binding is binding and self._current_garrison_owner() == owner:
                return value
        return None

    def read_garrison_enemies(self, owner: PcGarrisonOwner, target: tuple) -> dict | None:
        """A private reader/buffer for the enemy worker under the existing game grant."""
        with self._lock:
            binding = self._garrison_binding
            if owner != self._current_garrison_owner() or not binding or binding[0] != owner:
                return None
            reader = self._garrison_enemy_reader
            if reader is None:
                with ExitStack() as owned:
                    memory = owned.enter_context(binding[1].parallel_memory())
                    reader = _make_garrison_reader(binding[1].fork(memory))
                    self._garrison_lane.enter_context(owned.pop_all())
                self._garrison_enemy_reader = reader
        memory = reader.reader._memory
        started, calls, frame = perf_counter(), memory.calls, None
        try:
            value = reader.read_enemies(target)
            with self._lock:
                if self._garrison_binding is not binding or self._current_garrison_owner() != owner:
                    return None
            frame = ((value or {}).get('battleEnemies') or {}).get('sourceFrame')
            return value
        finally:
            self.observe(owner[0], 'garrison_enemy_lane', perf_counter() - started, memory.calls - calls, 0, frame)

    def enable_exploration(self, enabled):
        with self._lock:
            if enabled == self._exploration_enabled:
                return False
            self._exploration_enabled = enabled
            self._exploration_generation += 1
            self._exploration_interrupted = True
            if self._roguelike_work:
                _, job, deadline = self._roguelike_work
                job.cancel()
                self._roguelike_work = None, job, deadline
            self._next_roguelike = 0.
            if 'roguelike' in self._status.get('failedScopes', {}):
                scopes = dict(self._status['failedScopes'])
                del scopes['roguelike']
                self._status = {**self._status, 'failedScopes': scopes}
            return True

    def accepts_exploration(self, reading):
        with self._lock:
            return self._exploration_enabled and reading.exploration_generation == self._exploration_generation

    def _poll_roguelike(self, revision: int) -> tuple[dict, str] | None:
        with self._lock:
            if not self._exploration_enabled or not self._active or revision != self._revision or self._closed:
                return None
            return self._poll_exploration_locked()

    def _poll_exploration_locked(self):
        reader = self._roguelike_reader
        if reader is None and getattr(self._reader, 'roguelike', None) is not None:
            memory = self._connection.enter_context(self._reader.parallel_memory())
            reader = self._roguelike_reader = self._reader.roguelike.with_memory(
                memory, settings_key=_roguelike_settings_key())
        now = perf_counter()
        result = None
        if self._roguelike_work is not None:
            owner, job, deadline = self._roguelike_work
            if not job.done():
                if owner is not None and owner is reader and now >= deadline:
                    self._roguelike_work = None, job, deadline
                    return {}, 'read_failed'
                return None
            self._roguelike_work = None
            if owner is not None and owner is reader and not job.cancelled():
                try:
                    result = job.result() if now < deadline else ({}, 'read_failed')
                except Exception:
                    logging.getLogger(__name__).exception('PC 肉鸽局外读取失败', extra={
                        'evt': 'runtime.pc.roguelike', 'code': 'CAPTURE.READ_FAILED'})
                    result = {}, 'read_failed'
        if reader is not None and now >= self._next_roguelike:
            if self._exploration_interrupted:
                reader.interrupt()
                self._exploration_interrupted = False
            deadline = now + _ROGUELIKE_TIMEOUT
            job = self._roguelike_executor.submit(reader.read, deadline=deadline)
            self._roguelike_work = reader, job, deadline
            self._next_roguelike = now + _ROGUELIKE_PERIOD
        return result

    def _redetect_binding(self, retry_authorization: bool) -> None:
        """Run on the sole connection owner, before the ordinary discovery path."""
        self._retry_at = 0.
        if retry_authorization and self._reader is None:
            self._access.reset_failed_grant()
        self._prompted = self._access.status() in ('pending', 'granted')
        if self._reader is None or self._process is None:
            return
        pid, created, _ = self._process
        try:
            same_process = psutil.Process(pid).create_time() == created
        except psutil.NoSuchProcess:
            same_process = False
        if same_process:
            self._garrison_check_at = perf_counter() + .5
        else:
            self.release()

    def poll(self, policy, predict_count, detail_requests=None, *, general_epoch: int | None = 0):
        with self._lock:
            if not self._active:
                return None
            revision = self._revision
            exploration_generation = self._exploration_generation
            garrison_enabled = self._garrison_enabled
            request = self._redetect_requested if self._redetect_requested != self._redetect_completed else None
            retry_authorization = request is not None and self._connection_status['state'] == 'needs_authorization'
        if general_epoch is None and not garrison_enabled:
            self.suspend_worker()
            with self._lock:
                if self._revision == revision:
                    if self._connection_status['state'] != 'idle':
                        self._connection_status = self._initial_status(False)
                    self._redetect_completed = self._redetect_requested
            return None
        if general_epoch != self._seen_general_epoch:
            self._seen_general_epoch = general_epoch
            for lane in self._background_lanes:
                lane.reset()
            self._schedule_key = None
            self._detail_schedule.clear()
            self._retry_at = 0.
        if revision != self._seen_revision:
            self.release()
            self._seen_revision = revision
            self._prompted = False
            self._retry_at = 0.
        if request is None and perf_counter() < self._retry_at:
            return None
        roguelike = None
        try:
            if request is not None:
                self._redetect_binding(retry_authorization)
            if self._reader is None:
                self._reader, waiting = self._connect(revision)
                if waiting is not None:
                    self._retry_at = perf_counter() + .5
                    return self._result(revision, waiting, request)
                clock_reader = self._reader.fork(self._connection.enter_context(self._reader.parallel_memory()))
                fast_reader = self._reader.fork(self._connection.enter_context(self._reader.parallel_memory()))
                fields_readers = {scope: self._reader.fork(self._connection.enter_context(self._reader.parallel_memory()))
                                  for scope in ENEMY_LIVE_SCOPES}
                for lane in self._background_lanes:
                    lane.memory = self._connection.enter_context(self._reader.parallel_memory())
                with self._lock:
                    if self._active and self._revision == revision:
                        self._clock_binding = revision, self._process, clock_reader
                        self._enemy_fast_binding = revision, self._process, fast_reader
                        self._enemy_fields_bindings = {scope: (revision, self._process, reader)
                                                       for scope, reader in fields_readers.items()}
            if request is not None:
                with self._lock:
                    if self._revision == revision:
                        self._redetect_completed = request
            if self._garrison_requested:
                self._prepare_garrison(revision)
            if general_epoch is None:
                now = perf_counter()
                if now >= self._garrison_check_at and self._process is not None:
                    self._garrison_check_at = now + .5
                    pid, created, _ = self._process
                    if psutil.Process(pid).create_time() != created:
                        raise psutil.NoSuchProcess(pid)
                return None
            roguelike = self._poll_roguelike(revision)
            self._reader.refresh_enemy_catalog(policy)
            sample = self._reader.read(policy)
            now = perf_counter()
            due = {}
            for topic, detail in (detail_requests or {}).items():
                rate = detail['rateHz']
                scope = (rate, detail['scopeAll'], frozenset(detail['ids']), policy.generation)
                previous, captured_at = self._detail_schedule.get(topic, (None, 0.))
                if scope != previous or (rate and now - captured_at >= 1 / rate):
                    due[topic] = detail
                    self._detail_schedule[topic] = scope, now
            scopes = self._scopes(sample, policy, now, bool(due))
            sample, domains = self._reader.read_domains(sample, policy, predict_count, due, scopes=scopes,
                observe=lambda name, *stats: self.observe(revision, name, *stats))
            if any(name in scopes for name in ('roster', 'enemy', 'character')):
                roster = [domains[name] for name in ('enemies', 'characters') if name in domains]
                frames = [reading.get('sourceFrame') for reading in roster if reading.get('value') is not None]
                self._roster_frame = min(frames) if frames else sample.frame if not roster else None
                if len(frames) != len(roster):
                    self._roster_frame = None
                self._next_scope['roster'] = now + 1 / 30
            self._schedule_frame = sample.frame
            domains.update(self._poll_world(revision, sample, policy, perf_counter()))
            for topic in due:
                if domains.get(topic, {}).get('reason') == 'frame_inconsistent':
                    self._detail_schedule.pop(topic, None)
            result = PcCaptureResult('current', 'PC 战局采集中', sample, self._process, domains)
        except NoPcBattle:
            self._detail_schedule.clear()
            self._schedule_key = None
            self._retry_at = perf_counter() + .25
            result = PcCaptureResult('waiting_battle', '等待进入 PC 战斗')
        except psutil.NoSuchProcess:
            self.release()
            self._retry_at = perf_counter() + .5
            result = PcCaptureResult('waiting_game', '等待 PC 客户端重新连接')
        except InconsistentPcFrame:
            result = PcCaptureResult('frame_inconsistent', 'PC 采样未通过帧一致性校验')
        except UnsupportedPcLayout:
            self.release()
            self._retry_at = perf_counter() + 5.
            result = PcCaptureResult('unsupported_layout', 'PC 客户端与采集数据包不匹配')
        except PcAuthorizationDisconnected:
            self.release()
            self._retry_at = perf_counter() + .75
            result = self._authorization_failure()
        except (OSError, ValueError, KeyError, psutil.Error):
            self.release()
            self._retry_at = perf_counter() + .75
            result = PcCaptureResult('read_failed', 'PC 读取失败，正在重试')
        except Exception:
            logging.getLogger(__name__).exception('PC 采集任务执行失败', extra={
                'evt': 'runtime.pc.refresh', 'code': 'CAPTURE.READ_FAILED'})
            self.release()
            self._retry_at = perf_counter() + .75
            result = PcCaptureResult('read_failed', 'PC 读取失败，正在重试')
        if result.state in ('current', 'waiting_battle', 'frame_inconsistent'):
            result = replace(result, roguelike=roguelike)
        else:
            result = replace(result, roguelike=({}, result.reason))
        return self._result(revision, replace(result, exploration_generation=exploration_generation), request)

    def poll_clock(self, policy):
        with self._lock:
            binding = self._clock_binding
            if not self._active or binding is None or binding[0] != self._revision:
                return None
        revision, process, reader = binding
        started, calls = perf_counter(), reader._memory.calls
        sample = None
        retries = 0

        def observe(_name, _elapsed, _calls, rejected, _frame):
            nonlocal retries
            retries = rejected

        try:
            clock = reader.read(policy)
            sample, domains = reader.read_domains(clock, policy, 0, scopes=('clock',), observe=observe)
            return revision, process, sample, domains
        except (OSError, ValueError, KeyError):
            # The owner detects detach/transition and controls authorization.
            return None
        finally:
            self.observe(revision, 'clock_poll', perf_counter() - started, reader._memory.calls - calls, retries,
                         sample.frame if sample is not None else None)

    def poll_enemy_fast(self, context, policy):
        revision, process, identity, generation, _session = context
        with self._lock:
            binding = self._enemy_fast_binding
            if not self._active or binding is None or binding[:2] != (revision, process) or revision != self._revision:
                return None
        if generation != policy.generation:
            return None
        reader = binding[2]
        started, calls = perf_counter(), reader._memory.calls
        try:
            last = self._enemy_fast_frame
            last_frame = last[1] if last is not None and last[0] == context else -1
            trace = lambda stage, frame, at: self.trace_enemy_frame(context, stage, frame, at)
            hint = reader.pc_frame_hint(identity)
            if hint == last_frame:
                return None
            if hint is not None and hint > last_frame:
                trace('observed', hint, perf_counter())
            native = reader.read_enemy_native(identity, policy, last_frame, trace=trace)
            if native is False:
                return None
            if native is not None:
                sample, reading = native
                frame = reading.get('sourceFrame')
                if frame is not None:
                    self._enemy_fast_frame = context, frame
                elapsed, read_calls = perf_counter() - started, reader._memory.calls - calls
                self.observe(revision, 'enemy_fast_native', elapsed, read_calls, int(frame is None), frame)
                self.observe(revision, 'enemy_fast_poll', elapsed, read_calls, 0, frame)
                return sample, reading
            fence = lambda: reader.read_roster_fence(identity, policy, paired=True)
            clock = fence()
            trace('observed', clock.frame, started)
            if clock.identity != identity or clock.frame <= last_frame:
                return None
            sample, domains = reader.read_domains(clock, policy, 0, scopes=('enemy_fast',), fence=fence,
                observe=lambda name, *stats: self.observe(revision, name, *stats))
            reading = domains.get('enemies')
            if reading is not None:
                frame = reading.get('sourceFrame') if reading.get('value') is not None else None
                if frame is not None:
                    self._enemy_fast_frame = context, frame
                    trace('validated', frame, perf_counter())
                self.observe(revision, 'enemy_fast_poll', perf_counter() - started, reader._memory.calls - calls, 0, frame)
            return (sample, reading) if reading is not None else None
        except (OSError, ValueError, KeyError):
            # The main worker owns binding and battle transitions.
            return None

    def poll_enemy_fields(self, context, policy, scope, request):
        revision, process, identity, generation, _session = context
        with self._lock:
            binding = self._enemy_fields_bindings.get(scope)
            if not self._active or binding is None or binding[:2] != (revision, process) or revision != self._revision:
                return
        if generation != policy.generation:
            return
        last = self._enemy_fields_last.get(scope)
        if last and last[0] != context:
            last = None
        targets = None
        if scope == 'enemy_skills_live':
            if not policy.enabled('enemy.skill'):
                return
        elif scope == 'enemy_paths_live':
            if not any(policy.enabled('enemy.' + name) for name in PATH_FIELDS.values()):
                return
        else:
            fields = ('buffs', 'specialShield') if scope == 'enemy_buffs_live' else ('globalBuffs',)
            targets = frozenset(request['ids']) if request.get('rateHz') and any(
                policy.enabled('enemy_detail.' + field) for field in fields) else frozenset()
            if not targets and not last:
                return
        reader = binding[2]

        def fence():
            return reader.read_roster_fence(identity, policy, paired=True)

        clock = None
        try:
            if (last and targets == last[2] and perf_counter() - last[3] < .25
                    and reader.pc_frame_hint(identity) == last[1]):
                return
            clock = fence()
            self._enemy_fields_last[scope] = context, clock.frame, targets, perf_counter()
            if targets == frozenset():
                self._enemy_fields_last.pop(scope, None)
                return clock, {'value': [], 'sourceFrame': clock.frame, 'reason': ''}
            clock, readings = reader.read_domains(clock, policy, 0, {'ids': targets}, scopes=(scope,), fence=fence,
                observe=lambda name, *stats: self.observe(revision, name, *stats))
            reading = readings.get(scope)
            if reading is not None:
                return clock, reading
        except (OSError, ValueError, KeyError) as error:
            # A failed scope may withdraw its overlay in this verified context.
            if clock is not None and clock.identity != identity:
                return None
            reason = 'frame_inconsistent' if isinstance(error, InconsistentPcFrame) else 'read_failed'
            return clock, {'value': None, 'reason': reason}

    def _result(self, revision, result, request=None):
        with self._lock:
            if not self._active or revision != self._revision:
                return None
            if self._garrison_authorized_owner is None:
                self._connection_status = {'state': result.state, 'message': result.message}
            if request is not None:
                self._redetect_completed = request
        return revision, result

    def _connect(self, revision):
        if os.name != 'nt' or sys.maxsize < 2**32:
            return None, PcCaptureResult('platform_unsupported', 'PC 客户端采集需要 Windows x64')
        matches = [proc.pid for proc in psutil.process_iter(['name'])
                   if (proc.info['name'] or '').casefold() == PC_IMAGE.casefold()]
        if len(matches) != 1:
            message = '等待启动 PC 客户端' if not matches else '检测到多个 PC 客户端，请保留一个实例'
            return None, PcCaptureResult('waiting_game', message)
        pid = matches[0]
        process = psutil.Process(pid)
        target = {'pid': pid, 'created': process.create_time(), 'name': process.name()}
        image = query_process_image(pid)
        if image.name.casefold() != PC_IMAGE.casefold():
            return None, PcCaptureResult('waiting_game', 'PC 客户端正在重启')
        try:
            memory = self._connection.enter_context(WindowsProcessMemory.open(pid, expected_image=image))
        except OSError as error:
            if getattr(error, 'winerror', None) != 5:
                raise
            if not self._access.matches(image):
                return None, PcCaptureResult('needs_authorization', 'PC 安装位置已变化，请点重新检测并确认只读授权')
            granted = self._access.open_process(target, image)
            if granted is None:
                return None, self._authorize(target, image, revision)
            self._connection.callback(close_handle, granted)
            memory = self._connection.enter_context(WindowsProcessMemory.borrow(granted, expected_image=image))
        reader = PcBattleReader.bind(memory, image)
        if psutil.Process(pid).create_time() != target['created']:
            raise OSError('PC 客户端进程已重启')
        with self._lock:
            self._binding_generation += 1
            self._process = pid, target['created'], self._binding_generation
            self._garrison_authorized_owner = revision, self._process
        return reader, None

    def _authorize(self, target, image, revision):
        with self._lock:
            if not self._active or revision != self._revision:
                return PcCaptureResult('idle', '')
            status = self._access.status()
            if status == 'granted':
                return PcCaptureResult('needs_authorization', '未取得 PC 只读句柄，正在重试。可点重新检测并确认授权')
            if status == 'pending':
                self._prompted = True
                return PcCaptureResult('authorizing', '请在 Windows 中确认本次只读授权')
            if not self._prompted:
                self._access.authorize(target, image)
                self._prompted = True
                return PcCaptureResult('authorizing', '请在 Windows 中确认本次只读授权')
            return self._authorization_failure()

    def _authorization_failure(self):
        state = self._access.failure_reason() or 'needs_authorization'
        spec = BY_CODE[code_for_reason('pc_' + state)]
        return PcCaptureResult(state, spec.label + '。' + spec.hint)
