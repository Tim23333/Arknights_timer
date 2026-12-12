export const stageKey = key => String(key || '').toLowerCase().split(/[\\/]/).at(-1).replace(/\.json$/, '');
export const selector = stage => `${stage.file}:${stage.row}`;
export function stageSearchIdentifiers(stage) {
  if (stage.canonicalSelector && stage.canonicalSelector !== selector(stage)) return [];
  const file = stageKey(stage.file) === stageKey(stage.levelId) ? stage.file : undefined;
  return [stage.id,stage.code,stage.levelId,stage.levelPath,file];
}
export function levelPath(value) {
  if (typeof value !== 'string') return '';
  const normalized = value.trim().toLowerCase().replaceAll('\\', '/').replace(/\.json$/, '');
  return normalized.startsWith('roguelike/') ? 'obt/' + normalized : normalized;
}
const rogueLevel = /^obt\/roguelike\/ro([1-6])\/(?:[a-z0-9_-]+\/)*[a-z0-9_-]+$/;
const alternateLevel = /^(obt\/roguelike\/ro([1-6])\/)(levelreplacers|dlc\d+)\/(level_rogue\2[_-][a-z0-9_-]+)$/;
const rogue4BossBase = new Map([
  ['ro4_b_4_c', ['ro4_b_4', 'level_rogue4_b-4']],
  ['ro4_b_4_d', ['ro4_b_4_b', 'level_rogue4_b-4-b']],
  ['ro4_b_5_c', ['ro4_b_5', 'level_rogue4_b-5']],
  ['ro4_b_5_d', ['ro4_b_5_b', 'level_rogue4_b-5-b']],
]);

export function roguelikeBaseTarget(target) {
  if (typeof target?.stageId !== 'string' || !target.stageId) return null;
  const path = levelPath(target.levelId);
  const boss = rogue4BossBase.get(target.stageId);
  if (boss && (!target.topicId || target.topicId === 'rogue_4')) {
    const prefix = 'obt/roguelike/ro4/';
    const original = 'level_rogue4_' + target.stageId.slice(4).replaceAll('_','-');
    if (path === prefix + original) {
      return {...target,topicId:'rogue_4',stageId:boss[0],levelId:prefix + boss[1]};
    }
  }
  const match = alternateLevel.exec(path);
  if (!match) return null;
  const [,prefix,theme,folder,file] = match;
  const topicId = `rogue_${theme}`;
  if (target.topicId && target.topicId !== topicId) return null;
  if (folder === 'levelreplacers') {
    return {...target,topicId,levelId:prefix + file.replace(/_r\d+$/, '')};
  }
  const suffix = `_${folder}`;
  if (!file.endsWith(suffix)) return null;
  const stageId = target.stageId.endsWith(suffix) ? target.stageId.slice(0,-suffix.length) : target.stageId;
  return {...target,topicId,stageId,levelId:prefix + file.slice(0,-suffix.length)};
}

export function snapshotQuery(snapshotId) {
  return snapshotId ? `&snapshot=${encodeURIComponent(snapshotId)}` : '';
}

export function stageQuery(id, snapshotId) {
  return `/stage?id=${encodeURIComponent(id)}${snapshotQuery(snapshotId)}`;
}

export function stageAssetRoot(snapshotId) {
  return '/api/stage-simulator/asset/' + (snapshotId ? `snapshot/${encodeURIComponent(snapshotId)}/` : '');
}

export function matchStage(stages, battle) {
  if (!battle?.levelId) return null;
  const key = stageKey(battle.levelId);
  let matches = stages.filter(stage => stageKey(stage.levelId || stage.file) === key);
  const path = levelPath(battle.levelId);
  if (path.includes('/')) {
    const knownPath = stage => levelPath(stage.levelPath || stage.levelId);
    const exactPaths = matches.filter(stage => knownPath(stage) === path);
    matches = exactPaths.length ? exactPaths : matches.filter(stage => !knownPath(stage).includes('/'));
  }
  if (battle.stageId) {
    const exact = matches.filter(stage => stage.id === battle.stageId);
    const aliases = exact.length ? exact : matches.filter(stage => stage.stageIds?.includes(battle.stageId));
    if (aliases.length) matches = aliases;
  }
  return matches.find(stage => selector(stage) === battle.conditions?.configuration)
    ?? (matches.length === 1 ? matches[0] : null);
}

export function matchRoguelikeStage(stages, target) {
  const path = levelPath(target?.levelId);
  const theme = rogueLevel.exec(path)?.[1];
  if (!theme || target.topicId !== `rogue_${theme}` || !target.stageId) return null;
  const matches = stages.filter(row => levelPath(row.levelPath) === path &&
    (row.id === target.stageId || Array.isArray(row.stageIds) && row.stageIds.includes(target.stageId)));
  const exact = matches.filter(row => row.id === target.stageId);
  const candidates = exact.length ? exact : matches;
  if (candidates.length === 1) return candidates[0];
  const canonical = candidates[0]?.canonicalSelector;
  if (canonical && candidates.every(row => row.canonicalSelector === canonical)) {
    return candidates.find(row => selector(row) === canonical) ?? null;
  }
  return null;
}

export function supportsRoguelikeStage(stage, target, selected, snapshotId) {
  const {selection, config} = stage ?? {};
  const configPath = levelPath(config?.levelId);
  if (!selection || !configPath || !selected) return false;
  return (stage.snapshotId ?? null) === (snapshotId ?? null) &&
    selector(selection) === selector(selected) && selection.id === selected.id &&
    matchRoguelikeStage([selection], target) === selection &&
    config.id === selection.id &&
    (configPath.includes('/') ? configPath === levelPath(selection.levelPath) :
      configPath === stageKey(selection.levelPath));
}

export function hasRoguelikePlayback({config}, target) {
  return !config?.previewOnly && hasRoguelikePreview({config},target);
}

export function hasRoguelikePreview({config}, target) {
  if (!config?.mapData?.map?.length || !config.waves?.length) return false;
  if (target.variant === 'normal') return Boolean(config.NORMAL);
  return target.variant === 'elite' && Boolean(config.elite_mods && config.ELITE);
}
