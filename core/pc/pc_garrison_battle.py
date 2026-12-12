"""Seat-scoped board, map and frame attribution for the PC garrison scene."""

from __future__ import annotations

import struct

from . import pc_garrison_data as dto
from .pc_battle import InconsistentPcFrame, NoPcBattle
from .pc_domains import PcDomainReader, PcMemoryView, PcReadError
from .pc_native_garrison import capture_self_enemies
from .pc_roguelike import _dictionary
from core.emulator.stage_global_state.memory import ReadFailure

_INVALID_READ = (PcReadError, ReadFailure, OSError, UnicodeError)


def grids(mem: PcMemoryView, area: int, offset: int) -> set[tuple[int, int]]:
    ptr = mem.pointer(area + offset)
    if not ptr:
        return set()
    cells = _grid_set(mem, ptr)
    if ptr != mem.pointer(area + offset):
        raise PcReadError('garrison_grid_changed')
    return cells


def _grid_set(mem: PcMemoryView, ptr: int) -> set[tuple[int, int]]:
    mem.expect(ptr, 'HashSet`1')
    header = mem.unpack(ptr + 0x18, '<Qii')
    slots, count, used = header
    if not 0 <= count <= used <= 4096:
        raise PcReadError('garrison_grid_invalid')
    if not used:
        return set()
    bounds, capacity = mem.unpack(slots + 0x10, '<QQ')
    if bounds or capacity < used:
        raise PcReadError('garrison_grid_bounds')
    data = mem.read(slots + 0x20, used * 16)
    if data is None:
        raise PcReadError('garrison_grid_unavailable')
    cells = {(col, row) for key, _, row, col in struct.iter_unpack('<4i', data) if key >= 0}
    if len(cells) != count or header != mem.unpack(ptr + 0x18, '<Qii'):
        raise PcReadError('garrison_grid_changed')
    return cells


def self_battle_tiles(domain, controller: int, manager: int, seat: int):
    """Join the seat's verified area to the same row-major Tiles2D used by map_runtime."""
    mem = domain.memory
    area = dto.child(mem, manager, 0x70, 'AutoChessMapAreaManager')
    pairs = dto.list_rows(mem, mem.pointer(area + 0x68), '<ii', 16, 'ListDict`2')
    seats = dict(pairs)
    local = seats.get(seat)
    reverse_rows = _dictionary(mem, mem.pointer(area + 0x70), '<i4xii', 16, 64)
    reverse = dict(reverse_rows)
    # MapAreaType.BATTLE_SELF_0 through BATTLE_SELF_3. Seat order may be permuted.
    if (len(seats) != len(pairs) or len(reverse) != len(reverse_rows) or local not in range(25, 29)
            or reverse.get(local) != seat or list(seats.values()).count(local) != 1
            or sum(owner == seat for kind, owner in reverse_rows if 25 <= kind <= 28) != 1):
        raise PcReadError('garrison_self_area_unverified')
    grids_by_area = dto.child(mem, area, 0x40, 'EnumIntDictionary`2')
    sets = _dictionary(mem, mem.pointer(grids_by_area + 0x10), '<i4xi4xQ', 24, 128)
    stage_map = dto.child(mem, controller, domain._offset('BattleControllerFields', 'MAP'), 'Map')
    grid = dto.child(mem, stage_map, 0x30, 'Tiles2D')
    array, cols, rows = mem.unpack(grid + 0x10, '<Qii')
    if not (0 < cols <= 128 and 0 < rows <= 128 and mem.is_ptr(array)) or mem.pointer(array + 0x10):
        raise PcReadError('garrison_self_area_unverified')
    tiles = mem.reference_array(array, 'Tile[]', cols * rows)
    nonempty = [tile for tile in tiles if tile]
    if len(tiles) != cols * rows or len(set(nonempty)) != len(nonempty):
        raise PcReadError('garrison_self_area_unverified')
    owners = {}
    for kind, ptr in sets:
        if kind not in range(25, 29):
            continue
        for col, row in _grid_set(mem, ptr):
            if not (0 <= col < cols and 0 <= row < rows):
                raise PcReadError('garrison_self_area_unverified')
            tile = tiles[row * cols + col]
            if tile in owners or not mem.is_ptr(tile):
                raise PcReadError('garrison_self_area_unverified')
            owners[tile] = kind == local
    if not any(owners.values()):
        raise PcReadError('garrison_self_area_unverified')
    return (area, local, stage_map, grid, array), owners


