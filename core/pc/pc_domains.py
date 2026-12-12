"""Battle-domain reads through the already authorized Windows process handle."""

import math
from hashlib import blake2b
from secrets import token_bytes
import struct
from time import perf_counter
from types import SimpleNamespace

from core.emulator.ak_live_rng.memscan import engine_from_random_obj, read_c_string, read_u64
from core.emulator.ak_live_rng.tracker import EngineTracker
from core.emulator.deploy_tracker.ak_deploy_reader import DeployTrackerReader, DeploymentReadError, LEVEL_ID_RE, STAGE_ID_RE
from core.emulator.character_status.character_reader import CharacterReader
from core.emulator.enemy_health.enemy_db import load_enemy_db
from core.emulator.enemy_health.enemy_reader import EnemyReader, project_status_timers
from core.emulator.enemy_health import game_structs as gs
from core.emulator.enemy_health.game_structs import (ABNORMAL_COMBO_CN_NAMES, ABNORMAL_FLAG_CN_NAMES,
                                      ENEMY_STATE_NAMES, CharacterState, obscured_fp_to_float)
from .pc_memory import PcFieldLayout
from .pc_actions import ACTION_FIELDS, PcActions
from .pc_details import PcDetails
from .pc_handbook import PcHandbook
from .pc_pathing import PATH_FIELDS, PcPathReader
from .pc_spawn import PcSpawnPlan
from core.emulator.stage_global_state.blackboard import board_fields, read_boards
from core.emulator.stage_global_state.counters import read_bound_counter
from core.emulator.stage_global_state.memory import MemoryAccess, ReadFailure
from core.emulator.stage_global_state.reader import StageGlobalReader
from core.emulator.stage_global_state.wave_state import WAVE_FIELDS, WaveStateReader


class PcReadError(ValueError):
    pass


def pc_read_reason(error: Exception) -> str:
    """Public reason for a failed read. Never expose process addresses or native error text."""
    if isinstance(error, (ReadFailure, PcReadError)):
        reason = str(error)
        if reason in ('source_unavailable', 'not_collected', 'scene_pending', 'binding_invalid',
                      'preview_budget_exceeded'):
            return reason
        if reason in ('frame_inconsistent', 'inconsistent_capture') or reason.endswith(('_changed', '_replaced')):
            return 'inconsistent_capture'
        if reason.endswith(('_unavailable', '_missing')) or reason in (
            'unknown_theme_item',
            'unknown_exploration_topic',
        ):
            return 'source_unavailable'
        if reason == 'object_identity_mismatch':
            return 'binding_invalid'
    return 'read_failed'


def pc_read_code(error: Exception) -> str:
    from backend.app.errors.catalog import code_for_reason

    return code_for_reason(pc_read_reason(error)) or 'CAPTURE.READ_FAILED'


# Names and byte offsets verified in the PC 2.8.01 metadata. The shared
# decoder verifies the owner, PlayerSide table and each element layout.
_PC_COUNTERS = {
    'killedEnemies': {'counter': 0x68},
    'missedEnemies': {'counter': 0x7C},
    'lifePoints': {'player_side': 0x18, 'side_table': 0xC0},
    'currentCost': {'player_side': 0x18, 'cost_manager': 0x110, 'controller': 0x10,
                    'status_table': 0x20, 'cost': 0x10},
}

# Managed names match PC 2.8.01. The Windows Unity PDB and the linked
# Scheduler coroutine observed in 5-10 establish the native owner layout.
_PC_WAVE_TYPES = ('<_DoSchedule>d__119', '<_DealWave>d__123', '<_DealFragment>d__124',
                  '<WaitForPredelay>d__24', '<WaitForPostDelay>d__25', '<ExecuteActionQueue>d__26')

# A shorter retry for the roster uses the same identity and frame checks.
ENEMY_CORE_FIELDS = frozenset('enemy.' + key for key in (
    'eid', 'name', 'hp', 'attr_0', 'pos', 'es', 'life_status', 'finish_reason', 'end_reason', 'end_frame',
))
# Public identity shared by readers on the same authorized connection.
def _enemy_row_id(key, address, cid, uid, respawns):
    stamp = blake2b(struct.pack('<QIi', address, uid, respawns) + cid.encode('utf-8'),
                    key=key, digest_size=12).digest()
    return f'pc-enemy-{int.from_bytes(stamp, "little")}'

class PcMemoryView:
    """The subset of the common readers' memory interface backed by Win32."""

    def __init__(self, memory):
        self.memory = memory
        self._class_names = {}
        self._derived_classes = set()
        self._strings = {}

    @staticmethod
    def is_ptr(address):
        return isinstance(address, int) and 0x10000 <= address < 0x800000000000

    def read(self, address, size):
        if not self.is_ptr(address):
            return None
        try:
            return self.memory.read(address, size)
        except OSError:
            return None

    def batch_read(self, requests, **options):
        # Keep structural rereads independent. A single batch may combine
        # nearby windows on the same page; an unreadable merged range falls
        # back to the original exact requests with their original ordering.
        native = self.batch_layout(requests, ())
        if native is not None:
            return native
        results = [None] * len(requests)
        pending = sorted((address, size, index) for index, (address, size) in enumerate(requests)
                         if self.is_ptr(address))
        start = 0
        while start < len(pending):
            address, size, index = pending[start]
            end = address + size
            stop = start + 1
            while stop < len(pending):
                next_address, next_size, _ = pending[stop]
                next_end = max(end, next_address + next_size)
                if next_address > end + 32 or (address >> 12) != ((next_end - 1) >> 12):
                    break
                end = next_end
                stop += 1
            if stop == start + 1:
                results[index] = self.read(address, size)
            else:
                raw = self.read(address, end - address)
                for target, length, index in pending[start:stop]:
                    results[index] = (raw[target - address:target - address + length]
                                      if raw is not None else self.read(target, length))
            start = stop
        return results

    read_many = batch_read

    def batch_layout(self, requests, fields):
        native = getattr(self.memory, 'batch_native', None)
        if native is None or len(requests) < 2 or not all(self.is_ptr(address) for address, _ in requests):
            return None
        try:
            if len(requests) <= 128:
                return native(requests, fields)
            results = []
            for start in range(0, len(requests), 128):
                values = native(requests[start:start + 128], fields)
                if values is None:
                    return None
                results.extend(values)
            return results
        except OSError:
            return None

    def unpack(self, address, fmt):
        data = self.read(address, struct.calcsize(fmt))
        if data is None:
            raise PcReadError('read_failed')
        return struct.unpack(fmt, data)

    def pointer(self, address):
        return self.unpack(address, '<Q')[0]

    def read_klass_name(self, address):
        return self.klass_name(read_u64(self, address))

    def klass_name(self, klass):
        if not self.is_ptr(klass):
            return None
        if klass not in self._class_names:
            name = read_c_string(self, read_u64(self, klass + 0x10))
            if not name:
                return None
            self._class_names[klass] = name
        return self._class_names[klass]

    def expect(self, address, name):
        if self.read_klass_name(address) != name:
            raise PcReadError('object_identity_mismatch')

    def expect_derived(self, address, name):
        klass = self.pointer(address)
        self.expect_derived_class(klass, name)

    def expect_derived_class(self, klass, name):
        key = klass, name
        if key in self._derived_classes:
            return
        if self.klass_name(klass) == name:
            self._derived_classes.add(key)
            return
        for _ in range(16):
            klass = self.pointer(klass + 0x58) if klass else 0
            if not klass:
                break
            if self.klass_name(klass) == name:
                self._derived_classes.add(key)
                return
        raise PcReadError('object_identity_mismatch')

    def expect_many(self, addresses, name):
        for raw in self.batch_read([(address, 8) for address in addresses]):
            if raw is None or self.klass_name(struct.unpack('<Q', raw)[0]) != name:
                raise PcReadError('object_identity_mismatch')

    def read_ustring(self, address):
        if not address:
            return ''
        if address in self._strings:
            return self._strings[address]
        self.expect(address, 'String')
        length = self.unpack(address + 0x10, '<i')[0]
        if not 0 <= length <= 4096:
            raise PcReadError('invalid_string')
        value = self.unpack(address + 0x14, f'<{length * 2}s')[0].decode('utf-16-le') if length else ''
        self._strings[address] = value
        return value

    def read_ustrings(self, addresses):
        needed = [address for address in dict.fromkeys(addresses) if address and address not in self._strings]
        headers = self.batch_read([(address, 0x14) for address in needed])
        lengths = {}
        for address, header in zip(needed, headers):
            if header is None:
                raise PcReadError('read_failed')
            klass, length = struct.unpack_from('<Q8xi', header)
            if self.klass_name(klass) != 'String':
                raise PcReadError('object_identity_mismatch')
            if not 0 <= length <= 4096:
                raise PcReadError('invalid_string')
            if length:
                lengths[address] = length
            else:
                self._strings[address] = ''
        for address, raw in zip(lengths, self.batch_read([
            (address + 0x14, length * 2) for address, length in lengths.items()
        ])):
            if raw is None:
                raise PcReadError('read_failed')
            self._strings[address] = raw.decode('utf-16-le')

    def list_pointer_array(self, address, limit=4096):
        self.expect(address, 'UnorderedArray`1')
        header = self.unpack(address + 0x10, '<Q8xi')
        array, count = header
        capacity = self.unpack(array + 0x18, '<Q')[0] if array else 0
        if not 0 <= count <= min(capacity, limit):
            raise PcReadError('invalid_unit_count')
        items = self.unpack(array + 0x20, f'<{count}Q') if count else ()
        if header != self.unpack(address + 0x10, '<Q8xi'):
            raise PcReadError('unit_list_changed')
        return items

    def list_size(self, address, expected='List`1'):
        self.expect(address, expected)
        items, size = self.unpack(address + 0x10, '<Qi')
        capacity = self.unpack(items + 0x18, '<Q')[0] if items else 0
        if not 0 <= size <= min(capacity, 50000):
            raise PcReadError('invalid_list_size')
        return size

    def list_records(self, address, fmt, limit, expected='List`1', *, max_capacity=None):
        if not address:
            return ()
        self.expect(address, expected)
        head = self.unpack(address + 0x10, '<Qii')
        array, count, _ = head
        if max_capacity is not None and array:
            bounds, capacity = self.unpack(array + 0x10, '<QQ')
            if bounds or capacity > max_capacity:
                raise PcReadError('invalid_list_shape')
        else:
            capacity = self.unpack(array + 0x18, '<Q')[0] if array else 0
        if not 0 <= count <= min(capacity, limit):
            raise PcReadError('invalid_list_size')
        raw = self.read(array + 0x20, count * struct.calcsize(fmt)) if count else b''
        if raw is None or head != self.unpack(address + 0x10, '<Qii'):
            raise PcReadError('list_changed')
        return tuple(struct.iter_unpack(fmt, raw))

    def reference_array(self, address, name, limit):
        if not address:
            return ()
        self.expect(address, name)
        count = self.unpack(address + 0x18, '<Q')[0]
        if not count <= limit:
            raise PcReadError('invalid_array_size')
        return self.unpack(address + 0x20, f'<{count}Q') if count else ()


ENEMY_LIVE_SCOPES = ('enemy_skills_live', 'enemy_paths_live', 'enemy_buffs_live', 'enemy_global_buffs_live')


