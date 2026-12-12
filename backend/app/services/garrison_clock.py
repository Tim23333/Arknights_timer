"""Publish only verified PC garrison clock samples on a lightweight worker."""
import logging
from dataclasses import dataclass
from math import isfinite
from threading import Condition, Thread
from time import monotonic, sleep
from typing import Callable

from core.pc.pc_battle import InconsistentPcFrame, NoPcBattle, UnsupportedPcLayout
from core.pc.pc_domains import PcReadError
from core.emulator.stage_global_state.memory import ReadFailure

from .garrison_events import source_frame


_LOG = logging.getLogger(__name__)
_PERIOD = 1 / 60
_DEADLINE = .25


@dataclass(frozen=True)
class ClockTarget:
    owner: tuple
    guard: str
    session: str
    epoch: int


class PcGarrisonClock:
    def __init__(self, read: Callable, owner: Callable, publish: Callable) -> None:
        self._read, self._owner, self._publish = read, owner, publish
        self._condition = Condition()
        self._target = self._thread = None
        self._closed = self._current = False
        self._generation = 0
        self._frame = -1

    def synchronize(self, owner: tuple, guard: str | None, view: dict) -> dict:
        frame = source_frame(view.get('battleClock'))
        if not guard or frame is None or view.get('finished') is True:
            self.bind(None)
            return view
        target = ClockTarget(owner, guard, view['captureSessionId'], view['_clockEpoch'])
        return {**view, 'clockGeneration': self.bind(target, frame)}

    def bind(self, target: ClockTarget | None, frame: int = -1) -> int:
        with self._condition:
            if self._closed or self._target == target:
                return self._generation
            if self._target is not None:
                self._publish(None)
            self._target, self._frame, self._current = target, frame, False
            self._generation += 1
            if target is not None and self._thread is None:
                self._thread = Thread(target=self._run, name='pc-garrison-clock', daemon=True)
                self._thread.start()
            self._condition.notify_all()
            return self._generation

    def _run(self) -> None:
        unexpected = False
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._target is not None)
                if self._closed:
                    return
                target = self._target
            started = monotonic()
            try:
                value = self._read(target.owner, target.guard)
                unexpected = False
            except (NoPcBattle, InconsistentPcFrame, UnsupportedPcLayout, PcReadError, ReadFailure, OSError):
                value = None
            except Exception:
                if not unexpected:
                    _LOG.exception('卫戍时钟采样失败', extra={'evt': 'garrison.pc.clock_failed'})
                unexpected = True
                value = None
            with self._condition:
                if self._closed:
                    return
                if self._target is not target:
                    continue
                if self._owner() != target.owner or monotonic() - started > _DEADLINE:
                    value = None
                self._complete(target, value)
            # Windows uses the high-resolution timer for sleep, as for the general clock.
            sleep(max(0., started + _PERIOD - monotonic()))

    def _complete(self, target: ClockTarget, value: dict | None) -> None:
        frame = source_frame(value)
        seconds = (value or {}).get('seconds')
        if (frame is None or frame < self._frame or type(seconds) not in (float, int)
                or not isfinite(seconds) or seconds < 0):
            if self._current:
                self._publish(None)
                self._current = False
            return
        if frame == self._frame and self._current:
            return
        self._frame, self._current = frame, True
        self._publish({'clockGeneration': self._generation, 'captureSessionId': target.session,
                       'battleClock': {'sourceFrame': frame, 'seconds': seconds}})

    def close(self) -> bool:
        self.bind(None)
        with self._condition:
            self._closed = True
            self._condition.notify_all()
            return self._thread is None or not self._thread.is_alive()
