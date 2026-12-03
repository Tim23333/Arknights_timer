import struct
from types import SimpleNamespace

import pytest

from backend.app.field_policy import PolicyStore
from tools.game_data import load_offsets
from tools.enemy_health import game_structs as gs
from tools.pc_domains import PcDomainReader
from tools.pc_unity import PcUnityReader
from tools.stage_global_state.memory import ReadFailure


class LayoutMemory:
    def __init__(self):
        self.ranges = {}
        self.classes = {}
        self.strings = {}

    def region(self, address, size, name=None):
        self.ranges[address] = bytearray(size)
        if name is not None:
            self.classes[address] = name

    def put(self, address, offset, fmt, *values):
        struct.pack_into(fmt, self.ranges[address], offset, *values)

    def read(self, address, size):
        for start, content in self.ranges.items():
            if start <= address and address + size <= start + len(content):
                return bytes(content[address - start:address - start + size])
        raise OSError('address not in fixture')

    def reader(self, monkeypatch):
        reader = PcDomainReader(self, load_offsets('pc_x64'))
        monkeypatch.setattr(reader.memory, 'read_klass_name', self.classes.get)
        monkeypatch.setattr(reader.memory, 'read_ustring', lambda address: self.strings.get(address, ''))
        return reader


def test_pc_entities_read_fixed_point_and_keep_duplicate_enemy_instances_distinct(monkeypatch):
    mem = LayoutMemory()
    battle, manager, container, array = 0x10000, 0x11000, 0x12000, 0x13000
    mem.region(battle, 0x300, 'BattleController')
    mem.region(manager, 0x40, 'UnitManager')
    mem.region(container, 0x30, 'UnorderedArray`1')
    mem.region(array, 0x30, 'Unit[]')
    mem.put(battle, 0x2c0, '<Q', manager)
    mem.put(manager, 0x20, '<Q', container)
    mem.put(container, 0x10, '<Q8xi', array, 2)
    mem.put(array, 0x18, '<QQQ', 2, 0x14000, 0x15000)
    mem.strings[0x18000] = 'enemy_1507_mephi'
    for address, hp in ((0x14000, 28000), (0x15000, 24000)):
        mem.region(address, 0x500, 'Enemy')
        mem.put(address, 0x40, '<q', hp * 2**32)
        mem.put(address, 0x148, '<Q', 0x18000)
        mem.put(address, 0x450, '<ff', 2.5, 3.5)
    reader = mem.reader(monkeypatch)
    rows = reader._units(battle, 'enemy', PolicyStore().snapshot())
    assert [row['hp'] for row, _ in rows] == [28000, 24000]
    assert len({row['id'] for row, _ in rows}) == 2
    assert all(row['position'] == {'x': 2.5, 'y': 3.5} for row, _ in rows)
    assert all('skill' not in fields for _, fields in rows)


def test_pc_native_map_uses_shared_bottom_left_projection(monkeypatch):
    mem = LayoutMemory()
    level, data, map_array, bounds, tiles = 0x10000, 0x11000, 0x12000, 0x13000, 0x14000
    mem.region(level, 0x48, 'LevelData')
    mem.region(data, 0x30, 'MapData')
    mem.region(map_array, 0x24, 'Int16[,]')
    mem.region(bounds, 0x20)
    mem.region(tiles, 0x30, 'TileData[]')
    mem.put(level, 0x38, '<Q', data)
    mem.put(data, 0x10, '<QQ', map_array, tiles)
    mem.put(map_array, 0x10, '<QQhh', bounds, 2, 0, 1)
    mem.put(bounds, 0, '<Qi4xQi4x', 2, 0, 1, 0)
    mem.put(tiles, 0x18, '<QQQ', 2, 0x15000, 0x16000)
    for address, text_id, name in ((0x15000, 0x17000, 'top'), (0x16000, 0x18000, 'bottom')):
        mem.region(address, 0x38, 'TileData')
        mem.put(address, 0x10, '<Qiiiii', text_id, 0, 1, 3, 0, 0)
        mem.strings[text_id] = name
    result = mem.reader(monkeypatch)._map(level)
    assert (result['rows'], result['cols']) == (2, 1)
    assert [row[0]['tileKey'] for row in result['tiles']] == ['bottom', 'top']


