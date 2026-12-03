"""C# declaration order is the verified ordinal source for these resource tables."""
from pathlib import Path

from tools.enemy_health.update_from_unpack import parse_dump
from tools.game_data import sha256_file


def build_table_schema(dump: Path) -> dict:
    classes, _ = parse_dump(dump)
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
    return {'schema_version': 1, 'source_sha256': sha256_file(dump), 'classes': result}
