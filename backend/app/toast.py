from __future__ import annotations
from typing import Optional
"""Stable notification imports for existing Python integrations."""
from .models.notifications import (
    TOAST_DURATION_MS, MAX_TOASTS, LEVELS, DEFAULT_LEVEL, DEFAULT_DURATIONS_MS,
    ToastQueue, ToastQueueItem, ToastManager,
)
# Keep the time module shared with legacy injected clocks in Python clients.
from .models.notifications import time

try:  # Qt 部件仅在 GUI 环境可用；无 Qt 时保留纯逻辑 ToastManager。
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtWidgets import (
        QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
    )

    class _ToastWidget(QFrame):
        """单个气泡：右上角、置顶、按 level 时长自动关、红叉手动关。"""

        def __init__(
            self,
            parent: QWidget,
            manager: "ToastManagerQt",
            item: ToastQueueItem,
        ) -> None:
            super().__init__(parent)
            self._manager = manager
            self._item = item
            # 作为主窗口的子部件显示（不设 Qt.Tool / FramelessWindowHint），
            # 这样气泡天然局限在主窗口内、随窗口移动。仅置顶保证可见。
            self.setWindowFlags(Qt.WindowType.Widget
                                | Qt.WindowType.WindowStaysOnTopHint)
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            self.setStyleSheet(self._style(item.semantic, item.level))
            lay = QHBoxLayout(self)
            lay.setContentsMargins(10, 8, 10, 8)
            col = QVBoxLayout()
            if item.title:
                title = QLabel(item.title)
                title.setStyleSheet("font-weight:bold; color:white;")
                col.addWidget(title)
            body = QLabel(item.text)
            body.setWordWrap(True)
            body.setStyleSheet("color:white;")
            col.addWidget(body)
            lay.addLayout(col, 1)
            close_btn = QPushButton("✕")
            close_btn.setObjectName("toastCloseBtn")
            close_btn.setFixedSize(18, 18)
            # 用 objectName 选择器提升特异性，覆盖主窗口全局 QPushButton 样式
            close_btn.setStyleSheet(
                "QPushButton#toastCloseBtn { color:white; background:transparent; "
                "border:none; border-radius:0; padding:0; font-weight:bold; "
                "font-size:14px; }"
                "QPushButton#toastCloseBtn:hover { color:#ff6b6b; }")
            close_btn.clicked.connect(self._on_close)
            lay.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignTop)
            self.adjustSize()
            self._timer = QTimer(self)
            self._timer.setSingleShot(True)
            self._timer.timeout.connect(self._on_close)
            self._timer.start(item.duration or TOAST_DURATION_MS)

        @staticmethod
        def _style(semantic: str, level: str) -> str:
            """气泡底色：优先按 semantic 语义取色，其次按 level 默认取色。"""
            semantic_colors = {
                "success": "rgba(40, 110, 60, 0.92)",
                "error": "rgba(160, 50, 50, 0.94)",
                "info": "rgba(40, 40, 40, 0.92)",
            }
            level_colors = {
                "trace": "rgba(60, 60, 60, 0.92)",
                "debug": "rgba(60, 70, 80, 0.92)",
                "info": "rgba(40, 40, 40, 0.92)",
                "warn": "rgba(140, 110, 40, 0.92)",
                "error": "rgba(160, 50, 50, 0.94)",
            }
            bg = semantic_colors.get(semantic)
            if bg is None:
                bg = level_colors.get(level, level_colors["info"])
            return (
                "QFrame { background: %s; border-radius: 8px; "
                "border: 1px solid rgba(255,255,255,0.25); }" % bg)

        def _on_close(self) -> None:
            self._manager.dismiss(self._item)

    class ToastManagerQt(ToastManager):
        """挂到主窗口右上角、管理多个 ToastWidget 的 Qt 实现。"""

        def __init__(
            self,
            parent: QWidget,
            max_toasts: int = MAX_TOASTS,
            options: Optional[dict] = None,
        ) -> None:
            super().__init__(max_toasts=max_toasts, options=options)
            self._parent = parent
            self._widgets: list[_ToastWidget] = []

        def _on_changed(self) -> None:
            # 与队列同步部件生命周期，并重新排布。
            self._widgets = [
                w for w in self._widgets if w._item in self._queue.items]
            for item in self._queue.items:
                if item.widget is None:
                    widget = _ToastWidget(self._parent, self, item)
                    item.widget = widget
                    self._widgets.append(widget)
                    widget.show()
            self._reflow()

        def _reflow(self) -> None:
            for index, widget in enumerate(self._widgets):
                widget.adjustSize()
                # 右上角，从上往下堆叠（后到的往下排）。
                x = self._parent.width() - widget.width() - 16
                y = 16 + index * (widget.height() + 8)
                widget.move(x, y)

        def dismiss(self, item: ToastQueueItem) -> None:
            if item.widget is not None:
                item.widget.close()
                item.widget = None
            super().dismiss(item)

        def show(
            self,
            text: str,
            level: str = DEFAULT_LEVEL,
            semantic: str = "",
            title: str = "",
            duration: Optional[int] = None,
        ) -> Optional[ToastQueueItem]:
            return super().show(
                text, level=level, semantic=semantic, title=title,
                duration=duration)

except Exception:  # pragma: no cover - 无 PySide6 环境
    ToastManagerQt = None  # type: ignore[assignment]


__all__ = [
    "TOAST_DURATION_MS",
    "MAX_TOASTS",
    "LEVELS",
    "DEFAULT_LEVEL",
    "DEFAULT_DURATIONS_MS",
    "ToastQueue",
    "ToastQueueItem",
    "ToastManager",
    "ToastManagerQt",
]
