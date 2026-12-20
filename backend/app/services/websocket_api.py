"""本机 WebSocket 游戏与运维数据服务。

网络线程只消费主程序提交的不可变 JSON 快照，绝不直接访问 Qt 或游戏内存。
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from types import SimpleNamespace
from typing import Any, Callable

from ..field_policy import (
    ACTION_KEYS_BY_DOMAIN, FIELDS_BY_DOMAIN, FIELD_REGISTRY, PolicyStore, project_snapshot, collection_record,
)
from ..contracts import contract_specs, contract_value_paths, public_contract_value, reject_unverified_counter
from ..errors import code_for_reason
from ..resource_control.budget import BudgetExceeded, ByteBudget, Reservation
from .garrison_scene_contract import project_garrison_game_topic
from .public_json import encode_sanitized
from core.emulator.stage_global_state.wave_state import WAVE_FIELDS


HOST = "127.0.0.1"
PORT = 8765
SCHEMA_VERSION = 2
_PC_CLOCK_REFRESH = .25
_MAX_CONNECTIONS = 32
_MAX_MESSAGE_BYTES = 8 * 1024 * 1024
_CLIENT_BUFFER_BYTES = 16 * 1024 * 1024
_SEND_TIMEOUT = 5

# The public protocol must never reveal addresses copied from scanner diagnostics.
# Four hexadecimal digits keeps semantic labels such as ``0x0`` intact while
# covering the 32-bit and 64-bit addresses emitted by the game readers.
_INTERNAL_ADDRESS_PATTERN = re.compile(
    r"(?<![0-9A-Za-z])0x[0-9a-fA-F]{4,}(?![0-9A-Za-z])")
_INTERNAL_FIELD_NAMES = frozenset({"addr", "address", "pointer", "obj", "array", "process", "via"})
_INTERNAL_FIELD_SUFFIXES = ("addr", "address", "ptr", "pointer")

TOPIC_DEFAULTS: dict[str, float] = {
    "battle": 20.0, "stage": 2.0, "enemies": 10.0,
    "enemy_pathing": 30.0,
    "characters": 10.0, "enemy_detail": 2.0,
    "character_detail": 2.0, "deploy": 4.0, "rng": 2.0,
    "quality": 2.0, "ops.heartbeat": 0.5,
    "stage_global": 20.0, "stage_map": 1.0, "stage_units": 10.0,
    "garrison": 2.0,
}
TOPIC_LIMITS: dict[str, tuple[float, float]] = {
    "battle": (1.0, 60.0), "stage": (0.2, 20.0),
    "enemies": (1.0, 20.0), "characters": (1.0, 20.0),
    "enemy_pathing": (1.0, 60.0),
    "enemy_detail": (0.2, 60.0), "character_detail": (0.2, 60.0),
    "deploy": (1.0, 20.0), "rng": (1.0, 10.0),
    "quality": (0.5, 5.0), "ops.heartbeat": (0.2, 2.0),
    "stage_global": (0.2, 60.0), "stage_map": (0.2, 60.0),
    "stage_units": (1.0, 60.0),
    "garrison": (0.2, 2.0),
}

STAGE_GLOBAL_TOPICS = ('stage_global', 'stage_map', 'stage_units')
_STAGE_ENEMY_PREVIEW = 'stage_enemy_preview'


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


@lru_cache(maxsize=1024)
def _is_public_key(key: str) -> bool:
    """Cache only immutable schema-name decisions, never field/frame values."""
    lowered = key.lower()
    return (lowered not in _INTERNAL_FIELD_NAMES
            and not lowered.endswith(_INTERNAL_FIELD_SUFFIXES))


def _safe(value: Any) -> Any:
    """将运行时值转换为公开 JSON，并移除内部字段与地址文本。

    所有 WebSocket 主题最终都会经过本函数。除了丢弃显式的指针字段，
    还会替换诊断字符串中嵌入的进程地址，避免 ``status`` 等人类可读字段
    绕过结构化白名单。
    """
    # Built-in trees dominate publication. Keep the original isinstance path
    # below for subclasses/unusual producers; no field or redaction is skipped.
    kind = type(value)
    if value is None or kind is int or kind is bool:
        return value
    if kind is str:
        return (_INTERNAL_ADDRESS_PATTERN.sub("[redacted-address]", value)
                if "0x" in value else value)
    if kind is dict:
        return {key: _safe(item) for raw_key, item in value.items()
                if _is_public_key(key := str(raw_key))}
    if kind is list:
        return [_safe(item) for item in value]
    if kind is float:
        return value if math.isfinite(value) else None
    if isinstance(value, (int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        # A literal 0x is necessary for the existing address pattern to match.
        # Most repeated status/metadata strings therefore need no regex scan.
        return (_INTERNAL_ADDRESS_PATTERN.sub("[redacted-address]", value)
                if "0x" in value else value)
    if isinstance(value, dict):
        return {key: _safe(item) for raw_key, item in value.items()
                if _is_public_key(key := str(raw_key))}
    if isinstance(value, (list, tuple, set)):
        return [_safe(item) for item in value]
    # Default Python object representations include ``at 0x...``. Re-enter the
    # string branch so an unexpected runtime object cannot bypass redaction.
    return _safe(str(value))


def entity_public_id(prefix: str, entity: Any, fallback: int) -> str:
    """返回不暴露内存地址的稳定业务 ID。"""
    for name in ("roster_id", "unique_id", "eid", "cid"):
        value = getattr(entity, name, None)
        if value not in (None, "", 0):
            return f"{prefix}-{value}"
    return f"{prefix}-{fallback}"


def _field(mapping: Any, snake_key: str, camel_key: str | None = None) -> Any:
    if not isinstance(mapping, dict):
        return None
    if snake_key in mapping:
        return mapping[snake_key]
    return mapping.get(camel_key) if camel_key else None


def _public_point(value: Any) -> dict[str, Any] | None:
    """Whitelist a public grid point; never copy a runtime dictionary whole."""
    if not isinstance(value, dict):
        return None
    result = {
        "row": _safe(value.get("row")),
        "col": _safe(value.get("col")),
        "label": _safe(value.get("label")),
    }
    for public, snake, camel in (
            ("tileCategory", "tile_category", "tileCategory"),
            ("source", "source", "source")):
        selected = _field(value, snake, camel)
        if selected is not None:
            result[public] = _safe(selected)
    return result


def _public_pathing(value: Any) -> dict[str, Any]:
    """Build the stable pathing schema using an explicit nested whitelist."""
    pathing = value if isinstance(value, dict) else {}
    route = _field(pathing, "route", "route")
    checkpoint = _field(pathing, "next_checkpoint", "nextCheckpoint")
    countdown = _field(pathing, "checkpoint_countdown", "checkpointCountdown")

    public_route = None
    if isinstance(route, dict):
        public_route = {
            "kind": _safe(route.get("kind")),
            "index": _safe(route.get("index")),
            "ordinal": _safe(route.get("ordinal")),
            "globalIndex": _safe(_field(route, "global_index", "globalIndex")),
            "label": _safe(route.get("label")),
            "matchedBy": _safe(_field(route, "matched_by", "matchedBy")),
            "runtimeModified": bool(_field(
                route, "runtime_modified", "runtimeModified")),
        }

    public_checkpoint = None
    if isinstance(checkpoint, dict):
        public_checkpoint = {
            "index": _safe(checkpoint.get("index")),
            "ordinal": _safe(checkpoint.get("ordinal")),
            "type": _safe(checkpoint.get("type")),
            "typeName": _safe(_field(checkpoint, "type_name", "typeName")),
            "label": _safe(checkpoint.get("label")),
            "target": _public_point(checkpoint.get("target")),
            "time": _safe(checkpoint.get("time")),
        }

    public_countdown = None
    if isinstance(countdown, dict):
        public_countdown = {
            "seconds": _safe(countdown.get("seconds")),
            "frames": _safe(countdown.get("frames")),
            "exact": bool(countdown.get("exact", False)),
            "source": _safe(countdown.get("source")),
            "waiting": bool(countdown.get("waiting", False)),
        }

    return {
        "available": bool(pathing.get("available", False)),
        "sampleFrame": _safe(_field(pathing, "sample_frame", "sampleFrame")),
        "consistent": bool(pathing.get("consistent", False)),
        "pathIdentityStable": bool(_field(
            pathing, "path_identity_stable", "pathIdentityStable")),
        "cursorKind": _safe(_field(pathing, "cursor_kind", "cursorKind")),
        "temporarilyDiverted": bool(_field(
            pathing, "temporarily_diverted", "temporarilyDiverted")),
        "historical": bool(pathing.get("historical", False)),
        "reason": _safe(pathing.get("reason")),
        "intentEnd": _public_point(_field(pathing, "intent_end", "intentEnd")),
        "route": public_route,
        "nextWaypoint": _public_point(_field(
            pathing, "next_waypoint", "nextWaypoint")),
        "nextCheckpoint": public_checkpoint,
        "checkpointCountdown": public_countdown,
    }


def _validate_pathing_frame(
    pathing: dict[str, Any], sample_frame: Any,
) -> dict[str, Any]:
    """Fail closed when an entity path does not belong to the enclosing frame."""
    if not pathing.get("available"):
        return pathing
    if sample_frame is not None and pathing.get("sampleFrame") == sample_frame:
        return pathing
    reason = ("sample_frame_missing" if sample_frame is None
              else "sample_frame_mismatch")
    return _invalidate_public_pathing(pathing, reason)


def _invalidate_public_pathing(
    pathing: dict[str, Any], reason: str,
) -> dict[str, Any]:
    """Remove every path value when its frame/identity cannot be trusted."""
    return {
        **pathing,
        "available": False,
        "consistent": False,
        "pathIdentityStable": False,
        "reason": reason,
        "intentEnd": None,
        "route": None,
        "nextWaypoint": None,
        "nextCheckpoint": None,
        "checkpointCountdown": None,
    }


def _enemy_basic(entity: Any, index: int) -> dict[str, Any]:
    position = getattr(entity, "position", None)
    if not isinstance(position, dict):
        position = {
            "x": getattr(entity, "pos_x", None),
            "y": getattr(entity, "pos_y", None),
        }
    return {
        "id": entity_public_id("enemy", entity, index),
        "name": getattr(entity, "name", ""),
        "code": getattr(entity, "enemy_id", getattr(entity, "code", "")),
        "enemyId": getattr(entity, "eid", ""),
        "lifecycle": getattr(entity, "lifecycle", "active"),
        "endReason": getattr(entity, "end_reason", None) or None,
        "finishReason": getattr(entity, "finish_reason", None),
        "endFrame": getattr(entity, "end_frame", None),
        "alive": bool(getattr(entity, "alive", True)),
        "hp": getattr(entity, "hp", None),
        "maxHp": getattr(entity, "max_hp", None),
        "position": _safe(position),
        "blockedPosition": {"x": getattr(entity, "blk_x", None), "y": getattr(entity, "blk_y", None)},
        "spawnPosition": {"x": getattr(entity, "spawn_col", None), "y": getattr(entity, "spawn_row", None)},
        "direction": getattr(entity, "direction", None),
        "action": _public_action("enemy", getattr(entity, "action", {})),
        "shield": getattr(entity, "shield", None),
        "abnormalStatus": _safe(entity.active_status_names() if hasattr(entity, "active_status_names")
                                 else getattr(entity, "abnormal_status", [])),
        "pathing": _public_pathing(getattr(entity, "pathing", None)),
        "attributes": _safe(getattr(entity, "attributes", {})),
        "precisePosition": ({"x": getattr(entity, "precise_pos_x", None),
                             "y": getattr(entity, "precise_pos_y", None)}
                            if getattr(entity, "precise_pos_valid", False) else None),
        "abnormalImmunes": _safe(getattr(entity, "abnormal_immunes", [])),
        "abnormalComboImmunes": _safe(getattr(entity, "abnormal_combo_immunes", [])),
        "abnormalAntis": _safe(getattr(entity, "abnormal_antis", [])),
        "abnormalFlags": _safe(getattr(entity, "abnormal_flags", [])),
        "abnormalCombos": _safe(getattr(entity, "abnormal_combos", [])),
        "statusTimers": _safe(getattr(entity, "status_timers", {})),
        "elementShield": getattr(entity, "es", None),
        "elementRemaining": _safe(getattr(entity, "ep_remaining", {})),
        "elementBreakRecovery": getattr(entity, "ep_break_recovery", None),
        "skills": _safe(getattr(entity, "skills", [])),
        "spawnOrder": getattr(entity, "spawn_order", None),
        "spawnContext": {key: getattr(entity, key, None) for key in (
            "wave_index", "fragment_index", "action_index", "spawn_index", "route_index")},
        "spawnEta": getattr(entity, "spawn_eta", None),
        "spawnCondition": getattr(entity, "spawn_condition", None),
        "spawnKind": getattr(entity, "spawn_kind", None),
        "spawnSource": getattr(entity, "spawn_source", None),
        "planned": getattr(entity, "planned", None),
        "fieldStates": getattr(entity, "field_states", {}),
    }


def _character_basic(entity: Any, index: int) -> dict[str, Any]:
    return {
        "id": entity_public_id("character", entity, index),
        "characterId": getattr(entity, "cid", ""),
        "name": getattr(entity, "name", ""),
        "kind": "token" if getattr(entity, "is_token", False) else "operator",
        "identity": _safe({key: getattr(entity, key, None) for key in (
            "unique_id", "tmpl_id", "alias", "name_en", "rarity", "potential_rank",
            "favor_phase", "is_assist", "is_predefined", "is_hidden", "team_key",
            "nation_id", "group_id", "team_id", "token_or_host_key", "token_or_host_uid")}),
        "deployment": {key: getattr(entity, key, None) for key in ("deploy_cost_this_time", "card_uid")},
        "finishReason": getattr(entity, "finish_reason", None),
        "direction": getattr(entity, "direction", None) if getattr(entity, '_direction_read_ok', False) else None,
        "alive": bool(getattr(entity, "alive", True)),
        "position": {"row": getattr(entity, "grid_row", None), "col": getattr(entity, "grid_col", None),
                     "x": getattr(entity, "grid_col", None), "y": getattr(entity, "grid_row", None)},
        "hp": getattr(entity, "hp", None), "maxHp": getattr(entity, "max_hp", None),
        "sp": getattr(entity, "sp", None), "maxSp": getattr(entity, "max_sp", None),
        "skill": _safe(getattr(entity, "skill", {})),
        "blockedCount": getattr(entity, "blocked_count", 0),
        "buffCount": getattr(entity, "buff_count", 0),
        "damageTotal": getattr(entity, "damage_total", 0),
        "healingTotal": getattr(entity, "healing_total", 0),
        "profession": getattr(entity, "profession", None),
        "level": {"level": getattr(entity, "level", None), "elite": getattr(entity, "evolve_phase", None)},
        "action": _public_action("character", getattr(entity, "action", {})),
        "attributes": _safe(getattr(entity, "attributes", {})),
        "abnormalStatus": _safe(entity.status_text() if hasattr(entity, "status_text") else []),
        "abnormalFlags": _safe(getattr(entity, "abnormal_flags", [])),
        "abnormalCombos": _safe(getattr(entity, "abnormal_combos", [])),
        "abnormalImmunes": _safe(getattr(entity, "abnormal_immunes", [])),
        "abnormalComboImmunes": _safe(getattr(entity, "abnormal_combo_immunes", [])),
        "abnormalAntis": _safe(getattr(entity, "abnormal_antis", [])),
        "elementRemaining": _safe(getattr(entity, "ep_remaining", {})),
        "elementBreakRecovery": getattr(entity, "ep_break_recovery", None),
        "shield": getattr(entity, "shield", None), "elementShield": getattr(entity, "es", None),
        "damageByType": {label: getattr(entity, "damage_by_type", {}).get(index)
                         for index, label in ((1, "physical"), (2, "magical"), (3, "pure"), (5, "element"))},
        "elementOutputTotal": sum(getattr(entity, "output_element_damage", {}).values()),
        "elementOutputByType": _safe(getattr(entity, "output_element_damage", {})),
        "elementBreakCount": _safe(getattr(entity, "output_ep_break_count", {})),
        "damageRange": {"min": getattr(entity, "damage_range_min", None), "max": getattr(entity, "damage_range_max", None)},
        "globalDamageSummary": getattr(entity, "global_total_damage", None),
        "unattributedDamage": getattr(entity, "unattributed_damage_total", None),
        "blockedVolume": getattr(entity, "blocked_total_volume", None),
        "fieldStates": getattr(entity, "field_states", {}),
    }


def _detail(entity: Any, basic: dict[str, Any], *, primary_enemy: Any = None,
            policy: Any = None) -> dict[str, Any]:
    """建立详情白名单；所有指针/地址字段均在此边界被排除。"""
    details = {
        **basic,
        "attributes": _safe(getattr(entity, "attributes", {})),
        "rawAttributes": _safe(getattr(entity, "raw_attributes", {})),
        "buffs": _safe(getattr(entity, "buffs", [])),
        "globalBuffs": _safe(getattr(entity, "global_buffs", [])),
        "skills": _safe(getattr(entity, "skills_detail", getattr(entity, "skills",
                         [getattr(entity, "skill")] if getattr(entity, "skill", None) else []))),
        "talents": _safe(getattr(entity, "talents", [])),
        "specialShield": _safe(getattr(entity, "special_shield", None)),
        "dynamicAbilities": _safe(getattr(entity, "dynamic_abilities", [])),
        "equipment": _safe(getattr(entity, "module_settings", [])),
        "deckBuffBlackboard": _safe(getattr(entity, "deck_buff_blackboard", [])),
        "specialShieldMask": _safe(getattr(entity, "special_shield_mask", None)),
        "specialShieldSources": _safe(getattr(entity, "special_shield_sources", [])),
        "fieldStates": {**basic.get("fieldStates", {}),
                        **_safe(getattr(entity, "field_states", {}))},
    }
    # The same immutable, locally extracted resource used by the Qt detail tab.
    # Static table evidence must never borrow the current battle's source frame.
    domain = 'enemy_detail' if 'enemyId' in basic else 'character_detail'
    from core.emulator.enemy_health import game_structs as gs
    details['attributeDefinitions'] = [list(value) for value in gs.ATTRIBUTE_DEFS]
    details['statusDefinitions'] = [list(value) for value in gs.ABNORMAL_FLAG_DEFS]
    details['comboDefinitions'] = [list(value) for value in gs.ABNORMAL_COMBO_DEFS
                                   if value[0] < gs.AbnormalCombo.E_NUM]
    if policy is None or policy.enabled(domain + '.effectFrames'):
        from ..effect_frames_ui import COLUMNS, enemy_frame_rows, character_frame_rows
        rows = (enemy_frame_rows(basic.get('enemyId') or getattr(entity, 'eid', '')) if domain == 'enemy_detail'
                else character_frame_rows(basic.get('characterId') or getattr(entity, 'cid', ''))
                or character_frame_rows(getattr(entity, 'tmpl_id', '')))
        details['effectFrames'] = {'columns': list(COLUMNS), 'rows': _safe(rows), 'source': 'local_static_table'}
        details['fieldStates'][domain + '.effectFrames'] = {
            'collectionState': 'static', 'sourceFrame': None,
            'policyGeneration': policy.generation if policy else getattr(entity, 'policy_generation', 0)}
    if primary_enemy is not None and policy is not None:
        # Enemy detail has no independent skill reader: reuse only the primary
        # complete-frame skill sample, preserving that sample's provenance.
        source = basic.get("fieldStates", {}).get("enemy.skill", {})
        if (policy.enabled("enemy_detail.skills") and source.get("collectionState") == "current"):
            details["skills"] = _safe(getattr(primary_enemy, "skills_detail", ())
                                       or getattr(primary_enemy, "skills", ()))
            details["fieldStates"]["enemy_detail.skills"] = dict(source)
        elif policy.enabled("enemy_detail.skills"):
            details["fieldStates"]["enemy_detail.skills"] = {
                **source, "collectionState": "unavailable",
                "reason": "dependency_unavailable:enemy.skill"}
    return details


def _detail_basic(entity: Any, index: int, basics: dict, build: Callable) -> Any:
    """Use same-call basics; unlike dict.get's default, compute only on miss."""
    key = getattr(entity, "addr", None)
    return basics[key] if key in basics else build(entity, index)


