"""Runtime constants, resource roots and shared diagnostic entry point."""

from __future__ import annotations
import ctypes
import logging
import os
from pathlib import Path
import sys
import time
from ..version import VERSION
from ..event_scope import current_scope

RUNTIME_ROOT = (
    Path(sys._MEIPASS)
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[3]
)
BACKEND_ROOT = RUNTIME_ROOT / "backend"
TEST_BUILD = (
    os.environ.get("AK_TEST_BUILD") == "1" or (RUNTIME_ROOT / "TEST_BUILD").is_file()
)
_rng_dir = str(RUNTIME_ROOT / "core" / "emulator" / "ak_live_rng")
if _rng_dir not in sys.path:
    sys.path.insert(0, _rng_dir)
try:
    from rng_service import RngService
except Exception:
    RngService = None
    logging.getLogger(__name__).exception('随机数模块载入失败',
        extra={'evt': 'runtime.rng.import', 'code': 'CAPTURE.SOURCE_UNAVAILABLE'})

_DIAGNOSTIC_LOGGER = None


def _tlog(*parts, scope=None):
    message = " ".join(str(part) for part in parts)
    scope = scope or current_scope() or 'overview'
    if _DIAGNOSTIC_LOGGER is not None:
        _DIAGNOSTIC_LOGGER.log(message, scope=scope)
    elif TEST_BUILD:
        logging.getLogger("breeze.runtime").info(message, extra={'scope': scope})


def _is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


AUTO_REFRESH_MS = 8


FAST_UI_MS = 8


SLOW_UI_MS = 150


GUEST_READY_TIMEOUT_MS = 30000  # 自动刷新链等待 guest 时间源就绪的超时（ms）


AUTO_REFRESH_STEP_TIMEOUT_MS = 60000  # 单个自动刷新动作最长等待时间（ms）


STAGE_READY_POLL_MS = 250


STAGE_READY_STABLE_SAMPLES = 2


STAGE_READY_GAME_TIME_THRESHOLD = 0.001


WS_PUSH_MS = 8


ENEMY_POLL_SEC = 1.0 / 60.0  # 完整敌我运行时数据固定 60Hz


ENEMY_DETAIL_FULL_SEC = 1.0 / 60.0


CHARACTER_DETAIL_FULL_SEC = 1.0 / 60.0


ENEMY_STATE_NAMES = {0: "NONE", 1: "INITED", 2: "战斗中", 3: "已结束"}


BEGINNER_GUIDE_PATH = Path("docs") / "新手使用教程.md"


BEGINNER_GUIDE_FALLBACK = """# 新手使用教程

教程文件暂时无法读取。请确认程序文件完整，或在项目的 `docs` 目录中打开
`新手使用教程.md`。

快速开始：启动已开启 Root 权限的 MuMu 12 和游戏，点击“模拟器”选择模拟器
自带的 `adb.exe` 与在线设备；进入关卡后依次启用自动寻址、扫描关卡及操作、
开始扫描敌人和扫描随机数。
"""


RNG_PREDICT_LEN = 30  # 未来预测默认发数 (界面可改, 1-500)


RNG_HISTORY_LEN = 18  # 最近消耗展示条数


RNG_EXPORT_HISTORY_LEN = 600  # tracker 当前保留的完整历史上限


RNG_UI_MS = 150  # 快照刷新间隔 (服务自带 5ms 轮询线程, UI 只读快照)


RNG_ROLE_NAMES = {
    "imp": "战斗随机",
    "trivial": "表现随机",
}


RNG_ROLE_FILENAMES = {
    "imp": "combat",
    "trivial": "visual",
}


DEPLOY_POLL_SEC = 0.3  # 操作记录轮询间隔 (memsrv 批量读每次仅数 ms)


DEPLOY_OP_CN = {0: "部署", 1: "撤退", 2: "技能", 3: "CHEAT"}


DEPLOY_DIR_CN = {0: "上", 1: "右", 2: "下", 3: "左", 4: "-"}


def load_beginner_guide(path: Path | None = None) -> str:
    """读取开发目录或 PyInstaller ``_MEIPASS/docs`` 中的新手教程。"""
    guide_path = Path(path) if path is not None else RUNTIME_ROOT / BEGINNER_GUIDE_PATH
    try:
        text = guide_path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError):
        return BEGINNER_GUIDE_FALLBACK.strip()
    return text or BEGINNER_GUIDE_FALLBACK.strip()


def _format_game_time(value: object) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.3f}s"
    except (TypeError, ValueError):
        return str(value)


def _format_enemy_read_mode(snapshot: dict) -> str:
    """memsrv v5 是唯一可显示的同帧路径读取后端。"""
    mode = snapshot.get("read_mode", "")
    backend = snapshot.get("read_backend", "")
    if (
        mode == "fast"
        and backend == "srv"
        and int(snapshot.get("memsrv_version", 0) or 0) == 5
    ):
        return "设备快照（memsrv v5）"
    return "检测中"


def fail_closed_mismatched_enemy_pathing(snapshot: dict) -> None:
    """Invalidate path records before any UI/API/cache consumer sees them."""
    if not snapshot.get("ok"):
        return
    sample_frame = snapshot.get("fixed_frame", snapshot.get("sample_frame"))
    for enemy in snapshot.get("enemies", ()):
        pathing = getattr(enemy, "pathing", None)
        if not isinstance(pathing, dict) or not pathing.get("available"):
            continue
        path_frame = pathing.get("sample_frame", pathing.get("sampleFrame"))
        if sample_frame is not None and path_frame == sample_frame:
            continue
        enemy.pathing = {
            "available": False,
            "sample_frame": path_frame,
            "consistent": False,
            "path_identity_stable": False,
            "cursor_kind": None,
            "temporarily_diverted": False,
            "intent_end": None,
            "route": None,
            "next_waypoint": None,
            "next_checkpoint": None,
            "checkpoint_countdown": None,
            "reason": (
                "sample_frame_missing"
                if sample_frame is None
                else "sample_frame_mismatch"
            ),
            "historical": False,
        }


def _build_rng_export_payload(
    role: str, data: dict, export_time: str | None = None
) -> dict:
    """生成单条 RNG 序列的可移植 JSON；原始整数值不对外展示或导出。"""
    history = []
    for item in data.get("history") or []:
        entry = {
            "seq": item.get("seq"),
            "value": item.get("frac"),
        }
        if item.get("ts") is not None:
            entry["timestamp"] = item.get("ts")
        history.append(entry)
    predictions = [
        {
            "n": item.get("n"),
            "value": item.get("frac"),
        }
        for item in data.get("predictions") or []
    ]
    return {
        "formatVersion": 1,
        "appVersion": VERSION,
        "exportTime": export_time or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "role": role,
        "roleName": RNG_ROLE_NAMES.get(role, role),
        "engine": {
            key: data.get(key)
            for key in (
                "id",
                "label",
                "kind",
                "status",
                "cursor",
                "cursor2",
                "total",
                "rate",
                "activity",
            )
        },
        "history": history,
        "predictions": predictions,
    }
