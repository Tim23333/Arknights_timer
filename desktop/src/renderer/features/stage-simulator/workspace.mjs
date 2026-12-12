import {createSimulatorControls,timeLabel} from './controls.mjs';
import {hasRoguelikePlayback, hasRoguelikePreview, levelPath, matchRoguelikeStage, matchStage, roguelikeBaseTarget, selector, stageKey,
  stageQuery, stageSearchIdentifiers, supportsRoguelikeStage} from './stageMatch.mjs';
import {failureText, reportDiagnostic, requestJson, RequestFailure} from '../../shared/api/diagnostics.mjs';
import {createMapRenderer} from '../../shared/map/renderer.mjs';
import {boardFromLevel} from '../deployment-planner/model.mjs';
import {jsonPeak,MiB,resourceMetadata} from '../../shared/resources/metadataCache.mjs';
import {initializeFollowPreference} from '../roguelike/followPreference.mjs';
import {createStagePicker} from '../roguelike/stagePicker.mjs';

const rootUrl = '/api/stage-simulator';
const STAGE_JSON_LIMIT = 3 * MiB;

function get(path, signal, eventScope) {
  return requestJson(rootUrl + path, {eventScope, bodyLimit:STAGE_JSON_LIMIT,
    signal:signal && AbortSignal.any([signal,AbortSignal.timeout(15000)])}, '读取播放资源失败');
}

