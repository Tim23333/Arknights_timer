"""Validate and record allowlisted loopback diagnostics."""
import logging
import re

from ..errors import spec_for
from ..event_scope import valid_scope

_LOG = logging.getLogger(__name__)
_UI_EVENTS = {
    "ui.preference_unavailable": "UI.PREFERENCE_UNAVAILABLE",
    "ui.asset_unavailable": "UI.ASSET_UNAVAILABLE",
    "ui.request_failed": "UI.REQUEST_FAILED",
    "ui.action_failed": "UI.ACTION_FAILED",
    "ui.export_failed": "UI.EXPORT_FAILED",
}
_DESKTOP_ACTIONS = {
    "UI.DESKTOP_BACKEND_FAILED": {"start", "shutdown", "exit"},
    "UI.DESKTOP_WINDOW_FAILED": {"load", "renderer", "renderer-reload", "external", "mini", "pick-adb", "floating-note"},
    "UI.DESKTOP_DATA_FAILED": {"open", "notes", "verify"},
    "UI.DESKTOP_DEPENDENCY_FAILED": {"npcap-detect", "npcap-install"},
    "STORAGE.MIGRATION_FAILED": {"migrate"},
    "STORAGE.WRITE_FAILED": {"profile", "cleanup", "floating-note-position", "workbench-zoom"},
}
# Keep Node diagnostics bounded to public, portable error names.
_SYSTEM_CODES = frozenset("""
    EADDRINUSE EPERM ENOENT EACCES ENOSPC EBUSY EEXIST ENOTDIR EISDIR EIO
    EMFILE ENFILE EROFS EXDEV ENOTEMPTY ETIMEDOUT ECONNRESET ECONNREFUSED EPIPE
    ESRCH ENAMETOOLONG EINVAL ELOOP
""".split())
_FRAME = re.compile(r"[a-zA-Z0-9_-]{1,64}\.(?:mjs|js):[0-9]{1,8}:[0-9]{1,8}")
_GARRISON_FALLBACK_FIELDS = {
    'garrison.assist.display_fallback': {'count': '协防次数', 'pair': '协防击杀归属'},
    'garrison.settlement.display_fallback': {'leaks': '漏怪', 'power': '漏怪战力', 'hp': '结算扣血'},
}


def _record_settlement_fallback(body: dict, labels: dict[str, str]) -> None:
    field, session, rounds = body.get('field'), body.get('session'), body.get('rounds')
    if (body.keys() - {'event', 'field', 'session', 'rounds'} or not isinstance(field, str) or field not in labels
            or ('session' in body and not (isinstance(session, str) and re.fullmatch('[a-f0-9]{32}', session)))
            or not isinstance(rounds, dict) or not 1 <= len(rounds) <= 24):
        raise ValueError('卫戍结算显示诊断无效')
    valid_seats = range(1, 5)
    codes = ({10 * killer + owner for killer in valid_seats for owner in valid_seats if killer != owner}
             if field == 'pair' else set(valid_seats))
    for number, values in rounds.items():
        if (not isinstance(number, str) or not re.fullmatch('[1-9][0-9]?', number)
                or not isinstance(values, list) or not 1 <= len(values) <= len(codes)
                or any(type(value) is not int or value not in codes for value in values)
                or len(set(values)) != len(values)):
            raise ValueError('卫戍回合或席位无效')
    details = []
    for number in sorted(rounds, key=int):
        values = sorted(rounds[number])
        seats = ((f'{pair // 10}→{pair % 10}' for pair in values) if field == 'pair' else map(str, values))
        details.append(f"第 {number} 回合席位 {'、'.join(seats)}")
    _LOG.info('%s证据不足，界面显示 —，实际值未知（战报 %s）%s',
              labels[field], session or '未提供标识', '，'.join(details),
              extra={'evt': body['event'], 'scope': 'garrison'})


def record_client_event(body: dict) -> None:
    event = body.get("event")
    if not isinstance(event, str):
        raise ValueError("诊断事件无效")
    if labels := _GARRISON_FALLBACK_FIELDS.get(event):
        _record_settlement_fallback(body, labels)
        return
    allowed = {"event", "stack", "scope"}
    action = None
    scope = valid_scope(body.get("scope"))
    if "scope" in body and scope is None:
        raise ValueError("诊断事件所属区间无效")
    if event == "desktop.failure":
        code, action = body.get("code"), body.get("action")
        allowed.update(("action", "code", "systemCode"))
        if "systemCode" in body and (not isinstance(body["systemCode"], str) or body["systemCode"] not in _SYSTEM_CODES):
            raise ValueError("桌面系统错误码无效")
        if not isinstance(code, str) or not isinstance(action, str) or action not in _DESKTOP_ACTIONS.get(code, ()):
            raise ValueError("桌面诊断操作无效")
        event = "desktop." + action
        scope = 'global'
    elif event in _UI_EVENTS:
        code = _UI_EVENTS[event]
    else:
        raise ValueError("未知的诊断事件")
    if body.keys() - allowed:
        raise ValueError("诊断事件字段无效")
    stack = body.get("stack", "")
    if not isinstance(stack, str) or len(stack) > 1000:
        raise ValueError("诊断调用栈无效")
    frames = stack.splitlines()
    if len(frames) > 12 or any(not _FRAME.fullmatch(frame) for frame in frames):
        raise ValueError("诊断调用栈格式无效")
    spec = spec_for(code)
    # A lifecycle notification without an exception has no originating stack.
    level = logging.ERROR if spec.severity == "error" and frames and event != "desktop.renderer-reload" else logging.WARNING
    _LOG.log(level, spec.label, extra={"code": code, "evt": event,
                                       "scope": scope,
                                       "action": action,
                                       "systemCode": body.get("systemCode"),
                                       "remote_stack": "\n".join(frames) if level == logging.ERROR else None})
