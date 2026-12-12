"""Supplement Tomimi previews with exact, locally versioned replacement levels."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.services.deployment_pack import DeploymentPack
from backend.app.services.stage_simulator import StageSimulatorPack, simulator_stage_entry


_GROUP_RULES = {'level_hidden_group_enable', 'level_hidden_group_disable'}
# These rules affect the environment, placement or allied units, not the enemy
# base attributes returned by this preview (the original Tomimi has the same scope).
_NON_ATTRIBUTE_RULES = {'env_system_new', 'env_gbuff_new_with_verify', 'global_forbid_location',
                        'char_attribute_mul', 'char_skill_cd_mul', 'char_skill_blackb_mul'}
_HEIGHT = {'LOWLAND': 0, 'HIGHLAND': 1}
_BUILDABLE = {'NONE': 0, 'MELEE': 1, 'RANGED': 2, 'ALL': 3}
_PASSABLE = {'NONE': 0, 'FLY_ONLY': 1, 'WALK_ONLY': 2, 'ALL': 3}
_ATTRIBUTES = {'maxHp': 'hp', 'atk': 'atk', 'def': 'def', 'magicResistance': 'res',
               'moveSpeed': 'ms', 'baseAttackTime': 'aspd', 'massLevel': 'weight',
               'epDamageResistance': 'epDamageResistance', 'epResistance': 'epResistance'}


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8-sig'))


def _enemy_binding(reference: dict) -> dict:
    binding = deepcopy(reference)
    # Enemy descriptions do not contribute to the numerical configuration.
    if binding.get('overwrittenData'):
        binding['overwrittenData'].pop('description', None)
    return binding


def verified_references(pack, bound, levels: Path) -> dict:
    """Reuse overrides only for byte-equivalent native numerical definitions."""
    references = {}
    conflicts = set()
    for entry, binding in bound:
        path = binding.get('levelPath')
        if not path or not (file := levels / (path + '.json')).is_file():
            continue
        native = {row['id']: row for row in _json(file)['enemyDbRefs']}
        for reference in pack._config(entry)['enemies']:
            if reference['id'] not in native:
                continue
            signature = json.dumps(_enemy_binding(native[reference['id']]), sort_keys=True)
            value = {key: deepcopy(reference.get(key)) for key in ('id','prefabKey','level','overwrittenData')}
            if signature in references and references[signature] != value:
                conflicts.add(signature)
            references[signature] = value
    return {key: value for key, value in references.items() if key not in conflicts}


def source_version(gamedata: Path, expected: list[str]) -> str:
    commit = subprocess.check_output(['git', '-C', str(gamedata), 'rev-parse', 'HEAD'], text=True).strip()
    source = f'https://github.com/Kengxxiao/ArknightsGameData/tree/{commit}'
    if source not in expected:
        raise ValueError('Replacement levels and deployment pack use different game data versions')
    dirty = subprocess.check_output(['git', '-C', str(gamedata), 'status', '--porcelain',
                                     '--untracked-files=all', '--', 'zh_CN/gamedata/levels',
                                     'zh_CN/gamedata/excel/enemy_handbook_table.json',
                                     'zh_CN/gamedata/excel/roguelike_topic_table.json',
                                     'zh_CN/gamedata/excel/stage_table.json'], text=True)
    if dirty.strip():
        raise ValueError('Replacement source levels contain uncommitted changes')
    return source


def deployment_source_version(gamedata: Path, manifest: dict) -> str:
    # Other domains can retain an older provenance after a themed-only refresh.
    source = manifest.get('roguelikeSource')
    return source_version(gamedata, [source] if source else manifest['sources'])


def refresh_deployment(gamedata: Path, path: Path) -> None:
    """Refresh only themed levels; preserve the operator atlas and other stages."""
    from tools.build_deployment_pack import level, stage_names, write_member
    commit = subprocess.check_output(['git', '-C', str(gamedata), 'rev-parse', 'HEAD'], text=True).strip()
    source = f'https://github.com/Kengxxiao/ArknightsGameData/tree/{commit}'
    source_version(gamedata, [source])
    levels = gamedata / 'zh_CN/gamedata/levels'
    names = stage_names(gamedata / 'zh_CN/gamedata/excel')
    with ZipFile(path) as archive, TemporaryDirectory(prefix='rogue-deployment-') as temporary:
        manifest = json.loads(archive.read('stages.json'))
        stages = [row for row in manifest['stages'] if not row['path'].startswith('obt/roguelike/')]
        partial = Path(temporary) / 'deployment.zip'
        with ZipFile(partial, 'w') as target:
            for member in archive.infolist():
                if member.filename != 'stages.json' and not member.filename.startswith('levels/obt/roguelike/'):
                    target.writestr(member, archive.read(member))
            for file in sorted((levels / 'obt/roguelike').rglob('level_*.json')):
                data = level(_json(file))
                if not data:
                    continue
                key = file.relative_to(levels).with_suffix('').as_posix().lower()
                aliases = names.get(key, [])
                metadata = aliases[0][1] if aliases else {}
                stages.append({'path': key, 'id': aliases[0][0] if aliases else file.stem,
                               'aliases': [item for item, _ in aliases[1:]],
                               'name': metadata.get('name') or file.stem, 'code': metadata.get('code') or ''})
                write_member(target, f'levels/{key}.json', data)
            sources = list(dict.fromkeys([source, *manifest['sources']]))
            write_member(target, 'stages.json', {**manifest, 'sources': sources,
                                                'roguelikeSource': source, 'stages': stages})
        archive.close()
        partial.replace(path)


def _overrides(data: dict) -> dict:
    if data.get('talentBlackboard') or data.get('skills') or data.get('spData'):
        raise ValueError('Enemy abilities require a verified Tomimi reference')
    speed = data.get('attributes', {}).get('attackSpeed') or {}
    if speed.get('m_defined') and speed['m_value'] != 100:
        raise ValueError('Enemy attack speed override requires a verified reference')
    result = {mapped: value['m_value'] for key, mapped in _ATTRIBUTES.items()
              if (value := data.get('attributes', {}).get(key) or {}).get('m_defined')}
    for key, mapped in [('rangeRadius', 'range'), ('lifePointReduce', 'lifepoint'), ('levelType', 'levelType')]:
        if (value := data.get(key) or {}).get('m_defined'):
            if key == 'levelType' and value['m_value'] != 'NORMAL':
                raise ValueError('Enemy type override requires a verified reference')
            result[mapped] = value['m_value']
    return result


def official_template(stage: dict, native: dict) -> dict:
    """Compile the supported scalar rules of a new official level for stat preview."""
    result = {'id': stage['id'], 'name_zh': stage['name'], 'code': stage['code'],
              'enemies': [], 'tags': [], 'traps': [], 'token_cards': [], 'systems': {}, 'sp_terrain': []}
    for mask, field in [('NORMAL', 'n_mods'), ('FOUR_STAR', 'elite_mods'), ('ALL', 'all_mods')]:
        groups = []
        for rule in native.get('runes') or []:
            if rule['key'] in _GROUP_RULES | _NON_ATTRIBUTE_RULES or rule.get('difficultyMask') != mask:
                continue
            if (rule['key'] not in ('enemy_attribute_mul', 'enemy_attribute_add')
                    or rule.get('professionMask') != 1023 or rule.get('buildableMask') != 'ALL'):
                raise ValueError('Official level modifiers require a verified Tomimi reference')
            names = {'max_hp': 'hp', 'atk': 'atk', 'def': 'def', 'magic_resistance': 'res', 'move_speed': 'ms'}
            mods = []
            for item in rule['blackboard']:
                if item['key'] not in names:
                    raise ValueError('Official level attribute modifier is unsupported')
                mods.append({'key': names[item['key']], 'value': item['value'],
                             'mode': 'mul' if rule['key'].endswith('_mul') else 'add'})
            groups.append({'targets': ['ALL'], 'mods': mods})
        result[field] = groups or None
    return result


def replacement_config(template: dict, original: dict, replacement: dict, path: str,
                       enemies: dict, enemy_names: dict | None = None,
                       verified: dict | None = None) -> dict:
    """Reuse stage modifiers only after comparing their native source rules."""
    numerical_rules = lambda data: [rule for rule in data.get('runes') or []
                                    if rule['key'] not in _GROUP_RULES | _NON_ATTRIBUTE_RULES]
    if numerical_rules(original) != numerical_rules(replacement):
        raise ValueError(f'Replacement stage modifiers differ from their reference: {path}')
    original_refs = {row['id']: row for row in original['enemyDbRefs']}
    templates = {row['id']: row for row in template['enemies']}
    fragments = [fragment for wave in replacement['waves'] for fragment in wave['fragments']]
    fragments.extend(fragment for branch in (replacement.get('branches') or {}).values() for fragment in branch['phases'])
    needed = {action['key'] for fragment in fragments for action in fragment['actions']
              if action.get('actionType') == 'SPAWN' and action.get('key')}
    needed.update((template.get('elite_runes') or {}).get('enemy_replace', {}).values())
    references = []
    missing = {}
    for row in replacement['enemyDbRefs']:
        key = row['id']
        if key not in needed:
            continue
        known = templates.get(key)
        equivalent = (verified or {}).get(json.dumps(_enemy_binding(row), sort_keys=True))
        if known and _enemy_binding(row) == _enemy_binding(original_refs.get(key, {})):
            reference = deepcopy(known)
        elif equivalent:
            reference = deepcopy(equivalent)
        elif row.get('useDb'):
            try:
                reference = {'id': key, 'prefabKey': key, 'level': row['level'],
                             'overwrittenData': _overrides(row.get('overwrittenData') or {}) or None}
            except ValueError as error:
                missing[key] = {'name': (enemy_names or {}).get(key, key), 'reason': str(error)}
                continue
        else:
            name = ((row.get('overwrittenData') or {}).get('name') or {})
            label = name['m_value'] if name.get('m_defined') else (enemy_names or {}).get(key, key)
            missing[key] = {'name': label, 'reason': 'Enemy override requires a verified Tomimi reference'}
            continue
        prefab = (row.get('overwrittenData') or {}).get('prefabKey') or {}
        expected_prefab = prefab['m_value'] if prefab.get('m_defined') else key
        if reference['level'] != row['level'] or reference['prefabKey'] != expected_prefab:
            raise ValueError(f'Replacement enemy level or prefab differs from its reference: {path}: {key}')
        for field in ('min_count', 'max_count', 'elite_min_count', 'elite_max_count'):
            reference.pop(field, None)
        definition = enemies.get(reference['prefabKey'])
        if not definition or not 0 <= reference['level'] < len(definition['stats']):
            missing[key] = {'name': (enemy_names or {}).get(key, key), 'reason': 'Enemy definition is unavailable'}
            continue
        references.append(reference)
    if needed - {row['id'] for row in references} - missing.keys():
        raise ValueError(f'Replacement wave references are incomplete: {path}')

    config = deepcopy(template)
    config.update(levelId=path, enemies=references, previewOnly=True,
                  previewMissingEnemies=missing,
                  waves=deepcopy(replacement['waves']), routes=deepcopy(replacement.get('routes') or []),
                  extra_routes=deepcopy(replacement.get('extraRoutes') or []),
                  branches=deepcopy(replacement.get('branches') or {}), bonus=None)
    board = replacement['mapData']
    config['mapData'] = {'map': board['map'], 'tiles': [
        [tile['tileKey'], _HEIGHT[tile['heightType']], _PASSABLE[tile['passableMask']],
         tile.get('blackboard'), _BUILDABLE[tile['buildableType']]] for tile in board['tiles']]}
    for variant in ('NORMAL', 'ELITE'):
        config[variant] = {**(config.get(variant) or {}), 'permutations': [], 'max_permutations': 0}
    for mask, field in (('NORMAL', 'n_mods'), ('FOUR_STAR', 'elite_mods'), ('ALL', 'all_mods')):
        effects = deepcopy(config.get(field) or [])
        for effect in effects:
            if 'system' in effect.get('targets', []):
                effect['mods'] = [mod for mod in effect.get('mods', []) if mod['key'] not in _GROUP_RULES]
        groups = [{'key': rule['key'], 'valueStr': item['valueStr']}
                  for rule in replacement.get('runes') or []
                  if rule['key'] in _GROUP_RULES and rule.get('difficultyMask') == mask
                  for item in rule['blackboard'] if item['key'] == 'key' and item.get('valueStr')]
        if groups:
            effects.append({'targets': ['system'], 'mods': groups})
        config[field] = effects or None
    return config


def build(source: Path, deployment: Path, gamedata: Path, output: Path) -> int:
    levels = gamedata / 'zh_CN/gamedata/levels'
    with ZipFile(source) as archive, ZipFile(deployment) as boards:
        pack, deck = StageSimulatorPack(source), DeploymentPack(deployment)
        # The open archive handles have one owner, including on conversion failure.
        pack.__dict__['archive'], deck.__dict__['archive'] = archive, boards
        game_source = deployment_source_version(gamedata, json.loads(deck.read('stages.json')))
        manifest = pack.manifest
        prior_files = {row['file'] for row in manifest['stages'] if row.get('previewOnly')}
        entries = [row for row in manifest['stages'] if not row.get('previewOnly')]
        bound = [(row, simulator_stage_entry(row, deck)) for row in entries]
        verified = verified_references(pack, bound, levels)
        paths = {binding.get('levelPath') for _, binding in bound}
        generated = {}
        unavailable = {}
        patched = {}
        for entry, binding in bound:
            if not binding.get('levelPath') or not any(re.match(r'ro[1-6]_e_', key)
                                                       for key in binding.get('stageIds', [])):
                continue
            config = pack._config(entry)
            if config.get('elite_mods') is not None or not config.get('ELITE'):
                continue
            native = _json(levels / (binding['levelPath'] + '.json'))
            if any(rule.get('difficultyMask') == 'FOUR_STAR' for rule in native.get('runes') or []):
                raise ValueError('An elite stage is missing its native modifier conversion')
            # Some official elite IDs intentionally have no extra rules. An
            # explicit empty list enables the elite wave selection without buffs.
            body = patched.setdefault(entry['file'], pack.json('stages/' + entry['file']))
            target = body['data'][entry['row']] if 'data' in body else body
            target['elite_mods'] = []
        handbook = _json(gamedata / 'zh_CN/gamedata/excel/enemy_handbook_table.json')
        enemy_names = {key: row['name'] for key, row in handbook['enemyData'].items() if row.get('name')}
        for path, stage in deck.stages.items():
            if '/roguelike/' not in path or path in paths:
                continue
            ids = {stage['id'], *stage['aliases']}
            candidates = [(row, binding) for row, binding in bound if ids.intersection(binding.get('stageIds', []))]
            if not candidates:
                # DLC maps can inherit verified attribute rules from their base
                # stage, while their terrain and spawn data always remain exact.
                base = re.sub(r'_dlc\d+$', '', path.rsplit('/', 1)[-1])
                candidates = [(row, binding) for row, binding in bound
                              if binding.get('levelPath', '').rsplit('/', 1)[-1] == base]
            replacement = _json(levels / (path + '.json'))
            try:
                if candidates:
                    # A standalone member is the stable choice for grouped duplicate entries.
                    candidates.sort(key=lambda pair: pair[0]['row'])
                    entry, binding = candidates[0]
                    original = _json(levels / (binding['levelPath'] + '.json'))
                    template = pack._config(entry)
                else:
                    original = replacement
                    template = official_template(stage, replacement)
                config = replacement_config(template, original, replacement, path, pack.enemies, enemy_names, verified)
            except ValueError as error:
                unavailable[path] = str(error)
                continue
            filename = path.rsplit('/', 1)[-1] + '.json'
            if filename in {row['file'] for row in entries}:
                raise ValueError(f'Replacement preview filename collides: {filename}')
            generated[filename] = config
            entries.append({'file': filename, 'row': 0, 'id': config['id'], 'levelId': path,
                            'levelPath': path, 'name': stage['name'], 'code': stage['code'], 'previewOnly': True})
        manifest = {**manifest, 'stages': entries, 'replacementPreviews': {
            'source': game_source, 'count': len(generated), 'unavailable': unavailable}}
        with TemporaryDirectory(prefix='replacement-previews-') as temporary:
            partial = Path(temporary) / 'tomimi.zip'
            with ZipFile(partial, 'w') as target:
                for member in archive.infolist():
                    if member.filename == 'manifest.json' or member.filename in {
                            'stages/' + name for name in prior_files | patched.keys()}:
                        continue
                    target.writestr(member, archive.read(member))
                records = {'manifest.json': manifest}
                records.update(('stages/' + key, value) for key, value in patched.items())
                records.update(('stages/' + key, value) for key, value in generated.items())
                for name, value in records.items():
                    target.writestr(ZipInfo(name), json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False),
                                    compress_type=ZIP_DEFLATED)
            output.parent.mkdir(parents=True, exist_ok=True)
            archive.close()
            boards.close()
            partial.replace(output)
    return len(generated)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--deployment', type=Path, required=True)
    parser.add_argument('--gamedata', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--refresh-deployment', action='store_true')
    arguments = parser.parse_args()
    if arguments.refresh_deployment:
        refresh_deployment(arguments.gamedata, arguments.deployment)
        if arguments.deployment.resolve() == Path(__file__).resolve().parents[1] / 'resources/simulator/deployment.zip':
            from tools.build_deployment_pack import register
            with ZipFile(arguments.deployment) as archive:
                sources = json.loads(archive.read('stages.json'))['sources']
            register({'simulator/deployment.zip': arguments.deployment}, sources)
    print(build(arguments.source, arguments.deployment, arguments.gamedata, arguments.output))
