"""Generate the runtime garrison catalogs from one official resource release."""
from __future__ import annotations

import json
from math import isfinite
from pathlib import Path
from struct import unpack_from

from ark_parser.enemy.extract_enemy_data import FB
from core.emulator.enemy_health.update_from_unpack import parse_dump
from tools.game_data import sha256_file


ACT = 'ActAutoChessData'
TRAINING = 'ActAutoChessTrainingData'
SHARED = 'AutoChessData'
ROOT_TYPES = {'ActivityTable', ACT, TRAINING, SHARED}
POWER_FIELDS = {'hp': ('maxHp', 'enemyMaxHpFactor'), 'attack': ('atk', 'enemyAtkFactor'),
                'defense': ('def', 'enemyDefFactor'), 'resistance': ('magicResistance', 'enemyMagicResistanceFactor')}


class GameTable:
    def __init__(self, path: Path, fields: dict[str, list[str]]):
        self.fb = FB(path)
        self.ordinals = {name: {field: index for index, field in enumerate(names)}
                         for name, names in fields.items()}

    def field(self, pos, record, name, read):
        return read(self.slot(pos, self.ordinals[record][name]))

    def slot(self, pos, index):
        fields = self.fb.table_fields(pos)
        return fields[index] if index < len(fields) else None

    def target(self, slot):
        if slot is None:
            return None
        target = self.fb.target_of(slot)
        if not slot < target < self.fb.size - 4:
            raise ValueError(f'Invalid game table offset at {slot:#x}')
        return target

    def string(self, slot):
        target = self.target(slot)
        if target is None:
            return None
        length = self.fb.u32(target)
        end = target + 4 + length
        if length <= 65536 and end < self.fb.size and self.fb.d[end] == 0:
            text = self.fb.d[target + 4:end].decode('utf-8')
            if all(ord(char) >= 32 or char in '\r\n\t' for char in text):
                return text
        raise ValueError(f'Invalid game table string at {target:#x}')

    def integer(self, slot):
        return self.fb.i32(slot) if slot is not None else 0

    def timestamp(self, slot):
        return unpack_from('<q', self.fb.d, slot)[0] if slot is not None else 0

    def boolean(self, slot):
        return slot is not None and self.fb.d[slot] != 0

    def number(self, slot):
        return self.fb.f32(slot) if slot is not None else 0.0

    def vector(self, pos):
        if pos is None:
            return []
        count = self.fb.u32(pos)
        if pos + 4 + count * 4 > self.fb.size:
            raise ValueError(f'Invalid game table vector at {pos:#x}')
        return [self.target(slot) for slot in self.fb.vector(pos)]

    def rows(self, pos, key=None):
        read_key = key or self.string
        result = {}
        for entry in self.vector(pos):
            name = read_key(self.slot(entry, 0))
            target = self.target(self.slot(entry, 1))
            if name is None or target is None or name in result:
                raise ValueError(f'Invalid or duplicate game table key: {name!r}')
            result[name] = target
        return result

    def records(self, pos, record, name):
        return self.rows(self.field(pos, record, name, self.target))


class ActivityTable(GameTable):
    def __init__(self, path: Path, dump: Path):
        classes, self.enums = parse_dump(dump)
        super().__init__(path, {name: fields for (ns, name), fields in classes.items()
                               if name.partition('.')[0] in ROOT_TYPES
                               and ns == ('Torappu' if name in ROOT_TYPES else '')})


def active_season(table, at):
    root = table.fb.root
    shared = table.field(root, 'ActivityTable', 'autoChessData', table.target)
    detail = table.field(root, 'ActivityTable', 'activity', table.target)
    activities = table.records(detail, 'ActivityTable.ActivityDetailTable', 'defaultAutoChessData')
    season = table.enums['Torappu', 'AutoChessPeriodType']['SEASON']
    info = SHARED + '.AutoChessVersionInfoData'
    active = []
    for version, row in table.records(shared, SHARED, 'versionInfoDict').items():
        start = table.field(row, info, 'startTime', table.timestamp)
        end = table.field(row, info, 'endTime', table.timestamp)
        if table.field(row, info, 'periodType', table.integer) == season and start <= at <= end:
            activity = table.field(row, info, 'activityId', table.string)
            if table.field(row, info, 'versionId', table.string) != version:
                raise ValueError(f'Garrison version key does not match its record: {version}')
            active.append((activity, version, start, end))
    if len(active) != 1:
        raise ValueError(f'Expected one active official garrison season, found {active}')
    activity, version, start, end = active[0]
    return shared, table.rows(activities[activity])[version], activity, version, start, end


