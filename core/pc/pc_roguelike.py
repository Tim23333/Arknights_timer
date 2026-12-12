"""Read the active exploration from the version-matched PC client."""

from collections import Counter
from collections.abc import Callable
from hashlib import blake2s
import re
from secrets import token_bytes
from struct import iter_unpack
from time import perf_counter
from typing import TypeVar

from .pc_domains import PcMemoryView, PcReadError, pc_read_code, pc_read_reason
from .pc_roguelike_nodes import current_map_node, describe_current_node, selected_map_node, zone_fields
from .pc_roguelike_resources import project_theme_resources
from tools.roguelike_catalog import roguelike_catalog


# The PlayerData type slot is referenced by PlayerData's data getter in the
# matching GameAssembly. Singleton<PlayerData> owns the read-only instance slot.
# UIPageController.get_isTransiting and RoguelikeLocalCache.LoadSquad reference
# their own class slots. _CurGameID compares the decimal Game.start value.
# The final slot is the U8SDKInterface class used by get_Instance and get_uid.
PC_ROGUELIKE_RVAS = {
    '814b3bc4344cc46df5d1e0b5817acb41510f46d22e611c509688e9829e660c81': (
        0x8CDC360, 0x8CC0FA8, 0x8CA9638, 0x8C7A908,
    ),
}
TICKET_TYPES = frozenset(('RECRUIT_TICKET', 'UPGRADE_TICKET', 'CUSTOM_TICKET'))
TOPIC_ID = re.compile(r'rogue_[1-9][0-9]*')
CHARACTER_ID = re.compile(r'char_[0-9]+_[a-zA-Z0-9_]+')
ACCOUNT_ID = re.compile(r'[a-zA-Z0-9_-]{1,64}')
SCENE_EVENT = 13
SETTLEMENT_EVENT = 15
BATTLE_EVENT = 11
INITIALIZING = 1
PENDING = 2
WAIT_MOVE = 3
# CurrentData.Game: uid, theme, modeGrade (+0x24), start.
_GAME_HEADER = '<QQ4xi32xq'
# Module slot/class, inventory slot, entry class, and its item ID field.
_SPECIAL_BAGS = {
    'TOTEM': (0x20, 'Totem', 0x10, 'InventoryTotem', 0x10),
    'FRAGMENT': (0x38, 'Fragment', 0x20, 'InventoryFragment', 0x10),
    'COPPER': (0x50, 'Copper', 0x10, 'InventoryCopper', 0x10),
    'SCRAP': (0x70, 'GridZoneScrapInfo', 0x18, 'ScrapInventoryInfo', 0x18),
}


