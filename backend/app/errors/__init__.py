"""Typed Timeline errors and their immutable codes.

Design constraints (see docs/webui/ERRORS.md):
  * ``TimelineError`` derives from ``RuntimeError`` so existing broad handlers
    keep catching it while new code inspects ``.code`` instead of the message;
  * a code is always registered in the catalog - raising an unregistered code is
    a programming error and fails fast in development;
  * the message is for humans; ``code`` is for machines. Never branch on text.
"""
from __future__ import annotations

from .catalog import BY_CODE, SPECS, code_for_reason, spec_for
from .specs import DOMAINS, LEVELS, STATES, ErrorSpec

__all__ = [
    'BY_CODE', 'SPECS', 'DOMAINS', 'LEVELS', 'STATES', 'ErrorSpec',
    'TimelineError', 'DeviceError', 'EngineError', 'CaptureError',
    'ContractError', 'DataError', 'StorageError', 'UiError',
    'code_for_reason', 'spec_for', 'is_timeline_error', 'code_of',
]


def _clean_context(context: dict) -> dict:
    """Keep context bounded and printable; drop empty values."""
    cleaned: dict[str, object] = {}
    for key, value in context.items():
        if value is None:
            continue
        text = value if isinstance(value, (int, float, bool)) else str(value)
        cleaned[str(key)[:40]] = text[:200] if isinstance(text, str) else text
    return cleaned


class TimelineError(RuntimeError):
    """Base class carrying a stable code plus bounded diagnostic context."""

    domain: str | None = None

    def __init__(self, code: str, message: str | None = None, **context) -> None:
        spec = spec_for(code)
        if self.domain is not None and spec.domain != self.domain:
            raise ValueError(f'{code} belongs to {spec.domain}, not {self.domain}')
        self.code = code
        self.spec = spec
        self.message = message or spec.label
        self.context = _clean_context(context)
        super().__init__(f'[{code}] {self.message}')

    @property
    def state(self) -> str:
        return self.spec.state

    @property
    def retryable(self) -> bool:
        return self.spec.retryable

    def to_record(self) -> dict:
        return {'code': self.code, 'domain': self.spec.domain,
                'severity': self.spec.severity, 'state': self.spec.state,
                'message': self.message, 'context': dict(self.context)}


class DeviceError(TimelineError):
    domain = 'adb'


class EngineError(TimelineError):
    domain = 'engine'


class CaptureError(TimelineError):
    domain = 'capture'


class ContractError(TimelineError):
    domain = 'contract'


class DataError(TimelineError):
    domain = 'data'


class StorageError(TimelineError):
    domain = 'storage'


class UiError(TimelineError):
    domain = 'ui'


def is_timeline_error(exc: BaseException) -> bool:
    return isinstance(exc, TimelineError)


def code_of(exc: BaseException, default: str | None = None) -> str | None:
    """Best-effort code for an arbitrary exception at a process boundary."""
    if isinstance(exc, TimelineError):
        return exc.code
    return default