export function createStageSimulatorWorkspace(panel, onStagePreview, onFollow, feedback) {
  const find = name => panel.querySelector(`[data-simulator-${name}]`);
  const variant = find('variant'), viewport = find('viewport');
  const play = find('play'), reset = find('reset'), seek = find('time');
  const clock = find('clock'), status = find('status');
  const baseNotice = find('base-notice');
  const tools = find('tools'), token = find('token'), stock = find('token-count');
  const cost = find('token-cost'), cooldown = find('token-cooldown'), tokenHint = find('token-hint');
  const ring = find('cooldown-ring'), ended = find('ended'), seekHover = find('seek-hover');
  const seekStatus = find('seek-state');
  const speed = find('speed'), progress = find('progress'), paused = find('paused');
  const hud = ['count','wave-time','cost'].map(name => find('hud-' + name));
  const layout = panel.parentElement;
  let view = panel.ownerDocument.defaultView;
  const note = panel.closest('details.index-note');
  const mapPanel = panel.closest('details');
  const globalPanel = mapPanel?.parentElement.closest('details');
  const follow = find('follow');
  const saveFollow = initializeFollowPreference(follow, 'simulator');
  const stagePicker = createStagePicker(panel.querySelector('[data-stage-picker]'),{
    onSelect:openManualStage,onClear:openManualStage,
  });
  let stages, listing, loading, playback, snapshotId, manualDraft, latestBattle, followedKey, previewBattleKey;
  let latestNodeTarget, nodeInputs, nodeInputKey, staticBoard, listingUnavailable;
  let basePlayback = false;
  let retainFollowView = false;
  let pendingRestore;
  let active = false, opened = false, animation = 0, retrySelection = false;
  let dragging = false, resumeAfterDrag = false;
  let runConditions, runConditionKey, liveConditions, liveConditionKey;
  let conditionResource;
  let displayedStages;
  const controls = createSimulatorControls(panel, {getPlayback:() => playback, changeScenario, seek:seekTo});
  const resource = (key,load) => resourceMetadata.use('simulator:' + key,{peak:jsonPeak(STAGE_JSON_LIMIT),load},value => value);
  let directoryRequest;
  function directory(scope) {
    return directoryRequest ??= get('/stages',undefined,scope).catch(error => {
      directoryRequest = null;
      throw error;
    });
  }
  const usesSavedConditions = () => Boolean(runConditions && inputsForSelection() === runConditions.inputs);
  const emptyStatus = () => active ? '' : follow.checked ? '等待进入 PC 肉鸽关卡' : '请选择关卡';

  function showPreview({map,enemies}) {
    if (follow.checked && (latestNodeTarget || basePlayback)) return;
    const preview = {...enemies,snapshotId};
    const configured = usesSavedConditions();
    if (previewBattleKey) {
      preview.tomimiReference = true;
      preview.rows = preview.rows.map(row => ({...row,actions:row.actions.map(action => ({...action,condition:'conditional'}))}));
    }
    const conditionPreview = configured ? {...preview,tomimiReference:true,configured:true} : undefined;
    onStagePreview?.({battleKey:previewBattleKey,map:{...map,snapshotId},enemies:preview,
      runConditions:configured ? runConditions : undefined,conditionPreview});
  }

  function write(node, text) {
    if (node.textContent !== text) node.textContent = text;
  }

  function showTokenControls() {
    const card = playback?.tokenCard;
    tools.hidden = !card;
    if (!card) return;
    token.disabled = card.disabled || card.count <= 0;
    const pressed = String(card.selected);
    if (token.getAttribute('aria-pressed') !== pressed) token.setAttribute('aria-pressed', pressed);
    write(stock, String(card.count));
    cost.hidden = !Number.isFinite(card.cost);
    if (!cost.hidden) write(cost, `费用 ${card.cost}`);
    cooldown.hidden = !(card.cooldownRemaining > 0);
    ring.hidden = cooldown.hidden || !(card.cooldownDuration > 0);
    if (!cooldown.hidden) write(cooldown, `冷却 ${card.cooldownRemaining.toFixed(1)} 秒`);
    if (!ring.hidden) ring.style.setProperty('--cooldown', Math.min(100, card.cooldownRemaining / card.cooldownDuration * 100) + '%');
    write(tokenHint, card.selected ? '点击可放置格子部署路障。点击已放置的路障可显示移除按钮。' :
      '点击已放置的路障可显示移除按钮。');
  }

  function showTime() {
    const elapsed = playback?.time || 0;
    const state = playback?.seekState;
    const duration = state?.duration;
    const hasDuration = Number.isFinite(duration) && duration > 0;
    const max = hasDuration ? String(duration) : '0';
    if (seek.max !== max) seek.max = max;
    const summons = playback?.view.mode === 'wave_summons';
    progress.hidden = summons;
    const seekDisabled = summons || !hasDuration || Boolean(state?.pending);
    if (seek.disabled !== seekDisabled) seek.disabled = seekDisabled;
    if (seekDisabled) seekHover.hidden = true;
    if (!dragging) seek.value = String(state?.target ?? elapsed);
    const elapsedLabel = !playback && active ? '—' : timeLabel(elapsed);
    write(clock, summons ? elapsedLabel : `${elapsedLabel} / ${hasDuration ? timeLabel(duration) : '—'}`);
    seekStatus.hidden = summons || !state || (!state.pending && !state.rebuilding && !state.failed && duration != null);
    if (!seekStatus.hidden) write(seekStatus,state.pending ? '正在计算播放进度…' : state.rebuilding ? '正在重建所选时刻…'
      : state.failed ? '暂时无法恢复该时刻' : '此关卡暂无法预计算进度');
    showTokenControls();
    const count = playback?.view.enemyCount;
    const values = [Number.isFinite(count) ? count : null, playback ? timeLabel(playback.waveTime) : null, playback?.cost];
    hud.forEach((output,index) => {
      output.parentElement.hidden = values[index] == null;
      if (!output.parentElement.hidden) write(output,String(values[index]));
    });
    paused.hidden = !playback || elapsed <= 0 || playback.playing || playback.ended;
    ended.hidden = !playback?.ended;
    write(speed, `${playback?.speed ?? 1}×`);
    controls.drawProgress(playback);
  }

  function seekTo(time) {
    playback?.frameAt(time);
    showTime();
  }

  progress.addEventListener('pointermove', event => {
    if (seek.disabled || event.pointerType === 'touch') return;
    const {left, width} = progress.getBoundingClientRect();
    const fraction = Math.max(0, Math.min(1, (event.clientX - left) / width));
    write(seekHover, timeLabel(fraction * Number(seek.max)));
    seekHover.style.left = fraction * 100 + '%';
    seekHover.hidden = false;
  });
  progress.addEventListener('pointerleave', () => { seekHover.hidden = true; });

  function pause() {
    if (animation) view.cancelAnimationFrame(animation);
    animation = 0;
    playback?.pause();
    play.textContent = '播放';
  }

  function start() {
    if (!playback || animation || !opened) return;
    if (playback.ended) seekTo(0);
    playback.play();
    play.textContent = '暂停';
    animation = view.requestAnimationFrame(tick);
  }

  function changeScenario(method, ...args) {
    if (!playback) return;
    const scope = feedback?.scope?.();
    const continuePlaying = method === 'setBranch' && playback.playing;
    pause();
    try {
      playback.changeScenario(method, ...args);
      controls.render(playback.view,usesSavedConditions(),Boolean(follow.checked && latestNodeTarget));
      showTime();
      showPreview(playback.preview);
      const listing = stages?.find(row => selector(row) === stagePicker.value);
      status.textContent = follow.checked ? '' : listing?.compatibility === 'deployment-tile-layout-match'
        ? '离线参考 · 地块布局已与部署包核对' : '离线参考 · Tomimi';
      feedback?.recovered('模拟条件更新失败',scope);
      if (continuePlaying) start();
    } catch (error) {
      status.textContent = failureText(error,'无法应用当前演算条件');
      feedback?.fail('模拟条件更新失败','ui.action_failed',error,scope);
    }
  }

  function tick() {
    showTime();
    if (!playback || playback.ended) { pause(); return; }
    animation = view.requestAnimationFrame(tick);
  }

  function clear() {
    pause();
    playback?.destroy();
    playback = null;
    staticBoard?.destroy();
    staticBoard = null;
    basePlayback = false;
    baseNotice.hidden = true;
    baseNotice.textContent = '';
    previewBattleKey = undefined;
    viewport.replaceChildren();
    play.disabled = reset.disabled = seek.disabled = speed.disabled = true;
    dragging = resumeAfterDrag = false;
    seek.max = '0';
    controls.render(null);
    onStagePreview?.(null);
    showTime();
    delete panel.dataset.loadMs;
    delete panel.dataset.assetsMs;
    delete panel.dataset.assetsLoaded;
    delete panel.dataset.assetsTotal;
  }

  function cancelLoading() {
    if (!loading) return;
    retrySelection = Boolean(stagePicker.value);
    if (follow.checked) followedKey = undefined;
    loading.abort();
    loading = null;
    clear();
  }

  async function staticNodeBoard(target, snapshot, signal, scope) {
    const route = '/api/deployment' + stageQuery(levelPath(target.levelId),snapshot);
    const level = await resource(route,() => requestJson(route,{eventScope:scope,bodyLimit:STAGE_JSON_LIMIT},'无法载入节点地图')).catch(error => {
      if (error.status === 404) return null;
      throw error;
    });
    signal.throwIfAborted();
    if (!level || levelPath(level.stage?.path) !== levelPath(target.levelId) ||
        ![level.stage.id,...(level.stage.aliases ?? [])].includes(target.stageId) ||
        (snapshot != null && level.snapshotId !== snapshot) || !level.map?.[0]?.length) return null;
    return {...boardFromLevel(level),revision:target.key,snapshotId:level.snapshotId};
  }

  async function showStaticNode(target, controller, scope) {
    const board = await staticNodeBoard(target,snapshotId,controller.signal,scope);
    if (!board) {
      status.textContent = '此关卡暂无可用地图';
      return;
    }
    const host = panel.ownerDocument.createElement('div');
    host.setAttribute('data-simulator-static-map','');
    viewport.append(host);
    staticBoard = createMapRenderer(host,{deferOffscreen:true,adaptiveDepth:true});
    staticBoard.update(board,target.key);
    status.textContent = '';
  }

  async function nodeStage(selected, snapshot, signal, scope) {
    const route = stageQuery(selector(selected),snapshot);
    const stage = await resource(route,() => get(route,undefined,scope));
    signal.throwIfAborted();
    return stage;
  }

  async function followPlayback(target, selected, snapshot, signal, scope) {
    const playable = async (entry, identity) => {
      if (!entry || entry.previewOnly) return null;
      let stage;
      try { stage = await nodeStage(entry,snapshot,signal,scope); }
      catch (error) {
        signal.throwIfAborted();
        if (error instanceof RequestFailure && error.status === 404) return null;
        throw error;
      }
      return supportsRoguelikeStage(stage,identity,entry,snapshot) && hasRoguelikePlayback(stage,identity) ? stage : null;
    };
    const exact = await playable(selected,target);
    if (exact) return {stage:exact};
    const base = roguelikeBaseTarget(target);
    const selection = base && matchRoguelikeStage(stages ?? [],base);
    const stage = await playable(selection,base);
    return stage ? {stage,selection} : null;
  }

  async function loadNodeReference(target, signal, withEnemies) {
    const scope = feedback?.scope?.();
    const unavailable = withEnemies ? {state:'failed',rows:[],routes:[],conditions:[],issues:{configuration:'unavailable'},
      levelId:target.levelId,message:'暂无法生成此关卡的敌人预告'} : undefined;
    const listed = await directory(scope).catch(error => {
      if (error.status !== 404) void reportDiagnostic('ui.asset_unavailable',error,scope);
      return null;
    });
    signal.throwIfAborted();
    const snapshot = listed?.snapshotId;
    const selected = matchRoguelikeStage(listed?.stages ?? [],target);
    if (selected) {
      let exactStage;
      try {
        const stage = await nodeStage(selected,snapshot,signal,scope);
        if (supportsRoguelikeStage(stage,target,selected,snapshot)) exactStage = stage;
        if (exactStage && withEnemies && hasRoguelikePreview(stage,target)) {
          const engine = await import('./original/entry.mjs');
          const {map,enemies} = await engine.calculateNodePreview(stage,{...target.inputs,variant:target.variant},signal);
          signal.throwIfAborted();
          return {map:{...map,revision:target.key,snapshotId:snapshot},
            enemies:{...enemies,levelId:target.levelId,nodeTargetKey:target.key,snapshotId:snapshot}};
        }
      } catch (error) {
        signal.throwIfAborted();
        void reportDiagnostic('ui.asset_unavailable',error,scope);
      }
      if (exactStage?.config.mapData?.map?.[0]?.length) {
        const {offlineBoard} = await import('./original/entry.mjs');
        signal.throwIfAborted();
        return {map:{...offlineBoard(exactStage.config),revision:target.key,snapshotId:snapshot},enemies:unavailable};
      }
    }
    return {map:await staticNodeBoard(target,snapshot,signal,scope),enemies:unavailable};
  }

  async function loadStage(followTarget, exactStage) {
    const scope = feedback?.scope?.();
    loading?.abort();
    retrySelection = false;
    clear();
    variant.disabled = true;
    const stageId = stagePicker.value;
    if (!stageId && !followTarget) { status.textContent = emptyStatus(); return; }
    const expectedBattleKey = follow.checked ? latestBattle?.key : undefined;
    const started = performance.now();
    const controller = new AbortController();
    loading = controller;
    status.textContent = follow.checked ? '' : '正在载入关卡和播放素材…';
    try {
      const resolved = followTarget && await followPlayback(followTarget,exactStage,snapshotId,controller.signal,scope);
      if (followTarget && !resolved) {
        await showStaticNode(followTarget,controller,scope);
        return;
      }
      const stage = resolved?.stage ?? await get(stageQuery(stageId,snapshotId),controller.signal,scope);
      if (controller.signal.aborted) return;
      if (stage.config?.previewOnly) {
        const target = latestBattle ?? {key:`preview:${snapshotId}:${stageId}`,
          levelId:stage.config.levelId,stageId:stage.config.id};
        await showStaticNode(target,controller,scope);
        return;
      }
      const engine = await import('./original/entry.mjs');
      if (controller.signal.aborted) return;
      const surface = viewport.appendChild(panel.ownerDocument.createElement('div'));
      basePlayback = Boolean(resolved?.selection);
      const inputs = inputsForSelection();
      const next = await engine.createStagePlayback(surface, stage, {
        signal: controller.signal, variant: followTarget?.variant ?? variant.value, battleInputs:inputs,
        draft:followTarget ? undefined : pendingRestore?.draft,
        onChange: () => {
          if (surface.isConnected && !controller.signal.aborted) showTime();
        },
      });
      if (controller.signal.aborted) {next.destroy(); surface.remove(); return;}
      playback = next;
      if (resolved?.selection) {
        stagePicker.setSelection(selector(resolved.selection),followTarget.stageName || followTarget.stageId);
        baseNotice.textContent = `当前播放基础版本（${resolved.selection.levelId}），未应用本局条件。实际出兵和敌人属性可能不同。`;
        baseNotice.hidden = false;
      }
      previewBattleKey = expectedBattleKey;
      const latestInputs = inputsForSelection();
      if (inputs !== latestInputs) next.changeScenario('useBattleInputs',latestInputs);
      controls.setAssets(stage.portraits,stage.snapshotId);
      controls.render(next.view,usesSavedConditions(),Boolean(latestNodeTarget));
      controls.applyDisplay(next);
      showTime();
      showPreview(next.preview);
      if (controller.signal.aborted) return;
      panel.dataset.loadMs = String(Math.round(performance.now() - started));
      play.disabled = reset.disabled = speed.disabled = false;
      status.textContent = '';
      const restore = followTarget ? null : pendingRestore;
      if (restore) {
        await next.durationReady;
        if (controller.signal.aborted || playback !== next) return;
        if (restore.time > 0) seekTo(restore.time);
        while (next.speed < restore.speed) next.cycleSpeed();
        if (restore.playing) start();
        pendingRestore = null;
        showTime();
      }
      next.assetsReady?.then(({loaded, total}) => {
        if (playback !== next) return;
        panel.dataset.assetsMs = String(Math.round(performance.now() - started));
        panel.dataset.assetsLoaded = String(loaded);
        panel.dataset.assetsTotal = String(total);
      }, error => {
        if (playback !== next) return;
        status.textContent = failureText(error,'部分播放素材不可用');
        void reportDiagnostic('ui.asset_unavailable',error,scope);
      });
      feedback?.recovered('模拟关卡载入失败',scope);
    } catch (error) {
      if (controller.signal.aborted) return;
      clear();
      status.textContent = failureText(error,'地图模拟器无法载入关卡');
      if (!follow.checked && feedback) feedback.fail('模拟关卡载入失败','ui.asset_unavailable',error,scope);
      else void reportDiagnostic('ui.asset_unavailable',error,scope);
      if (followTarget) {
        try { await showStaticNode(followTarget,controller,scope); }
        catch (fallbackError) { void reportDiagnostic('ui.asset_unavailable',fallbackError,scope); }
      }
    } finally {
      if (loading === controller) loading = null;
    }
  }

  function inputsForSelection() {
    if (basePlayback) return undefined;
    if (follow.checked && latestNodeTarget) return nodeInputs;
    const stage = stages?.find(row => selector(row) === stagePicker.value);
    const conditions = runConditions ?? (follow.checked ? liveConditions : null);
    const activeStage = conditions && stages && matchStage(stages,conditions.scope);
    if (activeStage && stage === activeStage) return conditions.inputs;
    return undefined;
  }

  function displayStageList() {
    if (!active || !opened || !stages || displayedStages === stages) return;
    displayedStages = stages;
    const names = new Map();
    const playable = stages.filter(stage => !stage.previewOnly);
    const label = stage => `${stage.code ? `${stage.code} ` : ''}${stage.name}`;
    for (const stage of playable) names.set(label(stage), (names.get(label(stage)) || 0) + 1);
    stagePicker.setOptions(playable.map(stage => {
      const name = label(stage);
      const key = stageKey(stage.file);
      const suffix = stage.row ? `${key} / ${stage.row + 1}` : key;
      return {value:selector(stage),label:names.get(name) > 1 ? `${name}（${suffix}）` : name,
        name:stage.name, originalLabel:name, identifiers:stageSearchIdentifiers(stage)};
    }));
  }

  function loadList() {
    if (stages || listing) return;
    listing = directory(feedback?.scope?.()).then(({stages: available,snapshotId: selectedSnapshot}) => {
      if (!Array.isArray(available) || available.some(stage => !stage || typeof stage.file !== 'string')) {
        throw Error('播放配置目录格式无效');
      }
      stages = available;
      listingUnavailable = false;
      snapshotId = selectedSnapshot;
      displayStageList();
      if (active && opened) syncFollow();
    }).catch(error => {
      listingUnavailable = true;
      if (active && opened) status.textContent = failureText(error,'无法读取关卡配置目录');
      void reportDiagnostic('ui.asset_unavailable',error);
      if (active && opened && latestNodeTarget) syncFollow();
    })
      .finally(() => { listing = null; });
  }

  function syncFollow() {
    if (!follow.checked || !opened) return;
    if (latestNodeTarget) {
      if (!stages && !listingUnavailable) return;
      const target = latestNodeTarget;
      const next = matchRoguelikeStage(stages ?? [],target);
      const key = JSON.stringify(['node',target.key,target.levelId,target.stageId,target.variant,snapshotId,next && selector(next)]);
      if (key === followedKey) return;
      followedKey = key;
      stagePicker.setSelection(next ? selector(next) : '', target.stageName || target.stageId);
      void loadStage(target,next);
      return;
    }
    if (!stages && !listingUnavailable) return;
    if (!latestBattle && retainFollowView && followedKey && (playback || staticBoard)) {
      return;
    }
    const next = latestBattle && matchStage(stages ?? [],latestBattle);
    const observedVariant = latestBattle?.context?.variant;
    const liveVariant = observedVariant === 'elite' || (observedVariant !== 'normal' &&
      /^ro[1-6]_e_/.test(latestBattle?.stageId)) ? 'elite' : 'normal';
    const livePath = levelPath(latestBattle?.levelId);
    const liveTarget = latestBattle && {...latestBattle,variant:liveVariant,
      levelId:livePath.includes('/') ? livePath : next?.levelPath || livePath};
    const base = roguelikeBaseTarget(liveTarget);
    const key = JSON.stringify([latestBattle?.key, next && selector(next), base && liveVariant]);
    if (key === followedKey) return;
    followedKey = key;
    stagePicker.setSelection(next ? selector(next) : '');
    variant.value = 'normal';
    if (base) {
      const target = {...liveTarget,topicId:base.topicId};
      void loadStage(target,matchRoguelikeStage(stages ?? [],target));
      return;
    }
    void loadStage();
    if (!next && latestBattle) status.textContent = `${latestBattle.stageName || latestBattle.levelId} · 暂无匹配的播放配置`;
  }
  function openManualStage() {
    if (follow.checked) {
      follow.checked = false;
      saveFollow();
      manualDraft = null;
      followedKey = undefined;
      onFollow?.();
    }
    pendingRestore = null;
    delete panel.dataset.nodeTarget;
    variant.value = 'normal';loadStage();
  }
  follow.addEventListener('change', () => {
    saveFollow();
    followedKey = undefined;
    if (follow.checked) {
      manualDraft = pendingRestore ?? {value:stagePicker.value,variant:variant.value,draft:playback?.manualDraft(),
        time:playback?.time,speed:playback?.speed,playing:Boolean(animation || resumeAfterDrag)};
      pendingRestore = null;
    } else {
      delete panel.dataset.nodeTarget;
      stagePicker.setSelection(manualDraft?.value || '');
      variant.value = manualDraft?.variant || 'normal';
      pendingRestore = stagePicker.value ? manualDraft : null;
      manualDraft = null;
      void loadStage();
    }
    onFollow?.();
  });
  seek.addEventListener('input', () => seekTo(Number(seek.value)));
  seek.addEventListener('pointerdown', event => {
    if (!event.isTrusted || !event.isPrimary || event.button !== 0 || seek.disabled) return;
    resumeAfterDrag = Boolean(animation);
    pause();
    dragging = true;
    seek.setPointerCapture(event.pointerId);
  });
  const endDrag = () => {
    if (!dragging) return;
    dragging = false;
    showTime();
    if (resumeAfterDrag) start();
    resumeAfterDrag = false;
  };
  seek.addEventListener('pointerup',endDrag);
  seek.addEventListener('pointercancel',endDrag);
  seek.addEventListener('lostpointercapture',endDrag);
  function moveViewport() {
    const next = panel.ownerDocument.defaultView;
    if (!next || next === view) return;
    pause();
    dragging = resumeAfterDrag = false;
    view = next;
    playback?.moveViewport();
  }
  note?.addEventListener('breeze-note-document-changed', moveViewport);
  seek.addEventListener('keydown', event => {
    const delta = {ArrowLeft:-1,ArrowDown:-1,ArrowRight:1,ArrowUp:1}[event.key];
    if (seek.disabled || delta == null) return;
    event.preventDefault();
    seekTo(Math.max(0,Math.min(Number(seek.max), Math.floor(Number(seek.value)) + delta)));
  });
  reset.addEventListener('click', () => changeScenario('reset'));
  speed.addEventListener('click', () => { playback?.cycleSpeed(); showTime(); });
  token.addEventListener('click', () => { playback?.setTokenSelected(); showTime(); });
  const tokenShortcut = event => {
    if (event.repeat || event.ctrlKey || event.metaKey || event.altKey ||
        event.target.closest?.('input, textarea, select, [contenteditable="true"]')) return;
    if (event.key.toLowerCase() === 'r' && playback?.tokenCard && !token.disabled) playback.setTokenSelected();
    else if (event.key === 'Escape' && playback?.tokenCard?.selected) playback.setTokenSelected(false);
    else return;
    event.preventDefault();
    event.stopPropagation();
    showTime();
  };
  panel.addEventListener('keydown', tokenShortcut);
  play.addEventListener('click', () => {
    if (!playback) return;
    if (animation) { pause(); return; }
    start();
  });
  const pauseWhenClosed = () => {
    if (mapPanel?.open && globalPanel?.open) return;
    opened = false;
    stagePicker.close();
    cancelLoading();
    pause();
    playback?.suspendSeek();
  };
  mapPanel?.addEventListener('toggle', pauseWhenClosed);
  globalPanel?.addEventListener('toggle', pauseWhenClosed);

  return {get following() {return follow.checked;}, loadNodeReference, update({visible, expanded, battle, nodeTarget, reviewing, retain}) {
    const entering = !active || !opened;
    const modeChanged = active !== visible;
    active = visible;
    opened = expanded;
    staticBoard?.setActive(active && opened);
    panel.hidden = !active;
    layout.classList.toggle('has-stage-simulator', active);
    latestBattle = battle;
    retainFollowView = retain;
    latestNodeTarget = reviewing ? undefined : nodeTarget;
    if (follow.checked && latestNodeTarget) panel.dataset.nodeTarget = latestNodeTarget.key;
    else delete panel.dataset.nodeTarget;
    const nextInputs = latestNodeTarget && {...latestNodeTarget.inputs, variant:latestNodeTarget.variant};
    const nextInputKey = JSON.stringify(nextInputs);
    const inputsChanged = nodeInputKey !== nextInputKey;
    if (inputsChanged) {
      nodeInputKey = nextInputKey;
      nodeInputs = nextInputs;
    }
    if (modeChanged && !playback && !stagePicker.value) {
      status.textContent = emptyStatus();
      showTime();
    }
    if (!active || !opened) {
      stagePicker.close();
      cancelLoading();
      if (animation) pause();
      playback?.suspendSeek();
      return;
    }
    if (entering) {
      playback?.resumeSeek();
      displayStageList();
      loadList();
    }
    syncFollow();
    if (playback && !basePlayback && follow.checked && latestNodeTarget && inputsChanged) changeScenario('useBattleInputs',nodeInputs);
    if (retrySelection) loadStage();
  }, suspend() {
    opened = false;
    stagePicker.close();
    cancelLoading();
    if (animation || playback?.playing) pause();
    playback?.suspendSeek();
    staticBoard?.setActive(false);
  }, setRunConditions(next) {
    const key = JSON.stringify(next && [next.scope.levelId,next.scope.stageId,next.scope.conditions,next.inputs]);
    if (runConditionKey === key) return;
    const previous = inputsForSelection();
    runConditionKey = key;
    runConditions = next;
    const updated = inputsForSelection();
    if (playback && previous !== updated) changeScenario('useBattleInputs',updated);
  }, setLiveRunConditions(scope) {
    const inputs = scope && {...scope.inputs, configured:true};
    if (inputs && !inputs.effects.includes('rogue_6_variation_7')) delete inputs.gold;
    const key = JSON.stringify(scope && [scope.levelId,scope.stageId,scope.conditions,inputs]);
    if (liveConditionKey === key) return;
    const previous = inputsForSelection();
    liveConditionKey = key;
    liveConditions = scope && {scope,inputs};
    const updated = inputsForSelection();
    if (playback && previous !== updated) changeScenario('useBattleInputs',updated);
  }, async loadConditionStage(scope, signal) {
    const eventScope = feedback?.scope?.();
    const resource = stages ? {stages,snapshotId} : await directory(eventScope);
    signal?.throwIfAborted();
    const focused = scope.editMode === 'node';
    const target = focused ? {...scope,topicId:scope.topic} : null;
    const selected = focused ? matchRoguelikeStage(resource.stages,target) : matchStage(resource.stages,scope);
    if (focused && !selected) return null;
    if (!selected) throw new Error('当前关卡缺少唯一可核对的计算配置');
    const identity = JSON.stringify([resource.snapshotId,selector(selected)]);
    if (!focused && conditionResource?.identity === identity) return conditionResource;
    const [stage,engine] = await Promise.all([
      focused ? nodeStage(selected,resource.snapshotId,signal,eventScope)
        : get(stageQuery(selector(selected),resource.snapshotId),signal,eventScope),
      import('./original/entry.mjs'),
    ]);
    signal?.throwIfAborted();
    if (focused && (!supportsRoguelikeStage(stage,target,selected,resource.snapshotId) ||
        !hasRoguelikePreview(stage,target))) return null;
    const result = {identity,configuration:selector(selected),stage,engine,snapshotId:resource.snapshotId};
    if (!focused) conditionResource = result;
    return result;
  }, destroy() {
    stagePicker.destroy();
    mapPanel?.removeEventListener('toggle', pauseWhenClosed);
    globalPanel?.removeEventListener('toggle', pauseWhenClosed);
    panel.removeEventListener('keydown', tokenShortcut);
    seek.removeEventListener('pointerup',endDrag);
    seek.removeEventListener('pointercancel',endDrag);
    seek.removeEventListener('lostpointercapture',endDrag);
    note?.removeEventListener('breeze-note-document-changed', moveViewport);
    loading?.abort();
    clear();
  }};
}
