"""Enemy columns, formatting and stored preferences, without Qt widgets."""

from core.emulator.enemy_health import game_structs as gs
from core.emulator.enemy_health.enemy_reader import countdown_text
from ..field_policy import field_status_text


def format_skill_cd(skills, sep="; ", prec=1):
    """技能 CD 列表转成主程序显示文本。"""
    if not skills:
        return "-"
    parts = []
    for key, remain, period in skills:
        if remain <= 0.0:
            parts.append(f"{key} 就绪")
        else:
            parts.append(f"{key} {remain:.{prec}f}/{period:.{prec}f}s")
    return sep.join(parts)


def _col(key, label, width=80, default=False, precision=False):
    return {
        "key": key,
        "label": label,
        "width": width,
        "default": default,
        "precision": precision,
    }


ENEMY_COLUMN_DEFS = [
    _col("row", "#", 36, True),
    _col("name", "名称", 130, True),
    _col("code", "编号", 60, True),
    _col("eid", "敌人ID", 150, True),
    _col("hp", "血量", 185, True, True),
    _col("pos", "坐标", 132, True, True),
    _col("precise_pos", "精确坐标", 132, True, True),
    _col("intent_end", "意图终点", 120, True),
    _col("current_route", "当前路线", 175, True),
    _col("next_waypoint", "下一路点", 105, True),
    _col("next_checkpoint", "下一检查点", 190, True),
    _col("checkpoint_countdown", "检查点倒计时", 145, True, True),
    _col("action_state", "行为状态", 72, True),
    _col("action_phase", "动作阶段", 180, True),
    _col("remaining_time", "剩余帧/时间", 170, True),
    _col("next_action", "下一动作预测", 260, True),
    _col("abnormal_status", "异常状态", 160, True),
    _col("immune_status", "状态免疫", 160, False),
]


_DEFAULT_ATTRS = {1, 2, 3, 6, 7}


for _idx, _internal, _name in gs.ATTRIBUTE_DEFS:
    _label = (
        "状态抗性" if _idx == gs.AttributeType.ONE_MINUS_STATUS_RESISTANCE else _name
    )
    ENEMY_COLUMN_DEFS.append(
        _col(
            f"attr_{_idx}",
            _label,
            max(72, min(140, len(_label) * 15)),
            _idx in _DEFAULT_ATTRS,
            True,
        )
    )


ENEMY_COLUMN_DEFS.extend(
    [
        _col("es", "元素护盾", 90, False, True),
        _col("shield", "伤害护盾", 170, True, True),
        _col("ep_sanity", "神经损伤剩余", 145, False, True),
        _col("ep_water", "侵蚀损伤剩余", 145, False, True),
        _col("ep_fire", "灼燃损伤剩余", 145, False, True),
        _col("ep_dark", "凋亡损伤剩余", 145, False, True),
        _col("ep_anger", "狂躁损伤剩余", 145, False, True),
        _col("ep_break", "元素爆发恢复", 95, False),
        _col("skill", "技能 CD", 150, True, True),
        _col("life_status", "生存状态", 72, True),
        _col("spawn_wait", "距离出场", 170, True),
        _col("detail", "详情", 64, True),
    ]
)


ENEMY_COLUMN_INDEX = {col["key"]: idx for idx, col in enumerate(ENEMY_COLUMN_DEFS)}


SPAWN_KIND_NAMES = {
    "scheduled": "固定波次",
    "conditional": "条件触发",
    "summoned": "召唤/死亡转换",
    "after_death": "死亡后触发",
    "dynamic": "运行时生成",
}


DEFAULT_VISIBLE_COLUMNS = {col["key"] for col in ENEMY_COLUMN_DEFS if col["default"]}


PATHING_COLUMN_KEYS = (
    "intent_end",
    "current_route",
    "next_waypoint",
    "next_checkpoint",
    "checkpoint_countdown",
)


def precision_column_defs(visible=None):
    """返回精度设置项；传入 visible 时仅包含当前显示的数值列。"""
    chosen = None if visible is None else set(visible)
    return [
        (col["key"], col["label"])
        for col in ENEMY_COLUMN_DEFS
        if col["precision"] and (chosen is None or col["key"] in chosen)
    ]


def default_precision_values(value=2):
    values = {key: value for key, _label in precision_column_defs()}
    values["default"] = value
    return values


