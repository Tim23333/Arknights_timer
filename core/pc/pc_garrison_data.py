"""Typed client DTOs from the shipped PC 2.8.01 AutoChess service scene."""

from __future__ import annotations

import re
from hashlib import sha256

from .pc_domains import PcMemoryView, PcReadError, pc_read_code
from core.emulator.stage_global_state.memory import ReadFailure

PREPARATION = frozenset((2, 3, 101, 102, 103))
COMBAT = frozenset((4, 5, 6, 104))
IDENTIFIER = re.compile(r'[a-zA-Z0-9_./-]{1,160}')

# Only stable application reasons may appear in the public scene diagnostics.
_ENEMY_FAILURE_FIELDS = {
    'unit_kind_unverified': 'unitKind',
    'garrison_enemy_identity_invalid': 'instanceUid',
    'garrison_identifier_invalid': 'enemyId',
    'garrison_enemy_roster_overflow': 'rosterSize',
    'garrison_self_area_unverified': 'seatArea',
    'garrison_enemy_area_unavailable': 'enemyArea',
}


class ScenePending(PcReadError):
    """The client has not initialized this optional object in the current phase."""


def record_issue(issues, field, error):
    if issues is not None and not isinstance(error, ScenePending):
        code = pc_read_code(error)
        issues.setdefault(field, code)
        if field == 'battleEnemies' and isinstance(error, PcReadError):
            detail = _ENEMY_FAILURE_FIELDS.get(str(error))
            if detail:
                issues.setdefault(f'{field}_{detail}', code)


class FieldView(PcMemoryView):
    """Tie optional subreads to their containing, independently sampled domain."""

    def __init__(self, memory, issues, field):
        super().__init__(memory)
        self.issues = issues
        self.field = field


def optional_issue(view, error, member=None):
    if isinstance(view, FieldView):
        field = f"{view.field}_{member}" if member else view.field
        record_issue(view.issues, field, error)


def child(mem: PcMemoryView, address: int, offset: int, name: str) -> int:
    if not address:
        raise ScenePending('scene_pending')
    link = mem.pointer(address + offset)
    if not link:
        raise ScenePending('scene_pending')
    mem.expect(link, name)
    return link


def identifier(mem: PcMemoryView, address: int) -> str:
    value = mem.read_ustring(address)
    if not IDENTIFIER.fullmatch(value):
        raise PcReadError('garrison_identifier_invalid')
    return value


def list_rows(
    mem: PcMemoryView, address: int, fmt: str, limit: int, klass: str = 'List`1', *, max_capacity: int = 8192
) -> tuple:
    if not address:
        raise ScenePending('scene_pending')
    return mem.list_records(address, fmt, limit=limit, expected=klass, max_capacity=max_capacity)


def model(mem: PcMemoryView, scene: int, offset: int, wrapper: str, name: str) -> int:
    return child(mem, child(mem, scene, offset, wrapper), 0x18, name)


def shop(mem: PcMemoryView, scene: int) -> dict:
    prepare = model(mem, scene, 0x38, 'AutoChessBattleScenePrepareStateData', 'PrepareStateData')
    address = child(mem, prepare, 0x10, 'ShopData')
    fields = mem.unpack(address + 0x10, '<iiiiiiB7xQi')
    level, coin, _, price, goods, free, special, items_ptr, seq = fields
    if min(level, coin, price, free, seq) < 0 or special not in (0, 1):
        raise PcReadError('garrison_shop_invalid')
    slots = {}
    if not items_ptr or not mem.pointer(items_ptr + 0x10):
        raise ScenePending('scene_pending')
    entries = list_rows(mem, items_ptr, '<Q', 16, max_capacity=64)
    for (item,) in entries:
        mem.expect(item, 'ChessGoods')
        key, slot, cost, frozen = mem.unpack(item + 0x10, '<QiiB')
        if slot in slots or not (0 <= slot < 32 and 0 <= cost <= 999 and frozen in (0, 1)):
            raise PcReadError('garrison_shop_item_invalid')
        slots[slot] = dict(chessId=identifier(mem, key), slotId=slot, price=cost, isFrozen=bool(frozen))
    homogeneous = {item['isFrozen'] for item in slots.values()}
    return dict(
        level=level,
        coin=coin,
        refreshPrice=price,
        freeRefreshRemaining=free,
        refreshSeq=seq,
        goodsType=goods,
        specialRefresh=bool(special),
        frozen=next(iter(homogeneous)) if len(homogeneous) == 1 else None,
        items=[slots[i] for i in sorted(slots)],
    )


def preview_plan(mem: PcMemoryView, scene: int, round_no: int) -> list:
    data = model(mem, scene, 0x20, 'AutoChessBattleSceneRoundEnemyData', 'SceneRoundEnemyData')
    entries = list_rows(mem, mem.pointer(data + 0x10), '<Q', 96)
    result = []
    for (entry,) in entries:
        mem.expect(entry, 'RoundEnemy')
        kind, key, action, count, round_id = mem.unpack(entry + 0x10, '<i4xQiii')
        if round_id == round_no:
            result.append(dict(enemyId=identifier(mem, key), typeCode=kind, actionIndex=action, count=count))
    return result


