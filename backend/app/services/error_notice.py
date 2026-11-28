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

_SEMANTIC = {'error': 'error', 'warn': 'warn', 'info': 'info'}


class ErrorNotifier:
    def __init__(self, toast, *, cooldown: float = 90.0, clock=time.monotonic,
                 key: str | None = None, title: str = '') -> None:
        self.toast = toast
        self.cooldown = cooldown
        self._clock = clock
        self._last: dict[str, float] = {}
        self._active: str | None = None
        self._presentation = {'key': key, 'title': title} if key else {}

    def notify(self, code: str, *, identify: bool = False) -> bool:
        """Show one short bubble for ``code``; returns whether it was shown.

        气泡文案规范（docs/webui/ERRORS.md）：一行、动词开头、只讲结论与动作。
        码、堆栈和处置细节留在面板、日志与诊断包里，不进入气泡。
        """
        spec = spec_for(code)
        # info 级只是状态（等待对局、载入中），不进气泡；气泡只报需要用户注意的事。
        if not spec.public or spec.severity == 'info' or self.toast is None:
            return False
        now = self._clock()
        if now - self._last.get(code, float('-inf')) < self.cooldown:
            return False
        presentation = {**self._presentation, 'code': code} if identify else self._presentation
        self.toast.show(spec.label, level=spec.severity,
                        semantic=_SEMANTIC.get(spec.severity, 'info'), **presentation)
        self._last[code] = now
        self._active = code
        return True

    def reset(self) -> None:
        """A new target or verified recovery starts a fresh fault episode."""
        self._active = None
        self._last.clear()

    def resolve(self, code: str | None = None) -> bool:
        """Announce recovery once; a warn/info code recovery stays silent."""
        previous = self._active
        if previous is None or (code is not None and code != previous):
            return False
        if spec_for(previous).severity != 'error' or self.toast is None:
            self.reset()
            return False
        self.toast.show('已恢复正常', level='info',
                        semantic='success', **self._presentation)
        self.reset()
        return True
