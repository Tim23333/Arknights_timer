"""Notification queue and subscriptions shared by every backend service."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import threading
import time
from typing import Optional

from ..event_scope import EVENT_SCOPES, EventScope, current_scope

TOAST_DURATION_MS = 30000
MAX_TOASTS = 5
ToastModes = tuple[EventScope, ...]
GLOBAL_TOAST_MODES: ToastModes = ("global",)
OVERVIEW_TOAST_MODES: ToastModes = ("overview",)
GARRISON_TOAST_MODES: ToastModes = ("garrison",)
ROGUELIKE_TOAST_MODES: ToastModes = ("roguelike",)

# SLF4J 五级信息分类；level 决定展示时长
LEVELS = ("trace", "debug", "info", "warn", "error")
DEFAULT_LEVEL = "info"

# 每档默认展示时长（ms）；可被 ToastManager(options=...) 覆盖
DEFAULT_DURATIONS_MS = {
    "trace": 5000,
    "debug": 6000,
    "info": 8000,
    "warn": 10000,
    "error": 15000,
}


@dataclass
class ToastQueueItem:
    """一条待显示/显示中的气泡。seq 用于稳定排序与去重。

    level: SLF4J 五档之一，决定展示时长（duration 未显式给时按它查表）。
    semantic: 独立语义值（如 success/error），决定气泡样式；空串走 level 默认样式。
    duration: 展示毫秒数；None 表示在 show() 内按 level 解析。
    """

    seq: int
    text: str
    title: str = ""
    level: str = DEFAULT_LEVEL
    semantic: str = ""
    duration: Optional[int] = None
    widget: Optional[object] = None
    key: str | None = None
    expires_at: int | None = None
    code: str | None = None
    modes: ToastModes = GLOBAL_TOAST_MODES


class ToastQueue:
    """FIFO 气泡队列；超过容量时淘汰最旧条目。"""

    def __init__(self, max_toasts: int = MAX_TOASTS) -> None:
        self._max = max_toasts
        self._items: list[ToastQueueItem] = []
        self._next_seq = 0

    @property
    def items(self) -> list[ToastQueueItem]:
        return list(self._items)

    def push(self, item: ToastQueueItem | None) -> None:
        if item is None:
            return
        item.seq = item.seq or self._next_seq
        self._next_seq = max(self._next_seq, item.seq + 1)
        if item.key:
            for index, existing in enumerate(self._items):
                if existing.key == item.key:
                    self._items[index] = item
                    return
        self._items.append(item)
        if len(self._items) > self._max:
            self._items.pop(0)

    def remove(self, item: ToastQueueItem) -> None:
        if item in self._items:
            self._items.remove(item)

    def reflow(self) -> list[int]:
        """返回每个条目按序的纵向偏移；越新越靠下。"""
        return [index for index in range(len(self._items))]


class ToastManager:
    """线程安全的气泡队列与通知发布入口。

    Electron 通过订阅接口消费同一份通知。

    options: 可选配置 dict：
      - enabled: bool，总开关；False 时 show() 返回 None 且不排队。
      - duration_ms: dict[level, int]，每档展示时长（ms），缺省回退 DEFAULT_DURATIONS_MS。
    """

    def __init__(
        self,
        max_toasts: int = MAX_TOASTS,
        options: Optional[dict] = None,
    ) -> None:
        self._queue = ToastQueue(max_toasts=max_toasts)
        self._lock = threading.RLock()
        self._seq = 0
        self._listeners = []
        opts = options or {}
        self._enabled = bool(opts.get("enabled", True))
        durations = opts.get("duration_ms") or {}
        self._durations = {**DEFAULT_DURATIONS_MS, **durations}

    def update_options(self, options: Optional[dict]) -> None:
        """运行时更新配置（enabled 总开关 + duration_ms 分档时长）。"""
        opts = options or {}
        with self._lock:
            self._enabled = bool(opts.get("enabled", True))
            durations = opts.get("duration_ms") or {}
            self._durations = {**DEFAULT_DURATIONS_MS, **durations}

    def subscribe(self, listener, *, replay_keyed: bool = False):
        """订阅实际允许展示的气泡事件，返回取消订阅函数。"""
        with self._lock:
            self._listeners.append(listener)
            if replay_keyed and self._enabled:
                now = time.time_ns() // 1_000_000
                for item in sorted(self._queue.items, key=lambda entry: entry.seq):
                    if item.key and item.expires_at > now:
                        listener(item)

        def unsubscribe():
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return unsubscribe

    def show(
        self,
        text: str,
        level: str = DEFAULT_LEVEL,
        semantic: str = "",
        title: str = "",
        duration: Optional[int] = None,
        *,
        key: str | None = None,
        code: str | None = None,
        modes: ToastModes | None = None,
    ) -> Optional[ToastQueueItem]:
        """弹出一条气泡。总开关关闭时返回 None 且不排队。

        duration 显式传则覆盖；None 按 level 查 options.duration_ms（缺省回退默认档）。
        """
        if modes is None:
            modes = (current_scope() or 'global',)
        if len(modes) != 1 or modes[0] not in EVENT_SCOPES:
            raise ValueError("每条气泡需要一个有效的所属区间")
        with self._lock:
            if not self._enabled:
                return None
            if duration is None:
                duration = self._durations.get(
                    level, DEFAULT_DURATIONS_MS.get(level, TOAST_DURATION_MS)
                )
            self._seq += 1
            item = ToastQueueItem(
                seq=self._seq,
                text=text,
                level=level,
                semantic=semantic,
                title=title,
                duration=duration,
                key=key,
                code=code,
                modes=tuple(modes),
                expires_at=time.time_ns() // 1_000_000 + duration,
            )
            self._queue.push(item)
            for listener in tuple(self._listeners):
                try:
                    listener(item)
                except Exception:
                    logging.getLogger(__name__).exception("Toast subscriber failed")
        self._on_changed()
        return item

    def dismiss(self, item: ToastQueueItem) -> None:
        with self._lock:
            self._queue.remove(item)
        self._on_changed()

    def clear(self) -> None:
        with self._lock:
            self._queue = ToastQueue(max_toasts=self._queue._max)
        self._on_changed()

    @property
    def items(self) -> list[ToastQueueItem]:
        with self._lock:
            return self._queue.items

    def _on_changed(self) -> None:
        pass