def mode_catalogs(table, current, training, shared):
    training_consts = table.field(training, TRAINING, 'trainingConstData', table.target)
    training_mode = table.field(training_consts, TRAINING + '.TrainingConstData', 'trainingModeId', table.string)
    modes = {mode: 'training' if mode == training_mode else 'season'
             for mode in table.records(current, ACT, 'modeDataDict')}
    shops = {}
    rounds = {}
    boss_flags = {name: table.field(pos, ACT + '.ActAutochessBossEntry', 'isHidingBoss', table.boolean)
                  for name, pos in table.records(current, ACT, 'bossInfoDict').items()}
    for branch, pos, record in [('season', current, ACT), ('training', training, TRAINING)]:
        levels = table.records(pos, record, 'shopLevelDataDict')
        battles = table.records(pos, record, 'battleDataDict')
        for mode, kind in modes.items():
            if kind != branch:
                continue
            shop_type = ACT + '.ActAutoChessShopLevelData'
            shops[mode] = {str(level): sum(table.field(row, shop_type, field, table.integer)
                                           for field in ('charChessCount', 'itemCount'))
                           for level, row in table.rows(levels[mode], table.integer).items()}
            schedule = {}
            for index, rows in table.rows(battles[mode], table.integer).items():
                bosses = [table.field(row, ACT + '.ActAutoChessBattleData', 'bossId', table.string)
                          for row in table.vector(rows)]
                for boss in filter(None, bosses):
                    event = 'hidden' if boss_flags[boss] else 'boss'
                    if schedule.setdefault(event, index) != index:
                        raise ValueError(f'Multiple {event} rounds in {mode}')
            rounds[mode] = schedule
    if not modes or training_mode not in modes or set(shops) != modes.keys() or any(
            'boss' not in rounds[mode] or not shops[mode] or
            any(not 0 < size <= 16 for size in shops[mode].values()) for mode in modes):
        raise ValueError('Incomplete garrison mode, shop or battle data')

    bosses = {}
    boss_type = SHARED + '.AutoChessBossInfoData'
    for key, row in table.records(shared, SHARED, 'bossInfoDict').items():
        enemy = table.field(row, boss_type, 'enemyId', table.string)
        handbook = table.field(row, boss_type, 'handbookEnemyId', table.string)
        if not enemy:
            raise ValueError(f'Missing enemy for garrison boss {key}')
        bosses[key] = {'enemyId': enemy}
        if handbook and handbook != enemy:
            bosses[key]['handbookEnemyId'] = handbook
    names = {key: table.field(row, SHARED + '.AutoChessBandData', 'bandName', table.string)
             for key, row in table.records(shared, SHARED, 'bandDataDict').items()}
    if not bosses or not names or not all(names.values()):
        raise ValueError('Incomplete garrison bosses or strategy names')
    return modes, {'bossEnemies': bosses, 'battleRounds': rounds, 'shopSlots': shops, 'strategyNames': names}


def enemy_power(table, shared, database):
    constants = table.field(shared, SHARED, 'constData', table.target)
    weights = {key: table.field(constants, SHARED + '.AutoChessConstData', weight, table.number)
               for key, (_, weight) in POWER_FIELDS.items()}
    templates, tokens = {}, {}
    record = SHARED + '.AutoChessRandomEnemyAttributeData'
    for key, row in table.records(shared, SHARED, 'randomEnemyAttributeDict').items():
        level = table.field(row, record, 'level', table.integer)
        token = table.field(row, record, 'extraEnemyIdentifier', table.integer)
        factor = table.field(row, record, 'enemyBattleEffectivenessFactor', table.number)
        if not isfinite(factor) or factor <= 0 or key != table.field(row, record, 'enemyKey', table.string):
            raise ValueError(f'Invalid garrison enemy registration: {key}')
        if token > 0:
            if str(token) in tokens:
                raise ValueError(f'Duplicate garrison enemy token: {token}')
            tokens[str(token)] = key
        attrs = dict.fromkeys(POWER_FIELDS, 0)
        name = None
        for variant in database[key]:
            if (variant['level'] or 0) > level:
                continue
            data = variant['data']
            name = data['name'] or name
            values = data['attributes'] or {}
            for field, (attribute, _) in POWER_FIELDS.items():
                if values.get(attribute) is not None:
                    attrs[field] = values[attribute]
        if not name:
            raise ValueError(f'Missing garrison enemy name at level {level}: {key}')
        templates[key] = {**attrs, 'name': name, 'level': level, 'factor': factor}
    if not templates or not all(isfinite(weight) and weight > 0 for weight in weights.values()):
        raise ValueError('Incomplete garrison combat power data')
    return {'weights': weights, 'templates': templates, 'tokens': tokens,
            'counts': {'templates': len(templates), 'tokens': len(tokens)}}


