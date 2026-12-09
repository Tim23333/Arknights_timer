"""The loopback boundary accepts known events and bounded JS source locations only."""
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
    "UI.DESKTOP_WINDOW_FAILED": {"load", "renderer", "renderer-reload", "external", "mini", "pick-adb"},
    "UI.DESKTOP_DATA_FAILED": {"open", "notes", "verify"},
    "UI.DESKTOP_DEPENDENCY_FAILED": {"npcap-detect", "npcap-install"},
    "STORAGE.MIGRATION_FAILED": {"migrate"},
    "STORAGE.WRITE_FAILED": {"profile", "cleanup"},
}
# Keep Node diagnostics bounded to public, portable error names.
_SYSTEM_CODES = frozenset("""
    EADDRINUSE EPERM ENOENT EACCES ENOSPC EBUSY EEXIST ENOTDIR EISDIR EIO
    EMFILE ENFILE EROFS EXDEV ENOTEMPTY ETIMEDOUT ECONNRESET ECONNREFUSED EPIPE
    ESRCH ENAMETOOLONG EINVAL ELOOP
""".split())
_FRAME = re.compile(r"[a-zA-Z0-9_-]{1,64}\.(?:mjs|js):[0-9]{1,8}:[0-9]{1,8}")


def record_client_event(body: dict) -> None:
    event = body.get("event")
    if not isinstance(event, str):
        raise ValueError("诊断事件无效")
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
