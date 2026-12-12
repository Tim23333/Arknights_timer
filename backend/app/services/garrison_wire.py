"""Decode scoped AutoChess V3_1 frames from contiguous TCP bytes."""
from dataclasses import dataclass
from hashlib import sha256
import re
from struct import Struct


_HEADER = Struct('!II')
_MAX_BODY = 128 * 1024
_SEATS = (1, 2, 3, 4)
_PHASES = {*range(10), *range(100, 105)}
# Scene data precedes the report with nested lists. Tuples in these layouts describe
# a length-prefixed list of entries; scalar widths and strings describe one field.
_CHESS = (4, (4,), 5)
_BOARD = (_CHESS, (6,), (6,), (10,), (7,))
_SPECIAL_PREPARATION = (('string', 2), (2,), 'string', 10)
_PREPARATION_END = ((3,), 1, (5, 'string', (4,)))
_ANCHORS = {'up': {1: 12, 303: 2, 311: 10, 313: 6, 341: 7, 367: 11},
            'down': {2: 12, 300: 52, 302: 33, 344: 2, 348: 10, 366: 7}}
# Complete downstream message types whose payload cannot start or change a match/scene.
# 354 has conditional layouts. Leave it and unrecognized message IDs out.
_SKIPPABLE_DOWNSTREAM = {2: (12, 12), 306: (49, _MAX_BODY), 310: (2, 58),
                         344: (2, _MAX_BODY), 348: (10, _MAX_BODY), 366: (7, _MAX_BODY)}
_RECOVERY = {
    direction: re.compile(b'|'.join(re.escape(message.to_bytes(4, 'big')) for message in messages))
    for direction, messages in {'up': (303, 341), 'down': (300, 302)}.items()
}


class WireError(ValueError):
    def __init__(self, reason: str, offset: int = 0):
        super().__init__(reason)
        self.offset = offset


class Reader:
    def __init__(self, body: bytes):
        self.data = body
        self.offset = 0

    def take(self, size: int) -> bytes:
        start = self.offset
        if start + size > len(self.data):
            raise WireError('body_truncated', start)
        self.offset += size
        return self.data[start:self.offset]

    def read(self, fmt: str) -> tuple:
        layout = Struct('!' + fmt)
        return layout.unpack(self.take(layout.size))

    def count(self, limit: int, stride: int = 1) -> int:
        count, = self.read('H')
        if count > limit or count * stride > len(self.data) - self.offset:
            raise WireError('collection_size', self.offset - 2)
        return count

    def string(self) -> str:
        return self.take(self.count(4096)).decode('utf-8', 'replace')

    def skip_strings(self, count: int) -> None:
        for _ in range(count):
            self.take(self.count(4096))

    def ids(self) -> tuple:
        return self.read(f'{self.count(4096, 4)}i')

    def boolean(self) -> bool:
        value, = self.read('B')
        if value > 1:
            raise WireError('invalid_boolean', self.offset - 1)
        return bool(value)

    def finish(self) -> None:
        if self.offset != len(self.data):
            raise WireError('trailing_bytes', self.offset)


def _skip(reader: Reader, fields: tuple) -> None:
    for field in fields:
        if field == 'string':
            reader.skip_strings(1)
        elif isinstance(field, tuple):
            if len(field) == 1 and isinstance(field[0], int):
                reader.take(reader.count(4096, field[0]) * field[0])
            else:
                for _ in range(reader.count(4096)):
                    _skip(reader, field)
        else:
            reader.take(field)


