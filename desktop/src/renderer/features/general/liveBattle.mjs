const hasText = value => typeof value === 'string' && value.length > 0;
const hasFrame = value => Number.isSafeInteger(value) && value >= 0;
const rogueLevel = /(?:^|\/)level_rogue[1-9][0-9]*[_-]/i;
const noRoutes = [];
const sameState = (meta, stage) => meta?.collectionState === 'current' &&
  meta.sessionId === stage.sessionId && meta.policyGeneration === stage.policyGeneration &&
  (meta.captureSource == null || meta.captureSource === stage.captureSource);

export function liveBattleKey(data, policy) {
  const stage = data.stage, meta = stage?.meta, levelId = stage?.stage?.levelId;
  if (data.captureEngines?.source !== 'pc' || meta?.captureSource !== 'pc' ||
      meta.collectionState !== 'current' || !hasText(meta.sessionId) || !hasText(levelId) || !rogueLevel.test(levelId) ||
      !Number.isInteger(policy.generation) || meta.policyGeneration !== policy.generation) return null;

  return JSON.stringify([meta.captureSource, meta.sessionId, meta.policyGeneration, levelId]);
}

/** Join only current data from the active PC battle. Each domain keeps its own evidence. */
export function liveBattleView(data, policy, board) {
  const key = liveBattleKey(data,policy);
  if (!key) return null;
  const {stage} = data, {meta} = stage, {levelId} = stage.stage;
  const enabled = id => !policy.fields?.some(field => field.id === id && (field.display === false || field.collect === false));
  const clock = data.clock;
  const timeRecord = clock?.fieldStates?.['battle.gameTime'];
  const time = clock?.gameTime ?? clock?.battleTime;
  const currentClock = sameState(clock?.meta, meta) && hasFrame(clock.meta.sourceFrame) &&
    (!timeRecord || timeRecord.collectionState === 'current' && timeRecord.sourceFrame === clock.meta.sourceFrame) &&
    enabled('battle.gameTime');
  const preview = data.stage_enemy_preview;
  const currentPreview = sameState(preview?.meta, meta) && hasFrame(preview.meta.sourceFrame) &&
    preview.levelId === levelId;
  const conditions = currentPreview && preview.context && typeof preview.context === 'object' ? {
    context:preview.context, configuration:preview.configuration, resVersion:preview.resVersion,
  } : null;
  const alignedConditions = conditions && hasText(conditions.configuration) && hasText(conditions.resVersion)
    ? conditions : null;
  const wave = data.stage_global?.waves?.currentWave;
  const waveRecord = data.stage_global?.fieldStates?.['stage_global.currentWave'];
  const liveWave = sameState(data.stage_global?.meta, meta) && waveRecord?.collectionState === 'current' &&
    waveRecord.generation === meta.policyGeneration && hasFrame(waveRecord.sourceFrame) &&
    enabled('stage_global.currentWave') ? wave : null;
  return {
    key, sessionId:meta.sessionId, source:meta.captureSource, levelId, stageId:stage.stage.stageId, stageName:stage.stage.name,
    squad:Array.isArray(stage.squad) && enabled('stage.squad') ? stage.squad : null,
    board:currentBoard(data, meta, board),
    time:currentClock && Number.isFinite(time) && time >= 0 ? time : null,
    wave:liveWave, context:conditions?.context ?? null, conditions:alignedConditions,
    routes:currentPreview && Array.isArray(preview.routes) ? preview.routes : noRoutes,
  };
}

function currentBoard(data, meta, board) {
  if (!board?.available || !sameState(data.stage_map?.meta, meta) ||
      !['current','static'].includes(board.sources.map.state) || !hasFrame(board.sources.map.sourceFrame)) return null;
  const currentUnits = sameState(data.stage_units?.meta, meta);
  const accepted = key => currentUnits && board.sources[key]?.state === 'current' &&
    hasFrame(board.sources[key].sourceFrame);
  if (accepted('allyLayout') && accepted('enemyLayout')) return board;
  const sources = {...board.sources};
  for (const key of ['allyLayout','enemyLayout']) {
    if (!accepted(key)) {
      sources[key] = {state:'unavailable',sourceFrame:null,active:false};
    }
  }
  const included = item => sources[item.kind === 'ally' ? 'allyLayout' : 'enemyLayout'].active;
  return {...board,sources,markers:board.markers.filter(included),unplaced:board.unplaced.filter(included)};
}