class PcRoguelikeReader:
    def __init__(self, memory: object, player_data_slot: int, ui_page_slot: int,
                 squad_cache_slot: int = 0, account_slot: int = 0, *, settings_key: bytes | None = None) -> None:
        self._memory = memory
        self._slot = player_data_slot
        self._ui_page_slot = ui_page_slot
        self._squad_cache_slot = squad_cache_slot
        self._account_slot = account_slot
        self._run_key = token_bytes(16)
        self._settings_key = settings_key
        self._tickets = _ObservedTickets()
        self._confirmed_seed: tuple[str, str] | None = None
        self._settled_run: tuple[str, str] | None = None
        self._ambiguous_run: str | None = None

    def with_memory(self, memory: object, *, settings_key: bytes | None = None) -> 'PcRoguelikeReader':
        return PcRoguelikeReader(memory, self._slot, self._ui_page_slot, self._squad_cache_slot, self._account_slot,
                                 settings_key=settings_key)

    def interrupt(self):
        self._tickets.interrupt()

    def read(self, *, deadline: float | None = None) -> tuple[dict, str]:
        try:
            first = self._sample()
            if first != self._sample():
                self._tickets.interrupt()
                return {}, 'frame_inconsistent'
            if deadline is not None and perf_counter() >= deadline:
                self._tickets.interrupt()
                return {}, 'read_failed'
            if first:
                first.pop('_runObject', None)
                if not self._confirm_seed(first):
                    self._tickets.interrupt()
                    return {}, 'frame_inconsistent'
                self._observe_run_boundary(first)
                if self._tickets.run_id != first['runId']:
                    self._tickets = _ObservedTickets(first['runId'])
                self._tickets.apply(first)
                return first, ''
            self._tickets.interrupt()
            return {}, 'scene_unbound'
        except (OSError, ValueError, KeyError) as error:
            self._tickets.interrupt()
            return {}, pc_read_reason(error)

    def _confirm_seed(self, snapshot: dict) -> bool:
        run_id = snapshot['runId']
        if self._confirmed_seed and self._confirmed_seed[0] != run_id:
            self._confirmed_seed = None
        seed = snapshot.get('seed')
        if seed:
            if self._confirmed_seed and self._confirmed_seed[1] != seed:
                return False
            self._confirmed_seed = (run_id, seed)
        if self._confirmed_seed:
            snapshot['seed'] = self._confirmed_seed[1]
        return True

    def _observe_run_boundary(self, snapshot: dict) -> None:
        state = snapshot.pop('_playerState', None)
        settled = snapshot.pop('_settled', False)
        storage_id = snapshot.get('settingsRunId')
        if not storage_id:
            return
        run = (storage_id, snapshot['runId'])
        # Object replacement alone can happen during sync. Require a matching
        # settlement and an observed initialization of a different run.
        if (state == INITIALIZING and self._settled_run and self._settled_run[0] == storage_id
                and run != self._settled_run):
            self._ambiguous_run = storage_id
        if settled:
            self._settled_run = run
        if self._ambiguous_run == storage_id:
            snapshot['settingsRunAmbiguous'] = True

    def _run_identity(self, account: str, topic: str, start: int, uid: str, run: int, game: int) -> dict:
        # The object pair separates live observations when Game.uid is absent.
        binding = ('uid', uid) if uid else ('instance', run, game)
        live_key = repr((account, topic, start, binding)).encode()
        result = {'runId': blake2s(live_key, key=self._run_key, digest_size=16).hexdigest(),
                  'runNumber': str(start)}
        if not self._settings_key or not account:
            return result
        scope = repr((account, topic, start)).encode()
        result['settingsRunId'] = blake2s(b'roguelike-run\0' + scope, key=self._settings_key,
                                         digest_size=16).hexdigest()
        if uid:
            verifier = scope + b'\0' + uid.encode()
            result['settingsRunUid'] = blake2s(b'roguelike-run-uid\0' + verifier, key=self._settings_key,
                                              digest_size=16).hexdigest()
        return result

    def _active_run(self, memory: PcMemoryView) -> int:
        player_data = _singleton(memory, self._slot, 'PlayerData', 'Singleton`1')
        if not player_data:
            return 0
        model = memory.pointer(player_data + 0x20)
        if not model:
            return 0
        memory.expect(model, 'PlayerDataModel')
        roguelike = memory.pointer(model + 0x128)
        if not roguelike:
            return 0
        memory.expect(roguelike, 'PlayerRoguelikeV2')
        return memory.pointer(roguelike + 0x10)

    def battle_conditions(self, memory: PcMemoryView, topic: str) -> dict:
        run = self._active_run(memory)
        if not run:
            return {}
        memory.expect(run, 'CurrentData')
        player, dungeon, _, game = memory.unpack(run + 0x10, '<4Q')
        memory.expect(game, 'Game')
        _, theme, difficulty, start = memory.unpack(game + 0x10, _GAME_HEADER)
        if memory.read_ustring(theme) != topic or start <= 0:
            return {}
        result = {'difficulty': difficulty}
        if player and dungeon:
            memory.expect(player, 'PlayerStatus')
            cursor = memory.pointer(player + 0x20)
            catalog = roguelike_catalog(topic)
            if cursor and catalog:
                position = _position(memory, cursor, dungeon, catalog)
                if 'floor' in position:
                    result['floor'] = position['floor']
        if run != self._active_run(memory):
            raise PcReadError('inconsistent_capture')
        return result

    def _sample(self) -> dict:
        # Use a fresh view so neither object names nor recycled string addresses
        # are considered evidence from earlier exploration samples.
        memory = PcMemoryView(self._memory)
        run = self._active_run(memory)
        if not run:
            return {}
        memory.expect(run, 'CurrentData')
        player, dungeon, inventory, game, troop = memory.unpack(run + 0x10, '<5Q')
        if not player or not game:
            return {}
        memory.expect(player, 'PlayerStatus')
        state, properties, cursor, pending = memory.unpack(player + 0x10, '<i4x3Q')
        if state == 0:
            return {}
        if state not in (INITIALIZING, PENDING, WAIT_MOVE):
            raise PcReadError('invalid_exploration_state')
        memory.expect(game, 'Game')
        uid, theme, difficulty, start = memory.unpack(game + 0x10, _GAME_HEADER)
        topic = memory.read_ustring(theme)
        identity = memory.read_ustring(uid)
        if not TOPIC_ID.fullmatch(topic) or start <= 0:
            raise PcReadError('invalid_exploration_identity')
        catalog = roguelike_catalog(topic)
        if catalog is None:
            raise PcReadError('unknown_exploration_topic')
        unavailable = {}
        account = ''
        if self._account_slot:
            try:
                account = _account_uid(memory, self._account_slot)
            except (PcReadError, OSError, UnicodeError) as error:
                unavailable['runIdentity'] = pc_read_code(error)
        result = {'topicId': topic, 'difficulty': difficulty, '_runObject': run, '_playerState': state,
                  **self._run_identity(account, topic, start, identity, run, game)}
        if properties:
            result.update(_section('resources', unavailable, lambda: {'resources': _resources(memory, properties)}))
            result.update(_section('formationCapacity', unavailable, lambda: _formation_capacity(memory, properties)))
        if cursor and dungeon:
            result.update(_section('position', unavailable, lambda: _position(memory, cursor, dungeon, catalog)))
        if inventory:
            result.update(_section('inventory', unavailable, lambda: _inventory(memory, inventory, catalog['items'])))
        if special_type := catalog.get('specialItemType'):
            result.update(_section('specialItems', unavailable,
                                   lambda: _special_items(memory, run, special_type, catalog['items'])))
        if troop:
            result.update(_section('operators', unavailable, lambda: {'operators': _operators(memory, troop)}))
        if 'operators' in result and self._squad_cache_slot:
            result.update(_section('formation', unavailable,
                lambda: _formation(memory, self._squad_cache_slot, start, result['operators'])))
        pending_battle = False
        if state == PENDING and pending:
            events = _section('event', unavailable, lambda: _first_event(memory, pending), None)
            if events:
                pending_battle = _section('pendingBattle', unavailable, lambda: _is_pending_battle(memory, events), False)
                result.update(_section('event', unavailable,
                                       lambda: _event(memory, events, catalog, topic, start, unavailable)))
        component = _section('selectedNode', unavailable, lambda: _map_component(memory, self._ui_page_slot, topic), 0)
        zone_index = result.pop('_zoneIndex', None)
        zone_id = result.pop('_zoneId', None)
        zone_type = result.pop('_zoneType', None)
        result.update(project_theme_resources(memory, run, topic, result, catalog['items'], zone_type, zone_index,
                                              _dictionary, _section, unavailable))
        if component:
            position = result.get('currentNode', {})
            zone, node = _section('currentNode', unavailable,
                                  lambda: current_map_node(memory, component, topic, position, zone_index, zone_id), (0, 0))
            if node:
                position.update(_section('currentNode', unavailable,
                                         lambda: describe_current_node(memory, node, topic, catalog)))
            result.update(_section('selectedNode', unavailable, lambda: selected_map_node(
                memory, component, topic, catalog, zone, node, run, dungeon, choosing_node=state == WAIT_MOVE,
                pending_battle=pending_battle)))
        if unavailable:
            result['unavailableSections'] = list(unavailable)
            result['sectionIssues'] = unavailable
        return result


