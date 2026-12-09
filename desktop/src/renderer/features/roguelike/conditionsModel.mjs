import {levelPath} from '../stage-simulator/stageMatch.mjs';

const topicPattern = /^rogue_([1-6])$/;
const conditionId = /^[a-zA-Z0-9_-]{1,96}$/;
const object = value => value && typeof value === 'object' && !Array.isArray(value) ? value : {};
const integer = (value, min, max) => Number.isInteger(value) && value >= min && value <= max ? value : undefined;
const ids = values => Array.isArray(values) ? [...new Set(values.filter(id => typeof id === 'string' && conditionId.test(id)))].slice(0,64) : [];
const sameSource = (meta,generation) => meta?.captureSource === 'pc' && meta.collectionState === 'current' &&
  meta.policyGeneration === generation;
const storageIdentity = value => typeof value === 'string' && conditionId.test(value) ? value : undefined;

function readRelics(values) {
  if (!Array.isArray(values)) return [];
  return values.flatMap(value => {
    const {id,count} = object(value);
    return typeof id === 'string' && conditionId.test(id) && integer(count,0,999) !== undefined ? [{id,count}] : [];
  }).slice(0,256);
}

export function roguelikeNodeInputs(run, floor, variant, node) {
  return {configured:true,variant,difficulty:integer(run.difficulty,0,18),floor:integer(floor,1,10),
    relics:readRelics((run.items ?? []).filter(item => item.type === 'RELIC')
      .map(item => ({id:item.itemId,count:item.count}))),
    effects:ids((node?.effects ?? []).map(effect => effect.id)),
    gold:integer(run.resources?.gold,0,Number.MAX_SAFE_INTEGER)};
}

export function conditionNodeKey(node, stageId, levelId) {
  const path = levelPath(levelId);
  if (!path || !storageIdentity(node?.zoneId) || !storageIdentity(node.nodeId) || !storageIdentity(stageId)) return null;
  return JSON.stringify([path,stageId,node.zoneId,node.nodeId]);
}

export function resolveNodeConditions(target, saved) {
  const key = conditionNodeKey(target,target.stageId,target.levelId);
  const inputs = resolveConditions(target,{run:saved?.run,node:key ? saved?.nodes?.[key] : undefined});
  return {...inputs,variant:target.variant};
}

export function cleanConditions(value) {
  const {run,node} = object(value);
  const cleanRun = {}, cleanNode = {};
  const difficulty = integer(run?.difficulty,0,18);
  const floor = integer(node?.floor,1,10), gold = integer(node?.gold,0,100);
  if (difficulty !== undefined) cleanRun.difficulty = difficulty;
  if (typeof run?.follow === 'boolean') cleanRun.follow = run.follow;
  if (['normal','deepseek'].includes(run?.difficultyMode)) cleanRun.difficultyMode = run.difficultyMode;
  const relics = readRelics(run?.relics);
  if (relics.length) cleanRun.relics = relics;
  if (floor !== undefined) cleanNode.floor = floor;
  if (gold !== undefined) cleanNode.gold = gold;
  if (['normal','elite'].includes(node?.variant)) cleanNode.variant = node.variant;
  if (Array.isArray(node?.effects)) cleanNode.effects = ids(node.effects);
  return {run:cleanRun,node:cleanNode};
}

