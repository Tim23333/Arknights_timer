"""Read the PC scheduler's preprocessed enemy definitions and configured routes."""

from __future__ import annotations

import math
import re
import struct

from core.emulator.enemy_health.game_structs import decrypt_obscured_float, decrypt_obscured_int
from .pc_domains import pc_read_reason
from core.emulator.stage_global_state.memory import ReadFailure
from core.emulator.stage_global_state.wave_state import WaveStateReader


_ROGUE_TOPIC = re.compile(r'(?:^|/)level_rogue(\d+)[_\-]', re.IGNORECASE)
_STATS = ('hp', 'atk', 'def', 'res', 'ms', 'attackSpeed', 'baseAttackTime')
_STAT_POLICY = dict(zip(_STATS, ('hp', 'attr_1', 'attr_2', 'attr_3', 'attr_6', 'attr_7', 'attr_8'), strict=True))
_FLOAT_OFFSETS = (0x4C, 0x8C, 0xA4, 0xBC)
_LIVE_STATS = {0: 'hp', 1: 'atk', 2: 'def', 3: 'res', 6: 'ms', 7: 'attackSpeed',
               8: 'baseAttackTime', 23: 'weight'}
_LEVEL_TYPES = {0: 'NORMAL', 1: 'ELITE', 2: 'BOSS'}


def project_preview(payload: dict, policy, layer: str) -> dict:
    if not policy.enabled('stage_global.map', layer) or not policy.enabled('enemy.eid', layer):
        return {'meta': {**payload.get('meta', {}), 'collectionState': 'unavailable',
                         'sourceFrame': None, 'reason': 'not_collected'}}
    permitted = {key for key, field in _STAT_POLICY.items() if policy.enabled('enemy.' + field, layer)}
    permitted.add('lifepoint')
    if policy.enabled('enemy_detail.attackRange', layer):
        permitted.add('range')
    if policy.enabled('enemy.attr_23', layer):
        permitted.add('weight')
    show_interval = 'attackSpeed' in permitted and (
        layer == 'display' and policy.enabled('enemy.attr_8', 'collect') or 'baseAttackTime' in permitted)

    def project(row: dict) -> dict:
        stats = row['stats']
        raw_frames = row.get('frames', {})
        result_stats = {key: value for key, value in stats.items() if key in permitted}
        frames = {key: frame for key, frame in raw_frames.items() if key in permitted}
        attack_speed, base_time = stats.get('attackSpeed'), stats.get('baseAttackTime')
        attack_frame = raw_frames.get('attackSpeed')
        if (show_interval and attack_speed and attack_speed > 0 and base_time is not None
                and attack_frame == raw_frames.get('baseAttackTime')):
            result_stats['aspd'] = base_time / (min(600, max(10, attack_speed)) / 100)
            if attack_frame is not None:
                frames['aspd'] = attack_frame
        values = {**row, 'stats': result_stats}
        if 'frames' in row:
            values['frames'] = frames
        if not policy.enabled('enemy.name', layer):
            values.pop('name', None)
        if not policy.enabled('enemy.spawn_wait', layer):
            values.pop('delayToBorn', None)
        return values

    result = {**payload}
    for key in ('enemies', 'observed'):
        if key in payload:
            result[key] = [project(row) for row in payload[key]]
    if 'actions' in payload:
        scheduled = policy.enabled('stage_global.nextWaveEnemies', layer)
        queue = policy.enabled('enemy.spawn_wait', layer)
        result['actions'] = [item for item in payload['actions']
                             if (queue if item['condition'] == 'confirmed' else scheduled)]
    if context := payload.get('context'):
        groups = [{**group, 'mods': [mod for mod in group['mods'] if mod['key'] in permitted]}
                  for group in context['modifiers']]
        result['context'] = {**context, 'modifiers': [group for group in groups if group['mods']]}
    return result