def _public_action(domain: str, action: Any) -> dict[str, Any]:
    """Only registered action leaves cross the public field-policy boundary."""
    if not isinstance(action, dict):
        return {}
    keys = ACTION_KEYS_BY_DOMAIN.get(domain, ())
    return {key: _safe(action[key]) for key in keys if key in action}


def _mask_unavailable(row: dict[str, Any], *, detail_domain: str | None = None) -> dict[str, Any]:
    """Defaults in runtime dataclasses aren't evidence of a successful field read."""
    # Ownership is local to this call. Retain clones to prevent id reuse, and
    # never memoize original -> clone: two aliased input branches may need
    # different leaves removed. Unchanged branches remain borrowed/read-only.
    owned: dict[int, dict[str, Any]] = {}

    def writable(value):
        if id(value) in owned:
            return value
        clone = dict(value)
        owned[id(clone)] = clone
        return clone

    def remove(value, parts):
        key = parts[0]
        if key not in value:
            return value
        if len(parts) == 1:
            value = writable(value)
            del value[key]
            return value
        child = value[key]
        if not isinstance(child, dict):
            return value
        changed = remove(child, parts[1:])
        if changed is not child:
            value = writable(value)
            value[key] = changed
        return value

    result = row
    for field_id, record in row.get("fieldStates", {}).items():
        spec = FIELD_REGISTRY.get(field_id)
        if spec is None or not isinstance(record, dict):
            continue
        if record.get("collectionState") in {"current", "static", "historical"}:
            continue
        if field_id == 'enemy.finish_reason' and record.get('collectionState') == 'unavailable':
            # This nullable raw enum distinguishes an unobserved finish from
            # NONE=0. Policy projection still removes the key when switched off.
            result = writable(result)
            result['finishReason'] = None
            continue
        for path in spec.paths:
            # These names are shared by basic and independently sampled detail
            # objects. A failed fast field cannot erase an accepted async value
            # carrying its own provenance. Other basic leaves remain masked.
            detail_key = ('attributes' if path.startswith('attributes.') else
                          'specialShield' if path == 'specialShield' else None)
            if detail_domain and detail_key and not field_id.startswith(detail_domain + '.'):
                own = row.get('fieldStates', {}).get(f'{detail_domain}.{detail_key}', {})
                if own.get('collectionState') in {'current', 'static', 'historical'}:
                    continue
            parts = path.split(".")
            result = remove(result, parts)
    return result


def _rng_engine(snapshot: Any) -> dict[str, Any] | None:
    """筛选 RNG 引擎的公开状态，明确排除进程地址与原始容器指针。"""
    if not isinstance(snapshot, dict):
        return None
    public_fields = (
        "id", "role", "kind", "label", "status", "total", "cursor", "cursor2",
        "history", "predictions", "rate", "activity", "paired", "rawOnly",
    )
    return {name: _safe(snapshot.get(name)) for name in public_fields if name in snapshot}


def _rng_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
    """构造稳定的 RNG 公开协议，不透传内部进程与地址字段。"""
    by_role = snapshot.get("by_role")
    safe_roles = {
        str(role): public
        for role, engine in (by_role.items() if isinstance(by_role, dict) else ())
        if (public := _rng_engine(engine)) is not None
    }
    return {
        "status": _safe(snapshot.get("status")),
        "selected": _rng_engine(snapshot.get("selected")),
        "selected_id": _safe(snapshot.get("selected_id")),
        "by_role": safe_roles,
    }


@dataclass(eq=False)
class _Client:
    websocket: Any
    kind: str
    subscriptions: dict[str, dict[str, Any]] = field(default_factory=dict)
    last_sent: dict[str, float] = field(default_factory=dict)
    battle_flush: asyncio.Task | None = None
    # Initial snapshots and command replies are FIFO/reliable. Live frames keep
    # only the latest value per topic, never evicting another topic or a reply.
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=lambda: asyncio.Queue(maxsize=32))
    pending: dict[str, dict[str, Any]] = field(default_factory=dict)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    closing: bool = False
    dropped: int = 0
    sequence: int = 0
    buffered_bytes: int = 0