def _bench_inventory(seat, number, sequence, goods_type, characters, equipment, traps, positions):
    if seat not in _SEATS:
        return None
    # IDs refer to instances within this seat and snapshot. A template can occur many times.
    pieces = {}
    attached = set()
    equipment_types = dict(equipment)
    for kind, entries in (('equipment', equipment), ('trap', traps)):
        for instance, template in entries:
            key = kind, instance
            if instance < 0 or key in pieces:
                return None
            pieces[key] = {'id': instance, 'kind': kind, 'templateId': template}
    for instance, template, attachments in characters:
        key = 'operator', instance
        if (instance < 0 or key in pieces or len(set(attachments)) != len(attachments)
                or attached.intersection(attachments)):
            return None
        attached.update(attachments)
        card = {'id': instance, 'kind': 'operator', 'templateId': template}
        if all(item in equipment_types for item in attachments):
            card['equipmentTemplates'] = [equipment_types[item] for item in attachments]
        pieces[key] = card
    holders = {item: instance for instance, _, items in characters for item in items}
    hand = []
    locations = {}
    slots = set()
    kinds = ('operator', 'equipment', 'trap', 'trap')
    for instance, position, type_code, direction in positions:
        if type_code >= len(kinds):
            return None
        key = kinds[type_code], instance
        if key in locations or key not in pieces:
            return None
        locations[key] = position, direction
        if position >> 16 == -1 and position != -1:
            slot = position & 0xffff
            if slot in slots or (key[0] == 'equipment' and instance in attached):
                return None
            slots.add(slot)
            hand.append({**pieces[key], 'slot':slot})
    owned = []
    for key, piece in pieces.items():
        position, direction = locations.get(key, (-1, None))
        item = dict(piece)
        if key[0] == 'equipment' and key[1] in holders:
            item.update(area='attached', holder=holders[key[1]])
        elif position >= 0:
            item.update(area='board', x=position & 0xffff, y=position >> 16, direction=direction)
        elif position != -1 and position >> 16 == -1:
            item.update(area='hand', slot=position & 0xffff)
        else:
            item['area'] = 'unknown'
        owned.append(item)
    unplaced = sum(locations.get(key, (-1, None))[0] == -1 and not (key[0] == 'equipment' and key[1] in attached)
                   for key in pieces)
    return {'seat':seat, 'round':number, 'refreshSeq':sequence, 'goodsType':goods_type,
            'pieces':owned, 'hand':sorted(hand, key=lambda item: item['slot']),
            'board':[item for item in owned if item['kind'] == 'operator' and item['area'] == 'board'],
            'unplacedCount':unplaced}


def _preparation_pieces(reader: Reader) -> tuple:
    seat, _, number = reader.read('BhB')
    level, _, _, _, goods_type, _, special = reader.read('7B')
    offers = [dict(zip(('slotId', 'price', 'templateId', 'frozen'), reader.read('BBHB')))
              for _ in range(reader.count(4096, 5))]
    sequence, = reader.read('B')
    characters = []
    for _ in range(reader.count(4096, 11)):
        instance, = reader.read('i')
        attachments = reader.ids()
        template, _, _, _ = reader.read('HBBB')
        characters.append((instance, template, attachments))
    equipment = [reader.read('iH') for _ in range(reader.count(4096, 6))]
    traps = [reader.read('iH') for _ in range(reader.count(4096, 6))]
    positions = [reader.read('iiBB') for _ in range(reader.count(4096, 10))]
    _skip(reader, ((7,), (('string', 2), 'string'), 1,
                   (4, 'string', 6), *_PREPARATION_END, ('string', 4), 'string', 13))
    inventory = _bench_inventory(seat, number, sequence, goods_type, characters, equipment, traps, positions)
    shop = None
    if (seat in _SEATS and len(offers) <= 32 and len({i['slotId'] for i in offers}) == len(offers)
            and all(item['frozen'] in (0, 1) for item in offers)):
        shop = {'seat': seat, 'round': number, 'refreshSeq': sequence, 'goodsType': goods_type,
                'offers': offers, 'shopLevel': level, 'specialRefresh': bool(special)}
        if inventory is not None:
            inventory.update(shop)
    pieces = [(seat, instance, template) for instance, template, _ in characters if instance >= 0 and seat in _SEATS]
    return number, seat, pieces, inventory, shop


def _scene_pieces(reader: Reader, number: int) -> tuple:
    preview = _preview(reader, source='scene_sync')['rows']
    _skip(reader, (_SPECIAL_PREPARATION,))
    pieces = []
    by_seat = {}
    shops = {}
    for _ in range(reader.count(16)):
        prep_round, seat, entries, inventory, shop = _preparation_pieces(reader)
        if prep_round == number:
            pieces.extend(entries)
            by_seat[seat] = inventory if seat not in by_seat else None
            shops[seat] = shop if seat not in shops else None
    return pieces, [item for item in by_seat.values() if item is not None], preview, shops