def _static_players(mem: PcMemoryView, scene: int):
    static = model(mem, scene, 0x18, 'AutoChessScenePlayerStaticData', 'ScenePlayerStaticData')
    entries = list_rows(mem, mem.pointer(static + 0x10), '<i4xQ', 8, 'ListDict`2')
    result = {}
    for seat, row in entries:
        mem.expect(row, 'StaticScenePlayerData')
        if seat in result or not 0 <= seat <= 8 or mem.unpack(row + 0x10, '<i')[0] != seat:
            raise PcReadError('garrison_static_seat_invalid')
        account = mem.pointer(row + 0x18)
        uid = mem.read_ustring(account) if account else None
        result[seat] = row, sha256(uid.encode('utf-8')).hexdigest() if uid else None
    return result


def player_identity(mem: PcMemoryView, scene: int) -> tuple:
    return tuple(sorted((seat, account) for seat, (_, account) in _static_players(mem, scene).items()))


def players(mem: PcMemoryView, scene: int) -> list:
    entries = _static_players(mem, scene)
    runtime = runtime_players(mem, scene)
    result = {}
    for seat, (row, account) in entries.items():
        card = child(mem, row, 0x38, 'PlayerCard')
        player = {'seat': seat, 'name': mem.read_ustring(mem.pointer(card + 0x10))}
        if account:
            player['_accountDigest'] = account
        band = mem.pointer(row + 0x20)
        if band:
            player['bandId'] = identifier(mem, band)
        if seat in runtime:
            status = child(mem, runtime[seat], 0x20, 'RunTimeScenePlayerStatus')
            hp, finished = mem.unpack(status + 0x14, '<iB')
            state, connection = mem.unpack(status + 0x30, '<ii')
            player.update(hp=hp, gameStateCode=state, connectionCode=connection)
            if finished in (0, 1):
                player['gameFinished'] = bool(finished)
        result[seat] = player
    return [result[k] for k in sorted(result)]


def _round_plans(mem: PcMemoryView, entries: tuple, source: str, expected: int | None = None) -> list:
    result = []
    for (entry,) in entries:
        try:
            mem.expect(entry, 'RoundEnemy')
            kind, key, action, count, number = mem.unpack(entry + 0x10, '<i4xQiii')
            if 1 <= number <= 99 and count > 0 and key and expected in (None, number):
                result.append(
                    dict(
                        round=number,
                        enemyId=identifier(mem, key),
                        typeCode=kind,
                        actionIndex=action,
                        count=count,
                        source=source,
                    )
                )
        except (PcReadError, UnicodeError) as error:
            optional_issue(mem, error)
            continue
    return result


def forecast(mem: PcMemoryView, scene: int, game: int, manager: int, start_round: int = 0) -> dict:
    plans = {}
    states = {}
    next_round = 0
    if manager:
        try:
            level = child(mem, manager, 0x80, 'AutoChessLevelEnemyManager')
            listing = mem.pointer(level + 0x18)
            directory = list_rows(mem, listing, '<i4xQ', 32, 'ListDict`2')
            branches = {}
            duplicates = set()
            for number, branch in directory:
                if not 1 <= number <= 99 or number in branches:
                    optional_issue(mem, PcReadError('garrison_forecast_round_invalid'))
                    duplicates.add(number)
                    continue
                branches[number] = branch
            total = 0
            for number, branch in sorted(branches.items()):
                if number in duplicates:
                    states[number] = {'state': 'unavailable', 'reason': 'ambiguous_round'}
                    continue
                if number < start_round:
                    continue
                if next_round:
                    states[number] = {'state': 'unavailable', 'reason': 'scan_pending'}
                    continue
                try:
                    entries = list_rows(mem, branch, '<Q', 96)
                except PcReadError as error:
                    optional_issue(mem, error)
                    states[number] = {'state': 'unavailable', 'reason': 'branch_unreadable'}
                    continue
                if total + len(entries) > 512:
                    next_round = number
                    states[number] = {'state': 'unavailable', 'reason': 'scan_pending'}
                    continue
                total += len(entries)
                plans[number] = _round_plans(mem, entries, 'level_manager', number)
                states[number] = {'state': 'partial' if len(plans[number]) < len(entries)
                                  else 'complete' if entries else 'empty'}
        except (PcReadError, UnicodeError) as error:
            optional_issue(mem, error)
    try:
        sync = model(mem, scene, 0x20, 'AutoChessBattleSceneRoundEnemyData', 'SceneRoundEnemyData')
        known = {}
        for row in _round_plans(mem, list_rows(mem, mem.pointer(sync + 0x10), '<Q', 512), 'scene_sync'):
            known.setdefault(row['round'], []).append(row)
        for number, rows in known.items():
            if states.get(number, {}).get('state') in ('complete', 'empty'):
                continue
            if not plans.get(number):
                plans[number] = rows
                states[number] = {'state': 'partial', 'source': 'scene_sync'}
    except (PcReadError, UnicodeError) as error:
        optional_issue(mem, error)
    result = {}
    if states:
        result.update(rounds=sorted(states), items=[row for number in sorted(plans) for row in plans[number]],
                      roundStates=states)
        if next_round:
            result['_nextRound'] = next_round
    for name, offset in (('bossId', 0x18), ('hiddenBossId', 0x20)):
        try:
            pointer = mem.pointer(game + offset)
            if pointer and (key := mem.read_ustring(pointer)) and IDENTIFIER.fullmatch(key):
                result[name] = key
        except (PcReadError, UnicodeError) as error:
            optional_issue(mem, error)
    return result