def retain_observations(history: dict, rows: list[dict]) -> list[dict]:
    for row in rows:
        old = history.get(row['id'])
        if old is None:
            if len(history) < 8192:
                history[row['id']] = {**row, 'frames': dict.fromkeys(row['stats'], row['frame'])}
            continue
        if old['key'] != row['key']:
            continue
        missing = row['stats'].keys() - old['stats'].keys()
        if missing:
            history[row['id']] = {**old,
                'stats': {**old['stats'], **{key: row['stats'][key] for key in missing}},
                'frames': {**old['frames'], **dict.fromkeys(missing, row['frame'])}}
    return list(history.values())


def read_preview(domains, clock, policy) -> dict:
    """Collect independent parts without using configuration as live evidence."""
    controller, level, _ = clock.identity
    scheduler = domains._scheduler(controller)
    enemy_map = domains._fields('SchedulerFields', scheduler, M_ENEMY_MAP='u64')['M_ENEMY_MAP']
    if not enemy_map:
        raise ReadFailure('source_unavailable')
    enemies = _enemy_definitions(domains, enemy_map, policy)
    result = {'levelId': clock.level_id, 'enemies': enemies, 'issues': {}}

    def routes():
        fields = dict(ROUTES='u64', EXTRA_ROUTES='u64')
        before = domains._fields('LevelDataFields', level, **fields)
        value = _routes(domains, before)
        if before != domains._fields('LevelDataFields', level, **fields):
            raise ReadFailure('inconsistent_capture')
        return value

    def actions():
        def roots():
            return (
                domains._fields('SchedulerFields', scheduler, M_WAVES='u64')['M_WAVES'],
                domains._fields('LevelDataFields', level, BRANCHES='u64')['BRANCHES'],
            )

        before = roots()
        value = _actions(domains, clock, scheduler, *before, policy)
        if before != roots():
            raise ReadFailure('inconsistent_capture')
        return value

    readers = {
        'routes': routes,
        'actions': actions,
        'observed': lambda: _observed(domains, controller, clock.frame, policy),
    }
    if match := _ROGUE_TOPIC.search(clock.level_id):
        readers['context'] = lambda: _rogue_context(domains, controller, level, 'rogue_' + match[1])
    for name, read in readers.items():
        try:
            result[name] = read()
        except (ReadFailure, ValueError, OSError, KeyError) as error:
            result['issues'][name] = pc_read_reason(error)
    if (
        domains._scheduler(controller) != scheduler
        or enemy_map != domains._fields('SchedulerFields', scheduler, M_ENEMY_MAP='u64')['M_ENEMY_MAP']
    ):
        raise ReadFailure('inconsistent_capture')
    if issue := result.get('context', {}).pop('conditionIssue', None):
        result['issues']['context.conditions'] = issue
    return result


