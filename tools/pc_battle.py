"""Read the Windows client's battle controller using the matching PC data bundle."""

from dataclasses import dataclass
import math
from pathlib import Path
from struct import Struct

from .game_data import load_offsets, sha256_file
from .pc_memory import PcFieldLayout
from .pc_unity import PcUnityReader, UNITY_SHA256


PC_IMAGE = 'Arknights.exe'

# GameAssembly.dll SHA-256 -> BattleController_TypeInfo RVA. The 2.8.01
# full PC dump's script.json and il2cpp.h provide the anchor and class layout.
_TYPE_INFO_RVA = {
    '814b3bc4344cc46df5d1e0b5817acb41510f46d22e611c509688e9829e660c81': 0x8C73AC8,
}
_BATTLE_IN_OUT_RVA = 0x8C7C488
_HANDBOOK_RVA = 0x8D0C158
_METADATA = 'Arknights_Data/il2cpp_data/Metadata/global-metadata.dat'
_POINTER = Struct('<Q')
_CLASS_NAMES = Struct('<QQ')
_CLOCK = Struct('<Iq8xf')  # frame (+0x14), Q32.32 time (+0x18), float time (+0x28)
_INTEGER = Struct('<i')
_CLASS_PARENT = 0x58
_CLASS_STATICS = 0xB8


class UnsupportedPcLayout(ValueError):
    """The installed executable and the supported PC profile do not match."""


class NoPcBattle(ValueError):
    """The client is present, but the battle singleton is not ready."""


class InconsistentPcFrame(ValueError):
    """Battle or clock changed inside all sample attempts."""


@dataclass(frozen=True, slots=True)
class PcBattleSample:
    identity: tuple[int, int, str]
    level_id: str
    frame: int
    game_time: float
    real_play_time: float | None
    state: int
    speed_level: int | None
    log_time: float | None = None


