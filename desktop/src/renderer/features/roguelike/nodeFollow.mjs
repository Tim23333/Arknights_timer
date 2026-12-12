import {roguelikeNodeInputs} from './conditionsModel.mjs';

const levelPath = /^(?:obt\/)?roguelike\/ro([1-6])\/(?:[a-z0-9_-]+\/)*level_rogue\1[_-][a-z0-9_-]+(?:\.json)?$/i;
const stageIdentifier = /^[a-z0-9_#-]{1,128}$/i;

export function roguelikeLevelTopic(levelId) {
  const match = typeof levelId === 'string' && levelPath.exec(levelId);
  return match ? `rogue_${match[1]}` : null;
}

function formationForTarget(run, issues) {
  if (issues.includes('formation') || issues.includes('operators') ||
      !Array.isArray(run.formation) || !Array.isArray(run.operators)) return undefined;
  const operators = new Map(run.operators.map(operator => [operator.id,operator]));
  if (!run.formation.every(member => operators.has(member.id))) return undefined;
  return run.formation.map(member => ({...operators.get(member.id),...member}));
}

export function nodeFollowTarget(data, generation) {
  const run = data.roguelike;
  const meta = run?.meta;
  if (data.captureEngines?.source !== 'pc' || meta?.captureSource !== 'pc' ||
      meta.collectionState !== 'current' || !Number.isInteger(generation) ||
      meta.policyGeneration !== generation || !run.runId) return null;

  const issues = run.unavailableSections ?? [];
  if (issues.includes('pendingBattle')) return null;
  const pending = run.pendingBattle;
  const focus = !issues.includes('selectedNode') && run.selectedNode;
  const selected = !run.event?.stepId && focus;
  const node = pending || selected;
  const target = pending || selected?.battle;
  if (!target || !stageIdentifier.test(target.stageId ?? '') || roguelikeLevelTopic(target.levelId) !== run.topicId ||
      !['normal','elite'].includes(target.variant)) return null;

  const current = !issues.includes('position') ? run.currentNode : null;
  const x = node.x ?? node.depth ?? (pending ? current?.x : undefined);
  const y = node.y ?? node.index ?? (pending ? current?.y : undefined);
  const zoneId = node.zoneId ?? (pending ? current?.zoneId : undefined);
  const position = Number.isInteger(x) && Number.isInteger(y) ? [x,y] : null;
  if (!zoneId || (!node.nodeId && !position)) return null;

  const {stageId,stageName,variant} = target;
  const levelId = /^obt\//i.test(target.levelId) ? target.levelId : `Obt/${target.levelId}`;
  const key = JSON.stringify([meta.sessionOrigin,generation,run.runId,run.topicId,zoneId,node.nodeId,position,stageId,levelId,variant]);
  const floor = node.floor ?? run.floor;
  const confirmedFocus = pending && focus?.zoneId === zoneId && focus.nodeId === node.nodeId &&
    focus.battle?.stageId === stageId && focus.battle?.levelId === target.levelId;
  return {key,stageId,stageName,levelId,variant,topicId:run.topicId,runId:run.runId,zoneId,nodeId:node.nodeId,position,floor,
    formation:formationForTarget(run,issues),inputs:roguelikeNodeInputs(run,floor,variant,
      pending ? (confirmedFocus ? focus : current) : node)};
}

export function selectRoguelikeFollowSource(active, nodeTarget, recap) {
  if (active && active.stage.meta.sessionId !== recap?.stage.meta.sessionId) {
    return {battleData:active,nodeTarget:null,reviewing:false};
  }
  if (nodeTarget) return {battleData:null,nodeTarget,reviewing:false};
  return {battleData:recap,nodeTarget:null,reviewing:Boolean(recap)};
}
