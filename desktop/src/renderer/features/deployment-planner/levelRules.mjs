import {cellKey} from './model.mjs';

const difficulty = {normal:'NORMAL',hard:'FOUR_STAR'};

export function variantList(level) {
  return level.hard || level.runes.some(rule => rule.difficultyMask === difficulty.hard)
    ? ['normal','hard'] : ['normal'];
}

export function applicableRules(level,variant,optional) {
  return [...level.runes.filter(rule => ['ALL',difficulty[variant],null,undefined].includes(rule.difficultyMask)),
    ...[...optional].flatMap(id => level.optionalRunes[id] || [])];
}

export function fixedSetup(level,variant,rules,selections,tiles) {
  const setup = variant === 'hard' ? level.hard : null;
  const enabled = new Map();
  const random = [];
  for (const rule of rules) {
    const params = rule.blackboard ?? [];
    if (rule.key === 'level_predefines_enable') {
      for (const param of params) enabled.set(param.key,Boolean(param.value));
    }
    if (rule.key === 'level_predefine_tokens_random_spawn_on_tile') {
      const tile = params.find(param => param.key === 'tile')?.valueStr;
      const unit = params.find(param => param.key === 'token_key')?.valueStr;
      if (unit && tile) random.push({unit,tile,positions:tiles.filter(row => row.tileKey === tile)});
    }
  }
  const fixed = new Map();
  for (const placement of [...level.normal.fixed,...(setup?.fixed ?? [])]) {
    if (!(enabled.get(placement.alias) ?? enabled.get(placement.unit) ?? !placement.hidden)) continue;
    fixed.set(cellKey(placement),{...placement,direction:placement.facing});
  }
  for (const [index,choice] of random.entries()) {
    const position = choice.positions.find(tile => cellKey(tile) === selections[index]);
    if (position && !fixed.has(cellKey(position))) {
      fixed.set(cellKey(position),{row:position.row,col:position.col,direction:0,unit:choice.unit});
    }
  }
  return {fixed:[...fixed.values()],random,cards:new Map(
    [...level.normal.cards,...(setup?.cards ?? [])].map(card => [card.unit,card.count]))};
}