def test_pc_damage_reads_typed_lists_instead_of_inventing_empty_totals(monkeypatch):
    mem = LayoutMemory()
    stats, damage_list, damage_array = 0x10000, 0x11000, 0x12000
    mem.region(stats, 0x48, 'CharAdvancedStats')
    mem.region(damage_list, 0x20, 'List`1')
    mem.region(damage_array, 0x40, 'Single[]')
    mem.put(stats, 0x10, '<ff', -40, -120)
    mem.put(stats, 0x38, '<Q', damage_list)
    mem.put(damage_list, 0x10, '<Qi', damage_array, 6)
    mem.put(damage_array, 0x18, '<Q6f', 6, 0, 100, 200, 300, 12, 400)
    reader = mem.reader(monkeypatch)
    policy = PolicyStore().snapshot()
    data, accepted = {}, set()
    reader._damage_fields(stats, policy, data, accepted)
    assert data['damageRange'] == {'min': 40, 'max': 120}
    assert data['damageTotal'] == 1000 and data['healingTotal'] == 12
    assert data['damageByType']['element'] == 400
    assert 'element_break_count' not in accepted

    mem.put(damage_list, 0x18, '<i', 5)
    data, accepted = {}, set()
    reader._damage_fields(stats, policy, data, accepted)
    assert 'damage_total' not in accepted and 'healing_total' not in accepted


def test_pc_enemy_disappearance_freezes_last_accepted_frame_without_inventing_death(monkeypatch):
    reader = LayoutMemory().reader(monkeypatch)
    policy = PolicyStore().snapshot()
    last_live = ({'id': 'pc-enemy-1', 'enemyId': 'enemy_1507_mephi', 'hp': 40,
                  'alive': True, 'lifecycle': 'active', 'finishReason': 0},
                 {'eid', 'hp', 'life_status', 'finish_reason'})
    reader.accept_frame(SimpleNamespace(frame=100), {'enemies': {'value': [last_live]}}, policy)
    reader.accept_frame(SimpleNamespace(frame=101), {'enemies': {'value': None}}, policy)
    recovered = {'enemies': {'value': []}}
    reader.accept_frame(SimpleNamespace(frame=102), recovered, policy)
    values, usable, last_source = recovered['enemies']['departures'][0]
    assert last_source == 100 and values['hp'] == 40 and values['endFrame'] == 102
    assert values['lifecycle'] == 'departed' and values['endReason'] == 'departed'
    assert 'finishReason' not in values and 'finish_reason' not in usable


def test_pc_precise_position_follows_native_transform_and_checks_its_game_object(monkeypatch):
    mem = LayoutMemory()
    enemy, component, game_object, pairs = 0x10000, 0x11000, 0x12000, 0x13000
    handle, wrapper, transform, hierarchy, array = 0x14000, 0x15000, 0x16000, 0x17000, 0x18000
    player = 0x80000000
    for address in (enemy, component, game_object, pairs, handle, wrapper, transform, hierarchy, array):
        mem.region(address, 0x80)
    mem.put(enemy, 0x10, '<Q', component)
    mem.put(component, 0x30, '<Q', game_object)
    mem.put(game_object, 0, '<Q', player + 0x17B4290)
    mem.put(game_object, 0x30, '<Q', pairs)
    mem.put(pairs, 8, '<Q', handle)
    mem.put(handle, 0x20, '<I4xQ', 2, wrapper)
    mem.put(wrapper, 0x10, '<Q', transform)
    mem.put(transform, 0, '<Q', player + 0x17DBCD0)
    mem.put(transform, 0x30, '<QQi', game_object, hierarchy, 1)
    mem.put(hierarchy, 0x18, '<Q', array)
    mem.put(array, 0x30, '<ff', 2.125, 4.75)
    memory = mem.reader(monkeypatch)._typed_memory
    unity = PcUnityReader(0, player)
    assert unity.precise_position(memory, enemy) == {'x': 2.125, 'y': 4.75}
    mem.put(transform, 0x30, '<Q', component)
    with pytest.raises(ReadFailure, match='binding_invalid'):
        unity.precise_position(memory, enemy)


