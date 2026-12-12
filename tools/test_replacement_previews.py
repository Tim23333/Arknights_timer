from copy import deepcopy
import json
from zipfile import ZipFile

import pytest

from tools.build_replacement_previews import (replacement_config, source_version, official_template,
    _overrides, _enemy_binding, deployment_source_version, refresh_deployment)


def test_source_version_rejects_a_different_commit_and_uncommitted_levels(monkeypatch, tmp_path):
    source = 'https://github.com/Kengxxiao/ArknightsGameData/tree/commit-a'
    monkeypatch.setattr('tools.build_replacement_previews.subprocess.check_output', lambda *args, **kwargs: 'commit-b')
    with pytest.raises(ValueError, match='different game data versions'):
        source_version(tmp_path, [source])
    replies = iter(['commit-a', ' M zh_CN/gamedata/levels/level_test.json'])
    monkeypatch.setattr('tools.build_replacement_previews.subprocess.check_output', lambda *args, **kwargs: next(replies))
    with pytest.raises(ValueError, match='uncommitted changes'):
        source_version(tmp_path, [source])
    replies = iter(['commit-a', ''])
    assert source_version(tmp_path, [source]) == source


def test_mixed_domain_provenance_requires_the_exact_roguelike_version(monkeypatch, tmp_path):
    prefix = 'https://github.com/Kengxxiao/ArknightsGameData/tree/'
    monkeypatch.setattr('tools.build_replacement_previews.subprocess.check_output', lambda *args, **kwargs:'old')
    with pytest.raises(ValueError, match='different game data versions'):
        deployment_source_version(tmp_path, {'sources':[prefix+'old',prefix+'new'],'roguelikeSource':prefix+'new'})


def test_scratch_deployment_refresh_preserves_other_domains_and_never_registers(monkeypatch, tmp_path):
    root = tmp_path / 'source'
    levels = root / 'zh_CN/gamedata/levels/obt/roguelike/ro1'
    levels.mkdir(parents=True)
    (levels/'level_test.json').write_text('{}',encoding='utf-8')
    monkeypatch.setattr('tools.build_replacement_previews.subprocess.check_output',lambda *args, **kwargs:'new')
    monkeypatch.setattr('tools.build_replacement_previews.source_version',lambda *args:'source')
    monkeypatch.setattr('tools.build_deployment_pack.stage_names',lambda *args:{})
    monkeypatch.setattr('tools.build_deployment_pack.level',lambda data:{'map':[[0]]})
    def reject(*args):
        raise AssertionError('Scratch generation must not register production resources')
    monkeypatch.setattr('tools.build_deployment_pack.register',reject)
    path = tmp_path/'deployment.zip'
    with ZipFile(path,'w') as archive:
        archive.writestr('stages.json',json.dumps({'sources':['old'],'stages':[
            {'path':'obt/main/level_other','id':'other'},
            {'path':'obt/roguelike/ro1/old','id':'old'}]}))
        archive.writestr('operators.json','{"units":{}}')
        archive.writestr('levels/obt/main/level_other.json','unchanged')
        archive.writestr('levels/obt/roguelike/ro1/old.json','obsolete')
    refresh_deployment(root,path)
    with ZipFile(path) as archive:
        assert archive.read('operators.json') == b'{"units":{}}'
        assert archive.read('levels/obt/main/level_other.json') == b'unchanged'
        assert 'levels/obt/roguelike/ro1/old.json' not in archive.namelist()
        manifest = json.loads(archive.read('stages.json'))
        assert [row['id'] for row in manifest['stages']] == ['other','level_test']
        assert manifest['roguelikeSource'].endswith('/new')


def source_data():
    enemy = {'id': 'enemy', 'useDb': True, 'level': 0, 'overwrittenData': None}
    native = {'enemyDbRefs': [enemy], 'runes': [],
              'mapData': {'map': [[0]], 'tiles': [{'tileKey': 'tile_road', 'heightType': 'LOWLAND',
                                                 'passableMask': 'ALL', 'buildableType': 'MELEE'}]},
              'waves': [{'fragments': [{'actions': [{'actionType': 'SPAWN', 'key': 'enemy', 'count': 1}]}]}]}
    template = {'id': 'stage', 'levelId': 'base',
                'enemies': [{'id': 'enemy', 'prefabKey': 'enemy', 'level': 0, 'overwrittenData': None}],
                'NORMAL': {'groupKey': 'normal', 'permutations': [{'old': 1}]},
                'ELITE': {'groupKey': 'raid', 'permutations': []}, 'elite_mods': [{'targets': ['ALL'], 'mods': []}]}
    return template, native, {'enemy': {'stats': [{'hp': 100}]}}