_SectionValue = TypeVar('_SectionValue')
_EMPTY_SECTION = object()


def _section(name: str, unavailable: dict[str, str], read: Callable[[], _SectionValue],
             default: _SectionValue | object = _EMPTY_SECTION) -> _SectionValue | dict:
    try:
        return read()
    except (PcReadError, OSError, UnicodeError) as error:
        unavailable[name] = pc_read_code(error)
        return {} if default is _EMPTY_SECTION else default


def _singleton(memory: PcMemoryView, slot: int, name: str, parent_name: str) -> int:
    klass = memory.pointer(slot)
    if not memory.is_ptr(klass):
        return 0
    if memory.klass_name(klass) != name:
        raise PcReadError('object_identity_mismatch')
    parent = memory.pointer(klass + 0x58)
    if memory.klass_name(parent) != parent_name:
        raise PcReadError('object_identity_mismatch')
    statics = memory.pointer(parent + 0xB8)
    instance = memory.pointer(statics) if statics else 0
    if instance and memory.pointer(instance) != klass:
        raise PcReadError('object_identity_mismatch')
    return instance


def _account_uid(memory: PcMemoryView, slot: int) -> str:
    klass = memory.pointer(slot)
    if not memory.is_ptr(klass):
        return ''
    if memory.klass_name(klass) != 'U8SDKInterface':
        raise PcReadError('object_identity_mismatch')
    statics = memory.pointer(klass + 0xB8)
    instance = memory.pointer(statics) if statics else 0
    if not instance:
        return ''
    memory.expect_derived(instance, 'U8SDKInterface')
    # Native get_uid reads the string at this offset in the verified build.
    uid = memory.read_ustring(memory.pointer(instance + 0x68))
    if uid and not ACCOUNT_ID.fullmatch(uid):
        raise PcReadError('invalid_exploration_identity')
    return uid


