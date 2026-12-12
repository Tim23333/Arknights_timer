"""Selected unit details from the matching PC 2.8.01 managed layout."""

import math
import struct

from core.emulator.enemy_health.enemy_reader import summarize_custom_shields
from core.emulator.stage_global_state.blackboard import read_boards
from core.emulator.stage_global_state.memory import ReadFailure


class PcDetails:
    def __init__(self, memory, typed, fields, layout):
        self.memory = memory
        self.typed = typed
        self.fields = fields
        self.layout = layout

    def read(self, battle, entity, unit_id, domain, demand, buffs):
        readers = {'talents': lambda: {'talents': self._talents(entity)},
                   'dynamicAbilities': lambda: {'dynamicAbilities': self._abilities(entity)},
                   'attackRange': lambda: {'attackRange': self._attack_range(entity)},
                   'globalBuffs': lambda: {'globalBuffs': self._global_buffs(battle, entity)}}
        if domain == 'character':
            readers['equipment'] = lambda: self._equipment(entity)
        result = {}
        for key in demand & readers.keys():
            try:
                result.update(readers[key]())
            except (ValueError, OSError, ReadFailure):
                continue
        if domain == 'enemy' and 'specialShield' in demand and buffs is not None:
            value, mask, sources = summarize_custom_shields(buffs, unit_id)
            result.update(specialShield=value, specialShieldMask=mask, specialShieldSources=sources)
        return result

    def _board(self, pointer):
        return read_boards(self.typed, (pointer,), runtime=True)[pointer] or []

    def _talents(self, entity):
        m = self.memory
        array = m.pointer(entity + 0x280)  # Unit.talents
        rows = {}
        for talent in m.reference_array(array, 'BasicTalent[]', 128):
            m.expect_derived(talent, 'BasicTalent')
            owner, ability, mode, data = m.unpack(talent + 0x30, '<4Q')
            if owner != entity:
                raise ReadFailure('binding_invalid')
            m.expect(data, 'TalentData')
            rank, prefab, name, description, range_id, board, token, hidden = m.unpack(data + 0x18, '<i4x6QB')
            if hidden not in (0, 1):
                raise ReadFailure('binding_invalid')
            if ability:
                m.expect_derived(ability, 'Ability')
            if mode:
                m.expect_derived(mode, 'UnitMode')
            ability_class = m.read_klass_name(ability) if ability else None
            mode_class = m.read_klass_name(mode) if mode else None
            key = (data, ability_class)
            if key not in rows:
                rows[key] = {'class': m.read_klass_name(talent), 'ability_class': ability_class,
                    'required_potential': rank, 'prefab_key': m.read_ustring(prefab), 'name': m.read_ustring(name),
                    'description': m.read_ustring(description), 'range_id': m.read_ustring(range_id),
                    'token_key': m.read_ustring(token), 'hidden': bool(hidden), 'blackboard': self._board(board),
                    'mode_count': 0, 'parent_modes': []}
            rows[key]['mode_count'] += 1
            if mode_class and mode_class not in rows[key]['parent_modes']:
                rows[key]['parent_modes'].append(mode_class)
        if array != m.pointer(entity + 0x280):
            raise ReadFailure('binding_invalid')
        return list(rows.values())

    def _abilities(self, entity):
        m = self.memory
        table = m.pointer(entity + 0x288)  # Unit.m_rootDynamicAbilities, List<KeyValuePair<Ability, Blackboard>>
        result = []
        for ability, board in m.list_records(table, '<QQ', 256):
            m.expect_derived(ability, 'Ability')
            if self.fields('AbilityFields', ability, OWNER='u64')['OWNER'] != entity:
                raise ReadFailure('binding_invalid')
            result.append({'class': m.read_klass_name(ability), 'blackboard': self._board(board)})
        if table != m.pointer(entity + 0x288):
            raise ReadFailure('binding_invalid')
        return result

    def _equipment(self, entity):
        m = self.memory
        data = self.fields('CharacterFields', entity, DATA='u64')['DATA']
        m.expect(data, 'BattleCharacterData')
        table = m.pointer(data + 0x138)
        settings = []
        for (setting,) in m.list_records(table, '<Q', 128):
            m.expect_derived(setting, 'BattleUniEquipSetting')
            effects = m.reference_array(m.pointer(setting + 0x18), 'String[]', 256)
            settings.append({'class': m.read_klass_name(setting), 'effects': [m.read_ustring(p) for p in effects]})
        slot = self.fields('CharacterFields', entity, DECK_BUFF_BLACKBOARD='u64')['DECK_BUFF_BLACKBOARD']
        if slot and m.read_klass_name(slot) == 'Blackboard[]':
            boards = m.reference_array(slot, 'Blackboard[]', 128)
        else:
            boards = tuple(p for (p,) in m.list_records(slot, '<Q', 128))
        return {'equipment': settings, 'deckBuffBlackboard': [row for pointer in boards for row in self._board(pointer)]}

    def _attack_range(self, entity):
        m = self.memory
        dirty, tiles = m.unpack(entity + 0x2BA, '<B5xQ')
        if dirty or not tiles:
            raise ReadFailure('range_not_current')
        cells = []
        for (tile,) in m.list_records(tiles, '<Q', 4096):
            m.expect_derived(tile, 'Tile')
            graphic = m.pointer(tile + 0x30)
            m.expect_derived(graphic, 'TileGraphic')
            row, col = m.unpack(graphic + 0x20, '<ii')
            if not 0 <= row < 128 or not 0 <= col < 128:
                raise ReadFailure('binding_invalid')
            cells.append({'row': row, 'col': col, 'x': col, 'y': row})
        if m.unpack(entity + 0x2BA, '<B5xQ') != (dirty, tiles):
            raise ReadFailure('range_not_current')
        return cells

    def _global_buffs(self, battle, entity):
        m = self.memory
        source = self.fields('BattleControllerFields', battle, M_GLOBAL_BUFFS='u64')['M_GLOBAL_BUFFS']
        objects = tuple(p for (p,) in m.list_records(source, '<Q', 256))
        for raw in m.batch_read([(p, 8) for p in objects]):
            if raw is None:
                raise ReadFailure('binding_invalid')
            m.expect_derived_class(struct.unpack('<Q', raw)[0], 'GlobalBuff')
        records = self.layout('GlobalBuffFields', dict(KEY='u64', BUFFS='u64', SOURCE_TYPE='i32',
            TARGET_MAP='u64', BLACKBOARD='u64', INSTANCE_UID='u32')).read_many(m, objects)
        m.read_ustrings(data['KEY'] for data in records)
        boards = read_boards(self.typed, (data['BLACKBOARD'] for data in records), runtime=True)
        definition_layout = self.layout('BuffDataFields', dict(BUFF_KEY='u64', TEMPLATE_KEY='u64',
            DURATION_KEY='u64', LIFE_TIME_TYPE='u8', LIFE_TIME='f32', PRIORITY='i32'))
        result = []
        for data in records:
            targets = self._buff_targets(data['TARGET_MAP'])
            addresses = m.reference_array(data['BUFFS'], 'BuffData[]', 128)
            m.expect_many(addresses, 'BuffData')
            rows = definition_layout.read_many(m, addresses)
            string_fields = ('BUFF_KEY', 'TEMPLATE_KEY', 'DURATION_KEY')
            m.read_ustrings(fields[key] for fields in rows for key in string_fields)
            definitions = []
            for fields in rows:
                if not math.isfinite(fields['LIFE_TIME']):
                    raise ReadFailure('binding_invalid')
                definitions.append({**{key.lower(): m.read_ustring(fields[key]) for key in string_fields},
                    'life_time_type': fields['LIFE_TIME_TYPE'], 'life_time': fields['LIFE_TIME'],
                    'priority': fields['PRIORITY']})
            side = data['SOURCE_TYPE']
            result.append({'key': m.read_ustring(data['KEY']), 'instance_uid': data['INSTANCE_UID'],
                'source_type': side, 'source_name': {0: '友方', 1: '敌方', 2: '中立', 3: '全部'}.get(side, str(side)),
                'target_count': len(targets), 'applies_to_selected': entity in targets,
                'blackboard': boards[data['BLACKBOARD']] or [], 'buff_defs': definitions})
        if source != self.fields('BattleControllerFields', battle, M_GLOBAL_BUFFS='u64')['M_GLOBAL_BUFFS']:
            raise ReadFailure('binding_invalid')
        return result

    def _buff_targets(self, table):
        if not table:
            return set()
        m = self.memory
        m.expect(table, 'Dictionary`2')
        head = m.unpack(table + 0x18, '<Qiiii')
        array, count, _, free, _ = head
        capacity = m.unpack(array + 0x18, '<Q')[0] if array else 0
        if not 0 <= free <= count <= min(capacity, 2048):
            raise ReadFailure('binding_invalid')
        raw = m.unpack(array + 0x20, f'<{count * 32}s')[0] if count else b''
        targets = {target for hash_code, target in struct.iter_unpack('<i4xQ16x', raw)
                   if hash_code >= 0 and m.is_ptr(target)}
        if len(targets) != count - free or head != m.unpack(table + 0x18, '<Qiiii'):
            raise ReadFailure('binding_invalid')
        return targets