def _scene_report(reader: Reader) -> dict:
    _skip(reader, ((1, 'string', 2, (1, (1,))), (1, ('string', 5, (4,)))))
    help_count = reader.count(1)
    escapes, rejected = None, 0
    if help_count:
        escapes = []
        for _ in range(reader.count(2048, 9)):
            row = _escaped(reader)
            if row is None:
                rejected += 1
            else:
                escapes.append(row)
        _skip(reader, ((1, *_BOARD, (7,)),))
    report = {'scene_escapes': escapes, 'scene_rejected': rejected}
    try:
        return {**report, **_scene_settlement(reader)}
    except WireError as error:
        return {**report, 'scene_report_error': (str(error), error.offset)}


def _scene_settlement(reader: Reader) -> dict:
    # Multiple battle areas do not establish one common Boss HP denominator.
    bosses = reader.count(4)
    boss_hp = None
    for _ in range(bosses):
        _, hp, _ = reader.read('Bih')
        # Each Boss spawn names its battle group before the enemy ID.
        _skip(reader, ((1, 'string', 5, (4,)), (1, *_BOARD)))
        if bosses == 1 and hp > 0:
            boss_hp = hp
    costs = {}
    for _ in range(reader.count(4, 3)):
        seat, value = reader.read('Bh')
        if seat not in _SEATS or seat in costs or value < 0:
            raise WireError('scene_hp_cost', reader.offset - 3)
        costs[seat] = value
    return {'scene_hp_costs': costs, 'scene_boss_hp': boss_hp}


def _runtime_players(reader: Reader) -> tuple[list[dict], dict]:
    seats = set()
    players = []
    damage_by_seat = {}
    for _ in range(reader.count(4, 14)):
        # AutoChessBattlePlayerRuntimeInfo's final scalar is bossDamage. Other
        # phases can carry a running or retained value with no final-round claim.
        seat, finished, connection, _, hp, state, _, _, _, damage = reader.read('BBBBhBBBBi')
        if seat not in _SEATS or seat in seats or finished > 1:
            raise WireError('scene_seat', reader.offset - 14)
        seats.add(seat)
        players.append({'seat': seat, 'gameFinished': bool(finished), 'connectionCode': connection,
                        'gameStateCode': state, 'hp': hp})
        if damage >= 0:
            damage_by_seat[seat] = damage
    return players, damage_by_seat


def _scene(reader: Reader) -> dict:
    _, phase, number, force_end = reader.read('bBBq')
    if phase not in _PHASES or not 0 <= number <= 99 or (number == 0 and phase not in (0, 1, 8)):
        raise WireError('scene_scope', reader.offset - 10)
    players, damage = _runtime_players(reader)
    seats = frozenset(row['seat'] for row in players)
    active = frozenset(row['seat'] for row in players if not row['gameFinished'] or row['hp'] > 0)
    scope = {'kind': 'scope', 'phase': phase, 'round': number, 'seats': seats,
             'scene_players': players, 'forceEndTime': force_end}
    if phase in (7, 8) and number > 0 and damage and damage.keys() == seats:
        scope['scene_boss_settlement'] = damage
    if len(reader.data) - reader.offset < 16:
        return scope
    try:
        (scope['scene_pieces'], scope['scene_inventories'], scope['scene_preview'],
         scope['scene_shops']) = _scene_pieces(reader, number)
        report = _scene_report(reader)
    except WireError as error:
        # A report layout change must not invalidate the independently checked scope.
        return {**scope, 'scene_report_error': (str(error), error.offset)}
    return {**scope, **report, 'active_seats': frozenset(active)}