def _resources(memory: PcMemoryView, properties: int) -> dict:
    memory.expect(properties, 'Properties')
    life, maximum, shield, gold, hope_cost, hope_max = memory.unpack(properties + 0x1C, '<4i4x2i')
    result = {'shield': shield, 'gold': gold, 'hope': hope_max - hope_cost}
    if memory.read_ustring(memory.pointer(properties + 0x40)) != 'HIDDEN':
        result.update(life=life, lifeMax=maximum)
    return result


def _formation_capacity(memory: PcMemoryView, properties: int) -> dict:
    memory.expect(properties, 'Properties')
    capacity, = memory.unpack(properties + 0x2C, '<i')
    if not 0 <= capacity <= 64:
        raise PcReadError('invalid_formation_capacity')
    return {'formationCapacity': capacity}


def _operators(memory: PcMemoryView, troop: int) -> list[dict]:
    memory.expect(troop, 'Troop')
    chars = memory.pointer(troop + 0x10)
    if not chars:
        raise PcReadError('source_unavailable')
    rows = []
    seen = set()
    for key, address in _dictionary(memory, chars, '<i4xQQ', 24, 256):
        memory.expect(address, 'Char')
        memory.expect_derived(address, 'PlayerCharacter')
        inst_id, char, level, phase = memory.unpack(address + 0x10, '<i4xQi4xi')
        template = memory.read_ustring(memory.pointer(address + 0x48))
        skill_index, = memory.unpack(address + 0x60, '<i')
        recruit_type, = memory.unpack(address + 0x98, '<i')
        char_id = memory.read_ustring(char)
        if (inst_id <= 0 or inst_id in seen or memory.read_ustring(key) != str(inst_id)
                or not CHARACTER_ID.fullmatch(char_id) or not 1 <= level <= 100
                or not 0 <= phase <= 2 or not -1 <= skill_index <= 7 or not 0 <= recruit_type <= 9):
            raise PcReadError('invalid_exploration_operator')
        seen.add(inst_id)
        row = {'id': inst_id, 'characterId': char_id, 'level': level, 'phase': phase,
               'recruitType': recruit_type}
        if CHARACTER_ID.fullmatch(template) and template != char_id:
            row['templateId'] = template
        elif skill_index >= 0:
            row['defaultSkillIndex'] = skill_index
        rows.append(row)
    return sorted(rows, key=lambda row: row['id'])