def _enemy_definitions(domains, address: int, policy) -> list[dict]:
    from .pc_roguelike import _dictionary

    memory = domains.memory
    slots = _dictionary(memory, address, '<iiQQQf4x', 40, 2048)
    rows = []
    keys = set()
    permitted = tuple(policy.enabled('enemy.' + field) for field in _STAT_POLICY.values())
    for _, key, data, _, delay in slots:
        memory.expect(data, 'EnemyData')
        range_field = {'RANGE_RADIUS': 'f32'} if policy.enabled('enemy_detail.attackRange') else {}
        fields = domains._fields('LevelEnemyDataFields', data, KEY='u64', ATTRIBUTES='u64', ALIAS='u64',
                                 NAME='u64', LIFE_POINT_REDUCE='i32', LEVEL_TYPE='i32', **range_field)
        identity = memory.read_ustring(key)
        template = memory.read_ustring(fields['KEY'])
        override = memory.read_ustring(fields['ALIAS'])
        if not identity or identity in keys or not template or identity != (override or template):
            raise ReadFailure('binding_invalid')
        keys.add(identity)
        stats = _preset_stats(memory, fields['ATTRIBUTES'], permitted)
        radius = fields.get('RANGE_RADIUS')
        if radius is not None and math.isfinite(radius) and radius >= 0:
            stats['range'] = radius
        if fields['LIFE_POINT_REDUCE'] >= 0:
            stats['lifepoint'] = fields['LIFE_POINT_REDUCE']
        if policy.enabled('enemy.attr_23'):
            mass_offset = domains._offset('PcPreviewStaticFields', 'MASS_LEVEL')
            memory.expect(fields['ATTRIBUTES'], 'AttributesData')
            crypto, hidden, initialized = memory.unpack(fields['ATTRIBUTES'] + mass_offset, '<II?')
            if initialized:
                stats['weight'] = _signed_int(crypto, hidden)
        item = {'key': identity, 'template': template, 'stats': stats}
        if level_type := _LEVEL_TYPES.get(fields['LEVEL_TYPE']):
            item['types'] = [level_type]
        if policy.enabled('enemy.spawn_wait') and math.isfinite(delay) and delay >= 0:
            item['delayToBorn'] = delay
        if policy.enabled('enemy.name'):
            catalog = getattr(domains._enemy_catalog, 'names', None) or {}
            item['name'] = (catalog.get(template) or {}).get('name') or memory.read_ustring(fields['NAME']) or identity
        rows.append(item)
    if slots != _dictionary(memory, address, '<iiQQQf4x', 40, 2048):
        raise ReadFailure('inconsistent_capture')
    return rows


def _preset_stats(memory, address: int, permitted: tuple[bool, ...]) -> dict:
    if not any(permitted):
        return {}
    memory.expect(address, 'AttributesData')
    raw = memory.read(address + 0x10, 0xBC)
    if raw is None or len(raw) != 0xBC:
        raise ReadFailure('read_failed')
    stats = {}
    for index, (key, enabled) in enumerate(zip(_STATS, permitted, strict=True)):
        if not enabled:
            continue
        if index < 3:
            crypto, hidden, initialized = struct.unpack_from('<II?', raw, index * 0x14)
            value = _signed_int(crypto, hidden)
        else:
            offset = _FLOAT_OFFSETS[index - 3] - 0x10
            crypto, hidden = struct.unpack_from('<II', raw, offset)
            initialized = raw[offset + 0xC]
            value = decrypt_obscured_float(crypto, hidden)
        if initialized and math.isfinite(value):
            stats[key] = value
    return stats


def _signed_int(crypto: int, hidden: int) -> int:
    unsigned = decrypt_obscured_int(crypto, hidden)
    return struct.unpack('<i', struct.pack('<I', unsigned))[0]


# Account for the size of the entire preview, including candidates that later
# fail an action filter. The existing per-array limits still validate topology.
_MAX_PREVIEW_POINTS = 16384
_MAX_PREVIEW_FRAGMENTS = 2048
_MAX_PREVIEW_ACTIONS = 16384
_MAX_PREVIEW_ACTION_BYTES = 16 * 1024 * 1024
_MAX_PUBLISHED_ACTIONS = 8192


def _routes(domains, roots: dict) -> list[dict]:
    memory = domains.memory
    rows = []
    points_remaining = _MAX_PREVIEW_POINTS
    for kind, field in (('normal', 'ROUTES'), ('extra', 'EXTRA_ROUTES')):
        if not roots[field]:
            continue
        for index, obj in enumerate(memory.reference_array(roots[field], 'RouteData[]', 1024)):
            memory.expect(obj, 'RouteData')
            start_row, start_col, end_row, end_col = memory.unpack(obj + 0x14, '<4i')
            points = [{'row': start_row, 'col': start_col, 'kind': 'start'}]
            checkpoint_list = memory.pointer(obj + 0x38)
            checkpoints = (memory.reference_array(checkpoint_list, 'CheckpointData[]', 1024)
                           if checkpoint_list else ())
            points_remaining -= 2 + len(checkpoints)
            if points_remaining < 0:
                raise ReadFailure('preview_budget_exceeded')
            if checkpoint_list:
                for checkpoint in checkpoints:
                    memory.expect(checkpoint, 'CheckpointData')
                    mode, seconds, row, col = memory.unpack(checkpoint + 0x10, '<ifii')
                    if not math.isfinite(seconds):
                        raise ReadFailure('binding_invalid')
                    point = {'kind': 'checkpoint', 'type': mode, 'seconds': seconds}
                    if mode in (0, 6, 8, 10):
                        point.update(row=row, col=col)
                    points.append(point)
            points.append({'row': end_row, 'col': end_col, 'kind': 'end'})
            rows.append({'id': f'{kind}:{index}', 'index': index, 'kind': kind, 'points': points})
    return rows


