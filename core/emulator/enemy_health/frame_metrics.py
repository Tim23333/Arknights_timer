"""Bounded worker-local diagnostics, separate from loop Hz and the WS contract.

Accepted means the domain's read and enclosing frame guard succeeded, not that
every individual field is available. Operations windows end at each observed
state transition so running rates exclude paused and unknown intervals.
"""
from collections import Counter
from dataclasses import dataclass
from math import ceil, isfinite
import os
from time import perf_counter
from uuid import uuid4

from core.emulator.enemy_health.game_structs import BattleState
from tools.runtime_log import SUMMARY_INTERVAL_SECONDS


class EffectiveFrameMetrics:
    def __init__(self, *, enabled=None, started=None):
        self.enabled = (os.environ.get('TIMELINE_PROFILE_STAGE_GLOBAL') == '1'
                        if enabled is None else enabled)
        self._started = perf_counter() if started is None else started
        self._identity = None
        self._highwater = {}
        self._clear_window()

    def _clear_window(self):
        self._attempts = 0
        self._identity_changes = 0
        self._modes = Counter()
        self._rejections = Counter()
        self._guard_sources = Counter()
        self._domains = {name: Counter() for name in ('enemy', 'character', 'combined')}

    def observe_guards(self, core_initial, core_final, optional_initial,
                       optional_final, frame):
        """Classify existing guard evidence; never read memory or affect validity.

        Initial guards are captured before parsing can invalidate a plan on a
        topology miss. No device evidence is not itself a cross-frame failure.
        Counts are nonexclusive and independent of the final published batch.
        """
        if not self.enabled:
            return
        for domain, initial, final in (
                ('core', core_initial, core_final),
                ('optional', optional_initial, optional_final)):
            if not initial.get('attempts'):
                self._guard_sources[domain + '.no_device_evidence'] += 1
                continue
            start, end = initial.get('start'), initial.get('end')
            if initial.get('complete') is not True:
                reason = ('device_cross_frame' if type(start) is int
                          and type(end) is int and start != end
                          else 'device_incomplete')
                self._guard_sources[domain + '.' + reason] += 1
            elif final.get('complete') is False:
                self._guard_sources[domain + '.topology_miss'] += 1
            if (initial.get('complete') is True and type(frame) is int
                    and start != frame):
                self._guard_sources[domain + '.core_frame_mismatch'] += 1

    def observe(self, snapshot, *, require_character):
        if not self.enabled:
            return
        identity = (snapshot.get('_history_epoch'), snapshot.get('policy_generation'))
        if identity != self._identity:
            if self._identity is not None:
                self._identity_changes += 1
            self._identity = identity
            self._highwater.clear()
        self._attempts += 1
        paused = snapshot.get('paused_snapshot')
        self._modes['paused' if paused is True else 'running' if paused is False else 'unknown'] += 1
        frame = snapshot.get('fixed_frame')
        has_frame = type(frame) is int and frame >= 0
        consistent = snapshot.get('frame_consistent') is True
        if not has_frame:
            self._rejections['frame_missing'] += 1
        if not consistent:
            self._rejections['frame_inconsistent'] += 1
        enemy_ok = bool(snapshot.get('ok'))
        character_ok = bool(snapshot.get('character_ok'))
        if not enemy_ok:
            self._rejections['enemy_read_failed'] += 1
        if require_character and not character_ok:
            self._rejections['character_read_failed'] += 1
        valid = {'enemy': enemy_ok, 'character': require_character and character_ok,
                 'combined': enemy_ok and (not require_character or character_ok)}
        for domain, success in valid.items():
            if not (success and consistent and has_frame):
                continue
            counts = self._domains[domain]
            counts['accepted'] += 1
            previous = self._highwater.get(domain)
            if previous is not None and frame < previous:
                counts['regressions'] += 1
                continue
            if previous is None or frame > previous:
                self._highwater[domain] = frame
                if paused is False:
                    counts['newFrames'] += 1

    def report(self, *, now=None):
        if not self.enabled:
            return None
        now = perf_counter() if now is None else now
        elapsed = now - self._started
        if elapsed < SUMMARY_INTERVAL_SECONDS:
            return None
        result = {'seconds': round(elapsed, 3), 'attempts': self._attempts,
                  'identityChanges': self._identity_changes,
                  'mode': ('idle' if not self._modes else
                           next(iter(self._modes)) if len(self._modes) == 1 else 'mixed'),
                  'attemptModes': dict(self._modes), 'rejections': dict(self._rejections),
                  'guardSources': dict(self._guard_sources),
                  'domains': {name: {
                      'accepted': counts['accepted'], 'newFrames': counts['newFrames'],
                      'newFrameHz': round(counts['newFrames'] / elapsed, 3),
                      'regressions': counts['regressions']}
                      for name, counts in self._domains.items()}}
        self._started = now
        self._clear_window()
        return result


