"""Character columns and aggregate model, without Qt widgets."""

from core.emulator.enemy_health import game_structs as gs
from core.emulator.enemy_health.enemy_reader import countdown_text
from ..field_policy import field_status_text


def build_character_overview(characters):
    """按 charId 合并干员累计值；同一统计被多个实例引用时不重复相加。"""
    merged = {}
    for character in characters or ():
        if getattr(character, "is_global_damage_summary", False) or getattr(
            character, "is_token", False
        ):
            continue
        cid = getattr(character, "cid", "") or ""
        name = getattr(character, "name", "") or cid or "未知干员"
        key = cid or name
        entry = merged.setdefault(
            key,
            {
                "cid": cid,
                "name": name,
                "damage": 0.0,
                "healing": 0.0,
            },
        )
        entry["damage"] = max(
            entry["damage"],
            max(0.0, float(getattr(character, "damage_total", 0.0) or 0.0)),
        )
        entry["healing"] = max(
            entry["healing"],
            max(0.0, float(getattr(character, "healing_total", 0.0) or 0.0)),
        )
    return sorted(
        merged.values(),
        key=lambda row: (-(row["damage"] + row["healing"]), row["name"], row["cid"]),
    )


def _col(key, label, width=80, default=False, precision=False):
    return {
        "key": key,
        "label": label,
        "width": width,
        "default": default,
        "precision": precision,
    }


CHARACTER_COLUMN_DEFS = [
    _col("row", "#", 38, True),
    _col("name", "名称", 130, True),
    _col("kind", "类别", 84, True),
    _col("cid", "干员 ID", 145, False),
    _col("profession", "职业", 74, True),
    _col("level", "等级", 62, True),
    _col("hp", "生命", 185, True, True),
    _col("sp", "技力", 125, True, True),
    _col("pos", "位置", 112, True),
    _col("action_state", "行为状态", 84, True),
    _col("action_phase", "动作阶段", 190, True),
    _col("remaining_time", "剩余帧/时间", 170, True),
    _col("next_action", "下一动作", 190, True),
    _col("abnormal_status", "异常状态", 150, True),
]


_DEFAULT_ATTRS = {
    gs.AttributeType.ATK,
    gs.AttributeType.DEF,
    gs.AttributeType.MAGIC_RESISTANCE,
    gs.AttributeType.ATTACK_SPEED,
    gs.AttributeType.BLOCK_CNT,
}


for _idx, _internal, _name in gs.ATTRIBUTE_DEFS:
    _label = (
        "状态抗性" if _idx == gs.AttributeType.ONE_MINUS_STATUS_RESISTANCE else _name
    )
    CHARACTER_COLUMN_DEFS.append(
        _col(
            f"attr_{_idx}",
            _label,
            max(68, min(140, len(_label) * 15)),
            _idx in _DEFAULT_ATTRS,
            True,
        )
    )


CHARACTER_COLUMN_DEFS.extend(
    [
        _col("shield", "伤害护盾", 96, False, True),
        _col("es", "元素护盾", 96, False, True),
        _col("blocked", "阻挡敌人", 86, True),
        _col("buff_count", "Buff 数", 72, True),
        _col("damage_total", "累计伤害", 110, True, True),
        _col("global_total_damage", "全局总伤", 110, True, True),
        _col("damage_physical", "物理伤害", 105, False, True),
        _col("damage_magical", "法术伤害", 105, False, True),
        _col("damage_pure", "真实伤害", 105, False, True),
        _col("damage_element", "元素伤害", 105, False, True),
        _col("element_output_total", "元素损伤累计", 125, False, True),
        _col("healing_total", "累计治疗", 105, False, True),
        _col("skill", "主技能", 205, True, True),
        _col("detail", "详情", 64, True),
    ]
)


CHARACTER_COLUMN_INDEX = {
    col["key"]: idx for idx, col in enumerate(CHARACTER_COLUMN_DEFS)
}


CHARACTER_COLS = [col["label"] for col in CHARACTER_COLUMN_DEFS]


CHARACTER_COL_WIDTHS = [col["width"] for col in CHARACTER_COLUMN_DEFS]


DEFAULT_VISIBLE_COLUMNS = {
    col["key"] for col in CHARACTER_COLUMN_DEFS if col["default"]
}


def precision_column_defs(visible=None):
    selected = None if visible is None else set(visible)
    return [
        (col["key"], col["label"])
        for col in CHARACTER_COLUMN_DEFS
        if col["precision"] and (selected is None or col["key"] in selected)
    ]


def default_character_precision(value=2):
    result = {key: value for key, _label in precision_column_defs()}
    result["default"] = value
    return result


def load_character_columns(settings, key):
    value = settings.value(key, "")
    if isinstance(value, str):
        selected = {part for part in value.split(",") if part}
    elif isinstance(value, (list, tuple)):
        selected = set(value)
    else:
        selected = set()
    selected &= set(CHARACTER_COLUMN_INDEX)
    if not selected:
        selected = set(DEFAULT_VISIBLE_COLUMNS)
    migration_key = key + "/damage_stats_v1"
    marker = settings.value(migration_key, False)
    migrated = marker is True or str(marker).lower() in ("1", "true", "yes")
    if not migrated:
        selected.add("damage_total")
        settings.setValue(migration_key, True)
    migration_key = key + "/damage_stats_v2"
    marker = settings.value(migration_key, False)
    migrated = marker is True or str(marker).lower() in ("1", "true", "yes")
    if not migrated:
        selected.add("global_total_damage")
        settings.setValue(migration_key, True)
    migration_key = key + "/action_phase_v1"
    marker = settings.value(migration_key, False)
    migrated = marker is True or str(marker).lower() in ("1", "true", "yes")
    if not migrated:
        selected.update(("action_phase", "remaining_time"))
        settings.setValue(migration_key, True)
    migration_key = key + "/next_action_v1"
    marker = settings.value(migration_key, False)
    migrated = marker is True or str(marker).lower() in ("1", "true", "yes")
    if not migrated:
        selected.add("next_action")
        settings.setValue(migration_key, True)
    return selected


