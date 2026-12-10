import { Vector3, type Object3D } from 'three';
import {reportDiagnostic} from '../../../shared/api/diagnostics.mjs';
import {createLatestTask} from '../../../shared/data/latestTask.mjs';
import {stageAssetRoot} from '../stageMatch.mjs';
import { trapLookup } from '$lib/assetTables.mjs';
import { getStagePhaseBehavior } from '$lib/components/StageSimulator/config/stageBehaviors';
import { getSimulatedData } from '$lib/components/StageSimulator/functions/Simulator';
import { AssetManager } from '$lib/components/StageSimulator/objects/AssetManager';
import { Game } from '$lib/components/StageSimulator/objects/Game';
import { GameConfig } from '$lib/components/StageSimulator/objects/GameConfig.svelte.js';
import { OfflineStageRuntime } from '$lib/components/StageSimulator/objects/StageRuntime';
import { obstacleEventStore, type ObstacleEventSnapshot } from '$lib/components/StageSimulator/stores/obstacleEvents';
import {createStageScenario, type PlaybackOptions, type StageData} from './scenario';
import {offlineBoard, offlineEnemyPreview} from './offlinePreview';
import {CHECKPOINT_INTERVAL,createCheckpoints} from './checkpoints.mjs';

type SeekResult = Awaited<ReturnType<typeof getSimulatedData>>;
type SeekState = {revision:number;pending:boolean;duration:number|null;rebuilding?:boolean;target?:number;failed?:boolean};
type Checkpoint = Parameters<Game['spawnManager']['set']>[0];
type InspectView = Window & {__breezeInspectOriginalStage?:boolean;__breezeOriginalSeekComparison?:boolean;
  __breezeOnStageSeek?:(record:Checkpoint,second:number) => void};
const noMarkers: NonNullable<SeekResult>['enemiesToHighlight'] = [];

function visibleInScene(object: Object3D, scene: Object3D): boolean {
  for (let current: Object3D | null = object; current; current = current.parent) {
    if (!current.visible) return false;
    if (current === scene) return true;
  }
  return false;
}