def chess_catalogs(table, pos, record, characters):
    templates, recipes, items = {}, {}, {}
    for collection, row_type in [('charChessDataDict', 'ActAutoChessCharChessData'),
                                 ('trapChessDataDict', 'ActAutoChessTrapChessData')]:
        for chess, row in table.records(pos, record, collection).items():
            type_name = ACT + '.' + row_type
            identifier = str(table.field(row, type_name, 'identifier', table.integer))
            if identifier in templates or chess != table.field(row, type_name, 'chessId', table.string):
                raise ValueError(f'Invalid or duplicate garrison chess template: {chess} ({identifier})')
            templates[identifier] = chess
            target = table.field(row, type_name, 'upgradeChessId', table.string)
            if target:
                count = table.field(row, type_name, 'upgradeNum', table.integer)
                if count not in (2, 3) or target in recipes:
                    raise ValueError(f'Invalid garrison chess upgrade: {chess} to {target}')
                recipes[target] = {'material': chess, 'count': count}
            if collection == 'trapChessDataDict':
                icon = table.field(row, type_name, 'charId', table.string)
                items[chess] = {'name': characters[icon]['name'], 'iconId': icon}
    if not templates or not recipes or not recipes.keys() <= set(templates.values()):
        raise ValueError(f'Incomplete garrison chess templates: {record}')

    preset = table.enums['Torappu', 'AutoChessChessType']['PRESET']
    shop = ACT + '.ActAutoChessCharShopChessData'
    for chess, row in table.records(pos, record, 'charShopChessDatas').items():
        if table.field(row, shop, 'chessType', table.integer) != preset:
            continue
        character = table.field(row, shop, 'charId', table.string)
        golden = table.field(row, shop, 'goldenChessId', table.string)
        item = {'name': characters[character]['name'], 'characterId': character}
        items[chess] = items[golden] = item
    return {'templates': templates, 'recipes': recipes}, items


def build_garrison_catalogs(tables: Path, catalogs: Path, dump: Path, resource_version: str, at: int):
    activity_table = tables / 'activity_table.bin'
    table = ActivityTable(activity_table, dump)
    shared, current, activity, version, start, end = active_season(table, at)
    training = table.field(current, ACT, 'trainingData', table.target)
    modes, basics = mode_catalogs(table, current, training, shared)
    database = json.loads((catalogs / 'enemy_database.json').read_bytes())
    characters = json.loads((catalogs / 'characters.json').read_bytes())
    source_hashes = {key: sha256_file(path) for key, path in {
        'activityTable': activity_table, 'enemyDatabase': tables / 'enemy_database.bin',
        'characterTable': tables / 'character_table.bin', 'schemaDump': dump}.items()}
    power = enemy_power(table, shared, database)
    season_ops, season_items = chess_catalogs(table, current, ACT, characters)
    training_ops, training_items = chess_catalogs(table, training, TRAINING, characters)
    return {
        'garrison': {'activity': activity, 'resourceVersion': resource_version, **basics},
        'garrison_enemy_power': {'schemaVersion': 1, 'activityId': activity, 'season': version,
                                 'resourceVersion': resource_version, 'sourceHashes': {key: source_hashes[key]
                                     for key in ('activityTable', 'enemyDatabase')}, **power},
        'garrison_operations': {'activity': activity, 'version': version, 'modes': modes,
                                'season': season_ops, 'training': training_ops},
        'garrison_shop_images': {'version': 1, 'season': f'{activity}/{version}', 'shopCatalog': {
            'activity': activity, 'modes': modes, 'items': {'season': season_items, 'training': training_items}}},
    }, {'activity': activity, 'season': version, 'starts_at': start, 'ends_at': end,
        'resource_data_version': resource_version, 'source_sha256': source_hashes}
