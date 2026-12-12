"""PC 2.8.01 report evidence, using the phase and identity checks of the garrison engine."""
from .pc_domains import PcMemoryView, PcReadError
from .pc_garrison_data import IDENTIFIER, PREPARATION, ScenePending, child, identifier, list_rows, optional_issue, runtime_players
from .pc_roguelike import _dictionary
from core.emulator.stage_global_state.memory import ReadFailure


class _InvalidField(PcReadError):
    def __init__(self, member):
        super().__init__('invalid_garrison_report')
        self.member = member


def _require(valid, member=None):
    if not valid:
        if member:
            raise _InvalidField(member)
        raise PcReadError('invalid_garrison_report')


def _optional(field, read, mem, *args):
    try:
        return read(mem, *args)
    except (PcReadError, ReadFailure, OSError, UnicodeError) as error:
        if isinstance(error, _InvalidField):
            field += '_' + error.member
        optional_issue(mem, error, field)
        return None


def _present(**fields):
    return {key: value for key, value in fields.items() if value is not None}


def stable_report_field(field, first, second):
    """Keep individually verified rows when another seat or killer updates mid-read."""
    def same_battle(left, right):
        if (left['seat'], left['finished']) != (right['seat'], right['finished']):
            return None
        if left['finished'] and (left.get('escaped') != right.get('escaped')
                                 or left.get('escapedIds') != right.get('escapedIds')):
            return None
        return {k: v for k, v in left.items() if k in right and right[k] == v}

    if field == 'selfBattle' and first and second:
        return same_battle(first, second)
    if field == 'selfBattles':
        after = {row['seat']: row for row in second or ()}
        return [stable for row in first or () if row['seat'] in after
                and (stable := same_battle(row, after[row['seat']]))] or None
    if field == 'escapes' and isinstance(first, list) and isinstance(second, list):
        def keyed(rows):
            return {(r['owner'], r['instance'], r['token']): r for r in rows}
        before, after = keyed(first), keyed(second)
        if len(before) == len(first) and len(after) == len(second) and before.keys() == after.keys():
            return [{k: v for k, v in row.items() if k in after[key] and after[key][k] == v}
                    for key, row in before.items()]
    if field == 'escapeContext' and first and second:
        participants = first.get('participants')
        if participants is not None and participants == second.get('participants'):
            return {'participants': participants}
    return None


def _seats(rows):
    values = dict(rows)
    _require(len(values) == len(rows) and all(1 <= seat <= 4 for seat in values))
    return values


def _dictionary_seats(mem, address, fmt, size):
    if not address:
        raise ScenePending('scene_pending')
    return _seats(_dictionary(mem, address, fmt, size, 16))


def _costs(mem, base, offset):
    values = _dictionary_seats(mem, mem.pointer(base + offset), '<i4xii', 16)
    _require(all(value >= 0 for value in values.values()))
    return values


def _board(mem, status):
    result = []
    for ptr, in list_rows(mem, mem.pointer(status + 0x48), '<Q', 128):
        mem.expect(ptr, 'AutoChessBossDamageDataItemModel')
        player, identifier, damage = mem.unpack(ptr + 0x10, '<iii')
        _require(1 <= player <= 4 and identifier >= 0 and damage >= 0)
        result.append(dict(player=player, identifier=identifier, damage=damage))
    return result


def _boss_hp(mem, center):
    boss = child(mem, center, 0x88, 'BossBattleData')
    hp, = mem.unpack(boss + 0x10, '<i')
    return hp if hp > 0 else None


def _damage(mem, scene):
    seats = runtime_players(mem, scene)
    result = {}
    for seat, player in seats.items():
        status = child(mem, player, 0x20, 'RunTimeScenePlayerStatus')
        _require(1 <= seat <= 4)
        value, = mem.unpack(status + 0x2C, '<i')
        _require(value >= 0)
        result[seat] = value
    return result


def _participants(mem, help_data):
    values = [seat for seat, in list_rows(mem, mem.pointer(help_data + 0x10), '<i', 4)]
    _require(len(values) == len(set(values)), 'duplicates')
    _require(all(1 <= seat <= 4 for seat in values), 'seat')
    return values