def visible_enemy_rows(enemies, hide_departed=True):
    """过滤并稳定排序：场上存活置顶，未出场居中，阵亡/离场置底。"""
    rows = list(enemies)
    if hide_departed:
        rows = [
            enemy
            for enemy in rows
            if getattr(enemy, "lifecycle", "active") != "departed"
        ]

    def priority(enemy):
        lifecycle = getattr(enemy, "lifecycle", "active")
        if lifecycle == "active" and getattr(enemy, "alive", True):
            return 0
        if lifecycle == "pending":
            return 1
        return 2

    # sorted 是稳定排序，同一状态组内继续保持关卡预定/首次发现顺序。
    return sorted(rows, key=priority)


def load_visible_columns(settings, key):
    value = settings.value(key, "")
    if isinstance(value, str):
        chosen = {x for x in value.split(",") if x}
    elif isinstance(value, (list, tuple)):
        chosen = set(value)
    else:
        chosen = set()
    valid = set(ENEMY_COLUMN_INDEX)
    chosen &= valid
    if not chosen:
        chosen = set(DEFAULT_VISIBLE_COLUMNS)
    migration_key = key + "/damage_shield_v2"
    marker = settings.value(migration_key, False)
    migrated = marker is True or str(marker).lower() in ("1", "true", "yes")
    # 旧版本的“普通护盾”默认隐藏。升级后仅自动展示一次新的伤害护盾列；用户
    # 此后若主动取消勾选，迁移标记会阻止下一次启动再次强制打开。
    if not migrated:
        chosen.add("shield")
        settings.setValue(migration_key, True)
    migration_key = key + "/action_phase_v1"
    marker = settings.value(migration_key, False)
    migrated = marker is True or str(marker).lower() in ("1", "true", "yes")
    if not migrated:
        chosen.update(("action_phase", "remaining_time"))
        settings.setValue(migration_key, True)
    migration_key = key + "/next_action_v1"
    marker = settings.value(migration_key, False)
    migrated = marker is True or str(marker).lower() in ("1", "true", "yes")
    if not migrated:
        chosen.add("next_action")
        settings.setValue(migration_key, True)
    migration_key = key + "/precise_position_v1"
    marker = settings.value(migration_key, False)
    migrated = marker is True or str(marker).lower() in ("1", "true", "yes")
    if not migrated:
        chosen.add("precise_pos")
        settings.setValue(migration_key, True)
    migration_key = key + "/runtime_pathing_v1"
    marker = settings.value(migration_key, False)
    migrated = marker is True or str(marker).lower() in ("1", "true", "yes")
    # 新的运行时路径列对已有用户只强制开启一次。此后用户手动隐藏列时，
    # 迁移标记会保留其选择，不会在下次启动时再次打开。
    if not migrated:
        chosen.update(PATHING_COLUMN_KEYS)
        settings.setValue(migration_key, True)
    return chosen


def save_visible_columns(settings, key, columns):
    ordered = [col["key"] for col in ENEMY_COLUMN_DEFS if col["key"] in columns]
    settings.setValue(key, ",".join(ordered))


def load_column_order(settings, key, all_keys):
    """读取列显示顺序，返回包含全部合法 key 的列表：存档顺序优先，
    存档缺失的列（如版本更新新增的列）按定义顺序附在末尾。"""
    value = settings.value(key, "")
    if isinstance(value, str):
        saved = [part for part in value.split(",") if part]
    elif isinstance(value, (list, tuple)):
        saved = list(value)
    else:
        saved = []
    valid = set(all_keys)
    order = [k for k in saved if k in valid]
    order.extend(k for k in all_keys if k not in order)
    migration_key = key + "/runtime_pathing_v1"
    marker = settings.value(migration_key, False)
    migrated = marker is True or str(marker).lower() in ("1", "true", "yes")
    if not migrated and "precise_pos" in order:
        # 旧存档不知道新增列，通用补全会把它们附到表尾。首次升级时将五列
        # 原子地插回“精确坐标”之后，并立即保存；后续完全尊重用户拖动顺序。
        pathing_keys = [item for item in PATHING_COLUMN_KEYS if item in valid]
        order = [item for item in order if item not in pathing_keys]
        insert_at = order.index("precise_pos") + 1
        order[insert_at:insert_at] = pathing_keys
        settings.setValue(key, ",".join(order))
        settings.setValue(migration_key, True)
    return order


def save_column_order(settings, key, order):
    settings.setValue(key, ",".join(order))


def _mapping_value(mapping, snake_key, camel_key=None, default=None):
    """Read a pathing field without making the UI depend on one producer build."""
    if not isinstance(mapping, dict):
        return default
    if snake_key in mapping:
        return mapping[snake_key]
    if camel_key and camel_key in mapping:
        return mapping[camel_key]
    return default


