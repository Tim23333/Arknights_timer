"""Public stage and field labels shared by the two garrison sources."""

PHASE_LABELS = {
    0: '未就绪', 1: '载入中', 2: '特殊战备', 3: '战备', 4: '自战',
    5: '协防', 6: 'Boss 战', 7: '结算', 8: '已结束', 9: '暂停',
    100: '等待战斗', 101: '等待 Boss 战备', 102: '战备', 103: '特殊战备', 104: 'Boss 战',
}
CONNECTION_LABELS = {1: '在线', 2: '连接丢失', 3: '已退出'}
FIELD_DOMAINS = ('shop', 'players', 'enemyPreview', 'lineup', 'preparationLineup',
                 'battleClock', 'map', 'battleEnemies', 'chessState', 'betaReport')
