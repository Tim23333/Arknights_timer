// Scenario data from tomimi.dev caef12f, RO6 level_rogue6_1-4 and the
// RO6 black difficulty/relic tables. These rules apply to hypothetical inputs.
const stage = 'level_rogue6_1-4';
const elite = {id:'ro6:elite',name:'紧急作战',targets:['ALL'],stageRule:true,
  mods:['hp','atk','def'].map(key => ({key,mode:'mul',value:1.2}))};
const hiddenCaches = {id:'rogue_6_relic_final_3',name:'怦然信标',targets:['ALL'],
  mods:[{key:'hp',mode:'mul',value:1.2}]};
const strongEnemy = {id:'rogue_6_relic_fight_30',name:'探测先锋',
  targets:['enemy_2137_shsdgo'],mods:['hp','atk'].map(key => ({key,mode:'mul',value:1.2}))};
export const ro6Relics = [hiddenCaches,strongEnemy];

export function resolveRo6Scenario(snapshot, selection) {
  const context = snapshot.context;
  const supportedStage = snapshot.levelId.toLowerCase().endsWith('/' + stage) &&
    context.topicId === 'rogue_6' && context.difficulty === 0 && context.variant === 'normal';
  const rules = [], issues = [];
  let replace = null;
  if (selection.variant && selection.variant !== context.variant) {
    if (supportedStage && selection.variant === 'elite' &&
        snapshot.enemies?.some(item => item.key === 'enemy_1024_mortar_2')) {
      rules.push(elite);
      replace = {from:'enemy_1024_mortar',to:'enemy_1024_mortar_2'};
    } else issues.push('该关卡变体缺少已核验的预设');
  }
  if (selection.difficulty != null && selection.difficulty !== context.difficulty) {
    if (!supportedStage || selection.difficulty < 0 || selection.difficulty > 4) {
      issues.push('该难度缺少已核验的计算条件');
    }
  }
  for (const [id, enabled] of Object.entries(selection.relicOverrides || {})) {
    const rule = ro6Relics.find(item => item.id === id);
    const held = context.relics?.some(item => item.id === id);
    if (enabled && rule && supportedStage && Array.isArray(context.relics) && !held) rules.push(rule);
    else if (enabled !== Boolean(held)) issues.push('藏品 ' + id + ' 尚无可核验的修正');
  }
  return {rules,issues,replace};
}