class PcDomainReader:
    def __init__(self, memory, profile, *, stage_type_slot=None, handbook_type_slot=None, unity=None,
                 enemy_id_key=None, enemy_catalog=None, frame_reader=None):
        self.memory = PcMemoryView(memory)
        self.profile = profile
        self._layouts = {}
        self._typed_memory = MemoryAccess(self.memory, self.memory)
        self._enemy_roster_classes: dict[int, bool] = {}
        self._detail_reader = PcDetails(self.memory, self._typed_memory, self._fields, self._field_layout)
        self._handbook = (PcHandbook(self.memory, self._typed_memory, handbook_type_slot)
                          if handbook_type_slot is not None else None)
        self._action_reader = None
        self._spawn_plan = PcSpawnPlan(self.memory, self._fields)
        self._damage_tracker = None
        self._pending_damage = None
        self.component_stats = {}
        self._battle = None
        self._frame = None
        self._tracker_by_role = {}
        self._row_ids = {'enemy': {}, 'character': {}}
        self._pending_ids = {}
        self._row_sequence = 0
        self._enemy_id_key = enemy_id_key if enemy_id_key is not None else token_bytes(16)
        self._enemy_catalog = enemy_catalog
        self._frame_reader = frame_reader
        self._roster_generation = None
        self._live_enemies = {}
        self._departed = {}
        self._map_cache = None
        self._paths = None
        self._stage_type_slot = stage_type_slot
        self._unity = unity
        self._deploy = DeployTrackerReader(self.memory)
        self._deploy._channel = self.memory  # Use the same guarded list decoder without a guest socket.

    def _fields(self, structure, address, **types):
        return self._field_layout(structure, types).read(self.memory, address)

    def _field_layout(self, structure, types):
        key = structure, tuple(types.items())
        if key not in self._layouts:
            self._layouts[key] = PcFieldLayout.from_profile(self.profile, structure, types)
        return self._layouts[key]

    def _offset(self, structure, field):
        return int(self.profile['classes'][structure][field], 0)

    def sample(self, clock, static_fields, policy, predict_count, detail_requests=None, *, scope=None):
        if self._battle != clock.identity or (self._frame is not None and clock.frame < self._frame):
            self._battle = clock.identity
            self._tracker_by_role.clear()
            self._row_ids = {'enemy': {}, 'character': {}}
            self._row_sequence = 0
            self._live_enemies.clear()
            self._departed.clear()
            self._map_cache = None
            self._paths = None
            self._spawn_plan.reset()
            self._damage_tracker = None
            self._preview_observed = {}
        self._frame = clock.frame
        self.memory._strings.clear()
        result = {}
        self._pending_ids = {}
        self._pending_damage = None
        self.component_stats.clear()

        def collect(topic, action):
            try:
                result[topic] = {'value': action(), 'reason': ''}
            except (OSError, ValueError, KeyError, DeploymentReadError, ReadFailure) as error:
                reason = str(error) if isinstance(error, (PcReadError, ReadFailure)) else 'read_failed'
                result[topic] = {'value': None, 'reason': reason}

        bc = clock.identity[0]
        collected = policy.collected_ids
        if scope in ENEMY_LIVE_SCOPES:
            collect(scope, lambda: self._enemy_live_fields(scope, clock, static_fields, policy, detail_requests))
            return result
        if scope in (None, 'enemy', 'roster', 'enemy_core', 'enemy_fast') and any(key.startswith('enemy.') for key in collected):
            core = scope in ('enemy_core', 'enemy_fast')
            collect('enemies', lambda: self._units(bc, 'enemy', policy, clock, static_fields, core=core))
            if core:
                result['enemies']['core'] = True
            if scope == 'enemy_fast':
                result['enemies']['fast'] = True
        if scope in (None, 'character', 'roster') and any(key.startswith('character.') for key in collected):
            collect('characters', lambda: self._characters(bc, policy, clock, static_fields))
        if detail_requests and scope in (None, 'enemy', 'character', 'roster'):
            for domain, topic in (('enemy', 'enemies'), ('character', 'characters')):
                if scope not in (None, domain, 'roster'):
                    continue
                name = domain + '_detail'
                request = detail_requests.get(name, {})
                read = result.get(topic, {})
                if request.get('rateHz') and read.get('value') is not None:
                    collect(name, lambda: self._details(bc, domain, request, policy))
                elif request.get('rateHz'):
                    result[name] = {'value': None, 'reason': read.get('reason') or 'missing_live_units'}
                elif name in detail_requests:
                    result[name] = {'value': {}, 'reason': ''}
        if scope in (None, 'world'):
            self._sample_world(clock, policy, collect, result)
        if scope in (None, 'map'):
            self._sample_map(clock, policy, collect, result)
        if scope in (None, 'enemy_preview') and policy.enabled('stage_global.map') and policy.enabled('enemy.eid'):
            from .pc_enemy_preview import read_preview

            collect('stage_enemy_preview', lambda: read_preview(self, clock, policy))
        if scope in (None, 'waves', 'spawn'):
            self._sample_waves(clock, policy, collect, result, scope)
        if scope in (None, 'rng') and any(key.startswith('rng.') for key in collected):
            collect('rng', lambda: self._rng(static_fields, policy, predict_count))
        if scope in (None, 'clock'):
            if policy.enabled('battle.isPaused') or policy.enabled('stage_global.isPaused'):
                collect('pause', lambda: self._paused(bc))
            if self._unity is not None and (policy.enabled('battle.timeScale') or policy.enabled('stage_global.timeScale')):
                collect('timeScale', lambda: self._unity.time_scale(self._typed_memory))
        return result

    def _measure_read(self, component, action):
        start = perf_counter()
        memory = self.memory.memory
        calls = getattr(memory, 'calls', 0)
        try:
            return action()
        finally:
            elapsed, earlier = self.component_stats.get(component, (0., 0))
            self.component_stats[component] = (elapsed + perf_counter() - start,
                                               earlier + getattr(memory, 'calls', 0) - calls)

    def _sample_world(self, clock, policy, collect, result):
        bc = clock.identity[0]
        if any(policy.enabled(key) for key in ('stage.squad', 'deploy.events', 'deploy.journal')):
            self._deploy.set_capture_policy(policy)
            collect('deployment', lambda: self._operations(bc, clock.level_id, policy))
        if policy.enabled('stage.stage'):
            collect('stage_info', lambda: self._stage_info(clock.identity[1], clock.level_id))
        if policy.enabled('deploy.journal'):
            collect('journal', lambda: self._journal(bc, clock.level_id))
        if policy.enabled('stage_global.totalEnemies'):
            collect('total_enemies', lambda: self._total_enemies(bc))
        for name in _PC_COUNTERS:
            if policy.enabled('stage_global.' + name):
                collect(name, lambda name=name: self._counter(bc, name))
        if policy.enabled('stage_global.mode'):
            collect('mode', lambda: self._mode(bc))

    def _sample_map(self, clock, policy, collect, result):
        if policy.enabled('stage_global.mapId'):
            collect('mapId', lambda: self.memory.read_ustring(
                self._fields('LevelDataFields', clock.identity[1], MAP_ID='u64')['MAP_ID']) or None)
        if policy.enabled('stage_global.map'):
            collect('map', lambda: self._map(clock.identity[1]))
        if policy.enabled('stage_global.mapRuntime'):
            map_read = result.get('map', {})
            if map_read.get('value') is not None:
                collect('mapRuntime', lambda: self._map_runtime(clock, map_read['value'], policy))
            else:
                result['mapRuntime'] = {'value': None, 'reason': map_read.get('reason') or 'source_unavailable'}

    def _sample_waves(self, clock, policy, collect, result, scope):
        bc = clock.identity[0]
        wave_fields = {key for key in WAVE_FIELDS if policy.enabled('stage_global.' + key)}
        spawn_demand = scope != 'waves' and policy.enabled('enemy.spawn_wait')
        if scope == 'spawn' and not spawn_demand:
            return
        demands = wave_fields | ({'currentWave', 'nextWave', 'nextWaveEnemies', 'waveGate'} if spawn_demand else set())
        wave_reader = None
        if self._unity is not None and demands:
            def capture_waves():
                nonlocal wave_reader
                wave_reader = WaveStateReader(self._typed_memory, bc, self._scheduler(bc),
                    lifecycle_verified=True, coroutine_types=_PC_WAVE_TYPES)
                return wave_reader.sample(demand=demands)

            collect('waves', capture_waves)
        if spawn_demand:
            waves = result.get('waves', {}).get('value') or {}
            names = self._enemy_catalog.names if self._enemy_catalog is not None else None
            collect('enemy_spawn_plan', lambda: self._spawn_plan.read(self._scheduler(bc), clock, waves, policy,
                                                                      wave_reader=wave_reader, names=names))
        if scope == 'spawn':
            result.pop('waves', None)

    def accept_frame(self, clock, domains, policy):
        """Only a completed frame may advance row identity and the enemy roster."""
        self._row_ids.update(self._pending_ids)
        self._accept_damage(domains, policy)
        preview = domains.get('stage_enemy_preview', {}).get('value')
        if preview is not None and 'observed' in preview:
            from .pc_enemy_preview import retain_observations

            preview['observed'] = retain_observations(self._preview_observed, preview['observed'])
        plan = domains.get('enemy_spawn_plan', {}).get('value')
        if plan is not None:
            self._spawn_plan.accept(plan[1])
        elif not policy.enabled('enemy.spawn_wait'):
            self._spawn_plan.accept({})
        if self._roster_generation != policy.generation:
            self._roster_generation = policy.generation
            self._live_enemies.clear()
            self._departed.clear()
        reading = domains.get('enemies', {})
        rows = reading.get('value')
        if reading.get('fast') and rows is not None:
            reading['value'] = [(values, usable) for values, usable in rows if values.get('alive') is not False]
            return
        if rows is None or not any(policy.enabled('enemy.' + key) for key in ('life_status', 'end_reason', 'end_frame')):
            return

        current, terminal = {}, {}
        for values, usable in rows:
            row_id = values['id']
            if values.get('alive') is False:
                terminal[row_id] = (values, usable)
            else:
                current[row_id] = (values, usable, clock.frame)
        reading['value'] = [(values, usable) for values, usable, _ in current.values()]
        newly_departed = (self._live_enemies.keys() - current.keys()) | (terminal.keys() - self._departed.keys())
        for row_id in sorted(newly_departed):
            observed, observed_fields = terminal.get(row_id, ({}, set()))
            previous, previous_fields, source_frame = self._live_enemies.get(
                row_id, (observed, observed_fields, clock.frame))
            last = {**previous, 'alive': False, 'lifecycle': 'departed', 'endFrame': clock.frame}
            valid = set(previous_fields) | {'life_status', 'end_frame', 'end_reason'}
            reason_code = observed.get('finishReason')
            state_id = observed.get('action', {}).get('state_id')
            reason = {gs.EnemyState.DEAD: 'death', gs.EnemyState.REACH_EXIT: 'reach_exit'}.get(state_id)
            last['endReason'] = reason or (f'finish_{reason_code}' if reason_code else 'departed')
            if 'finish_reason' in observed_fields:
                last['finishReason'] = reason_code
                valid.add('finish_reason')
            else:
                last.pop('finishReason', None)
                valid.discard('finish_reason')
            if 'pathing' in last:
                last['pathing'] = {**last['pathing'], 'available': False, 'historical': True, 'reason': 'departed'}
            self._departed[row_id] = last, valid, source_frame
        while len(self._departed) > 4096:
            self._departed.pop(next(iter(self._departed)))
        reading['departures'] = list(self._departed.values())
        if reading.get('core'):
            # History may contain a fuller sample. Keep both sets of evidence,
            # with their source frames, without merging them into the live row.
            for row_id in current.keys() & self._live_enemies.keys():
                values, usable, frame = current[row_id]
                earlier, earlier_fields, earlier_frame = self._live_enemies[row_id]
                merged = {**earlier, **values}
                if 'hp' in usable and 'maxHp' not in values:
                    merged.pop('maxHp', None)
                if 'attributes' in values:
                    merged['attributes'] = {**earlier.get('attributes', {}), **values['attributes']}
                frames = (earlier_frame if isinstance(earlier_frame, dict)
                          else dict.fromkeys(earlier_fields, earlier_frame))
                current[row_id] = merged, earlier_fields | usable, {**frames, **dict.fromkeys(usable, frame)}
        self._live_enemies = current

    def _is_enemy_roster_class(self, klass: int) -> bool:
        """The side roster contains Units. Only Enemy instances have the enemy layout."""
        if klass in self._enemy_roster_classes:
            return self._enemy_roster_classes[klass]
        for name in ('Enemy', 'Character', 'Trap'):
            try:
                self._typed_memory.derived_identity(klass, name, 'Torappu.Battle')
            except ReadFailure:
                continue
            matched = name == 'Enemy'
            self._enemy_roster_classes[klass] = matched
            return matched
        raise PcReadError('unit_kind_unverified')

    def _unit_roster(self, bc, domain):
        m = self.memory
        manager = self._fields('BattleControllerFields', bc, UNIT_MANAGER='u64')['UNIT_MANAGER']
        m.expect(manager, 'UnitManager')
        container_field = 'ENEMIES' if domain == 'enemy' else 'CHARACTERS'
        container = self._fields('UnitManagerFields', manager, **{container_field: 'u64'})[container_field]
        objects = m.list_pointer_array(container)
        requests = [(address, 0x1C) for address in objects]  # klass and instanceUid

        def identities_of(blocks):
            if any(raw is None or len(raw) != 0x1C for raw in blocks):
                raise PcReadError('unit_kind_unverified')
            return [struct.unpack('<Q16xI', raw) for raw in blocks]

        headers = identities_of(m.batch_read(requests))
        validated = []
        for address, (klass, instance_uid) in zip(objects, headers):
            try:
                if domain == 'enemy':
                    if not self._is_enemy_roster_class(klass):
                        continue
                else:
                    self._typed_memory.derived_identity(klass, 'Character', 'Torappu.Battle')
            except (PcReadError, ReadFailure) as error:
                raise PcReadError('unit_kind_unverified') from error
            validated.append((address, instance_uid))

        def verify():
            if headers != identities_of(m.batch_read(requests)):
                raise PcReadError('unit_identity_changed')
            if (objects != m.list_pointer_array(container)
                    or container != self._fields('UnitManagerFields', manager, **{container_field: 'u64'})[container_field]
                    or manager != self._fields('BattleControllerFields', bc, UNIT_MANAGER='u64')['UNIT_MANAGER']):
                raise PcReadError('unit_list_changed')

        return validated, verify

    def _enemy_live_fields(self, scope, clock, static_fields, policy, request):
        bc = clock.identity[0]
        m = self.memory
        validated, verify = self._unit_roster(bc, 'enemy')
        layout = self._field_layout('EntityFields', dict(ID='u64', M_RESPAWN_CNT='i32', FINISH_REASON='i32'))
        bodies = layout.read_many(m, (address for address, _ in validated))
        m.read_ustrings(data['ID'] for data in bodies)
        candidates = {}
        for (address, instance), data in zip(validated, bodies):
            unit = m.read_ustring(data['ID'])
            if unit and data['FINISH_REASON'] == 0:
                candidates[address] = _enemy_row_id(self._enemy_id_key, address, unit, instance, data['M_RESPAWN_CNT']), unit
        if scope in ('enemy_buffs_live', 'enemy_global_buffs_live'):
            candidates = {address: record for address, record in candidates.items() if record[0] in request['ids']}
        paths = {}
        skills = {}
        fields = set()
        if scope == 'enemy_paths_live' and candidates:
            if self._paths is None:
                self._paths = PcPathReader(m, self.profile)
            paths = self._paths.capture_many(list(candidates), clock, static_fields, policy)
            fields = {key for key in PATH_FIELDS.values() if policy.enabled('enemy.' + key)}
        elif scope == 'enemy_skills_live' and candidates:
            skills = self._enemy_skill_lists(list(candidates))
        result = []
        for address, (row_id, unit_id) in candidates.items():
            values = {'id': row_id, 'enemyId': unit_id}
            usable = set()
            try:
                if scope == 'enemy_paths_live':
                    path = paths.get(address)
                    if path and path.get('available'):
                        values['pathing'] = path
                        usable.update(fields)
                elif scope == 'enemy_skills_live' and address in skills:
                    values['skills'] = self._enemy_skills(address, skills[address])
                    usable.add('skill')
                elif scope in ('enemy_buffs_live', 'enemy_global_buffs_live'):
                    fields = ('buffs', 'specialShield') if scope == 'enemy_buffs_live' else ('globalBuffs',)
                    buff_fields = {key for key in fields
                                   if policy.enabled('enemy_detail.' + key)}
                    buffs = None
                    if buff_fields & {'buffs', 'specialShield'}:
                        try:
                            buffs = self._active_buffs(address, native=True)
                        except (PcReadError, OSError, ReadFailure):
                            pass
                    if 'buffs' in buff_fields and buffs is not None:
                        values['buffs'] = buffs
                        usable.add('buffs')
                    extra = self._detail_reader.read(bc, address, unit_id, 'enemy', buff_fields - {'buffs'}, buffs)
                    values.update(extra)
                    usable.update(buff_fields & extra.keys())
            except (PcReadError, OSError, ReadFailure):
                pass
            result.append((values, usable))
        again = layout.read_many(m, candidates)
        old_bodies = dict(zip((address for address, _ in validated), bodies))
        if any(old_bodies[address] != data for address, data in zip(candidates, again)):
            raise PcReadError('unit_identity_changed')
        verify()
        return result

    def _units(self, bc, domain, policy, clock=None, static_fields=None, *, core=False):
        m = self.memory
        validated, verify = self._unit_roster(bc, domain)
        collected = policy.collected_ids
        if core:
            collected &= ENEMY_CORE_FIELDS
        enabled = collected.__contains__
        attr_count = self.profile['enums']['AttributeType']['E_NUM']
        attribute_ids = [index for index in range(attr_count) if f'{domain}.attr_{index}' in collected]
        status = enabled(f'{domain}.abnormal_status')
        immunity = enabled(f'{domain}.immune_status')
        source = {'ID': 'u64', 'M_RESPAWN_CNT': 'i32'}
        options = {'hp': ('M_HP', 'i64'), 'es': ('M_ES', 'i64')}
        if domain == 'enemy':
            options['coordinates_extra'] = ('M_DIRECTION', 'i32')
            if any(enabled('enemy.' + key) for key in ('life_status', 'finish_reason', 'end_reason', 'end_frame')):
                source['FINISH_REASON'] = 'i32'
        else:
            options['direction'] = ('M_DIRECTION', 'i32')
            if enabled('character.sp'):
                source['MAX_SP'] = 'i32'
            if enabled('character.alive') or enabled('character.deployment'):
                source['FINISH_REASON'] = 'i32'
            if enabled('character.buff_count'):
                source['BUFF_CONTAINER'] = 'u64'
        if attribute_ids or status or immunity:
            source['M_ATTRIBUTES'] = 'u64'
        elements = ('ep_capacity', 'ep_sanity', 'ep_water', 'ep_fire', 'ep_dark', 'ep_anger')
        ep_fields = {index: key for index, key in enumerate(elements) if enabled(f'{domain}.{key}')}
        if ep_fields:
            source['M_EP_ARRAY'] = 'u64'
        if enabled(f'{domain}.ep_break'):
            source['M_EP_CONTROLLER'] = 'u64'
        if enabled(f'{domain}.shield'):
            source['M_SHIELD_CONTROLLER'] = 'u64'
        timing = clock is not None and any(enabled(f'{domain}.{k}') for k in ACTION_FIELDS)
        if enabled(f'{domain}.action_state') or timing:
            source['M_STATE_MACHINE'] = 'u64'
        frame_delta = None
        if timing and enabled(f'{domain}.remaining_time'):
            raw_delta = m.read(static_fields + gs.BattleControllerStaticFields.DELTA_PLAY_TIME_FP, 8)
            if raw_delta is not None:
                delta = struct.unpack('<q', raw_delta)[0] / 2**32
                if 0 < delta <= 1.0:
                    frame_delta = delta
        for field, (name, kind) in options.items():
            if enabled(f'{domain}.{field}'):
                source[name] = kind
        rows, identities = [], {}
        codes = {}
        enemy_names = {}
        if domain == 'enemy' and validated and enabled('enemy.name'):
            names = self._enemy_catalog.names if self._enemy_catalog is not None else None
            enemy_names = load_enemy_db() if names is None else names
        if domain == 'enemy' and validated and self._handbook is not None and enabled('enemy.code'):
            try:
                codes = self._handbook.codes()
            except (ValueError, ReadFailure):
                pass
        bodies = self._field_layout('EntityFields', source).read_many(m, (address for address, _ in validated))
        skills = {}
        predict = domain == 'enemy' and enabled('enemy.next_action')
        paths = {}
        path_fields = {field for field in PATH_FIELDS.values() if domain == 'enemy' and enabled('enemy.' + field)}
        if domain == 'enemy' and enabled('enemy.skill') and validated:
            skills = self._measure_read('enemy_skills', lambda: self._enemy_skill_lists(
                [address for address, _ in validated]))
        if clock is not None and path_fields and validated:
            if self._paths is None:
                self._paths = PcPathReader(m, self.profile)
            paths = self._measure_read('enemy_paths', lambda: self._paths.capture_many(
                [address for address, _ in validated], clock, static_fields, policy))
        if core:
            m.read_ustrings(data['ID'] for data in bodies)
        core_positions = None
        if core and enabled('enemy.pos'):
            offset = self._offset('EnemyFields', 'M_POS_IN_LAST_FRAME')
            core_positions = m.batch_read([(address + offset, 8) for address, _ in validated])
        core_max_hp = self._core_max_hp(bodies) if core and attribute_ids else {}
        full_attributes = self._measure_read(domain + '_attributes', lambda: self._read_unit_attributes(
            [data.get('M_ATTRIBUTES') for data in bodies], attribute_ids, status, immunity)) if (
                not core and (attribute_ids or status or immunity)) else {}
        for index, ((address, instance_uid), data) in enumerate(zip(validated, bodies)):
            cid = m.read_ustring(data['ID'])
            if not cid:
                raise PcReadError('unit_identity_missing')
            identity = address, cid, instance_uid, data['M_RESPAWN_CNT']
            row_id = self._row_ids[domain].get(identity)
            if row_id is None:
                if domain == 'enemy':
                    row_id = _enemy_row_id(self._enemy_id_key, *identity)
                else:
                    self._row_sequence += 1
                    row_id = f'pc-{domain}-{self._row_sequence}'
            identities[identity] = row_id
            values = {'id': row_id, 'enemyId' if domain == 'enemy' else 'characterId': cid}
            usable = {'eid' if domain == 'enemy' else 'cid'}
            if cid in codes and codes[cid]:
                values['code'] = codes[cid]
                usable.add('code')
            if enabled(f'{domain}.name'):
                if domain == 'enemy':
                    named = enemy_names.get(cid) or {}
                    values['name'] = named.get('name') or cid
                else:
                    values['name'] = self._deploy._lookup_char_name(cid) or cid
                usable.add('name')
            for field, key, raw in (('hp', 'hp', 'M_HP'), ('es', 'elementShield', 'M_ES')):
                if raw in data:
                    values[key] = data[raw] / 2**32
                    usable.add(field)
            if 'FINISH_REASON' in data:
                values.update(alive=data['FINISH_REASON'] == 0, finishReason=data['FINISH_REASON'])
                if domain == 'enemy':
                    if 'hp' in values:
                        values['alive'] = values['alive'] and values['hp'] > 0
                    values['lifecycle'] = 'active'
                    usable.update(('life_status', 'finish_reason'))
                else:
                    usable.add('alive')
            if 'M_DIRECTION' in data:
                values['direction'] = data['M_DIRECTION']
                if domain == 'character':
                    usable.add('direction')
            if core:
                max_hp = core_max_hp.get(data.get('M_ATTRIBUTES'))
                if max_hp is not None:
                    values['attributes'] = {0: max_hp}
                    usable.add('attr_0')
                    if 'hp' in usable:
                        values['maxHp'] = max_hp
            elif data.get('M_ATTRIBUTES') in full_attributes:
                attributes, fields = full_attributes[data['M_ATTRIBUTES']]
                values.update(attributes)
                usable.update(fields)
                if 'attr_0' in fields and 'hp' in usable:
                    values['maxHp'] = attributes['attributes'][0]
            self._runtime_fields(address, domain, data, ep_fields, values, usable)
            if 'MAX_SP' in data:
                try:
                    value = self._observed_fp(address + self._offset('EntityFields', 'M_SP'))
                    if value is not None:
                        values.update(sp=value, maxSp=data['MAX_SP'])
                        usable.add('sp')
                except PcReadError:
                    pass
            if 'BUFF_CONTAINER' in data:
                try:
                    values['buffCount'] = self._buff_count(address, data['BUFF_CONTAINER'])
                    usable.add('buff_count')
                except (PcReadError, OSError):
                    pass
            if domain == 'enemy':
                if enabled('enemy.coordinates_extra'):
                    try:
                        x, y = m.unpack(address + self._offset('EnemyFields', 'M_BLOCK_POSITION'), '<ff')
                        row, col = m.unpack(address + self._offset('EnemyFields', 'ROUTE_SPAWN_POS'), '<ii')
                        if math.isfinite(x) and math.isfinite(y):
                            values.update(blockedPosition={'x': x, 'y': y}, spawnPosition={'x': col, 'y': row})
                            usable.add('coordinates_extra')
                    except PcReadError:
                        pass
                if enabled('enemy.pos'):
                    if core_positions is None:
                        x, y = m.unpack(address + self._offset('EnemyFields', 'M_POS_IN_LAST_FRAME'), '<ff')
                    else:
                        raw = core_positions[index]
                        if raw is None:
                            raise PcReadError('read_failed')
                        x, y = struct.unpack('<ff', raw)
                    if math.isfinite(x) and math.isfinite(y):
                        values['position'] = {'x': x, 'y': y}
                        usable.add('pos')
                if self._unity is not None and enabled('enemy.precise_pos'):
                    try:
                        values['precisePosition'] = self._unity.precise_position(self._typed_memory, address)
                        usable.add('precise_pos')
                    except ReadFailure:
                        pass
                if address in skills:
                    try:
                        values['skills'] = self._measure_read('enemy_skills', lambda:
                            self._enemy_skills(address, skills[address], for_prediction=predict))
                        usable.add('skill')
                        if predict:
                            sp = self._observed_fp(address + self._offset('EntityFields', 'M_SP'))
                            if sp is not None:
                                values.setdefault('action', {})['sp'] = sp
                    except (PcReadError, OSError):
                        pass
                path = paths.get(address)
                if path and path.get('available'):
                    values['pathing'] = path
                    usable.update(path_fields)
            else:
                self._character_fields(address, policy, values, usable)
            if timing and 'action_state' in usable:
                if self._action_reader is None:
                    self._action_reader = PcActions(m, self._fields)
                if enabled(f'{domain}.remaining_time') and 'abnormal_status' in usable:
                    try:
                        self._measure_read('status_buffs', lambda: self._add_status_timers(address, domain, values))
                    except PcReadError:
                        pass
                try:
                    action, evidence = self._action_reader.read(address, domain, data['M_STATE_MACHINE'],
                                                                values, policy, clock, frame_delta)
                    values['action'].update(action)
                    usable.update(evidence)
                except (ValueError, ReadFailure):
                    pass
            rows.append((values, usable))
        verify()
        self._pending_ids[domain] = identities
        return rows

    def _core_max_hp(self, bodies):
        m = self.memory
        offset = self._offset('AttributesFields', 'M_CACHED_DATA')
        owners = tuple(dict.fromkeys(data['M_ATTRIBUTES'] for data in bodies if data.get('M_ATTRIBUTES')))
        headers = m.batch_read([(owner, offset + 8) for owner in owners])
        arrays = {}
        for owner, raw in zip(owners, headers):
            if raw is not None and m.klass_name(struct.unpack_from('<Q', raw)[0]) == 'Attributes':
                address = struct.unpack_from('<Q', raw, offset)[0]
                if address:
                    arrays[owner] = address
        addresses = tuple(dict.fromkeys(arrays.values()))
        values = {}
        for address, raw in zip(addresses, m.batch_read([(address, 0x48) for address in addresses])):
            if raw is None:
                continue
            klass = struct.unpack_from('<Q', raw)[0]
            count, key, hidden, initialized = struct.unpack_from('<QQQB', raw, 0x18)
            if key and initialized == 1 and 0 < count <= 256 and m.klass_name(klass) == 'ObscuredFP[]':
                values[address] = obscured_fp_to_float(key, hidden)
        return {owner: values.get(address) for owner, address in arrays.items()}

    def _details(self, bc, domain, request, policy):
        result = {}
        selected = request.get('ids', ())
        scope_all = request.get('scopeAll', False)
        demand = {key for key in ('talents', 'dynamicAbilities', 'equipment', 'attackRange', 'globalBuffs',
                                  'specialShield') if policy.enabled(domain + '_detail.' + key)}
        for (address, unit_id, instance_uid, _), row_id in self._pending_ids.get(domain, {}).items():
            if not scope_all and row_id not in selected:
                continue
            values = {}
            raw = policy.enabled(domain + '_detail.rawAttributes')
            cached = policy.enabled(domain + '_detail.attributes')
            if raw or cached:
                try:
                    attributes = self._fields('EntityFields', address, M_ATTRIBUTES='u64')['M_ATTRIBUTES']
                    self.memory.expect(attributes, 'Attributes')
                    for needed, source, name in ((raw, 'M_RAW_DATA', 'rawAttributes'),
                                                  (cached, 'M_CACHED_DATA', 'attributes')):
                        if not needed:
                            continue
                        try:
                            pointer = self._fields('AttributesFields', attributes, **{source: 'u64'})[source]
                            values[name] = self._attribute_array(pointer, range(self.profile['enums']['AttributeType']['E_NUM']))
                        except PcReadError:
                            pass
                except PcReadError:
                    pass
            show_buffs = policy.enabled(domain + '_detail.buffs')
            buffs = None
            if show_buffs or domain == 'enemy' and 'specialShield' in demand:
                try:
                    buffs = self._measure_read(domain + '_buffs', lambda: self._active_buffs(address))
                    if show_buffs:
                        values['buffs'] = buffs
                except (PcReadError, ReadFailure):
                    pass
            values.update(self._measure_read(domain + '_detail_fields', lambda:
                self._detail_reader.read(bc, address, unit_id, domain, demand, buffs)))
            if instance_uid != self.memory.unpack(address + 0x18, '<I')[0]:
                continue
            result[row_id] = values
        return result

    def _buff_count(self, entity, container):
        internal = self._buff_list(entity, container)
        return self.memory.list_size(internal) if internal else 0

    def _buff_list(self, entity, container):
        if not container:
            return 0
        m = self.memory
        m.expect(container, 'BuffContainer')
        if m.pointer(container + 0x10) != entity:
            raise PcReadError('object_identity_mismatch')
        double = self._fields('BuffContainerFields', container, M_BUFFS='u64')['M_BUFFS']
        if not double:
            return 0
        m.expect(double, 'SortedDoubleBufferedBuffList')
        return m.pointer(double + 0x10)

    def _active_buffs(self, entity, *, native=False):
        m = self.memory
        read_membership = getattr(m.memory, 'native_buff_membership', None)
        if native and read_membership is not None:
            offsets = self._offset('EntityFields', 'BUFF_CONTAINER'), self._offset('BuffContainerFields', 'M_BUFFS')
            membership = read_membership(entity, *offsets)
            if membership is False:
                raise PcReadError('buff_list_unverified')
            if membership is not None:
                container, _, items = membership
                values = self._decode_active_buffs(container, items)
                if membership != read_membership(entity, *offsets):
                    raise PcReadError('buff_list_changed')
                return values
        container = self._fields('EntityFields', entity, BUFF_CONTAINER='u64')['BUFF_CONTAINER']
        internal = self._buff_list(entity, container)
        if not internal:
            return []
        count = m.list_size(internal)
        if count > 512:
            raise PcReadError('invalid_buff_count')
        array = m.pointer(internal + 0x10)
        items = m.unpack(array + 0x20, '<' + 'Q8x' * count) if count else ()
        result = self._decode_active_buffs(container, items)
        if (internal != self._buff_list(entity, container) or array != m.pointer(internal + 0x10)
                or count != m.list_size(internal)):
            raise PcReadError('buff_list_changed')
        return result

    def _decode_active_buffs(self, container, items):
        m = self.memory
        self._check_buff_owners(container, items)
        layout = self._field_layout('BuffFields', dict(
            KEY='u64', OVERRIDE_KEY='u64', EFFECT_KEY='u64', INSTANCE_UID='u32', PRIORITY='i32',
            M_STACK_CNT='i32', M_TRIGGER_CNT='i32', M_MAX_VALID_STACK_CNT='i32', M_LIFE_TIME='i64',
            M_REMAINING_TIME='i64', M_EXISTING_TIME='i64', IS_FINISHED='u8', IS_VALID='u8',
            IS_ACTUALLY_ENABLED='u8', IS_EP_BREAK_BUFF='u8', HAS_SHIELD='u8', SHIELD_MASK='i32', M_BLACKBOARD='u64'))
        rows = layout.read_many(m, items)
        m.read_ustrings(data[key] for data in rows for key in ('KEY', 'OVERRIDE_KEY', 'EFFECT_KEY'))
        boards = read_boards(self._typed_memory, (data['M_BLACKBOARD'] for data in rows), runtime=True)
        result = []
        for data in rows:
            flags = {k: data[k] for k in ('IS_FINISHED', 'IS_VALID', 'IS_ACTUALLY_ENABLED', 'IS_EP_BREAK_BUFF', 'HAS_SHIELD')}
            if any(value not in (0, 1) for value in flags.values()):
                raise PcReadError('invalid_buff_state')
            board = data['M_BLACKBOARD']
            result.append({'key': m.read_ustring(data['KEY']), 'override_key': m.read_ustring(data['OVERRIDE_KEY']),
                'effect_key': m.read_ustring(data['EFFECT_KEY']), 'instance_uid': data['INSTANCE_UID'],
                'priority': data['PRIORITY'], 'stack_count': data['M_STACK_CNT'], 'trigger_count': data['M_TRIGGER_CNT'],
                'max_valid_stack_count': data['M_MAX_VALID_STACK_CNT'], 'life_time': data['M_LIFE_TIME'] / 2**32,
                'remaining_time': data['M_REMAINING_TIME'] / 2**32, 'existing_time': data['M_EXISTING_TIME'] / 2**32,
                'finished': bool(flags['IS_FINISHED']), 'valid': bool(flags['IS_VALID']),
                'enabled': bool(flags['IS_ACTUALLY_ENABLED']), 'ep_break_buff': bool(flags['IS_EP_BREAK_BUFF']),
                'has_shield': bool(flags['HAS_SHIELD']), 'shield_mask': data['SHIELD_MASK'],
                'blackboard': boards[board] or []})
        return result

    def _check_buff_owners(self, container, buffs):
        addresses = [(buff, 0x18) for buff in buffs]
        for raw in self.memory.batch_read(addresses):
            if raw is None:
                raise PcReadError('read_failed')
            klass, owner = struct.unpack('<Q8xQ', raw)
            self.memory.expect_derived_class(klass, 'Buff')
            if owner != container:
                raise PcReadError('object_identity_mismatch')

    def _add_status_timers(self, entity, domain, values):
        flags = [i for i, count in enumerate(values['abnormalFlags'][:64]) if count > 0]
        combos = [i for i, count in enumerate(values['abnormalCombos'][:64]) if count > 0]
        if not (flags or combos):
            return
        m = self.memory
        container = self._fields('EntityFields', entity, BUFF_CONTAINER='u64')['BUFF_CONTAINER']
        listing = self._buff_list(entity, container)
        by_status = {}
        items = tuple(buff for (buff,) in m.list_records(listing, '<Q8x', 512))
        self._check_buff_owners(container, items)
        layout = self._field_layout('BuffFields', dict(
            M_LIFE_TIME='i64', M_REMAINING_TIME='i64', IS_FINISHED='u8', IS_VALID='u8',
            IS_ACTUALLY_ENABLED='u8', ABNORMAL_FLAG_MASK='u64', ABNORMAL_COMBO_MASK='u64'))
        for data in layout.read_many(m, items):
            if (data['IS_FINISHED'], data['IS_VALID'], data['IS_ACTUALLY_ENABLED']) != (0, 1, 1):
                continue
            times = data['M_LIFE_TIME'] / 2**32, data['M_REMAINING_TIME'] / 2**32
            for kind, indices, mask in (('flag', flags, data['ABNORMAL_FLAG_MASK']),
                                        ('combo', combos, data['ABNORMAL_COMBO_MASK'])):
                for index in indices:
                    if mask & (1 << index):
                        by_status.setdefault(f'{kind}:{index}', []).append(times)
        if listing != self._buff_list(entity, container):
            raise PcReadError('buff_list_changed')
        timers = project_status_timers(by_status)
        values['statusTimers'] = timers
        primary = ({gs.EnemyState.STUN: 'flag:0', gs.EnemyState.FROZEN: 'flag:16',
                    gs.EnemyState.LEVITATE: 'flag:25', gs.EnemyState.PALSY: 'flag:39'} if domain == 'enemy' else
                   {gs.CharacterState.STUN: 'flag:0', gs.CharacterState.FROZEN: 'flag:16',
                    gs.CharacterState.DOZE: 'flag:43'})
        action = values['action']
        timer = timers.get(primary.get(action['state_id'])) or timers.get('combo:0')
        if timer and timer['remaining'] is not None:
            action['status_remaining'] = timer['remaining']

    def _characters(self, bc, policy, clock=None, static_fields=None):
        rows = self._units(bc, 'character', policy, clock, static_fields)
        if not policy.group_enabled('character', 'damage'):
            return rows
        try:
            battle_stats, stats = self._character_stats(bc)
        except (PcReadError, OSError):
            return rows
        sampled_damage = {}
        for values, usable in rows:
            cid = values['characterId']
            entry = stats.get(cid)
            if entry:
                try:
                    self._damage_fields(entry, policy, values, usable)
                    if 'damage_total' in usable:
                        sampled_damage[cid] = values['damageTotal']
                except (PcReadError, OSError):
                    pass
        if policy.enabled('character.global_total_damage') or policy.enabled('character.unattributed_damage'):
            try:
                for cid in stats.keys() - sampled_damage.keys():
                    values, usable = {}, set()
                    self._damage_fields(stats[cid], policy, values, usable)
                    if 'damage_total' not in usable:
                        raise PcReadError('damage_attribution_unavailable')
                    sampled_damage[cid] = values['damageTotal']
                total = self.memory.unpack(battle_stats + 0xBC, '<f')[0]
                if math.isfinite(total):
                    self._pending_damage = total, sampled_damage
            except PcReadError:
                pass
        return rows

    def _accept_damage(self, domains, policy):
        tracking = policy.enabled('character.unattributed_damage')
        global_enabled = policy.enabled('character.global_total_damage')
        if not tracking:
            self._damage_tracker = None
        if not (tracking or global_enabled) or self._pending_damage is None:
            return
        character_rows = domains.get('characters', {}).get('value')
        if character_rows is None:
            return
        total, damage = self._pending_damage
        snapshots = {cid: {'damage_total': amount} for cid, amount in damage.items()}
        observed, unattributed = 0.0, 0.0
        if tracking:
            enemy_rows = domains.get('enemies', {}).get('value')
            if enemy_rows is None or any('hp' not in fields or values.get('maxHp') is None
                                         for values, fields in enemy_rows):
                return
            if self._damage_tracker is None:
                self._damage_tracker = CharacterReader(EnemyReader(mc=self.memory))
            tracker = self._damage_tracker
            enemies = [SimpleNamespace(addr=int(values['id'].rsplit('-', 1)[1]), hp=values['hp'],
                       max_hp=values['maxHp'], lifecycle='departed' if values.get('alive') is False else 'active')
                       for values, _ in enemy_rows]
            tracker._update_unattributed_tracking(True, enemies, max(abs(total), sum(damage.values())))
            observed = tracker._observed_enemy_damage_total
            unattributed = tracker._committed_unattributed_damage
        summary = CharacterReader._make_global_damage_summary(total, snapshots, observed, unattributed, tracking)
        values, usable = {}, set()
        if global_enabled:
            values['globalDamageSummary'] = summary.global_total_damage
            usable.add('global_total_damage')
        if tracking:
            values['unattributedDamage'] = summary.unattributed_damage_total
            usable.add('unattributed_damage')
        for row, fields in character_rows:
            row.update(values)
            fields.update(usable)
        domains['character_damage_summary'] = {'value': ({'id': 'pc-global-damage', 'characterId': summary.cid,
            'name': summary.name, **values}, {'cid', 'name', *usable}), 'reason': ''}

    def _character_stats(self, bc):
        m = self.memory
        logger = self._fields('BattleControllerFields', bc, M_LOGGER='u64')['M_LOGGER']
        m.expect(logger, 'BattleLogger')
        if m.pointer(logger + 0x18) != bc:
            raise PcReadError('object_identity_mismatch')
        stats = m.pointer(logger + 0x30)
        m.expect(stats, 'BattleStats')
        dictionary = m.pointer(stats + 0x30)
        count = m.list_size(dictionary, 'ListDict`2')
        if count > 256:
            raise PcReadError('invalid_stats_count')
        if not count:
            return stats, {}
        items = m.pointer(dictionary + 0x10)
        pairs = m.unpack(items + 0x20, f'<{count * 2}Q')
        result = {}
        for index in range(0, len(pairs), 2):
            key, value = pairs[index:index + 2]
            m.expect(value, 'CharAdvancedStats')
            result[m.read_ustring(key)] = value
        if items != m.pointer(dictionary + 0x10) or count != m.list_size(dictionary, 'ListDict`2'):
            raise PcReadError('stats_list_changed')
        return stats, result

    def _primitive_list(self, address, fmt):
        if not address:
            return None
        count = self.memory.list_size(address)
        if count > 32:
            raise PcReadError('invalid_stats_count')
        items = self.memory.pointer(address + 0x10)
        return self.memory.unpack(items + 0x20, f'<{count}{fmt}') if count else ()

    def _damage_fields(self, stats, policy, values, usable):
        m = self.memory
        by_kind = {'physical': 1, 'magical': 2, 'pure': 3, 'element': 5}
        if policy.enabled('character.damage_range'):
            ends = [abs(value) for value in m.unpack(stats + 0x10, '<ff')]
            if all(math.isfinite(value) for value in ends):
                values['damageRange'] = {'min': min(ends), 'max': max(ends)}
                usable.add('damage_range')
        damage_total = policy.enabled('character.damage_total')
        if damage_total or policy.enabled('character.healing_total') or any(
                policy.enabled('character.damage_' + kind) for kind in by_kind):
            raw = self._primitive_list(m.pointer(stats + 0x38), 'f')
            if raw is not None and len(raw) == 6 and all(math.isfinite(value) for value in raw):
                damage = {kind: max(0., raw[index]) for kind, index in by_kind.items()}
                fields = {kind: value for kind, value in damage.items() if policy.enabled('character.damage_' + kind)}
                if fields:
                    values['damageByType'] = fields
                    usable.update('damage_' + kind for kind in fields)
                if damage_total:
                    total = sum(damage.values())
                    fallback = m.unpack(stats + 0x20, '<f')[0] if total == 0 else 0
                    if math.isfinite(fallback):
                        values['damageTotal'] = total or max(0., -fallback)
                        usable.add('damage_total')
                if policy.enabled('character.healing_total'):
                    values['healingTotal'] = max(0., raw[4])
                    usable.add('healing_total')
        if policy.enabled('character.element_output_total') or policy.enabled('character.element_output_by_type'):
            raw = self._primitive_list(m.pointer(stats + 0x28), 'f')
            if raw is not None and len(raw) == 5 and all(math.isfinite(value) for value in raw):
                values.update(elementOutputTotal=sum(map(abs, raw)),
                              elementOutputByType={index: abs(value) for index, value in enumerate(raw, 1)})
                usable.update(('element_output_total', 'element_output_by_type'))
        if policy.enabled('character.element_break_count'):
            raw = self._primitive_list(m.pointer(stats + 0x30), 'i')
            if raw is not None and len(raw) == 5 and all(value >= 0 for value in raw):
                values['elementBreakCount'] = dict(enumerate(raw, 1))
                usable.add('element_break_count')

    def _enemy_skill_lists(self, entities):
        m = self.memory
        links = self._field_layout('EnemyFields', {'M_SKILLS': 'u64', 'M_ALL_SKILLS': 'u64'}).read_many(
            m, entities, allow_missing=True)

        def blocks(addresses, size):
            addresses = tuple(dict.fromkeys(a for a in addresses if a))
            return dict(zip(addresses, m.batch_read([(address, size) for address in addresses])))

        active = blocks((link['M_SKILLS'] for link in links if link is not None), 0x20)
        arrays = blocks((link['M_ALL_SKILLS'] for link in links if link is not None), 0x20)
        active_headers = {}
        for address, raw in active.items():
            if raw is not None:
                klass, items, count = struct.unpack('<Q8xQi4x', raw)
                if m.klass_name(klass) == 'List`1' and 0 <= count <= 32:
                    active_headers[address] = (items, count)
        capacities = blocks((items + 0x18 for items, _ in active_headers.values() if items), 8)
        records = {}
        for entity, link in zip(entities, links):
            if link is None:
                continue
            listing, array = link['M_SKILLS'], link['M_ALL_SKILLS']
            items, count = active_headers.get(listing, (0, -1 if listing else 0))
            cap = capacities.get(items + 0x18) if items else bytes(8)
            if cap is None or not 0 <= count <= struct.unpack('<Q', cap)[0]:
                continue
            total = 0
            if array:
                raw = arrays.get(array)
                if raw is None:
                    continue
                klass, total = struct.unpack('<Q16xQ', raw)
                if total > 32 or m.klass_name(klass) != 'EnemySkill[]':
                    continue
            records[entity] = ((items + 0x20, count * 8), (array + 0x20, total * 8))
        requests = tuple(dict.fromkeys(request for pair in records.values() for request in pair if request[1]))
        bodies = dict(zip(requests, m.batch_read(requests)))
        # Reread list headers after membership, preserving the list version and backing array checks.
        check = blocks(active_headers, 0x20)
        result = {}
        for entity, link in zip(entities, links):
            if entity not in records:
                continue
            listing = link['M_SKILLS']
            if listing and active[listing] != check[listing]:
                continue
            raw = [bodies[request] if request[1] else b'' for request in records[entity]]
            if None not in raw:
                result[entity] = tuple(struct.unpack(f'<{len(data) // 8}Q', data) for data in raw)
        return result

    def _enemy_skills(self, entity, membership, *, for_prediction=False):
        m = self.memory
        active_items, all_items = membership
        objects = tuple(dict.fromkeys((*active_items, *all_items)))
        if not objects:
            return []
        m.expect_many(objects, 'EnemySkill')
        skills = self._field_layout('EnemySkillFields', {'OWNER':'u64', 'DATA':'u64', 'M_COOLDOWN_TIMER':'u64',
            'M_TRIGGER_CNT':'i32', 'MAX_TRIGGER_TIME':'i32', 'M_SP_COST':'i32'}).read_many(m, objects)
        if any(skill['OWNER'] != entity for skill in skills):
            raise PcReadError('object_identity_mismatch')
        data_addresses = [skill['DATA'] for skill in skills]
        timer_addresses = [skill['M_COOLDOWN_TIMER'] for skill in skills]
        m.expect_many(data_addresses, 'ESkillData')
        m.expect_many(timer_addresses, 'PeriodicTimer')
        data_rows = self._field_layout('ESkillDataFields', {'PREFAB_KEY':'u64', 'PRIORITY':'i32'}).read_many(m, data_addresses)
        timers = self._field_layout('PeriodicTimerFields', {'M_PERIOD_TIME':'i64', 'M_REMAINING_TIME':'i64'}).read_many(m, timer_addresses)
        m.read_ustrings(data['PREFAB_KEY'] for data in data_rows)
        rows = []
        for obj, skill, data, timer in zip(objects, skills, data_rows, timers):
            row = {'name': m.read_ustring(data['PREFAB_KEY']), 'priority': data['PRIORITY'],
                         'period': timer['M_PERIOD_TIME'] / 2**32,
                         'remaining': timer['M_REMAINING_TIME'] / 2**32,
                         'trigger_count': skill['M_TRIGGER_CNT'], 'max_triggers': skill['MAX_TRIGGER_TIME'],
                         'sp_cost': skill['M_SP_COST']}
            if for_prediction:
                try:
                    row.update(self._enemy_skill_rule(entity, obj, obj in active_items))
                except PcReadError:
                    pass
            rows.append(row)
        return rows

    def _enemy_skill_rule(self, entity, skill, enabled):
        m = self.memory
        family, trigger, check_parent = m.unpack(skill + 0x18, '<i4xQB')
        ignore_silence = m.unpack(skill + 0x38, '<B')[0]
        parent = m.pointer(skill + 0x78)
        if check_parent not in (0, 1) or ignore_silence not in (0, 1) or family & ~31:
            raise PcReadError('invalid_enemy_skill_rule')
        if parent:
            m.expect_derived(parent, 'UnitMode')
        rule = dict(family_mask=family, check_parent_active=bool(check_parent), parent_mode_addr=parent,
                    ignore_silence=bool(ignore_silence), is_enabled=enabled, has_trigger=bool(trigger), skill_addr=skill)
        if trigger:
            m.expect_derived(trigger, 'TargetTrigger')
            rule['trigger_type'] = m.read_klass_name(trigger)
            if rule['trigger_type'] == 'SpTrigger':
                kind, limit, compare, owner = m.unpack(trigger + 0x20, '<ifi4xQ')
                if owner == entity and math.isfinite(limit):
                    rule.update(trigger_value_type=kind, trigger_value=limit, trigger_compare_type=compare)
            elif rule['trigger_type'] == 'AlwaysTrigger':
                rule.update(trigger_ready=True, trigger_reason='AlwaysTrigger')
        return rule

    def _character_fields(self, address, policy, values, usable):
        m = self.memory
        if policy.enabled('character.pos'):
            try:
                tile = self._fields('CharacterFields', address, ROOT_TILE='u64')['ROOT_TILE']
                m.expect_derived(tile, 'Tile')
                graphic = m.pointer(tile + 0x30)
                m.expect_derived(graphic, 'TileGraphic')
                if graphic == m.pointer(tile + 0x30):
                    row, col = m.unpack(graphic + 0x20, '<ii')
                    values['position'] = {'row': row, 'col': col, 'x': col, 'y': row}
                    usable.add('pos')
            except (PcReadError, OSError):
                pass
        if policy.enabled('character.blocked'):
            try:
                count, volume = self._character_blocking(address)
                values.update(blockedCount=count, blockedVolume=volume)
                usable.add('blocked')
            except PcReadError:
                pass
        if policy.enabled('character.skill'):
            try:
                values['skill'] = self._measure_read('character_skill', lambda:
                    self._character_skill(address, values.get('sp'), values.get('maxSp')))
                usable.add('skill')
            except PcReadError:
                pass
        if policy.enabled('character.deployment') and 'finishReason' in values:
            try:
                deployment = self._fields('CharacterFields', address, DEPLOY_COST_THIS_TIME='i32', CARD_UID='u32')
                values['deployment'] = {'deploy_cost_this_time': deployment['DEPLOY_COST_THIS_TIME'],
                                        'card_uid': deployment['CARD_UID']}
                usable.add('deployment')
            except OSError:
                pass
        requested = {}
        groups = {'kind': {'IS_TOKEN': 'u8'}, 'profession': {'PROFESSION': 'i32'},
                  'level': {'LEVEL': 'i32', 'EVOLVE_PHASE': 'i32'},
                  'identity': {'UNIQUE_ID': 'u32', 'POTENTIAL_RANK': 'i32', 'FAVOR_BATTLE_PHASE': 'i32',
                               'RARITY': 'i32', 'IS_ASSIST': 'u8', 'IS_PREDEFINED': 'u8', 'IS_HIDDEN': 'u8',
                               'TEAM_KEY': 'u64', 'NATION_ID': 'u64', 'GROUP_ID': 'u64', 'TEAM_ID': 'u64',
                               'TOKEN_OR_HOST_KEY': 'u64', 'TOKEN_OR_HOST_UID': 'u32'}}
        for field, types in groups.items():
            if policy.enabled(f'character.{field}'):
                requested.update(types)
        if not requested:
            return
        try:
            data = self._fields('CharacterFields', address, DATA='u64')['DATA']
            m.expect(data, 'BattleCharacterData')
            fields = self._fields('BattleCharacterDataFields', data, **requested)
            if 'IS_TOKEN' in fields and fields['IS_TOKEN'] in (0, 1):
                values['kind'] = 'token' if fields['IS_TOKEN'] else 'operator'
                usable.add('kind')
            if 'PROFESSION' in fields:
                values['profession'] = fields['PROFESSION']
                usable.add('profession')
            if 'LEVEL' in fields:
                values['level'] = {'level': fields['LEVEL'], 'elite': fields['EVOLVE_PHASE']}
                usable.add('level')
            if 'UNIQUE_ID' in fields:
                values['identity'] = {name.lower(): m.read_ustring(fields[name]) if kind == 'u64'
                                      else bool(fields[name]) if kind == 'u8' else fields[name]
                                      for name, kind in groups['identity'].items()}
                values['identity']['favor_phase'] = values['identity'].pop('favor_battle_phase')
                usable.add('identity')
        except (PcReadError, OSError):
            pass

    def _character_blocking(self, address):
        m = self.memory
        block = self._fields('CharacterFields', address, BLOCK_MANAGER='u64')['BLOCK_MANAGER']
        if not block:
            return 0, 0
        m.expect(block, 'BlockManager')
        manager = self._fields('BlockManagerFields', block, BLOCKED_ENEMY_MANAGER='u64')['BLOCKED_ENEMY_MANAGER']
        if not manager:
            return 0, 0
        m.expect(manager, 'BlockedEnemyManager')
        fields = self._fields('BlockedEnemyManagerFields', manager, TOTAL_VOLUME='i32', BLOCKED_ENEMIES='u64')
        enemies = fields['BLOCKED_ENEMIES']
        count = m.list_size(enemies) if enemies else 0
        if not 0 <= count <= 128 or fields['TOTAL_VOLUME'] < 0:
            raise PcReadError('invalid_blocking_state')
        return count, fields['TOTAL_VOLUME']

    def _character_skill(self, address, current_sp, max_sp):
        # BasicSkill, SkillData and SpData layouts match the PC 2.8.01 dump.
        m = self.memory
        source = self._fields('CharacterFields', address, SKILL='u64', SKILL_DATA='u64')
        skill, data = source['SKILL'], source['SKILL_DATA']
        if not skill and not data:
            return {}
        bs, sd, spd = gs.BasicSkillFields, gs.SkillDataFields, gs.SpDataFields
        m.expect_derived(skill, 'BasicSkill')
        m.expect(data, 'SkillData')
        runtime_data, fixed_data = m.batch_read([
            (skill + bs.TRIGGER_COUNT, bs.MAX_TRIGGER_TIME + 4 - bs.TRIGGER_COUNT),
            (data + sd.NAME, sd.DURATION + 4 - sd.NAME),
        ])
        if runtime_data is None or fixed_data is None:
            raise PcReadError('read_failed')

        def fixed(fmt, offset):
            return struct.unpack_from(fmt, fixed_data, offset - sd.NAME)

        def live(fmt, offset):
            return struct.unpack_from(fmt, runtime_data, offset - bs.TRIGGER_COUNT)

        if live('<QQ', bs.OWNER) != (address, data):
            raise PcReadError('object_identity_mismatch')
        strings = {key: fixed('<Q', offset)[0] for key, offset in (
            ('name', sd.NAME), ('skill_id', sd.SKILL_ID), ('range_id', sd.RANGE_ID),
            ('icon_id', sd.ICON_ID), ('description', sd.DESCRIPTION), ('prefab_key', sd.PREFAB_KEY))}
        m.read_ustrings(strings.values())
        result = {key: m.read_ustring(pointer) for key, pointer in strings.items()}
        skill_type, duration_type = fixed('<ii', sd.SKILL_TYPE)
        duration = fixed('<f', sd.DURATION)[0]
        if not math.isfinite(duration):
            raise PcReadError('invalid_skill_duration')
        result.update(type=skill_type, duration_type=duration_type, duration=duration,
                      level=fixed('<i', sd.LEVEL)[0], current_sp=current_sp, max_sp=max_sp)
        sp = fixed('<Q', sd.SP_DATA)[0]
        if sp:
            m.expect(sp, 'SpData')
            sp_values = m.unpack(sp + spd.SP_TYPE, f'<{spd.INIT_SP + 9 - spd.SP_TYPE}s')[0]
            result['sp'] = {'type': struct.unpack_from('<i', sp_values)[0]}
            for key, offset in (('max_charge', spd.MAX_CHARGE_TIME), ('cost', spd.SP_COST), ('init_sp', spd.INIT_SP)):
                key_value, hidden, initialized = struct.unpack_from('<iiB', sp_values, offset - spd.SP_TYPE)
                if initialized == 1:
                    result['sp'][key] = key_value ^ hidden
        triggers, wait, early, overloaded, min_sp = live('<i4xBBBxi', bs.TRIGGER_COUNT)
        if any(flag not in (0, 1) for flag in (wait, early, overloaded)):
            raise PcReadError('invalid_skill_state')
        runtime = {'class': m.read_klass_name(skill), 'trigger_count': triggers, 'wait_for_end': bool(wait),
                   'early_finished': bool(early), 'overloaded': bool(overloaded), 'min_sp': min_sp,
                   'max_triggers': live('<i', bs.MAX_TRIGGER_TIME)[0]}
        ability = live('<Q', bs.ABILITY)[0]
        if ability:
            m.expect_derived(ability, 'Ability')
            fields = self._fields('AbilityFields', ability, OWNER='u64', IS_CASTING='u8', CAST_START_FRAME='u32',
                                  IS_ATTACHED='u8', FINISH_REASON='i32', COOLDOWN_TIMER='u64')
            if fields['OWNER'] != address or any(fields[key] not in (0, 1) for key in ('IS_CASTING', 'IS_ATTACHED')):
                raise PcReadError('object_identity_mismatch')
            runtime.update(ability_class=m.read_klass_name(ability), casting=bool(fields['IS_CASTING']),
                           cast_start_frame=fields['CAST_START_FRAME'], attached=bool(fields['IS_ATTACHED']),
                           finish_reason=fields['FINISH_REASON'])
            if fields['COOLDOWN_TIMER']:
                m.expect(fields['COOLDOWN_TIMER'], 'PeriodicTimer')
                timer = self._fields('PeriodicTimerFields', fields['COOLDOWN_TIMER'],
                                     M_PERIOD_TIME='i64', M_REMAINING_TIME='i64')
                runtime.update(cooldown_period=timer['M_PERIOD_TIME'] / 2**32,
                               cooldown_remaining=timer['M_REMAINING_TIME'] / 2**32)
        result['runtime'] = runtime
        cost = result.get('sp', {}).get('cost', max_sp)
        if cost is not None and current_sp is not None:
            result['ready'] = cost > 0 and current_sp >= cost and not wait
        if source != self._fields('CharacterFields', address, SKILL='u64', SKILL_DATA='u64'):
            raise PcReadError('skill_changed')
        return result

    def _observed_fp(self, address):
        key, hidden, initialized = self.memory.unpack(address, '<QQB')
        return obscured_fp_to_float(key, hidden) if initialized == 1 and key else None

    def _runtime_fields(self, address, domain, data, ep_fields, values, usable):
        m = self.memory
        for field, objects in (('shield', 'M_SHIELD_CONTROLLER'), ('ep_break', 'M_EP_CONTROLLER'),
                               ('action_state', 'M_STATE_MACHINE'), ('elementRemaining', 'M_EP_ARRAY')):
            obj = data.get(objects)
            if not obj:
                continue
            try:
                if field == 'shield':
                    m.expect(obj, 'ShieldUIController')
                    if m.pointer(obj + 0x10) != address:
                        continue
                    value = self._fields('ShieldUIControllerFields', obj, M_SHIELD_TO_SHOW='i64')['M_SHIELD_TO_SHOW']
                    values['shield'] = value / 2**32
                elif field == 'ep_break':
                    m.expect(obj, 'EPController')
                    if m.pointer(obj + 0x18) != address:
                        continue
                    value = self._fields('EPControllerFields', obj, M_IS_IN_BREAK_RECOVERY='u8')['M_IS_IN_BREAK_RECOVERY']
                    if value not in (0, 1):
                        continue
                    values['elementBreakRecovery'] = bool(value)
                elif field == 'action_state':
                    m.expect_derived(obj, 'StateMachine')
                    value = self._fields('StateMachineFields', obj, CURRENT_STATE_ID='i32')['CURRENT_STATE_ID']
                    names = ENEMY_STATE_NAMES if domain == 'enemy' else CharacterState.NAMES
                    values['action'] = {'state_id': value, 'state_name': names.get(value, str(value))}
                else:
                    m.expect(obj, 'FP[]')
                    count = m.unpack(obj + 0x18, '<Q')[0]
                    if not 0 < count <= 64:
                        continue
                    data_values = m.unpack(obj + 0x20, f'<{count}q')
                    values['elementRemaining'] = {index: data_values[index] / 2**32
                                                  for index in ep_fields if index < count}
                    usable.update(key for index, key in ep_fields.items() if index < count)
                    continue
                usable.add(field)
            except (PcReadError, OSError):
                pass

    def _read_unit_attributes(self, addresses, indexes, read_status, read_immunity):
        m = self.memory
        attribute_key = self._offset('AttributesFields', 'M_CACHED_DATA')
        manager_key = self._offset('AttributesFields', 'M_ABNORMAL_COMBO_MGR')
        combo_status = self._offset('AbnormalComboManagerFields', 'M_ABNORMAL_COMBO_COUNTER')
        combo_immunity = self._offset('AbnormalComboManagerFields', 'M_ABNORMAL_COMBO_IMMUNE_COUNTER')
        flag_offsets = [self._offset('AttributesFields', 'M_ABNORMAL_FLAGS_COUNTER')] if read_status else []
        immunity_offsets = [self._offset('AttributesFields', field) for field in (
            'M_ABNORMAL_IMMUNE_COUNTER', 'M_ABNORMAL_ANTI_COUNTER')] if read_immunity else []
        links = {}
        owners = self._typed_blocks(addresses, 'Attributes', max(
            [attribute_key if indexes else 0, manager_key if read_status or read_immunity else 0,
             *flag_offsets, *immunity_offsets]) + 8)
        managers = self._typed_blocks((struct.unpack_from('<Q', raw, manager_key)[0] for raw in owners.values()),
            'AbnormalComboManager', max(combo_status if read_status else 0, combo_immunity if read_immunity else 0) + 8
            ) if read_status or read_immunity else {}
        for address, raw in owners.items():
            attrs = struct.unpack_from('<Q', raw, attribute_key)[0] if indexes else 0
            status = immunity = ()
            if managers:
                manager = managers.get(struct.unpack_from('<Q', raw, manager_key)[0])
                if manager is not None:
                    if read_status:
                        status = (struct.unpack_from('<Q', raw, flag_offsets[0])[0],
                                  struct.unpack_from('<Q', manager, combo_status)[0])
                    if read_immunity:
                        immunity = tuple(struct.unpack_from('<Q', raw, offset)[0] for offset in immunity_offsets) + (
                            struct.unpack_from('<Q', manager, combo_immunity)[0],)
            links[address] = attrs, status, immunity
        attributes = self._read_array_blocks((attrs for attrs, _, _ in links.values()), 'ObscuredFP[]', 0x28, 1)
        counters = self._read_array_blocks((p for _, status, immunity in links.values() for p in (*status, *immunity)),
                                            'Int16[]', 2, 0)
        result = {}
        for address, (attrs, status, immunity) in links.items():
            values, usable = {}, set()
            if attrs in attributes:
                raw = attributes[attrs]
                decoded = self._decode_attributes(raw, len(raw) // 0x28, indexes)
                if decoded:
                    values['attributes'] = decoded
                    usable.update(f'attr_{index}' for index in decoded)
            if status and all(p in counters for p in status):
                flags, combos = (list(struct.unpack(f'<{len(counters[p]) // 2}h', counters[p])) for p in status)
                values.update(abnormalFlags=flags, abnormalCombos=combos,
                    abnormalStatus=[ABNORMAL_FLAG_CN_NAMES.get(i, str(i)) for i, count in enumerate(flags) if count > 0] +
                                   [ABNORMAL_COMBO_CN_NAMES.get(i, str(i)) for i, count in enumerate(combos) if count > 0])
                usable.add('abnormal_status')
            if immunity and all(p in counters for p in immunity):
                values.update((key, list(struct.unpack(f'<{len(counters[p]) // 2}h', counters[p]))) for key, p in zip(
                    ('abnormalImmunes', 'abnormalAntis', 'abnormalComboImmunes'), immunity))
                usable.add('immune_status')
            result[address] = values, usable
        return result

    def _typed_blocks(self, addresses, kind, size):
        addresses = tuple(dict.fromkeys(address for address in addresses if address))
        return {address: raw for address, raw in zip(addresses, self.memory.batch_read([(p, size) for p in addresses]))
                if raw is not None and self.memory.klass_name(struct.unpack_from('<Q', raw)[0]) == kind}

    def _read_array_blocks(self, addresses, kind, width, minimum):
        headers = self._typed_blocks(addresses, kind, 0x20)
        lengths = {p: struct.unpack_from('<Q', raw, 0x18)[0] for p, raw in headers.items()}
        requests = {p: (p + 0x20, length * width) for p, length in lengths.items() if 0 < length <= 256}
        result = {p: raw for p, raw in zip(requests, self.memory.batch_read(tuple(requests.values()))) if raw is not None}
        if minimum == 0:
            result.update((p, b'') for p, length in lengths.items() if length == 0)
        return result

    def _attribute_array(self, address, indexes):
        m = self.memory
        m.expect(address, 'ObscuredFP[]')
        count = m.unpack(address + 0x18, '<Q')[0]
        if not 0 < count <= 256:
            raise PcReadError('invalid_attribute_count')
        raw = m.read(address + 0x20, count * 0x28)
        if raw is None:
            raise PcReadError('attribute_read_failed')
        return self._decode_attributes(raw, count, indexes)

    @staticmethod
    def _decode_attributes(raw, count, indexes):
        attributes = {}
        for index in indexes:
            if index < count:
                key, hidden, initialized = struct.unpack_from('<QQB', raw, index * 0x28)
                if initialized == 1 and key:
                    attributes[index] = obscured_fp_to_float(key, hidden)
        return attributes

    def _operations(self, bc, level_id, policy):
        m = self.memory
        offset = self._offset('BattleControllerFields', 'M_LOGGER')
        logger = m.pointer(bc + offset)
        m.expect(logger, 'BattleLogger')
        layout = self.profile['runtime']['deploy']
        controller, logs, squad = (m.pointer(logger + int(layout[name], 0)) for name in
                                   ('LOGGER_CONTROLLER', 'LOGGER_LOGS', 'LOGGER_SQUAD'))
        if controller != bc:
            raise PcReadError('object_identity_mismatch')
        stage = {'levelId': level_id}
        result = {'stage': stage}
        if policy.enabled('deploy.events'):
            m.expect(logs, 'List`1')
            result['events'] = self._deploy._read_log_list(logs)
        if policy.enabled('stage.squad'):
            m.expect(squad, 'List`1')
            result['squad'] = self._deploy._read_squad(squad)
        if logger != m.pointer(bc + offset) or bc != m.pointer(logger + int(layout['LOGGER_CONTROLLER'], 0)):
            raise PcReadError('object_identity_mismatch')
        return result

    def _stage_info(self, level, level_id):
        if self._stage_type_slot is None:
            raise PcReadError('source_unverified')
        m = self.memory
        klass = m.pointer(self._stage_type_slot)
        if self._typed_memory.class_identity(klass) != ('BattleInOut', 'Torappu.Battle'):
            raise PcReadError('object_identity_mismatch')
        singleton_class = m.pointer(klass + 0x58)
        if self._typed_memory.class_identity(singleton_class)[0] != 'Singleton`1':
            raise PcReadError('object_identity_mismatch')
        slot = m.pointer(singleton_class + 0xB8)
        obj = m.pointer(slot)
        if m.pointer(obj) != klass:
            raise PcReadError('object_identity_mismatch')
        # Both BATTLE_STAGE_INFO and the flags are inline in InParams.
        # On Windows the flags follow the 0x78-byte stageInfo, at obj + 0xA0.
        header = m.unpack(obj + 0x18, '<Q8x5QB3xii')
        owner, stage, code, name, level_ref, zone, replay, difficulty, stamina = header
        flags = m.unpack(obj + 0xA0, '<BBB')
        stage_id, code, name, reported_level, zone_id = map(m.read_ustring, (stage, code, name, level_ref, zone))
        if (owner != level or reported_level != level_id or not LEVEL_ID_RE.fullmatch(reported_level)
                or not STAGE_ID_RE.fullmatch(stage_id) or not code.isprintable() or not name.isprintable()
                or (zone_id and not STAGE_ID_RE.fullmatch(zone_id)) or any(v not in (0, 1) for v in (replay, *flags))
                or obj != m.pointer(slot) or m.unpack(obj + 0x18, '<Q8x5QB3xii') != header):
            raise PcReadError('stage_identity_unverified')
        return {'stageId': stage_id, 'code': code, 'name': name, 'levelId': level_id, 'zoneId': zone_id,
                'canBattleReplay': bool(replay), 'difficulty': difficulty, 'apCost': stamina,
                'isPractice': bool(flags[0]), 'isAutoBattle': bool(flags[1]), 'isFastBattle': bool(flags[2]),
                'source': 'battleInOut'}

    def _journal(self, bc, level_id):
        m = self.memory
        # PC 2.8.01 dump, BattleController.m_replayController and Journal.
        replay = m.pointer(bc + 0xE8)
        if not replay:
            return []
        m.expect(replay, 'ReplayController')
        active = m.unpack(replay + 0x88, '<B')[0]
        if active == 0:
            return []
        if active != 1 or m.read_ustring(m.pointer(replay + 0x38)).lower() != level_id.lower():
            raise PcReadError('journal_identity_unverified')
        logs = m.pointer(replay + 0x58)
        m.expect(logs, 'List`1')
        values = self._deploy._read_log_list(logs)
        if replay != m.pointer(bc + 0xE8) or logs != m.pointer(replay + 0x58):
            raise PcReadError('journal_identity_unverified')
        return values

    def _total_enemies(self, bc):
        m = self.memory
        scheduler = self._fields('BattleControllerFields', bc, SCHEDULER='u64')['SCHEDULER']
        m.expect(scheduler, 'Scheduler')
        fields = self._fields('SchedulerFields', scheduler, TOTAL_ENEMIES_CNT='i32', BATTLE_CONTROLLER='u64')
        count = fields['TOTAL_ENEMIES_CNT']
        if fields['BATTLE_CONTROLLER'] != bc or not 0 <= count <= 100000:
            raise PcReadError('source_unverified')
        return count

    def _scheduler(self, bc):
        scheduler = self._fields('BattleControllerFields', bc, SCHEDULER='u64')['SCHEDULER']
        self.memory.expect(scheduler, 'Scheduler')
        if self._fields('SchedulerFields', scheduler, BATTLE_CONTROLLER='u64')['BATTLE_CONTROLLER'] != bc:
            raise PcReadError('object_identity_mismatch')
        return scheduler

    def _counter(self, bc, name):
        scheduler = self._scheduler(bc)
        block = self._typed_memory.read(bc + 0x10, 0x108) if name in ('currentCost', 'lifePoints') else b''
        return read_bound_counter(name, _PC_COUNTERS[name], self._typed_memory, bc, scheduler, block)

    def _mode(self, bc):
        scheduler = self._scheduler(bc)
        mode = self._fields('BattleControllerFields', bc, GAME_MODE='u64')['GAME_MODE']
        name = self.memory.read_klass_name(mode)
        handler = self.memory.read_klass_name(self.memory.pointer(scheduler + 0x118))
        if not name or not handler:
            raise PcReadError('mode_identity_unavailable')
        supported = self._unity is not None and name == 'DefaultGameMode' and handler == 'DefaultWaveHandler'
        return {'name': name, 'handler': handler, 'supported': supported,
                'reason': '' if supported else 'unsupported_layout'}

    def _map(self, level):
        data = self._fields('LevelDataFields', level, MAP_DATA='u64')['MAP_DATA']
        return self._base_map(data)

    def _base_map(self, data):
        m = self.memory
        m.expect(data, 'MapData')
        # PC 2.8.01 MapData: short[,] map and TileData[] tiles.
        grid, definitions = m.unpack(data + 0x10, '<QQ')
        ref = data, grid, definitions
        if self._map_cache is not None and self._map_cache[0] == ref:
            return self._map_cache[1]
        m.expect(grid, 'Int16[,]')
        m.expect(definitions, 'TileData[]')
        bounds, count = m.unpack(grid + 0x10, '<QQ')
        rows, row_low, cols, col_low = m.unpack(bounds, '<Qi4xQi4x')
        if row_low or col_low or not 0 < rows <= 128 or not 0 < cols <= 128 or rows * cols != count:
            raise PcReadError('invalid_map_bounds')
        indexes = m.unpack(grid + 0x20, f'<{count}h')
        capacity = m.unpack(definitions + 0x18, '<Q')[0]
        if not 0 < capacity <= 16384 or any(not 0 <= i < capacity for i in indexes):
            raise PcReadError('invalid_tile_index')
        pointers = m.unpack(definitions + 0x20, f'<{capacity}Q')
        fields, blackboards = {}, {}
        for index in set(indexes):
            address = pointers[index]
            m.expect(address, 'TileData')
            name, height, buildable, passable, player, advanced = m.unpack(address + 0x10, '<Qiiiii')
            fields[index] = dict(tileKey=m.read_ustring(name), heightType=height, buildableType=buildable,
                                 passableMask=passable, playerSideMask=player, advancedBuildableMask=advanced)
            blackboards[index] = m.pointer(address + 0x30)
        try:
            boards = read_boards(self._typed_memory, blackboards.values())
            for index, values in fields.items():
                values.update(board_fields(boards[blackboards[index]]))
        except ReadFailure as error:
            for values in fields.values():
                values.update(board_fields(reason=error.reason))
        cached = {'rows': rows, 'cols': cols, 'tiles': [
            {**fields[index], 'row': row // cols, 'col': row % cols} for row, index in enumerate(indexes)]}
        result = StageGlobalReader.base_map(cached)
        if (grid, definitions) != m.unpack(data + 0x10, '<QQ'):
            raise PcReadError('map_identity_changed')
        self._map_cache = ref, result
        return result

    def _map_runtime(self, clock, base, policy):
        # Map, Tiles2D, Tile and inline Tile.Options share the audited 2.8.01 layout.
        m = self._typed_memory
        bc = clock.identity[0]
        offset = self._offset('BattleControllerFields', 'MAP')
        address = m.pointer(bc + offset)
        m.identity(address, 'Map')

        def check_frame():
            if self._frame_reader is None:
                return
            from .pc_battle import InconsistentPcFrame, NoPcBattle

            try:
                now = self._frame_reader(clock.identity, policy, paired=True)
            except (InconsistentPcFrame, NoPcBattle) as error:
                raise ReadFailure('frame_inconsistent') from error
            if (now.frame, now.state, now.speed_level) != (clock.frame, clock.state, clock.speed_level):
                raise ReadFailure('frame_inconsistent')

        result = StageGlobalReader.map_runtime(m, address, base, verify_owner=True, check_frame=check_frame)
        if address != m.pointer(bc + offset):
            raise ReadFailure('binding_invalid')
        return result

    def _rng(self, static_fields, policy, predict_count):
        layout = self.profile['runtime']['rng']
        snapshots = {}
        errors = []
        for index, role in enumerate(('imp', 'trivial')):
            slot = static_fields + int(layout['BC_STATIC_' + role.upper()], 0)
            try:
                snapshots[role] = self._rng_role(slot, role, index + 1, policy, predict_count)
            except PcReadError as error:
                errors.append(str(error))
        if not snapshots:
            raise PcReadError(errors[0])
        selected = snapshots.get('imp') or snapshots['trivial']
        return {'status': 'PC 随机数采集中' if not errors else 'PC 部分随机数通道未确认',
                'selected_id': selected['id'], 'selected': selected, 'by_role': snapshots}

    def _rng_role(self, slot, role, engine_id, policy, predict_count):
        wrapper = self.memory.pointer(slot)
        engine = engine_from_random_obj(self.memory, wrapper, role, 'pc_static', engine_id=engine_id)
        if engine is None:
            raise PcReadError('rng_layout_unverified')
        previous = self._tracker_by_role.get(role)
        tracker = previous if previous is not None and previous.engine == engine else EngineTracker(self.memory, engine)
        tracker.set_capture_policy(policy)
        if tracker.poll() is None:
            self._tracker_by_role.pop(role, None)
            raise PcReadError('rng_state_discontinuous')
        snapshot = tracker.snapshot(50, predict_count)
        if snapshot.get('collectionState') != 'current' or wrapper != self.memory.pointer(slot):
            raise PcReadError('rng_state_changed')
        self._tracker_by_role[role] = tracker
        return snapshot

    def _paused(self, bc):
        m = self.memory
        state = m.pointer(bc + self._offset('BattleControllerFields', 'PAUSE_STATE'))
        m.expect(state, 'EnableStateWithKey`1')
        keys = m.pointer(state + 0x10)
        m.expect(keys, 'ListSet`1')
        return m.list_size(m.pointer(keys + 0x10)) > 0
