export const seats = [1, 2, 3, 4];
export const bossRounds = [14, 15];
export function roundLabel(round) {
  if (round === bossRounds[0]) return 'Boss 回合';
  if (round === bossRounds[1]) return '隐匿 Boss 回合';
  return `第 ${round} 回合`;
}
export const metrics = [
  ['leaks', '漏怪'], ['assist', '协防'], ['power', '漏怪战力'], ['hp', '结算扣血'],
];

const columns = rows => rows.map(([key, label, width]) => ({key, label, width}));
export const bossColumns = rounds => columns([
  ['player', '玩家', 125], ...rounds.map(round => ['round' + round, roundLabel(round) + '贡献／伤害', 166]),
  ['uplink', '本端上报合计', 138], ['rank', '榜单可见合计', 138],
]);
export const schemas = {
  rounds: columns([
    ['round', '回合', 72], ['phase', '阶段', 110],
    ...metrics.flatMap(([key, label]) => seats.map(seat => [key + seat, label + ' · ' + seat + '号', 107])),
  ]),
  waves: columns([
    ['player', '归属', 100], ['action', '出怪批次', 94], ['enemies', '敌人', 202],
    ['planned', '计划', 70], ['leaked', '漏怪', 70], ['unit', '单只战力', 106], ['power', '漏怪战力', 106],
  ]),
  assists: columns([
    ['killer', '击杀玩家', 110], ...seats.map(seat => ['seat' + seat, '原归属 ' + seat + '号', 108]), ['total', '合计', 78],
  ]),
  boss: bossColumns(bossRounds),
  damage: columns([
    ['source', '数据来源', 120], ['player', '玩家', 122], ['unit', '棋子／实例', 144],
    ['type', '来源类型', 130], ['damage', '伤害', 110],
    ['sequence', '上报序号', 102], ['ordinal', '消息内序号', 110],
  ]),
  history: columns([
    ['time', '时间', 160], ['progress', '进度', 146], ['players', '玩家', 264],
    ['file', '文件', 195],
  ]),
};

export const phases = {
  loading: '载入中', special_prep: '特殊战备', prep: '战备', self: '自战', assist: '协防',
  boss: 'Boss 战', settle: '结算', end: '已结束', pause: '暂停', battle_wait: '等待作战', boss_wait: '等待 Boss',
};
export const phaseCodes = {
  1: 'loading', 2: 'special_prep', 3: 'prep', 4: 'self', 5: 'assist',
  6: 'boss', 7: 'settle', 8: 'end', 9: 'pause', 100: 'battle_wait', 101: 'boss_wait',
  102: 'prep', 103: 'special_prep', 104: 'boss',
};
