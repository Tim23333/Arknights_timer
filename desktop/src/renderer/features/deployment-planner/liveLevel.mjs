import {operatorUnitId} from '../roguelike/formation.mjs';
import {levelPath, stageKey} from '../stage-simulator/stageMatch.mjs';
import {applicableRules, variantList} from './levelRules.mjs';
import {configure} from './model.mjs';

const fragments = rows => (rows ?? []).map(row => ({...row,
  actions:(row.actions ?? []).filter(action => action.actionType === 'SPAWN' && action.key)}));

export function matchDeploymentNode(stages, target) {
  const path = levelPath(target?.levelId);
  if (!path.includes('/')) return null;
  const matches = (stages ?? []).filter(row => levelPath(row.path) === path);
  return matches.length === 1 ? matches[0] : null;
}

export function matchDeploymentBattle(stages, battle) {
  const path = levelPath(battle?.levelId);
  if (!path) return null;
  if (path.includes('/')) return matchDeploymentNode(stages,battle);
  const matches = stages.filter(row => stageKey(row.path) === path && battle.stageId &&
    (row.id === battle.stageId || row.aliases?.includes(battle.stageId)));
  return matches.length === 1 ? matches[0] : null;
}

export function nodePlacementVariant(record, variant) {
  return variant === 'elite' && variantList(record).includes('hard') ? 'hard' : 'normal';
}

const enableGroup = 'level_hidden_group_enable';
const disableGroup = 'level_hidden_group_disable';
const replaceEnemy = 'level_enemy_replace';
const routeRuleKeys = new Set([enableGroup,disableGroup,replaceEnemy]);
const parameter = (rule, key) => rule.blackboard?.find(row => row.key === key)?.valueStr;

function projectNodeSpawns(record, variant, routingRunes) {
  const rules = applicableRules({runes:routingRunes},variant === 'elite' ? 'hard' : 'normal',[]);
  const declared = new Set(routingRunes.filter(rule => rule.key === enableGroup).map(rule => parameter(rule,'key')));
  const enabled = new Set(rules.filter(rule => rule.key === enableGroup).map(rule => parameter(rule,'key')));
  const disabled = new Set(rules.filter(rule => rule.key === disableGroup).map(rule => parameter(rule,'key')));
  const replacements = new Map(rules.filter(rule => rule.key === replaceEnemy && parameter(rule,'key') && parameter(rule,'value'))
    .map(rule => [parameter(rule,'key'),parameter(rule,'value')]));

  function project(fragments, replace = false) {
    return fragments.map(fragment => ({...fragment,actions:fragment.actions.flatMap(action => {
      const group = action.hiddenGroup;
      if (group && (disabled.has(group) || declared.has(group) && !enabled.has(group))) return [];
      // Undetermined groups and random packs remain candidates in the route panel.
      const key = replace ? replacements.get(action.key) ?? action.key : action.key;
      return [{...action,key,hiddenGroup:enabled.has(group) ? undefined : group}];
    })}));
  }

  return {...record,waves:record.waves.map(wave => ({...wave,fragments:project(wave.fragments,true)})),
    branches:Object.fromEntries(Object.entries(record.branches).map(([key,rows]) => [key,project(rows)]))};
}

export function levelFromNode(target, record, snapshotId, routingRunes = record?.runes) {
  const path = levelPath(target?.levelId);
  if (!path.includes('/')) return null;
  if (!record || (record.snapshotId ?? null) !== snapshotId || levelPath(record.stage?.path) !== path) return null;
  return projectNodeSpawns(record,target.variant,routingRunes);
}

export function levelFromSimulatorNode(target, stage) {
  const {config,snapshotId = null} = stage;
  const record = levelFromBattle({...target,levelId:levelPath(target.levelId)},config);
  if (!record) return null;
  // A simulator-only board may lack the requested variant's wave configuration.
  if (target.variant === 'elite' && !(config.ELITE && config.elite_mods)) {
    return {...record,snapshotId,waves:[],branches:{},routes:[],extraRoutes:[]};
  }
  const rules = [];
  function add(difficultyMask, key, params) {
    rules.push({difficultyMask,key,blackboard:Object.entries(params).map(([key,valueStr]) => ({key,valueStr}))});
  }
  for (const [mask,variant,mods] of [['NORMAL',config.NORMAL,config.n_mods],
    ['FOUR_STAR',config.ELITE,config.elite_mods],['ALL',null,config.all_mods]]) {
    if (variant?.groupKey) add(mask,enableGroup,{key:variant.groupKey});
    for (const mod of (mods ?? []).flatMap(group => group.mods ?? [])) {
      if (routeRuleKeys.has(mod.key) && mod.valueStr) add(mask,mod.key,{key:mod.valueStr});
    }
  }
  for (const [key,value] of Object.entries(config.elite_runes?.enemy_replace ?? {})) {
    add('FOUR_STAR',replaceEnemy,{key,value});
  }
  return levelFromNode(target,{...record,snapshotId},snapshotId,rules);
}

// A current PC board can supply the editable grid even when the deployment pack
// predates the level. Borrow playback routes only for the same tile layout.
export function levelFromBattle(battle, config) {
  const board = battle?.board;
  const reference = config?.mapData;
  if (!board?.available && !reference?.map?.length) return null;
  const map = board?.available ? Array.from({length:board.rows},() => Array(board.cols)) : reference.map;
  if (board?.available) board.tiles.forEach(({row,col},index) => {map[board.rows-1-row][col] = index;});
  const tiles = board?.available ? board.tiles : reference.tiles.map(([tileKey,heightType,passableMask,blackboard,buildableType]) =>
    ({tileKey,heightType,passableMask,blackboard,buildableType}));
  const matches = !board?.available || reference?.map?.length === board.rows && reference.map.every((line,i) =>
    line.length === board.cols && line.every((index,j) => reference.tiles[index]?.[0] === board.tiles[map[i][j]].tileKey));
  const data = matches ? config : {};
  const facing = {UP:0,RIGHT:1,DOWN:2,LEFT:3};
  const fixed = (data.traps ?? []).filter(trap => trap.pos && trap.key).map(trap => ({
    ...trap.pos,unit:trap.key,alias:trap.alias,hidden:trap.hidden,facing:facing[trap.direction],
    skillIndex:trap.skillIndex,level:trap.level,
  }));
  return {stage:{id:battle.stageId || data.id || battle.levelId,path:battle.levelId.toLowerCase(),
    name:battle.stageName,code:data.code,aliases:[]},map,tiles,noDeploy:[],exclude:[],
    options:Object.fromEntries(['characterLimit','initialCost','maxCost','costIncreaseTime']
      .filter(key => data[key] != null).map(key => [key,data[key]])),runes:[],optionalRunes:{},
    normal:{fixed,cards:(data.token_cards ?? []).map(card => ({unit:card.key,count:card.count}))},hard:null,
    routes:data.routes ?? [],extraRoutes:data.extra_routes ?? [],
    waves:(data.waves ?? []).map(wave => ({...wave,fragments:fragments(wave.fragments)})),
    branches:Object.fromEntries(Object.entries(data.branches ?? {}).map(([id,row]) => [id,fragments(row.phases)]))};
}

export function battleSquad(catalog, rows) {
  const squad = {};
  for (const row of rows ?? []) {
    const id = operatorUnitId(catalog,row);
    if (!id) continue;
    const unit = catalog.units[id];
    squad[id] = configure(unit,{phase:row.phase,skill:row.skillId || unit.skills[row.skillIndex]?.[0],level:row.skillLvl});
  }
  return squad;
}

