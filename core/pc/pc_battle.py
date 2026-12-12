"""Read the Windows client's battle controller using the matching PC data bundle."""

from dataclasses import dataclass
import math
from pathlib import Path
from secrets import token_bytes
from struct import Struct
from time import perf_counter
from types import SimpleNamespace

from tools.game_data import load_offsets, sha256_file
from .pc_memory import PcFieldLayout
from .pc_roguelike import PC_ROGUELIKE_RVAS, PcRoguelikeReader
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


class _CountedMemory:
    def __init__(self, memory):
        self.source = memory
        self.calls = 0

    def read(self, address, size):
        self.calls += 1
        return self.source.read(address, size)

    def batch_native(self, requests, fields=()):
        if not getattr(self.source, 'native_batches', False):
            return None
        result = self.source.read_native_batch(requests, fields)
        if result is not None:
            rows, calls = result
            self.calls += calls
            return rows
        return None

    def execute_native_chain(self, operations):
        if getattr(self.source, 'native_batches', False):
            result = self.source.execute_native_chain(operations)
            if result is not None:
                values, calls = result
                self.calls += calls
                return values
        return None

    def native_buff_membership(self, entity, container_offset, buffs_offset):
        if getattr(self.source, 'native_batches', False):
            result = self.source.read_native_buff_membership(entity, container_offset, buffs_offset)
            if result is not None:
                membership, calls = result
                self.calls += calls
                return membership
        return None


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
        reader = cls(memory, base + rva, profile, stage_type_slot=base + _BATTLE_IN_OUT_RVA,
                     handbook_type_slot=base + _HANDBOOK_RVA, unity=unity)
        if exploration_rvas := PC_ROGUELIKE_RVAS.get(binary_digest):
            reader.roguelike = PcRoguelikeReader(memory, *(base + rva for rva in exploration_rvas))
        return reader

    def __init__(self, memory, type_slot, profile=None, *, stage_type_slot=None, handbook_type_slot=None, unity=None,
                 enemy_id_key=None, enemy_catalog=None):
        self._memory = _CountedMemory(memory)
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
        self._enemy_id_key = enemy_id_key if enemy_id_key is not None else token_bytes(16)
        self._enemy_catalog = enemy_catalog if enemy_catalog is not None else SimpleNamespace(names=None, refresh_at=0.)
        self._roster_fence = None
        self._native_roster = None
        self.roguelike = None

    def _controller_layout(self, policy, *, timings=True):
        speed = policy is None or policy.enabled('battle.speedLevel')
        real_time = timings and (policy is None or policy.enabled('battle.realPlayTime'))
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

    def fork(self, memory=None):
        source = self._memory.source if memory is None else memory
        reader = PcBattleReader(source, self._type_slot, self._profile,
                                stage_type_slot=self._stage_type_slot, handbook_type_slot=self._handbook_type_slot,
                                unity=self._unity, enemy_id_key=self._enemy_id_key, enemy_catalog=self._enemy_catalog)
        if self.roguelike is not None:
            reader.roguelike = self.roguelike.with_memory(source)
        return reader

    def parallel_memory(self):
        return self._memory.source.parallel_reader()

    def refresh_enemy_catalog(self, policy):
        """Check the local names catalog on the owner before opening a game-frame fence."""
        catalog = self._enemy_catalog
        now = perf_counter()
        if policy.enabled('enemy.name') and (catalog.names is None or now >= catalog.refresh_at):
            from core.emulator.enemy_health.enemy_db import load_enemy_db
            catalog.names = load_enemy_db()
            catalog.refresh_at = now + 1.

    def _prepare_roster_fence(self, identity, policy):
        memory = self._memory
        layout = self._controller_layout(policy, timings=False)
        instance, level, level_id = identity
        key = identity, layout
        if self._roster_fence is None or self._roster_fence[0] != key:
            initial = self.read(policy)
            if initial.identity != identity:
                raise InconsistentPcFrame('PC 战局实例正在切换')
            klass, clock, singleton = self._class_binding
            level_klass = self._pointer(level)
            text_address = self._level.read(memory, level)['LEVEL_ID']
            text = level_id.encode('utf-16-le')
            level_text = _INTEGER.pack(len(text) // 2) + text
            requests = [(self._type_slot, 8), (singleton, 8), (instance, 8), (clock + 0x14, _CLOCK.size),
                        layout._request(instance), (level, 8), self._level._request(level),
                        (text_address + 0x10, len(level_text))]
            pointers = tuple(_POINTER.pack(pointer) for pointer in (klass, instance, level_klass, text_address))
            self._roster_fence = key, requests, pointers, level_text
        return layout

    def read_enemy_native(self, identity, policy, last_frame, *, trace=None):
        from .pc_native_roster import NativeEnemyRoster, project_enemy_rows

        memory = self._memory
        if not getattr(memory.source, 'native_batches', False):
            return None
        if self._enemy_catalog.names is None:
            self.refresh_enemy_catalog(policy)
        if self._native_roster is None:
            self._native_roster = NativeEnemyRoster(memory.source, self._profile)
        self._prepare_roster_fence(identity, policy)
        _, requests, pointers, text = self._roster_fence
        if not self._native_roster.configure((identity, policy.generation), self._class_binding,
                                             requests, pointers, text, policy):
            return None
        started = perf_counter()
        result = self._native_roster.capture(last_frame)
        if result is None:
            return None
        status, raw, rows = result
        memory.calls += raw.calls
        if status in (0, 1, 2) and trace is not None:
            finished = perf_counter()
            trace('observed', raw.started_frame, started)
            if status == 2:
                trace('observed', raw.frame, finished)
            elif status == 0:
                trace('validated', raw.frame, finished)
        if status == 1:
            return False
        if status not in (0, 2):
            self._roster_fence = None
            return None
        sample = PcBattleSample(identity, identity[2], raw.frame, raw.fixed_time / 2**32, None,
                                raw.state, None if raw.speed == -1 else raw.speed, raw.log_time)
        if status == 2:
            return sample, {'value': None, 'reason': 'frame_inconsistent'}
        return sample, {'value': project_enemy_rows(rows, policy, self._enemy_id_key, self._enemy_catalog.names or {}),
                        'sourceFrame': sample.frame, 'reason': ''}

    def read_roster_fence(self, identity, policy, *, paired=False):
        """Bracket the Python fallback using verified, exact frame probes."""
        memory = self._memory
        layout = self._prepare_roster_fence(identity, policy)
        _, level, level_id = identity
        _, requests, pointers, level_text = self._roster_fence

        def exact_batch():
            data = memory.batch_native(requests)
            if data is None:
                data = [memory.read(address, size) for address, size in requests]
            if any(raw is None for raw in data):
                raise InconsistentPcFrame('PC 基础采样来源暂不可用')
            return data

        for _ in range(2):
            before = exact_batch()
            if (before[0], before[1], before[5], before[6]) != pointers or before[2] != pointers[0] or before[7] != level_text:
                self._roster_fence = None
                raise InconsistentPcFrame('PC 战局实例正在切换')
            controller = layout._decode(before[4])
            if controller['LEVEL_DATA'] != level or controller['M_STATE'] not in (1, 2, 3):
                raise InconsistentPcFrame('PC 战局实例正在切换')
            if not paired and before != exact_batch():
                continue
            frame, fixed_time, log_time = _CLOCK.unpack(before[3])
            game_time = fixed_time / 2**32
            speed = controller.get('M_SPEED_LEVEL')
            if speed not in (None, 0, 1, 2, 3) or game_time < 0 or not math.isfinite(log_time) or log_time < 0:
                raise UnsupportedPcLayout('PC 基础采样时钟超出当前布局约定')
            return PcBattleSample(identity, level_id, frame, game_time, None, controller['M_STATE'], speed, log_time)
        raise InconsistentPcFrame('PC 基础采样时钟正在推进')

    def pc_frame_hint(self, identity):
        """Cheap duplicate check. Acceptance still uses both complete fences."""
        if self._roster_fence is None or self._roster_fence[0][0] != identity:
            return None
        clock_address = self._roster_fence[1][3][0]
        return _INTEGER.unpack(self._memory.read(clock_address, 4))[0]

    def read_domains(self, clock, policy, predict_count, detail_requests=None, *, scopes=None, observe=None, fence=None):
        from .pc_domains import PcDomainReader

        if self._domains is None:
            self._domains = PcDomainReader(self._memory, self._profile, stage_type_slot=self._stage_type_slot,
                                           handbook_type_slot=self._handbook_type_slot,
                                           unity=self._unity, enemy_id_key=self._enemy_id_key,
                                           enemy_catalog=self._enemy_catalog, frame_reader=self.read_roster_fence)
            self._domains.preview_exploration = self.roguelike
        _, static_fields, _ = self._class_binding
        # HP-to-output attribution requires both rosters in the same frame.
        roster = ('roster',) if policy.enabled('character.unattributed_damage') else ('enemy', 'character')
        domains = {}
        if scopes is None:
            scopes = (*roster, 'world', 'map', 'enemy_preview', 'waves', 'rng', 'spawn', 'clock')
        for scope in scopes:
            clock, readings = self._read_scope(clock, static_fields, policy, predict_count, detail_requests, scope, observe, fence)
            domains.update(readings)
            if scope in ('enemy', 'roster') and readings.get('enemies', {}).get('reason') == 'frame_inconsistent':
                clock, core = self._read_scope(clock, static_fields, policy, predict_count, None, 'enemy_core', observe)
                if core.get('enemies', {}).get('value') is not None:
                    domains.update(core)
        return clock, domains

    def _read_scope(self, clock, static_fields, policy, predict_count, detail_requests, scope, observe, fence=None):
        start, calls = perf_counter(), self._memory.calls
        rejected, accepted = 0, None
        readings = {}
        components = {}
        # The independent fast worker can try the next logical frame directly.
        # Keep the existing same-call retries for the full collectors.
        from .pc_domains import ENEMY_LIVE_SCOPES
        independent = scope in ENEMY_LIVE_SCOPES
        for _ in range(1 if independent or scope in ('spawn', 'enemy_fast') else 2):
            values = self._domains.sample(clock, static_fields, policy, predict_count, detail_requests, scope=scope)
            if observe is not None:
                for name, (elapsed, count) in getattr(self._domains, 'component_stats', {}).items():
                    old_elapsed, old_count = components.get(name, (0., 0))
                    components[name] = old_elapsed + elapsed, old_count + count
            if not values:
                break
            end = self.read(policy) if fence is None else fence()
            if end.identity != clock.identity or end.frame < clock.frame:
                raise InconsistentPcFrame('PC 战局在领域采样期间切换')
            consistent = (end.frame, end.state, end.speed_level) == (clock.frame, clock.state, clock.speed_level)
            clock = end
            if consistent:
                if not independent:
                    self._domains.accept_frame(end, values, policy)
                readings = {name: {**reading, 'sourceFrame': end.frame} for name, reading in values.items()}
                if any(reading.get('value') is not None or not reading.get('reason') for reading in values.values()):
                    accepted = end.frame
                break
            rejected += 1
        else:
            readings = {name: {'value': None, 'reason': 'frame_inconsistent'} for name in values}
        if observe is not None and readings:
            observe(scope, perf_counter() - start, self._memory.calls - calls, rejected, accepted)
            for name, (elapsed, count) in components.items():
                observe(name, elapsed, count, rejected, accepted)
        return clock, readings
