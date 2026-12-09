"""Bridge catalog codes to user-visible bubbles.

Rules (docs/webui/ERRORS.md):
  * one bubble per code per cooldown window - a repeated failure never spams;
  * the bubble shows the public label; logs and panels carry the diagnostic code;
  * recovery is announced once, and only after an error-level code was shown.

The notifier is deliberately tiny and side-effect free: callers pass a code,
never a formatted string, so wording stays in the catalog.
"""
from __future__ import annotations

import time

from ..errors import spec_for
from ..event_scope import current_scope
from ..models.notifications import ToastModes

_SEMANTIC = {'error': 'error', 'warn': 'warn', 'info': 'info'}


def frame_jitter_only(code, sections=None):
    frame_code = 'CAPTURE.FRAME_INCONSISTENT'
    return code == frame_code or (code == 'CAPTURE.DETAIL_READ_FAILED' and bool(sections)
                                  and all(value == frame_code for value in sections.values()))


class ErrorNotifier:
    def __init__(self, toast, *, cooldown: float = 90.0, clock=time.monotonic,
                 key: str | None = None, title: str = '', modes: ToastModes | None = None) -> None:
        self.toast = toast
        self.cooldown = cooldown
        self._clock = clock
        self._last: dict[tuple[str, ToastModes | None], float] = {}
        self._active: tuple[str, ToastModes | None] | None = None
        self._modes = modes
        self._presentation = {'key': key, 'title': title} if key else {}

    def notify(self, code: str, *, modes: ToastModes | None = None) -> bool:
        """Show one short bubble for ``code``; returns whether it was shown.

        气泡文案规范（docs/webui/ERRORS.md）：一行、动词开头、只讲结论与动作。
        码、堆栈和处置细节留在面板、日志与诊断包里，不进入气泡。
        """
        spec = spec_for(code)
        # 等待状态和自动重试的详情故障留给诊断层。
        if (not spec.public or spec.severity == 'info' or self.toast is None
                or code == 'CAPTURE.DETAIL_READ_FAILED' or frame_jitter_only(code)):
            return False
        modes = modes or self._modes or (current_scope() or 'global',)
        event = code, modes
        now = self._clock()
        if now - self._last.get(event, float('-inf')) < self.cooldown:
            return False
        self.toast.show(spec.label, level=spec.severity,
                        semantic=_SEMANTIC.get(spec.severity, 'info'), code=code, modes=modes, **self._presentation)
        self._last[event] = now
        self._active = event
        return True

    def reset(self) -> None:
        """A new target or verified recovery starts a fresh fault episode."""
        self._active = None
        self._last.clear()

    def resolve(self, code: str | None = None) -> bool:
        """Announce recovery once; a warn/info code recovery stays silent."""
        if self._active is None:
            return False
        previous, modes = self._active
        if code is not None and code != previous:
            return False
        if spec_for(previous).severity != 'error' or self.toast is None:
            self.reset()
            return False
        self.toast.show('已恢复正常', level='info', semantic='success', modes=modes, **self._presentation)
        self.reset()
        return True