def stable_forecast(first: dict, second: dict) -> dict:
    """Keep independently stable rounds when a sibling branch is changing."""
    def group(sample):
        result = {}
        for row in sample.get('items', ()):
            result.setdefault(row['round'], []).append(row)
        return result

    left, right = group(first), group(second)
    first_states, second_states = first.get('roundStates', {}), second.get('roundStates', {})
    states, rows = {}, []
    for number in sorted(first_states.keys() | second_states.keys()):
        if (number in first_states and first_states[number] == second_states.get(number)
                and left.get(number) == right.get(number)):
            states[number] = first_states[number]
            rows.extend(left.get(number, ()))
        else:
            states[number] = {'state': 'unavailable', 'reason': 'unstable_sample'}
    result = {'rounds': list(states), 'roundStates': states, 'items': rows} if states else {}
    for key in ('bossId', 'hiddenBossId', '_nextRound'):
        if key in first and first[key] == second.get(key):
            result[key] = first[key]
    return result


def runtime_players(mem: PcMemoryView, scene: int) -> dict:
    data = model(mem, scene, 0x30, 'AutoChessBattleScenePlayerRunTimeData', 'ScenePlayerRunTimeData')
    rows = list_rows(mem, mem.pointer(data + 0x10), '<i4xQ', 8, 'ListDict`2')
    result = {}
    for seat, player in rows:
        mem.expect(player, 'RunTimeScenePlayerData')
        status = child(mem, player, 0x20, 'RunTimeScenePlayerStatus')
        if not 0 <= seat <= 8 or seat in result or mem.unpack(status + 0x10, '<i')[0] != seat:
            raise PcReadError('garrison_player_seat_invalid')
        result[seat] = player
    return result


def _equipment_catalog(mem, data):
    items = {}
    for (piece,) in list_rows(mem, mem.pointer(data + 0x18), '<Q', 256):
        mem.expect(piece, 'EquipChess')
        instance, key = mem.unpack(piece + 0x10, '<i4xQ')
        if instance in items:
            raise PcReadError('garrison_equipment_duplicate')
        items[instance] = identifier(mem, key)
    return items


def lineup(mem: PcMemoryView, scene: int, seat: int) -> list:
    players = runtime_players(mem, scene)
    if not players:
        raise ScenePending('scene_pending')
    if seat not in players:
        raise PcReadError('garrison_local_seat_missing')
    data = child(mem, players[seat], 0x28, 'PlayerBattleData')
    positions = {}
    for (piece,) in list_rows(mem, mem.pointer(data + 0x28), '<Q', 64):
        mem.expect(piece, 'ChessPositionInfo')
        inst, code, kind, direction = mem.unpack(piece + 0x10, '<iiii')
        if kind == 0:
            if inst in positions:
                raise PcReadError('garrison_chess_position_duplicate')
            positions[inst] = dict(x=code & 0xFFFF, y=code >> 16, code=code, directionCode=direction)
    result = {}
    holders = {}
    for (piece,) in list_rows(mem, mem.pointer(data + 0x10), '<Q', 64):
        mem.expect(piece, 'CharChess')
        inst, slots, key = mem.unpack(piece + 0x10, '<i4xQQ')
        if inst in result:
            raise PcReadError('garrison_chess_id_duplicate')
        result[inst] = dict(id=inst, chessId=identifier(mem, key), position=positions.get(inst))
        try:
            holders[inst] = [item for (item,) in list_rows(mem, slots, '<i', 64)]
        except (PcReadError, ReadFailure, OSError, UnicodeError) as error:
            optional_issue(mem, error)
    try:
        catalog = _equipment_catalog(mem, data) if any(holders.values()) else {}
    except (PcReadError, ReadFailure, OSError, UnicodeError) as error:
        optional_issue(mem, error)
        catalog = {}
    seen, ambiguous = set(), set()
    for ids in holders.values():
        for item in ids:
            if item in seen:
                ambiguous.add(item)
            seen.add(item)
    for inst, ids in holders.items():
        if all(item in catalog and item not in ambiguous for item in ids):
            result[inst]['equipment'] = [catalog[item] for item in ids]
        else:
            optional_issue(mem, PcReadError('garrison_equipment_holder_unresolved'))
    return [result[key] for key in sorted(result)]
