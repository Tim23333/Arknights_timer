"""C# declaration order is the verified ordinal source for these resource tables."""
from pathlib import Path

from core.emulator.enemy_health.update_from_unpack import parse_dump
from tools.game_data import sha256_file


ROGUELIKE_CLASSES = (
    'RoguelikeTopicTable', 'RoguelikeTopicBasicData', 'RoguelikeTopicDetail',
    'RoguelikeGameItemData', 'RoguelikeGameChoiceData', 'RoguelikeGameChoiceSceneData',
    'RoguelikeGameZoneData',
)
ROGUELIKE_ITEM_TYPE = 'RoguelikeGameItemType'
ROGUELIKE_NODE_CLASSES = (
    'RoguelikeGameStageData', 'RoguelikeGameNodeTypeData', 'RoguelikeGameNodeSubTypeData',
    'RoguelikeGameConst', 'RoguelikeModule', 'RoguelikeWeatherModuleData',
    'RoguelikeMainWeatherData', 'RoguelikeSubWeatherData',
)


def build_table_schema(dump: Path) -> dict:
    classes, enums = parse_dump(dump)
    result = {}
    for namespace, name in (('Torappu', 'StageData'), ('Torappu', 'AttributesData'),
                            ('', 'EnemyDatabase.AttributesData')):
        fields = classes.get((namespace, name))
        if not fields:
            qualified = f'{namespace}.{name}' if namespace else name
            raise ValueError(f'Missing table schema source: {qualified}')
        aliases = {'S_extraCondition': 'extraCondition', 'S_extraInfo': 'extraInfo'}
        result[name] = [aliases.get(field, field) for field in fields
                        if field not in ('ZERO', 's_fieldMetas') and '__Hotfix' not in field]
    schema = {'schema_version': 1, 'source_sha256': sha256_file(dump), 'classes': result}
    item_types = enums.get(('Torappu', ROGUELIKE_ITEM_TYPE))
    if item_types and all(('Torappu', name) in classes for name in ROGUELIKE_CLASSES):
        result.update({name: classes['Torappu', name] for name in ROGUELIKE_CLASSES})
        result.update({name: classes['Torappu', name] for name in ROGUELIKE_NODE_CLASSES
                       if ('Torappu', name) in classes})
        schema['enums'] = {ROGUELIKE_ITEM_TYPE: item_types}
    return schema
