// Display-only fixtures. They never enter the live topics or command bridge.
const players = [
  {id: 1, name: '阿米娅', bandId: 'band_amiya', strategyName: '阿米娅', hp: 53, ready: true, connection: '在线'},
  {id: 2, name: '陈', bandId: 'band_ioleta', strategyName: '伊奥莱塔·罗素', hp: 43, ready: true, connection: '在线'},
  {id: 3, name: '星熊', bandId: 'band_emperor', strategyName: '大帝', hp: 38, ready: false, connection: '在线'},
  {id: 4, name: '诗怀雅', bandId: 'band_fang', strategyName: '芬', hp: 34, ready: false, connection: '重连中', connectionCode: 2},
];

const shop = {
  coin: 14, level: 4, paidRefreshCount: 4, freeRefreshUsedCount: 2, frozen: true,
  items: [
    ['芬', 'char_123_fang', 2], ['克洛丝', 'char_124_kroos', 2],
    ['蛇屠箱', 'char_150_snakek', 3], ['芙蓉', 'char_120_hibisc', 2], ['格雷伊', 'char_253_greyy', 3],
  ],
};
const lineups = {
  1: [
    {id: 'o1', name: '阿米娅', characterId: 'char_002_amiya', x: 2, y: 2, directionName: '右'},
    {id: 'o2', name: '蛇屠箱', characterId: 'char_150_snakek', x: 3, y: 1, directionName: '右'},
    {id: 'o3', name: '克洛丝', characterId: 'char_124_kroos', x: 1, y: 3, directionName: '下'},
  ],
  2: [
    {id: 'o4', name: '陈', characterId: 'char_010_chen', x: 2, y: 1, directionName: '右'},
    {id: 'o5', name: '芙蓉', characterId: 'char_120_hibisc', x: 1, y: 2, directionName: '右'},
  ],
  3: [{id: 'o6', name: '芬', characterId: 'char_123_fang', x: 2, y: 3, directionName: '下'}],
};

const unit = (id, name, enemyId, hp, maxHp, x, y, seat, stats, skills = []) =>
  ({id, name, enemyId, hp, maxHp, x, y, seat, stats, skills});
const boss = unit('boss', '歼灭机甲', 'enemy_9029_acfnc', 422695, 481193, 5, 2, null,
  {1: 2400, 2: 1100, 3: 40}, [{name: '召集小队', priority: 1, remaining: 12.4, period: 20}]);
const units = [
  unit('e1', '源石虫', 'enemy_1007_slime', 1180, 1800, 5.16, 1.0, 1, {1: 250, 2: 0, 3: 0}),
  unit('e2', '轻甲卫兵', 'enemy_1030_widmag', 2940, 3500, 4.42, 1.0, 1, {1: 300, 2: 220, 3: 0}),
  unit('e3', '术师', 'enemy_1004_caster', 1800, 1800, 5.2, 2.0, 1, {1: 280, 2: 60, 3: 50}),
  unit('e4', '暴徒', 'enemy_1000_gopro', 1870, 2050, 6.1, 1.0, 1, {1: 270, 2: 100, 3: 0}),
  unit('e5', '重装防御者', 'enemy_1011_shld', 5450, 6000, 6.4, 2.0, 1, {1: 600, 2: 800, 3: 0}),
  unit('e6', '猎狗', 'enemy_1001_bigdog', 780, 1000, 4.6, 3.0, 1, {1: 180, 2: 0, 3: 20}),
];
const previews = units.slice(0, 3).map(({id, name, enemyId}, index) =>
  ({id: 'preview-' + id, name, enemyId, count: 2, actionIndex: index, typeCode: 8}));
const examplePlan = {
  rounds: Array.from({length: 15}, (_, index) => index + 1),
  byRound: {7: previews.slice(0, 1), 8: previews, 9: previews.slice(1)},
  bosses: {
    boss: {id: 'boss_example', round: 14, enemyId: boss.enemyId, name: boss.name},
    hidden: {id: 'boss_hidden_example', round: 15},
  },
};

const records = [
  {id:'r1', round:7, phase:3, category:'商店', type:'商店购买', name:'车尔尼', change:'商店第 2 格 · 3 金币'},
  {id:'r2', round:8, phase:3, category:'棋盘', type:'放回手牌区', name:'车尔尼', change:'(4, 2) → 手牌区'},
  {id:'r3', round:8, phase:3, category:'合成', type:'卡牌三连合成', name:'车尔尼', change:'车尔尼 × 3 → 金色车尔尼'},
];