def _formation(memory: PcMemoryView, slot: int, start: int, operators: list[dict]) -> dict:
    cache = _singleton(memory, slot, 'RoguelikeLocalCache', 'Singleton`1')
    if not cache:
        raise PcReadError('source_unavailable')
    wrapper = memory.pointer(cache + 0x10)
    memory.expect(wrapper, 'Data`1')
    data, cache_empty = memory.unpack(wrapper + 0x18, '<QB')
    if cache_empty or not data:
        raise PcReadError('source_unavailable')
    memory.expect(data, 'Data')
    current = memory.pointer(data + 0x10)
    memory.expect(current, 'DataInGame')
    game_id, squad = memory.unpack(current + 0x10, '<QQ')
    if memory.read_ustring(game_id) != str(start) or not squad:
        raise PcReadError('source_unavailable')
    known = {row['id'] for row in operators}
    used = set()
    rows = []
    for address, in memory.list_records(squad, '<Q', 64):
        memory.expect(address, 'RoguelikeSquadViewModel')
        inst_id, skill_index, skill_count = memory.unpack(address + 0x10, '<3i')
        if (inst_id not in known or inst_id in used or not 0 <= skill_count <= 8
                or not -1 <= skill_index < max(1, skill_count)):
            raise PcReadError('invalid_formation_member')
        used.add(inst_id)
        row = {'id': inst_id, 'skillCount': skill_count}
        if skill_count and skill_index >= 0:
            row['skillIndex'] = skill_index
        rows.append(row)
    return {'formation': rows}


def _dictionary(memory: PcMemoryView, address: int, fmt: str, size: int, limit: int) -> list[tuple]:
    if not address:
        return []
    memory.expect(address, 'Dictionary`2')
    header = memory.unpack(address + 0x18, '<Q4i')
    entries, count, _, free_count, _ = header
    capacity = memory.unpack(entries + 0x18, '<I')[0] if entries else 0
    if not 0 <= free_count <= count <= min(capacity, limit):
        raise PcReadError('invalid_dictionary_size')
    records = memory.read(entries + 0x20, size * count) if count else b''
    if records is None or header != memory.unpack(address + 0x18, '<Q4i'):
        raise PcReadError('dictionary_changed')
    rows = [row[1:] for row in iter_unpack(fmt, records) if row[0] >= 0]
    if len(rows) != count - free_count:
        raise PcReadError('invalid_dictionary_entries')
    return rows


def _position(memory: PcMemoryView, cursor: int, dungeon: int, catalog: dict) -> dict:
    memory.expect(cursor, 'NodePosition')
    memory.expect(dungeon, 'PlayerRoguelikeV2Dungeon')
    zone_index, position = memory.unpack(cursor + 0x10, '<i4xQ')
    zones = _dictionary(memory, memory.pointer(dungeon + 0x10), '<i4xi4xQ', 24, 128)
    zone = dict(zones).get(zone_index)
    result = {'_zoneIndex': zone_index}
    metadata = {}
    if zone:
        memory.expect(zone, 'PlayerRoguelikeV2Zone')
        zone_type, = memory.unpack(zone + 0x28, '<i')
        if zone_type in (0, 1):
            result['_zoneType'] = zone_type
        if zone_id := memory.read_ustring(memory.pointer(zone + 0x10)):
            result['_zoneId'] = zone_id
            metadata = zone_fields(catalog, zone_id)
            result.update({key: value for key, value in metadata.items() if key != 'zoneId'})
    if position:
        memory.expect(position, 'RoguelikeNodePosition')
        x, y = memory.unpack(position + 0x10, '<2i')
        result['currentNode'] = {'name': f'坐标 ({x}, {y})', 'x': x, 'y': y, **metadata}
    return result