def _actions(domains, clock, scheduler: int, waves: int, branches: int, policy) -> list[dict]:
    memory = domains.memory
    reader = WaveStateReader(domains._typed_memory, clock.identity[0], scheduler)
    result = []
    fragments_remaining = _MAX_PREVIEW_FRAGMENTS
    actions_remaining = _MAX_PREVIEW_ACTIONS
    bytes_remaining = _MAX_PREVIEW_ACTION_BYTES

    def reserve_actions(count):
        nonlocal actions_remaining
        actions_remaining -= count
        if actions_remaining < 0:
            raise ReadFailure('preview_budget_exceeded')

    def reserve_fields(*strings):
        nonlocal bytes_remaining
        # Bound text and the two short-lived dictionaries used to project
        # each configured action. Managed strings also have individual caps.
        bytes_remaining -= 768 + sum(4 * len(value) for value in strings if value)
        if bytes_remaining < 0:
            raise ReadFailure('preview_budget_exceeded')

    def append_fragments(fragments, *, wave=None, branch=None, kind='FragmentData'):
        nonlocal fragments_remaining
        fragments_remaining -= len(fragments)
        if fragments_remaining < 0:
            raise ReadFailure('preview_budget_exceeded')
        for index, fragment in enumerate(fragments):
            for item in reader.configured_fragment(fragment, index, kind, include_route_kind=True,
                                                   reserve_actions=reserve_actions, reserve_fields=reserve_fields):
                if item['count']:
                    if len(result) >= _MAX_PUBLISHED_ACTIONS:
                        raise ReadFailure('preview_budget_exceeded')
                    result.append(_configured_action(item, wave, branch))

    configured = policy.enabled('stage_global.nextWaveEnemies')
    if configured:
        for wave, obj in enumerate(memory.reference_array(waves, 'WaveData[]', 1024)):
            memory.expect(obj, 'WaveData')
            append_fragments(reader.memory.array(reader.memory.pointer(obj + 0x20), 1024), wave=wave)
    if branches and configured:
        for key, obj in memory.list_records(branches, '<QQ', 1024, expected='ListDict`2'):
            memory.expect(obj, 'BranchData')
            branch = memory.read_ustring(key)
            append_fragments(memory.reference_array(memory.pointer(obj + 0x10), 'PhaseData[]', 1024),
                             branch=branch, kind='PhaseData')
    return result + (_queued_actions(domains, clock, scheduler) if policy.enabled('enemy.spawn_wait') else [])


def _configured_action(item: dict, wave: int | None, branch: str | None = None) -> dict:
    kind = 'extra' if item['useExtraRoute'] else 'normal'
    return {'enemyKey': item['enemyId'], 'count': item['count'], 'wave': wave, 'branch': branch,
            'fragment': item['fragmentIndex'], 'action': item['actionIndex'],
            'routeId': f"{kind}:{item['routeIndex']}",
            'condition': 'conditional' if branch or item['selection'] == 'conditional' else 'scheduled',
            'hiddenGroup': item['hiddenGroup'], 'randomGroup': item['randomGroup'],
            'randomPack': item['randomPack']}