function watchRender(host: HTMLElement, game: Game) {
  let frames = 0;
  const original = game.scene.onAfterRender;
  game.scene.onAfterRender = function (...args) {
    original.apply(this, args);
    const {gameManager, renderer, runtime, scene} = game;
    const spine = gameManager.enemiesOnMap.filter(enemy => enemy.skel && visibleInScene(enemy.skel, scene));
    const glb = Array.from(gameManager.traps.values()).filter(trap =>
      trap.type === 'model' && gameManager.assetManager.models.has(trap.key)
      && visibleInScene(trap.meshGroup, scene) && trap.meshGroup.children.length);
    const bones = spine.flatMap(enemy => {
      const entry = enemy.skel.state.getCurrent(0);
      const transforms = enemy.skel.skeleton.bones.slice(0, 6).map(bone =>
        [bone.worldX, bone.worldY, bone.a, bone.b].map(value => value.toFixed(2)).join(','));
      return [`${enemy.key}:${entry?.animation?.name ?? ''}:${entry?.trackTime.toFixed(3) ?? ''}:${transforms.join('/')}`];
    });
    const keyAt = ({row, col}) => `${row},${col}`;
    const project = position => {
      const projected = position.project(game.camera);
      return [(projected.x + 1) / 2, (1 - projected.y) / 2];
    };
    const traps = Array.from(gameManager.traps.values());
    const committed = traps.filter(trap => trap.isRoadblock && trap.userPlacementId && visibleInScene(trap.meshGroup, scene));
    const removal = game.objects.find(node => node.userData.roadblockRemove && visibleInScene(node, scene));
    const hover = runtime.tokenCard && gameManager.rollOverMeshes.get(runtime.tokenCard.key)?.getMesh();
    const hoverTile = hover?.visible ? gameManager.getGridPosFromVectors(hover.position).split(',').reverse().join(',') : '';
    const cardStage = game.config.token_cards?.some(card => card.key === 'trap_001_crate');
    if (cardStage) {
      const points: Record<string, number[]> = {};
      game.config.mapData.map.forEach((tiles, row) => tiles.forEach((_, col) => {
        const world = gameManager.getVectorCoordinates({row, col}, null);
        points[keyAt({row, col})] = project(new Vector3(world.x, world.y, 0));
      }));
      host.dataset.tokenTilePoints = JSON.stringify(points);
    }
    Object.assign(host.dataset, {
      renderedFrames: String(++frames), simulationTime: runtime.scaledElapsedTime.toFixed(3),
      speedFactor: String(runtime.speedFactor), runtimeMode: runtime.mode, stagePhase: String(runtime.stagePhaseIndex),
      cameraX: game.camera.position.x.toFixed(2), frustum: String(runtime.frustumSize),
      drawCalls: String(renderer.info.render.calls), spineActive: String(spine.length),
      spineKeys: spine.map(enemy => enemy.key).join(','), spinePose: bones.join(';'),
      glbActive: String(glb.length), glbKeys: glb.map(trap => trap.key).join(','),
      trapKeys: traps.filter(trap => visibleInScene(trap.meshGroup,scene)).map(trap => trap.key).join(','),
      tokenCount: String(runtime.tokenCard?.count ?? 0), tokenSelected: String(runtime.tokenCard?.selected ?? false),
      tokenCooldown: runtime.tokenCooldownRemaining.toFixed(3), tokenHoverTile: hoverTile,
      tokenHoverValid: hoverTile ? String(hover.userData.rollOverCanPlace) : '',
      roadblockTiles: committed.map(trap => keyAt(trap.position)).join(';'),
      predefinedTrapTiles: JSON.stringify(traps.filter(trap => trap.predefinedPlacement)
        .map(({key, position:{row,col}}) => ({key,row,col})).sort((a,b) => a.row-b.row || a.col-b.col)),
      enemyPositions: JSON.stringify(spine.map(({key,meshGroup:{position}}) => ({key,x:position.x,y:position.y}))),
      roadblockRemovePoint: removal ? JSON.stringify(project(removal.getWorldPosition(new Vector3()))) : '',
      obstacleEvents: JSON.stringify(obstacleEventStore.getSnapshot().events),
    });
  };
}

// AssetManager and the animation shaders share an upstream process-wide cache.
// A retired seek computation relinquishes it before another stage can load.
let nativeIdle: Promise<void> = Promise.resolve();
let retireCurrent: (() => void) | undefined;

type ManualDraft = {model: ReturnType<typeof createStageScenario>; obstacles: ObstacleEventSnapshot};
type StagePlaybackOptions = PlaybackOptions & {draft?: ManualDraft};
const initializations = createLatestTask(({host,stage,options}: {host:HTMLElement;stage:StageData;options:StagePlaybackOptions}, signal:AbortSignal) =>
  initializeStagePlayback(host,stage,{...options,signal:options.signal ? AbortSignal.any([options.signal,signal]) : signal}),
{cancelRunningOnSubmit:true});

export async function createStagePlayback(host:HTMLElement,stage:StageData,options:StagePlaybackOptions = {}) {
  options.signal?.throwIfAborted();
  retireCurrent?.();
  const outcome = await initializations.submit({host,stage,options});
  if (outcome.status !== 'completed') throw new DOMException('播放关卡已替换','AbortError');
  return outcome.value as Awaited<ReturnType<typeof initializeStagePlayback>>;
}