def _escape_enemy_id(mem, address):
    value = mem.read_ustring(address)
    if not value:
        return None
    _require(IDENTIFIER.fullmatch(value))
    return value


def _escape_details(mem, ptr, field):
    name, special, effect = mem.unpack(ptr + 0x18, '<QB3xi')
    result = dict(effectInstanceId=effect, enemyId=_optional(field + '_enemyId', _escape_enemy_id, mem, name))
    if special <= 1:
        result['isSpecial'] = bool(special)
    else:
        optional_issue(mem, PcReadError('invalid_garrison_report'), field + '_isSpecial')
    return result


def _escapes(mem, help_data):
    rows = []
    for ptr, in list_rows(mem, mem.pointer(help_data + 0x18), '<Q', 256):
        mem.expect(ptr, 'EscapedEnemyInfo')
        instance, = mem.unpack(ptr + 0x10, '<i')
        owner, token, killer = mem.unpack(ptr + 0x28, '<iB3xi')
        _require(instance > 0, 'instance')
        _require(1 <= owner <= 4, 'owner')
        _require(token <= 1, 'isToken')
        _require(-1 <= killer <= 4, 'killedByPlayer')
        detail = _optional('escapes_enemyDetails', _escape_details, mem, ptr, 'escapes') or {}
        rows.append(dict(instance=instance, owner=owner, token=bool(token), killer=killer, **detail))
    return rows


def _synchronized_help(mem, scene, phase, live_help, live_rows):
    # This module is filled from AutoChessBattleHelpBattleInfo. Its data can
    # outlive the round, so the report also needs its revision during self battle.
    module = child(mem, scene, 0x50, 'AutoChessBattleSceneHelpBattleData')
    revision, = mem.unpack(module + 0x10, '<i')
    result = {'syncHelpVersion': (scene, module, revision)}
    if phase == 5:
        data = child(mem, module, 0x18, 'HelpBattleData')
        if data == live_help and live_rows is not None:
            ids = [(r['owner'], r['instance'], r['token']) for r in live_rows]
        else:
            ids = []
            for ptr, in list_rows(mem, mem.pointer(data + 0x18), '<Q', 256):
                mem.expect(ptr, 'EscapedEnemyInfo')
                instance, owner, token = mem.unpack(ptr + 0x10, '<i20xiB')
                _require(1 <= owner <= 4 and instance > 0 and token <= 1)
                ids.append((owner, instance, bool(token)))
        _require(len(set(ids)) == len(ids))
        result['syncHelpInstances'] = ids
    return result


def _escape_action(mem, ptr):
    action, = mem.unpack(ptr + 0x28, '<i')
    return action if action >= 0 else None


def _escaped_enemies(mem, center, seat, ids, field):
    if not ids:
        return []
    data = child(mem, center, 0x78, 'SelfBattleData')
    seats = _seats(list_rows(mem, mem.pointer(data + 0x10), '<i4xQ', 8, 'ListDict`2'))
    _require(seat in seats, 'seat')
    rows = {}
    members = list_rows(mem, seats[seat], '<Q', 256)
    _require(members, 'members')
    for ptr, in members:
        mem.expect(ptr, 'SelfEnemyInfo')
        instance, = mem.unpack(ptr + 0x10, '<i')
        if instance in ids:
            _require(instance not in rows)
            detail = _optional(field + '_enemyDetails', _escape_details, mem, ptr, field) or {}
            action = _optional(field + '_actionIndex', _escape_action, mem, ptr)
            rows[instance] = dict(instance=instance, actionIndex=action, **detail)
    return [rows[i] for i in sorted(rows)]


def _ids(mem, obj, offset):
    values = [value for value, in list_rows(mem, mem.pointer(obj + offset), '<i', 256)]
    _require(len(set(values)) == len(values) and all(i > 0 for i in values))
    return values


