"""One in-flight PC enemy transaction. No scene projection or archive work on this thread."""
import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Condition, Thread
from time import monotonic

from core.pc.pc_battle import InconsistentPcFrame, NoPcBattle, UnsupportedPcLayout
from core.pc.pc_domains import PcReadError, pc_read_reason
from core.emulator.stage_global_state.memory import ReadFailure
from ..errors import TimelineError, code_for_reason

_LOG = logging.getLogger(__name__)
_PERIOD = 1 / 24
_DEADLINE = 1.5
_FIELDS = ('captureSessionId', 'stageId', 'round', 'phase', 'selfSeat', 'observedSeatCode', '_clockEpoch')


@dataclass(frozen=True)
class EnemyTarget:
    owner: tuple
    guard: tuple
    scope: tuple

    @classmethod
    def for_scene(cls, owner, guard, view):
        return cls(owner, guard, tuple(view[key] for key in _FIELDS))


class PcEnemyLane:
    def __init__(self, read, owner, notify, name_rows):
        self._read, self._owner, self._notify, self._name_rows = read, owner, notify, name_rows
        self._condition = Condition()
        self._thread = self._target = None
        self._closed = False
        self._last_error = None
        self._projection_failed = False
        # Keep the bounded overlap with an in-flight slow scene. A full snapshot
        # must never borrow an enemy frame newer than its verified clock.
        self._recent = deque(maxlen=48)
        self._latest = None
        self._pending = False
        self._queued = None
        self._revision = 0
        self._generation = 0

    def bind(self, target):
        with self._condition:
            if self._closed or target == self._target:
                return
            invalidate = self._target is not None
            notify = invalidate and not self._pending
            self._target = target
            self._recent.clear()
            self._queued = self._latest = None
            self._revision += 1
            self._generation += 1
            self._pending |= invalidate
            if target is not None and self._thread is None:
                self._thread = Thread(target=self._run, name='pc-garrison-enemies', daemon=True)
                self._thread.start()
            self._condition.notify_all()
        if notify:
            self._notify()

    def project(self, owner, guard, view):
        if not guard:
            self.bind(None)
            return view
        target = EnemyTarget.for_scene(owner, guard, view)
        self.bind(target)
        clock = (view.get('battleClock') or {}).get('sourceFrame')
        with self._condition:
            if self._target != target:
                return view
            view = {**view, 'enemyGeneration': self._generation}
            if type(clock) is not int:
                return view
            original = view['fieldStates']['battleEnemies']
            # If a private fork could not open, the scene reader still samples the
            # field. Preserve newer verified fallback results, including an empty roster.
            frame = original.get('sourceFrame')
            current = original['collectionState'] == 'current' and type(frame) is int and frame <= clock
            previous_clock = (self._latest or {}).get('latestKnownFrame')
            previous = (self._latest or {}).get('fieldStates', {}).get('battleEnemies', {})
            previous_frame = previous.get('sourceFrame')
            if (current and (type(previous_clock) is not int or clock >= previous_clock)
                    and (type(previous_frame) is not int or frame > previous_frame
                         or frame == previous_frame and previous.get('collectionState') != 'current')):
                self._revision += 1
                self._latest = {**dict(zip(_FIELDS, target.scope)), 'battleEnemies': view['battleEnemies'],
                                'fieldStates': {'battleEnemies': view['fieldStates']['battleEnemies']},
                                'latestKnownFrame': clock, 'sceneIssues': {}, 'enemyRevision': self._revision,
                                'enemyGeneration': self._generation}
                self._recent.append((monotonic(), self._latest))
            for at, patch in reversed(self._recent):
                record = patch['fieldStates']['battleEnemies']
                latest = patch.get('latestKnownFrame')
                if type(latest) is int and latest > clock:
                    continue
                if monotonic() - at >= _DEADLINE and record['collectionState'] == 'current':
                    record = {**record, 'collectionState': 'last_known', 'code': 'CAPTURE.READ_TIMEOUT'}
                # An in-flight scene may complete behind the fast clock with a newer
                # enemy sample than any patch eligible for this scene.
                patch_frame = record.get('sourceFrame')
                if current and (type(patch_frame) is not int or frame > patch_frame
                                or frame == patch_frame and record['collectionState'] != 'current'):
                    return view
                issues = patch.get('sceneIssues') or {}
                meta = view['meta']
                if record.get('code') and 'battleEnemies' not in issues:
                    issues = {**issues, 'battleEnemies': record['code']}
                if issues:
                    meta = {**meta, 'sceneStatus': 'partial', 'sceneCode': 'CAPTURE.DETAIL_READ_FAILED',
                            'sceneIssues': {**meta.get('sceneIssues', {}), **issues}}
                return {**view, 'battleEnemies': patch['battleEnemies'], 'meta': meta, 'enemyRevision': patch['enemyRevision'],
                        'fieldStates': {**view['fieldStates'], 'battleEnemies': record}}
            if original['collectionState'] == 'last_known':
                # A previous private board can share a public seat and epoch. Only our
                # target-scoped history can prove that a held sample belongs here.
                return {**view, 'battleEnemies': None, 'fieldStates': {**view['fieldStates'],
                        'battleEnemies': {'collectionState': 'unavailable', 'sourceFrame': None}}}
        return view

    def take_pending(self):
        with self._condition:
            if not self._pending:
                return False, None
            self._pending = False
            if self._queued and (self._target is None or self._owner() != self._target.owner):
                return True, None
            return True, self._queued

    def _complete(self, target, value):
        with self._condition:
            if self._closed or self._target is not target or self._owner() != target.owner:
                return
            try:
                patch = enemy_patch(target, value, self._latest, self._name_rows)
            except Exception:
                if not self._projection_failed:
                    _LOG.exception('卫戍敌人样本投影失败', extra={
                        'evt': 'garrison.pc.enemy_projection_failed', 'code': 'CONTRACT.SCHEMA_INVALID'})
                self._projection_failed = True
                value = {'issues': {'battleEnemies': 'CONTRACT.SCHEMA_INVALID'}}
                patch = enemy_patch(target, value, self._latest, self._name_rows)
            else:
                if value.get('battleEnemies') is not None:
                    self._projection_failed = False
            if patch is None:
                data = value.get('battleEnemies') or {}
                if (self._recent and type(data.get('sourceFrame')) is int
                        and value.get('latestKnownFrame') == self._latest.get('latestKnownFrame')
                        and data['sourceFrame'] == self._latest['fieldStates']['battleEnemies'].get('sourceFrame')
                        and self._latest['fieldStates']['battleEnemies']['collectionState'] == 'current'
                        and (target.scope[3] != 4 or data.get('seat') == target.scope[4])):
                    self._recent[-1] = monotonic(), self._latest
                return
            self._revision += 1
            patch['enemyRevision'] = self._revision
            patch['enemyGeneration'] = self._generation
            self._queued = self._latest = patch
            self._recent.append((monotonic(), patch))
            notify = not self._pending
            self._pending = True
        if notify:
            self._notify()

    def close(self):
        with self._condition:
            self._closed = True
            self._target = None
            self._condition.notify_all()
            return self._thread is None or not self._thread.is_alive()

    def _sample(self, target):
        try:
            value = self._read(target.owner, target.guard)
            self._last_error = None
            if value is not None:
                return value
            code = 'CAPTURE.FRAME_INCONSISTENT'
        except (NoPcBattle, InconsistentPcFrame):
            code = 'CAPTURE.FRAME_INCONSISTENT'
        except UnsupportedPcLayout:
            code = 'DATA.OFFSETS_MISMATCH'
        except TimelineError as exc:
            code = exc.code
        except (PcReadError, ReadFailure, OSError, ValueError) as exc:
            code = code_for_reason(pc_read_reason(exc)) or 'CAPTURE.READ_FAILED'
        except Exception as exc:
            code = 'CAPTURE.READ_FAILED'
            if self._last_error != type(exc):
                _LOG.exception('卫戍独立敌人采样失败', extra={'evt': 'garrison.pc.enemy_failed', 'code': code})
            self._last_error = type(exc)
        return {'issues': {'battleEnemies': code}}

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._target is not None)
                if self._closed:
                    return
                target = self._target
            started = monotonic()
            value = self._sample(target)
            if monotonic() - started >= _DEADLINE:
                value = {'issues': {'battleEnemies': 'CAPTURE.READ_TIMEOUT'}}
            self._complete(target, value)
            with self._condition:
                self._condition.wait_for(lambda: self._target is not target or self._closed,
                                         timeout=max(0., started + _PERIOD - monotonic()))


