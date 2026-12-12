"""Feature ownership carried by a diagnostic event, independent of its error code."""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal, cast

EventScope = Literal['global', 'overview', 'garrison', 'roguelike']
EVENT_SCOPES = frozenset(('global', 'overview', 'garrison', 'roguelike'))
SCOPE_LABELS = {'global': '全局', 'overview': '通用', 'garrison': '卫戍', 'roguelike': '肉鸽'}
_current: ContextVar[EventScope | None] = ContextVar('event_scope', default=None)


def valid_scope(value: object) -> EventScope | None:
    return cast(EventScope, value) if isinstance(value, str) and value in EVENT_SCOPES else None


def current_scope() -> EventScope | None:
    return _current.get()


@contextmanager
def event_scope(scope: EventScope | None):
    token = _current.set(scope)
    try:
        yield
    finally:
        _current.reset(token)


def producer_scope(event: str) -> EventScope | None:
    if event.startswith(('garrison.', 'webui.garrison.')):
        return 'garrison'
    if event.startswith(('roguelike.', 'capture.pc.roguelike.')):
        return 'roguelike'
    if event.startswith(('runtime.addressing.', 'runtime.rng.', 'runtime.lifecycle.', 'capture.emulator.')):
        return 'overview'
    if event.startswith(('desktop.', 'diagnostics.', 'webui.logs.', 'webui.ui.', 'webui.docs.',
                         'webui.pet.', 'webui.background.', 'webui.resources.', 'storage.log_', 'ws.', 'log.websockets.')):
        return 'global'
    if event in ('app.start', 'capture.source_changed', 'app.log_retention'):
        return 'global'
    return None


def command_scope(action: str, params: dict) -> EventScope:
    if action.startswith('garrison-') or (action == 'capture-engine' and params.get('engine') == 'garrison'):
        return 'garrison'
    if action in ('auto-address-once', 'full-refresh'):
        return 'overview'
    if action in ('detail', 'precision', 'stage-export', 'cache', 'timer', 'mini') or action.startswith(
        ('enemy-', 'character-', 'deploy-', 'rng-')
    ):
        return 'roguelike' if params.get('eventScope') == 'roguelike' else 'overview'
    return 'global'
