# -*- coding: utf-8 -*-
"""运行时自定义选项：JSON 持久化 + 内存态 + 变更通知。

供 UI 用户与纯 Python 工具包用户共享同一份配置。读写 exe/源码同目录下的
``custom_options.json``；写入后立即落盘，运行时修改即时生效。
"""
from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from .toast import LEVELS

# SLF4J 五级信息分类：直接复用 toast.py 的权威 LEVELS，避免两处字面量漂移。
# UI 时长输入框的顺序与键名、运行时查表都以此为唯一来源。
TOAST_LEVELS: tuple[str, ...] = LEVELS

GARRISON_TOOL_CHOICES = {
    "protocol_tool": ("auto", "builtin", "safe"),
    "pc_protocol_tool": ("safe", "enhanced"),
}

DEFAULTS: dict[str, Any] = {
    "field_policy": {"version": 1, "fields": {}},
    "capture_engines": {"general_default": True, "garrison_default": False,
                        "protocol_tool": "auto", "pc_protocol_tool": "safe"},
    "auto_detect_stage_change": {
        "enabled": True,
    },
    "auto_addressing": {
        "enabled": True,
    },
    "websocket_api": {
        "enabled": False,
    },
    "toast": {
        "enabled": True,
        "duration_ms": {
            "trace": 5000,
            "debug": 6000,
            "info": 8000,
            "warn": 10000,
            "error": 15000,
        },
    },
}

CONFIG_FILENAME = "custom_options.json"


def default_path() -> str:
    """返回默认配置路径（exe/源码所在目录 + 固定文件名）。"""
    import sys

    if getattr(sys, "frozen", False):
        from .storage_paths import portable_root
        base = portable_root()
    else:
        base = Path(__file__).resolve().parent
    return str(base / CONFIG_FILENAME)


def load(path: str | Path | None = None) -> dict[str, Any]:
    """读取配置文件；不存在则返回 DEFAULTS 深拷贝，不自动创建文件。"""
    p = Path(path or default_path())
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("配置需要 JSON 对象")
        invalid = [key for key in DEFAULTS if key in data and not isinstance(data[key], dict)]
        for key in invalid:
            del data[key]
        engines = data.get("capture_engines", {})
        engines.pop("garrison_pc_only", None)
        for key, choices in GARRISON_TOOL_CHOICES.items():
            if key in engines and engines[key] not in choices:
                del engines[key]
                invalid.append(f"capture_engines.{key}")
        toast = data.get("toast", {})
        if "duration_ms" in toast:
            durations = toast["duration_ms"]
            if not isinstance(durations, dict):
                del toast["duration_ms"]
                invalid.append("toast.duration_ms")
            else:
                for level in DEFAULTS["toast"]["duration_ms"]:
                    if level in durations and (type(durations[level]) is not int or not 10 <= durations[level] <= 120000):
                        del durations[level]
                        invalid.append(f"toast.duration_ms.{level}")
        if invalid:
            logging.getLogger(__name__).warning("无效的配置项已使用默认值：%s", ", ".join(invalid),
                                                extra={"evt": "preferences.load", "code": "STORAGE.READ_FAILED"})
        return _merge(DEFAULTS, data)
    except FileNotFoundError:
        return copy.deepcopy(DEFAULTS)
    except (OSError, ValueError, RecursionError):
        logging.getLogger(__name__).warning("自定义选项读取失败，本次使用默认设置", exc_info=True,
                                            extra={"evt": "preferences.load", "code": "STORAGE.READ_FAILED"})
        return copy.deepcopy(DEFAULTS)


def save(path: str | Path | None, data: dict[str, Any]) -> None:
    """通过同目录临时文件替换配置，写盘失败不破坏已有 JSON。"""
    p = Path(path or default_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{p.name}.", dir=p.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, p)
    finally:
        # 仅清理本次创建的确定临时文件；不扫描或删除用户目录。
        Path(temporary).unlink(missing_ok=True)


def _merge(defaults: dict, incoming: dict) -> dict:
    """递归合并：incoming 覆盖 defaults，缺省 key 用默认值。"""
    result = copy.deepcopy(defaults)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class CustomOptions:
    """内存态配置对象；set 时写盘并通知监听方。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path or default_path())
        self._data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self._listeners: list[Callable[[], None]] = []
        self._lock = threading.RLock()

    def load(self) -> "CustomOptions":
        with self._lock:
            self._data = load(self._path)
        return self

    def get(self, section: str, key: str | None = None) -> Any:
        """读取配置；key 缺省时返回整个 section。未设置时回退默认值。"""
        with self._lock:
            defaults = DEFAULTS.get(section, {})
            current = self._data.get(section, defaults)
            if key is not None:
                if not isinstance(current, dict):
                    return None
                current = current.get(key, defaults.get(key))
                defaults = defaults.get(key)
            if isinstance(current, dict) and isinstance(defaults, dict):
                return _merge(defaults, current)
            return copy.deepcopy(current) if section in self._data or section in DEFAULTS else None

    def set(self, section: str, key: str, value: Any) -> None:
        """写入内存并落盘，然后通知监听方。"""
        with self._lock:
            candidate = copy.deepcopy(self._data)
            candidate.setdefault(section, {})
            candidate[section][key] = copy.deepcopy(value)
            save(self._path, candidate)
            self._data = candidate
        self.notify_listeners()

    def replace_section(self, section: str, value: dict[str, Any], *,
                        notify: bool = True) -> None:
        """整段配置写盘成功后一次生效，避免逐键提交的中间依赖冲突。

        策略存储使用 ``notify=False``，先发布对应不可变代际，再通知消费者。
        """
        with self._lock:
            candidate = copy.deepcopy(self._data)
            candidate[section] = copy.deepcopy(value)
            save(self._path, candidate)
            self._data = candidate
        if notify:
            self.notify_listeners()

    def notify_listeners(self) -> None:
        """通知已提交配置；单个监听器失败不能撤销落盘或阻碍其他监听器。"""
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener()
            except Exception:
                logging.getLogger(__name__).exception("自定义选项监听器失败",
                    extra={"evt": "preferences.notify", "code": "UI.CALLBACK_FAILED"})

    def add_listener(self, callback: Callable[[], None]) -> None:
        with self._lock:
            self._listeners.append(callback)

    @property
    def path(self) -> str:
        return str(self._path)


__all__ = ["DEFAULTS", "CustomOptions", "default_path", "load", "save"]
