"""Enemy preview descriptions from the packaged game catalogues."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re

from .game_data import catalog_path, load_catalog


_ENEMY_ID = re.compile(r'enemy_[a-z0-9_]{1,75}')
_MARKUP = re.compile(r'</>|<[\$@][^<>]*>')


def _text(value: object) -> str:
    return _MARKUP.sub('', value).strip() if isinstance(value, str) else ''


@lru_cache(maxsize=2)
def _catalogue(name: str, path: Path, modified: int) -> dict:
    return load_catalog(name) or {}


def _lookup(name: str, enemy_id: str, default):
    path = catalog_path(name)
    if path is None:
        return default
    return _catalogue(name, path, path.stat().st_mtime_ns).get(enemy_id, default)


def enemy_preview_details(enemy_id: str, catalog=None) -> dict | None:
    if not isinstance(enemy_id, str) or not _ENEMY_ID.fullmatch(enemy_id):
        return None
    handbook = ((catalog('enemy_handbook') or {}).get(enemy_id, {}) if catalog
                else _lookup('enemy_handbook', enemy_id, {}))
    entries = ((catalog('enemy_database') or {}).get(enemy_id, []) if catalog
               else _lookup('enemy_database', enemy_id, []))
    if not handbook and not entries:
        return None
    # These index keys are the normalized enemy_handbook catalogue contract.
    traits = list(dict.fromkeys(value for item in handbook.get('13', ())
                               if isinstance(item, dict) and (value := _text(item.get('0')))))
    levels = []
    for row in entries:
        data = row.get('data') or {}
        skills = []
        for skill in data.get('skills') or ():
            identifier = _text(skill.get('prefabKey'))
            if not identifier:
                continue
            skills.append({'id': identifier, 'name': _text(skill.get('name')),
                           'description': _text(skill.get('description')),
                           'cooldown': skill.get('cooldown'), 'initialCooldown': skill.get('initCooldown'),
                           'spCost': skill.get('spCost')})
        levels.append({'level': row.get('level'), 'description': _text(data.get('description')), 'skills': skills})
    name = _text(handbook.get('4')) or _text((entries[0].get('data') or {}).get('name') if entries else None)
    return {'id': enemy_id, 'name': name, 'code': _text(handbook.get('1')),
            'description': _text(handbook.get('6')), 'traits': traits, 'levels': levels}
