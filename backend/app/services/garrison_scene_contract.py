"""Public stage and field labels shared by the two garrison sources."""

PHASE_LABELS = {
    0: '未就绪', 1: '载入中', 2: '特殊战备', 3: '战备', 4: '自战',
    5: '协防', 6: 'Boss 战', 7: '结算', 8: '已结束', 9: '暂停',
    100: '等待战斗', 101: '等待 Boss 战备', 102: '战备', 103: '特殊战备', 104: 'Boss 战',
}
# Alternative phase codes describe the same stage of a round. Pause is unordered.
PHASE_ORDER = {0: 0, 1: 1, 2: 2, 3: 2, 102: 2, 103: 2, 100: 3, 4: 4,
               5: 5, 101: 5, 6: 6, 104: 6, 7: 7, 8: 8}
CONNECTION_LABELS = {1: '在线', 2: '连接丢失', 3: '已退出'}
FIELD_DOMAINS = ('shop', 'players', 'enemyPreview', 'lineup', 'preparationLineup',
                 'battleClock', 'map', 'battleEnemies', 'chessState', 'betaReport')
_FRAME_DOMAINS = ('battleClock', 'battleEnemies', 'chessState')
_GAME_DOMAINS = ('players', 'shop', 'lineup', 'enemyPreview', 'battleClock', 'map', 'battleEnemies')
_DESKTOP_ONLY_DOMAINS = ('chessState', 'betaReport', 'preparationLineup')


def scene_field_states(scene: dict, *, has_frame_evidence: bool) -> dict:
    """Describe availability and frame evidence for an accepted scene."""
    return {
        key: {
            'collectionState': 'current' if scene.get(key) is not None else 'unavailable',
            'sourceFrame': (scene.get(key) or {}).get('sourceFrame')
            if has_frame_evidence and key in _FRAME_DOMAINS else None,
        }
        for key in FIELD_DOMAINS
    }


def project_garrison_game_topic(snapshot: dict) -> dict:
    """Project the established WebSocket game envelope from a desktop scene."""
    keys = ('status', 'captureSessionId', 'stageId', 'modeId', 'phase', 'phaseLabel',
            'round', 'selfSeat', *_GAME_DOMAINS, 'fieldStates')
    result = {key: snapshot[key] for key in keys if key in snapshot}
    if 'fieldStates' in result:
        result['fieldStates'] = {
            key: state for key, state in result['fieldStates'].items()
            if key not in _DESKTOP_ONLY_DOMAINS
        }
    meta = snapshot.get('meta', {})
    result['meta'] = {key: meta.get(key) for key in
                      ('collectionState', 'observedAt', 'sourceFrame', 'reason')}
    if meta.get('code'):
        result['meta']['code'] = meta['code']
    for key in _GAME_DOMAINS:
        if result.get('fieldStates', {}).get(key, {}).get('collectionState') != 'current':
            result.pop(key, None)
    plan = snapshot.get('enemyPlan')
    if isinstance(plan, dict) and 'roundStates' in plan:
        result['enemyPlan'] = plan
    shop = result.get('shop')
    if isinstance(shop, dict) and 'characterIdentities' in shop:
        result['shop'] = {key: value for key, value in shop.items() if key != 'characterIdentities'}
    return result
