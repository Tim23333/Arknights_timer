"""Throughput of decoded business messages on a verified match transport."""
from collections.abc import Callable
from time import perf_counter
from uuid import uuid4


class HostMessageRate:
    """One writer under HostCapture's lock. Publish complete, elapsed-time windows."""

    WINDOW_SECONDS = 3.

    def __init__(self, publish: Callable, *, clock: Callable = perf_counter):
        self._publish = publish
        self._clock = clock
        self.latest = None
        self._segment = None
        self._mode = None
        self._start = 0.
        self._count = 0
        self._window_ticked = False
        self._last_message = None
        self._catch_up = False
        self.releasing_buffer = False

    def _emit(self, now: float, seconds: float, hz: float | None) -> None:
        self.latest = dict(measuredAt=now, seconds=seconds, messageHz=hz, messages=self._count if hz is not None else None,
                           segmentId=self._segment,
                           lastNewAt=self._last_message, mode=self._mode, catchUp=self._catch_up,
                           metricLabel='已解码业务消息')
        self._publish(self.latest)

    def _begin(self, mode: str, now: float, *, last_message: float | None = None) -> None:
        self._mode, self._segment = mode, uuid4().hex
        self._start, self._count, self._catch_up = now, 0, False
        self._window_ticked = False
        self._last_message = last_message
        self._emit(now, 0., None)

    def disconnect(self) -> None:
        if self._mode is not None:
            self._finish_observed_window(self._clock())
            self._mode = self.latest = None
            self._publish(None)

    def _finish_observed_window(self, now: float) -> None:
        # Decoder work alone does not establish listening time. Discard gaps
        # that span a whole missed window (e.g. system sleep).
        elapsed = now - self._start
        if self._mode == 'listening' and self._window_ticked and 0 < elapsed < 2 * self.WINDOW_SECONDS:
            self._emit(now, elapsed, self._count / elapsed)

    def observe(self, phase: int, *, complete: bool) -> None:
        now = self._clock()
        mode = {8: 'finished', 9: 'paused'}.get(phase, 'listening')
        if mode != self._mode:
            self._finish_observed_window(now)
            self._begin(mode, now, last_message=now if complete else None)
        if mode == 'listening' and complete:
            self._advance(now)
            self._count += 1
            self._catch_up |= self.releasing_buffer
        if complete:
            self._last_message = now

    def _advance(self, now: float) -> None:
        elapsed = now - self._start
        if elapsed >= 2 * self.WINDOW_SECONDS:
            # The worker missed a whole window (e.g. system sleep). No coverage
            # exists for that interval, including when the next packet is valid.
            self._begin(self._mode, now)
        elif elapsed >= self.WINDOW_SECONDS:
            self._emit(now, elapsed, self._count / elapsed if self._mode == 'listening' else None)
            self._start, self._count, self._catch_up = now, 0, False
            self._window_ticked = False

    def tick(self) -> None:
        if self._mode is not None:
            now = self._clock()
            self._advance(now)
            self._window_ticked = now > self._start