def _self_battle(mem, center, obj, seat, phase, started, field, peer):
    mem.expect(obj, 'SelfBattleRoundStatus')
    total, finished, killed, escaped = mem.unpack(obj + 0x10, '<iB3xii')
    _require(finished <= 1, 'finished')
    _require(total >= 0, 'total')
    _require(killed >= 0, 'killed')
    _require(escaped >= 0, 'escaped')
    if (finished and not started) or (phase == 5 and not finished):
        return None
    if peer and not finished:
        # A reset or unrendered seat can have a default status with no running scheduler.
        child(mem, obj, 0x38, 'Scheduler')
    ids = _optional(field + '_escapedIds', _ids, mem, obj, 0x20)
    row = dict(seat=seat, finished=bool(finished), total=total, killed=killed, escaped=escaped,
               escapedIds=ids, escapedTokenIds=_optional(field + '_escapedTokenIds', _ids, mem, obj, 0x28))
    enemies_field = field + '_escapedEnemies'
    row['escapedEnemies'] = (_optional(enemies_field, _escaped_enemies, mem, center, seat, ids, enemies_field)
                             if ids is not None and (finished or not ids) else None)
    return row


def _self_battles(mem, center, status, own_seat, phase, started_seats):
    seats = _dictionary_seats(mem, mem.pointer(status + 0x20), '<i4xi4xQ', 24)
    if (phase == 4 or own_seat in started_seats) and own_seat not in seats:
        optional_issue(mem, PcReadError('invalid_garrison_report'), 'selfBattle_seat')
    result = {}
    peers = []
    for seat, obj in sorted((seats or {}).items()):
        if phase == 5 and seat not in started_seats:
            continue
        field = 'selfBattle' if seat == own_seat else f'selfBattles_seat{seat}'
        row = _optional(field, _self_battle, mem, center, obj, seat, phase, seat in started_seats, field,
                        seat != own_seat)
        if row is None:
            continue
        if seat == own_seat:
            result['selfBattle'] = row
        else:
            peers.append(row)
    if peers:
        result['selfBattles'] = peers
    return result


def _self_battle_stamp(mem, status):
    return mem.unpack(status + 0x28, '<Q')[0] or None


def read_self_battle_tail(mem, center, self_seat, started_seats, expected_stamp) -> dict:
    """Read finished rows from the still-current status of a witnessed self battle."""
    status = child(mem, center, 0xF0, 'AutoChessBattleStatusDataModel')
    if _self_battle_stamp(mem, status) != expected_stamp:
        return {}
    # Phase 5 also reads only finished seats with an observed start.
    result = _self_battles(mem, center, status, self_seat, 5, started_seats)
    if (mem.pointer(center + 0xF0) != status or _self_battle_stamp(mem, status) != expected_stamp):
        return {}
    own = result.get('selfBattle')
    peers = [row for row in result.get('selfBattles', ()) if isinstance(row.get('escapedIds'), list)]
    return _present(selfBattle=own if own and isinstance(own.get('escapedIds'), list) else None,
                    selfBattles=peers or None)


def _boss_record(mem, address, hidden=None):
    derived = hidden is not None
    mem.expect(address, 'AutoChessSettleBossModel' if derived else 'BossSettleRecord')
    name = mem.pointer(address + 0x10)
    if derived and (not name or not mem.read_ustring(name)):
        return None
    boss = identifier(mem, name)
    defeated, role = mem.unpack(address + (0x20 if derived else 0x18), '<BB')
    _require(boss and max(defeated, role) <= 1 and (not derived or bool(role) == hidden))
    key = mem.pointer(address + 0x18) if derived else 0
    enemy = _optional('settlement_bossEnemyId', identifier, mem, key) if key else None
    return dict(bossId=boss, enemyId=enemy or None, defeated=bool(defeated), hidden=bool(role))


def _synchronized_bosses(mem, data):
    rows = [_boss_record(mem, p) for p, in list_rows(mem, mem.pointer(data + 0x18), '<Q', 2)]
    _require(len(set(r['hidden'] for r in rows)) == len(rows))
    return rows


def _synchronized_end(mem, scene):
    wrapper = child(mem, scene, 0x60, 'AutoChessBattleSceneSettleData')
    data = child(mem, wrapper, 0x18, 'SettleData')
    active, state = mem.unpack(data + 0x10, '<B3xi')
    _require(active <= 1 and (not active or state in (0, 1)))
    return (state, _optional('settlement_synchronizedBosses', _synchronized_bosses, mem, data)) if active else (None, None)