def _map_component(memory: PcMemoryView, ui_slot: int, topic: str) -> int:
    if not ui_slot:
        return 0
    controller = _singleton(memory, ui_slot, 'UIPageController', 'SingletonMonoBehaviour`1')
    if not controller or memory.unpack(controller + 0x78, '<B')[0]:
        return 0
    stack = memory.list_records(memory.pointer(controller + 0x68), '<8xQ16x', 64)
    if not stack or not stack[-1][0]:
        return 0
    page = stack[-1][0]
    memory.expect_derived(page, 'UIPage')
    components = memory.list_records(memory.pointer(page + 0xD0), '<8xQ', 128, expected='ListDict`2')
    for component, in components:
        if memory.read_klass_name(component) != 'RoguelikeDungeonController':
            continue
        if memory.read_ustring(memory.pointer(component + 0xE0)) == topic:
            return component
    return 0


def _special_items(memory: PcMemoryView, run: int, kind: str, catalog: dict) -> dict:
    def item_id(pointer: int) -> str:
        item = memory.read_ustring(pointer)
        if catalog.get(item, {}).get('type') != kind:
            raise PcReadError('unknown_theme_item')
        return item

    if kind == 'CAPSULE':
        buff = memory.pointer(run + 0x38)
        memory.expect(buff, 'Buff')
        capsule = memory.pointer(buff + 0x18)
        if not capsule:
            return {'specialItems': []}
        memory.expect(capsule, 'Capsule')
        item = memory.pointer(capsule + 0x10)
        return {'specialItems': [{'itemId': item_id(item), 'type': kind, 'count': 1}] if item else []}

    module = memory.pointer(run + 0x40)
    memory.expect(module, 'Module')
    if kind == 'DICE_TYPE':
        dice = memory.pointer(module + 0x18)
        memory.expect(dice, 'Dice')
        item, rolls = memory.unpack(dice + 0x10, '<Qi')
        if rolls < 0:
            raise PcReadError('invalid_dice_count')
        return {'specialItems': [{'itemId': item_id(item), 'type': kind, 'count': 1, 'rolls': rolls}]}

    slot, owner_class, inventory_slot, entry_class, id_slot = _SPECIAL_BAGS[kind]
    owner = memory.pointer(module + slot)
    memory.expect(owner, owner_class)
    bag = memory.pointer(owner + inventory_slot)
    if not bag:
        raise PcReadError('source_unavailable')
    if kind == 'TOTEM':
        records = [(None, address) for address, in memory.list_records(bag, '<Q', 4096)]
    else:
        records = _dictionary(memory, bag, '<i4xQQ', 24, 4096)
    held = Counter()
    seen = set()
    scrap_values = []
    for key_ptr, address in records:
        memory.expect(address, entry_class)
        # Totems carry their instance key in the list element. Other bags index by it.
        key = memory.read_ustring(memory.pointer(address + 0x18) if key_ptr is None else key_ptr)
        if not key or key in seen:
            raise PcReadError('invalid_theme_inventory')
        seen.add(key)
        if kind in ('FRAGMENT', 'SCRAP'):
            instance_slot = 0x18 if kind == 'FRAGMENT' else 0x10
            if memory.read_ustring(memory.pointer(address + instance_slot)) != key:
                raise PcReadError('invalid_theme_inventory')
        if kind in ('TOTEM', 'FRAGMENT'):
            used, = memory.unpack(address + 0x20, '<B')
            if used not in (0, 1):
                raise PcReadError('invalid_theme_inventory')
            if used:
                continue
        if kind == 'SCRAP':
            pointer, value = memory.unpack(address + id_slot, '<Qi')
            scrap_values.append(value)
        else:
            pointer = memory.pointer(address + id_slot)
        held[item_id(pointer)] += 1
    result = {'specialItems': [{'itemId': item, 'type': kind, 'count': count} for item, count in sorted(held.items())]}
    if kind == 'SCRAP' and all(value >= 0 for value in scrap_values):
        result['scrapTotalValue'] = sum(scrap_values)
    return result