def _queued_actions(domains, clock, scheduler: int) -> list[dict]:
    memory = domains.memory
    layout = dict(M_ACTION_QUEUE='u64', M_FRAGMENT_START_TIME='i64')
    roots = domains._fields('SchedulerFields', scheduler, **layout)
    queue = roots['M_ACTION_QUEUE']
    start = roots['M_FRAGMENT_START_TIME'] / 2**32
    if not queue or not 0 <= start <= clock.game_time:
        return []
    result = []
    for index, (action, offset) in enumerate(memory.list_records(queue, '<Qf4x', 8192)):
        if not math.isfinite(offset):
            raise ReadFailure('invalid_spawn_offset')
        if start + offset <= clock.game_time:
            continue
        memory.expect(action, 'ActionData')
        row = domains._fields('SpawnActionFields', action, ACTION_TYPE='i32', KEY='u64',
                              USE_EXTRA_ROUTE='u8', ROUTE_INDEX='i32')
        if row['ACTION_TYPE'] != 0:
            continue
        kind = 'extra' if row['USE_EXTRA_ROUTE'] else 'normal'
        result.append({'enemyKey': memory.read_ustring(row['KEY']), 'count': 1,
                       'routeId': f"{kind}:{row['ROUTE_INDEX']}", 'condition': 'confirmed',
                       'wave': None, 'queueIndex': index, 'time': start + offset})
    if roots != domains._fields('SchedulerFields', scheduler, **layout):
        raise ReadFailure('inconsistent_capture')
    return result


def _observed(domains, controller: int, frame: int, policy) -> list[dict]:
    indexes = tuple(i for i, key in _LIVE_STATS.items()
                    if policy.enabled('enemy.' + (_STAT_POLICY.get(key) or 'attr_23')))
    if not indexes or not policy.enabled('enemy.eid'):
        return []
    memory = domains.memory
    registered, verify = domains._unit_roster(controller, 'enemy')
    live = {}
    entity = domains._field_layout('EntityFields', dict(ID='u64', M_RESPAWN_CNT='i32',
                                                      M_ATTRIBUTES='u64', FINISH_REASON='i32'))
    for pointer, uid in registered:
        fields = entity.read(memory, pointer)
        if not fields['FINISH_REASON'] and uid and fields['M_ATTRIBUTES']:
            live[pointer] = uid, fields
    layout = domains._field_layout('AttributesFields', dict(M_CACHED_DATA='u64', M_DIRTY_MASK='u64'))
    owners = {fields['M_ATTRIBUTES'] for _, fields in live.values()}
    before = {address: layout.read(memory, address) for address in owners}
    effective = domains._read_unit_attributes(owners, indexes, False, False)
    result = []
    for pointer, (uid, fields) in live.items():
        owner = fields['M_ATTRIBUTES']
        dirty = before[owner]['M_DIRTY_MASK']
        values = effective.get(owner, ({}, set()))[0].get('attributes', {})
        stats = {_LIVE_STATS[i]: values[i] for i in indexes if i in values and not (dirty & (1 << i))}
        if stats and layout.read(memory, owner) == before[owner] and entity.read(memory, pointer) == fields:
            result.append({'id': f"{uid}:{fields['M_RESPAWN_CNT']}", 'key': memory.read_ustring(fields['ID']),
                           'frame': frame, 'stats': stats})
    verify()
    return result