export function conditionScope(data, generation) {
  const run = data.roguelike, stage = data.stage, preview = data.stage_enemy_preview;
  const theme = topicPattern.exec(run?.topicId)?.[1];
  const levelId = stage?.stage?.levelId;
  if (data.captureEngines?.source !== 'pc' || !theme || !run.runId || !sameSource(run.meta,generation) ||
      !sameSource(stage?.meta,generation) || !stage.meta.sessionId ||
      String(levelId).match(/(?:^|\/)level_rogue([1-6])[_-]/i)?.[1] !== theme) return null;
  const context = sameSource(preview?.meta,generation) && preview.meta.sessionId === stage.meta.sessionId &&
    preview.levelId === levelId && preview.context?.topicId === run.topicId ? preview.context : undefined;
  const currentNode = run.currentNode;
  const missingPosition = run.unavailableSections?.includes('position');
  const pending = run.pendingBattle;
  const verifiedNode = !missingPosition && !run.unavailableSections?.includes('currentNode');
  const proof = verifiedNode && (pending?.nodeId && pending.nodeId === currentNode?.nodeId &&
    pending.zoneId === currentNode.zoneId ? pending : currentNode?.battle);
  if (proof && (proof.stageId !== stage.stage.stageId || levelPath(proof.levelId) !== levelPath(levelId))) return null;
  const floor = integer(context?.floor ?? run.floor,1,10);
  const {x,y,name} = currentNode ?? {};
  const coordinates = Number.isInteger(x) && Number.isInteger(y) ? [String(x),String(y)] :
    (typeof name === 'string' ? name.match(/^坐标 \((-?\d+), (-?\d+)\)$/)?.slice(1) : undefined);
  const legacyNodeKey = floor && coordinates && verifiedNode && (proof || !currentNode?.nodeId)
    ? JSON.stringify([levelId,floor,...coordinates]) : null;
  const exactNodeKey = proof ? conditionNodeKey(currentNode,stage.stage.stageId,levelId) : null;
  const nodeKey = exactNodeKey ?? legacyNodeKey;
  const relics = readRelics(Array.isArray(context?.relics)
    ? context.relics.map(item => ({id:item.id,count:Math.max(1,item.layer || 1)}))
    : (run.items ?? []).filter(item => item.type === 'RELIC')
      .map(item => ({id:item.itemId,count:item.count})));
  const effects = ids([...(context?.effects ?? []),...(run.specialItems ?? [])
    .filter(item => item.type === 'CAPSULE').map(item => item.itemId)]);
  const storageId = storageIdentity(run.settingsRunId);
  return {runId:run.runId,storageId,runUid:storageIdentity(run.settingsRunUid),generation,
    ambiguous:run.settingsRunAmbiguous === true,topic:run.topicId,levelId,
    stageId:stage.stage.stageId,conditions:context ? {configuration:preview.configuration,resVersion:preview.resVersion} : null,
    sessionId:stage.meta.sessionId,nodeKey,nodeSlot:nodeKey ?? stage.meta.sessionId,
    inputs:{difficulty:context?.difficulty ?? run.difficulty,floor,variant:context?.variant,
      relics,effects,modifiers:context?.modifiers,gold:integer(run.resources?.gold,0,Number.MAX_SAFE_INTEGER)}};
}

export function conditionReadScope(data, generation) {
  const run = data.roguelike;
  if (data.captureEngines?.source !== 'pc' || !sameSource(run?.meta,generation) ||
      !topicPattern.test(run.topicId) || !run.runId || !Number.isInteger(generation)) return null;
  const storageId = storageIdentity(run.settingsRunId);
  const runUid = storageIdentity(run.settingsRunUid);
  const ambiguous = run.settingsRunAmbiguous === true;
  return {topic:run.topicId,storageId,runId:run.runId,runUid,ambiguous,generation};
}

export function conditionPreviewScope(data, source, target) {
  if (!source) return null;
  const run = data.roguelike;
  const base = {...source,editMode:'run',inputs:roguelikeNodeInputs(run,run.floor,undefined,run.currentNode)};
  const nodeKey = target && target.runId === source.runId && target.topicId === source.topic &&
    conditionNodeKey(target,target.stageId,target.levelId);
  if (!nodeKey) return base;
  const {stageId,levelId,variant,inputs} = target;
  return {...base,editMode:'node',nodeKey,nodeSlot:nodeKey,stageId,levelId,variant,inputs};
}

export function conditionRunVerification(data, generation) {
  const scope = conditionReadScope(data,generation);
  return scope?.storageId && (scope.runUid || scope.ambiguous) ? scope : null;
}

export function resolveConditions(scope, saved) {
  const {run,node} = cleanConditions(saved);
  const {follow,...overrides} = run;
  if (follow) return scope.inputs;
  const relics = new Map(scope.inputs.relics.map(item => [item.id,item]));
  for (const item of run.relics ?? []) {
    if (item.count) relics.set(item.id,item);
    else relics.delete(item.id);
  }
  return {...scope.inputs,...overrides,...node,relics:[...relics.values()]};
}

