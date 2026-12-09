import type {RelicDefinition, ResolvedRelic} from '$lib/data/is/relicTypes';
import {filterModCondition} from '$lib/functions/statHelpers';
import type {Effects, ModGroup, RogueTopic} from '$lib/types';

interface FloorEffect {
  id: string; iconId?: string; shared_id?: string; level?: number;
  name_zh?: string; innerName_zh?: string; tooltip_zh?: string; effects: Effects;
}
interface Difficulty {difficulty: number; floorBuff?: number | {hp: number; atk: number}; effects: Effects}

export interface BattleInputs {
  variant?: string;
  difficulty?: number;
  difficultyMode?: 'normal' | 'deepseek';
  floor?: number;
  gold?: number;
  configured?: boolean;
  relics?: {id: string; count?: number}[];
  effects?: string[];
  modifiers?: {id: string; targets: string[]; mods: Effects[0]['mods']}[];
}

const folderByTopic: Partial<Record<RogueTopic, string>> = {
  rogue_phantom: 'phantom', rogue_mizuki: 'mizuki', rogue_sami: 'sami',
  rogue_skz: 'sarkaz', rogue_yan: 'sui', rogue_black: 'black',
};
const tables = import.meta.glob('./vendor/lib/data/is/*/*.json', {eager: true, import: 'default'});
const scale = (hp: number, atk: number, targets = ['ALL']) => [{
  targets, mods: [{key:'hp', value:hp, mode:'mul'}, {key:'atk', value:atk, mode:'mul'}],
}] as Effects;

const topics: RogueTopic[] = ['rogue_phantom','rogue_mizuki','rogue_sami','rogue_skz','rogue_yan','rogue_black'];
const floorCounts = [6,6,7,7,7,6];
const topicGroups = [
  {'幻觉':2,'剧目':1}, {'大群的呼唤':2,'委托':1}, {'坍缩范式':4,'深埋迷境':1},
  {'年代':1}, {'岁时':1}, {'区域效果':1},
];
const effectChoice = (effect: FloorEffect) => effect.level === 0 ? effect.id : effect.iconId ?? effect.id;
const extraEffects: Partial<Record<RogueTopic, (FloorEffect & {group:string})[]>> = {
  rogue_phantom:[
    {id:'rogue_1_capsule_8',name_zh:'《七丘的狼母》',group:'剧目',
      effects:[{targets:['NOT_PHCS_BOSS'],mods:[{key:'ms',value:.5,mode:'mul'}]}]},
    {id:'rogue_1_capsule_21',name_zh:'猩红《七丘的狼母》',group:'剧目',
      effects:[{targets:['NOT_PHCS_BOSS'],mods:[{key:'hp',value:2,mode:'mul'},{key:'ms',value:.25,mode:'mul'}]}]},
  ],
  rogue_mizuki:[{id:'mizuki_mission',name_zh:'启用委托修正',group:'委托',effects:scale(1.3,1.3)}],
  rogue_sami:[{id:'sami_portal',name_zh:'众我（防御法抗效果）',group:'深埋迷境',effects:[{targets:['ALL'],mods:[
    {key:'weight',value:1,mode:'add'},{key:'ms',value:.5,mode:'mul'},
    {key:'def',value:800,mode:'add',order:'initial'},{key:'res',value:30,mode:'add',order:'initial'},
  ]}]}],
  rogue_black:[{id:'rogue_6_variation_7',name_zh:'乌托邦 · 源石之城',group:'区域效果',effects:[]}],
};

export function getConditionOptions(topicId: string) {
  const index = /^rogue_([1-6])$/.test(topicId) ? Number(topicId.at(-1)) - 1 : -1;
  if (index < 0) return null;
  const topic = topics[index];
  const data = createStageConditions(topic);
  return {floors:floorCounts[index], difficulties:data.difficulties.map(row => row.difficulty),
    hasDifficultyMode:topic === 'rogue_skz', groups:topicGroups[index],
    relics:data.relics.map(relic => ({id:relic.id,name:relic.name.zh,detail:relic.tooltip.zh,
      exclusive:data.exclusiveRelics.has(relic.id),stages:relic.stages?.map(stage => stage.suffix)})),
    effects:data.editableEffects.map(effect => ({id:effect.id,group:effect.group,
      choice:effectChoice(effect),exclusive:effect.shared_id,rank:effect.level,name:effect.name_zh ?? effect.innerName_zh ?? effect.id,
      detail:effect.tooltip_zh})),
  };
}

