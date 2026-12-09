import {battleTopic} from './workspace.mjs';
import {battleSessionTopics} from '../../shared/data/model.mjs';

const sameBattle = (payload, meta) => payload?.meta?.collectionState === 'current' &&
  payload.meta.sessionId === meta.sessionId && payload.meta.policyGeneration === meta.policyGeneration &&
  (!payload.meta.captureSource || payload.meta.captureSource === 'pc');
const framed = value => Number.isSafeInteger(value) && value >= 0;
function validField(payload, key, generation) {
  const field = payload?.fieldStates?.['stage_global.' + key];
  return ['static','current'].includes(field?.collectionState) && framed(field.sourceFrame) &&
    (field.generation == null || field.generation === generation);
}
const outsideBattle = meta => meta?.code === 'CAPTURE.NOT_IN_MATCH' || meta?.reason === 'pc_waiting_battle';

function retainedUnits(allies,enemies) {
  if (allies === enemies) return allies;
  const fieldStates = {};
  if (allies) fieldStates['stage_global.allyLayout'] = allies.fieldStates['stage_global.allyLayout'];
  if (enemies) fieldStates['stage_global.enemyLayout'] = enemies.fieldStates['stage_global.enemyLayout'];
  const meta = (allies ?? enemies).meta;
  return {meta:allies && enemies ? {...meta,sourceFrame:null,frameConsistent:false} : meta,
    fieldStates,allyLayout:allies?.allyLayout,enemyLayout:enemies?.enemyLayout};
}

// A single renderer-owned display snapshot. Each retained domain keeps its own
// evidence; none of these objects are assigned to the live topic store.
export function createBattleRecap() {
  let last, review, run;
  function forget() {last = review = run = null;}
  function finish() {
    if (!last || review) return review ?? null;
    const {stage,squadStage,map,allies,enemies,preview,captureEngines} = last;
    review = {captureEngines,stage:squadStage ?? stage,
      stage_map:map,stage_units:retainedUnits(allies,enemies),stage_enemy_preview:preview};
    return review;
  }

  return {update(data, generation, online) {
    if (!online || data.captureEngines?.source !== 'pc' || !Number.isInteger(generation)) {
      forget();return null;
    }
    const {stage,clock,roguelike} = data;
    const meta = stage?.meta;
    if (Number.isInteger(meta?.policyGeneration) && meta.policyGeneration !== generation) {
      forget();return null;
    }
    // On rollover the store clears all battle slots first. Any scoped topic
    // can arrive before stage or clock, including an empty layout.
    const scopeTopic = meta?.sessionId ? 'stage' : battleSessionTopics.find(topic => data[topic]?.meta?.sessionId);
    const boundary = data[scopeTopic]?.meta;
    const origin = boundary?.sessionOrigin;
    const runId = roguelike?.meta?.captureSource === 'pc' && roguelike.meta.collectionState === 'current'
      && roguelike.meta.policyGeneration === generation && roguelike.runId;
    if ((run && runId && run !== runId) || (last && (last.generation !== generation ||
        (last.origin && origin && last.origin !== origin)))) forget();
    if (runId) run = runId;
    if (meta?.collectionState === 'current' && stage.stage?.levelId && meta.policyGeneration === generation) {
      if (!battleTopic('pc',stage) || !meta.sessionId) {forget();return null;}
      if (last?.stage.meta.sessionId !== meta.sessionId || last.stage.stage.levelId !== stage.stage.levelId) {
        last = {generation,origin};
      }
      if (sameBattle(data.stage_global,meta) && ['END','FINISHED'].includes(data.stage_global.runtime?.state)) {
        last.finished = true;
      }
      if (last.finished && last.stage) return finish();
      review = null;
      last.stage = stage;
      last.captureEngines = data.captureEngines;
      if (Array.isArray(stage.squad)) last.squadStage = stage;
      const {stage_map:map,stage_units:units,stage_enemy_preview:preview} = data;
      if (sameBattle(map,meta) && map.map?.rows > 0 && map.map?.cols > 0 &&
          Array.isArray(map.map.tiles) && validField(map,'map',generation)) last.map = map;
      if (sameBattle(units,meta)) {
        if (Array.isArray(units.allyLayout) && validField(units,'allyLayout',generation)) last.allies = units;
        if (Array.isArray(units.enemyLayout) && validField(units,'enemyLayout',generation)) last.enemies = units;
      }
      if (sameBattle(preview,meta) && preview.levelId === stage.stage.levelId &&
          framed(preview.meta.sourceFrame) && Array.isArray(preview.enemies)) last.preview = preview;
      return last.finished ? finish() : null;
    }
    // Clock and module events arrive independently. A new session can be
    // announced one topic before its stage identity becomes available.
    if (outsideBattle(meta) || outsideBattle(clock?.meta) || (!stage && boundary?.captureSource === 'pc' &&
        boundary.policyGeneration === generation && (outsideBattle(boundary) ||
        (boundary.sessionId && boundary.sessionId !== last?.stage.meta.sessionId)))) return finish();
    return review ?? null;
  }};
}
