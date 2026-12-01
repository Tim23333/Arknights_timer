"""Compute report power from a versioned activity catalog."""
from functools import lru_cache
import json
import logging
from math import isfinite
from struct import pack, unpack

from tools.game_data import catalog_path


_ATTRIBUTES = ('hp', 'attack', 'defense', 'resistance')


def single_precision(value: float) -> float:
    return unpack('<f', pack('<f', value))[0]


@lru_cache(maxsize=1)
def load_power_catalog() -> dict:
    try:
        path = catalog_path('garrison_enemy_power')
        if path is None:
            return {}
        catalog = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(catalog, dict):
            raise ValueError('战力目录必须为对象')
        weights = catalog.get('weights')
        templates = catalog.get('templates')
        if (catalog.get('schemaVersion') == 1 and isinstance(templates, dict) and isinstance(weights, dict)
                and all(_number(weights.get(key), 0, 1000) for key in _ATTRIBUTES)):
            return {**catalog, 'templates': {
                key: row for key, row in templates.items() if isinstance(row, dict)
                and all(_number(row.get(field), -1000, 1_000_000_000) for field in _ATTRIBUTES)
                and _number(row.get('factor'), 0.000001, 1_000_000_000)
            }}
        raise ValueError('战力目录格式无效')
    except (OSError, ValueError, RecursionError) as error:
        logging.getLogger(__name__).warning('卫戍战力目录读取失败', exc_info=True,
            extra={'evt': 'garrison.power.catalog', 'code': 'STORAGE.READ_FAILED' if isinstance(error, OSError)
                   else 'CONTRACT.SCHEMA_INVALID'})
        return {}


def _number(value: object, minimum: float, maximum: float) -> bool:
    return type(value) in (int, float) and minimum <= value <= maximum and isfinite(value)


def wave_power(template: dict, weights: dict, count: int) -> float | None:
    if not template or not weights:
        return None
    raw = single_precision(template['hp'] * weights['hp'] + template['attack'] * weights['attack'])
    raw = single_precision(raw + template['defense'] * weights['defense'])
    raw = single_precision(raw + template['resistance'] * weights['resistance'])
    return single_precision(single_precision(raw * count) / template['factor']) if raw >= 0 else None