def test_pc_spawn_plan_separates_elapsed_runtime_entries_and_future_conditions(monkeypatch):
    mem = LayoutMemory()
    scheduler, queue, array, action, text = (0x10000, 0x11000, 0x12000, 0x13000, 0x14000)
    mem.region(scheduler, 0x130, 'Scheduler')
    mem.region(queue, 0x20, 'List`1')
    mem.region(array, 0x40)
    mem.region(action, 0x78, 'ActionData')
    mem.put(scheduler, 0x98, '<q', 42 * 2**32)
    mem.put(scheduler, 0xB8, '<Q', queue)
    mem.put(queue, 0x10, '<Qii', array, 2, 1)
    mem.put(array, 0x18, '<Q', 2)
    mem.put(array, 0x20, '<Qf4xQf4x', action, 1.0, action, 5.0)
    mem.put(action, 0x18, '<Q', text)
    mem.put(action, 0x30, '<i', 4)
    mem.strings[text] = 'enemy_1507_mephi'
    plan = mem.reader(monkeypatch)._spawn_plan
    clock = SimpleNamespace(game_time=44.0)
    waves = {'nextWave': {'next': {'index': 2}}, 'nextWaveEnemies': [
        {'enemyId': 'enemy_1045_hammer', 'count': 1, 'fragmentIndex': 0,
         'actionIndex': 0, 'selection': 'conditional', 'routeIndex': 1}]}
    policy = PolicyStore().snapshot()
    rows, ids = plan.read(scheduler, clock, waves, policy)
    assert [(row['spawnEta'], row['spawnKind']) for row, _ in rows] == [(3.0, 'timed'), (None, 'conditional')]
    plan.accept(ids)
    clock.game_time = 45.0
    newer, _ = plan.read(scheduler, clock, waves, policy)
    assert newer[0][0]['id'] == rows[0][0]['id'] and newer[0][0]['spawnEta'] == 2.0


def test_pc_action_countdown_reuses_phase_logic_without_guessing_frame_duration(monkeypatch):
    from tools.pc_actions import PcActions

    mem = LayoutMemory()
    unit, machine, state = 0x10000, 0x11000, 0x12000
    mem.region(unit, 0x600, 'Character')
    mem.region(machine, 0x60, 'StateMachine')
    mem.region(state, 0x28, 'BornState')
    mem.put(machine, 0x48, '<i4xQ', gs.CharacterState.BORN, state)
    mem.put(state, 0x18, '<q', 2**31)
    reader = mem.reader(monkeypatch)
    policy = PolicyStore().snapshot()
    actions = PcActions(reader.memory, reader._fields)
    values = {'action': {'state_id': gs.CharacterState.BORN}}
    clock = SimpleNamespace(frame=20, game_time=1.)
    row, fields = actions.read(unit, 'character', machine, values, policy, clock, None)
    assert row['phase'] == 'state_countdown' and row['remaining'] == .5
    assert 'remaining_frames' not in row and fields == {'action_phase', 'remaining_time'}
    row, fields = actions.read(unit, 'character', machine, values, policy, clock, 1 / 30)
    assert row['remaining_frames'] == 15