export function createStageConditions(topic?: RogueTopic) {
  const prefix = `./vendor/lib/data/is/${folderByTopic[topic]}/`;
  const entries = Object.entries(tables).filter(([path]) => path.startsWith(prefix));
  const data = <T>(pattern: RegExp) => entries.filter(([path]) => pattern.test(path.split('/').at(-1)))
    .flatMap(([, rows]) => rows as T[]);
  const relics = data<RelicDefinition>(/^relics/);
  const exclusiveRelics = new Set(data<RelicDefinition>(/^relics_phantom_hard/).map(relic => relic.id));
  const difficulties = data<Difficulty>(/^difficulty_mods/);
  const disasters = data<FloorEffect>(/^disasters/);
  const catalogGroups = [[/^weather/,'区域效果'],[/^chaos/,'坍缩范式'],[/^variations_phantom/,'幻觉'],
    [/^variations_mizuki/,'大群的呼唤'],[/^sui_wrath/,'岁时'],[/^disasters/,'年代']] as const;
  const editableEffects = [...catalogGroups.flatMap(([pattern,group]) => data<FloorEffect>(pattern)
    .map(effect => ({...effect,group}))), ...(extraEffects[topic] ?? [])];

  function enabledEffects(inputs: BattleInputs) {
    const difficulty = inputs.difficultyMode === 'deepseek' ? 0 : inputs.difficulty ?? 0;
    const rank = difficulty <= 5 ? 1 : difficulty <= 11 ? 2 : 3;
    const chosen = new Set(inputs.effects ?? []);
    const count = new Map<string,number>(), slots = new Set<string>();
    const groups = topicGroups[topics.indexOf(topic)] ?? {};
    return editableEffects.filter(effect => {
      if (!chosen.has(effectChoice(effect)) && !chosen.has(effect.id)) return false;
      if (effect.level && effect.level !== rank) return false;
      const slot = effect.shared_id ?? effect.iconId ?? effect.id;
      const used = count.get(effect.group) ?? 0;
      if (slots.has(slot) || used >= groups[effect.group]) return false;
      slots.add(slot);
      count.set(effect.group,used+1);
      return true;
    });
  }

  function build(inputs: BattleInputs, selected: readonly ResolvedRelic[], activeDisasters: FloorEffect[], stageType: string) {
    const difficulty = inputs.difficulty ?? 0;
    const deepseek = topic === 'rogue_skz' && inputs.difficultyMode === 'deepseek';
    const floor = (inputs.floor ?? 1) + Number(topic === 'rogue_black' &&
      selected.some(relic => relic.id === 'rogue_6_relic_artifact_5'));
    const row = difficulties.find(item => item.difficulty === difficulty);
    const difficultyEffects = deepseek ? [[{targets:['ALL'],mods:[
      {key:'hp',value:.25 * 2 ** floor,mode:'mul'},{key:'atk',value:.25 * 2 ** floor,mode:'mul'},
      {key:'def',value:.5 * 1.2 ** floor,mode:'mul'},
    ]}]] as Effects[] : difficulties.filter(item => item.difficulty <= difficulty && item.effects.length)
      .map(item => item.effects);
    const diff: ModGroup | null = difficultyEffects.length
      ? {key:'difficulty', mods:difficultyEffects as ModGroup['mods'], stackType:'mul'} : null;
    const others: ModGroup[] = [];
    const ordinaryGroups: Effects[] = [];
    function add(key: string, effects: Effects[], operation?: ModGroup['operation']) {
      const applicable = effects.map(group => group?.filter(effect => filterModCondition(effect, stageType)) as Effects)
        .filter(group => group?.length);
      if (!applicable.length) return;
      ordinaryGroups.push(...applicable);
      others.push({key, mods:applicable as ModGroup['mods'], ...(operation ? {operation} : {})});
    }
    const buff = deepseek ? null : row?.floorBuff;
    if (typeof buff === 'number' && buff) {
      add('floor_diff', [scale((1 + buff) ** floor, (1 + buff) ** floor)]);
    } else if (buff && typeof buff === 'object') {
      add('floor_diff', [scale(buff.hp ** floor, buff.atk ** floor)]);
      if (topic === 'rogue_black') {
        add('floor_diff', [scale(Math.round(buff.hp ** 5 * 100) / 100,
          Math.round(buff.atk ** 5 * 100) / 100, ['trap_324_shmbmb'])]);
      }
    }
    if (inputs.configured && topic === 'rogue_skz' && difficulty <= 2) {
      add('low_diff',[scale([.8,.85,.9][difficulty],1)]);
    }
    if (inputs.configured && topic === 'rogue_yan') {
      if (stageType === 'BATTLE_SKY' && difficulty < 7) add('sky_low_diff',[scale(.5,.75)]);
      if (difficulty <= 1) add('low_diff',[scale(.8 + difficulty * .1,.8 + difficulty * .1)]);
    }
    const exclusive = selected.find(relic => exclusiveRelics.has(relic.id));
    for (const relic of selected) if (!exclusiveRelics.has(relic.id) || relic === exclusive) add(relic.id,[relic.effects]);
    const effects = enabledEffects(inputs);
    const scenarioDisaster = effects.find(effect => effect.group === '年代');
    if (scenarioDisaster) add('disaster',[scenarioDisaster.effects],'times');
    else add('disaster',activeDisasters.map(effect => effect.effects),'times');
    add('floor_effect',effects.filter(effect => effect.group !== '年代').map(effect => effect.effects),'times');
    if (topic === 'rogue_black' && effects.some(effect => effect.id === 'rogue_6_variation_7')) {
      const gold = Math.min(100,Math.max(0,inputs.gold ?? 0));
      add('rogue_6_variation_7',[[{targets:['ALL'],mods:[
        {key:'hp',value:gold * .01,mode:'mul',order:'initial'},
        {key:'atk',value:gold * .004,mode:'mul',order:'initial'},
      ]}]],'times');
    }
    for (const modifier of inputs.modifiers ?? []) {
      add(modifier.id, [[{targets:modifier.targets, mods:modifier.mods}] as Effects]);
    }
    return {diff, others, effectGroups:[difficultyEffects, ordinaryGroups]};
  }

  return {relics, exclusiveRelics, difficulties, editableEffects, disasters, build};
}