def enemy_patch(target, value, previous, name_rows):
    """Project a transaction in the caller's checked generation; retain original frame on failure."""
    scope = dict(zip(_FIELDS, target.scope))
    data = value.get('battleEnemies')
    frame = (data or {}).get('sourceFrame')
    previous = previous or {}
    prior = (previous.get('fieldStates') or {}).get('battleEnemies', {})
    previous_frame = prior.get('sourceFrame')
    latest = value.get('latestKnownFrame')
    previous_clock = previous.get('latestKnownFrame')
    if type(latest) is int and type(previous_clock) is int and latest < previous_clock:
        return None
    if type(frame) is int:
        if (type(latest) is not int or frame > latest or frame < 0
                or (type(previous_frame) is int and frame < previous_frame)
                or (scope['phase'] == 4 and data.get('seat') != scope['selfSeat'])):
            return None
        if frame == previous_frame and prior.get('collectionState') == 'current':
            return None
        data = {**data, 'items': name_rows(data['items'])}
        record = {'source': 'pc_scene', 'sourceFrame': frame, 'collectionState': 'current',
                  'observedAt': datetime.now(timezone.utc).isoformat(timespec='milliseconds')}
    else:
        data = previous.get('battleEnemies')
        record = {**prior, 'collectionState': 'last_known' if data is not None else 'unavailable',
                  'sourceFrame': previous_frame, 'code': (value.get('issues') or {}).get('battleEnemies', 'CAPTURE.READ_FAILED')}
        if record == prior and value.get('issues') == previous.get('sceneIssues'):
            return None
    return {**scope, 'battleEnemies': data, 'fieldStates': {'battleEnemies': record},
            'latestKnownFrame': latest if latest is not None else previous.get('latestKnownFrame'),
            'sceneIssues': value.get('issues') or {}}
