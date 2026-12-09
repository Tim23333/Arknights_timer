"""Typed Timeline errors and their immutable codes.

Design constraints (see docs/webui/ERRORS.md):
  * ``TimelineError`` derives from ``RuntimeError`` so existing broad handlers
    keep catching it while new code inspects ``.code`` instead of the message;
  * a code is always registered in the catalog - raising an unregistered code is
    a programming error and fails fast in development;
  * the message is for humans; ``code`` is for machines. Never branch on text.
"""
from __future__ import annotations

import errno
import math
import sqlite3

from ..event_scope import EventScope, current_scope, valid_scope
from .catalog import BY_CODE, SPECS, code_for_reason, spec_for
from .specs import DOMAINS, LEVELS, STATES, ErrorSpec

__all__ = [
    'BY_CODE', 'SPECS', 'DOMAINS', 'LEVELS', 'STATES', 'ErrorSpec',
    'TimelineError', 'DeviceError', 'EngineError', 'CaptureError',
    'ContractError', 'DataError', 'StorageError', 'UiError',
    'code_for_reason', 'spec_for', 'is_timeline_error', 'code_of', 'scope_of', 'storage_is_full',
]


def _clean_context(context: dict) -> dict:
    """Keep context bounded and printable; drop empty values."""
    cleaned: dict[str, object] = {}
    for key, value in context.items():
        if len(cleaned) >= 32:
            break
        if value is None:
            continue
        if isinstance(value, str):
            value = value[:200]
        elif isinstance(value, int):
            if value.bit_length() > 256:
                value = '<int>'
        elif isinstance(value, float):
            if not math.isfinite(value):
                value = str(value)
        else:
            # Context can cross the JSON boundary. Never materialize a whole
            # container or call an arbitrary object's __str__ while handling an error.
            value = f'<{type(value).__name__[:80]}>'
        cleaned[key[:40]] = value
    return cleaned


class TimelineError(RuntimeError):
    """Base class carrying a stable code plus bounded diagnostic context."""

    domain: str | None = None

    def __init__(self, code: str, message: str | None = None, *, scope: EventScope | None = None, **context) -> None:
        spec = spec_for(code)
        if self.domain is not None and spec.domain != self.domain:
            raise ValueError(f'{code} belongs to {spec.domain}, not {self.domain}')
        self.code = code
        self.scope = valid_scope(scope) or current_scope()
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
                'message': self.message, 'context': dict(self.context),
                **({'scope': self.scope} if self.scope else {})}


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


def storage_is_full(exc: BaseException) -> bool:
    """Recognize native capacity failures, including explicit storage wrappers."""
    for _ in range(8):
        if isinstance(exc, OSError) and (exc.errno in {errno.ENOSPC, getattr(errno, 'EDQUOT', -1)}
                                         or getattr(exc, 'winerror', None) in (39, 112)):
            return True
        if isinstance(exc, sqlite3.Error) and (getattr(exc, 'sqlite_errorcode', 0) or 0) & 0xff == sqlite3.SQLITE_FULL:
            return True
        if not isinstance(exc, StorageError) or exc.__cause__ is None:
            break
        exc = exc.__cause__
    return False


def code_of(exc: BaseException, default: str | None = None) -> str | None:
    """Best-effort code for an arbitrary exception at a process boundary."""
    if isinstance(exc, TimelineError):
        return exc.code
    return default


def scope_of(exc: BaseException | None) -> EventScope | None:
    return exc.scope if isinstance(exc, TimelineError) else None
