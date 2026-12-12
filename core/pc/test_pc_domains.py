import struct
from types import SimpleNamespace

import pytest

from backend.app.field_policy import PolicyStore
from tools.game_data import load_offsets
from core.emulator.enemy_health import game_structs as gs
from core.pc.pc_actions import PcActions
from core.pc.pc_domains import PcDomainReader, PcMemoryView, PcReadError
from core.pc.pc_unity import PcUnityReader
from core.emulator.stage_global_state.memory import ReadFailure
from core.emulator.stage_global_state.reader import StageGlobalReader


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

    def klass(self, address, name, namespace, parent=0):
        self.region(address, 0x200)
        self.put(address, 0x10, '<QQ', address + 0x100, address + 0x180)
        self.put(address, 0x58, '<Q', parent)
        self.put(address, 0x100, '<128s', name.encode('ascii'))
        self.put(address, 0x180, '<128s', namespace.encode('ascii'))

    def read(self, address, size):
        for start, content in self.ranges.items():
            if start <= address and address + size <= start + len(content):
                return bytes(content[address - start:address - start + size])
        raise OSError('address not in fixture')

    def reader(self, monkeypatch):
        reader = PcDomainReader(self, load_offsets('pc_x64'))
        monkeypatch.setattr(reader.memory, 'read_klass_name', self.classes.get)
        monkeypatch.setattr(reader.memory, 'read_ustring', lambda address: self.strings.get(address, ''))
        monkeypatch.setattr(reader.memory, 'read_ustrings', lambda _addresses: None)
        return reader


def test_pc_batch_reads_merge_nearby_bytes_and_keep_exact_fallback_order():
    calls = []

    def read(address, size):
        calls.append((address, size))
        if address == 0x11000 and size > 4:
            raise OSError('unreadable combined range')
        return bytes((address + offset) & 0xFF for offset in range(size))

    view = PcMemoryView(SimpleNamespace(read=read))
    assert view.batch_read([(0x11004, 4), (0x10000, 4), (0, 4), (0x10008, 4), (0x11000, 4)]) == [
        bytes(range(4, 8)), bytes(range(4)), None, bytes(range(8, 12)), bytes(range(4))]
    assert calls == [(0x10000, 12), (0x11000, 8), (0x11000, 4), (0x11004, 4)]


def test_runtime_map_skips_blackboards_when_the_tile_payload_crossed_frames(monkeypatch):
    import core.emulator.stage_global_state.reader as stage_reader

    tile = bytearray(0xA8)
    struct.pack_into('<Q', tile, 0x18, 0x15000)
    board_reads = []
    mem = SimpleNamespace(pointer=lambda _: 0x12000, identity=lambda *args: None,
        read=lambda *_: struct.pack('<Qii', 0x13000, 1, 1), array=lambda _: [0x14000],
        read_many=lambda _: [bytes(tile)], derived_identity=lambda *args: None,
        strings=lambda keys: {key: 'tile_floor' for key in keys})

    def boards(*args, **kwargs):
        board_reads.append(True)
        return {0:None}

    monkeypatch.setattr(stage_reader, 'read_boards', boards)
    base = {'rows':1, 'cols':1, 'revision':'test'}
    expected = StageGlobalReader.map_runtime(mem, 0x11000, base, verify_owner=True)
    assert StageGlobalReader.map_runtime(mem, 0x11000, base, verify_owner=True, check_frame=lambda: None) == expected
    assert len(board_reads) == 2

    def stale():
        raise ReadFailure('frame_inconsistent')

    with pytest.raises(ReadFailure, match='frame_inconsistent'):
        StageGlobalReader.map_runtime(mem, 0x11000, base, verify_owner=True, check_frame=stale)
    assert len(board_reads) == 2


