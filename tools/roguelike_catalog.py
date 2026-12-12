"""Project the original text and item definitions from the selected game-data bundle."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path

from tools.game_data import fingerprint, table_path
from tools.game_update.garrison import GameTable
from tools.game_update.table_schema import ROGUELIKE_CLASSES, ROGUELIKE_ITEM_TYPE, ROGUELIKE_NODE_CLASSES


SPECIAL_ITEM_TYPES = {
    'rogue_1': 'CAPSULE', 'rogue_2': 'DICE_TYPE', 'rogue_3': 'TOTEM',
    'rogue_4': 'FRAGMENT', 'rogue_5': 'COPPER', 'rogue_6': 'SCRAP',
}
TOPIC_DETAIL = 'RoguelikeTopicDetail'
STAGE_DATA = 'RoguelikeGameStageData'
NODE_TYPE = 'RoguelikeGameNodeTypeData'
NODE_SUBTYPE = 'RoguelikeGameNodeSubTypeData'


def _text(table: GameTable, row: int, record: str, keys: tuple[str, ...]) -> dict:
    return {key: value for key in keys if (value := table.field(row, record, key, table.string))}


def _stage_catalog(table: GameTable, detail: int) -> dict:
    stages = {}
    if STAGE_DATA not in table.ordinals:
        return stages
    for stage_id, row in table.records(detail, TOPIC_DETAIL, 'stages').items():
        stage = _text(table, row, STAGE_DATA, ('levelId', 'code', 'name', 'description', 'eliteDesc'))
        replacements = table.field(row, STAGE_DATA, 'levelReplaceIds', table.target)
        if replacements is not None:
            # GetStageFinalLevelId uses the final replacement, when present.
            entries = table.vector(replacements)
            if entries:
                level_id = table.string(table.fb.vector(replacements)[-1])
                if level_id:
                    stage['levelId'] = level_id
                else:
                    stage.pop('levelId', None)
        stage['variant'] = 'elite' if table.field(row, STAGE_DATA, 'isElite', table.integer) else 'normal'
        stages[stage_id] = stage
    return stages


def _node_types(table: GameTable, detail: int) -> tuple[dict, dict]:
    types = {}
    subtypes = {}
    if NODE_TYPE in table.ordinals:
        entries = table.field(detail, TOPIC_DETAIL, 'nodeTypeData', table.target)
        types = {kind: _text(table, row, NODE_TYPE, ('name', 'subName', 'description'))
                 for kind, row in table.rows(entries, table.integer).items()}
    if NODE_SUBTYPE in table.ordinals:
        entries = table.field(detail, TOPIC_DETAIL, 'subTypeData', table.target)
        for row in table.vector(entries):
            kind = table.field(row, NODE_SUBTYPE, 'eventType', table.integer)
            subtype = table.field(row, NODE_SUBTYPE, 'subTypeId', table.integer)
            subtypes.setdefault(kind, {})[subtype] = _text(table, row, NODE_SUBTYPE, ('name', 'description', 'iconId'))
    return types, subtypes


def _game_constants(table: GameTable, detail: int) -> dict:
    record = 'RoguelikeGameConst'
    if record not in table.ordinals or not (row := table.field(detail, TOPIC_DETAIL, 'gameConst', table.target)):
        return {}
    result = _text(table, row, record, ('hideBattleNodeName', 'hideBattleNodeDescription',
                                       'hideNonBattleNodeName', 'hideNonBattleNodeDescription', 'unlockRouteItemId'))
    result['unlockRouteItemCount'] = table.field(row, record, 'unlockRouteItemCount', table.integer)
    return result


def _weather(table: GameTable, module: int | None) -> dict:
    record = 'RoguelikeWeatherModuleData'
    if not module or record not in table.ordinals:
        return {}
    if not (row := table.field(module, 'RoguelikeModule', 'weather', table.target)):
        return {}
    result = {}
    for field, definition in (('mainWeatherData', 'RoguelikeMainWeatherData'),
                              ('subWeatherData', 'RoguelikeSubWeatherData')):
        if definition not in table.ordinals:
            continue
        for key, entry in table.records(row, record, field).items():
            result[key] = _text(table, entry, definition, ('name', 'iconId', 'functionDesc', 'desc'))
    return result


@lru_cache(maxsize=1)
def _read_catalog(path: Path, schema_path: Path, signature: tuple) -> dict:
    schema = json.loads(schema_path.read_bytes())
    table = GameTable(path, {name: schema['classes'][name] for name in (*ROGUELIKE_CLASSES, *ROGUELIKE_NODE_CLASSES)
                            if name in schema['classes']})
    item_types = {value: key for key, value in schema['enums'][ROGUELIKE_ITEM_TYPE].items()}

    root = table.fb.root
    topic_rows = table.records(root, 'RoguelikeTopicTable', 'topics')
    details = table.records(root, 'RoguelikeTopicTable', 'details')
    modules = table.records(root, 'RoguelikeTopicTable', 'modules') if 'RoguelikeModule' in table.ordinals else {}
    if not topic_rows or topic_rows.keys() != details.keys():
        raise ValueError('集成战略主题目录不完整')
    result = {}
    for topic, row in topic_rows.items():
        basic = _text(table, row, 'RoguelikeTopicBasicData', ('id', 'name'))
        if basic.get('id') != topic or not basic.get('name'):
            raise ValueError('集成战略主题标识与目录不符')
        detail = details[topic]
        items = {}
        for item_id, entry in table.records(detail, 'RoguelikeTopicDetail', 'items').items():
            record = 'RoguelikeGameItemData'
            detail_text = _text(table, entry, record, ('name', 'description', 'usage', 'iconId', 'itemIconGroupId'))
            kind = item_types[table.field(entry, record, 'type', table.integer)]
            items[item_id] = {**detail_text, 'type': kind}
        choices = {choice_id: _text(table, entry, 'RoguelikeGameChoiceData', ('title', 'description', 'lockedCoverDesc'))
                   for choice_id, entry in table.records(detail, 'RoguelikeTopicDetail', 'choices').items()}
        scenes = {scene_id: _text(table, entry, 'RoguelikeGameChoiceSceneData', ('title', 'description', 'titleIcon'))
                  for scene_id, entry in table.records(detail, 'RoguelikeTopicDetail', 'choiceScenes').items()}
        zones = {}
        if 'RoguelikeGameZoneData' in schema['classes']:
            zones = {zone_id: _text(table, entry, 'RoguelikeGameZoneData', ('name',))
                     for zone_id, entry in table.records(detail, 'RoguelikeTopicDetail', 'zones').items()}
        types, subtypes = _node_types(table, detail)
        result[topic] = {**basic, 'items': items, 'specialItemType': SPECIAL_ITEM_TYPES.get(topic),
                         'choices': choices, 'scenes': scenes, 'zones': zones,
                         'stages': _stage_catalog(table, detail), 'nodeTypes': types, 'nodeSubTypes': subtypes,
                         'gameConst': _game_constants(table, detail), 'weather': _weather(table, modules.get(topic))}
    return result


def roguelike_catalog(topic: str | None = None, *, resolve=None) -> dict | None:
    path = resolve('tables/roguelike_topic_table.bin') if resolve else table_path('roguelike_topic_table')
    if path is None:
        raise FileNotFoundError('roguelike_topic_table')
    schema = resolve('schemas/table_fields.json') if resolve else path.parent.parent / 'schemas' / 'table_fields.json'
    if schema is None:
        raise FileNotFoundError('table_fields')
    path, schema = path.resolve(), schema.resolve()
    catalog = _read_catalog(path, schema, fingerprint(path, schema))
    if topic is not None:
        return catalog.get(topic)
    return {'topics': [{'id': row['id'], 'name': row['name']} for row in catalog.values()]}