const battle = {
  phase: '本席战斗', round: 8, shop, shopCaptured: true, lineup: lineups[1],
  enemies: units, previewEnemies: previews, previewCaptured: true,
  frame: 725, gameTime: 24.16, map: true,
};
const prepare = {phase: '战备', round: 8, shop, lineup: lineups[1], enemies: previews, map: true};
const scenes = {
  prepare, solo: {...prepare, players: players.slice(0, 1), shop: {...shop, frozen: false}},
  observe: {phase: '战备观战', round: 8, observer: 2, lineup: lineups[2], map: true},
  observeOther: {phase: '战备观战', round: 8, observer: 3, lineup: lineups[3]},
  bossPrepare: {...prepare, phase: 'Boss 战备', round: 14,
    enemies: [{...boss, id: 'preview-boss', hp: 120000, maxHp: 120000, x: null, y: null, initialized: true,
      preview: {hp: 120000, maxHp: 120000, attack: 650, defense: 600, resistance: 30, skills: ['SommonSquad']}}]},
  battle,
  assist: {...battle, phase: '协防', enemies: units.map(item => ({...item, seat: item.id === 'e2' ? 2 : 3})), frame: 950, gameTime: 31.67},
  boss: {...battle, phase: '合作 Boss', round: 14, boss, participants: [1, 2, 3, 4],
    frame: 1338, gameTime: 44.6, enemies: [boss, ...units.slice(0, 2)]},
  result: {phase: '结算', round: 14, settlement: '合作 Boss 已击败',
    records: [...records, {id:'r4', round:14, phase:3, category:'准备', type:'准备就绪'}]},
  waiting: {phase: '等待卫戍关卡', players: [], records: [], enemyPlan: null},
  old: {...battle, state: 'last_known', latestFrame: 741, gameTime: 24.7},
  empty: {...battle, enemies: [], frame: 812, gameTime: 27.07},
};

const grid = [
  '########', '#..h...#', '#h..h..#', 'E......S', '#.h...h#', '########',
];
const tiles = grid.flatMap((line, index) => [...line].map((symbol, col) => ({
  row: grid.length - 1 - index, col,
  tileKey: ({'#': 'tile_forbidden', '.': 'tile_road', h: 'tile_floor', E: 'tile_end', S: 'tile_start'})[symbol],
  heightType: symbol === 'h' ? 1 : 0, buildableType: symbol === 'h' ? 2 : symbol === '.' ? 1 : 0,
})));

export function previewScene(key) {
  return {players, records, state: 'current', enemyPlan: examplePlan, ...scenes[key]};
}

export function enemyExample(item, names) {
  const moving = item.id !== 'boss';
  const columns = {
    name: item.name, eid: item.enemyId, hp: `${item.hp} / ${item.maxHp}`,
    sourcePlayer: moving ? names.get(item.seat) ?? '—' : '共享战区',
    pos: `(${Math.floor(item.x)}, ${Math.floor(item.y)})`,
    precise_pos: `(${item.x.toFixed(2)}, ${item.y.toFixed(2)})`,
    action_state: moving ? '移动' : '待机', life_status: '场上',
    action_phase: moving ? '持续移动' : '技能冷却',
    remaining_time: moving ? '路径 / 阻挡条件' : '12.40 秒',
    abnormal_status: '正常', shield: 0,
    skill: item.skills.map(skill => `${skill.name} ${skill.remaining} / ${skill.period} 秒`).join('；') || '无',
    ...Object.fromEntries(Object.entries(item.stats).map(([key, value]) => ['attr_' + key, value])),
    attr_0: item.maxHp,
  };
  if (moving) Object.assign(columns, {
    intent_end: '(0, 2)', current_route: '主 #1（C8 → C1）', next_waypoint: `(${Math.ceil(item.x) - 1}, ${Math.floor(item.y)})`,
    next_checkpoint: '前往终点 C1', checkpoint_countdown: '移动中',
  });
  return {id: item.id, columns};
}

export function previewMap(scene, sceneKey) {
  if (!scene.map) return {available: false};
  const marker = (item, kind) => ({...item, kind});
  const enemies = scene.frame == null ? [] : scene.enemies;
  return {
    available: true, rows: grid.length, cols: grid[0].length, tiles,
    markers: [...(scene.lineup || (scene.frame == null ? [] : lineups[1])).map(item => marker(item, 'ally')),
      ...enemies.map(item => marker(item, 'enemy'))],
    sources: {
      enemyLayout: {state: scene.state, sourceFrame: scene.frame},
      allyLayout: {state: scene.state, sourceFrame: scene.frame},
    },
    key: 'preview:' + sceneKey,
  };
}

export function previewDetail(item, scene) {
  const frame = scene.frame ?? null;
  const record = {collectionState: 'current', sourceFrame: frame};
  const meta = {sessionId: 'garrison-preview', sourceFrame: frame, latestKnownFrame: scene.latestFrame ?? frame, collectionState: 'current'};
  const basic = {
    id: item.id, name: item.name, enemyId: item.enemyId, hp: item.hp, maxHp: item.maxHp,
    lifecycle: frame === null ? 'pending' : 'active',
    ...(item.x !== null && item.y !== null ? {position: {x: item.x, y: item.y}} : {}),
    fieldStates: {'enemy.hp': record, 'enemy.pos': record, 'enemy.life_status': record},
  };
  const attributes = {0: item.maxHp, ...item.stats};
  const detail = {id: item.id, attributes, rawAttributes: {...attributes}, skills: item.skills,
    fieldStates: {'enemy_detail.attributes': record, 'enemy_detail.rawAttributes': record, 'enemy_detail.skills': record}};
  return {
    basic, detail, basicMeta: meta, detailMeta: meta, connected: scene.state !== 'last_known',
    clock: {connected: scene.gameTime != null, gameTime: scene.gameTime, fixedFrame: scene.latestFrame ?? frame},
  };
}