def _inventory(memory: PcMemoryView, address: int, catalog: dict) -> dict:
    memory.expect(address, 'Inventory')
    relics, recruits, stashed, trap, tools, consumables = memory.unpack(address + 0x10, '<3Q8x3Q')
    held = Counter()
    for _, row in _dictionary(memory, relics, '<i4xQQ', 24, 2048):
        memory.expect(row, 'Relic')
        item, count = memory.unpack(row + 0x18, '<Qi')
        if count > 0:
            held[memory.read_ustring(item)] += count
    for _, row in _dictionary(memory, tools, '<i4xQQ', 24, 512):
        memory.expect(row, 'ExploreTool')
        held[memory.read_ustring(memory.pointer(row + 0x10))] += 1
    if trap:
        memory.expect(trap, 'Trap')
        held[memory.read_ustring(memory.pointer(trap + 0x10))] += 1
    for item, count in _dictionary(memory, consumables, '<i4xQi4x', 24, 512):
        if count < 0:
            raise PcReadError('invalid_consumable_balance')
        if count > 0:
            held[memory.read_ustring(item)] += count
    ticket_counts = Counter()
    evidence = {}
    stashed_ids = {memory.read_ustring(item) for item, in memory.list_records(stashed, '<Q', 128)}
    for _, row in _dictionary(memory, recruits, '<i4xQQ', 24, 1024):
        memory.expect(row, 'Recruit')
        index, item, state, result = memory.unpack(row + 0x10, '<QQi12xQ')
        item_id = memory.read_ustring(item)
        record_id = memory.read_ustring(index)
        kind = catalog.get(item_id, {}).get('type')
        if not record_id or kind not in TICKET_TYPES:
            continue
        if state not in (0, 1, 2) or record_id in evidence:
            raise PcReadError('invalid_ticket_record')
        held_record = state in (0, 1) or record_id in stashed_ids
        if held_record:
            ticket_counts[item_id] += 1
        completed = (state == 2 and not held_record and memory.is_ptr(result)
                     and memory.read_klass_name(result) == 'RecruitChar')
        evidence[record_id] = item_id, kind, held_record, completed
    items = []
    for item_id, count in sorted(held.items()):
        kind = catalog.get(item_id, {}).get('type')
        if kind in TICKET_TYPES:
            ticket_counts[item_id] += count
        elif kind:
            items.append({'itemId': item_id, 'type': kind, 'count': count})
    tickets = [{'itemId': item_id, 'type': catalog[item_id]['type'], 'held': count}
               for item_id, count in sorted(ticket_counts.items())
               if catalog.get(item_id, {}).get('type') in TICKET_TYPES]
    return {'items': items, 'tickets': tickets, '_ticketRecords': evidence}


