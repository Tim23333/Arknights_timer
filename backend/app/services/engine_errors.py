"""Map engine and transport failures onto stable catalog codes.

The Rust engine reports ``invalid("...")`` strings over IPC and the transport
raises Chinese ``RuntimeError`` messages. Neither is stable enough to expose or
aggregate, so this one table is the only place that interprets them. Unknown
messages fall back to ``CAPTURE.READ_FAILED`` instead of inventing a code.
"""
from __future__ import annotations

from .device_watch import looks_absent

# Ordered: the first matching group wins, so specific patterns come first.
RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (('adb root', 'adbd', 'root 权限'), 'ADB.ROOT_MISSING'),
    (('架构', 'ABI'), 'ENGINE.ARCH_UNSUPPORTED'),
    (('缺少卫戍私有内存服务',), 'ENGINE.BINARY_MISSING'),
    (('转发', 'forward'), 'ADB.FORWARD_FAILED'),
    (('监听', '通道', 'IPC', '启动超时'), 'ENGINE.IPC_FAILED'),
    # 框架不核验游戏版本：切场/进局瞬间的绑定、布局、偏移类失败一律先按
    # "载入中"处理；只有持续失败才由采集循环升级为通用的"读取失败"。
    (('version', 'offset', '版本', '偏移', 'not initialized', 'clock unavailable',
      '未就绪', 'empty binding', 'binding root', 'controller binding',
      'controller pointer', 'controller offset', 'controller field count',
      'layout field count', 'battle layout', 'class identity changed',
      'battle object class changed', 'battle controller replaced',
      'active garrison area is empty', 'area geometry outside map', 'grid set',
      'binding', 'layout', 'class', 'pointer', '字段数', 'duplicated', 'geometry'),
     'CAPTURE.SCENE_PENDING'),
)

DEFAULT_CODE = 'CAPTURE.READ_FAILED'


def classify_failure(message: str | None) -> str:
    """Return the catalog code for an engine/transport failure message."""
    text = message or ''
    lowered = text.lower()
    for needles, code in RULES:
        for needle in needles:
            if needle.lower() in lowered:
                return code
    return 'ADB.EMULATOR_NOT_RUNNING' if looks_absent(text) else DEFAULT_CODE
