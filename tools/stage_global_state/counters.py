"""Stage counters in the owner's existing guarded window. No cached game values."""

import struct
from time import monotonic

from tools.enemy_health import game_structs as gs
from tools.game_data import load_offsets
from tools.runtime_log import SUMMARY_INTERVAL_SECONDS, StateLog

from .memory import ReadFailure


COUNTER_FIELDS = (
    "currentCost",
    "totalEnemies",
    "killedEnemies",
    "missedEnemies",
    "lifePoints",
)
_TOTAL_FIELD = "Torappu.Battle.Scheduler.<totalEnemiesCnt>k__BackingField"


class CounterReadLog:
    """Reader-local diagnostics, before frame arbitration. Never publishes data."""

    def __init__(self, clock=monotonic):
        self._clock = clock
        self._state = StateLog(clock=clock)
        self._last_failure = None

    def report(self, sink, records, exceptions):
        if not callable(sink):
            return
        faults = []
        sampled = False
        for key in COUNTER_FIELDS:
            record = records.get("stage_global." + key, {})
            state = record.get("collectionState")
            if state == "unavailable":
                cause = exceptions.get(key)
                faults.append(f"{key}={record['reason']}" + (f" ({cause})" if cause else ""))
            elif state == "current":
                sampled = True
        if faults:
            self._last_failure = self._clock()
            self._state.emit(sink, "failed", "[关卡计数] 读取未确认：" + "，".join(faults))
        elif not sampled:
            if self._last_failure is not None:
                self._state = StateLog(clock=self._clock)
                self._last_failure = None
        elif (self._last_failure is not None
              and self._clock() - self._last_failure >= SUMMARY_INTERVAL_SECONDS):
            self._state.emit(sink, None, "[关卡计数] 已启用字段读取恢复")
            self._last_failure = None


def _offset(value, alignment=4):
    if isinstance(value, str):
        try:
            value = int(value, 0)
        except ValueError:
            return None
    return (
        value
        if type(value) is int and 0x10 <= value <= 0x10000 and value % alignment == 0
        else None
    )


def _total_offset(profile):
    # A partial profile can inherit old scalar offsets. Require evidence that
    # this extraction supplied the field instead of accepting the legacy default.
    try:
        validation = profile["validation"]
        extraction = profile["source_info"]["field_extraction"]
        missing = validation["missing_optional_fields"]
        inherited = validation["inherited_layouts"]
        types = extraction["emitted_types"]
        if (
            validation["live_field_table"] is True
            and isinstance(missing, list)
            and _TOTAL_FIELD not in missing
            and isinstance(inherited, list)
            and "SchedulerFields" not in inherited
            and isinstance(types, list)
            and "Torappu.Battle.Scheduler" in types
        ):
            return _offset(profile["classes"]["SchedulerFields"]["TOTAL_ENEMIES_CNT"])
    except (KeyError, TypeError):
        pass
    return None


def _is_digest(value):
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))


def _confirmed_bindings(profile):
    # Overrides survive bundle updates. Only use bindings accepted for the
    # matching binary AND metadata.
    try:
        group = profile["runtime"]["stage_global"]["counter_bindings"]
        source = profile["source_info"]
        for key in ("binary_sha256", "metadata_sha256"):
            digest = source[key]
            if not _is_digest(digest) or group[key] != digest:
                return {}
        return group["fields"] if isinstance(group["fields"], dict) else {}
    except (KeyError, TypeError):
        return {}


def decode_counter(raw):
    layout = gs.ObscuredInt
    if len(raw) != layout.SIZE:
        raise ReadFailure("read_failed")
    if not 0 <= layout.INITED < len(raw) or raw[layout.INITED] != 1:
        raise ReadFailure("unsupported_layout")
    key = struct.unpack_from("<i", raw, layout.CURRENT_CRYPTO_KEY)[0]
    hidden = struct.unpack_from("<i", raw, layout.HIDDEN_VALUE)[0]
    if key == 0:  # Getter substitutes a static key here.
        raise ReadFailure("unsupported_layout")
    word = gs.decrypt_obscured_int(key, hidden)
    return word - (1 << 32) if word & (1 << 31) else word


def _member(binding, key, alignment=4):
    offset = _offset(binding.get(key), alignment)
    if offset is None:
        raise ReadFailure("unsupported_layout")
    return offset


def _controller_member(block, binding, key, fmt):
    width = struct.calcsize(fmt)
    offset = _member(binding, key, width) - 0x10  # _validate_binding() block start
    if offset + width > len(block):
        raise ReadFailure("unsupported_layout")
    return struct.unpack_from(fmt, block, offset)[0]


def _identity(memory, address, name, namespace):
    _, _, observed = memory.identity(address, name)
    if observed != namespace:
        raise ReadFailure("unsupported_layout")