def _derived_end(mem, center):
    data = child(mem, center, 0x110, 'AutoChessSettleDataModel')
    normal, hidden, ending = mem.unpack(data + 0x18, '<QQi')
    _require(ending in (1, 2, 3, 4))
    bosses, complete = [], True
    for ptr, role in ((normal, False), (hidden, True)):
        if ptr:
            try:
                boss = _boss_record(mem, ptr, role)
            except (PcReadError, ReadFailure, OSError, UnicodeError) as error:
                optional_issue(mem, error, 'settlement_hiddenBoss' if role else 'settlement_normalBoss')
                complete = False
            else:
                if boss:
                    bosses.append(boss)
    return ending, bosses, complete


def _settlement(mem, center, scene, number):
    sync = _optional('settlement_synchronized', _synchronized_end, mem, scene)
    derived = _optional('settlement_derived', _derived_end, mem, center)
    if sync is None and derived is None:
        return None
    state, synced = sync or (None, None)
    ending, bosses, complete = derived or (None, [], False)
    if derived and not number:
        center_round = mem.unpack(center + 0x3C, '<i')[0]
        number = center_round if 1 <= center_round <= 99 else None
    source = 'derived' if derived else None
    if synced is not None:
        names = {(b['bossId'], b['hidden']): b['enemyId'] for b in bosses}
        bosses = [{**b, 'enemyId': names.get((b['bossId'], b['hidden']))} for b in synced]
        hidden = next((b for b in bosses if b['hidden']), None)
        ending = 4 if state == 0 else (1 if hidden is None else 3 if hidden['defeated'] else 2)
        source, complete = 'synchronized', True
    elif state == 0:
        complete, ending = complete and ending == 4, 4
    elif state == 1 and ending == 4:
        complete, ending = False, None
    return dict(round=number or None, endingStatus=ending, bosses=bosses, bossesComplete=complete,
                bossesSource=source, terminal=(state is not None) if sync is not None else None, settleState=state)


def read_report(mem: PcMemoryView, manager: int, center: int, scene: int, *,
                phase: int, round_no: int, self_seat: int, self_started: bool = False,
                started_seats: frozenset[int] = frozenset(), state: int = 0) -> dict:
    """Read optional evidence from the caller's verified data center and synchronized scene."""
    if not 1 <= round_no <= 99 and (phase, round_no) != (8, 0):
        return {}
    if phase in PREPARATION and round_no > 1:
        costs = _optional('hpCosts_synchronized', _costs, mem, state, 0x28) if state else None
        if not costs and center:
            costs = _optional('hpCosts', _costs, mem, center, 0x40)
        return _present(hpCosts=costs)
    if phase in (7, 8):
        return _present(bossDamage=_optional('bossDamage', _damage, mem, scene) if round_no else None,
                        settlement=_settlement(mem, center, scene, round_no))
    if phase not in (4, 5, 6, 104):
        return {}
    status = _optional('battleStatus', child, mem, center, 0xF0, 'AutoChessBattleStatusDataModel')
    if phase in (6, 104):
        return _present(bossHp=_optional('bossHp', _boss_hp, mem, center), bossBoard=_optional('bossBoard', _board, mem, status) if status else None)
    if self_started:
        started_seats = started_seats | {self_seat}
    stamp = _optional('selfBattleStamp', _self_battle_stamp, mem, status) if status and phase == 4 else None
    result = (_optional('selfBattles', _self_battles, mem, center, status, self_seat, phase, started_seats)
              or {}) if status else {}
    if (result and stamp is not None and mem.pointer(center + 0xF0) == status
            and _optional('selfBattleStamp', _self_battle_stamp, mem, status) == stamp):
        result['_selfBattleStamp'] = stamp
    help_data = rows = None
    if phase == 5:
        help_data = _optional('helpBattle', child, mem, center, 0x80, 'HelpBattleData')
        if help_data:
            rows = _optional('escapes', _escapes, mem, help_data)
            participants = _optional('escapeContext_participants', _participants, mem, help_data)
            result.update(_present(escapes=rows, escapeContext=_present(participants=participants, items=rows) or None))
    synced = _optional('synchronizedHelp', _synchronized_help, mem, scene, phase, help_data, rows)
    if synced:
        result.update(synced)
    return result
