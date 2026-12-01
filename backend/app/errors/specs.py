"""Error specification primitives shared by the catalog and the log pipeline.

The catalog is the single source of truth: user-facing labels, collection state
mapping and the runbook anchor all live next to the immutable code. Callers pass
codes, never formatted sentences, so aggregation never depends on wording.
"""
from __future__ import annotations

from dataclasses import dataclass, field

DOMAINS = ('adb', 'engine', 'capture', 'contract', 'storage', 'data', 'ui')
STATES = ('ok', 'waiting', 'unavailable', 'not_collected', 'historical')
LEVELS = ('trace', 'debug', 'info', 'warn', 'error')


@dataclass(frozen=True)
class ErrorSpec:
    """Immutable description of one failure mode.

    ``code`` is never renamed or reused. ``label``/``hint`` may be reworded
    freely because they are only rendered, never matched on.
    """

    code: str
    domain: str
    severity: str
    state: str
    label: str
    retryable: bool = True
    action: str | None = None
    hint: str | None = None
    public: bool = False
    docs: str | None = None
    aliases: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.domain not in DOMAINS:
            raise ValueError(f'unknown error domain: {self.domain}')
        if self.severity not in LEVELS:
            raise ValueError(f'unknown severity: {self.severity}')
        if self.state not in STATES:
            raise ValueError(f'unknown collection state: {self.state}')
        if '.' not in self.code or not self.code.split('.')[0].isupper():
            raise ValueError(f'code must look like DOMAIN.KIND: {self.code}')
        if self.public and not (self.label and self.action):
            raise ValueError(f'public code needs label and action: {self.code}')
