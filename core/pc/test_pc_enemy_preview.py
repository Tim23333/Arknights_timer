"""Regression coverage for preview data that must remain distinct from live stats."""

import struct
from types import SimpleNamespace

from tools.enemy_preview_details import enemy_preview_details
from core.pc.pc_enemy_preview import _preset_stats, project_preview, retain_observations


def test_preprocessed_preset_keeps_zero_and_leaves_uninitialized_fields_absent():
    raw = bytearray(0xBC)
    for i, value, initialized in ((0, 8000, True), (1, 400, False), (2, 0, True)):
        struct.pack_into('<II?', raw, i * 0x14, 0x7654, value ^ 0x7654, initialized)
    memory = SimpleNamespace(expect=lambda *_: None, read=lambda *_: bytes(raw))
    assert _preset_stats(memory, 0x10000, (True, True, True, False, False, False, False)) == {
        'hp': 8000, 'def': 0}


def test_preview_respects_queue_and_stat_visibility_independently():
    payload = {
        'meta': {'sourceFrame': 10},
        'enemies': [{'key': 'enemy_a', 'name': 'enemy', 'stats': {'hp': 0, 'atk': 15}}],
        'actions': [{'condition': 'conditional'}, {'condition': 'confirmed', 'time': 5}],
        'observed': [{'key': 'enemy_a', 'stats': {'hp': 1, 'atk': 20}, 'frames': {'hp': 11, 'atk': 12}}],
    }
    omitted = {'enemy.spawn_wait', 'enemy.name', 'enemy.attr_1'}
    policy = SimpleNamespace(enabled=lambda key, layer: key not in omitted)
    projected = project_preview(payload, policy, 'display')
    assert projected['enemies'] == [{'key': 'enemy_a', 'stats': {'hp': 0}}]
    assert projected['actions'] == [{'condition': 'conditional'}]
    assert projected['observed'][0]['frames'] == {'hp': 11}


def test_preview_interval_does_not_publish_hidden_raw_fields_or_join_two_frames():
    stats = {'attackSpeed': 150, 'baseAttackTime': 3, 'weight': 2, 'range': 1.8}
    payload = {'enemies': [{'key': 'enemy_a', 'stats': stats}],
               'observed': [{'key': 'enemy_a', 'stats': stats, 'frames': {
                   'attackSpeed': 11, 'baseAttackTime': 12}}]}
    omitted = {'enemy.attr_8', 'enemy.attr_23', 'enemy_detail.attackRange'}
    policy = SimpleNamespace(enabled=lambda key, layer: layer == 'collect' or key not in omitted)
    projection = project_preview(payload, policy, 'display')
    assert projection['enemies'][0]['stats'] == {'attackSpeed': 150, 'aspd': 2}
    assert projection['observed'][0]['stats'] == {'attackSpeed': 150}


def test_first_observation_is_retained_per_field_and_instance():
    history = {}
    retain_observations(history, [{'id': '1:0', 'key': 'a', 'frame': 12, 'stats': {'hp': 200}}])
    rows = retain_observations(history, [
        {'id': '1:0', 'key': 'a', 'frame': 15, 'stats': {'hp': 100, 'atk': 40}},
        {'id': '2:0', 'key': 'a', 'frame': 15, 'stats': {'hp': 220}},
    ])
    assert rows[0]['stats'] == {'hp': 200, 'atk': 40}
    assert rows[0]['frames'] == {'hp': 12, 'atk': 15}
    assert rows[1]['stats'] == {'hp': 220}


def test_route_read_failure_keeps_confirmed_enemy_data_and_uses_public_reasons(monkeypatch):
    from core.pc import pc_enemy_preview
    from core.pc.pc_domains import PcReadError, pc_read_code
    from backend.app.errors.catalog import code_for_reason

    def fields(_name, _address, **columns):
        if 'ROUTES' in columns:
            raise PcReadError('dictionary_changed')
        return dict.fromkeys(columns, 1)

    domains = SimpleNamespace(_scheduler=lambda _: 1, _fields=fields)
    clock = SimpleNamespace(identity=(1, 2, 'test'), level_id='test', frame=4)
    monkeypatch.setattr(pc_enemy_preview, '_enemy_definitions', lambda *_: [{'key': 'confirmed'}])
    monkeypatch.setattr(pc_enemy_preview, '_observed', lambda *_: [])

    def denied(*_args):
        raise OSError('private file path at 0x12345')

    monkeypatch.setattr(pc_enemy_preview, '_actions', denied)
    result = pc_enemy_preview.read_preview(domains, clock, None)
    assert result['enemies'] == [{'key': 'confirmed'}] and result['observed'] == []
    assert result['issues'] == {'routes': 'inconsistent_capture', 'actions': 'read_failed'}
    assert code_for_reason(result['issues']['routes']) == pc_read_code(PcReadError('dictionary_changed'))
    assert '0x12345' not in repr(result)


def test_enemy_preview_details_include_original_characteristics_and_skill_parameters():
    detail = enemy_preview_details('enemy_2134_shrshep')
    assert detail['name'] == '颂水贤者'
    assert '受到攻击时向后传送一段距离' in detail['traits']
    assert next(skill for entry in detail['levels'] for skill in entry['skills']
                if skill['id'] == 'Blink')['cooldown'] == 10
    assert enemy_preview_details('../enemy_2134_shrshep') is None


def test_route_budget_rejects_cumulative_checkpoints_before_reading_them(monkeypatch):
    import pytest
    from core.pc import pc_enemy_preview as preview

    checked = []
    memory = SimpleNamespace(
        reference_array=lambda address, kind, limit: (
            (10, 20) if kind == 'RouteData[]' else tuple(range(4))
        ),
        expect=lambda address, kind: checked.append(address) if kind == 'CheckpointData' else None,
        unpack=lambda _address, fmt: (0, 0, 0, 0),
        pointer=lambda address: address,
    )
    monkeypatch.setattr(preview, '_MAX_PREVIEW_POINTS', 8, raising=False)
    with pytest.raises(preview.ReadFailure, match='budget'):
        preview._routes(SimpleNamespace(memory=memory), {'ROUTES': 1, 'EXTRA_ROUTES': 0})
    assert len(checked) == 4
