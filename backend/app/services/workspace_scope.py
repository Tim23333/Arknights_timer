"""Validate persisted condition requests against the accepted PC snapshots."""
from __future__ import annotations

import json
import re

from ..storage import WorkspaceConflict
from .deployment_pack import level_key


_TOPIC = re.compile(r'rogue_([1-6])')
_ROGUE_LEVEL = re.compile(r'(?:^|/)level_rogue([1-6])[_-]', re.IGNORECASE)
_FULL_ROGUE_LEVEL = re.compile(r'obt/roguelike/ro([1-6])/(?:[a-z0-9_-]+/)*level_rogue\1[_-][a-z0-9_-]+')
_COORDINATES = re.compile(r'坐标 \((-?\d+), (-?\d+)\)')
_IDENTIFIER = re.compile(r'[a-zA-Z0-9_-]{1,96}')


def _current(payload: dict, generation: int) -> bool:
    meta = payload.get('meta') or {}
    return (meta.get('captureSource') == 'pc' and meta.get('collectionState') == 'current'
            and meta.get('policyGeneration') == generation)


def _node_key(run: dict, stage: dict, preview: dict, level: str, generation: int) -> str | None:
    if 'position' in run.get('unavailableSections', ()):
        return None
    context = preview.get('context') or {}
    floor = run.get('floor')
    if (_current(preview, generation) and preview['meta'].get('sessionId') == stage['meta']['sessionId']
            and preview.get('levelId') == level and context.get('topicId') == run.get('topicId')):
        if context.get('floor') is not None:
            floor = context['floor']
    if type(floor) is not int or not 1 <= floor <= 10:
        return None
    node = run.get('currentNode') or {}
    x, y = node.get('x'), node.get('y')
    if type(x) is int and type(y) is int:
        coordinates = str(x), str(y)
    else:
        match = _COORDINATES.fullmatch(str(node.get('name', '')))
        if not match:
            return None
        coordinates = match.groups()
    return json.dumps([level, floor, *coordinates], ensure_ascii=False, separators=(',', ':'))


def _canonical_level(level: str) -> str:
    path = level_key(level)
    return 'obt/' + path if path.startswith('roguelike/') else path


def _node_proof(run: dict) -> dict:
    node = run.get('currentNode') or {}
    pending = run.get('pendingBattle') or {}
    if pending.get('nodeId') and pending['nodeId'] == node.get('nodeId') and pending.get('zoneId') == node.get('zoneId'):
        return pending
    return node.get('battle') or {}


def _exact_node_key(node: dict, stage_id: str, path: str) -> str | None:
    fields = stage_id, node.get('zoneId'), node.get('nodeId')
    if not all(isinstance(value, str) and _IDENTIFIER.fullmatch(value) for value in fields):
        return None
    return json.dumps([path, *fields], ensure_ascii=False, separators=(',', ':'))


def _focused_battle(run: dict) -> tuple[dict, dict]:
    issues = run.get('unavailableSections', ())
    if 'pendingBattle' in issues:
        return {}, {}
    if pending := run.get('pendingBattle'):
        return pending, pending
    if 'selectedNode' in issues or (run.get('event') or {}).get('stepId'):
        return {}, {}
    node = run.get('selectedNode') or {}
    return node, node.get('battle') or {}


def _validate_preview_write(scope: dict, patch: dict, run: dict, snapshots: dict, generation: int) -> None:
    if scope['editMode'] == 'run':
        if patch.get('nodeKey') is not None or patch.get('node'):
            raise WorkspaceConflict('本次编辑只允许保存本局条件')
        return

    stage = snapshots.get('stage') or {}
    session = (stage.get('meta') or {}).get('sessionId')
    global_state = snapshots.get('stage_global') or {}
    meta = global_state.get('meta') or {}
    finished = (bool(session) and meta.get('collectionState') == 'current' and meta.get('policyGeneration') == generation
                and meta.get('sessionId') == session
                and meta.get('captureSource') in (None, 'pc')
                and (global_state.get('runtime') or {}).get('state') in ('END', 'FINISHED'))
    if _current(stage, generation) and not finished:
        raise WorkspaceConflict('已进入战斗，请按实况关卡重新打开条件设置')

    node, battle = _focused_battle(run)
    path = _canonical_level(battle.get('levelId') or '')
    theme = _FULL_ROGUE_LEVEL.fullmatch(path)
    exact = _exact_node_key(node, battle.get('stageId'), path) if theme and run['topicId'] == 'rogue_' + theme[1] else None
    variant = battle.get('variant')
    if (exact is None or patch.get('nodeKey') != exact or variant not in ('normal', 'elite')
            or scope.get('nodeVariant') != variant):
        raise WorkspaceConflict('当前节点已变化，请重新打开条件设置')


def resolve_workspace_run(request: dict, source: str, generation: int, snapshots: dict) -> dict:
    scope = request.get('scope')
    if not isinstance(scope, dict) or type(scope.get('generation')) is not int:
        raise ValueError('缺少肉鸽探索标识')
    run = snapshots.get('roguelike') or {}
    topic, storage_id = run.get('topicId'), run.get('settingsRunId')
    theme = _TOPIC.fullmatch(topic) if isinstance(topic, str) else None
    run_id = run.get('runId')
    if (source != 'pc' or scope['generation'] != generation or not _current(run, generation)
            or not theme or not storage_id or not run_id or scope.get('runId') != run_id
            or (scope.get('topic'), scope.get('storageId')) != (topic, storage_id)):
        raise WorkspaceConflict('当前肉鸽探索已变化，请重新打开条件设置')
    result = {'topic': topic, 'storageId': storage_id, 'runUid': run.get('settingsRunUid'),
              'ambiguous': run.get('settingsRunAmbiguous') is True}
    if request.get('op') == 'write':
        edit_mode = scope.get('editMode')
        if edit_mode in ('run', 'node'):
            patch = request.get('data')
            if not isinstance(patch, dict):
                raise ValueError('肉鸽条件格式无效')
            _validate_preview_write(scope, patch, run, snapshots, generation)
            return result
        if edit_mode is not None:
            raise ValueError('未知肉鸽条件编辑范围')
        stage = snapshots.get('stage') or {}
        level = (stage.get('stage') or {}).get('levelId')
        level_theme = _ROGUE_LEVEL.search(level) if isinstance(level, str) else None
        session = (stage.get('meta') or {}).get('sessionId')
        if (not _current(stage, generation) or not session or session != scope.get('sessionId')
                or not level_theme or level_theme[1] != theme[1]):
            raise WorkspaceConflict('当前关卡已变化，请重新打开条件设置')
        patch = request.get('data')
        if isinstance(patch, dict) and patch.get('nodeKey') is not None:
            node = run.get('currentNode') or {}
            stage_id = stage['stage'].get('stageId')
            path = _canonical_level(level)
            if {'position', 'currentNode'}.intersection(run.get('unavailableSections', ())):
                raise WorkspaceConflict('当前节点已变化，请重新打开条件设置')
            proof = _node_proof(run)
            if proof and (proof.get('stageId') != stage_id or _canonical_level(proof.get('levelId') or '') != path):
                raise WorkspaceConflict('当前节点已变化，请重新打开条件设置')
            preview = snapshots.get('stage_enemy_preview') or {}
            old_key = _node_key(run, stage, preview, level, generation) if proof or not node.get('nodeId') else None
            exact = _exact_node_key(node, stage_id, path) if proof else None
            if patch['nodeKey'] != (exact or old_key):
                raise WorkspaceConflict('当前节点已变化，请重新打开条件设置')
    return result
