import {rotateRange} from '../../shared/map/operators.mjs';

export const cellKey = ({row, col}) => `${row}:${col}`;
export const coordinate = ({row, col}) => `${String.fromCharCode(65 + row)}${col + 1}`;
export const directions = ['上', '右', '下', '左'];
export const professions = {
  PIONEER:'先锋', WARRIOR:'近卫', TANK:'重装', SNIPER:'狙击',
  CASTER:'术师', MEDIC:'医疗', SUPPORT:'辅助', SPECIAL:'特种',
};
export const emptyPlan = () => ({placements:[], events:[]});
const MAX_EVENTS = 2000;
const tokenPrefix = /^token_|^trap_/;

export function boardFromLevel(level, tiles = null, fixed = []) {
  const rows = level.map.length, cols = level.map[0].length;
  const noDeploy = new Set(level.noDeploy.map(cellKey));
  return {
    available:true, rows, cols,
    tiles:level.map.flatMap((line, index) => line.map((tileIndex, col) => {
      const row = rows - 1 - index, key = cellKey({row,col});
      return {...level.tiles[tileIndex], ...tiles?.get(key), row, col, noDeploy:noDeploy.has(key)};
    })),
    markers:fixed,
    sources:{allyLayout:{state:'static'}, enemyLayout:{state:'static'}},
  };
}

export function availableSkills(unit, phase) {
  return unit.skills.filter(([, unlock]) => phase >= unlock);
}

export function configure(unit, config = {}) {
  const phase = Number.isInteger(config.phase) && config.phase >= 0 && config.phase < unit.phases.length
    ? config.phase : unit.phases.length - 1;
  const skills = availableSkills(unit, phase);
  return {phase, skill:skills.some(([id]) => id === config.skill) ? config.skill : skills[0]?.[0] ?? '',
    level:Number.isInteger(config.level) && config.level > 0 && config.level <= (phase === 2 ? 10 : phase === 1 ? 7 : 4)
      ? config.level : phase >= 1 ? 7 : 4};
}

export function summonIds(unit, config) {
  const unrestricted = new Set(unit.tokens.filter(key => !unit.skills.some(slot => slot[2] === key)));
  const chosen = unit.skills.find(slot => slot[0] === config.skill)?.[2];
  if (chosen) unrestricted.add(chosen);
  return [...unrestricted];
}

export function operatorRangePreview(catalog, id, config, tile, direction, skillMode) {
  const unit = catalog.units[id];
  if (!unit) return [];
  const skill = catalog.skills[config.skill];
  const range = skillMode ? skill?.ranges[Math.min(config.level, skill.ranges.length) - 1] : null;
  const shape = catalog.ranges[range || unit.phases[config.phase]];
  return shape?.direction === 1 ? rotateRange(shape.grids, tile.col, tile.row, direction) : [];
}

const unsuitable = new Set(['tile_forbidden','tile_hole','tile_deepwater','tile_start','tile_end',
  'tile_flystart','tile_start_cooperate','tile_end_cooperate','tile_empty','tile_crate','tile_passable_wall_forbidden']);

export function deploymentPosition(tile, unit, occupied) {
  if (!tile || !unit || occupied || tile.noDeploy || unsuitable.has(tile.tileKey) ||
      tile.playerSideMask === 'ENEMY' || !['MELEE','RANGED','ALL'].includes(unit.position)) return false;
  const type = {1:'MELEE',2:'RANGED',3:'ALL'}[tile.buildableType] ?? tile.buildableType;
  if (type === 'ALL') return true;
  return (type === 'MELEE' || type === 'RANGED') && (unit.position === 'ALL' || unit.position === type);
}

export function canDeploy(context, plan, selection, tile) {
  if (!selection || !Object.hasOwn(context.catalog.units,selection.unit)) return false;
  const unit = context.catalog.units[selection.unit];
  if (!unit || context.excluded.has(selection.unit)) return false;
  const owner = selection.owner;
  if (owner) {
    const parent = plan.placements.find(item => !item.owner && !item.card && item.unit === owner);
    if (!parent || !summonIds(context.catalog.units[owner], context.squad[owner]).includes(selection.unit)) return false;
  } else if (selection.card) {
    const count = context.cards.get(selection.unit);
    if (!(count > plan.placements.filter(item => item.card && item.unit === selection.unit).length)) return false;
  } else if (!Object.hasOwn(context.squad,selection.unit) || plan.placements.some(item =>
    !item.owner && !item.card && item.unit === selection.unit)) return false;
  return deploymentPosition(tile, unit, context.fixed.has(cellKey(tile ?? {})) ||
    plan.placements.some(item => cellKey(item) === cellKey(tile ?? {})));
}

function withEvent(plan, placements, kind, item) {
  const {unit,row,col,direction} = item;
  return {placements, events:[...plan.events, {kind,unit,row,col,direction}].slice(-MAX_EVENTS)};
}

export function place(context, plan, selection, tile, direction) {
  if (!Number.isInteger(direction) || !directions[direction] || !canDeploy(context,plan,selection,tile)) return plan;
  const item = {unit:selection.unit, row:tile.row, col:tile.col, direction,
    owner:selection.owner || '', card:Boolean(selection.card)};
  return withEvent(plan,[...plan.placements,item],'deploy',item);
}

export function withdraw(plan, item) {
  const removed = plan.placements.filter(other => cellKey(other) === cellKey(item) ||
    (!item.owner && !item.card && other.owner === item.unit));
  if (!removed.length) return plan;
  const wanted = new Set(removed.map(cellKey));
  return removed.reduce((result, entry) => withEvent(result,result.placements,'withdraw',entry),
    {...plan,placements:plan.placements.filter(other => !wanted.has(cellKey(other)))});
}

export function turn(plan, item, direction) {
  if (!Number.isInteger(direction) || !directions[direction] || item.direction === direction) return plan;
  const moved = {...item,direction};
  return withEvent(plan,plan.placements.map(other => cellKey(other) === cellKey(item) ? moved : other),'turn',moved);
}

export function sanitizeSquad(catalog, value) {
  return Object.fromEntries(Object.entries(value || {}).flatMap(([id, config]) =>
    catalog.units[id]?.recruitable && config && typeof config === 'object'
      ? [[id, configure(catalog.units[id], config)]] : []));
}

export function sanitizePlan(context, input) {
  let plan = emptyPlan();
  const placements = Array.isArray(input?.placements) ? input.placements : [];
  // Parent placements are established before validating their summons.
  const sorted = [...placements].sort((a,b) => Number(Boolean(a?.owner)) - Number(Boolean(b?.owner)));
  for (const item of sorted.slice(0, context.tiles.size)) {
    if (!item || ![item.row,item.col,item.direction].every(Number.isInteger) ||
        typeof item.unit !== 'string' || (item.owner && (typeof item.owner !== 'string' || !tokenPrefix.test(item.unit)))) continue;
    plan = place(context,plan,item,context.tiles.get(cellKey(item)),item.direction);
  }
  const events = Array.isArray(input?.events) ? input.events : [];
  return {placements:plan.placements, events:events.slice(-MAX_EVENTS).filter(item =>
    item && ['deploy','withdraw','turn'].includes(item.kind) && Object.hasOwn(context.catalog.units,item.unit) &&
    Number.isInteger(item.direction) && directions[item.direction] &&
    Number.isInteger(item.row) && Number.isInteger(item.col) && context.tiles.has(cellKey(item)))
    .map(({kind,unit,row,col,direction}) => ({kind,unit,row,col,direction}))};
}