def _side_value(memory, address, side, *, pointer_value):
    _identity(memory, address, "ListDict`2", "Torappu")
    header_at = address + gs.ListInternal.ITEMS
    header_size = gs.ListInternal.VERSION + 4 - gs.ListInternal.ITEMS
    header = memory.read(header_at, header_size)
    items = struct.unpack_from("<Q", header)[0]
    count = struct.unpack_from(
        "<i", header, gs.ListInternal.SIZE - gs.ListInternal.ITEMS
    )[0]
    if not memory.mc.is_ptr(items) or not 0 < count <= 16:
        raise ReadFailure("binding_invalid")
    _identity(memory, items, "KeyValuePair`2[]", "System.Collections.Generic")
    capacity = struct.unpack("<Q", memory.read(items + gs.Il2CppArray.MAX_LENGTH, 8))[0]
    if not count <= capacity <= 4096:
        raise ReadFailure("unsupported_layout")
    # ARM64 KeyValuePair<PlayerSide,T>: int + inline ObscuredInt, or int,
    # 4-byte padding + managed reference. Only accepted for a confirmed build.
    stride = 16 if pointer_value else 4 + gs.ObscuredInt.SIZE
    raw = memory.read(items + gs.Il2CppArray.ITEMS, count * stride)
    keys = [struct.unpack_from("<i", raw, i * stride)[0] for i in range(count)]
    if any(key < 0 for key in keys) or len(set(keys)) != count or side not in keys:
        raise ReadFailure("binding_invalid")
    if memory.read_many([(header_at, header_size)], structural_check=True)[0] != header:
        raise ReadFailure("binding_invalid")
    start = keys.index(side) * stride
    if pointer_value:
        return struct.unpack_from("<Q", raw, start + 8)[0]
    return decode_counter(raw[start + 4 : start + stride])


class StageCounters:
    def __init__(self):
        try:
            profile = load_offsets("android_arm64")
        except (OSError, ValueError, TypeError, AttributeError):
            profile = None
        if not isinstance(profile, dict) or profile.get("platform") != "android_arm64":
            profile = {}
        self._total = _total_offset(profile)
        self._bindings = _confirmed_bindings(profile)
        source = profile.get("source_info")
        self._apk_sha256 = source.get("apk_sha256") if isinstance(source, dict) else None
        self._verified_source = None

    @staticmethod
    def _source_identity(memory):
        if memory is not None:
            mc, socket = memory.mc, memory.channel.sock
            if mc.process_instance is not None and socket is not None:
                return mc, mc.adb_serial, mc.package, mc.pid, mc.process_instance, socket
        return None

    def verify_source(self, memory):
        """Called by the locator, before the reader enters the polling loop."""
        if not _is_digest(self._apk_sha256) or (self._total is None and not self._bindings):
            return
        identity = self._source_identity(memory)
        if identity is not None and identity != self._verified_source:
            self._verified_source = identity if memory.mc.process_apk_matches(self._apk_sha256) else None

    def availability_reason(self, key, memory):
        """Use proof for this process and transport without requesting field bytes."""
        if self._verified_source is None or self._source_identity(memory) != self._verified_source:
            return "source_unverified"
        if key == "totalEnemies":
            return "unsupported_layout" if self._total is None else ""
        if key not in COUNTER_FIELDS or key not in self._bindings:
            return "source_unverified"
        return "" if isinstance(self._bindings[key], dict) else "unsupported_layout"

    def read(self, key, memory, bc, scheduler, *, controller_block):
        reason = self.availability_reason(key, memory)
        if reason:
            raise ReadFailure(reason)
        if key == "totalEnemies":
            total = memory.integer(scheduler + self._total)
            if total < 0:
                raise ReadFailure("binding_invalid")
            return total
        return read_bound_counter(
            key, self._bindings[key], memory, bc, scheduler, controller_block
        )


def read_bound_counter(key, binding, memory, bc, scheduler, controller_block):
    """Decode one field from a supplied Android binding in the caller's guarded sample."""
    if not isinstance(binding, dict):
        raise ReadFailure("unsupported_layout")
    if key in ("killedEnemies", "missedEnemies"):
        count = decode_counter(
            memory.read(scheduler + _member(binding, "counter"), gs.ObscuredInt.SIZE)
        )
        if count < 0:
            raise ReadFailure("binding_invalid")
        return count
    side = _controller_member(controller_block, binding, "player_side", "<i")
    if side < 0:  # PlayerSide.DEFAULT is a valid key (0).
        raise ReadFailure("binding_invalid")
    if key == "lifePoints":
        table = _controller_member(controller_block, binding, "side_table", "<Q")
        return _side_value(memory, table, side, pointer_value=False)
    if key != "currentCost":
        raise ReadFailure("unsupported_layout")
    manager = _controller_member(controller_block, binding, "cost_manager", "<Q")
    _identity(memory, manager, "BattleCostManager", "Torappu.Battle")
    if memory.pointer(manager + _member(binding, "controller", 8)) != bc:
        raise ReadFailure("binding_invalid")
    table = memory.pointer(manager + _member(binding, "status_table", 8))
    status = _side_value(memory, table, side, pointer_value=True)
    _identity(memory, status, "CostStatus", "Torappu.Battle")
    return decode_counter(
        memory.read(status + _member(binding, "cost"), gs.ObscuredInt.SIZE)
    )
