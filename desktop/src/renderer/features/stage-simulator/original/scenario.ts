import {get, writable} from 'svelte/store';
import {enemyDatabase, trapLookup} from '$lib/assetTables.mjs';
import branchInfo from '$lib/data/stages/branch_info.json';
import {getSelectableStagePhases, getStageBehavior, getStagePhaseBehavior, getTimelineScrollActionIndex} from '$lib/components/StageSimulator/config/stageBehaviors';
import type {SimulationMode} from '$lib/components/StageSimulator/objects/GameConfig.svelte.js';
import {OfflineStageRuntime} from '$lib/components/StageSimulator/objects/StageRuntime';
import {createRelicSelectionStore, resolveRelic} from '$lib/functions/relicSelection';
import {compileSpecialMods, normalizeEnemyDefinitions} from '$lib/functions/statHelpers';
import {buildWaveScenario, compileHiddenGroups, generateBranchTimeline, getBaseCount, getBonusEnemies,
  getEnemyCountPermutations, getOptions, getRandomChance, getRandomGroups, handleOptionsUpdate,
  isChestBranch, type ResolvedWavePermutation} from '$lib/functions/waveHelpers';
import {prepareStage} from '$lib/server/stageLoad';
import type {Effects, Enemy, EnemyDBEntry, MapConfig, ModGroup, RogueTopic, StatMods, WaveAction} from '$lib/types';
import {createStageConditions, type BattleInputs} from './stageConditions';

interface StageVariant {
  groupKey: string | null;
  permutations: ResolvedWavePermutation[];
  max_permutations?: number;
}

export interface StageData {
  snapshotId?: string | null;
  config: MapConfig & {NORMAL?: StageVariant; ELITE?: StageVariant};
  enemies: Record<string, Enemy>;
  models?: Record<string, unknown>;
}

export interface PlaybackOptions {
  signal?: AbortSignal;
  variant?: 'normal' | 'elite';
  battleInputs?: BattleInputs;
  seed?: number;
  onChange?: () => void;
}

const topics: RogueTopic[] = [
  'rogue_phantom', 'rogue_mizuki', 'rogue_sami', 'rogue_skz', 'rogue_yan', 'rogue_black',
];
const autoOnly = new Set(['skzjkl_stage_2', 'amiy_blink_1', 'amiy_blink_2']);
const defaultRelics: Record<string, string> = {
  ro4_b_4_b:'rogue_4_relic_explore_7', ro4_b_5_b:'rogue_4_relic_explore_7',
  ro4_b_7:'rogue_4_relic_final_6',
  'level_rogue6_s-1':'rogue_6_relic_final_7', 'level_rogue6_b-6':'rogue_6_relic_final_3',
};
const eliteRelics: Record<string, string> = {
  'level_rogue4_b-4':'rogue_4_relic_final_6', 'level_rogue4_b-4-b':'rogue_4_relic_final_6',
  'level_rogue4_b-5':'rogue_4_relic_final_6', 'level_rogue4_b-5-b':'rogue_4_relic_final_6',
  'level_rogue4_b-8':'rogue_4_relic_final_10',
};

// Equivalent to the stage predicates used by the pinned themed pages.
function stageType(config: MapConfig, topic: RogueTopic | undefined) {
  if (config.levelId.includes('_b-')) return 'BATTLE_BOSS';
  if (topic === 'rogue_yan' && config.levelId.includes('_sv-')) return 'BATTLE_SKY';
  if (topic === 'rogue_black' && config.tags?.includes('savage')) return 'BATTLE_SAVAGE';
  return '';
}

function entity(key: string, config: MapConfig) {
  const id = key?.split('#')[0] ?? '';
  const trapId = config.traps?.find(trap => trap.alias === key || trap.alias === id)?.key;
  const enemyId = config.enemies?.find(enemy => enemy.id === id)?.prefabKey ?? id;
  const prefab = trapId ?? enemyId;
  const info = trapLookup[prefab] ?? enemyDatabase[prefab];
  return {key: prefab, name: info?.name_zh ?? info?.name ?? prefab};
}