async function initializeStagePlayback(host: HTMLElement, stage: StageData, options: StagePlaybackOptions) {
  options.signal?.throwIfAborted();
  const model = options.draft?.model ?? createStageScenario(stage, options);
  const built = model.build();
  const {scenario, runtimeOptions} = built;
  const controller = new AbortController();
  const signal = options.signal ? AbortSignal.any([options.signal, controller.signal]) : controller.signal;
  const canvas = host.ownerDocument.createElement('canvas');
  canvas.className = 'stage-simulator-canvas';
  canvas.width = 960;
  canvas.height = 560;
  canvas.tabIndex = 0;
  canvas.setAttribute('role', 'img');
  canvas.setAttribute('aria-label', scenario.config.name_zh || '关卡出怪播放');
  canvas.dataset.scenarioRevision = scenario.revision;
  const before = nativeIdle;
  let unlock: () => void = () => {};
  nativeIdle = new Promise(resolve => { unlock = resolve; });
  let work: Promise<unknown> = before;
  let assets: AssetManager | undefined;
  let game: Game | undefined;
  let resize: ResizeObserver | undefined;
  let disposeInteraction: (() => void) | undefined;
  let closed = false;

  function destroy() {
    if (closed) return;
    closed = true;
    if (retireCurrent === destroy) retireCurrent = undefined;
    signal.removeEventListener('abort', destroy);
    controller.abort();
    resize?.disconnect();
    disposeInteraction?.();
    try {
      game?.cleanup();
    } catch (error) {
      void reportDiagnostic('ui.action_failed',error);
    } finally {
      canvas.remove();
      const finish = () => {
        try { assets?.cleanup(); } catch (error) {
          void reportDiagnostic('ui.asset_unavailable',error);
        } finally { unlock(); }
      };
      void work.then(finish, finish);
    }
  }

  retireCurrent?.();
  retireCurrent = destroy;
  signal.addEventListener('abort', destroy, {once: true});
  try {
    await before;
    signal.throwIfAborted();
    assets = AssetManager.getInstance();
    work = assets.loadAssets(scenario.config, () => !signal.aborted, stageAssetRoot(stage.snapshotId),signal);
    await work;
    signal.throwIfAborted();
    host.replaceChildren(canvas);
    const activeCanvas = () => !signal.aborted && canvas.isConnected && !canvas.ownerDocument.hidden &&
      canvas.checkVisibility({contentVisibilityAuto: true, visibilityProperty: true});
    const runtime = new OfflineStageRuntime(runtimeOptions);
    game = new Game(canvas, scenario, runtime, activeCanvas);
    game.world.stop();
    // Use toolkit controls for playback, while allowing native inspection and token placement at time zero.
    game.runtime.state = 'running';
    game.runtime.isPaused = true;
    const view = host.ownerDocument.defaultView as InspectView;
    const inspect = view?.__breezeInspectOriginalStage === true;
    if (inspect) watchRender(host, game);
    game.world.draw();
    const renderer = game;
    function observeSize(view: Window & typeof globalThis) {
      resize?.disconnect();
      resize = new view.ResizeObserver(() => {
        if (!closed && canvas.clientWidth > 0) renderer.onWindowResize();
      });
      resize.observe(host);
    }
    if (host.ownerDocument.defaultView) observeSize(host.ownerDocument.defaultView);
    const modelKeys = Object.keys(stage.models || {});
    const loaded = modelKeys.filter(key =>
      assets?.spineMap.has(key) || assets?.models.has(key) || assets?.textures.has(key)).length;
    const assetsReady = Promise.resolve({loaded, total: modelKeys.length});
    if (options.draft?.obstacles.levelId === stage.config.levelId) {
      obstacleEventStore.restore(options.draft.obstacles);
      game.setObstacleReplayTime(0);
    }
    const seek = createSeekTimeline(renderer, () => runtime.seed, signal, options.onChange, inspect ? host : null,
      task => { work = task; },inspect && view.__breezeOriginalSeekComparison === true);
    const playback = playbackControls(renderer, runtime, model, built, seek, view,
      activeCanvas, options.onChange, () => closed);
    disposeInteraction = () => {
      seek.dispose();
      playback.disposeInteraction();
    };
    return Object.assign(playback.controls, {assetsReady, durationReady: seek.durationReady, destroy,
      moveViewport() {
        const next = canvas.ownerDocument.defaultView;
        if (closed || !next) return;
        playback.moveViewport(next);
        renderer.world.moveViewport();
        observeSize(next);
      },
      manualDraft() {
        model.setPhase(runtime.stagePhaseIndex);
        return {model, obstacles:obstacleEventStore.getSnapshot()};
      }});
  } catch (error) {
    destroy();
    throw error;
  }
}

