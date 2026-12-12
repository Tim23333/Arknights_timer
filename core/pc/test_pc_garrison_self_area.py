"""Four simultaneous self-battle boards, with seat order different from area order."""
import struct
from types import SimpleNamespace

import pytest

from core.pc.pc_garrison_battle import battle_fields, self_battle_tiles
from core.pc.pc_garrison_enemies import live_enemies
from core.pc.test_pc_garrison_enemies import (
    AREA, ARRAY, ATTR, BATTLE, ENEMY, MANAGER, UNORDERED, VALUES, scene,
)


SEAT_AREAS = (27, 28, 25, 26)


def build_boards(mem, count):
    addr = 0x100000

    def alloc(size, kind=None):
        nonlocal addr
        addr += 0x1000
        mem.region(addr, size, kind)
        return addr

    def records(kind, fmt, rows):
        size = struct.calcsize(fmt)
        obj = alloc(0x38, kind)
        array = alloc(0x20 + size * len(rows))
        mem.put(array, 0x18, '<Q', len(rows))
        for i, row in enumerate(rows):
            mem.put(array, 0x20 + size * i, fmt, *row)
        if kind == 'Dictionary`2':
            mem.put(obj, 0x18, '<Q4i', array, len(rows), 0, 0, 1)
        elif kind == 'HashSet`1':
            mem.put(obj, 0x18, '<Qii', array, len(rows), len(rows))
        else:
            mem.put(obj, 0x10, '<Qii', array, len(rows), 1)
        return obj

    mem.region(AREA, 0x90, 'AutoChessMapAreaManager')
    forward = records('ListDict`2', '<ii', list(enumerate(SEAT_AREAS)))
    reverse = records('Dictionary`2', '<i4xii', [(i, area, i) for i, area in enumerate(SEAT_AREAS)])
    mem.put(AREA, 0x68, '<QQ', forward, reverse)
    wrapper = alloc(0x18, 'EnumIntDictionary`2')
    mem.put(AREA, 0x40, '<Q', wrapper)
    stage_map, table = alloc(0x60, 'Map'), alloc(0x20, 'Tiles2D')
    cols, rows = 22, 13
    array = alloc(0x20 + cols * rows * 8, 'Tile[]')
    mem.put(array, 0x18, '<Q', cols * rows)
    mem.put(BATTLE, 0x28, '<Q', stage_map)
    mem.put(stage_map, 0x30, '<Q', table)
    mem.put(table, 0x10, '<Qii', array, cols, rows)
    sets, tiles = [], []
    for seat, area in enumerate(SEAT_AREAS):
        col, row = (seat % 2) * 12, (seat // 2) * 8
        grids = [(i, -1, row + i // 10, col + i % 10) for i in range(50)]
        sets.append((seat, area, records('HashSet`1', '<4i', grids)))
        seat_tiles = []
        for _, _, y, x in grids:
            tile = alloc(0x40, 'Tile')
            mem.put(array, 0x20 + (y * cols + x) * 8, '<Q', tile)
            seat_tiles.append(tile)
        tiles.append(seat_tiles)
    mem.put(wrapper, 0x10, '<Q', records('Dictionary`2', '<i4xi4xQ', sets))
    mem.region(ARRAY, 0x20 + 8 * count, 'Unit[]')
    mem.put(UNORDERED, 0x10, '<Q8xi', ARRAY, count)
    mem.put(ARRAY, 0x18, '<Q', count)
    units = []
    for i in range(count):
        unit, attr, values = alloc(0x500), alloc(0x100), alloc(0xC0)
        for dest, src in ((unit, ENEMY), (attr, ATTR), (values, VALUES)):
            mem.ranges[dest][:] = mem.ranges[src]
        seat = i % 4
        mem.put(unit, 0x18, '<I', 1000 + i)
        mem.put(unit, 0xB0, '<Q', attr)
        mem.put(unit, 0x398, '<Q', tiles[seat][i // 4 % len(tiles[seat])])
        mem.put(attr, 0x68, '<Q', values)
        mem.put(ARRAY, 0x20 + i * 8, '<Q', unit)
        units.append(unit)
    return units


def sample(domain, phase, seat, issues=None):
    clock = SimpleNamespace(identity=(BATTLE,), frame=42)
    scope = SimpleNamespace(seat=seat, observed=(seat + 1) % 4, phase=phase)
    return battle_fields(SimpleNamespace(read=lambda: clock), domain, clock, MANAGER, 0, scope, issues)


@pytest.mark.parametrize('seat', range(4))
def test_only_read_local_enemy_bodies(monkeypatch, scene, seat):
    mem, domain = scene
    units = build_boards(mem, 24)
    mem.put(units[1], 0x158, '<i', 1)
    mem.put(units[2], 0x25, '<B', 0)
    full = live_enemies(domain, BATTLE)
    expected = [row for row in full if (int(row['id']) - 1000) % 4 == seat]
    old_read = mem.read
    reads = []

    def observe(address, size):
        reads.append((address, address + size))
        return old_read(address, size)

    monkeypatch.setattr(mem, 'read', observe)
    assert sample(domain, 4, seat)['battleEnemies'] == {'sourceFrame': 42, 'seat': seat, 'items': expected}
    for i, unit in enumerate(units):
        if i % 4 != seat:
            assert not any(start <= unit + 0x40 < end for start, end in reads)
            assert not any(start <= unit + 0xB0 < end for start, end in reads)


@pytest.mark.parametrize('phase', [5, 6, 104])
def test_other_combat_phases_do_not_require_self_mapping(scene, phase):
    mem, domain = scene
    build_boards(mem, 8)
    mem.put(AREA, 0x68, '<Q', 0)
    assert sample(domain, phase, 2)['battleEnemies'] == {'sourceFrame': 42, 'items': live_enemies(domain, BATTLE)}


@pytest.mark.parametrize('phase', [4, 5, 6, 104])
def test_independent_read_equivalent_to_scene_without_other_domains(scene, monkeypatch, phase):
    from core.pc import pc_garrison_battle as battle
    mem, domain = scene
    build_boards(mem, 12)
    clock = SimpleNamespace(identity=(BATTLE,), frame=42)
    reader = SimpleNamespace(read=lambda: clock)
    scope = SimpleNamespace(seat=2, observed=1, phase=phase)
    expected = battle_fields(reader, domain, clock, MANAGER, 0, scope)['battleEnemies']
    for name in ('chess_state', 'map_view'):
        monkeypatch.setattr(battle, name, lambda *args: pytest.fail('unrelated domain read'))
    assert battle.read_battle_enemies(reader, domain, clock, MANAGER, scope, {}) == expected


def test_proven_empty_and_unknown_are_distinct(scene):
    mem, domain = scene
    units = build_boards(mem, 3)
    assert sample(domain, 4, 3)['battleEnemies']['items'] == []
    mem.put(units[0], 0x398, '<Q', 0)
    issues = {}
    assert 'battleEnemies' not in sample(domain, 4, 3, issues)
    assert 'battleEnemies_enemyArea' in issues
    mem.put(units[0], 0x158, '<i', 1)
    assert sample(domain, 4, 3)['battleEnemies']['items'] == []


def test_overlap_and_duplicate_living_id_cannot_be_published(scene):
    mem, domain = scene
    units = build_boards(mem, 8)
    mem.put(units[2], 0x18, '<I', 1000)
    issues = {}
    assert 'battleEnemies' not in sample(domain, 4, 2, issues)
    assert 'battleEnemies_instanceUid' in issues
    mem.put(units[2], 0x18, '<I', 1002)
    stage_map = domain.memory.pointer(BATTLE + 0x28)
    grid = domain.memory.pointer(stage_map + 0x30)
    array = domain.memory.pointer(grid + 0x10)
    # Column 10 is in the gap between boards. A tile shared with this
    # unassigned cell would make the unit's membership ambiguous.
    mem.put(array, 0x20 + 10 * 8, '<Q', domain.memory.pointer(units[2] + 0x398))
    issues = {}
    assert 'battleEnemies' not in sample(domain, 4, 2, issues)
    assert 'battleEnemies_seatArea' in issues


def test_observing_another_seat_publishes_local_rows_and_source_frame(scene):
    from backend.app.services.garrison_scene_contract import project_garrison_game_topic
    from backend.test_garrison_pc_fusion import native, trace_for

    mem, domain = scene
    build_boards(mem, 12)
    trace = trace_for(4)
    enemies = sample(domain, 4, 2)['battleEnemies']
    assert trace.session.apply_pc_scene(native(4, observedSeatCode=3, battleEnemies=enemies,
                                               battleClock={'sourceFrame': 42, 'seconds': 1.4}))
    topic = project_garrison_game_topic(trace.session.snapshot())
    assert [item['id'] for item in topic['battleEnemies']['items']] == ['1002', '1006', '1010']
    assert topic['fieldStates']['battleEnemies']['sourceFrame'] == 42


def test_seat_mapping_or_unit_crossing_mid_sample_rejects_frame(monkeypatch, scene):
    mem, domain = scene
    units = build_boards(mem, 8)
    assert any(self_battle_tiles(domain, BATTLE, MANAGER, 2)[1].values())
    decode = domain._decode_attributes

    def move(*args):
        mem.put(units[0], 0x398, '<Q', domain.memory.pointer(units[2] + 0x398))
        return decode(*args)

    monkeypatch.setattr(domain, '_decode_attributes', move)
    issues = {}
    assert 'battleEnemies' not in sample(domain, 4, 2, issues)
    assert issues['battleEnemies'] == 'CAPTURE.FRAME_INCONSISTENT'
    reverse = domain.memory.pointer(AREA + 0x70)
    arr = domain.memory.pointer(reverse + 0x18)
    mem.put(arr, 0x20 + 2 * 16 + 12, '<i', 1)
    issues = {}
    assert 'battleEnemies' not in sample(domain, 4, 2, issues)
    assert 'battleEnemies_seatArea' in issues


def test_static_seat_checks_can_span_frames_but_enemy_values_cannot(monkeypatch, scene):
    from core.pc import pc_garrison_battle

    mem, domain = scene
    build_boards(mem, 8)
    frame = 40

    def read_clock():
        return SimpleNamespace(identity=(BATTLE,), frame=frame)

    def read_area(*args):
        nonlocal frame
        result = self_battle_tiles(*args)
        frame += 1
        return result

    monkeypatch.setattr(pc_garrison_battle, 'self_battle_tiles', read_area)
    scope = SimpleNamespace(seat=2, observed=2, phase=4)
    reader = SimpleNamespace(read=read_clock)
    first = battle_fields(reader, domain, read_clock(), MANAGER, 0, scope, {})
    assert first['battleEnemies']['sourceFrame'] == 41 and frame == 42
    assert [item['id'] for item in first['battleEnemies']['items']] == ['1002', '1006']

    decode = domain._decode_attributes

    def next_frame(*args):
        nonlocal frame
        frame += 1
        return decode(*args)

    monkeypatch.setattr(domain, '_decode_attributes', next_frame)
    issues = {}
    assert 'battleEnemies' not in battle_fields(reader, domain, read_clock(), MANAGER, 0, scope, issues)
    assert issues['battleEnemies'] == 'CAPTURE.FRAME_INCONSISTENT'