class _ObservedTickets:
    """Count observed acquisitions and verified completions within one exploration."""

    def __init__(self, run_id: str | None = None) -> None:
        self.run_id = run_id
        self._continuous = False
        self._known = {}
        self._obtained_records = set()
        self._spent_records = set()
        self._obtained = Counter()
        self._spent = Counter()
        self._types = {}

    def interrupt(self) -> None:
        self._continuous = False

    def apply(self, snapshot: dict) -> None:
        records = snapshot.pop('_ticketRecords', None)
        if records is None:
            self.interrupt()
            return
        for record_id, (item_id, kind, held, completed) in records.items():
            identity = item_id, kind
            known = self._known.get(record_id)
            if known is not None and known != identity:
                continue
            self._known[record_id] = identity
            self._types[item_id] = kind
            # A retained DONE record with a typed result proves use, even on attachment.
            if (completed or (self._continuous and known is None and held)) and record_id not in self._obtained_records:
                self._obtained[item_id] += 1
                self._obtained_records.add(record_id)
            if completed and record_id not in self._spent_records:
                self._spent[item_id] += 1
                self._spent_records.add(record_id)
        self._continuous = True
        rows = {row['itemId']: row for row in snapshot['tickets']}
        for item_id in sorted(self._obtained.keys() | self._spent.keys()):
            rows.setdefault(item_id, {'itemId': item_id, 'type': self._types[item_id], 'held': 0})
        for item_id, row in rows.items():
            if item_id in self._types:
                row.update(obtained=self._obtained[item_id], spent=self._spent[item_id])
        snapshot['tickets'] = list(rows.values())
        snapshot['ticketCoverage'] = 'observed'


def _settlement(memory: PcMemoryView, content: int, topic: str, start: int, unavailable: dict[str, str]) -> dict:
    ending = memory.pointer(content + 0x88)
    if not ending:
        return {}
    memory.expect(ending, 'EndingResult')
    brief = memory.pointer(ending + 0x10)
    if not brief:
        return {}
    memory.expect(brief, 'EndingBrief')
    theme, began, ended, address = memory.unpack(brief + 0x28, '<Q24xqq16xQ')
    if began != start or ended < began or memory.read_ustring(theme) != topic:
        return {}
    return {'_settled': True, **_section('event', unavailable, lambda: _read_settlement_seed(memory, address))}


def _read_settlement_seed(memory: PcMemoryView, address: int) -> dict:
    seed = memory.read_ustring(address)
    if not seed or len(seed) > 256 or not seed.isprintable() or seed != seed.strip():
        return {}
    return {'seed': seed}


def _first_event(memory: PcMemoryView, pending: int) -> tuple[int, int, int] | None:
    events = memory.list_records(pending, '<Q', 128)
    if not events:
        return None
    entry = events[0][0]
    memory.expect(entry, 'PlayerRoguelikePendingEvent')
    return memory.unpack(entry + 0x10, '<Qi4xQ')


def _is_pending_battle(memory: PcMemoryView, event: tuple[int, int, int]) -> bool:
    _, kind, content = event
    if kind != BATTLE_EVENT:
        return False
    memory.expect(content, 'Content')
    battle = memory.pointer(content + 0x20)
    memory.expect(battle, 'BattleContent')
    return memory.unpack(battle + 0x10, '<i')[0] == 0


def _event(memory: PcMemoryView, event: tuple[int, int, int], catalog: dict, topic: str, start: int,
           unavailable: dict[str, str]) -> dict:
    step, kind, content = event
    if kind not in (SCENE_EVENT, SETTLEMENT_EVENT):
        return {}
    memory.expect(content, 'Content')
    if kind == SETTLEMENT_EVENT:
        return _settlement(memory, content, topic, start, unavailable)
    scene = memory.pointer(content + 0x10)
    memory.expect(scene, 'SceneContent')
    scene_id = memory.read_ustring(memory.pointer(scene + 0x10))
    step_id = memory.read_ustring(step)
    if not step_id or scene_id not in catalog['scenes']:
        return {}
    choices = _dictionary(memory, memory.pointer(scene + 0x18), '<i4xQB7x', 24, 128)
    options = []
    for address, selectable in choices:
        choice = memory.read_ustring(address)
        if choice in catalog['choices']:
            if selectable not in (0, 1):
                raise PcReadError('invalid_choice_state')
            options.append({'choiceId': choice, 'locked': not selectable})
    return {'event': {'sceneId': scene_id, 'stepId': step_id, 'options': options}}