function createSeekTimeline(
  game: Game,
  getSeed: () => number,
  signal: AbortSignal,
  onChange: (() => void) | undefined,
  inspectedHost: HTMLElement | null,
  trackWork: (task: Promise<unknown>) => void,
  legacyComparison: boolean,
) {
  let revision = 0;
  let phase = game.runtime.stagePhaseIndex;
  let checkpoints = createCheckpoints();
  let legacy:SeekResult;
  let markers = noMarkers;
  let state: SeekState = {revision, pending: false, duration: null};
  let work = Promise.resolve<number | null>(null);
  let suspended = false, dirtyWhileSuspended = false;
  type SimulationInput = [Game['config'],Game['waveData'],Game['enemies'],Parameters<typeof getSimulatedData>[3]];
  let input:SimulationInput|undefined;
  const publish = (next: SeekState) => {
    state = next;
    if (inspectedHost) {
      inspectedHost.dataset.seekRevision = String(next.revision);
      inspectedHost.dataset.seekPending = String(next.pending);
      inspectedHost.dataset.seekCheckpointCount = String(checkpoints.stats.entries);
      inspectedHost.dataset.seekCheckpointBytes = String(checkpoints.stats.retained);
    }
    onChange?.();
  };
  type Scan = {events:ObstacleEventSnapshot;generation:number;phaseIndex:number;currentWaveIndex:number};
  type Rebuild = {generation:number;second:number};
  const tasks = createLatestTask(async (task:Scan|Rebuild,taskSignal:AbortSignal) => {
    const {generation} = task;
    const current = () => !signal.aborted && !taskSignal.aborted && revision === generation;
    if (!current()) return null;
    const capture = checkpoints;
    try {
      if ('second' in task) {
        if (!input) return null;
        const [config,waveData,enemies,options] = input;
        // The playback record does not currently capture every simulation-only
        // accumulator. Rebuild from the original deterministic input before
        // using a neighbouring hot checkpoint, so no simulator state is guessed.
        let rebuilt;
        await getSimulatedData(config,waveData,enemies,{...options,shouldCancel:() => !current(),
          checkpoint(second,make,inspect) {
            if (second === task.second) rebuilt = capture.prepare(make,inspect);
          }});
        return current() && capture.adopt(task.second,rebuilt) ? capture.get(task.second) : null;
      }
      const {events,phaseIndex,currentWaveIndex} = task;
      input = [game.config,game.waveData,game.enemies,{
        currentWaveIndex,stagePhaseIndex:phaseIndex,seed:getSeed(),mode:game.runtime.mode,
        eliteMode:game.runtime.eliteMode,specialMods:game.runtime.specialMods,steeringEnabled:game.runtime.steeringEnabled,
        persistentStatMods:game.session.persistentStatMods,obstacleEvents:events,
      }];
      const [config,waveData,enemies,options] = input;
      const result = await getSimulatedData(config,waveData,enemies,{...options,shouldCancel:() => !current(),
        checkpoint:legacyComparison ? undefined : (second,make,inspect) => {
          if (second % CHECKPOINT_INTERVAL === 0) capture.capture(second,make,inspect);
        },
      });
      if (!current()) return null;
      legacy = legacyComparison ? result : undefined;
      markers = result?.enemiesToHighlight ?? noMarkers;
      const duration = result?.duration ?? null;
      publish({revision:generation,pending:false,duration});
      return duration;
    } catch (error) {
      if (current() && !('second' in task)) {
        void reportDiagnostic('ui.action_failed',error);
        publish({revision:generation,pending:false,duration:null});
      } else if (current()) void reportDiagnostic('ui.action_failed',error);
      return null;
    }
  },{cancelRunningOnSubmit:true});
  function request(events: ObstacleEventSnapshot) {
    if (signal.aborted || events.levelId !== game.config.levelId) return;
    if (suspended) {dirtyWhileSuspended = true;return;}
    const generation = ++revision;
    phase = game.runtime.stagePhaseIndex;
    const phaseIndex = phase;
    const currentWaveIndex = getStagePhaseBehavior(game.config.levelId, phaseIndex).waveIndex;
    checkpoints.clear();
    checkpoints = createCheckpoints();
    legacy = input = undefined;
    markers = noMarkers;
    if (game.runtime.mode === 'wave_summons') {
      tasks.cancel();
      publish({revision: generation, pending: false, duration: null});
      return;
    }
    publish({revision: generation, pending: true, duration: state.duration});
    work = tasks.submit({events,generation,phaseIndex,currentWaveIndex}).then(result =>
      result.status === 'completed' ? result.value as number|null : null);
    trackWork(tasks.drain());
  }
  const unsubscribe = obstacleEventStore.subscribe(request);
  return {
    durationReady: work,
    get state() { return state; },
    get markers() { return markers; },
    saved(second:number):Checkpoint|undefined {
      return (legacy?.t as Record<number,Checkpoint> | undefined)?.[second] ?? checkpoints.get(second);
    },
    cancelRebuild() {
      if (!state.rebuilding && !state.failed) return;
      if (state.rebuilding) tasks.cancel();
      publish({...state,rebuilding:false,target:undefined,failed:false});
    },
    async rebuild(second:number) {
      if (!input || suspended) return;
      const generation = revision;
      publish({...state,rebuilding:true,target:second,failed:false});
      const result = tasks.submit({generation,second});
      trackWork(tasks.drain());
      const outcome = await result;
      if (outcome.status !== 'completed' || generation !== revision || suspended) return;
      publish({...state,rebuilding:false,target:undefined,failed:!outcome.value});
      return outcome.value as Checkpoint | undefined;
    },
    refreshPhase() {
      if (phase !== game.runtime.stagePhaseIndex) request(obstacleEventStore.getSnapshot());
    },
    suspend() {
      if (suspended) return;
      suspended = true;
      dirtyWhileSuspended = state.pending;
      tasks.cancel();
      if (state.rebuilding) publish({...state,rebuilding:false,target:undefined});
    },
    resume() {
      if (!suspended) return;
      suspended = false;
      if (dirtyWhileSuspended) request(obstacleEventStore.getSnapshot());
      dirtyWhileSuspended = false;
    },
    dispose() {unsubscribe();checkpoints.clear();legacy = input = undefined;markers = noMarkers;trackWork(tasks.destroy());},
  };
}