class WebSocketApi:
    """管理本机版本化 WebSocket 协议及其发布快照。

    由 GUI/采样线程调用 ``publish_*``；网络生命周期及客户端背压完全封装在本类。
    """

    def __init__(
        self,
        enabled: bool,
        app_version: str,
        port: int = PORT,
        status_listener: Callable[[dict[str, Any]], None] | None = None,
        policy_provider: Callable[[], Any] | None = None,
    ) -> None:
        self._enabled = bool(enabled)
        self._app_version = app_version
        self._port = int(port)
        self._bound_port = 0
        self._lock = threading.RLock()
        self._local_changed = threading.Condition(self._lock)
        self._local_revisions = {"clock": 0, "modules": 0}
        self._local_clock = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._clients: set[_Client] = set()
        self._snapshots: dict[str, Any] = {}
        self._last_detail_revision: int | None = None
        self._session_id = f"session-{uuid.uuid4().hex}"
        self._session_origin = uuid.uuid4().hex
        self._session_ordinal = 0
        self._clock_sample_seq = 0
        self._pc_fast_seen_at = None
        self._pc_published_at = None
        self._topic_versions: dict[str, int] = {}
        # Tickets order producers independently of notification versions. A slow
        # conversion must never overwrite a newer accepted batch.
        self._publication_ticket = 0
        self._committed_tickets: dict[str, int] = {}
        # One encoded immutable payload per topic, never one entry per frame.
        self._encoded_payloads: dict[str, tuple[Any, str, int, Reservation]] = {}
        self._encoded_budget = ByteBudget(16 * 1024 * 1024, name='WS 编码缓存')
        self._delivery_budget = ByteBudget(64 * 1024 * 1024, name='WS 交付')
        self._scheduled_topics: set[str] = set()
        self._started_at = time.monotonic()
        self._dropped = 0
        self._resyncs = 0
        self._error = ""
        self._status_listener = status_listener
        self._default_policy = PolicyStore()
        self._policy_provider = policy_provider or self._default_policy.snapshot
        # Canonical accepted values are kept separately from public WS projection:
        # disabling the external service must not prevent the local Web UI working.
        self._source_snapshots: dict[str, Any] = {}
        self._capture_signature = self._policy_provider().collected_ids
        self._pc_readings = {}
        self._pc_reading_generation = None

    def local_snapshot(self, topics: set[str] | None = None) -> dict[str, Any]:
        """Return display-filtered accepted values, independently of WS service state."""
        with self._lock:
            policy = self._policy_provider()
            return {topic: self._project_topic(topic, data, policy, "display", masked=True)
                    for topic, data in self._source_snapshots.items()
                    if topics is None or topic in topics}

    def local_versions(self) -> dict[str, int]:
        """Identify accepted topic replacements/removals without projecting payloads."""
        with self._lock:
            return {topic: self._topic_versions.get(topic, 0)
                    for topic in self._source_snapshots if topic != 'battle'}

    def accepted_sources(self, topics: tuple[str, ...]) -> dict[str, Any]:
        """Copy collected sources for aggregation, never a display/WS projection.

        Calling this does not read game memory. Copies keep original field tags;
        aggregates must still validate the current session and dependencies.
        """
        with self._lock:
            return {topic: copy.deepcopy(self._source_snapshots[topic])
                    for topic in topics if topic in self._source_snapshots}

    @property
    def session_id(self) -> str:
        with self._lock:
            return self._session_id

    def session_marker(self):
        with self._lock:
            return self._session_id, self._session_origin, self._session_ordinal

    def wait_local_update(self, channel: str, revision: int, timeout: float = 1):
        """Wait for accepted local data without memory reads or external WS gates.

        Clock consumers receive a display-policy projection; module consumers
        receive only a revision and must format widgets on their Qt owner thread.
        Revisions order delivery, not game frames; original frame tags are kept.
        """
        with self._local_changed:
            self._local_changed.wait_for(
                lambda: self._local_revisions[channel] != revision, timeout)
            current = self._local_revisions[channel]
            data = None
            if current != revision and channel == "clock":
                data = self._project_topic("battle", self._local_clock,
                                           self._policy_provider(), "display")
            return current, data

    def policy_changed(self) -> None:
        """Invalidate capture generations and rebuild every cached public projection."""
        policy = self._policy_provider()
        with self._lock:
            self._pc_fast_seen_at = None
            self._pc_published_at = None
            if policy.collected_ids != self._capture_signature:
                # A new read must establish values after any capture change.
                # The independent garrison source has its own enable switch and identity.
                self._source_snapshots = {
                    topic: data for topic, data in self._source_snapshots.items() if topic == 'garrison'
                }
                self._last_detail_revision = None
                self._local_clock = {}
            elif self._local_clock:
                self._local_clock['meta']['policyGeneration'] = policy.generation
            self._local_revisions['clock'] += 1
            self._local_changed.notify_all()
            self._capture_signature = policy.collected_ids
            topics = set(self._snapshots) | set(self._source_snapshots)
            for topic in topics:
                data = copy.deepcopy(self._source_snapshots.get(topic, {}))
                meta = data.setdefault("meta", {})
                meta.setdefault("sourcePolicyGeneration", meta.get("policyGeneration"))
                meta["policyGeneration"] = policy.generation
                self._publish(topic, data, force=True)

    def invalidate_domains(self, topics: tuple[str, ...], reason: str, *, latest_known_frame=None) -> None:
        """Stopping or switching a source cannot leave a current-looking last frame."""
        with self._lock:
            for topic in topics:
                empty = {"items": []} if topic in {"enemies", "characters", "enemy_pathing", "enemy_detail", "character_detail"} else {}
                self._publish(topic, {**empty, "meta": {"collectionState": "unavailable", "reason": reason,
                              "code": code_for_reason(reason), "sourceFrame": None,
                              "latestKnownFrame": latest_known_frame}}, force=True)

    @staticmethod
    def _project_topic(topic: str, data: Any, policy: Any, layer: str, *, masked: bool = False) -> Any:
        if not isinstance(data, dict):
            return data
        if topic == _STAGE_ENEMY_PREVIEW:
            from core.pc.pc_enemy_preview import project_preview

            return project_preview(data, policy, layer)
        payload = dict(data)
        domain = {"enemies": "enemy", "enemy_pathing": "enemy",
                  "characters": "character",
                  **dict.fromkeys(STAGE_GLOBAL_TOPICS, 'stage_global')}.get(topic, topic)
        if topic in {"enemies", "enemy_pathing", "characters", "enemy_detail", "character_detail"}:
            base_domain = "enemy" if topic.startswith("enemy") or topic == "enemies" else "character"
            if topic in {"enemy_detail", "character_detail"}:
                # Detail fields belong to identified items, never the batch root.
                # Reject misplaced registered values even if a producer bypasses
                # publish_fields; a disabled leaf must not escape via root JSON.
                for spec in FIELD_REGISTRY.values():
                    if spec.domain == topic:
                        for path in spec.paths:
                            payload.pop(path.split('.')[0], None)
            # Native detail dialogs do not inherit main-table column visibility.
            # Only the local detail view has this scope; external WS publish
            # switches and normal WebUI tables keep their existing semantics.
            base_layer = 'collect' if layer == 'display' and topic.endswith('_detail') else layer
            payload["items"] = [project_snapshot(base_domain, row if masked else _mask_unavailable(
                                    row, detail_domain=topic if topic.endswith('_detail') else None), policy, base_layer)
                                for row in payload.get("items", [])]
            if domain != base_domain:
                payload["items"] = [project_snapshot(domain, row, policy, layer)
                                    for row in payload["items"]]
            if topic == "characters" and not policy.enabled("character.global_total_damage", layer):
                payload.pop("globalDamageSummary", None)
            elif topic == "characters" and isinstance(payload.get("globalDamageSummary"), dict):
                payload["globalDamageSummary"] = project_snapshot(
                    "character", payload["globalDamageSummary"] if masked else _mask_unavailable(payload["globalDamageSummary"]), policy, layer)
        else:
            payload = project_snapshot(domain, payload if masked else _mask_unavailable(payload), policy, layer)
        payload["meta"] = {**payload.get("meta", {}), "policyGeneration": policy.generation}
        return payload

    def publish_fields(self, domain: str, values: dict[str, Any], *, entity_id: str | None = None,
                       source_frame: int | None = None, latest_known_frame: int | None = None,
                       frame_consistent: bool = True, policy_generation: int | None = None,
                       field_states: dict[str, Any] | None = None,
                       batch_meta: dict[str, Any] | None = None) -> None:
        """Publish a complete accepted field batch through the shared policy hook.

        Use for a new producer after its frame/identity validation. Register each
        field's public path in FIELD_REGISTRY first. This call replaces the domain
        batch; it deliberately never merges individual values across game frames.
        Internal pointers and unregistered field IDs cannot enter this boundary.
        """
        if domain == 'stage_global':
            self._publish_stage_fields(values, field_states, batch_meta,
                                       source_frame, latest_known_frame,
                                       frame_consistent, policy_generation)
            return
        topics = {"enemy": "enemies", "character": "characters"}
        topic = topics.get(domain, domain)
        if topic not in TOPIC_DEFAULTS or topic == "ops.heartbeat":
            raise ValueError("unsupported data domain")
        row: dict[str, Any] = {}
        for field_id, value in values.items():
            spec = FIELD_REGISTRY.get(field_id)
            if spec is None or spec.domain != domain or not spec.paths:
                raise ValueError(f"unregistered field: {field_id}")
            target = row
            path = spec.paths[0].split(".")
            for component in path[:-1]:
                target = target.setdefault(component, {})
            target[path[-1]] = _safe(value)
        entity_domain = domain in {"enemy", "character", "enemy_detail", "character_detail"}
        if entity_domain and (not isinstance(entity_id, str) or not entity_id.strip()):
            raise ValueError("entity data requires a nonempty public entity_id")
        data = {"items": [{"id": entity_id, **row}]} if entity_domain else row
        data["meta"] = {"sourceFrame": source_frame, "latestKnownFrame": latest_known_frame,
                        "sampledAt": _now(), "collectionState": "current" if frame_consistent else "unavailable",
                        "frameConsistent": frame_consistent,
                        "policyGeneration": self._policy_provider().generation if policy_generation is None else policy_generation}
        if not frame_consistent:
            data = {"items": [], "meta": data["meta"]} if entity_domain else {"meta": data["meta"]}
        self._publish(topic, data)

    def _publish_stage_fields(self, values, records, metadata, source_frame,
                              latest_known_frame, frame_consistent, generation):
        """Route a complete aggregate while retaining each producer's evidence.

        New topics are additive to v2. Unlike legacy single-source batches, a
        failed runtime guard does not erase the independent clock/base map.
        No dictionary is merged with the previous accepted field batch.
        """
        policy = self._policy_provider()
        generation = policy.generation if generation is None else generation
        if type(frame_consistent) is not bool or type(generation) is not int:
            raise ValueError('invalid aggregate guard/generation')
        if generation != policy.generation:
            return
        metadata = dict(metadata or {})
        allowed = {'runtimeFrame', 'sampledAt', 'acceptedAt', 'sourceEpoch',
                   'configurationRevision', 'sourceSessionId'}
        if set(metadata) - allowed:
            raise ValueError('unsupported aggregate metadata')
        for key in ('runtimeFrame', 'sourceEpoch'):
            number = metadata.get(key)
            if number is not None and (type(number) is not int or number < 0):
                raise ValueError('invalid aggregate source metadata')
        expected_session = metadata.pop('sourceSessionId', self.session_id)
        if expected_session != self.session_id:
            return
        records = records or {}
        specs = {spec['id']: spec for spec in contract_specs()}
        if set(values) - specs.keys() or set(records) - specs.keys():
            raise ValueError('unregistered aggregate field')
        payloads = {topic: {'fieldStates': {}, 'meta': {
            'sourceFrame': source_frame, 'latestKnownFrame': latest_known_frame,
            'sampledAt': _now(), 'collectionState': 'current',
            'frameConsistent': bool(frame_consistent), 'policyGeneration': generation,
            'sessionId': expected_session, **metadata}} for topic in STAGE_GLOBAL_TOPICS}
        for field_id, spec in specs.items():
            record = records.get(field_id)
            if record is None:
                record = collection_record(None, latest_known_frame, generation,
                                           'unavailable', 'read_failed')
            if (not isinstance(record, dict) or type(record.get('generation')) is not int
                    or record.get('generation') != generation):
                raise ValueError('aggregate record generation mismatch')
            record = copy.deepcopy(record)
            record = {key: value for key, value in record.items() if key in {
                'sourceFrame', 'acceptedFrame', 'latestKnownFrame', 'generation',
                'collectionState', 'reason', 'sampledAt', 'revision'}}
            if not isinstance(record.get('reason', ''), str):
                raise ValueError('invalid aggregate reason')
            if record.get('collectionState') not in {
                    'current', 'static', 'historical', 'not_collected', 'unavailable'}:
                raise ValueError('invalid aggregate collection state')
            unverified = reject_unverified_counter(field_id, record)
            # Fail closed even if an erroneous producer supplies current values
            # after the dynamic guard failed. Clock is an independent producer.
            independent = field_id in {'stage_global.gameTime', 'stage_global.fixedFrame',
                                       'stage_global.stageName', 'stage_global.mapId', 'stage_global.map'}
            dynamic = not independent
            field_frame = record.get('sourceFrame')
            runtime_frame = metadata.get('runtimeFrame')
            accepted = record.get('acceptedFrame')
            bad_frame = (type(field_frame) is not int or field_frame < 0
                         or (runtime_frame is not None and field_frame != runtime_frame)
                         or (accepted is not None and (type(accepted) is not int or accepted != field_frame)))
            if not policy.enabled(field_id):
                record.update(collectionState='not_collected', reason='not_collected')
            elif record.get('collectionState') == 'historical' or (
                    dynamic and record.get('collectionState') == 'static'):
                record.update(collectionState='unavailable', reason='source_unavailable')
            elif dynamic and record.get('collectionState') == 'current' and bad_frame:
                record.update(collectionState='unavailable', reason='inconsistent_capture')
            if not frame_consistent and dynamic and policy.enabled(field_id) and not unverified:
                record.update(collectionState='unavailable', reason='inconsistent_capture')
            for key in ('sourceFrame', 'acceptedFrame', 'latestKnownFrame'):
                number = record.get(key)
                if number is not None and (type(number) is not int or number < 0):
                    record[key] = None
            record['code'] = code_for_reason(record.get('reason'))
            topic = spec['topic']
            row = payloads[topic]
            row['fieldStates'][field_id] = record
            if field_id not in values:
                continue
            if record['collectionState'] in {'unavailable', 'not_collected'}:
                continue
            public = public_contract_value(field_id, values[field_id])
            if public is None and record.get('reason') not in spec['null_reasons']:
                record.update(collectionState='unavailable', reason='read_failed',
                              code=code_for_reason('read_failed'))
                continue
            for path, value in contract_value_paths(field_id, public).items():
                target = row
                parts = path.split('.')
                for part in parts[:-1]:
                    target = target.setdefault(part, {})
                target[parts[-1]] = _safe(value)
        # Publish under one session lock: a concurrent begin_session cannot
        # split this accepted batch across two public session identities.
        with self._lock:
            if expected_session != self._session_id:
                return
            for topic, payload in payloads.items():
                states = payload['fieldStates'].values()
                payload['meta']['collectionState'] = (
                    'current' if any(r['collectionState'] in {'current', 'static'} for r in states)
                    else 'unavailable')
                self._publish(topic, payload)

    @property
    def port(self) -> int:
        with self._lock:
            return self._bound_port

    def start_if_enabled(self) -> None:
        if self._enabled:
            self._start()

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        with self._lock:
            if self._enabled == enabled:
                return
            self._enabled = enabled
        if enabled:
            self._start()
        else:
            self.stop()

    def stop(self, timeout: float | None = 2.0) -> bool:
        """停止服务并保留仍在退出的线程引用。

        返回值表示网络线程是否已经结束。调用方可在 Qt 事件循环中使用
        ``timeout=0`` 轮询；绝不能在超时后把仍运行的线程引用清空。
        """
        self._stop.set()
        loop = self._loop
        if loop and loop.is_running():
            try:
                loop.call_soon_threadsafe(lambda: None)
            except RuntimeError:
                if not loop.is_closed():
                    raise
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=None if timeout is None else max(0.0, float(timeout)))
        stopped = thread is None or not thread.is_alive()
        if stopped:
            self._finalize_stopped(thread)
        self._notify_status()
        return stopped

    def _finalize_stopped(self, thread: threading.Thread | None) -> None:
        with self._lock:
            if thread is not None and self._thread is not thread:
                return
            self._bound_port = 0
            self._loop = None
            self._thread = None
            self._clients.clear()
            self._scheduled_topics.clear()

    def begin_session(self) -> str:
        """开始新的战斗会话，使客户端可用 sessionId 区分换局。"""
        with self._lock:
            self._session_id = f"session-{uuid.uuid4().hex}"
            self._session_ordinal += 1
            self._clock_sample_seq = 0
            self._pc_fast_seen_at = None
            self._pc_published_at = None
            self._last_detail_revision = None
            self._pc_readings.clear()
            self._pc_reading_generation = None
            for _, _, _, reservation in self._encoded_payloads.values():
                reservation.release()
            self._encoded_payloads.clear()
            self._resyncs += 1
            for client in self._clients:
                client.last_sent.clear()
            for topic in (
                    "battle", "stage", "enemies", "enemy_pathing", "characters", "enemy_detail",
                    "character_detail", "deploy", "rng", "quality", *STAGE_GLOBAL_TOPICS, _STAGE_ENEMY_PREVIEW):
                self._snapshots.pop(topic, None)
                self._source_snapshots.pop(topic, None)
            # A bootstrap or an independent clock SSE replay must not reuse
            # the last battle's time while the new timer is still locating.
            self._local_clock = {'connected': False, 'meta': {
                'sessionId': self._session_id, 'sessionOrigin': self._session_origin,
                'sessionOrdinal': self._session_ordinal,
                'collectionState': 'unavailable', 'reason': 'session_changed',
                'policyGeneration': self._policy_provider().generation}}
            self._local_revisions['clock'] += 1
            self._local_revisions["modules"] += 1
            self._local_changed.notify_all()
            garrison = self._source_snapshots.get('garrison')
            if garrison is not None:
                self.publish_garrison(garrison)
            return self._session_id

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            counts = {"game": 0, "ops": 0}
            for client in self._clients:
                counts[client.kind] += 1
            return {
                "enabled": self._enabled,
                "state": ("ready" if self._bound_port and self._enabled else
                          "stopping" if self._bound_port else
                          "failed" if self._enabled and self._error else
                          "stopped" if not self._enabled else "starting"),
                "port": self._bound_port,
                "error": self._error,
                "code": "UI.WEBSOCKET_FAILED" if self._error else None,
                "gameClients": counts["game"], "opsClients": counts["ops"],
                "droppedOutboundFrames": self._dropped, "resyncCount": self._resyncs,
            }

    def _ops_payload(self) -> dict[str, Any]:
        """构造可对外发送的运维状态；端口仅供本地 UI 读取，不进入协议。"""
        local = self.status_snapshot()
        with self._lock:
            available = {topic for topic, data in self._snapshots.items()
                         if isinstance(data, dict) and data.get("meta", {}).get("collectionState") != "unavailable"}
            garrison_ready = self._snapshots.get("garrison", {}).get("status") == "active"
            if not self._source_snapshots.get("battle", {}).get("connected"):
                available.discard("battle")
        return {
            "service": {
                "state": local["state"], "enabled": local["enabled"],
                "appVersion": self._app_version, "protocolVersion": SCHEMA_VERSION,
                "uptimeSeconds": round(time.monotonic() - self._started_at, 3),
            },
            "capabilities": {
                "battle": "battle" in available, "enemies": "enemies" in available,
                "enemyPathing": "enemy_pathing" in available,
                "characters": "characters" in available, "deploy": "deploy" in available,
                "rng": "rng" in available,
                "stageGlobal": "stage_global" in available,
                "stageMap": "stage_map" in available,
                "stageUnits": "stage_units" in available,
                "garrison": garrison_ready,
            },
            "modules": {
                "timer": {"state": "ready" if "battle" in available else "unavailable"},
                "enemy": {"state": "streaming" if "enemies" in available else "unavailable"},
                "characters": {"state": "streaming" if "characters" in available else "unavailable"},
                "deploy": {"state": "ready" if "deploy" in available else "unavailable"},
                "rng": {"state": "ready" if "rng" in available else "unavailable"},
            },
            "metrics": {
                "gameClients": local["gameClients"], "opsClients": local["opsClients"],
                "droppedOutboundFrames": local["droppedOutboundFrames"],
                "resyncCount": local["resyncCount"],
            },
        }

    def detail_rate_hz(self) -> float:
        """返回当前客户端请求的最大详情采样频率；无订阅时为零。"""
        with self._lock:
            rates = [float(client.subscriptions[name]["rateHz"])
                     for client in self._clients
                     for name in ("enemy_detail", "character_detail")
                     if name in client.subscriptions]
        return max(rates, default=0.0)

    def detail_requests(self) -> dict[str, dict[str, Any]]:
        """返回详情采样需求；selected 订阅不会退化成全场详情读取。"""
        with self._lock:
            subscriptions = [
                (client.kind, copy.deepcopy(client.subscriptions))
                for client in self._clients]
        result: dict[str, dict[str, Any]] = {}
        for topic in ("enemy_detail", "character_detail"):
            rows = [topics[topic] for kind, topics in subscriptions
                    if kind == "game" and topic in topics]
            if not rows:
                result[topic] = {"rateHz": 0.0, "scopeAll": False, "ids": set()}
                continue
            result[topic] = {
                "rateHz": max(float(row["rateHz"]) for row in rows),
                "scopeAll": any(row.get("scope", "all") == "all" for row in rows),
                "ids": {
                    str(item)
                    for row in rows if row.get("scope", "all") == "selected"
                    for item in row.get("ids", ())
                },
            }
            # 全场完整详情要串行读取所有单位；把重型内存采样限制在 5Hz。
            # 协议仍可按订阅频率发送最新共享缓存，selected 单位保持最高 60Hz。
            if result[topic]["scopeAll"]:
                result[topic]["rateHz"] = min(result[topic]["rateHz"], 5.0)
        return result

    def publish_timer(self, cache: dict[str, Any], *, source_session_id: str | None = None) -> bool:
        expected_session = self.session_id if source_session_id is None else source_session_id
        # All three accepted views commit as one operation against begin_session.
        # Existing helpers use this same RLock; no game/device IO occurs here.
        with self._lock:
            return expected_session == self._session_id and self._publish_timer_locked(cache, expected_session)

    def publish_pc_battle(self, sample, *, reason='', publish_stage=False, message='',
                          policy_generation=None, domains=None, partial=False, clock_only=False,
                          preserve_clock=False) -> bool:
        """Commit a native PC clock and its runtime fields through the shared policy."""
        with self._lock:
            generation = self._policy_provider().generation
            if policy_generation is not None and generation != policy_generation:
                return False
            now = time.time()
            frame = sample.frame if sample is not None else None
            previous = self._source_snapshots.get('battle', {})
            previous_meta = previous.get('meta', {})
            same_context = (previous_meta.get('captureSource') == 'pc'
                            and previous_meta.get('policyGeneration') == generation)
            same_clock = same_context and previous.get('connected')
            latest = previous_meta.get('latestKnownFrame') if same_context else None
            if clock_only and sample is not None and type(latest) is int and frame < latest:
                return False
            # A paused clock is still being sampled during duplicate suppression.
            # Track its liveness separately from the last *published* timestamp.
            observed = time.monotonic()
            if clock_only and sample is not None:
                self._pc_fast_seen_at = observed
            elif not same_context or (sample is None and not preserve_clock):
                self._pc_fast_seen_at = None
            if frame is not None:
                latest = max(latest, frame) if type(latest) is int else frame
            meta = {'sessionId': self._session_id, 'policyGeneration': generation,
                    'sourceFrame': frame, 'latestKnownFrame': latest, 'sampledAt': now,
                    'collectionState': 'current' if sample is not None else 'unavailable',
                    'reason': reason, 'code': code_for_reason(reason), 'captureSource': 'pc'}
            cache = {'policy_generation': generation, 'last_refresh': now, 'frame_count': frame,
                     'source': 'pc', 'connected': sample is not None, 'configured': sample is not None,
                     'game_time': sample.game_time if sample is not None else None, 'message': message,
                     'collection_state': meta['collectionState'], 'reason': reason, 'latest_known_frame': latest}
            runtime = {'fixed_frame': frame, 'latest_known_frame': frame, 'frame_end': frame,
                       'frame_consistent': True if sample is not None else None,
                       'state': sample.state if sample is not None else None,
                       'speed_level': sample.speed_level if sample is not None else None,
                       'real_play_time': sample.real_play_time if sample is not None else None}
            # A domain worker may finish after the fast clock has moved on.
            # Its independently accepted domains can still be published.
            fast_active = (self._pc_fast_seen_at is not None
                           and observed - self._pc_fast_seen_at < _PC_CLOCK_REFRESH)
            recent = (self._pc_published_at is not None
                      and observed - self._pc_published_at < _PC_CLOCK_REFRESH)
            skip_clock = (partial and not clock_only and sample is not None and same_clock
                          and (latest > frame or recent or (fast_active and latest == frame)))
            keep_clock = preserve_clock and same_clock and sample is None
            published = keep_clock or skip_clock
            if not published:
                battle = self._pc_clock_fields(runtime, domains or {})
                if (clock_only and sample is not None and same_clock and recent and frame == previous_meta.get('sourceFrame')
                        and all(previous.get(k) == battle.get(k) for k in
                                ('stateCode', 'speedLevel', 'isPaused', 'timeScale', 'realPlayTime'))
                        and all(previous.get('fieldStates', {}).get(k) == battle['fieldStates'][k]
                                for k in ('battle.isPaused', 'battle.timeScale'))):
                    return False
                published = self._publish_timer_locked(cache, self._session_id, battle,
                    refresh_stage_clock=(clock_only and not same_clock) or (not clock_only and domains is None and sample is not None))
                if published:
                    self._pc_published_at = observed
            if published:
                if clock_only:
                    return True
                if domains is not None and sample is not None:
                    if domains or publish_stage or not partial:
                        self._publish_pc_domains(sample, domains, meta, partial=partial)
                elif publish_stage:
                    stage = {'stage': {'levelId': sample.level_id}} if sample is not None else {}
                    self._publish('stage', {**stage, 'meta': meta}, force=sample is None)
                    if sample is None:
                        self._pc_readings.clear()
                        self.invalidate_domains(('enemies', 'characters', 'enemy_pathing', 'enemy_detail',
                                                 'character_detail', 'deploy', 'rng',
                                                 'stage_global', 'stage_map', 'stage_units', _STAGE_ENEMY_PREVIEW), reason,
                                                latest_known_frame=latest)
                        if keep_clock:
                            self._refresh_global_clock(previous, self._policy_provider())
            return published

    def _pc_clock_fields(self, runtime, domains):
        """Only attach values fenced at this clock frame. Keep failure evidence."""
        frame = runtime['fixed_frame']
        failures = {}
        for topic, key, field_id in (('pause', 'pause_keys_active', 'battle.isPaused'),
                                     ('timeScale', 'time_scale', 'battle.timeScale')):
            reading = domains.get(topic)
            if reading is None:
                failures[field_id] = 'not_sampled'
            elif reading.get('value') is None:
                failures[field_id] = reading.get('reason') or 'read_failed'
            elif reading.get('sourceFrame', frame) != frame:
                failures[field_id] = 'frame_inconsistent'
            else:
                runtime[key] = reading['value']
        battle = self._battle(runtime)
        for field_id, reason in failures.items():
            evidence = battle['fieldStates'][field_id]
            if evidence['collectionState'] == 'unavailable':
                evidence.update(sourceFrame=None, acceptedFrame=None, reason=reason,
                                code=code_for_reason(reason) or 'CAPTURE.SOURCE_UNAVAILABLE')
        return battle

    def publish_pc_roguelike(self, values: dict, reason: str, *, policy_generation: int | None = None) -> None:
        """Publish local exploration state independently of individual battles."""
        with self._lock:
            generation = self._policy_provider().generation
            if policy_generation is not None and policy_generation != generation:
                return
            current = bool(values) and not reason
            code = None
            if not current:
                reason = reason or 'source_unavailable'
                code = code_for_reason(reason) or 'CAPTURE.SOURCE_UNAVAILABLE'
            data = {
                **(values if current else {}),
                'meta': {'captureSource': 'pc', 'collectionState': 'current' if current else 'unavailable',
                         'reason': reason, 'code': code,
                         'policyGeneration': generation},
            }
            previous = self._source_snapshots.get('roguelike', {})
            if ({key: value for key, value in previous.items() if key != 'meta'}
                    == {key: value for key, value in data.items() if key != 'meta'}
                    and all(previous.get('meta', {}).get(key) == value for key, value in data['meta'].items())):
                return
            self._publish('roguelike', data, force=not current)

    def _publish_pc_domains(self, sample, domains, meta, *, partial=False):
        policy = self._policy_provider()
        if policy.generation != meta['policyGeneration']:
            return
        stage_topics = (('total_enemies', 'totalEnemies'), ('pause', 'isPaused'), ('map', 'map'),
                        ('timeScale', 'timeScale'), ('mapId', 'mapId'), ('mapRuntime', 'mapRuntime'),
                        ('killedEnemies', 'killedEnemies'), ('missedEnemies', 'missedEnemies'),
                        ('lifePoints', 'lifePoints'), ('currentCost', 'currentCost'), ('mode', 'mode'))
        cached = domains
        if partial:
            if self._pc_reading_generation != policy.generation:
                self._pc_readings.clear()
                self._pc_reading_generation = policy.generation
            retained = {'waves', 'enemy_spawn_plan', *(name for name, _ in stage_topics)}
            for name, reading in domains.items():
                if name not in retained:
                    continue
                record = {'sourceFrame': sample.frame, **copy.deepcopy(reading)}
                if record.get('value') is None and record.get('reason'):
                    record['sourceFrame'] = self._pc_readings.get(name, {}).get('sourceFrame')
                self._pc_readings[name] = record
            cached = self._pc_readings

        def source_frame(reading):
            return reading.get('sourceFrame', sample.frame)

        def domain_meta(reading):
            if reading.get('value') is not None:
                frame = source_frame(reading)
                return {**meta, 'frameConsistent': True, 'sourceFrame': frame, 'acceptedFrame': frame}
            reason = reading.get('reason') or 'not_collected'
            return {**meta, 'collectionState': 'unavailable', 'sourceFrame': None,
                    'frameConsistent': False, 'reason': reason,
                    'code': code_for_reason(reason) or 'CAPTURE.SOURCE_UNAVAILABLE'}

        if _STAGE_ENEMY_PREVIEW in domains:
            reading = domains[_STAGE_ENEMY_PREVIEW]
            self._publish(_STAGE_ENEMY_PREVIEW, {**(reading.get('value') or {}), 'meta': domain_meta(reading)})

        for topic, domain in (('enemies', 'enemy'), ('characters', 'character')):
            if partial and topic not in domains:
                continue
            reading = domains.get(topic, {})
            frame = source_frame(reading)
            items = []
            rows = [(values, usable, frame) for values, usable in reading.get('value') or ()]
            if topic == 'enemies' and reading.get('value') is not None:
                plan = cached.get('enemy_spawn_plan', {}).get('value')
                if plan is not None:
                    plan_frame = source_frame(cached['enemy_spawn_plan'])
                    rows.extend((values, usable, plan_frame) for values, usable in plan[0])
            for values, usable, row_frame in rows:
                if 'action' in values:
                    values = {**values, 'action': _public_action(domain, values['action'])}
                if topic == 'enemies' and 'pathing' in values:
                    values = {**values, 'pathing': _validate_pathing_frame(_public_pathing(values['pathing']), row_frame)}
                items.append(self._pc_unit(domain, values, usable, row_frame, policy))
            for values, usable, last_live_frame in reading.get('departures', ()):
                items.append(self._pc_departure(values, usable, last_live_frame, sample.frame, policy))
            payload = {'items': items, 'meta': domain_meta(reading)}
            if topic == 'characters':
                summary = domains.get('character_damage_summary', {}).get('value')
                if summary is not None:
                    payload['globalDamageSummary'] = self._pc_unit(domain, *summary,
                        source_frame(domains['character_damage_summary']), policy)
            self._publish(topic, payload)
            detail_topic = domain + '_detail'
            if detail_topic in domains:
                details = domains[detail_topic]
                fields_by_id = details.get('value') or {}
                selected_items = [self._pc_detail(item, fields_by_id[item['id']], detail_topic, source_frame(details), policy)
                                  for item in items if item['id'] in fields_by_id and item.get('lifecycle') != 'departed']
                self._publish(detail_topic, {'items': selected_items, 'loading': False, 'meta': domain_meta(details)})
            if topic == 'enemies':
                routes = [{'id': item['id'], 'pathing': item['pathing'], 'fieldStates': item['fieldStates']}
                          for item in items if 'pathing' in item and item.get('lifecycle') != 'departed']
                self._publish('enemy_pathing', {'items': routes, 'meta': domain_meta(reading)})

        operations = domains.get('deployment', {})
        recording = operations.get('value') or {}
        stage_read = domains.get('stage_info', {})
        stage_info = stage_read.get('value') or {'levelId': sample.level_id}
        stage_source = stage_read if stage_read.get('value') is not None else operations
        stage = {'stage': stage_info, 'meta': {**meta, 'sourceFrame': source_frame(stage_source)}}
        if 'squad' in recording:
            stage['squad'] = recording['squad']
        if not partial or 'stage_info' in domains or 'deployment' in domains or 'stage' not in self._source_snapshots:
            self._publish('stage', stage)
        deploy = {'events': recording['events']} if 'events' in recording else {}
        journal = domains.get('journal', {})
        if journal.get('value') is not None:
            deploy['journal'] = journal['value']
        deploy_source = operations if 'events' in recording else journal
        deploy_evidence = {'value': deploy or None, 'reason': operations.get('reason') or journal.get('reason'),
                           'sourceFrame': source_frame(deploy_source)}
        if not partial or 'deployment' in domains or 'journal' in domains:
            self._publish('deploy', {**deploy, 'meta': domain_meta(deploy_evidence)})
        rng = domains.get('rng', {})
        if not partial or 'rng' in domains:
            self._publish('rng', {**_rng_payload(rng.get('value') or {}), 'meta': domain_meta(rng)})

        frame = sample.frame
        latest = meta['latestKnownFrame']
        state_names = {0: 'none', 1: 'inited', 2: 'playing', 3: 'finished'}
        values = {'stage_global.state': {'state': state_names.get(sample.state), 'stateCode': sample.state}}
        records = {'stage_global.state': collection_record(frame, frame, policy.generation, 'current')}
        if sample.speed_level is not None:
            values['stage_global.speedLevel'] = sample.speed_level
            records['stage_global.speedLevel'] = collection_record(frame, frame, policy.generation, 'current')
        for topic, name in stage_topics:
            reading = cached.get(topic, {})
            field = 'stage_global.' + name
            if partial and topic in ('pause', 'timeScale'):
                battle = self._source_snapshots.get('battle', {})
                evidence = battle.get('fieldStates', {}).get('battle.' + name, {})
                if evidence.get('generation') == policy.generation and evidence.get('collectionState') == 'current':
                    reading = {'value': battle.get(name), 'sourceFrame': evidence['sourceFrame']}
                elif 'fieldStates' in battle:
                    reading = {'value': None, 'reason': evidence.get('reason') or 'source_unavailable'}
            value = reading.get('value')
            if value is not None or (topic == 'mapId' and reading and not reading.get('reason')):
                values[field] = value
                accepted = source_frame(reading)
                records[field] = collection_record(accepted, latest, policy.generation,
                                                   'static' if topic in ('map', 'mapId') else 'current',
                                                   'not_provided' if value is None else '', accepted_frame=accepted)
            elif reading.get('reason'):
                records[field] = collection_record(reading.get('sourceFrame'), latest, policy.generation,
                                                   'unavailable', reading['reason'])
        wave_read = cached.get('waves', {})
        waves = wave_read.get('value') or {}
        selection = waves.get('_nextSelection') or (waves.get('nextWave') or {}).get('nextSelection')
        for key in WAVE_FIELDS:
            field = 'stage_global.' + key
            if not policy.enabled(field):
                continue
            if key in waves:
                reason = ''
                if key in ('nextWave', 'nextWaveEnemies'):
                    reason = {'none': 'no_next_wave', 'pending': 'selection_pending'}.get(selection, '')
                if key == 'waveWait' and waves[key].get('remainingSeconds') is None:
                    reason = 'timing_basis_unverified'
                values[field] = waves[key]
                accepted = source_frame(wave_read)
                records[field] = collection_record(accepted, latest, policy.generation, 'current', reason,
                                                   accepted_frame=accepted)
            elif wave_read.get('reason'):
                records[field] = collection_record(wave_read.get('sourceFrame'), latest, policy.generation,
                                                   'unavailable', wave_read['reason'])
        # Each PC read scope already passed its own frame fence. A mixed
        # aggregate carries per-field evidence and no shared runtime frame.
        frames = {frame, *(record['sourceFrame'] for record in records.values() if record['sourceFrame'] is not None)}
        frames.update(source_frame(reading) for reading in domains.values() if reading.get('value') is not None)
        runtime_frame = frame if not partial and len(frames) == 1 else None
        self.publish_stage_global({'stage_global': {'values': values, 'field_states': records,
            'meta': {'sourceSessionId': meta['sessionId'], 'latestKnownFrame': latest, 'runtimeFrame': runtime_frame}},
            'fixed_frame': runtime_frame, 'frame_consistent': True, 'policy_generation': policy.generation})

    @staticmethod
    def _pc_unit(domain, values, usable, frame, policy):
        states = {}
        for spec in FIELDS_BY_DOMAIN[domain]:
            enabled = policy.enabled(spec.id)
            accepted = enabled and spec.id.split('.', 1)[1] in usable
            state = ('current' if accepted else 'unavailable') if enabled else 'not_collected'
            states[spec.id] = collection_record(frame if accepted else None, frame, policy.generation, state,
                'pc_field_unverified' if enabled and not accepted else '', accepted_frame=frame if accepted else None)
        return {**values, 'fieldStates': states}

    @staticmethod
    def _pc_departure(values, usable, last_live_frame, frame, policy):
        terminal_fields = {'life_status', 'end_frame', 'end_reason', 'finish_reason'}
        states = {}
        for spec in FIELDS_BY_DOMAIN['enemy']:
            key = spec.id.split('.', 1)[1]
            enabled = policy.enabled(spec.id)
            observed = values['endFrame'] if key in terminal_fields else (
                last_live_frame.get(key) if isinstance(last_live_frame, dict) else last_live_frame)
            state = 'not_collected' if not enabled else 'historical' if key in usable else 'unavailable'
            states[spec.id] = collection_record(observed if state == 'historical' else None, frame,
                policy.generation, state, 'departed' if state == 'historical' else 'departure_not_observed')
        item = {**values, 'fieldStates': states}
        if 'action' in item:
            item['action'] = _public_action('enemy', item['action'])
        if 'pathing' in item:
            item['pathing'] = _public_pathing(item['pathing'])
        return item

    @staticmethod
    def _pc_detail(basic, values, topic, frame, policy):
        skill_source = basic['fieldStates'][topic.split('_', 1)[0] + '.skill']
        skills = basic.get('skills', ()) if topic == 'enemy_detail' else [basic['skill']] if basic.get('skill') else []
        detail = _detail(SimpleNamespace(attributes=values.get('attributes', {}),
                                         raw_attributes=values.get('rawAttributes', {}), buffs=values.get('buffs', ()),
                                         skills=skills), basic, policy=policy)
        for key in ('talents', 'dynamicAbilities', 'equipment', 'deckBuffBlackboard', 'attackRange',
                    'globalBuffs', 'specialShield', 'specialShieldMask', 'specialShieldSources'):
            if key in values:
                detail[key] = _safe(values[key])
        for spec in FIELDS_BY_DOMAIN[topic]:
            key = spec.id.split('.', 1)[1]
            if key == 'effectFrames' and spec.id in detail['fieldStates']:
                continue
            if not policy.enabled(spec.id):
                state = 'not_collected'
            elif key in values or key == 'skills' and skill_source['collectionState'] == 'current':
                state = 'current'
            else:
                state = 'unavailable'
            reason = ''
            if state == 'unavailable':
                reason = 'not_applicable' if (topic, key) in (
                    ('enemy_detail', 'equipment'), ('character_detail', 'specialShield')) else 'pc_field_unverified'
            detail['fieldStates'][spec.id] = collection_record(frame if state == 'current' else None, frame,
                policy.generation, state, reason)
        return detail

    def _publish_timer_locked(self, cache, expected_session, runtime=None, *, refresh_stage_clock=True):
        timer = copy.deepcopy(cache)
        if timer.get("policy_generation", self._policy_provider().generation) != self._policy_provider().generation:
            return False
        with self._lock:
            current_state = self._snapshots.get("battle", {}).get("state", "unknown")
        update = {
            "state": "unavailable" if not timer.get("connected") else current_state,
            "gameTime": _safe(timer.get("game_time")),
            "fixedFrame": _safe(timer.get("frame_count")),
            "clockSource": _safe(timer.get("source")),
            "connected": bool(timer.get("connected")),
            "configured": bool(timer.get("configured")),
            "sampledAt": _safe(timer.get("last_refresh")),
            "message": _safe(timer.get("message")),
            "meta": {"sessionId": expected_session,
                     "sourceFrame": timer.get("frame_count"),
                     "latestKnownFrame": timer.get("latest_known_frame", timer.get("frame_count")),
                     "collectionState": timer.get("collection_state", "current"), "sampledAt": timer.get("last_refresh"),
                     "policyGeneration": timer.get("policy_generation", self._policy_provider().generation)},
        }
        policy = self._policy_provider()
        self._clock_sample_seq += 1
        update['meta']['clockSampleSeq'] = self._clock_sample_seq
        clock_valid = (timer.get('connected') is True
                       and timer.get('collection_state', 'current') == 'current')
        def timer_value_valid(spec):
            return update.get(spec.paths[0]) is not None and (
                spec.id in {'battle.connected', 'battle.configured', 'battle.message'} or clock_valid)
        update["fieldStates"] = {spec.id: collection_record(
            timer.get("frame_count"), update['meta']['latestKnownFrame'], policy.generation,
            "not_collected" if not policy.enabled(spec.id) else
            "current" if timer_value_valid(spec) else "unavailable",
            "" if timer_value_valid(spec) else timer.get('reason') or 'timer_unavailable')
            for spec in FIELD_REGISTRY.values() if spec.domain == "battle" and spec.group == "timer"}
        if runtime is not None:
            if not timer.get('connected'):
                runtime['state'] = 'unavailable'
                for field_id, record in runtime['fieldStates'].items():
                    if policy.enabled(field_id):
                        reason = timer.get('reason', '')
                        record.update(collectionState='unavailable', reason=reason, code=code_for_reason(reason),
                                      latestKnownFrame=update['meta']['latestKnownFrame'])
            update = {**update, **runtime, 'fieldStates': {**update['fieldStates'], **runtime['fieldStates']}}
            reason = timer.get('reason', '')
            update['meta'].update(reason=reason, code=code_for_reason(reason), captureSource='pc')
        self._merge_battle(update)
        if expected_session != self._session_id:
            return False
        if refresh_stage_clock:
            self._refresh_global_clock(update, policy)
        with self._local_changed:
            if (expected_session == self._session_id
                    and policy.generation == self._policy_provider().generation):
                update['meta']['sessionId'] = self._session_id
                update['meta']['sessionOrigin'] = self._session_origin
                update['meta']['sessionOrdinal'] = self._session_ordinal
                self._local_clock = self._project_topic('battle', update, policy, 'collect')
                self._local_revisions['clock'] += 1
                self._local_changed.notify_all()
                return True
        return False

    def _refresh_global_clock(self, clock, policy):
        """Reuse the accepted main clock even while shared entity IO is stopped.

        Only clock leaves change; existing runtime fields retain their original
        frames. Map/layout topics are not retransformed on every timer tick.
        """
        with self._lock:
            if (policy.generation != self._policy_provider().generation
                    or clock.get('meta', {}).get('sessionId') != self._session_id):
                return
            payload = copy.deepcopy(self._source_snapshots.get('stage_global', {}))
            values = payload.setdefault('clock', {})
            states = payload.setdefault('fieldStates', {})
            for key in ('gameTime', 'fixedFrame'):
                field_id = 'stage_global.' + key
                record = copy.deepcopy(clock['fieldStates']['battle.' + key])
                if not policy.enabled(field_id):
                    record.update(collectionState='not_collected', reason='not_collected')
                states[field_id] = record
                if record['collectionState'] == 'current':
                    values[key] = clock.get(key)
                else:
                    values.pop(key, None)
            payload['meta'] = {**payload.get('meta', {}), 'sourceFrame': None,
                'latestKnownFrame': clock.get('fixedFrame'), 'sampledAt': clock.get('sampledAt'),
                'policyGeneration': policy.generation, 'sessionId': self._session_id}
            if any(record.get('collectionState') in {'current', 'static'} for record in states.values()):
                payload['meta']['collectionState'] = 'current'
            else:
                payload['meta']['collectionState'] = 'unavailable'
            # Local workspaces already receive clock via the narrow SSE lane.
            # Re-encoding the entire wave list for every clock tick would undo
            # that separation. External stage_global subscribers still refresh.
            self._publish('stage_global', payload, notify_local=False)

    def publish_stage_global(self, snapshot):
        """Aggregate shared-worker inputs; this boundary never accesses memory."""
        from .stage_global_state import StageGlobalStateService
        raw = snapshot.get('stage_global', {})
        if not isinstance(raw, dict):
            return
        policy = self._policy_provider()
        if snapshot.get('policy_generation', policy.generation) != policy.generation:
            return
        source_session = raw.get('meta', {}).get('sourceSessionId', self.session_id)
        with self._lock:
            if source_session != self._session_id:
                return
            # The pure aggregator only reads these immutable canonical values.
            # Borrow under the publication lock instead of deep-copying the full
            # roster (including departed/unspawned enemies and unused details).
            # Selected layout leaves are copied by build; public accepted_sources
            # deliberately retains its defensive-copy contract.
            sources = {topic: self._source_snapshots.get(topic)
                       for topic in ('battle', 'stage', 'enemies', 'characters')}
            result = StageGlobalStateService().build(raw, sources.get('battle'), sources.get('stage'),
                sources.get('enemies'), sources.get('characters'), policy,
                runtime_frame=snapshot.get('fixed_frame'),
                frame_consistent=snapshot.get('frame_consistent', False),
                source_epoch=snapshot.get('_history_epoch'))
            meta = dict(result['batch_meta'])
            self.publish_fields('stage_global', result['values'], field_states=result['field_states'],
                source_frame=meta.pop('sourceFrame'), latest_known_frame=meta.pop('latestKnownFrame'),
                frame_consistent=meta.pop('frameConsistent'), policy_generation=meta.pop('policyGeneration'),
                batch_meta={**meta, 'sourceSessionId': source_session})

    def publish_garrison(self, snapshot: dict[str, Any]) -> None:
        """Publish the optional garrison stream using its own capture identity."""
        data = project_garrison_game_topic(snapshot)
        self._publish('garrison', data, force=data.get('status') != 'active')

    def publish_runtime(self, snapshot: dict[str, Any]) -> None:
        policy = self._policy_provider()
        if snapshot.get("policy_generation", policy.generation) != policy.generation:
            return
        if not snapshot.get("frame_consistent", True):
            failed_battle = self._battle(snapshot)
            for record in failed_battle["fieldStates"].values():
                record.update(collectionState="unavailable", reason="frame_inconsistent")
            self._merge_battle(failed_battle)
            self.publish_enemy_pathing(snapshot, force_unavailable=True)
            # Commit the final invalidation once. Publishing the previous
            # payload first could broadcast old HP/position as still current.
            with self._lock:
                previous = copy.deepcopy(self._snapshots.get("enemies", {}))
            if isinstance(previous.get("items"), list):
                for item in previous["items"]:
                    if isinstance(item, dict):
                        item["pathing"] = _invalidate_public_pathing(
                            _public_pathing(item.get("pathing")),
                            "frame_inconsistent")
            self._publish("quality", self._quality(snapshot))
            meta = self._runtime_meta(snapshot, False, reason="frame_inconsistent")
            self._publish("characters", {"items": [], "meta": meta}, force=True)
            self._publish("enemies", {"items": [
                {"id": item.get("id"), "pathing": item.get("pathing")}
                for item in previous.get("items", [])], "meta": meta}, force=True)
            if snapshot.get("external_detail_error"):
                # This independent producer explicitly failed. Core rejection
                # must not swallow its notice or lend it rejected core values.
                self._publish_runtime_details(snapshot, policy, [], [])
            return
        sample_frame = snapshot.get("fixed_frame", snapshot.get("sample_frame"))
        enemies = [_enemy_basic(entity, index) for index, entity in enumerate(snapshot.get("enemies", ()), 1)]
        for basic in enemies:
            basic["pathing"] = _validate_pathing_frame(
                basic["pathing"], sample_frame)
        characters = [_character_basic(entity, index) for index, entity in enumerate(snapshot.get("characters", ()), 1)]
        self._merge_battle(self._battle(snapshot))
        active_pairs = [
            (entity, basic) for entity, basic in
            zip(snapshot.get("enemies", ()), enemies)
            if getattr(entity, "lifecycle", "active") == "active"
        ]
        pathing_invalid = any(
            not basic["pathing"].get("available")
            or not basic["pathing"].get("consistent")
            or not basic["pathing"].get("pathIdentityStable")
            for _entity, basic in active_pairs
        )
        self._publish(
            "enemies", {"items": enemies if snapshot.get("ok", True) else [],
                        "meta": self._runtime_meta(snapshot, snapshot.get("ok", True))}, force=pathing_invalid)
        # Reuse only this invocation's whitelisted, frame-validated routes.
        # _publish retains its defensive copy and policy/session checks.
        self._publish_prepared_enemy_pathing(snapshot, [
            {"id": basic["id"], "pathing": basic["pathing"]} for basic in enemies])
        character_ok = snapshot.get("character_ok", True)
        character_reason = snapshot.get("character_msg") or "character_read_failed"
        self._publish("characters", {"items": characters if character_ok else [],
            "globalDamageSummary": (_character_basic(snapshot["global_damage_summary"], 0)
                                     if snapshot.get("global_damage_summary") is not None else None),
            "meta": self._runtime_meta(snapshot, character_ok, reason=character_reason)})
        self._publish_runtime_details(snapshot, policy, enemies, characters)
        self._publish("quality", self._quality(snapshot))

    def _publish_runtime_details(self, snapshot, policy, enemies, characters) -> None:
        """Publish independently revised detail results, preserving their field evidence."""
        character_ok = snapshot.get("character_ok", True)
        character_reason = snapshot.get("character_msg") or "character_read_failed"
        detail_revision = snapshot.get("external_detail_revision")
        selected_detail = snapshot.get("detail_enemy") is not None or snapshot.get("detail_character") is not None
        if (selected_detail or (isinstance(detail_revision, int)
                and detail_revision != self._last_detail_revision)):
            self._last_detail_revision = detail_revision
            external_enemies = list(snapshot.get("external_enemy_details", ()))
            external_characters = list(snapshot.get("external_character_details", ()))
            # Local detail is a producer too: it must work without a WS client.
            for key, rows in (("detail_enemy", external_enemies), ("detail_character", external_characters)):
                selected = snapshot.get(key)
                if selected is not None and all(getattr(row, "addr", None) != getattr(selected, "addr", None) for row in rows):
                    rows.append(selected)
            live_enemy_basics = {getattr(entity, "addr", None): basic
                                 for entity, basic in zip(snapshot.get("enemies", ()), enemies)}
            live_enemy_entities = {getattr(entity, "addr", None): entity
                                   for entity in snapshot.get("enemies", ())
                                   if snapshot.get("frame_consistent", True)}
            live_character_basics = {getattr(entity, "addr", None): basic
                                     for entity, basic in zip(snapshot.get("characters", ()), characters)}
            # An external task failure is independent of the core-domain guard.
            # Report it using existing metadata without erasing independently
            # accepted local details or changing their original field states.
            detail_error = snapshot.get("external_detail_error")
            self._publish("enemy_detail", {"items": [
                _detail(entity, _detail_basic(entity, index, live_enemy_basics, _enemy_basic),
                        primary_enemy=live_enemy_entities.get(getattr(entity, "addr", None)),
                        policy=policy)
                for index, entity in enumerate(external_enemies, 1)
            ], "loading": bool(snapshot.get("external_detail_loading") or snapshot.get("detail_loading")),
                "meta": self._runtime_meta(snapshot,
                    snapshot.get("ok", True) and not detail_error, reason=detail_error)})
            self._publish("character_detail", {"items": [
                _detail(entity, _detail_basic(entity, index, live_character_basics, _character_basic), policy=policy)
                for index, entity in enumerate(external_characters, 1)
            ], "loading": bool(snapshot.get("external_detail_loading") or snapshot.get("character_detail_loading")),
                "meta": self._runtime_meta(snapshot, character_ok and not detail_error,
                    reason=detail_error or character_reason)})

    @staticmethod
    def _runtime_meta(snapshot: dict[str, Any], ok: bool, *, reason: str | None = None) -> dict[str, Any]:
        return {"sourceFrame": snapshot.get("fixed_frame"),
                "policyGeneration": snapshot.get("policy_generation"),
                "latestKnownFrame": snapshot.get("latest_known_frame"),
                "acceptedFrame": snapshot.get("frame_end"),
                "sampledAt": snapshot.get("sampled_at"), "acceptedAt": snapshot.get("accepted_at"),
                "collectionState": "current" if ok else "unavailable",
                "reason": "" if ok else (reason or snapshot.get("msg") or "read_failed"),
                "frameConsistent": bool(snapshot.get("frame_consistent", True))}

    def publish_enemy_pathing(
        self, snapshot: dict[str, Any], *, force_unavailable: bool = False,
    ) -> None:
        """Publish a narrow, high-rate, same-frame enemy path snapshot.

        The payload is rebuilt from the current runtime entities every time. On a
        frame guard failure we explicitly publish unavailable records rather than
        retaining the preceding valid route in the topic cache.
        """
        sample_frame = snapshot.get("fixed_frame", snapshot.get("sample_frame"))
        consistent = bool(snapshot.get("frame_consistent", True))
        items = []
        for index, entity in enumerate(snapshot.get("enemies", ()), 1):
            pathing = _validate_pathing_frame(
                _public_pathing(getattr(entity, "pathing", None)), sample_frame)
            if force_unavailable or not consistent:
                pathing = _invalidate_public_pathing(
                    pathing, "frame_inconsistent")
            items.append({
                "id": entity_public_id("enemy", entity, index),
                "pathing": pathing,
            })
        self._publish_prepared_enemy_pathing(
            snapshot, items, force_unavailable=force_unavailable)

    def _publish_prepared_enemy_pathing(
        self, snapshot: dict[str, Any], items: list[dict[str, Any]], *,
        force_unavailable: bool = False,
    ) -> None:
        """Internal same-call handoff; callers must whitelist and validate first."""
        sample_frame = snapshot.get("fixed_frame", snapshot.get("sample_frame"))
        consistent = bool(snapshot.get("frame_consistent", True))
        active_pathing = [
            item["pathing"] for entity, item in
            zip(snapshot.get("enemies", ()), items)
            if getattr(entity, "lifecycle", "active") == "active"
        ]
        all_paths_consistent = consistent and not force_unavailable and all(
            path.get("available") and path.get("consistent")
            and path.get("pathIdentityStable") for path in active_pathing)
        self._publish("enemy_pathing", {
            "sampleFrame": _safe(sample_frame),
            "consistent": all_paths_consistent,
            "items": items,
            "meta": self._runtime_meta(snapshot, consistent and not force_unavailable),
        }, force=not all_paths_consistent)

    def publish_deploy(self, events: list[Any], stage: dict[str, Any], squad: list[Any], journal: list[Any],
                       *, metadata: dict[str, Any] | None = None) -> None:
        meta = dict(metadata or {})
        if meta.get("policy_generation", self._policy_provider().generation) != self._policy_provider().generation:
            return
        public_meta = {"sourceFrame": meta.get("source_frame"), "latestKnownFrame": meta.get("latestKnownFrame"),
                       "policyGeneration": meta.get("policy_generation", self._policy_provider().generation),
                       "sampledAt": meta.get("sampled_at"),
                       "collectionState": meta.get("collection_state", "current"), "reason": meta.get("reason", "")}
        if public_meta['collectionState'] == 'unavailable':
            # Missing reads aren't valid empty arrays, including for self-checks.
            self._publish('stage', {'meta': public_meta})
            self._publish('deploy', {'meta': public_meta})
            return
        self._publish("stage", {"stage": _safe(stage), "squad": _safe(squad), "meta": public_meta})
        self._publish("deploy", {"events": _safe(events), "journal": _safe(journal), "meta": public_meta})

    def publish_rng(self, snapshot: dict[str, Any]) -> None:
        if snapshot.get("policyGeneration", self._policy_provider().generation) != self._policy_provider().generation:
            return
        self._publish("rng", {**_rng_payload(snapshot), "meta": {
            "sourceFrame": snapshot.get("sourceFrame"), "latestKnownFrame": snapshot.get("latestKnownFrame"),
            "sampledAt": snapshot.get("sampledAt"), "policyGeneration": snapshot.get("policyGeneration"),
            "collectionState": snapshot.get("collectionState", "current")}})

    def _battle(self, snap: dict[str, Any]) -> dict[str, Any]:
        """构造敌我完整帧的补充字段，不覆盖计时器链的权威时钟。"""
        state_code = snap.get("state")
        state_names = {0: "idle", 1: "initializing", 2: "playing", 3: "finished"}
        paused = snap.get("pause_keys_active")
        if not isinstance(paused, bool):
            paused = snap.get("paused_snapshot")
        if not isinstance(paused, bool):
            paused = None
        # time_scale is now the independently read native Unity getter value.
        # Neither a pause key nor saved originTimeScale proves the engine value.
        effective_scale = _safe(snap.get("time_scale"))
        values = {"state": state_names.get(state_code, "unknown"), "stateCode": _safe(state_code),
                "speedLevel": _safe(snap.get("speed_level")),
                "timeScale": effective_scale, "isPaused": paused,
                "frameConsistent": snap.get("frame_consistent", True),
                "realPlayTime": _safe(snap.get("real_play_time"))}
        policy = self._policy_provider()
        values["fieldStates"] = {spec.id: collection_record(
            snap.get("fixed_frame"), snap.get("latest_known_frame"), policy.generation,
            "not_collected" if not policy.enabled(spec.id) else
            "current" if values.get(spec.paths[0]) is not None else "unavailable",
            accepted_frame=snap.get("frame_end"))
            for spec in FIELD_REGISTRY.values() if spec.domain == "battle" and spec.group == "runtime"}
        return values

    def _merge_battle(self, update: dict[str, Any]) -> None:
        """合并计时器与敌我帧，保证 battle 主题始终使用固定字段集合。"""
        empty = {
            "state": "unknown", "stateCode": None, "gameTime": None,
            "fixedFrame": None, "clockSource": None, "connected": False,
            "configured": False, "sampledAt": None, "message": "",
            "speedLevel": None, "timeScale": None, "isPaused": None,
            "frameConsistent": None,
        }
        with self._lock:
            merged = {**empty, **self._source_snapshots.get("battle", {}), **update}
            merged["fieldStates"] = {**self._source_snapshots.get("battle", {}).get("fieldStates", {}),
                                     **update.get("fieldStates", {})}
        self._publish("battle", merged)

    def _quality(self, snap: dict[str, Any]) -> dict[str, Any]:
        io_metrics = snap.get("io_metrics")
        return {"sampleHz": _safe(snap.get("sample_hz")), "loopMs": _safe(snap.get("loop_ms")),
                "frameMs": _safe(snap.get("frame_ms")),
                "ioMs": _safe(io_metrics.get("io_ms") if isinstance(io_metrics, dict) else None),
                "frameConsistent": bool(snap.get("frame_consistent", True)),
                "pausedSnapshot": snap.get("paused_snapshot") if isinstance(
                    snap.get("paused_snapshot"), bool) else None,
                "droppedOutboundFrames": self._dropped, "resyncCount": self._resyncs}

    def _mark_clock_changes(self, published, policy):
        """WS-only evidence survives coalescing, without replaying hidden values."""
        meta = published.get('meta', {})
        seq = meta.get('clockSampleSeq')
        if (meta.get('captureSource') != 'pc' or seq is None
                or meta.get('collectionState') != 'current'):
            return
        previous = self._snapshots.get('battle', {})
        old_meta = previous.get('meta', {})
        states = published['fieldStates'] = dict(published.get('fieldStates', {}))
        for key in ('isPaused', 'timeScale'):
            field_id = 'battle.' + key
            record = states.get(field_id)
            if (not record or record.get('generation') != policy.generation or not policy.enabled(field_id)
                    or not policy.enabled(field_id, 'publish')):
                continue
            old = previous.get('fieldStates', {}).get(field_id, {})
            # First sample after a gap in ownership is a baseline, not an edge.
            evidence = {'changeSeq': 0}
            if ('changeSeq' in old and old_meta.get('sessionId') == meta['sessionId']
                    and old_meta.get('policyGeneration') == policy.generation):
                before = old.get('collectionState')
                after = record.get('collectionState')
                if before != after or published.get(key) != previous.get(key):
                    kind = 'value'
                    if after != 'current':
                        kind = 'lost'
                    elif before != 'current':
                        kind = 'recovered'
                    evidence = {'changeSeq': old['changeSeq'] + 1, 'changeKind': kind,
                                'changedAtSampleSeq': seq, 'changedAtFrame': record.get('sourceFrame')}
                else:
                    evidence = {name: old[name] for name in
                                ('changeSeq', 'changeKind', 'changedAtSampleSeq', 'changedAtFrame') if name in old}
            states[field_id] = {**record, **evidence}

    def _publish(self, topic: str, data: Any, *, force: bool = False,
                 notify_local: bool = True) -> None:
        with self._lock:
            policy = self._policy_provider()
            expected = data.get("meta", {}).get("policyGeneration") if isinstance(data, dict) else None
            if expected is not None and expected != policy.generation:
                return
            session = data.get("meta", {}).get("sessionId") if isinstance(data, dict) else None
            if session is not None and session != self._session_id:
                return
            source_session = self._session_id
            session_meta = {"sessionId": source_session, "sessionOrigin": self._session_origin,
                            "sessionOrdinal": self._session_ordinal}
            self._publication_ticket += 1
            ticket = self._publication_ticket
        # Detach from producer-owned values once. Consumers may share accepted
        # branches read-only, but caller data must never bypass this boundary.
        safe_data = _safe(data)
        if isinstance(safe_data, dict):
            safe_data["meta"] = {**safe_data.get("meta", {}), **session_meta}
        collected = self._project_topic(topic, safe_data, policy, "collect")
        published = self._project_topic(topic, collected, policy, "publish", masked=True)
        with self._lock:
            if (source_session != self._session_id
                    or policy.generation != self._policy_provider().generation
                    or ticket < self._committed_tickets.get(topic, 0)):
                return
            self._committed_tickets[topic] = ticket
            if topic == 'battle':
                self._mark_clock_changes(published, policy)
            self._source_snapshots[topic] = collected
            self._snapshots[topic] = published
            encoded = self._encoded_payloads.pop(topic, None)
            if encoded is not None:
                encoded[3].release()
            if notify_local:
                self._topic_versions[topic] = self._topic_versions.get(topic, 0) + 1
            if topic != 'battle' and notify_local:
                self._local_revisions['modules'] += 1
                self._local_changed.notify_all()
            if force:
                # 失效消息不能受正常主题频率限制，否则客户端仍会在限流窗口
                # 内使用上一帧路径。清除该主题发送时刻，使下一广播立即送达。
                for client in self._clients:
                    client.last_sent.pop(topic, None)
            loop = self._loop
            interested = any(topic in client.subscriptions for client in self._clients)
            if (not interested or not loop or not loop.is_running()
                    or topic in self._scheduled_topics):
                return
            self._scheduled_topics.add(topic)
        try:
            loop.call_soon_threadsafe(
                lambda name=topic: asyncio.create_task(self._broadcast_latest(name)))
        except RuntimeError:
            if not loop.is_closed():
                raise
            with self._lock:
                if self._loop is loop:
                    self._scheduled_topics.discard(topic)

    def _start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._error = ""
            self._thread = threading.Thread(target=self._run, name="ak-websocket-api", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        current = threading.current_thread()
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            logging.getLogger(__name__).exception("WebSocket 服务异常退出",
                extra={"evt": "websocket.service", "code": "UI.WEBSOCKET_FAILED"})
            with self._lock:
                self._error = f"{type(exc).__name__}: {exc}"
        finally:
            self._finalize_stopped(current)
            self._notify_status()

    async def _serve(self) -> None:
        import websockets
        from websockets.asyncio.connection import Connection
        from websockets.asyncio.server import ServerConnection

        admitted = set()

        class BoundedConnection(ServerConnection):
            def connection_made(self, transport):
                if len(admitted) >= _MAX_CONNECTIONS:
                    # Initialize cleanup without starting a handshake task.
                    Connection.connection_made(self, transport)
                    transport.abort()
                else:
                    admitted.add(self)
                    super().connection_made(transport)

            def connection_lost(self, error):
                admitted.discard(self)
                super().connection_lost(error)

        self._loop = asyncio.get_running_loop()
        heartbeat = asyncio.create_task(self._heartbeat_loop())
        try:
            async with websockets.serve(self._handler, HOST, self._port,
                                        create_connection=BoundedConnection) as server:
                with self._lock:
                    self._bound_port = server.sockets[0].getsockname()[1]
                self._notify_status()
                while not self._stop.is_set():
                    if heartbeat.done():
                        heartbeat.result()
                        break
                    await asyncio.sleep(0.1)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
        await asyncio.gather(*(client.websocket.close(code=1001, reason="service stopped") for client in list(self._clients)), return_exceptions=True)

    async def _heartbeat_loop(self) -> None:
        """即使游戏未运行，也持续向运维客户端发送协商后的健康状态。"""
        while not self._stop.is_set():
            for client in list(self._clients):
                if client.kind == "ops":
                    await self._emit(client, "ops.heartbeat", self._ops_payload())
            await asyncio.sleep(0.1)

    async def _handler(self, websocket: Any) -> None:
        from websockets.exceptions import ConnectionClosed

        path = getattr(getattr(websocket, "request", None), "path", "")
        kind = "game" if path == "/v2/game" else "ops" if path == "/v2/ops" else ""
        if not kind:
            await websocket.close(code=1008, reason="unsupported endpoint")
            return
        client = _Client(websocket=websocket, kind=kind)
        if kind == "ops":
            client.subscriptions["ops.heartbeat"] = {"rateHz": TOPIC_DEFAULTS["ops.heartbeat"]}
        sender = asyncio.create_task(self._send_client(client))
        try:
            initial = self._ops_payload() if kind == "ops" else self.status_snapshot()
            await self._queue(client, "ops.status" if kind == "ops" else "game.ready", initial)
            with self._lock:
                self._clients.add(client)
            async for raw in websocket:
                await self._command(client, raw)
        except ConnectionClosed:
            return
        except Exception:
            logging.getLogger(__name__).exception("WebSocket 客户端消息处理失败",
                extra={"evt": "websocket.receive", "code": "UI.WEBSOCKET_FAILED"})
            await websocket.close(code=1011, reason="message processing failed")
        finally:
            client.closing = True
            self._cancel_battle_flush(client)
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
            while not client.queue.empty():
                self._release_delivery(client, client.queue.get_nowait())
            for message in client.pending.values():
                self._release_delivery(client, message)
            client.pending.clear()
            with self._lock:
                self._clients.discard(client)

    async def _send_client(self, client: _Client) -> None:
        from websockets.exceptions import ConnectionClosed

        try:
            await self._sender(client)
        except ConnectionClosed:
            return
        except Exception:
            logging.getLogger(__name__).exception("WebSocket 客户端发送失败",
                extra={"evt": "websocket.send", "code": "UI.WEBSOCKET_FAILED"})
            await client.websocket.close(code=1011, reason="outbound message failed")

    async def _command(self, client: _Client, raw: str) -> None:
        try:
            command = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            await self._queue(client, "error", {"code": "INVALID_JSON", "message": "消息必须是 JSON 对象。"})
            return
        if not isinstance(command, dict):
            await self._queue(client, "error", {"code": "INVALID_COMMAND", "message": "消息必须是 JSON 对象。"})
            return
        if command.get("type") == "subscribe":
            topics = command.get("topics")
            if not isinstance(topics, dict):
                await self._queue(client, "error", {"code": "INVALID_SUBSCRIPTION", "message": "topics 必须是对象。"})
                return
            result: dict[str, Any] = {}
            for name, options in topics.items():
                allowed = ({"ops.heartbeat"} if client.kind == "ops" else
                           set(TOPIC_DEFAULTS) - {"ops.heartbeat"})
                if name not in allowed:
                    result[name] = {"error": "unsupported topic"}
                    continue
                options = {} if options is True else options
                if not isinstance(options, dict):
                    result[name] = {"error": "options must be an object"}
                    continue
                requested = options.get("rateHz", TOPIC_DEFAULTS[name])
                if (not isinstance(requested, (int, float))
                        or isinstance(requested, bool)
                        or (isinstance(requested, float) and not math.isfinite(requested))):
                    result[name] = {"error": "rateHz must be a number"}
                    continue
                if name in {"enemy_detail", "character_detail"}:
                    scope = options.get("scope", "all")
                    if scope not in ("all", "selected"):
                        result[name] = {"error": "scope must be all or selected"}
                        continue
                    if scope == "selected" and not isinstance(options.get("ids"), list):
                        result[name] = {"error": "selected scope requires an ids array"}
                        continue
                lower, upper = TOPIC_LIMITS[name]
                effective = float(min(upper, max(lower, requested)))
                with self._lock:
                    client.subscriptions[name] = {**options, "rateHz": effective}
                # A new scope must not receive an old coalesced detail payload
                # after its reliable acknowledgement has already been sent.
                self._discard_pending_topic(client, name)
                result[name] = {"requestedRateHz": requested, "effectiveRateHz": effective}
                with self._lock:
                    snapshot = self._snapshots.get(name)
                if snapshot is not None:
                    await self._emit(client, name, snapshot, force=True, reliable=True)
            response: dict[str, Any] = {"topics": result}
            if isinstance(command.get("requestId"), str):
                response["requestId"] = command["requestId"]
            await self._queue(client, "subscription.updated", response)
            return
        if command.get("type") == "unsubscribe":
            topics = command.get("topics", [])
            if not isinstance(topics, list) or not all(isinstance(name, str) for name in topics):
                await self._queue(client, "error", {"code": "INVALID_UNSUBSCRIBE", "message": "topics 必须是主题名称数组。"})
                return
            for name in topics:
                with self._lock:
                    client.subscriptions.pop(name, None)
                self._discard_pending_topic(client, name)
            return
        if command.get("type") == "deploy.get_history":
            if client.kind != "game":
                await self._queue(client, "error", {"code": "ENDPOINT_FORBIDDEN", "message": "运维端点不能读取游戏数据。"})
                return
            with self._lock:
                snapshot = self._snapshots.get(
                    "deploy", {"events": [], "journal": []})
            await self._queue(client, "deploy.updated", snapshot)
            return
        await self._queue(client, "error", {"code": "UNSUPPORTED_COMMAND", "message": "不支持的客户端命令。"})

    async def _broadcast_latest(self, topic: str) -> None:
        """每个 topic 最多保留一个广播任务；发布加速时只发送最新快照。"""
        try:
            while True:
                with self._lock:
                    version = self._topic_versions.get(topic, 0)
                    ticket = self._committed_tickets.get(topic, 0)
                    data = self._snapshots.get(topic)
                    clients = list(self._clients)
                if data is not None:
                    for client in clients:
                        await self._emit(client, topic, data)
                with self._lock:
                    if (self._topic_versions.get(topic, 0) == version
                            and self._committed_tickets.get(topic, 0) == ticket):
                        self._scheduled_topics.discard(topic)
                        return
                # Producers run on other threads and may continuously advance
                # this topic. Let pending sends and commands run before retrying.
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            with self._lock:
                self._scheduled_topics.discard(topic)
            raise
        except Exception:
            with self._lock:
                self._scheduled_topics.discard(topic)
            logging.getLogger(__name__).exception("WebSocket 主题广播失败",
                extra={"evt": "websocket.broadcast", "code": "UI.WEBSOCKET_FAILED"})

    @staticmethod
    def _cancel_battle_flush(client):
        if client.battle_flush is not None:
            client.battle_flush.cancel()
            client.battle_flush = None

    async def _flush_battle(self, client, deadline, session, generation):
        """One deadline per client. Never retain a payload outside the WS budgets."""
        try:
            await asyncio.sleep(max(0., deadline - time.monotonic()))
            if client.closing or client.battle_flush is not asyncio.current_task():
                return
            client.battle_flush = None
            with self._lock:
                if session != self._session_id or generation != self._policy_provider().generation:
                    return
                latest = self._snapshots.get('battle')
            if latest is not None:
                await self._emit(client, 'battle', latest)
        except Exception:
            logging.getLogger(__name__).exception('WebSocket 时钟补发失败',
                extra={'evt': 'websocket.broadcast', 'code': 'UI.WEBSOCKET_FAILED'})

    async def _emit(self, client: _Client, topic: str, data: Any, force: bool = False,
                    reliable: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            options = client.subscriptions.get(topic)
            if options is None or client.closing:
                return
            options = dict(options)
            rate = float(options["rateHz"])
            deadline = client.last_sent.get(topic, -math.inf) + 1.0 / rate
            if not force and now < deadline:
                if topic == 'battle' and client.battle_flush is None:
                    client.battle_flush = asyncio.create_task(self._flush_battle(
                        client, deadline, self._session_id, self._policy_provider().generation))
                return
            if topic == 'battle':
                self._cancel_battle_flush(client)
            client.last_sent[topic] = now
        message_type = topic if topic == "ops.heartbeat" else f"{topic}.updated"
        await self._queue(client, message_type, self._topic_data(topic, data, options), reliable=reliable)

    @staticmethod
    def _topic_data(topic: str, data: Any, options: dict[str, Any]) -> Any:
        if topic not in {"enemy_detail", "character_detail"}:
            return data
        if options.get("scope", "all") == "all":
            return data
        requested_ids = options.get("ids", [])
        if not isinstance(requested_ids, list):
            return {**data, "items": []}
        selected = set(str(item) for item in requested_ids)
        return {**data, "items": [item for item in data.get("items", [])
                                   if item.get("id") in selected]}

    async def _queue(self, client: _Client, message_type: str, data: Any,
                     reliable: bool = True) -> None:
        if client.closing:
            return
        if not reliable and message_type not in {
                topic if topic == "ops.heartbeat" else f"{topic}.updated"
                for topic in TOPIC_DEFAULTS}:
            raise ValueError("only registered live topics may be coalesced")
        with self._lock:
            meta = data.get("meta", {}) if isinstance(data, dict) else {}
            if meta.get("sessionId", self._session_id) != self._session_id:
                return
            if meta.get("policyGeneration", self._policy_provider().generation) != self._policy_provider().generation:
                return
            topic = message_type.removesuffix('.updated')
            # Identity, not a caller-supplied flag: only the exact internally
            # accepted immutable snapshot may skip a second safety traversal.
            trusted = data is self._snapshots.get(topic) and data is not None
            session = self._session_id
            generation = self._policy_provider().generation
        if reliable and client.queue.full():
            await self._close_slow(client, 'reliable reply backlog exceeded')
            return
        queued_data = data if trusted else _safe(data)
        try:
            encoded, size = self._encode_delivery(topic, queued_data, trusted)
        except BudgetExceeded:
            await self._close_slow(client, 'outbound message budget exceeded')
            return
        with self._lock:
            if session != self._session_id or generation != self._policy_provider().generation:
                return
        if not reliable and (previous := client.pending.pop(message_type, None)):
            self._release_delivery(client, previous)
            client.dropped += 1
            with self._lock:
                self._dropped += 1
        try:
            if client.buffered_bytes + size > _CLIENT_BUFFER_BYTES:
                raise BudgetExceeded('WS 客户端缓冲预算不足')
            reservation = self._delivery_budget.reserve(size)
        except BudgetExceeded:
            await self._close_slow(client, 'outbound buffer budget exceeded')
            return
        client.buffered_bytes += size
        message = {"type": message_type, "schemaVersion": SCHEMA_VERSION, "sessionId": session,
                   "generation": generation, "encoded": encoded, "reservation": reservation}
        if reliable:
            client.queue.put_nowait(message)
        else:
            client.pending[message_type] = message
        client.wake.set()

    def _encode_delivery(self, topic, data, trusted):
        with self._lock:
            cached = self._encoded_payloads.get(topic)
            if cached is not None and cached[0] is data:
                return cached[1:3]
        encoded = (encode_sanitized(data) if trusted
                   else json.dumps(data, ensure_ascii=False, separators=(',', ':')))
        wire_size = len(encoded) if encoded.isascii() else len(encoded.encode('utf-8', errors='surrogatepass'))
        if wire_size > _MAX_MESSAGE_BYTES:
            raise BudgetExceeded('WS 消息超过传输配额')
        # The envelope text and UTF-8 transport packet coexist on send.
        size = sys.getsizeof(encoded) * 2 + wire_size + 512
        if trusted:
            with self._lock:
                if self._snapshots.get(topic) is data:
                    try:
                        reservation = self._encoded_budget.reserve(sys.getsizeof(encoded))
                    except BudgetExceeded:
                        pass
                    else:
                        self._encoded_payloads[topic] = (data, encoded, size, reservation)
        return encoded, size

    @staticmethod
    def _release_delivery(client, message):
        reservation = message["reservation"]
        client.buffered_bytes -= reservation.size
        reservation.release()

    def _discard_pending_topic(self, client, topic):
        if topic == 'battle':
            self._cancel_battle_flush(client)
        message = client.pending.pop(topic if topic == 'ops.heartbeat' else f'{topic}.updated', None)
        if message is not None:
            self._release_delivery(client, message)

    @staticmethod
    async def _close_slow(client, reason):
        if client.closing:
            return
        client.closing = True
        client.wake.set()
        try:
            await asyncio.wait_for(client.websocket.close(code=1013, reason=reason), timeout=1)
        except (TimeoutError, OSError):
            if transport := getattr(client.websocket, 'transport', None):
                transport.abort()

    async def _sender(self, client: _Client) -> None:
        while True:
            await client.wake.wait()
            if client.closing:
                return
            if not client.queue.empty():
                envelope = client.queue.get_nowait()
            elif client.pending:
                envelope = client.pending.pop(next(iter(client.pending)))
            else:
                client.wake.clear()
                continue
            try:
                with self._lock:
                    if envelope['sessionId'] != self._session_id:
                        continue
                    if envelope['generation'] != self._policy_provider().generation:
                        continue
                    client.sequence += 1
                    header = {key: envelope[key] for key in ('type', 'schemaVersion', 'sessionId')}
                    header.update(sequence=client.sequence, emittedAt=_now())
                packet = json.dumps(header, ensure_ascii=False, separators=(',', ':'))[:-1]
                await asyncio.wait_for(client.websocket.send(packet + ',"data":' + envelope['encoded'] + '}'),
                                       timeout=_SEND_TIMEOUT)
            except TimeoutError:
                await self._close_slow(client, 'outbound write timed out')
                return
            finally:
                self._release_delivery(client, envelope)

    def _notify_status(self) -> None:
        """向宿主报告服务生命周期变化；监听方负责切换到自己的线程。"""
        listener = self._status_listener
        if listener is None:
            return
        try:
            listener(self.status_snapshot())
        except Exception:
            logging.getLogger(__name__).exception("WebSocket 状态通知失败",
                extra={"evt": "websocket.notify", "code": "UI.CALLBACK_FAILED"})