def map_view(base: dict, area: set) -> dict:
    rows, cols = base['rows'], base['cols']
    if any(not (0 <= x < cols and 0 <= y < rows) for x, y in area):
        raise PcReadError('garrison_grid_out_of_bounds')
    x0, x1, y0, y1 = 0, cols - 1, 0, rows - 1
    if area:
        xs, ys = zip(*area)
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    tiles = [
        dict(base['tiles'][y][x], row=y - y0, col=x - x0) for y in range(y1, y0 - 1, -1) for x in range(x0, x1 + 1)
    ]
    return dict(
        rows=y1 - y0 + 1,
        cols=x1 - x0 + 1,
        originX=x0,
        originY=y0,
        scope='current' if area else 'whole',
        layer='base',
        tiles=tiles,
    )


def squad_identity(mem: PcMemoryView, squad: int) -> dict:
    mem.expect(squad, 'ChessSquad')
    kind = mem.unpack(squad + 0x64, '<i')[0]
    if kind not in range(5):
        raise PcReadError('garrison_squad_kind_invalid')
    result = {'squadType': kind}
    char = mem.pointer(squad + 0x38)
    if char:
        mem.expect(char, 'AdvancedCharacterInst')
        key = dto.identifier(mem, mem.pointer(char + 0x10))
        if key.startswith('char_'):
            result['characterId'] = key
    return result


def shop_identities(mem: PcMemoryView, center: int, seat: int, items: list) -> dict:
    targets = {item['chessId'] for item in items if item['chessId'].startswith('chess_char_')}
    if not targets:
        return {}
    squads = dto.child(mem, center, 0xD0, 'AutoChessSquadModel')
    database = mem.pointer(squads + 0x18)
    seats = _dictionary(mem, database, '<i4xi4xQ', 24, 8)
    by_seat = dict(seats)
    if not seats:
        raise dto.ScenePending('scene_pending')
    if len(seats) != len(by_seat) or seat not in by_seat or any(not 0 <= index <= 8 for index in by_seat):
        raise PcReadError('garrison_shop_seat_unavailable')
    rows = dto.list_rows(mem, by_seat[seat], '<QQ', 1024, 'ListDict`2')
    mem.read_ustrings([p for p, _ in rows])
    results, seen = {}, set()
    for key, squad in rows:
        name = dto.identifier(mem, key)
        if name in seen:
            raise PcReadError('garrison_shop_identity_duplicate')
        seen.add(name)
        if name in targets:
            try:
                identity = squad_identity(mem, squad)
            except _INVALID_READ as error:
                dto.optional_issue(mem, error)
                continue
            if 'characterId' in identity:
                results[name] = identity
    return results