def _full_state(reader: Reader) -> dict:
    mode, stage, boss, hidden = (reader.string() for _ in range(4))
    seed, seat = reader.read('iB')
    if (not re.fullmatch(r'mode_[a-z0-9_]{1,70}', mode) or not re.fullmatch(r'act[0-9]+autochess_[a-z0-9_]+', stage)
            or seat not in _SEATS):
        raise WireError('match_identity', reader.offset)
    reader.skip_strings(reader.count(512, 2))
    accounts = {}
    player_names = {}
    player_bands = {}
    squad_names = []
    for _ in range(reader.count(4)):
        account = reader.take(reader.count(4096))
        player, = reader.read('b')
        if player not in _SEATS or player in accounts:
            raise WireError('match_seat', reader.offset - 1)
        accounts[player] = sha256(account).digest() if account else None
        for _ in range(reader.count(128)):
            chess_id, character_id = reader.string(), reader.string()
            reader.skip_strings(4)
            reader.take(3)
            reader.skip_strings(reader.count(128, 2))
            banned, = reader.read('B')
            if (not banned and re.fullmatch(r'chess_[a-zA-Z0-9_]{1,90}', chess_id)
                    and re.fullmatch(r'char_[a-zA-Z0-9_]{1,90}', character_id)):
                squad_names.append((player, chess_id, character_id))
        player_bands[player] = reader.string()
        player_names[player] = reader.string()
        reader.skip_strings(5)
        reader.take(5)
        reader.skip_strings(1)
        reader.take(1)
        reader.skip_strings(1)
        for _ in range(reader.count(128)):
            reader.skip_strings(1)
            reader.take(reader.count(128, 2) * 2)
    scope = _scene(reader)
    if seat not in accounts:
        raise WireError('self_seat_missing', reader.offset)
    # Session-only roster fingerprint. Account identifiers never enter a snapshot or archive.
    fingerprint = (tuple(sorted(accounts.items())) if all(accounts.values())
                   and len(set(accounts.values())) == len(accounts) else None)
    return {**scope, 'identity': (mode, stage, seed, seat), 'roster_fingerprint': fingerprint,
            'roster_accounts': tuple((seat, digest) for seat, digest in accounts.items() if digest is not None),
            'boss': boss, 'hidden': hidden,
            'scene_squad_names': squad_names, 'player_names': player_names, 'player_bands': player_bands}


def _step(reader: Reader, *, uplink: bool) -> dict:
    sequence, sender = reader.read('iB' if uplink else 'ii')
    if sequence < 0 or (uplink and sender not in _SEATS):
        raise WireError('step_identity', reader.offset)
    rows = []
    for ordinal in range(reader.count(4096, 3)):
        op, = reader.read('B')
        arguments = reader.ids()
        if uplink and op == 3:
            if (len(arguments) != 4 or arguments[0] < 0 or arguments[1] < -1
                    or arguments[2] not in range(4) or arguments[3] not in _SEATS):
                raise WireError('boss_hit', reader.offset)
            rows.append((ordinal, arguments))
        elif not uplink and op == 20:
            if not arguments or len(arguments) % 3 or len(arguments) > 384:
                raise WireError('boss_rank_shape', reader.offset)
            ranks = tuple(zip(arguments[::3], arguments[1::3], arguments[2::3]))
            if any(seat not in _SEATS or item < 0 or damage < 0 for seat, item, damage in ranks):
                raise WireError('boss_rank_item', reader.offset)
            rows.append((ordinal, ranks))
    return {'sequence': sequence, 'sender': sender if uplink else None, 'rows': rows}


def _preview(reader: Reader, *, source='protocol_opening') -> dict:
    rows = []
    for _ in range(reader.count(4096)):
        kind, = reader.read('B')
        enemy = reader.string()
        action, count, number = reader.read('bBB')
        if count and 1 <= number <= 99 and re.fullmatch(r'[a-zA-Z0-9_.-]{1,96}', enemy):
            rows.append({'round': number, 'enemyId': enemy, 'typeCode': kind,
                         'actionIndex': action, 'count': count, 'source': source})
    return {'kind': 'opening', 'rows': rows}


def _self_finish(reader: Reader) -> dict:
    number, = reader.read('B')
    rejoin = reader.boolean()
    normal, tokens = reader.ids(), reader.ids()
    reader.take(reader.count(512, 9) * 9)
    reader.take(reader.count(512, 7) * 7)
    return {'kind': 'self_finish', 'round': number, 'normal': normal, 'tokens': tokens, 'rejoin': rejoin}