function playbackControls(
  game: Game,
  runtime: OfflineStageRuntime,
  model: ReturnType<typeof createStageScenario>,
  initial: ReturnType<ReturnType<typeof createStageScenario>['build']>,
  seek: ReturnType<typeof createSeekTimeline>,
  view: Window,
  activeCanvas: () => boolean,
  onChange: (() => void) | undefined,
  isClosed: () => boolean,
) {
  const canvas = game.canvas;
  const initialCard = runtime.tokenCard;
  let playing = false;
  let drawId = 0;
  let leftCanvas = false;
  let seekSequence = 0;
  let resumeAfterSeek = false;
  let viewData = initial.view, lastPausedDraw = 0;
  const map = offlineBoard(initial.scenario.config);
  let previewData = {map, enemies:offlineEnemyPreview(initial)};

  function redrawInteraction() {
    if (drawId || playing || !activeCanvas()) return;
    drawId = view.requestAnimationFrame(timestamp => {
      drawId = 0;
      if (!playing && activeCanvas()) {
        if (leftCanvas) game.hideRollOverMesh();
        else game.inputController.processPendingPointerMove();
        const animated = game.gameManager.enemiesOnMap.filter(enemy => enemy.animatedPathGroup);
        for (const enemy of animated) enemy.updatePathVisualisation(lastPausedDraw ? Math.min(.05, (timestamp - lastPausedDraw) / 1000) : 0);
        game.world.draw();
        lastPausedDraw = animated.length ? timestamp : 0;
        if (animated.length) redrawInteraction();
      }
    });
  }
  function pointerUpdate(event: PointerEvent) {
    if (event.type === 'pointerdown' && (!event.isPrimary || event.button !== 0)) return;
    leftCanvas = event.type === 'pointerleave';
    if (leftCanvas) game.hideRollOverMesh();
    if (event.type === 'pointerdown') {
      if (event.isTrusted) canvas.focus({preventScroll: true});
      seek.refreshPhase();
      onChange?.();
    }
    redrawInteraction();
  }
  const pointerEvents = ['pointermove', 'pointerleave', 'pointerdown'] as const;
  for (const event of pointerEvents) canvas.addEventListener(event, pointerUpdate);

  const pause = (clearResume = true) => {
    if (isClosed()) return;
    if (clearResume) resumeAfterSeek = false;
    playing = false;
    runtime.isPaused = true;
    game.world.stop();
    onChange?.();
  };
  const play = () => {
    if (isClosed() || playing) return;
    if (runtime.state === 'end') {
      if (seek.saved(0)) frameAt(0);
      else reset();
    }
    game.session.start();
    playing = true;
    game.world.start(timestamp => {
      game.render(timestamp);
      seek.refreshPhase();
      if (runtime.state === 'end') pause();
    });
    onChange?.();
  };
  function reset() {
    if (isClosed()) return;
    revise(() => model.reset());
  }
  function revise(change: () => void) {
    if (isClosed()) return;
    seekSequence++;
    resumeAfterSeek = false;
    pause();
    model.setPhase(runtime.stagePhaseIndex);
    change();
    const next = model.build();
    const {mode, eliteMode, specialMods, stagePhaseIndex, currentWaveIndex, seed} = next.runtimeOptions;
    const samePhase = runtime.stagePhaseIndex === stagePhaseIndex;
    const position = samePhase ? game.camera.position.clone() : null;
    const rotation = samePhase ? game.camera.quaternion.clone() : null;
    Object.assign(runtime, {mode, eliteMode, specialMods, stagePhaseIndex, currentWaveIndex});
    runtime.resetRandom(seed);
    viewData = next.view;
    previewData = {map, enemies:offlineEnemyPreview(next)};
    game.replaceScenario(next.scenario, {resetWaveIndex:false});
    if (mode === 'wave_summons' && viewData.branch) {
      game.gameManager.clearAndAddBranch(viewData.branch, viewData.branchPhase);
    }
    game.world.stop();
    runtime.state = 'running';
    runtime.isPaused = true;
    if (position && rotation) {
      game.camera.position.copy(position);
      game.camera.quaternion.copy(rotation);
    }
    canvas.dataset.scenarioRevision = next.scenario.revision;
    game.world.draw();
    onChange?.();
  }
  function frameAt(value: number) {
    const {state} = seek;
    const time = Number.isFinite(value) ? Math.max(0, Math.floor(value)) : 0;
    if (isClosed() || state.pending || (state.duration === null && time !== 0)) return runtime.scaledElapsedTime;
    if (state.duration === null) {
      reset();
      return runtime.scaledElapsedTime;
    }
    const token = ++seekSequence;
    resumeAfterSeek ||= playing;
    pause(false);
    const actual = Math.min(time, state.duration);
    const saved = seek.saved(actual);
    const apply = (record:Checkpoint|undefined) => {
      if (token !== seekSequence || isClosed() || seek.state.revision !== state.revision) return;
      const wasPlaying = playing || resumeAfterSeek;
      if (playing) pause(false);
      resumeAfterSeek = false;
      if (record) restoreFrame(actual,record);
      if (wasPlaying) play();
      else onChange?.();
    };
    if (saved) {
      seek.cancelRebuild();
      apply(saved);
    } else {
      void seek.rebuild(actual).then(apply,error => {
        if (token === seekSequence) resumeAfterSeek = false;
        void reportDiagnostic('ui.action_failed',error);
      });
    }
    return runtime.scaledElapsedTime;
  }
  function restoreFrame(actual:number,saved:Checkpoint) {
    const record = structuredClone(saved);
    const inspect = view as InspectView;
    if (inspect.__breezeInspectOriginalStage) inspect.__breezeOnStageSeek?.(record,actual);
    runtime.scaledElapsedTime = actual;
    game.spawnManager.set(record);
    // Restore fresh native meshes so seeking cannot retain a later animation track.
    for (const enemy of [...game.gameManager.enemiesOnMap]) enemy.remove();
    game.gameManager.set(record);
    if (Number.isSafeInteger(record.randomState)) runtime.restoreRandomState(record.randomState);
    game.setObstacleReplayTime(actual);
    // The first resumed spawn update runs before GameManager.refresh updates these flags.
    game.gameManager.noWaveBlockingSpawns = !game.gameManager.enemiesOnMap.some(enemy => !enemy.dontBlockWave);
    game.gameManager.noEnemyAlive = !game.gameManager.enemiesOnMap.some(enemy => !enemy.notCountInTotal);
    runtime.state = 'running';
    runtime.isPaused = true;
    game.world.draw();
  }
  function setTokenSelected(value?: boolean) {
    const card = runtime.tokenCard;
    if (isClosed() || !card?.count || (runtime.tokensDisabled && value !== false)) return false;
    const selected = value ?? !card.selected;
    runtime.tokenCard = {...card, selected};
    if (!selected) game.hideRollOverMesh();
    redrawInteraction();
    onChange?.();
    return selected;
  }
  return {
    controls: {
      get duration() { return seek.state.duration; },
      get seekState() { return {...seek.state}; },
      get time() { return runtime.scaledElapsedTime; },
      get playing() { return playing; },
      get ended() { return runtime.state === 'end'; },
      get view() { return viewData; },
      get preview() { return previewData; },
      get markers() { return seek.markers; },
      get speed() { return runtime.speedFactor; },
      get wave() { return runtime.currentWaveIndex; },
      get phase() { return runtime.stagePhaseIndex; },
      get waveTime() { return runtime.waveElapsedTime; },
      get cost() {
        const initial = game.config.initialCost;
        return Number.isFinite(initial) ? Math.max(0, Math.min(game.config.maxCost ?? 99,
          Math.floor(initial + runtime.scaledElapsedTime) - runtime.totalDeductedCost)) : null;
      },
      changeScenario<K extends Exclude<keyof typeof model, 'build'>>(method: K, ...args: Parameters<typeof model[K]>) {
        const apply = model[method] as (...values: Parameters<typeof model[K]>) => void;
        revise(() => apply(...args));
      },
      cycleSpeed() { runtime.speedFactor = runtime.speedFactor === 4 ? 1 : runtime.speedFactor * 2; game.world.draw(); },
      zoom(value: number) { runtime.frustumSize = 900 + 900 * (1 - value); game.onWindowResize(); },
      fit: () => game.onWindowResize(),
      setDisplay(key: string, value: boolean) {
        if (key === 'lockCamera') runtime.cameraLock = value;
        if (key === 'showAllRange') {
          GameConfig.showAllRange = value;
          for (const enemy of game.gameManager.enemiesOnMap) {
            if (enemy.atkRangeMesh) enemy.atkRangeMesh.visible = value;
            for (const mesh of enemy.skillRangeMeshes) mesh.visible = value;
          }
        }
        if (key === 'showAllTimers') {
          GameConfig.showAllTimers = value;
          game.gameManager.countdownManager.toggleAllCountdowns(value);
        }
        if (key === 'showMovementSpeedBuffIcon') {
          GameConfig.showMovementSpeedBuffIcon = value;
          for (const enemy of game.gameManager.enemiesOnMap) enemy.syncMovementSpeedBuffIcon();
        }
        if (activeCanvas()) game.world.draw();
      },
      get tokenCard() {
        if (!initialCard) return null;
        const card = runtime.tokenCard;
        const stats = trapLookup[initialCard.key]?.stats?.[0];
        return {
          key: initialCard.key, count: card?.count ?? 0, selected: card?.selected ?? false,
          cost: card?.cost ?? initialCard.cost ?? stats?.cost ?? 5,
          cooldownRemaining: runtime.tokenCooldownRemaining, cooldownDuration: runtime.tokenCooldownDuration,
          disabled: !card?.count || runtime.tokensDisabled,
        };
      },
      suspendSeek() {seekSequence++;resumeAfterSeek = false;seek.suspend();}, resumeSeek:seek.resume,
      frameAt, play, pause, reset, setTokenSelected,
    },
    moveViewport(next: Window) {
      if (view === next) return;
      if (drawId) view.cancelAnimationFrame(drawId);
      drawId = 0;
      lastPausedDraw = 0;
      leftCanvas = true;
      view = next;
      game.hideRollOverMesh();
    },
    disposeInteraction() {
      if (drawId) view.cancelAnimationFrame(drawId);
      for (const event of pointerEvents) canvas.removeEventListener(event, pointerUpdate);
    },
  };
}
