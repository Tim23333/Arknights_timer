import {parseStats} from '$lib/functions/statHelpers';
import type {EnemyDBEntry, Position, WaveAction} from '$lib/types';
import type {createStageScenario} from './scenario';
import {routeMotion, routePoints} from '../../../shared/map/routeGeometry.mjs';

type BuiltScenario = ReturnType<ReturnType<typeof createStageScenario>['build']>;
type RouteDefinition = {
  motionMode?: string | number;
  startPosition?: Position;
  endPosition?: Position;
  spawnOffset?: {x?:number; y?:number};
  checkpoints?: {type: string | number; position?: Position; time?: number; reachOffset?: {x?:number; y?:number}}[];
};

export function offlineBoard(config: BuiltScenario['scenario']['config']) {
  const {map, tiles} = config.mapData;
  const rows = map.length, cols = map[0].length;
  return {
    available: true, rows, cols, layer: 'base', revision: config.id,
    tiles: map.flatMap((line, index) => line.map((tileIndex, col) => {
      const [tileKey,heightType,passableMask,blackboard,buildableType] = tiles[tileIndex] ?? [];
      return {row:rows - 1 - index,col,tileKey,heightType,passableMask,blackboard,buildableType};
    })),
    markers: [], unplaced: [],
  };
}

function checkpoints(routes: RouteDefinition[] | null | undefined, prefix: string) {
  return (routes ?? []).flatMap((route, index) => {
    if (!route || ['E_NUM','2',2].includes(route.motionMode ?? '') || !route.startPosition || !route.endPosition) return [];
    return [{id:`${prefix}:${index}`,points:routePoints(route),motion:routeMotion(route.motionMode)}];
  });
}

export function offlineEnemyPreview({scenario, runtimeOptions}: BuiltScenario) {
  const {config, enemies, persistentStatMods, waveData} = scenario;
  const {eliteMode, specialMods} = runtimeOptions;
  const byEnemy = new Map<string, {routeId: string; wave?: number; condition: string}[]>();
  const replacements = eliteMode ? config.elite_runes?.enemy_replace ?? {} : {};
  function record(action: WaveAction, prefix: string, condition: string, wave?: number) {
    if (action.actionType !== 'SPAWN' || !action.key) return;
    const key = prefix === 'normal' ? replacements[action.key] ?? action.key : action.key;
    const routeId = `${prefix}:${action.routeIndex}`;
    const entries = byEnemy.get(key) ?? [];
    const duplicate = entries.find(item => item.routeId === routeId && item.wave === wave);
    if (!duplicate) entries.push({routeId,wave,condition});
    byEnemy.set(key, entries);
  }
  // Add the resolved waves first so configured candidates never overwrite the current selection.
  waveData.forEach((wave, index) => wave.fragments.forEach(fragment =>
    fragment.actions.forEach(action => record(action,'normal','scheduled',index))));
  config.waves.forEach((wave, index) => wave.fragments.forEach(fragment =>
    fragment.actions.forEach(action => record(action,'normal','conditional',index))));
  for (const branch of Object.values(config.branches ?? {})) {
    for (const phase of branch.phases) {
      for (const action of phase.actions) record(action,'extra','conditional');
    }
  }
  const definitions = new Map(enemies.map(enemy => [enemy.stageId,enemy]));
  const rows = [...byEnemy].flatMap(([key, actions]) => {
    const enemy = definitions.get(key);
    if (!enemy) {
      const unavailable = config.previewMissingEnemies?.[key];
      return [{key,template:key,name:unavailable?.name ?? key,types:[],base:{},actions,
        missing:['此敌人缺少可核验的数值资料']}];
    }
    const stats = parseStats(enemy as unknown as EnemyDBEntry, persistentStatMods, 0, specialMods, {recordMods:false});
    const base = Object.fromEntries(Object.entries(stats).filter(([,value]) => Number.isFinite(value)));
    const types = enemy.type.filter(type => ['NORMAL','ELITE','BOSS'].includes(type));
    return [{key, template:enemy.key, name:enemy.name_zh ?? enemy.key, types, base, actions, missing:[]}];
  });
  const routes = [
    ...checkpoints(config.routes as RouteDefinition[], 'normal'),
    ...checkpoints(config.extra_routes as RouteDefinition[], 'extra'),
  ];
  const unavailable = rows.filter(row => row.missing?.length).map(row => row.key);
  return {state:'offline', levelId:config.levelId, name:config.name_zh, rows, routes,
    issues:unavailable.length ? {enemyDefinitions:unavailable} : {}, conditions:[]};
}