def test_pc_damage_tracking_accumulates_only_coherent_observations(monkeypatch):
    from tools.character_status import character_reader

    now = [100.0]
    monkeypatch.setattr(character_reader.time, 'monotonic', lambda: now[0])
    policy = PolicyStore().commit({'character.unattributed_damage': {'collect': True}})
    reader = LayoutMemory().reader(monkeypatch)

    def sample(hp, valid=True):
        enemy = ({'id': 'pc-enemy-1', 'hp': hp, 'maxHp': 100, 'alive': True}, {'hp'} if valid else set())
        row = {'characterId': 'char_401_elysm'}
        domains = {'enemies': {'value': [enemy]}, 'characters': {'value': [(row, set())]}}
        reader._pending_damage = -20., {'char_401_elysm': 20.}
        reader._accept_damage(domains, policy)
        return row, domains

    assert sample(80)[0]['unattributedDamage'] == 0
    now[0] = 100.1
    assert 'character_damage_summary' not in sample(30, valid=False)[1]
    now[0] = 100.2
    assert sample(70)[0]['unattributedDamage'] == 0
    now[0] = 101.2
    row, domains = sample(70)
    assert row['unattributedDamage'] == 10 and row['globalDamageSummary'] == 30
    assert domains['character_damage_summary']['value'][0]['unattributedDamage'] == 10


def test_pc_terminal_unit_observes_end_frame_and_death_without_overwriting_historical_hp(monkeypatch):
    reader = LayoutMemory().reader(monkeypatch)
    policy = PolicyStore().snapshot()
    key = {'id': 'pc-enemy-2', 'enemyId': 'enemy_1045_hammer'}
    reader.accept_frame(SimpleNamespace(frame=10), {'enemies': {'value': [(
        {**key, 'alive': True, 'hp': 50}, {'eid', 'life_status', 'hp'})]}}, policy)
    current = {'enemies': {'value': [({**key, 'alive': False, 'hp': 0, 'finishReason': 2,
        'action': {'state_id': gs.EnemyState.DEAD}}, {'eid', 'life_status', 'hp', 'finish_reason'})]}}
    reader.accept_frame(SimpleNamespace(frame=11), current, policy)
    values, evidence, previous_frame = current['enemies']['departures'][0]
    assert previous_frame == 10 and values['hp'] == 50
    assert values['endFrame'] == 11 and values['endReason'] == 'death'
    assert values['finishReason'] == 2 and {'end_frame', 'end_reason', 'finish_reason'} <= evidence


def test_pc_global_buff_details_validate_target_dictionary_and_skip_free_entries(monkeypatch):
    mem = LayoutMemory()
    battle, listing, array, buff, targets, entries, selected = (index * 0x1000 for index in range(16, 23))
    mem.region(battle, 0x80, 'BattleController')
    mem.region(listing, 0x20, 'List`1')
    mem.region(array, 0x28)
    mem.region(buff, 0x170, 'GlobalBuff')
    mem.region(targets, 0x38, 'Dictionary`2')
    mem.region(entries, 0x60)
    mem.put(battle, 0x68, '<Q', listing)
    mem.put(listing, 0x10, '<Qii', array, 1, 4)
    mem.put(array, 0x18, '<QQ', 1, buff)
    mem.put(buff, 0x158, '<Q', targets)
    mem.put(buff, 0x168, '<I', 19)
    mem.put(targets, 0x18, '<Qiiii', entries, 2, 1, 1, 4)
    mem.put(entries, 0x18, '<Q', 2)
    mem.put(entries, 0x20, '<i4xQ16xi4xQ16x', 1, selected, -1, selected + 8)
    reader = mem.reader(monkeypatch)._detail_reader
    rows = reader.read(battle, selected, 'enemy_1507_mephi', 'enemy', {'globalBuffs'}, None)['globalBuffs']
    assert rows[0]['target_count'] == 1 and rows[0]['applies_to_selected'] is True
    mem.put(targets, 0x28, '<i', 0)
    assert 'globalBuffs' not in reader.read(battle, selected, 'enemy_1507_mephi', 'enemy', {'globalBuffs'}, None)