def test_pc_batched_roster_strings_validate_type_and_preserve_content():
    mem = LayoutMemory()
    string_class, first, second = 0x17000, 0x18000, 0x19000
    mem.klass(string_class, 'String', 'System')
    for address, text in ((first, 'enemy_1'), (second, '装置')):
        raw = text.encode('utf-16-le')
        mem.region(address, 0x14 + len(raw))
        mem.put(address, 0, '<Q8xi', string_class, len(raw) // 2)
        mem.put(address, 0x14, f'<{len(raw)}s', raw)
    view = PcMemoryView(mem)
    view.read_ustrings([second, first, second])
    assert view.read_ustring(first) == 'enemy_1' and view.read_ustring(second) == '装置'
    view._strings.clear()
    mem.klass(string_class, 'Other', 'System')
    view._class_names.clear()
    with pytest.raises(PcReadError, match='object_identity_mismatch'):
        view.read_ustrings([first])


@pytest.mark.parametrize('subclass', ['BObjectFollowerEnemy', 'PropLikeEnemy'])
def test_pc_enemy_roster_keeps_distinct_enemy_subclasses_and_skips_map_traps(monkeypatch, subclass):
    mem = LayoutMemory()
    battle, manager, container, array = 0x10000, 0x11000, 0x12000, 0x13000
    mem.region(battle, 0x300, 'BattleController')
    mem.region(manager, 0x40, 'UnitManager')
    mem.region(container, 0x30, 'UnorderedArray`1')
    mem.region(array, 0x38, 'Unit[]')
    mem.put(battle, 0x2c0, '<Q', manager)
    mem.put(manager, 0x20, '<Q', container)
    mem.put(container, 0x10, '<Q8xi', array, 3)
    mem.put(array, 0x18, '<QQQQ', 3, 0x14000, 0x16000, 0x15000)
    mem.strings[0x18000] = 'enemy_1507_mephi'
    enemy, follower, foreign = 0x19000, 0x1A000, 0x1B000
    mem.klass(enemy, 'Enemy', 'Torappu.Battle')
    mem.klass(follower, subclass, 'Torappu.Battle', parent=enemy)
    mem.klass(foreign, 'Enemy', 'Other')
    trap, map_trap = 0x1C000, 0x1D000
    mem.klass(trap, 'Trap', 'Torappu.Battle')
    mem.klass(map_trap, 'MapDependentTrap', 'Torappu.Battle', parent=trap)
    mem.region(0x16000, 0x1C)
    mem.put(0x16000, 0, '<Q', map_trap)
    for address, klass, hp in ((0x14000, enemy, 28000), (0x15000, follower, 24000)):
        mem.region(address, 0x500)
        mem.put(address, 0, '<Q', klass)
        mem.put(address, 0x40, '<q', hp * 2**32)
        mem.put(address, 0x148, '<Q', 0x18000)
        mem.put(address, 0x450, '<ff', 2.5, 3.5)
    reader = mem.reader(monkeypatch)
    rows = reader._units(battle, 'enemy', PolicyStore().snapshot())
    assert [row['hp'] for row, _ in rows] == [28000, 24000]
    assert len({row['id'] for row, _ in rows}) == 2
    assert all(row['position'] == {'x': 2.5, 'y': 3.5} for row, _ in rows)
    assert all('skill' not in fields for _, fields in rows)
    fast = mem.reader(monkeypatch)
    fast._enemy_id_key = reader._enemy_id_key
    assert [row['id'] for row, _ in fast._units(battle, 'enemy', PolicyStore().snapshot(), core=True)] == [
        row['id'] for row, _ in rows
    ]
    mem.put(0x15000, 0, '<Q', foreign)
    with pytest.raises(PcReadError, match='unit_kind_unverified'):
        reader._units(battle, 'enemy', PolicyStore().snapshot())


def test_pc_character_roster_accepts_token_trap_and_rally_point_with_operator(monkeypatch):
    mem = LayoutMemory()
    battle, manager, container, array = 0x10000, 0x11000, 0x12000, 0x13000
    mem.region(battle, 0x300, 'BattleController')
    mem.region(manager, 0x40, 'UnitManager')
    mem.region(container, 0x30, 'UnorderedArray`1')
    mem.region(array, 0x40, 'Unit[]')
    mem.put(battle, 0x2C0, '<Q', manager)
    mem.put(manager, 0x18, '<Q', container)
    mem.put(container, 0x10, '<Q8xi', array, 4)
    addresses = [0x14000, 0x15000, 0x16000, 0x17000]
    mem.put(array, 0x18, '<QQQQQ', len(addresses), *addresses)
    names = ['Character', 'Token', 'Trap', 'RallyPoint']
    classes = [0x19000, 0x1A000, 0x1B000, 0x1C000]
    for index, (address, klass, name) in enumerate(zip(addresses, classes, names)):
        mem.klass(klass, name, 'Torappu.Battle', parent=classes[index - 1] if index else 0)
        mem.region(address, 0x600)
        mem.put(address, 0, '<Q', klass)
        mem.put(address, 0x40, '<q', (200 + index) * 2**32)
        mem.put(address, 0x148, '<Q', 0x18000 + index)
        mem.strings[0x18000 + index] = name
    reader = mem.reader(monkeypatch)
    rows = reader._units(battle, 'character', PolicyStore().snapshot())
    assert [row['characterId'] for row, _ in rows] == names
    assert [row['hp'] for row, _ in rows] == [200, 201, 202, 203]


def test_pc_fast_max_hp_batches_require_attribute_and_array_identity(monkeypatch):
    mem = LayoutMemory()
    owner, array, owner_type, array_type = 0x10000, 0x11000, 0x12000, 0x13000
    mem.klass(owner_type, 'Attributes', 'Torappu.Battle')
    mem.klass(array_type, 'ObscuredFP[]', '')
    mem.region(owner, 0x300, 'Attributes')
    mem.region(array, 0x48, 'ObscuredFP[]')
    mem.put(owner, 0, '<Q', owner_type)
    mem.put(array, 0, '<Q', array_type)
    mem.put(array, 0x18, '<QQQB', 1, 3, (50 * 2**32) ^ 3, 1)
    reader = mem.reader(monkeypatch)
    mem.put(owner, reader._offset('AttributesFields', 'M_CACHED_DATA'), '<Q', array)
    assert reader._core_max_hp([{'M_ATTRIBUTES': owner}, {'M_ATTRIBUTES': owner}]) == {owner: 50}
    assert reader._attribute_array(array, [0]) == {0: 50}
    mem.put(array, 0, '<Q', owner_type)
    assert reader._core_max_hp([{'M_ATTRIBUTES': owner}]) == {owner: None}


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
    from core.pc.pc_actions import PcActions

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
    from core.emulator.character_status import character_reader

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


def test_pc_core_sample_keeps_live_fields_short_and_preserves_old_evidence_for_history(monkeypatch):
    reader = LayoutMemory().reader(monkeypatch)
    policy = PolicyStore().snapshot()
    key = {'id': 'pc-enemy-1', 'enemyId': 'enemy_1507_mephi', 'alive': True}
    complete = {**key, 'hp': 50, 'maxHp': 100, 'attributes': {0: 100, 2: 7}, 'skills': []}
    reader.accept_frame(SimpleNamespace(frame=10), {'enemies': {'value': [
        (complete, {'eid', 'life_status', 'hp', 'attr_0', 'attr_2', 'skill'})]}}, policy)
    latest = {**key, 'hp': 40, 'maxHp': 100, 'attributes': {0: 100}}
    short = {'enemies': {'core': True, 'value': [(latest, {'eid', 'life_status', 'hp', 'attr_0'})]}}
    reader.accept_frame(SimpleNamespace(frame=11), short, policy)
    assert short['enemies']['value'][0][0] == latest
    assert 'skills' not in latest and latest['attributes'] == {0: 100}

    departed = {'enemies': {'core': True, 'value': []}}
    reader.accept_frame(SimpleNamespace(frame=13), departed, policy)
    values, usable, frames = departed['enemies']['departures'][0]
    assert values['skills'] == [] and values['attributes'] == {0: 100, 2: 7} and values['hp'] == 40
    assert {'hp', 'attr_0', 'attr_2', 'skill'} <= usable
    assert (frames['hp'], frames['attr_0'], frames['attr_2'], frames['skill']) == (11, 11, 10, 10)


def test_pc_batched_enemy_skills_keep_active_membership_values_and_other_rows(monkeypatch):
    mem = LayoutMemory()
    reader = mem.reader(monkeypatch)
    first, empty, broken, listing, active, array, skill, data, timer = (0x1000 * i for i in range(16, 25))
    for p in (first, empty, broken):
        mem.region(p, 0x540)
    for p, length, klass in ((listing, 0x20, 'List`1'), (array, 0x28, 'EnemySkill[]'),
                             (skill, 0x90, 'EnemySkill'), (data, 0x20, 'ESkillData'),
                             (timer, 0x20, 'PeriodicTimer')):
        mem.region(p, length)
        mem.klass(p + 0x30000, klass, 'Torappu.Battle')
        mem.put(p, 0, '<Q', p + 0x30000)
    mem.region(active, 0x28)
    mem.put(first, 0x490, '<Q', array)
    mem.put(first, 0x528, '<Q', listing)
    mem.put(broken, 0x528, '<Q', array)
    mem.put(listing, 0x10, '<Qii', active, 1, 9)
    mem.put(active, 0x18, '<QQ', 1, skill)
    mem.put(array, 0x18, '<QQ', 1, skill)
    mem.put(skill, 0x2C, '<i', 5)
    mem.put(skill, 0x3C, '<ii4xQ', 15, 2, timer)
    mem.put(skill, 0x80, '<QQ', data, first)
    mem.put(data, 0x10, '<Qi', 0x90000, -1)
    mem.strings[0x90000] = 'enemy_skill'
    mem.put(timer, 0x10, '<qq', 8 << 32, 3 << 31)
    lists = reader._enemy_skill_lists([first, empty, broken])
    assert lists == {first: ((skill,), (skill,)), empty: ((), ())}
    assert reader._enemy_skills(empty, lists[empty]) == []
    assert reader._enemy_skills(first, lists[first]) == [dict(name='enemy_skill', priority=-1,
        period=8.0, remaining=1.5, trigger_count=2, max_triggers=5, sp_cost=15)]
    assert reader._enemy_skills(first, lists[first], for_prediction=True)[0]['is_enabled'] is True
    mem.put(skill, 0x88, '<Q', broken)
    with pytest.raises(PcReadError, match='object_identity_mismatch'):
        reader._enemy_skills(first, lists[first])


def test_pc_batched_active_buff_preserves_runtime_values_and_owner(monkeypatch):
    mem = LayoutMemory()
    reader = mem.reader(monkeypatch)
    unit, container, double, listing, array, buff, base, derived = (0x1000 * i for i in range(16, 24))
    mem.region(unit, 0x170)
    mem.region(container, 0x20, 'BuffContainer')
    mem.region(double, 0x18, 'SortedDoubleBufferedBuffList')
    mem.region(listing, 0x20, 'List`1')
    mem.region(array, 0x30)
    mem.region(buff, 0x280)
    mem.klass(base, 'Buff', 'Torappu.Battle')
    mem.klass(derived, 'TestBuff', 'Torappu.Battle', base)
    mem.put(unit, 0x168, '<Q', container)
    mem.put(container, 0x10, '<QQ', unit, double)
    mem.put(double, 0x10, '<Q', listing)
    mem.put(listing, 0x10, '<Qii', array, 1, 7)
    mem.put(array, 0x18, '<QQ8x', 1, buff)
    mem.put(buff, 0, '<Q8xQ', derived, container)
    mem.put(buff, 0x80, '<qqqiii', 8 << 32, 3 << 31, 2 << 32, 4, 3, 5)
    mem.put(buff, 0x1FE, '<B2xBB', 1, 1, 1)
    mem.put(buff, 0x208, '<QQIi', 0x90000, 0, 42, -2)
    mem.put(buff, 0x278, '<iB', 3, 1)
    mem.strings[0x90000] = 'buff_test'
    assert reader._active_buffs(unit) == [dict(key='buff_test', override_key='', effect_key='', instance_uid=42,
        priority=-2, stack_count=3, trigger_count=4, max_valid_stack_count=5, life_time=8.0,
        remaining_time=1.5, existing_time=2.0, finished=False, valid=True, enabled=True,
        ep_break_buff=True, has_shield=True, shield_mask=3, blackboard=[])]
    mem.put(buff, 0x10, '<Q', unit)
    with pytest.raises(PcReadError, match='object_identity_mismatch'):
        reader._active_buffs(unit)


def test_pc_batched_attribute_and_status_arrays_keep_unrelated_fields_on_failure(monkeypatch):
    mem = LayoutMemory()
    reader = mem.reader(monkeypatch)
    owner, manager, attrs, flags, immune, anti, combos, combo_immune = (i * 0x1000 for i in range(16, 24))
    for offset, name in enumerate(('Attributes', 'AbnormalComboManager', 'ObscuredFP[]', 'Int16[]'), 48):
        mem.klass(offset * 0x1000, name, 'Fixture')
    mem.region(owner, 0x70)
    mem.put(owner, 0, '<Q', 0x30000)
    mem.put(owner, 0x20, '<QQQ', flags, immune, anti)
    mem.put(owner, 0x50, '<Q16xQ', manager, attrs)
    mem.region(manager, 0x20)
    mem.put(manager, 0, '<Q8xQQ', 0x31000, combos, combo_immune)
    mem.region(attrs, 0x48)
    mem.put(attrs, 0, '<Q16xQQQB', 0x32000, 1, (320 << 32) ^ 10, 10, 1)
    for address, counts in ((flags, [2, 0]), (immune, [1]), (anti, []), (combos, [0]), (combo_immune, [3])):
        mem.region(address, 0x20 + len(counts) * 2)
        mem.put(address, 0, '<Q16xQ', 0x33000, len(counts))
        mem.put(address, 0x20, f'<{len(counts)}h', *counts)
    values, usable = reader._read_unit_attributes([owner, 0xF0000], [0], True, True)[owner]
    assert usable == {'attr_0', 'abnormal_status', 'immune_status'}
    assert values['attributes'] == {0: 320.0}
    assert (values['abnormalFlags'], values['abnormalCombos']) == ([2, 0], [0])
    assert (values['abnormalImmunes'], values['abnormalAntis'], values['abnormalComboImmunes']) == ([1], [], [3])
    mem.put(immune, 0x18, '<Q', 257)
    values, usable = reader._read_unit_attributes([owner], [0], True, True)[owner]
    assert usable == {'attr_0', 'abnormal_status'} and 'abnormalImmunes' not in values


def test_pc_animation_batches_keep_timing_and_recheck_pointer_chain(monkeypatch):
    mem = LayoutMemory()
    reader = mem.reader(monkeypatch)
    actions = PcActions(reader.memory, reader._fields)
    entity, animator, skeleton, state, listing, entries, track, animation = (i * 0x1000 for i in range(16, 24))
    for p, size, name in ((animator, 0xF8, 'SingleSpineAnimator'), (skeleton, 0x140, 'SkeletonAnimation'),
                          (state, 0x70, 'AnimationState'), (listing, 0x20, 'ExposedList`1'),
                          (track, 0xB0, 'TrackEntry'), (animation, 0x18, 'Animation')):
        mem.region(p, size, name)
        mem.klass(p + 0x30000, name, 'Fixture')
        mem.put(p, 0, '<Q', p + 0x30000)
    mem.region(entity, 0x1A8)
    mem.region(entries, 0x28)
    mem.put(entity, 0x1A0, '<Q', animator)
    mem.put(animator, 0xD8, '<Qf', 0x90000, 1.0)
    mem.put(animator, 0xF0, '<Q', skeleton)
    mem.put(skeleton, 0x100, '<Q', state)
    mem.put(skeleton, 0x13C, '<f', 0.5)
    mem.put(state, 0x18, '<Q', listing)
    mem.put(state, 0x6C, '<f', 2.0)
    mem.put(listing, 0x10, '<Qi', entries, 1)
    mem.put(entries, 0x18, '<QQ', 1, track)
    mem.put(track, 0x10, '<Q', animation)
    mem.put(track, 0x74, '<ff', 0.0, 4.0)
    mem.put(track, 0x88, '<f', 1.5)
    mem.put(track, 0x98, '<f', 1.0)
    mem.put(animation, 0x10, '<Q', 0x91000)
    mem.strings.update({0x90000: 'Move', 0x91000: 'Run'})
    snapshot = actions._animation(entity, 'enemy', True, True)
    assert (snapshot['animation_track_name'], snapshot['animation_remaining'], snapshot['animation_track_speed']) == ('Run', 2.5, 1.0)
    batch = reader.memory.batch_read

    def replace_track(requests):
        mem.put(entries, 0x20, '<Q', 0)
        return batch(requests)

    monkeypatch.setattr(reader.memory, 'batch_read', replace_track)
    with pytest.raises(ReadFailure, match='inconsistent_capture'):
        actions._animation(entity, 'enemy', True, True)


def test_pc_global_buff_details_validate_target_dictionary_and_skip_free_entries(monkeypatch):
    mem = LayoutMemory()
    battle, listing, array, buff, targets, entries, selected = (index * 0x1000 for index in range(16, 23))
    mem.region(battle, 0x80, 'BattleController')
    mem.region(listing, 0x20, 'List`1')
    mem.region(array, 0x28)
    mem.region(buff, 0x170, 'GlobalBuff')
    mem.klass(0x30000, 'GlobalBuff', 'Torappu.Battle')
    mem.put(buff, 0, '<Q', 0x30000)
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