@dataclass(frozen=True)
class FrameCheckpoint:
    identity: tuple
    frame: int
    last_new: float | None
    witnesses: frozenset


class CaptureRate:
    """Measure final rounds on a single producer's monotonic observation clock."""

    WINDOW_SECONDS = 3.0
    MAX_AGE_SECONDS = 2 * WINDOW_SECONDS
    MIN_PERCENTILE_SAMPLES = 20
    MAX_PERCENTILE_SAMPLES = 4096

    def __init__(self):
        self._identity = None
        self._segment = None
        self._frame = self._last_new = None
        self._previous_end = None
        self._report = None
        self._battle_key = self._source_epoch = None
        self._clock_epoch = self._reset_candidate = None
        self._witnesses = ()
        self._pending_checkpoint = None

    @property
    def checkpoint(self):
        # The caller reads only after the worker stops. Copy witnesses once, never
        # on the hot path. Witness hashes are already part of the final snapshot.
        if self._battle_key and self._frame is not None and self._witnesses:
            return FrameCheckpoint(self._identity, self._frame, self._last_new, frozenset(self._witnesses))
        return None

    def restore(self, checkpoint):
        self._pending_checkpoint = checkpoint

    def _open_window(self, started):
        self._started = started
        self._rounds = self._failed = self._guard_failed = 0
        self._new = self._duplicates = self._late = 0
        self._retried = self._recovered = self._io_rounds = 0
        self._loop_ms = self._io_ms = 0.0
        self._durations = []

    def _begin(self, started, mode, policy, on_report):
        self._segment = uuid4().hex
        self._mode, self._policy = mode, policy
        self._open_window(started)
        self._report = dict(segmentId=self._segment, mode=mode, measuredAt=started,
                            seconds=0., effectiveHz=None, lastNewAt=self._last_new)
        if on_report is not None:
            on_report(self._report)

    def _seal(self, end, on_report):
        seconds = end - self._started
        if not self._rounds or seconds <= 0:
            return
        p95 = None
        if self.MIN_PERCENTILE_SAMPLES <= self._rounds <= self.MAX_PERCENTILE_SAMPLES:
            p95 = round(sorted(self._durations)[ceil(self._rounds * 0.95) - 1], 2)
        self._report = {
            'measuredAt': end, 'seconds': seconds, 'segmentId': self._segment,
            'mode': self._mode, 'rounds': self._rounds,
            'newFrames': self._new, 'lastNewAt': self._last_new,
            'duplicateFrames': self._duplicates, 'lateFrames': self._late,
            'retryRounds': self._retried, 'recoveredRounds': self._recovered,
            'failedRounds': self._failed, 'ioRounds': self._io_rounds,
            'sampleHz': round(self._rounds / seconds, 2),
            'effectiveHz': round(self._new / seconds, 2) if self._mode in ('running', 'combat') else None,
            'guardRejectedPercent': round(100 * self._guard_failed / self._rounds, 2),
            'latestAcceptedFrame': self._frame,
            'meanLoopMs': round(self._loop_ms / self._rounds, 2),
            'p95LoopMs': p95,
            'meanReadMs': round(self._io_ms / self._io_rounds, 2) if self._io_rounds else None,
        }
        if on_report is not None:
            on_report(self._report)
        self._open_window(end)

    def interrupt(self, on_report=None, *, observation_lost=True):
        """Finish at the last observed round. Keep the frame baseline for a verified rebind."""
        if self._segment is None:
            return
        self._seal(self._previous_end, on_report)
        if observation_lost and on_report is not None:
            on_report(None)
        self._report = self._segment = self._previous_end = self._reset_candidate = None

    def observe(self, snapshot, *, require_character, started, finished, on_report=None):
        epoch = snapshot.get('_history_epoch')
        if epoch != self._source_epoch:
            self._source_epoch, self._battle_key = epoch, None
        # A missing optional process fingerprint cannot establish a different battle.
        if snapshot.get('_history_identity'):
            self._battle_key = snapshot['_history_identity']
        io = snapshot.get('io_metrics') or {}
        # The pause keys and entity guard are independent reads. A failed final
        # round still covers running time when the battle is known to be playing.
        paused = snapshot.get('paused_snapshot') if snapshot.get('state') == BattleState.PLAYING else None
        identity = (epoch, self._battle_key)
        consistent = snapshot.get('frame_consistent') is True
        usable = bool(snapshot.get('ok') and (not require_character or snapshot.get('character_ok')))
        frame = snapshot.get('fixed_frame')
        accepted = consistent and usable and type(frame) is int and frame >= 0
        witnesses = snapshot.get('_history_witnesses') or ()
        saved = self._pending_checkpoint
        if saved is not None and accepted:
            self._pending_checkpoint = None
            if (snapshot.get('_history_identity') and identity == saved.identity and frame >= saved.frame
                    and not saved.witnesses.isdisjoint(witnesses)):
                self._identity, self._frame, self._last_new = identity, saved.frame, saved.last_new
        report = self.observe_round(
            identity, policy=(snapshot.get('policy_generation'), require_character),
            started=started, finished=finished, frame=frame,
            consistent=consistent, usable=usable,
            paused=paused, mode='finished' if snapshot.get('state') == BattleState.FINISHED else None,
            retried=bool(snapshot.get('frame_retries') or (snapshot.get('device_frame_attempts') or 0) > 1),
            io_ms=io.get('io_ms') if io.get('batches', 0) > 0 else None,
            on_report=on_report)
        if report is not None and accepted and frame == self._frame:
            self._witnesses = witnesses if snapshot.get('_history_identity') else ()
        return report

    def _confirmed_reset(self, epoch, clock, frame):
        # Device capture reads a guarded combat clock after the guarded entity branch.
        # Its epoch advances even on one backward sample. Require a second advancing
        # observation on that new epoch, still below the old accepted watermark.
        if epoch is None or self._frame is None or frame >= self._frame:
            self._clock_epoch, self._reset_candidate = epoch, None
            return False
        if epoch == self._clock_epoch or type(clock) is not int or not frame <= clock < self._frame:
            self._reset_candidate = None
            return False
        previous = self._reset_candidate
        self._reset_candidate = (epoch, clock, frame)
        return previous is not None and previous[0] == epoch and previous[1] < clock and previous[2] < frame

    def observe_round(self, identity, *, started, finished, frame, consistent, usable, paused,
                      policy=None, mode=None, frame_expected=True, retried=False, io_ms=None,
                      clock_epoch=None, clock_frame=None, on_report=None):
        if mode is None:
            mode = 'paused' if paused is True else 'running' if paused is False else 'unknown'
        if not (isfinite(started) and isfinite(finished) and 0 <= finished - started <= self.MAX_AGE_SECONDS):
            self.interrupt(on_report)
            return None
        accepted = bool(consistent and usable and type(frame) is int and frame >= 0)
        reset = identity != self._identity or (
            accepted and self._confirmed_reset(clock_epoch, clock_frame, frame))
        gap = self._previous_end is not None and not 0 <= started - self._previous_end <= self.MAX_AGE_SECONDS
        if self._segment is not None and (reset or gap or policy != self._policy or mode != self._mode):
            self.interrupt(on_report, observation_lost=gap)
        if reset:
            self._identity = identity
            self._witnesses = ()
            self._frame = self._last_new = self._reset_candidate = None
            self._clock_epoch = clock_epoch
        if self._segment is None:
            self._begin(started, mode, policy, on_report)
        self._previous_end = finished
        self._rounds += 1
        elapsed_ms = (finished - started) * 1000
        self._loop_ms += elapsed_ms
        if self._rounds <= self.MAX_PERCENTILE_SAMPLES:
            self._durations.append(elapsed_ms)
        if type(io_ms) in (int, float) and isfinite(io_ms) and io_ms >= 0:
            self._io_ms += io_ms
            self._io_rounds += 1
        self._retried += int(retried)
        self._recovered += int(retried and accepted)
        observed_frames = frame_expected and mode != 'finished'
        self._guard_failed += int(not consistent and observed_frames)
        if not accepted:
            self._failed += int(observed_frames)
        elif self._frame is None or frame > self._frame:
            self._frame = frame
            if mode in ('running', 'combat'):
                self._new += 1
                self._last_new = finished
        elif frame == self._frame:
            self._duplicates += 1
        else:
            self._late += 1
        if finished - self._started >= self.WINDOW_SECONDS:
            self._seal(finished, on_report)
        return self._report

    @classmethod
    def for_display(cls, report, now):
        if report is None or not 0 <= now - report['measuredAt'] <= cls.MAX_AGE_SECONDS:
            return None
        return {key: value for key, value in report.items() if key != 'measuredAt'}