def _pathing_label(value):
    if not isinstance(value, dict):
        return ""
    label = value.get("label")
    if label not in (None, ""):
        return str(label)
    row, col = value.get("row"), value.get("col")
    if row is not None and col is not None:
        return f"({row}, {col})"
    return ""


def format_pathing_column(key, enemy, decimals=None):
    """Format one of the five same-frame runtime path columns.

    A failed/inconsistent current sample deliberately returns ``同步重试`` instead
    of consulting any previous value. This keeps the table's path data fail-closed:
    an unavailable frame can never look like a valid but one-frame-late route.
    """
    pathing = getattr(enemy, "pathing", None)
    if not isinstance(pathing, dict):
        return "—"
    available = bool(pathing.get("available", False))
    consistent = bool(pathing.get("consistent", available))
    identity_stable = bool(
        _mapping_value(pathing, "path_identity_stable", "pathIdentityStable", available)
    )
    if not available or not consistent or not identity_stable:
        reason = str(pathing.get("reason") or "")
        if getattr(enemy, "lifecycle", "active") == "active" and reason not in (
            "pending",
            "departed",
            "not_started",
        ):
            return "同步重试"
        return "—"

    field_names = {
        "intent_end": ("intent_end", "intentEnd"),
        "current_route": ("route", "route"),
        "next_waypoint": ("next_waypoint", "nextWaypoint"),
        "next_checkpoint": ("next_checkpoint", "nextCheckpoint"),
    }
    if key in field_names:
        snake_key, camel_key = field_names[key]
        return _pathing_label(_mapping_value(pathing, snake_key, camel_key)) or "—"

    if key == "checkpoint_countdown":
        countdown = _mapping_value(
            pathing, "checkpoint_countdown", "checkpointCountdown"
        )
        if not isinstance(countdown, dict):
            return "—"
        seconds = countdown.get("seconds")
        frames = countdown.get("frames")
        if seconds is not None and frames is not None:
            try:
                precision = (decimals or {}).get(
                    key, (decimals or {}).get("default", 2)
                )
                seconds_text = f"{max(0.0, float(seconds)):.{precision}f}秒"
                frames_text = f"{max(0, int(frames))}帧"
            except (TypeError, ValueError, OverflowError):
                return "同步重试"
            prefix = "" if bool(countdown.get("exact", False)) else "约"
            return f"{prefix}{seconds_text} / {frames_text}"
        source = str(countdown.get("source") or "")
        if source in ("event_condition", "condition", "event"):
            return "条件驱动"
        if source in (
            "moving",
            "movement",
            "movement_condition",
            "route_distance_estimate",
        ):
            return "移动中"
        return "—"
    return "—"