export function createStageScenario(stage: StageData, options: PlaybackOptions) {
  const emptyVariant = {groupKey: null, permutations: []};
  const config = {...stage.config, NORMAL: stage.config.NORMAL ?? emptyVariant, ELITE: stage.config.ELITE ?? emptyVariant};
  if (!config.mapData?.map?.length || !config.waves?.length) {
    throw new Error('关卡缺少原版模拟器所需的地图或波次');
  }
  const topic = topics[Number(/(?:^|\/)level_rogue(\d+)_/.exec(config.levelId)?.[1]) - 1];
  const phases = getSelectableStagePhases(config.levelId);
  const isolatedTimeline = Boolean(getStageBehavior(config.levelId).timeline?.isolatedWaves);
  const defaultRelic = defaultRelics[config.id] ?? defaultRelics[config.levelId];
  const eliteRelic = eliteRelics[config.levelId];
  const branchMetadata = branchInfo[config.levelId] ?? {};
  const trapAliases = new Set(config.traps.flatMap(trap => [trap.key,trap.alias]));
  const hasUnplacedTrap = (actions: WaveAction[]) => actions.length > 0 && actions.every(action =>
    action.actionType === 'ACTIVATE_PREDEFINED' && !trapAliases.has(action.key));
  const branches = Object.entries(config.branches ?? {}).filter(([key, branch]) => !autoOnly.has(key) && branch?.phases?.length)
    .map(([key, branch]) => {
      const meta = branchMetadata[key];
      const unavailable = branch.phases.every(phase => hasUnplacedTrap(phase.actions));
      return {key, name: isChestBranch(config.branches, key) ? '宝箱怪' : meta?.name_zh ?? key,
        group: meta?.formIndex ?? meta?.index ?? 0, unavailable,
        phases: meta?.type === 'single' && branch.phases.length > 1
          ? branch.phases.map(phase => ({delay:phase.preDelay,unavailable:hasUnplacedTrap(phase.actions)})) : [],
        tooltip: (meta?.tooltip?.zh ?? []).join('\n')};
    }).sort((first, second) => first.group - second.group);
  const condition = createStageConditions(topic);
  const relics = createRelicSelectionStore(condition.relics);
  const elite = writable(Boolean(config.elite_mods && options.variant === 'elite'));
  const disasters = writable([]);
  const {enemies: prepared} = prepareStage(config, 'zh', stage.enemies);
  let inputs: BattleInputs = {};
  let explicitConditions = false;
  let hiddenGroups: string[] = [];
  let custom: ResolvedWavePermutation = {};
  let mode: SimulationMode = 'wave_normal';
  let order = 'predefined', bonus = '', signature = '', branch = '';
  let count: number | undefined;
  let phase = 0, branchPhase = -1, generation = 0;
  let seed = options.seed ?? (Math.random() * 2 ** 32 >>> 0);
  const conditionRelics = {shadvr2:'rogue_6_relic_final_9', shadvr:'rogue_6_relic_final_7', copper_r:'rogue_5_copper_S_1'};
  const optionStores = {relics, eliteMode: elite, disaster: disasters};

  function useBattleInputs(next?: BattleInputs) {
    explicitConditions = next !== undefined;
    inputs = next ?? {};
    relics.restore(inputs.relics ?? []);
    if (!explicitConditions && defaultRelic) relics.ensureSelected(defaultRelic);
    elite.set(Boolean(config.elite_mods && (inputs.variant ?? options.variant) === 'elite'));
    disasters.set(condition.disasters.filter(row => inputs.effects?.includes(row.id)));
  }
  useBattleInputs(options.battleInputs);

  function build() {
    const eliteMode = get(elite);
    const variant = eliteMode ? config.ELITE : config.NORMAL;
    const runes = [eliteMode ? config.elite_mods : config.n_mods, config.all_mods].filter(Boolean) as [Effects];
    const battleInputs = {...inputs, floor:inputs.floor ?? config.floors?.[0]};
    const selectedRelics = [...get(relics.resolved)];
    if (eliteMode && !explicitConditions) {
      const id = eliteRelic;
      const definition = id && !selectedRelics.some(relic => relic.id === id) && relics.catalog.find(relic => relic.id === id);
      const automatic = definition && resolveRelic(definition, {id, stageIndex:0});
      if (automatic) selectedRelics.push(automatic);
    }
    const {diff, others, effectGroups} = condition.build(battleInputs, selectedRelics, get(disasters), stageType(config, topic));
    const persistentStatMods: StatMods = {
      runes: {key: eliteMode ? 'elite_ops' : 'combat_ops', mods: runes},
      diff, others: others as ModGroup[],
    };
    const specialMods = compileSpecialMods(runes, ...effectGroups);
    const hidden = compileHiddenGroups(hiddenGroups, eliteMode, config, topic, specialMods);
    const predefined = (variant.max_permutations ?? 0) <= 32 && variant.permutations.length > 0;
    const choices = predefined ? getEnemyCountPermutations(config, hidden, eliteMode, bonus, getBaseCount(config, eliteMode)) : [];
    const counts = [...new Set<number>(choices.map(choice => choice.count))];
    const chosenCount = counts.includes(count) ? count : counts[0];
    const permutations = choices.filter(choice => choice.count === chosenCount).map(({permutation}) => JSON.stringify(permutation));
    const chosen = permutations.includes(signature) ? signature : permutations[0];
    const customWaves = order === 'custom' ? readCustomGroups(config, hidden, custom) : [];
    const selected = order === 'custom' ? custom : chosen ? JSON.parse(chosen) : 'random';
    const runtimeOptions = {
      mode, levelId: config.levelId, currentWaveIndex: getStagePhaseBehavior(config.levelId, phase).waveIndex,
      stagePhaseIndex: phase, speedFactor: 1, eliteMode, specialMods, steeringEnabled: config.steeringEnabled ?? true, seed,
    };
    const runtime = new OfflineStageRuntime(runtimeOptions);
    const randomSeeds = Array.from({length: 50}, () => runtime.random());
    const wave = buildWaveScenario(config, selected, hidden, eliteMode, randomSeeds,
      order === 'predefined' ? bonus : '', generation);
    const enemies = normalizeEnemyDefinitions(prepared as unknown as EnemyDBEntry[], specialMods);
    const timeline = mode === 'wave_normal' ? wave.timeline : generateBranchTimeline(config, branch, branchPhase);
    const difficulty = inputs.difficulty ?? 0;
    const view = {
      mode, order, eliteMode, canElite: Boolean(config.elite_mods), phases, phase, branches, branch, branchPhase,
      branchName: branches.find(item => item.key === branch)?.name ?? branch,
      predefined, counts, chosenCount, permutations, chosen, customWaves, bonus,
      bonusChoices: predefined && config.bonus && topic ? getBonusEnemies(topic).map(key => entity(key, config)) : [],
      choices: (topic ? getOptions(config, topic, difficulty, 'zh') : []).map(item => ({
        ...item, iconId: conditionRelics[item.key] ?? (item.key === 'bossrelic' ? 'rogue_3_relic_boss_2b' : item.key),
        pressed: conditionRelics[item.key]
          ? selectedRelics.some(relic => relic.id === conditionRelics[item.key])
          : item.key === 'calamity' ? get(disasters).some(effect => effect.iconId === 'rogue_4_disaster_1')
          : hiddenGroups.includes(item.key),
      })),
      timeline, enemyCount: wave.timeline.count, isolatedTimeline, blackTheme:topic === 'rogue_black', eliteRelic,
      timelineOffset: (index: number) => getTimelineScrollActionIndex(config.levelId,index),
      entity: (key: string) => entity(key, config),
    };
    return {scenario: {config, waveData: wave.waveData, revision: wave.revision, enemies, persistentStatMods},
      runtimeOptions, view};
  }

  return {build, useBattleInputs,
    reset() { generation++; seed = Math.random() * 2 ** 32 >>> 0; },
    setMode(value: SimulationMode) { mode = value; branch = ''; branchPhase = -1; },
    setPhase(value: number) { phase = value; },
    setBranch(value: string, index: number) {
      const entry = branches.find(item => item.key === value);
      const valid = entry && !entry.unavailable && (entry.phases.length
        ? Number.isInteger(index) && !!entry.phases[index] && !entry.phases[index].unavailable : index === -1);
      if (mode !== 'wave_summons' || !valid) throw new Error('当前关卡没有可用的召唤分支或阶段');
      branch = value;
      branchPhase = index;
    },
    setVariant(value: string) {
      const isElite = Boolean(config.elite_mods && value === 'elite');
      elite.set(isElite);
      if (!isElite) hiddenGroups = hiddenGroups.filter(key => key !== 'extra');
      custom = {}; count = undefined; signature = '';
    },
    setOrder(value: string) { order = value; },
    setCount(value: number) { count = value; signature = ''; },
    setPermutation(value: string) { signature = value; },
    selectBonus(value: string) { bonus = value; signature = ''; },
    toggleOption(key: string) {
      hiddenGroups = handleOptionsUpdate(hiddenGroups, key, topic, inputs.difficulty ?? 0, optionStores);
      signature = ''; custom = {};
    },
    selectCustom(fragment: string, group: string, choice: number) {
      const groups = {...custom[fragment]};
      if (choice < 0) delete groups[group];
      else groups[group] = choice;
      custom = {...custom, [fragment]: groups};
    },
  };
}

function readCustomGroups(config: MapConfig, hidden: string[], selected: ResolvedWavePermutation) {
  return config.waves.map((wave, index) => ({index, fragments: wave.fragments.flatMap((fragment, part) => {
    const key = `w${index}f${part}`;
    const groups = Object.entries(getRandomGroups(fragment, hidden)).filter(([, list]) => list.length > 0)
      .map(([group, list]) => ({group, selected: selected[key]?.[group] ?? -1,
        choices: list.map((choice: WaveAction | WaveAction[]) => ({
          chance: Array.isArray(choice) ? getRandomChance(choice, list) : getRandomChance(choice.weight, list),
          actions: [choice].flat().map(action => ({...entity(action.key, config), type:action.actionType, count:action.count})),
        })),
      }));
    return groups.length ? [{key, part, groups}] : [];
  })})).filter(wave => wave.fragments.length);
}