def chess_state(
    domain: PcDomainReader,
    controller: int,
    center: int,
    seat: int,
    observed: int,
    phase: int,
    battle_grid: set,
    hand_grid: set,
    frame: int | None,
    issues=None,
) -> dict:
    mem = domain.memory
    data = dto.child(mem, center, 0xE8, 'AutoChessBattleDataModel')
    chess_map = dto.child(mem, data, 0x18, 'ChessMapInfo')
    source = mem.pointer(chess_map + 0x18)
    rows = dto.list_rows(mem, source, '<i4xQ', 512, 'ListDict`2')
    combat = phase in dto.COMBAT
    if combat and not battle_grid or not combat and not (battle_grid or hand_grid):
        raise dto.ScenePending('scene_pending')
    members, verify = domain._unit_roster(controller, 'character') if combat else ([], None)
    roster = dict(members)
    positions, instance_ids = set(), set()
    deployed, hand, formation = [], [], []
    for key, piece in rows:
        mem.expect(piece, 'ChessInst')
        inst, name, direction, y, x, kind, owner = mem.unpack(piece + 0x10, '<i4xQiiiii')
        if key != (y << 16) + x or key in positions:
            raise PcReadError('garrison_chess_grid_key_mismatch')
        positions.add(key)
        if kind != 0 or owner != seat:
            continue
        if inst in instance_ids:
            raise PcReadError('garrison_chess_instance_duplicate')
        instance_ids.add(inst)
        entity, uid = mem.unpack(piece + 0x50, '<QI')
        tile = (x, y)
        on_board = tile in battle_grid
        if combat:
            if not on_board or not uid or entity not in roster:
                continue
            if roster[entity] != uid or mem.unpack(entity + 0x18, '<I')[0] != uid:
                raise PcReadError('garrison_chess_entity_replaced')
            if mem.unpack(entity + 0x24, '<BB') != (1, 1) or mem.unpack(entity + 0x278, '<B')[0]:
                continue
            if mem.unpack(entity + domain._offset('EntityFields', 'FINISH_REASON'), '<i')[0]:
                continue
        identity = {}
        try:
            squad = mem.pointer(piece + 0x38)
            if squad:
                identity = squad_identity(mem, squad)
        except _INVALID_READ as error:
            dto.record_issue(issues, 'chessState', error)
        face = direction if direction in range(4) else None
        record = dict(id=inst, chessId=dto.identifier(mem, name), **identity)
        placed = dict(record, seat=seat, x=x, y=y, directionCode=face, entityUid=uid)
        if combat:
            deployed.append(placed)
        else:
            if tile in hand_grid:
                hand.append(placed)
            if on_board and observed == seat:
                formation.append(dict(record, position=dict(code=key, x=x, y=y, directionCode=face)))
    if verify:
        verify()
    if rows != dto.list_rows(mem, mem.pointer(chess_map + 0x18), '<i4xQ', 512, 'ListDict`2'):
        raise PcReadError('garrison_chess_collection_changed')
    if combat:
        return {'sourceFrame': frame, 'deployed': deployed}
    result = {'hand': hand} if hand_grid else {}
    if observed == seat and battle_grid:
        result['formation'] = formation
    return result


def _clock_stamp(reader, clock):
    fence = getattr(reader, 'read_roster_fence', None)
    stamp = fence(clock.identity, None) if fence is not None else reader.read()
    if stamp.identity != clock.identity:
        raise InconsistentPcFrame('卫戍战斗对象已切换')
    return stamp


def _framed_reader(reader, clock, issues, measure):
    def framed(key, collect, validate=None):
        try:
            stamp = _clock_stamp(reader, clock)
            data = collect(stamp.frame) if measure is None else measure(key, lambda: collect(stamp.frame))
            if _clock_stamp(reader, clock).frame != stamp.frame:
                raise InconsistentPcFrame('卫戍数据读取跨帧')
            if validate is not None:
                validate(stamp.frame)
            return data
        except (InconsistentPcFrame, NoPcBattle):
            if issues is not None:
                issues[key] = 'CAPTURE.FRAME_INCONSISTENT'
        except _INVALID_READ as error:
            dto.record_issue(issues, key, error)

    return framed