def save_character_columns(settings, key, selected):
    ordered = [col["key"] for col in CHARACTER_COLUMN_DEFS if col["key"] in selected]
    settings.setValue(key, ",".join(ordered))


def _skill_text(character, precision=2):
    skill = character.skill or {}
    if not skill:
        return "-"
    name = skill.get("name") or skill.get("skill_id") or "未命名技能"
    runtime = skill.get("runtime") or {}
    if runtime.get("wait_for_end") or runtime.get("casting"):
        return f"{name}\n生效中  SP {character.sp:.{precision}f}/{character.max_sp}"
    remain = runtime.get("cooldown_remaining")
    period = runtime.get("cooldown_period")
    # 持续/无限技能的 Timer 会使用约 180000 秒哨兵值，不显示成巨型 CD。
    if remain is not None and period is not None and 0 <= period < 3600:
        return (
            f"{name}\nCD {remain:.{precision}f}/{period:.{precision}f}s  "
            f"SP {character.sp:.{precision}f}/{character.max_sp}"
        )
    return f"{name}\nSP {character.sp:.{precision}f}/{character.max_sp}"


def format_character_column(key, character, decimals, row=0):
    unavailable = field_status_text(character, f"character.{key}")
    if unavailable:
        return unavailable
    precision = decimals.get(key, decimals.get("default", 2))
    if getattr(character, "is_global_damage_summary", False):
        if key == "row":
            return str(row + 1)
        if key == "name":
            return character.name
        if key == "kind":
            return character.unit_kind
        if key == "damage_total":
            return f"{character.unattributed_damage_total:.{precision}f}"
        if key == "global_total_damage":
            return f"{character.global_total_damage:.{precision}f}"
        if key in (
            "damage_physical",
            "damage_magical",
            "damage_pure",
            "damage_element",
            "element_output_total",
        ):
            return "未分类"
        return "-"
    if key == "row":
        return str(row + 1)
    if key == "name":
        return character.name or character.cid or "?"
    if key == "kind":
        return character.unit_kind
    if key == "cid":
        return character.cid or "-"
    if key == "profession":
        return character.profession_name
    if key == "level":
        phase = f"E{character.evolve_phase}" if character.evolve_phase else "E0"
        return f"{phase} Lv.{character.level}"
    if key == "hp":
        # The desktop's progress-bar path does not serve generic WebUI cells.
        return f"{character.hp:.{precision}f}/{character.max_hp:.{precision}f}"
    if key == "sp":
        return f"{character.sp:.{precision}f}/{character.max_sp:.{precision}f}"
    if key == "pos":
        return character.position_text
    if key == "action_state":
        return character.state_name
    if key == "action_phase":
        return character.action_text
    if key == "remaining_time":
        return countdown_text(getattr(character, "action", {}))
    if key == "next_action":
        action = getattr(character, "action", {}) or {}
        value = action.get("next_action") or "-"
        prefix = {
            "confirmed": "[确定] ",
            "unselected": "[未预选] ",
        }.get(action.get("next_action_confidence"), "")
        return prefix + value if value != "-" else value
    if key == "abnormal_status":
        return character.status_text()
    if key.startswith("attr_"):
        idx = int(key[5:])
        value = (
            character.status_resistance
            if idx == gs.AttributeType.ONE_MINUS_STATUS_RESISTANCE
            else character.attribute(idx)
        )
        return f"{value:.{precision}f}"
    if key == "shield":
        return f"{character.shield:.{precision}f}"
    if key == "es":
        return f"{character.es:.{precision}f}"
    if key == "blocked":
        return f"{character.blocked_count}（体积 {character.blocked_total_volume}）"
    if key == "buff_count":
        return str(character.buff_count)
    damage_keys = {
        "damage_physical": gs.DamageType.PHYSICAL,
        "damage_magical": gs.DamageType.MAGICAL,
        "damage_pure": gs.DamageType.PURE,
        "damage_element": gs.DamageType.ELEMENT,
    }
    if key == "damage_total":
        return f"{character.damage_total:.{precision}f}"
    if key == "global_total_damage":
        # Global total has its own collection evidence, checked at entry above;
        # the optional enemy-HP difference tracker only gates unattributed damage.
        return f"{character.global_total_damage:.{precision}f}"
    if key in damage_keys:
        return f"{character.damage_by_type.get(damage_keys[key], 0.0):.{precision}f}"
    if key == "element_output_total":
        return f"{sum(character.output_element_damage.values()):.{precision}f}"
    if key == "healing_total":
        return f"{character.healing_total:.{precision}f}"
    if key == "skill":
        return _skill_text(character, decimals.get("skill", precision))
    return ""