def format_column_value(key, enemy, decimals, row=0):
    unavailable = field_status_text(enemy, f"enemy.{key}")
    if unavailable:
        return unavailable
    precision = decimals.get(key, decimals.get("default", 2))
    lifecycle = getattr(enemy, "lifecycle", "active")
    if key == "row":
        return str(getattr(enemy, "spawn_order", 0) or (row + 1))
    if key == "name":
        return enemy.name or enemy.eid or "?"
    if key == "code":
        return enemy.code or "-"
    if key == "eid":
        return enemy.eid
    if lifecycle == "pending" and key not in ("life_status", "spawn_wait"):
        return "-"
    if key == "hp":
        # Qt uses a progress bar, but the WebUI also needs a complete text value.
        return f"{enemy.hp:.{precision}f}/{enemy.max_hp:.{precision}f}"
    if key == "pos":
        p = decimals.get("pos", precision)
        return f"({enemy.pos_x:.{p}f}, {enemy.pos_y:.{p}f})"
    if key == "precise_pos":
        if not getattr(enemy, "precise_pos_valid", False):
            return "-"
        p = decimals.get("precise_pos", precision)
        return f"({enemy.precise_pos_x:.{p}f}, " f"{enemy.precise_pos_y:.{p}f})"
    if key in PATHING_COLUMN_KEYS:
        return format_pathing_column(key, enemy, decimals)
    if key == "action_state":
        return gs.ENEMY_STATE_NAMES.get(enemy.state_id, f"未知({enemy.state_id})")
    if key == "action_phase":
        return enemy.action_text
    if key == "remaining_time":
        return countdown_text(getattr(enemy, "action", {}))
    if key == "next_action":
        action = getattr(enemy, "action", {}) or {}
        confidence_prefix = {
            "confirmed": "[确定] ",
            "unselected": "[未预选] ",
            "inferred": "[推断] ",
            "rule_calculated": "[规则计算] ",
            "rule_snapshot": "[规则快照] ",
            "rule_candidates": "[规则随机] ",
            "rule_partial": "[规则待判] ",
        }

        def line(label, value_key, confidence_key):
            value = action.get(value_key) or "-"
            prefix = confidence_prefix.get(action.get(confidence_key), "")
            return f"[{label}] {prefix}{value}" if value != "-" else f"[{label}] -"

        return "\n".join(
            (
                line("Boss规则", "next_action_rule", "next_action_rule_confidence"),
                line("含CD", "next_action", "next_action_confidence"),
            )
        )
    if key == "abnormal_status":
        return enemy.status_text()
    if key == "immune_status":
        values = [
            gs.ABNORMAL_FLAG_CN_NAMES.get(i, str(i))
            for i, count in enumerate(enemy.abnormal_immunes)
            if count > 0
        ]
        values += [
            gs.ABNORMAL_COMBO_CN_NAMES.get(i, str(i))
            for i, count in enumerate(enemy.abnormal_combo_immunes)
            if count > 0
        ]
        return "、".join(values) if values else "-"
    if key.startswith("attr_"):
        idx = int(key[5:])
        legacy_precision_key = {
            gs.AttributeType.ATK: "atk",
            gs.AttributeType.DEF: "def",
            gs.AttributeType.MAGIC_RESISTANCE: "res",
            gs.AttributeType.MOVE_SPEED: "mspd",
            gs.AttributeType.ATTACK_SPEED: "aspd",
        }.get(idx)
        if key not in decimals and legacy_precision_key:
            precision = decimals.get(legacy_precision_key, precision)
        if idx == gs.AttributeType.ONE_MINUS_STATUS_RESISTANCE:
            value = enemy.status_resistance
        elif idx == gs.AttributeType.MAX_EP:
            value = enemy.effective_max_ep
        else:
            value = enemy.attribute(idx)
        return f"{value:.{precision}f}"
    if key == "es":
        return f"{enemy.es:.{precision}f}"
    if key == "shield":
        parts = []
        if enemy.shield > 0:
            parts.append(f"通用 {enemy.shield:.{precision}f}")
        special = getattr(enemy, "special_shield", 0.0)
        if special > 0:
            mask = getattr(enemy, "special_shield_mask", 0)
            types = [
                name for bit, name in gs.DAMAGE_TYPE_MASK_CN_NAMES.items() if mask & bit
            ]
            label = "/".join(types) if types else "特殊"
            parts.append(f"{label} {special:.{precision}f}")
        return "；".join(parts) if parts else f"{0.0:.{precision}f}"
    ep_types = {
        "ep_sanity": gs.ElementType.SANITY,
        "ep_water": gs.ElementType.WATER,
        "ep_fire": gs.ElementType.FIRE,
        "ep_dark": gs.ElementType.DARK,
        "ep_anger": gs.ElementType.ANGER,
    }
    if key in ep_types:
        _, remaining, maximum = enemy.element_damage(ep_types[key])
        percent = remaining / maximum * 100 if maximum > 0 else 0.0
        return f"{remaining:.{precision}f}/{maximum:.{precision}f} ({percent:.{precision}f}%)"
    if key == "ep_break":
        return "恢复中" if enemy.ep_break_recovery else "-"
    if key == "skill":
        return format_skill_cd(
            enemy.skills, sep="\n", prec=decimals.get("skill", precision)
        )
    if key == "life_status":
        if lifecycle == "pending":
            return "未出场"
        if lifecycle == "departed":
            return "已离场"
        return "存活" if enemy.alive else ("退场" if enemy.finish else "阵亡")
    if key == "spawn_wait":
        if lifecycle == "pending":
            eta = getattr(enemy, "spawn_eta", None)
            if eta is not None:
                return f"{max(0.0, float(eta)):.1f} 秒"
            return getattr(enemy, "spawn_condition", "") or "等待关卡条件触发"
        if lifecycle == "active":
            return "已出场"
        return "已离场"
    return ""


def _fmt(value, precision=6):
    if isinstance(value, float):
        return f"{value:.{precision}f}".rstrip("0").rstrip(".") or "0"
    return str(value)


def _bb_text(rows):
    return (
        "; ".join(
            f"{row.get('key') or '?'}="
            + (row.get("value_str") or _fmt(row.get("value", 0.0)))
            for row in rows
        )
        or "-"
    )