def _rogue_context(domains, controller: int, level: int, topic: str) -> dict:
    memory = domains.memory
    fields = domains._fields('BattleControllerFields', controller, M_GLOBAL_BUFFS='u64')
    buffs = fields['M_GLOBAL_BUFFS']
    entries = memory.list_records(buffs, '<Q', 1024) if buffs else []
    modifiers = []
    unknown = []
    scale_keys = {'enemy_max_hp_down': ('max_hp', 'hp'), 'enemy_atk_down': ('atk', 'atk')}
    for index, (buff,) in enumerate(entries):
        memory.expect(buff, 'GlobalBuff')
        row = domains._fields('GlobalBuffFields', buff, KEY='u64', BLACKBOARD='u64')
        board = domains._detail_reader._board(row['BLACKBOARD']) if row['BLACKBOARD'] else []
        by_key = {item['key']: item for item in board}
        key = by_key.get('key', {}).get('valueStr') or memory.read_ustring(row['KEY'])
        mapping = scale_keys.get(key)
        selectors = {name: pair.get('valueStr') for name, pair in by_key.items() if name.startswith('selector.')}
        if not mapping or selectors not in ({}, {'selector.profession': 'none'}):
            unknown.append(key or f'全局修正 {index + 1}')
            continue
        field, stat = mapping
        allowed = {'key', field, 'selector.profession'}
        value = by_key.get(field, {}).get('value')
        if set(by_key) - allowed or value is None or not math.isfinite(value) or not 0 < value <= 1:
            unknown.append(key)
            continue
        modifiers.append({'id': f'global:{index}:{key}', 'name': key, 'targets': ['ALL'],
                          'mods': [{'key': stat, 'mode': 'mul', 'value': value}]})
    if (fields != domains._fields('BattleControllerFields', controller, M_GLOBAL_BUFFS='u64')
            or entries != (memory.list_records(buffs, '<Q', 1024) if buffs else [])):
        raise ReadFailure('inconsistent_capture')
    result = {'topicId': topic, 'modifiers': modifiers, 'unknown': unknown}
    try:
        result.update(_rogue_battle_inputs(domains, controller, level, topic))
    except (ReadFailure, OSError, ValueError, KeyError) as error:
        result['conditionIssue'] = pc_read_reason(error)
        unknown.append('本局变体、藏品或难度读取不可用')
    return result


def _rogue_battle_inputs(domains, controller: int, level: int, topic: str) -> dict:
    from .pc_roguelike import _singleton
    from tools.roguelike_catalog import roguelike_catalog

    memory = domains.memory
    game_mode = domains._fields('BattleControllerFields', controller, GAME_MODE='u64')['GAME_MODE']
    memory.expect_derived(game_mode, 'RoguelikeGameMode')
    mode = domains._fields('PcRoguelikeGameModeFields', game_mode, INPUT='u64')
    inputs = mode['INPUT']
    memory.expect(inputs, 'RoguelikeInput')
    fields = domains._fields('PcRoguelikeInputFields', inputs, RELIC_BUFFS='u64', TOPIC_ID='u64')
    if memory.read_ustring(fields['TOPIC_ID']) != topic:
        raise ReadFailure('binding_invalid')
    entries = memory.list_records(fields['RELIC_BUFFS'], '<Qi4x', 1024) if fields['RELIC_BUFFS'] else []
    relics = []
    catalog = (roguelike_catalog(topic) or {}).get('items', {})
    for relic, layer in entries:
        memory.expect(relic, 'RoguelikeGameRelicData')
        relic_id = memory.read_ustring(memory.pointer(relic + 0x10))
        if relic_id:
            relics.append({'id': relic_id, 'layer': layer, 'name': catalog.get(relic_id, {}).get('name')})
    result = {'relics': relics}
    if domains._stage_type_slot:
        inout = _singleton(memory, domains._stage_type_slot, 'BattleInOut', 'Singleton`1')
        if inout:
            stage = domains._fields('PcBattleInOutFields', inout, INPUT_LEVEL='u64', INPUT_DIFFICULTY='i32')
            if stage['INPUT_LEVEL'] == level:
                result['variant'] = {1: 'normal', 2: 'elite'}.get(stage['INPUT_DIFFICULTY'])
    if reader := getattr(domains, 'preview_exploration', None):
        result.update(reader.battle_conditions(memory, topic))
    if (mode != domains._fields('PcRoguelikeGameModeFields', game_mode, INPUT='u64')
            or fields != domains._fields('PcRoguelikeInputFields', inputs, RELIC_BUFFS='u64', TOPIC_ID='u64')):
        raise ReadFailure('inconsistent_capture')
    return result