def test_exact_preview_uses_replacement_waves_and_geometry_without_mutating_the_reference():
    template, native, definitions = source_data()
    replacement = deepcopy(native)
    replacement['mapData']['map'] = [[0, 0]]
    replacement['waves'][0]['fragments'][0]['actions'][0]['count'] = 9
    original = deepcopy(template)
    result = replacement_config(template, native, replacement, 'obt/roguelike/ro4/levelreplacers/level_test', definitions)
    assert result['mapData']['map'] == [[0, 0]]
    assert result['waves'][0]['fragments'][0]['actions'][0]['count'] == 9
    assert result['levelId'].endswith('/level_test') and result['previewOnly'] is True
    assert result['NORMAL']['permutations'] == []
    assert template == original


def test_new_native_modifiers_and_unknown_spawned_definitions_are_rejected():
    template, native, definitions = source_data()
    replacement = deepcopy(native)
    replacement['runes'] = [{'key': 'enemy_attribute_mul', 'blackboard': []}]
    with pytest.raises(ValueError, match='stage modifiers differ'):
        replacement_config(template, native, replacement, 'exact', definitions)
    unavailable = replacement_config(template, native, native, 'exact', {})
    assert unavailable['enemies'] == []
    assert unavailable['previewMissingEnemies']['enemy']['reason'] == 'Enemy definition is unavailable'
    replacement = deepcopy(native)
    replacement['waves'][0]['fragments'][0]['actions'][0]['key'] = 'missing'
    with pytest.raises(ValueError, match='wave references are incomplete'):
        replacement_config(template, native, replacement, 'exact', definitions)


def test_native_hidden_group_rules_replace_the_reference_system_groups():
    template, native, definitions = source_data()
    template['all_mods'] = [{'targets': ['system'], 'mods': [
        {'key': 'level_hidden_group_disable', 'valueStr': 'old'}, {'key': 'other_system_rule'}]}]
    replacement = deepcopy(native)
    replacement['runes'] = [{'key': 'level_hidden_group_enable', 'difficultyMask': 'NORMAL',
                              'blackboard': [{'key': 'key', 'valueStr': 'new'}]}]
    result = replacement_config(template, native, replacement, 'exact', definitions)
    assert result['all_mods'][0]['mods'] == [{'key': 'other_system_rule'}]
    assert result['n_mods'] == [{'targets': ['system'], 'mods': [
        {'key': 'level_hidden_group_enable', 'valueStr': 'new'}]}]


def test_native_enemy_overrides_require_equivalence_and_ignore_only_description_text():
    template, native, definitions = source_data()
    native['enemyDbRefs'][0]['overwrittenData'] = {'description': {'m_value': 'old'}, 'attributes': {'hp': 100}}
    replacement = deepcopy(native)
    replacement['enemyDbRefs'][0]['overwrittenData']['description'] = {'m_value': 'new'}
    assert replacement_config(template, native, replacement, 'exact', definitions)['enemies'] == template['enemies']
    replacement['enemyDbRefs'][0]['useDb'] = False
    replacement['enemyDbRefs'][0]['overwrittenData']['attributes']['hp'] = 200
    unavailable = replacement_config(template, native, replacement, 'exact', definitions)
    assert unavailable['enemies'] == []
    assert 'enemy' in unavailable['previewMissingEnemies']


def test_official_scalar_modifiers_preserve_values_and_reject_restricted_rules():
    rule = {'key':'enemy_attribute_mul', 'difficultyMask':'ALL', 'professionMask':1023,
            'buildableMask':'ALL', 'blackboard':[{'key':'max_hp', 'value':1.3}]}
    stage = {'id':'test','name':'Test','code':'TEST'}
    config = official_template(stage, {'runes':[rule]})
    assert config['all_mods'] == [{'targets':['ALL'], 'mods':[{'key':'hp','value':1.3,'mode':'mul'}]}]
    for changes in [{'professionMask':1}, {'buildableMask':'RANGED'}, {'key':'unknown'}]:
        with pytest.raises(ValueError, match='verified Tomimi reference'):
            official_template(stage, {'runes':[{**rule, **changes}]})


def test_native_scalar_overrides_preserve_units_and_reject_abilities():
    defined = lambda value: {'m_defined':True,'m_value':value}
    assert _overrides({'attributes':{'maxHp':defined(50000),'baseAttackTime':defined(2.5)}}) == {
        'hp':50000,'aspd':2.5}
    with pytest.raises(ValueError, match='attack speed'):
        _overrides({'attributes':{'attackSpeed':defined(120)}})
    with pytest.raises(ValueError, match='abilities'):
        _overrides({'skills':[{'key':'test'}]})


def test_verified_native_references_preserve_custom_abilities_without_guessing():
    template, native, definitions = source_data()
    replacement = deepcopy(native)
    replacement['enemyDbRefs'][0].update(useDb=False,overwrittenData={'skills':[{'key':'custom'}]})
    signature = json.dumps(_enemy_binding(replacement['enemyDbRefs'][0]),sort_keys=True)
    verified = {signature:template['enemies'][0]}
    result = replacement_config(template,native,replacement,'exact',definitions,verified=verified)
    assert result['enemies'] == template['enemies']
    replacement['enemyDbRefs'][0]['overwrittenData']['skills'][0]['key'] = 'different'
    assert replacement_config(template,native,replacement,'exact',definitions,verified=verified)['enemies'] == []
