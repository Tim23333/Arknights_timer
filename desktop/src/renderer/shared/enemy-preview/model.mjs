// Modifier ordering and target predicates follow tomimi.dev at caef12f
// (statHelpers.ts). Game-observed presets never go through stage runes twice.
const matches = (enemy, target) => {
  if (target === 'ALL') return true;
  if (target.startsWith('not_')) return !matches(enemy, target.slice(4));
  if (target.includes('&')) return target.split('&').every(part => matches(enemy, part));
  return [enemy.key, enemy.template, ...(enemy.types || []), ...(enemy.traits || [])].includes(target);
};

function applyGroups(base, groups) {
  return Object.fromEntries(Object.entries(base).map(([key, value]) => {
    let initialAdd = 0, initialMul = 1, finalAdd = 0, finalMul = 1, changed = false;
    for (const group of groups) {
      for (const mod of group.mods || []) {
        if (mod.key !== key || !Number.isFinite(mod.value)) continue;
        if (mod.mode === 'add') {
          if (mod.order === 'initial') initialAdd += mod.value;
          else finalAdd += mod.value;
        } else if (mod.mode === 'mul') {
          if (mod.order === 'initial') initialMul += mod.value;
          else finalMul *= mod.value;
        } else continue;
        changed = true;
      }
    }
    if (!changed) return [key, value];
    const computed = ((value + initialAdd) * initialMul + finalAdd) * finalMul;
    const scale = key === 'hp' && computed < 100 ? 10 : ['hp','atk','def','res'].includes(key) ? 1 : 100;
    return [key, Math.round(Math.max(0, computed) * scale) / scale];
  }));
}

function collectGroups(enemy, context, scenario, projection) {
  const overrides = scenario?.modifierOverrides || {};
  const applicable = [...(context?.modifiers || []), ...projection.rules].filter(group =>
    group.targets?.some(target => typeof target === 'string' && matches(enemy, target)));
  const removedStageRule = applicable.some(group => group.baseIncluded && overrides[group.id] === false);
  const canRebase = removedStageRule && Boolean(enemy.rawStats);
  const groups = applicable.filter(group => overrides[group.id] !== false && (!group.baseIncluded || canRebase));
  const missing = [...projection.issues];
  if (removedStageRule && !canRebase) missing.push('缺少未修正的关卡属性');
  return {groups, missing, input:canRebase ? enemy.rawStats : enemy.stats};
}

function current(snapshot, stage) {
  const reference = stage?.meta;
  const source = snapshot?.meta;
  return Boolean(source?.sessionId && reference?.sessionId === source.sessionId &&
    source.policyGeneration === reference.policyGeneration &&
    source.collectionState === 'current' && reference.collectionState === 'current' &&
    snapshot.levelId && stage.stage?.levelId === snapshot.levelId);
}

export function buildEnemyPreview({snapshot, stage, scenario} = {}) {
  const empty = {state:'unavailable', rows:[], routes:[], conditions:[], hypothetical:false};
  if (!current(snapshot, stage)) return empty;
  const context = snapshot.context;
  const hypothetical = Boolean(context && scenario);
  const selected = hypothetical ? scenario : null;
  const projection = selected ? resolveRo6Scenario(snapshot,selected) : {rules:[],issues:[],replace:null};
  const actions = new Map(), actualActions = new Map();
  for (const item of snapshot.actions || []) {
    const observedRoutes = actualActions.get(item.enemyKey) || [];
    observedRoutes.push(item);
    actualActions.set(item.enemyKey,observedRoutes);
    if (hypothetical && item.condition === 'confirmed') continue;
    if (selected?.branch && item.branch && item.branch !== selected.branch) continue;
    const replace = projection.replace?.from === item.enemyKey;
    const key = replace ? projection.replace.to : item.enemyKey;
    const rows = actions.get(key) || [];
    rows.push(replace ? {...item,enemyKey:key,originalEnemyKey:item.enemyKey} : item);
    actions.set(key, rows);
  }
  const conditions = [...(context?.unknown || [])];
  const actualRows = (snapshot.enemies || []).map(enemy => ({...enemy,base:enemy.stats || {},
    actions:actualActions.get(enemy.key) || []}));
  const rows = (snapshot.enemies || []).filter(enemy => projection.replace?.from !== enemy.key).map(enemy => {
    const {groups, missing, input} = collectGroups(enemy, context, selected, projection);
    const base = enemy.stats || {};
    const stageAdjusted = applyGroups(input || {}, groups.filter(group => group.stageRule));
    return {...enemy, base, preview:applyGroups(stageAdjusted, groups.filter(group => !group.stageRule)), groups, missing,
      actions:actions.get(enemy.key) || []};
  });
  return {state:'current', rows, actualRows, routes:snapshot.routes || [], conditions, hypothetical,
    context, issues:snapshot.issues || {}, frame:snapshot.meta.sourceFrame, levelId:snapshot.levelId};
}

export function retainEnemyObservations(history, incoming) {
  for (const item of incoming || []) {
    if (!item.id || !item.key || !Number.isInteger(item.frame)) continue;
    const existing = history.get(item.id);
    if (existing && existing.key !== item.key) continue;
    const values = {...existing?.values};
    for (const [key, value] of Object.entries(item.stats || {})) {
      const frame = item.frames?.[key] ?? item.frame;
      if (Number.isFinite(value) && Number.isInteger(frame) && (!values[key] || values[key].frame > frame)) {
        values[key] = {value, frame};
      }
    }
    history.set(item.id, {id:item.id, key:item.key, values});
  }
}
import {resolveRo6Scenario} from './ro6.mjs';

