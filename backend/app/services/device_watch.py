"""Emulator readiness: absence is a wait state, not a failure.

Timeline is frequently started before the emulator. Treating that as
``read_failed`` is misleading, so an absence starts a bounded listening window:
for three minutes we keep a cheap presence probe running (``adb get-state`` plus
one ``connect`` attempt - never ``adb root``, which would restart adbd and break
a sibling engine) and report a waiting state with the remaining seconds. Only
after the window expires does absence become an actionable error.

Non-absence failures (missing binary, layout mismatch, read errors) never open
the window; they keep their own code and retry cadence.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from time import monotonic

WINDOW_SECONDS = 180.0
LISTEN_POLL_SECONDS = 2.0
RETRY_SECONDS = 20.0

# Messages produced by memcore/adb when the emulator (or its TCP endpoint) is
# simply not there yet. Order does not matter; matching is substring/case-free.
ABSENT_MARKERS = (
    '不在线', '未发现在线', 'no devices', 'offline', 'unauthorized',
    'cannot connect', '积极拒绝', 'connection refused', 'device offline',
    'failed to connect',
)


def looks_absent(message: str | None) -> bool:
    """True when the failure means "the emulator is not up yet"."""
    text = (message or '').lower()
    return (any(marker in text for marker in ABSENT_MARKERS)
            or bool(re.search(r"\bdevice(?: ['\"][^'\"]+['\"])? not found\b", text)))


@dataclass(frozen=True)
class WatchStatus:
    listening: bool
    remaining: float
    expired: bool
    engaged: bool

    @property
    def seconds_left(self) -> int:
        return max(0, int(self.remaining + 0.5))


class EmulatorWatch:
    """Bounded presence window shared by the capture loops and the UI."""

    def __init__(self, window: float = WINDOW_SECONDS, clock=monotonic) -> None:
        self.window = float(window)
        self._clock = clock
        self._started: float | None = None

    @property
    def active(self) -> bool:
        """True only while the window is still open (expiry closes it)."""
        return self.status().listening

    def status(self, now: float | None = None) -> WatchStatus:
        moment = self._clock() if now is None else now
        if self._started is None:
            return WatchStatus(False, 0.0, False, False)
        remaining = self.window - (moment - self._started)
        if remaining <= 0:
            return WatchStatus(False, 0.0, True, True)
        return WatchStatus(True, remaining, False, True)

    def observe_failure(self, message: str | None,
                        now: float | None = None) -> WatchStatus:
        """Record a failure; only absence opens or continues the window.

        非缺席错误（缺 Root、布局不匹配、读失败）绝不能沿用仍打开的窗口，
        否则会被误报成"等待模拟器启动"，把真正的原因藏掉。
        """
        if not looks_absent(message):
            engaged = self._started is not None
            self._started = None
            return WatchStatus(False, 0.0, False, engaged)
        moment = self._clock() if now is None else now
        if self._started is None:
            self._started = moment
        return self.status(moment)

    def observe_success(self) -> None:
        self._started = None

    def poll_delay(self, now: float | None = None) -> float:
        status = self.status(now)
        if status.listening:
            return min(LISTEN_POLL_SECONDS, max(0.5, status.remaining))
        return RETRY_SECONDS