def _escaped(reader: Reader) -> dict | None:
    owner, = reader.read('B')
    enemy = reader.string()
    instance, = reader.read('i')
    token, special = reader.boolean(), reader.boolean()
    if owner not in _SEATS or instance <= 0:
        return None
    enemy_id = enemy if re.fullmatch(r'[a-zA-Z0-9_.-]{1,96}', enemy) else None
    return {'owner': owner, 'enemyId': enemy_id, 'instance': instance, 'token': token, 'isSpecial': special}


def _help_finish(reader: Reader) -> dict:
    number, = reader.read('B')
    rejoin = reader.boolean()
    escapes = []
    rejected = 0
    for _ in range(reader.count(2048, 9)):
        row = _escaped(reader)
        if row is None:
            rejected += 1
        else:
            escapes.append(row)
    kills = []
    for _ in range(reader.count(2048, 15)):
        player, = reader.read('B')
        row = _escaped(reader)
        reader.take(5)
        if row is None or player not in _SEATS:
            rejected += 1
        else:
            kills.append({**row, 'killer': player})
    return {'kind': 'help_finish', 'round': number, 'escapes': escapes, 'kills': kills, 'rejoin': rejoin,
            'rejected_rows': rejected}


def decode(direction: str, message: int, body: bytes) -> dict | None:
    reader = Reader(body)
    if (direction, message) in {('up', 1), ('down', 2)}:
        reader.take(12)
        result = {'kind': 'heartbeat'}
    elif direction == 'down' and message == 300:
        return _full_state(reader)
    elif direction == 'down' and message == 302:
        if len(body) < 33:
            raise WireError('scene_size')
        return _scene(reader)
    elif direction == 'down' and message == 310:
        players, _ = _runtime_players(reader)
        result = {'kind': 'player_update', 'players': players}
    elif direction == 'up' and message in (323, 325, 351):
        # All three requests refer to instance IDs. A request alone is never published as an operation.
        if message == 325:
            instance, kind = reader.read('iB')
            if kind > 3:
                return None
            action, category = 'destroy', ('operator', 'equipment', 'trap', 'trap')[kind]
        elif message == 323:
            _, instance = reader.read('ii')
            reader.boolean()
            reader.read('i')
            action, category = 'use', 'equipment'
        else:
            instance, _ = reader.read('iB')
            reader.take(reader.count(4096, 10) * 10)
            action, category = 'use', 'trap'
        if instance < 0:
            return None
        result = {'kind':'preparation_intent', 'action':action, 'itemKind':category, 'instance':instance}
    elif direction == 'up' and message == 341:
        result = {'kind': 'boss_uplink', 'steps': [_step(reader, uplink=True)]}
    elif direction == 'down' and (message == 306 or (message == 354 and body[4:7] == b'\x00\x00\x01')):
        if message == 354:
            reader.take(7)
        number, seat, pieces, inventory, shop = _preparation_pieces(reader)
        if inventory is not None and message == 354:
            inventory['purchaseResult'] = True
        result = {'kind': 'preparation_pieces', 'round': number, 'seat':seat,
                  'rows': pieces, 'inventory':inventory, 'shop':shop}
    elif direction == 'down' and message in (344, 348):
        count = reader.count(512, 10) if message == 344 else 1
        result = {'kind': 'boss_rank', 'steps': [_step(reader, uplink=False) for _ in range(count)]}
    elif direction == 'down' and message == 366:
        seat, code = reader.read('Bh')
        ratios = {7: 20, 8: 50, 9: 80}
        if code not in ratios:
            return None
        reader.skip_strings(reader.count(512, 2))
        reader.take(reader.count(512, 4) * 4)
        if seat not in _SEATS:
            raise WireError('progress_seat', 0)
        result = {'kind': 'progress', 'seat': seat, 'percent': ratios[code]}
    elif direction == 'up' and message in (303, 311, 313):
        result = {303: _preview, 311: _self_finish, 313: _help_finish}[message](reader)
    elif direction == 'up' and message == 367:
        instance, = reader.read('i')
        token = reader.boolean()
        player, _, _ = reader.read('BiB')
        if instance <= 0 or player not in _SEATS:
            raise WireError('assist_identity', reader.offset)
        result = {'kind': 'help_kill', 'instance': instance, 'token': token, 'player': player}
    else:
        return None
    reader.finish()
    return result


