import {hydrateTomimiTables} from './vendor/lib/assetTables.mjs';
import {offlineBoard, offlineEnemyPreview} from './offlinePreview.ts';
export {deploymentPaths} from './deploymentPaths.ts';
export {getConditionOptions} from './stageConditions.ts';
export {offlineBoard};

async function buildPreviewScenario(stage, battleInputs, signal) {
  await hydrateTomimiTables(stage.snapshotId);
  signal?.throwIfAborted();
  const {createStageScenario} = await import('./scenario.ts');
  signal?.throwIfAborted();
  const scenario = createStageScenario(stage,{variant:battleInputs.variant,battleInputs});
  return scenario.build();
}

export async function calculateNodePreview(stage, battleInputs, signal) {
  const built = await buildPreviewScenario(stage,battleInputs,signal);
  return {map:offlineBoard(built.scenario.config),enemies:offlineEnemyPreview(built)};
}

export async function calculateConditionPreview(stage, battleInputs, signal) {
  const built = await buildPreviewScenario(stage,battleInputs,signal);
  return offlineEnemyPreview(built);
}

export async function createStagePlayback(host, stage, options = {}) {
  if (stage.config?.previewOnly) throw new Error('此关卡配置仅提供地图和敌人预告');
  await hydrateTomimiTables(stage.snapshotId);
  options.signal?.throwIfAborted();
  const player = await import('./playback.ts');
  options.signal?.throwIfAborted();
  return player.createStagePlayback(host, stage, options);
}