def read_battle_enemies(reader, domain, clock, manager, scope, issues, *, measure=None):
    from .pc_garrison_enemies import live_enemies

    controller = clock.identity[0]
    framed = _framed_reader(reader, clock, issues, measure)
    if scope.phase == 4:
        try:
            identity, tiles = self_battle_tiles(domain, controller, manager, scope.seat)
        except _INVALID_READ as error:
            dto.record_issue(issues, 'battleEnemies', error)
        else:
            def read_self_enemies(frame):
                items = capture_self_enemies(reader, domain, clock.identity, frame, tiles)
                if items is None:
                    items = live_enemies(domain, controller, tiles=tiles)
                return {'sourceFrame': frame, 'seat': scope.seat, 'items': items}

            def verify_self_area(frame):
                if (identity, tiles) != self_battle_tiles(domain, controller, manager, scope.seat):
                    raise InconsistentPcFrame('卫戍自战战区在采样期间切换')
                if _clock_stamp(reader, clock).frame < frame:
                    raise InconsistentPcFrame('卫戍战区校验期间战斗帧回退')

            # Only the dynamic enemy data needs to fit in one frame. Verify the
            # board on both sides of that interval, before publishing the field.
            return framed('battleEnemies', read_self_enemies, verify_self_area)
    else:
        return framed('battleEnemies', lambda f: {'sourceFrame': f, 'items': live_enemies(domain, controller)})


def battle_fields(reader, domain, clock, manager: int, center: int, scope, issues=None, *, measure=None, include_enemies=True) -> dict:
    from .pc_garrison_enemies import preview_units

    mem = domain.memory
    controller = clock.identity[0]
    result = {}

    framed = _framed_reader(reader, clock, issues, measure)
    prep = scope.phase in dto.PREPARATION
    area, battle_grid, hand_grid = 0, set(), set()
    try:
        area = dto.child(mem, manager, 0x70, 'AutoChessMapAreaManager')
        battle_grid = grids(mem, area, 0x10)
        if prep:
            hand_grid = grids(mem, area, 0x18)
    except _INVALID_READ as error:
        dto.record_issue(issues, 'battleArea', error)
        area = 0
        battle_grid, hand_grid = set(), set()
    try:
        map_offset = domain._offset('BattleControllerFields', 'MAP')
        stage_map = dto.child(mem, controller, map_offset, 'Map')
        address = mem.pointer(stage_map + 0x58)
        base = domain._base_map(address)
        if mem.pointer(controller + map_offset) == stage_map and mem.pointer(stage_map + 0x58) == address:
            try:
                result['map'] = map_view(base, battle_grid | hand_grid if battle_grid else set())
            except PcReadError as error:
                result['map'] = map_view(base, set())
                dto.record_issue(issues, 'battleArea', error)
        elif issues is not None:
            issues['map'] = 'CAPTURE.FRAME_INCONSISTENT'
    except _INVALID_READ as error:
        dto.record_issue(issues, 'map', error)
    if prep or scope.phase in dto.COMBAT:
        if area:

            def read_chess(frame):
                return chess_state(
                    domain,
                    controller,
                    center,
                    scope.seat,
                    scope.observed,
                    scope.phase,
                    battle_grid,
                    hand_grid,
                    frame,
                    issues,
                )

            if prep:
                # Preparation is an unframed DTO. A running clock can advance while reading an unchanged hand.
                try:
                    first = read_chess(None)
                    if first and first == read_chess(None):
                        result['chessState'] = first
                    elif first and issues is not None:
                        issues['chessState'] = 'CAPTURE.FRAME_INCONSISTENT'
                except _INVALID_READ as error:
                    dto.record_issue(issues, 'chessState', error)
            else:
                if (item := framed('chessState', read_chess)) is not None:
                    result['chessState'] = item
        if prep:
            item = framed('previewUnits', lambda f: {'sourceFrame': f, 'items': preview_units(domain, manager, issues)})
            if item is not None:
                result['previewUnits'] = item
        elif include_enemies:
            enemies = read_battle_enemies(reader, domain, clock, manager, scope, issues, measure=measure)
            if enemies is not None:
                result['battleEnemies'] = enemies
    if area:
        try:
            same_area = (
                mem.pointer(manager + 0x70) == area
                and battle_grid == grids(mem, area, 0x10)
                and (not prep or hand_grid == grids(mem, area, 0x18))
            )
        except _INVALID_READ:
            same_area = False
        if not same_area:
            for key in ('map', 'chessState', 'previewUnits'):
                if result.pop(key, None) is not None and issues is not None:
                    issues[key] = 'CAPTURE.FRAME_INCONSISTENT'
    return result