@dataclass(frozen=True)
class Frame:
    message: int
    event: dict | None = None
    error: WireError | None = None


class Framer:
    def __init__(self, direction: str):
        self.direction = direction
        self.aligned = False
        self._pending = bytearray()
        self._discard_tail: tuple[int, int] | None = None

    @property
    def pending_bytes(self) -> int:
        return len(self._pending)

    def reset(self) -> None:
        self.aligned = False
        self._pending.clear()
        self._discard_tail = None

    def skip_payload_gap(self, missing: int) -> int | None:
        """Discard one damaged, known business frame at its exact declared boundary."""
        if self.direction != 'down' or not self.aligned:
            return None
        if self._discard_tail:
            message, remaining = self._discard_tail
        else:
            if len(self._pending) < _HEADER.size:
                return None
            length, message = _HEADER.unpack_from(self._pending)
            bounds = _SKIPPABLE_DOWNSTREAM.get(message)
            if not bounds or not bounds[0] <= length <= bounds[1]:
                return None
            remaining = _HEADER.size + length - len(self._pending)
            if message == 310:
                count, remainder = divmod(length - 2, 14)
                prefix = self._pending[_HEADER.size:_HEADER.size + 2]
                if remainder or (len(prefix) == 2 and int.from_bytes(prefix, 'big') != count):
                    return None
        if not 0 < missing <= remaining:
            return None
        self._discard_tail = (message, remaining - missing) if remaining > missing else None
        self._pending.clear()
        return message

    def _later_anchor(self, offset: int) -> int | None:
        # A midstream tail can accidentally resemble an incomplete header.
        data = self._pending
        for match in _RECOVERY[self.direction].finditer(data, offset + 5):
            start = match.start() - 4
            length, message = _HEADER.unpack_from(data, start)
            end = start + _HEADER.size + length
            if not _ANCHORS[self.direction][message] <= length <= _MAX_BODY or end > len(data):
                continue
            try:
                event = decode(self.direction, message, bytes(data[start + _HEADER.size:end]))
            except WireError:
                continue
            if event and (self.direction == 'down' or event.get('rows')
                          or any(step['rows'] for step in event.get('steps', ()))):
                return start
        return None

    def feed(self, chunk: bytes) -> list[Frame]:
        if self._discard_tail:
            message, remaining = self._discard_tail
            skip = min(len(chunk), remaining)
            self._discard_tail = (message, remaining - skip) if remaining > skip else None
            chunk = chunk[skip:]
        self._pending.extend(chunk)
        frames = []
        offset = 0
        data = self._pending
        minima = _ANCHORS[self.direction]
        while len(data) - offset >= _HEADER.size:
            length, message = _HEADER.unpack_from(data, offset)
            if length > _MAX_BODY or not 0 < message < 65536:
                if self.aligned:
                    frames.append(Frame(message, error=WireError('framing_lost')))
                self.aligned = False
                offset += 1
                continue
            if not self.aligned and (message not in minima or length < minima[message]):
                offset += 1
                continue
            end = offset + _HEADER.size + length
            if end > len(data):
                if not self.aligned and (later := self._later_anchor(offset)) is not None:
                    frames.append(Frame(message, error=WireError('framing_resync')))
                    offset = later
                    continue
                break
            try:
                event = decode(self.direction, message, bytes(data[offset + _HEADER.size:end]))
            except WireError as error:
                if not self.aligned:
                    offset += 1
                    continue
                frames.append(Frame(message, error=error))
            else:
                if event is None and not self.aligned:
                    offset += 1
                    continue
                self.aligned = True
                frames.append(Frame(message, event))
            offset = end
        del data[:offset]
        return frames