class PcBattleReader:
    @classmethod
    def bind(cls, memory, image):
        profile = load_offsets('pc_x64')
        source = (profile or {}).get('source_info', {})
        binary_digest = source.get('binary_sha256')
        metadata_digest = source.get('metadata_sha256')
        rva = _TYPE_INFO_RVA.get(binary_digest)
        if rva is None or not metadata_digest:
            raise UnsupportedPcLayout('PC 数据包缺少与客户端匹配的战斗定位资料')
        directory = Path(image).parent
        assembly = directory / 'GameAssembly.dll'
        if sha256_file(assembly) != binary_digest or sha256_file(directory / _METADATA) != metadata_digest:
            raise UnsupportedPcLayout('当前 PC 客户端与已校验的数据包不匹配')
        base = memory.module_base(assembly)
        player = directory / 'UnityPlayer.dll'
        unity = None
        if player.is_file() and sha256_file(player) == UNITY_SHA256:
            try:
                unity = PcUnityReader(base, memory.module_base(player))
            except OSError:
                pass
        return cls(memory, base + rva, profile, stage_type_slot=base + _BATTLE_IN_OUT_RVA,
                   handbook_type_slot=base + _HANDBOOK_RVA, unity=unity)

    def __init__(self, memory, type_slot, profile=None, *, stage_type_slot=None, handbook_type_slot=None, unity=None):
        self._memory = memory
        self._type_slot = type_slot
        self._profile = profile if profile is not None else load_offsets('pc_x64')
        if self._profile is None:
            raise UnsupportedPcLayout('缺少 pc_x64 偏移配置')
        self._controllers = {}
        self._level = PcFieldLayout.from_profile(self._profile, 'LevelDataFields', {'LEVEL_ID': 'u64'})
        self._class_binding = None
        self._domains = None
        self._stage_type_slot = stage_type_slot
        self._handbook_type_slot = handbook_type_slot
        self._unity = unity

    def _controller_layout(self, policy):
        speed = policy is None or policy.enabled('battle.speedLevel')
        real_time = policy is None or policy.enabled('battle.realPlayTime')
        key = speed, real_time
        if key not in self._controllers:
            fields = {'LEVEL_DATA': 'u64', 'M_STATE': 'i32'}
            if speed:
                fields['M_SPEED_LEVEL'] = 'i32'
            if real_time:
                fields['M_REAL_PLAY_TIME'] = 'f32'
            self._controllers[key] = PcFieldLayout.from_profile(self._profile, 'BattleControllerFields', fields)
        return self._controllers[key]

    def _pointer(self, address):
        return _POINTER.unpack(self._memory.read(address, _POINTER.size))[0]

    def _bind_class(self, klass):
        memory = self._memory
        name, namespace = _CLASS_NAMES.unpack(memory.read(klass + 0x10, _CLASS_NAMES.size))
        if (not name or not namespace or memory.read(name, 17) != b'BattleController\0'
                or memory.read(namespace, 15) != b'Torappu.Battle\0'):
            raise UnsupportedPcLayout('定位点的对象类型与 BattleController 不符')
        parent = self._pointer(klass + _CLASS_PARENT)
        clock = self._pointer(klass + _CLASS_STATICS)
        singleton = self._pointer(parent + _CLASS_STATICS) if parent else 0
        if not clock or not singleton:
            raise NoPcBattle('等待 PC 战局初始化')
        self._class_binding = klass, clock, singleton
        return self._class_binding

    def _level_id(self, level_data):
        memory = self._memory
        klass = self._pointer(level_data)
        name = self._pointer(klass + 0x10) if klass else 0
        if not name or memory.read(name, 10) != b'LevelData\0':
            raise UnsupportedPcLayout('关卡对象类型与 LevelData 不符')
        address = self._level.read(memory, level_data)['LEVEL_ID']
        if not address:
            raise NoPcBattle('等待 PC 关卡数据初始化')
        length = _INTEGER.unpack(memory.read(address + 0x10, 4))[0]
        if not 0 < length <= 128:
            raise UnsupportedPcLayout('PC 关卡 ID 长度异常')
        return memory.read(address + 0x14, length * 2).decode('utf-16-le')

    def read(self, policy=None):
        memory = self._memory
        controller = self._controller_layout(policy)
        klass = self._pointer(self._type_slot)
        if not klass or klass % _POINTER.size:
            raise NoPcBattle('等待 PC 客户端加载战斗类型')
        binding = self._class_binding
        _, clock, singleton = binding if binding and binding[0] == klass else self._bind_class(klass)
        clock += 0x14
        for _ in range(4):
            instance = self._pointer(singleton)
            if not instance:
                raise NoPcBattle('已连接 PC 客户端，等待进入关卡')
            if self._pointer(instance) != klass:
                raise InconsistentPcFrame('PC 战局实例正在切换')
            before = memory.read(clock, _CLOCK.size)
            fields = controller.read(memory, instance)
            level_data = fields['LEVEL_DATA']
            state = fields['M_STATE']
            if not level_data or state == 0:
                if instance == self._pointer(singleton) and fields == controller.read(memory, instance):
                    raise NoPcBattle('已连接 PC 客户端，等待进入关卡')
                continue
            level_id = self._level_id(level_data)
            if (instance != self._pointer(singleton) or fields != controller.read(memory, instance)
                    or klass != self._pointer(self._type_slot) or before != memory.read(clock, _CLOCK.size)):
                continue
            frame, fixed_time, game_time_float = _CLOCK.unpack(before)
            game_time = fixed_time / 2**32
            real_time, speed = fields.get('M_REAL_PLAY_TIME'), fields.get('M_SPEED_LEVEL')
            if not (state in (1, 2, 3) and speed in (None, 0, 1, 2, 3)
                    and all(value is None or math.isfinite(value) and value >= 0
                            for value in (game_time, game_time_float, real_time))):
                raise UnsupportedPcLayout('PC 战斗状态或时钟读数超出当前布局约定')
            return PcBattleSample((instance, level_data, level_id), level_id, frame, game_time,
                                  real_time, state, speed, game_time_float)
        raise InconsistentPcFrame('PC 战斗帧在采样期间变化')

    def read_domains(self, clock, policy, predict_count, detail_requests=None):
        from .pc_domains import PcDomainReader

        if self._domains is None:
            self._domains = PcDomainReader(self._memory, self._profile, stage_type_slot=self._stage_type_slot,
                                           handbook_type_slot=self._handbook_type_slot,
                                           unity=self._unity)
        _, static_fields, _ = self._class_binding
        for _ in range(2):
            values = self._domains.sample(clock, static_fields, policy, predict_count, detail_requests)
            end = self.read(policy)
            if end.identity != clock.identity:
                raise InconsistentPcFrame('PC 战局在领域采样期间切换')
            if (end.frame, end.state, end.speed_level) == (clock.frame, clock.state, clock.speed_level):
                self._domains.accept_frame(end, values, policy)
                return end, values
            clock = end
        return clock, {name: {'value': None, 'reason': 'frame_inconsistent'} for name in values}
