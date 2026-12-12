"""Native getters from the verified Windows Unity image, read without executing game code."""

import math
import struct

from core.emulator.stage_global_state.memory import ReadFailure


UNITY_SHA256 = '864f3c8169a1097c68d93ff4911fce5bc39ce2673dbbc4f7238bdb0de5dcde13'

# The matching UnityPlayer PDB names these getters and vtables. The x64
# timeScale getter resolves manager registry index 7 and loads TimeManager+0xFC.
_TIMESCALE_GETTER = 0xEB2C0
_TIMESCALE_CODE = bytes.fromhex('4883ec28e8778f3700f30f1080fc0000004883c428c3')
_TIMESCALE_ICALL = 0x9127618  # IL2CPP cached target of UnityEngine.Time.get_timeScale
_TIME_MANAGER_SLOT = 0x1B80848
_TIME_MANAGER_VTABLE = 0x17CE030
_GAME_OBJECT_VTABLE = 0x17B4290
_TRANSFORM_VTABLE = 0x17DBCD0


class PcUnityReader:
    def __init__(self, assembly, player):
        self.assembly = assembly
        self.player = player

    def time_scale(self, memory):
        getter = self.player + _TIMESCALE_GETTER
        if (memory.pointer(self.assembly + _TIMESCALE_ICALL) != getter
                or memory.read(getter, len(_TIMESCALE_CODE)) != _TIMESCALE_CODE):
            raise ReadFailure('unsupported_layout')
        slot = self.player + _TIME_MANAGER_SLOT
        owner = memory.pointer(slot)
        if memory.pointer(owner) != self.player + _TIME_MANAGER_VTABLE:
            raise ReadFailure('binding_invalid')
        scale = struct.unpack('<f', memory.read(owner + 0xFC, 4))[0]
        if not math.isfinite(scale) or not 0 <= scale <= 100 or memory.pointer(slot) != owner:
            raise ReadFailure('binding_invalid')
        return scale

    def precise_position(self, memory, enemy):
        # Component.get_transform and GameObject.get_transform use the first
        # component's scripting handle. For kind 2, +0x28 holds a cached
        # managed wrapper and the native resolver returns wrapper+0x10.
        component = memory.pointer(enemy + 0x10)
        game_object = memory.pointer(component + 0x30)
        if memory.pointer(game_object) != self.player + _GAME_OBJECT_VTABLE:
            raise ReadFailure('binding_invalid')
        pairs = memory.pointer(game_object + 0x30)
        handle = memory.pointer(pairs + 8)
        kind, wrapper = struct.unpack('<I4xQ', memory.read(handle + 0x20, 16))
        if kind != 2:
            raise ReadFailure('binding_invalid')
        transform = memory.pointer(wrapper + 0x10)
        if (memory.pointer(transform) != self.player + _TRANSFORM_VTABLE
                or memory.pointer(transform + 0x30) != game_object):
            raise ReadFailure('binding_invalid')
        # Transform::GetLocalPosition reads the hierarchy's local TRS array.
        access = memory.read(transform + 0x38, 12)
        hierarchy, index = struct.unpack('<Qi', access)
        if not 0 <= index < 1_000_000:
            raise ReadFailure('binding_invalid')
        array = memory.pointer(hierarchy + 0x18)
        if not memory.mc.is_ptr(array):
            raise ReadFailure('binding_invalid')
        x, y = struct.unpack('<ff', memory.read(array + index * 0x30, 8))
        if (not all(math.isfinite(value) and abs(value) < 128 for value in (x, y))
                or access != memory.read(transform + 0x38, 12)
                or array != memory.pointer(hierarchy + 0x18)
                or handle != memory.pointer(pairs + 8)
                or pairs != memory.pointer(game_object + 0x30)
                or wrapper != memory.pointer(handle + 0x28)
                or transform != memory.pointer(wrapper + 0x10)
                or component != memory.pointer(enemy + 0x10)):
            raise ReadFailure('binding_invalid')
        return {'x': x, 'y': y}
