import {sourceStopped} from '../../shared/components/attributeValue.mjs';
import {formatValue} from '../../shared/data/model.mjs';
import {createFieldDisplay} from '../../shared/data/fieldDisplay.mjs';
import {createSourceMeta} from '../../shared/data/sourceMeta.mjs';
import {createMapRenderer, defaultEmptyGrid} from '../../shared/map/renderer.mjs';
import {createEnemyPreviewWorkspace} from '../../shared/enemy-preview/workspace.mjs';
import {createStageSimulatorWorkspace} from '../stage-simulator/workspace.mjs';
import {createDeploymentWorkspace} from '../deployment-planner/workspace.mjs';
import {liveBattleKey, liveBattleView} from './liveBattle.mjs';
import {createBattleRecap} from '../roguelike/battleRecap.mjs';
import {conditionPreviewScope, conditionReadScope, conditionRunVerification, conditionScope} from '../roguelike/conditionsModel.mjs';
import {createRoguelikeConditionWorkspace} from '../roguelike/conditionsWorkspace.mjs';
import {nodeFollowTarget, selectRoguelikeFollowSource} from '../roguelike/nodeFollow.mjs';
import {reportDiagnostic} from '../../shared/api/diagnostics.mjs';

const gateLabels = {spawning:'正在出怪',fragment_block:'片段条件阻塞',clearance_wait:'等待清敌',timeout_wait:'有限清敌等待',pre_delay:'波前等待',post_delay:'波后等待',mode_wait:'模式条件等待',finished:'调度结束',unknown:'门控未知'};
const unavailable = state => ['unavailable','not_collected'].includes(state?.collectionState || state?.state);
const fieldRecord = (payload, id) => payload?.fieldStates?.['stage_global.' + id] || {};
const counterGroups = new Set(['player_resources', 'enemy_counts']);
const switchState = (policy,id) => policy?.fields?.find(field => field.id === 'stage_global.' + id);
const visible = (policy, id) => switchState(policy,id)?.display !== false && switchState(policy,id)?.collect !== false;
const number = value => typeof value === 'number' && Number.isFinite(value);
const listState = (payload,id,value,policy) => {
  const field=switchState(policy,id), record=fieldRecord(payload,id);
  if(field?.display === false) return 'not_displayed';
  if(field?.collect === false || record.collectionState === 'not_collected') return 'not_collected';
  if(unavailable(record)) return 'unavailable';
  if(id === 'nextWaveEnemies' && value === null && record.collectionState === 'current'
      && !record.code && record.reason === 'selection_pending') return 'selection_pending';
  if(record.collectionState === 'last_known') return 'last_known';
  return Array.isArray(value) ? 'current' : 'unavailable';
};
const sourceFrame = (payload,id) => {
  const record=fieldRecord(payload,id);
  // Explicit null is not permission to borrow a different aggregate frame.
  const frame=Object.hasOwn(record,'sourceFrame') ? record.sourceFrame : payload.meta?.sourceFrame;
  return Number.isSafeInteger(frame) ? frame : null;
};
const listLabels = {not_displayed:'未展示',not_collected:'未采集',unavailable:'不可用',last_known:'旧',selection_pending:'等待模式选择，名单尚未确定'};
const sessionId = data => data.stage_global?.meta?.sessionId || data.clock?.meta?.sessionId;
const sharedStopped = data => sourceStopped(data.stage_global?.meta);
const topicData = (data,topic,policy) => {
  if(topic !== 'stage_global' && sharedStopped(data)) return {};
  const payload=data[topic] || {};
  const currentSession=sessionId(data);
  if(currentSession && payload.meta?.sessionId && payload.meta.sessionId !== currentSession) return {};
  return Number.isInteger(payload.meta?.policyGeneration) && Number.isInteger(policy.generation) && payload.meta.policyGeneration !== policy.generation ? {} : payload;
};

/** Presentation-only retention. Raw topics, field records and WS are
 * untouched; failed reads retain the original frame without a timeout.
 * Empty current lists replace old rows immediately. Policy/session/stop clears
 * every retained value, including folded tables and markers, without waiting for IO. */
export function createStageTopicDisplay() {
  const cache=new Map(), definitions=[['stage_map','map','map'],['stage_map','mapRuntime','mapRuntime'],
    ['stage_units','enemyLayout','enemyLayout'],['stage_units','allyLayout','allyLayout'],
    ['stage_global','nextWaveEnemies','waves.nextEnemies']];
  let scope=null, previousPolicy=null;
  return {project(data,policy,now=performance.now()) {
    const nextScope=JSON.stringify([sessionId(data),policy.generation]);
    if(scope!==nextScope || (policy.generation==null && previousPolicy!==policy) || !sessionId(data) || sharedStopped(data)) cache.clear();
    scope=nextScope; previousPolicy=policy;
    const projected={...data}; let expiresAt=null;
    for(const [topic,id,path] of definitions) {
      const payload=topicData(data,topic,policy), record=fieldRecord(payload,id), value=path.split('.').reduce((value,key)=>value?.[key],payload);
      const stopped=sourceStopped(payload.meta);
      if(!visible(policy,id) || stopped || sharedStopped(data) || record.collectionState==='not_collected' || !payload.meta?.sessionId) {cache.delete(id);continue;}
      if(['current','static'].includes(record.collectionState)) {
        // A documented current null (e.g. pending mode) is not a failed read.
        if(value==null) {cache.delete(id);continue;}
        const old=cache.get(id);
        if(old?.payload!==payload) cache.set(id,{payload,value,record});
      } else if(unavailable(record)) {
        const old=cache.get(id);
        if(!old) continue;
        const held={...(projected[topic] || payload),fieldStates:{...projected[topic]?.fieldStates,
          ['stage_global.'+id]:{...old.record,collectionState:'last_known',code:record.code,reason:record.reason}}};
        if(path.includes('.')) held.waves={...held.waves,nextEnemies:old.value};else held[path]=old.value;
        projected[topic]=held;
      } else cache.delete(id);
    }
    return {data:projected,expiresAt};
  }};
}

/** Null is not zero: only an explicitly successful empty game value has meaning. */
export function stageFieldText(id, value, record = {}) {
  if (record.collectionState === 'not_collected') return '未采集';
  if (unavailable(record)) return '不可用';
  if (value == null) {
    if (id === 'mapId' && ['current','static'].includes(record.collectionState) && (record.code ? record.code === 'DATA.NOT_PROVIDED' : record.reason === 'not_provided')) return '游戏未提供';
    if (id === 'waveWait' && record.collectionState === 'current' && !record.code && record.reason === 'not_applicable') return '当前阶段无等待';
    return '不可用';
  }
  if (id === 'isPaused') return value === true ? '暂停' : value === false ? '进行中' : '不可用';
  if (id === 'timeScale') return number(value) ? `${value} ×` : '不可用';
  if (id === 'speedLevel') return `档位 ${value}`;
  if (id === 'state') return ({PLAYING:'进行中',playing:'进行中',INIT:'初始化',READY:'准备中',END:'已结束',FINISHED:'已结束'})[value] || formatValue(value);
  if (id === 'currentWave' || id === 'nextWave') return `第 ${value.ordinal ?? value.index + 1} / ${value.totalConfigured ?? '—'} 波`;
  if (id === 'waveGate') return [gateLabels[value.kind] || value.kind || '门控未知',
    Number.isInteger(value.fragmentIndex) ? `片段索引 ${value.fragmentIndex}` : '',
    Number.isInteger(value.actionIndex) ? `行动索引 ${value.actionIndex}` : '',
    Number.isInteger(value.blockingEnemyCount) ? `阻塞敌人 ${value.blockingEnemyCount}` : '',
    Number.isInteger(value.blockCounter) ? `阻塞计数 ${value.blockCounter}` : ''].filter(Boolean).join(' · ');
  if (id === 'waveWait') return waveWaitText(value);
  if (id === 'mode') return value.name || value.type || value.kind || formatValue(value);
  return formatValue(value);
}

/** Coroutine resume counts are deliberately never renamed frames or divided by 30. */
export function waveWaitText(wait) {
  if (!wait || wait.kind === 'unavailable') return '不可用';
  if (wait.kind === 'not_applicable') return '无等待';
  if (wait.kind === 'undetermined') return '条件等待，时间不确定';
  const budget = wait.kind === 'timeout_budget';
  const prefix = budget ? '最多剩余 ' : '剩余 ';
  const earlier = budget || wait.mayFinishEarlier ? '（可提前结束）' : '';
  if (number(wait.remainingSeconds) && ['logical_time_estimate','mode_logical_timer'].includes(wait.secondsBasis)) {
    const basis = wait.secondsBasis === 'mode_logical_timer' ? '模式计时器' : '已核验时基估计';
    return `${prefix}${wait.remainingSeconds} 逻辑秒（${basis}）${earlier}`;
  }
  if (Number.isInteger(wait.remainingResumeCount)) return `${prefix}${wait.remainingResumeCount} 次恢复（秒数未确认）${earlier}`;
  return '等待量尚未取得';
}

/** Read-only projection of the three topics; the existing main clock stays authoritative. */
export function stageGlobalView(data = {}, policy = {}) {
  const global = topicData(data,'stage_global',policy), waves = global.waves || {}, runtime = global.runtime || {}, identity = global.identity || {};
  const values = {stageName:identity.stageName, levelId:identity.levelId, state:runtime.state, isPaused:runtime.isPaused,
    speedLevel:runtime.speedLevel,timeScale:runtime.timeScale,mode:global.mode,currentWave:waves.current,nextWave:waves.next,waveGate:waves.gate,waveWait:waves.wait};
  const labels = {stageName:'关卡名字',levelId:'地图 ID',state:'战斗状态',isPaused:'暂停状态',speedLevel:'配置速度',timeScale:'实际引擎倍率',mode:'模式',currentWave:'当前配置波次',nextWave:'下一配置波次',waveGate:'当前换波条件',waveWait:'活动等待'};
  const facts = Object.entries(values).map(([id,value]) => {
    // levelId belongs to the existing identity collection group, not raw mapId.
    const sourceId = id === 'levelId' ? 'stageName' : id;
    const record = fieldRecord(global,sourceId);
    let text = visible(policy,sourceId) ? stageFieldText(id,value,record) : switchState(policy,sourceId)?.display === false ? '未展示' : '未采集';
    if (id === 'nextWave' && value == null && visible(policy,id) && !unavailable(record)) text = ({none:'无后续配置波次',pending:'等待模式选择',unknown:'下一波未知'})[waves.nextSelection] || text;
    return {id,fieldId:'stage_global.'+sourceId,label:labels[id],text,record};
  });
  // The field policy carries the packaged contract, including titles and paths.
  for (const field of policy.fields || []) {
    if (field.topic !== 'stage_global' || !counterGroups.has(field.group)) continue;
    const id = field.id.slice('stage_global.'.length);
    const key = field.paths[0].slice('runtime.'.length);
    const record = fieldRecord(global, id);
    const text = field.display === false ? '未展示' : field.collect === false ? '未采集'
      : stageFieldText(id, runtime[key], record);
    facts.push({id, fieldId:field.id, label:field.label, text, record, counter:true});
  }
  const units = topicData(data,'stage_units',policy);
  const listStates={nextEnemies:listState(global,'nextWaveEnemies',waves.nextEnemies,policy),
    enemyLayout:listState(units,'enemyLayout',units.enemyLayout,policy),
    allyLayout:listState(units,'allyLayout',units.allyLayout,policy)};
  return {clock:data.clock || {}, global, facts,
    listStates,
    stageId:visible(policy,'stageName') ? identity.stageId || identity.levelId || '—' : '未展示',
    nextEnemies:visible(policy,'nextWaveEnemies') && !unavailable(fieldRecord(global,'nextWaveEnemies')) && Array.isArray(waves.nextEnemies) ? waves.nextEnemies : [],
    enemyLayout:visibleLayout(units,'enemyLayout',policy),
    allyLayout:visibleLayout(units,'allyLayout',policy),
  };
}

function visibleLayout(units,key,policy) {
  return visible(policy,key) && !unavailable(fieldRecord(units,key)) && Array.isArray(units[key]) ? units[key] : [];
}

const tileProperties=['tileKey','heightType','buildableType','passableMask','playerSideMask','advancedBuildableMask'];
function flattenTiles(selected,rows,cols) {
  const tiles=[];
  for(let row=rows-1;row>=0;row--) for(let col=0;col<cols;col++) tiles.push({row,col,...selected.tiles[row][col]});
  return tiles;
}

/** One bounded presentation cache. Compare current payload contents, not just
 * revision: runtime terrain can change without changing the base revision. */
export function createTileProjection() {
  let previous=null, previousRows=0, previousCols=0, tiles=[];
  return (selected,rows,cols)=>{
    if(previous===selected && previousRows===rows && previousCols===cols) return tiles;
    const same=previous && previousRows===rows && previousCols===cols
      && selected.tiles.every((line,r)=>line.every((tile,c)=>tileProperties.every(key=>tile?.[key]===previous.tiles[r][c]?.[key])
        && JSON.stringify([tile?.blackboard,tile?.blackboardMeta])===JSON.stringify([previous.tiles[r][c]?.blackboard,previous.tiles[r][c]?.blackboardMeta])));
    if(!same) tiles=flattenTiles(selected,rows,cols);
    previous=selected;previousRows=rows;previousCols=cols;
    return tiles;
  };
}

/** Canonical coordinates are bottom-left; only display order is reversed here. */
export function boardView(data = {}, policy = {}, projectTiles = flattenTiles, realTime = true) {
  const payload = topicData(data,'stage_map',policy), base = payload.map;
  if (!visible(policy,'map') || unavailable(fieldRecord(payload,'map')) || !base || !Number.isInteger(base.rows) || !Number.isInteger(base.cols)
      || base.rows < 1 || base.cols < 1 || base.rows * base.cols > 65536 || !Array.isArray(base.tiles)
      || base.tiles.length !== base.rows || base.tiles.some(row => !Array.isArray(row) || row.length !== base.cols)) return {available:false,tiles:[],markers:[],unplaced:[]};
  const runtime = payload.mapRuntime;
  const useRuntime = realTime && visible(policy,'mapRuntime') && !unavailable(fieldRecord(payload,'mapRuntime')) && runtime?.revision === base.revision
    && Array.isArray(runtime.tiles) && runtime.tiles.length === base.rows && runtime.tiles.every(row => Array.isArray(row) && row.length === base.cols);
  const selected = useRuntime ? runtime : base, tiles = projectTiles(selected,base.rows,base.cols);
  const unitSession=data.stage_units?.meta?.sessionId, mapSession=payload.meta?.sessionId;
  const matched = !unitSession || !mapSession || unitSession === mapSession;
  const units=realTime && matched ? topicData(data,'stage_units',policy) : {}, markers = [], unplaced = [];
  for (const [kind,key] of [['enemy','enemyLayout'],['ally','allyLayout']]) {
    for (const item of visibleLayout(units,key,policy)) {
      const x = kind === 'enemy' ? item.position?.x : item.grid?.col;
      const y = kind === 'enemy' ? item.position?.y : item.grid?.row;
      const entry = {...item,kind,entityKind:item.kind,x,y};
      // Do not clamp, infer, or borrow historical coordinates for missing entities.
      if (number(x) && number(y) && x >= 0 && y >= 0 && x < base.cols && y < base.rows) markers.push(entry);
      else unplaced.push({...entry,placementReason:number(x) && number(y) ? '坐标超出棋盘' : '没有可用坐标'});
    }
  }
  const mapField=useRuntime?'mapRuntime':'map';
  const enemyState=listState(units,'enemyLayout',units.enemyLayout,policy);
  const allyState=listState(units,'allyLayout',units.allyLayout,policy);
  const sources={map:{sourceFrame:sourceFrame(payload,mapField),state:fieldRecord(payload,mapField).collectionState || (useRuntime?'current':'static'),active:true},
    enemyLayout:{sourceFrame:sourceFrame(units,'enemyLayout'),state:enemyState,active:enemyState === 'current'},
    allyLayout:{sourceFrame:sourceFrame(units,'allyLayout'),state:allyState,active:allyState === 'current'}};
  for(const key of ['enemyLayout','allyLayout']) if(sources[key].state==='last_known') sources[key].active=true;
  const active=Object.values(sources).filter(item=>item.active), frames=active.map(item=>item.sourceFrame);
  const frameRelation=active.length === 1 ? 'no_layout' : frames.some(frame=>frame === null) ? 'unknown_frame' : new Set(frames).size === 1 ? 'same_frame' : 'mixed_frames';
  return {available:true,rows:base.rows,cols:base.cols,layer:useRuntime?'runtime':'base',revision:base.revision,tiles,markers,unplaced,sources,frameRelation};
}

/** Stable DOM owner: only changed text/tiles/markers mutate; raw JSON is lazy. */
export function createStageGlobalRenderer(root, {table, policy = () => ({}), retained = () => false,
  previewMode = () => false, summaryData = data => data, online = () => false, clockOnline = () => false,
  request, openContent, actionFeedback, getById, offlineMode, focusWorkbench}) {
  const doc = root.ownerDocument, find = getById ?? (id => doc.getElementById(id));
  const mapHost=find('global-perspective-map');
  const mapEmpty=find('global-map-empty');
  const mapRetained=find('global-map-retained');
  const wavePanel=find('global-wave-panel'), mapPanel=find('global-map-panel');
  const mapSection = mapPanel.closest('details.index-note');
  const simulatorPanel=find('stage-simulator');
  const deploymentPanel=find('deployment-planner');
  let screenActive = true;
  const mapVisible = () => screenActive && mapPanel.open && Boolean(mapSection?.open);
  const onFollow = () => updateFollowers(lastFollowData);
  const deployment=deploymentPanel ? createDeploymentWorkspace(deploymentPanel, onFollow, actionFeedback) : null;
  let offlineStage = null, previousOfflineMap = null, lastMapData = {}, lastFollowData = {};
  const recap = createBattleRecap();
  let completedBattle = null, nodeReference = null, lastNodeReference = null, holdRogueView = false;
  const simulator=simulatorPanel ? createStageSimulatorWorkspace(simulatorPanel, selection => {
    offlineStage = selection;
    if (mapPanel.open) drawMapPanels(lastData, lastMapData);
  }, onFollow, actionFeedback) : null;
  const perspective=mapHost?createMapRenderer(mapHost,{onRealTimeChange:() => {
    if (mapPanel.open) drawMapPanels(lastData,lastMapData);
  }}):null;
  let appliedConditions, currentConditionScope, conditionSamples, editorNodeKey, canEditConditions = false;
  const conditions = createRoguelikeConditionWorkspace(doc,{
    loadStage:simulator?.loadConditionStage,feedback:actionFeedback,
    onPreviewChange:onFollow,
    onApply(next) {
      appliedConditions = next;
      if (!screenActive || !previewMode()) return;
      simulator?.setRunConditions(next);
      if (mapPanel.open) drawMapPanels(lastData,lastMapData);
    },
  });
  const preview=find('enemy-preview-side') ? createEnemyPreviewWorkspace(doc, perspective, {
    request, openContent,
    visible:mapVisible,
    openConditions:button => { focusWorkbench?.(); conditions.open(button); },
  }) : null;
  const suspendFoldedPreview = () => {if (!mapVisible()) preview?.suspend();};
  mapPanel.addEventListener('toggle',suspendFoldedPreview);
  mapSection?.addEventListener('toggle',suspendFoldedPreview);
  const offlineOnly = () => previewMode() && (offlineMode?.() ?? root.closest('[data-rogue-offline]') !== null);
  const set = (id,value) => { const element=find(id), text=String(value); if (element && element.textContent !== text) element.textContent=text; };
  const facts = new Map(), tileNodes = new Map(), markerNodes = new Map();
  const display = createFieldDisplay(), topicDisplay=createStageTopicDisplay();
  const source = createSourceMeta(find('global-meta'), {sourceLabel:'运行采样帧',additionalFrames:[{key:'clockSourceFrame',label:'时钟来源帧'}]});
  let shape = '', expiry = null, lastData = {}, previousMap = null, previousUnits = null, previousSession = null, previousEmptyGrid;
  let previousRealTime;
  const displayPayloads = new WeakMap();
  const append = (tag,host,className,text) => {const element=doc.createElement(tag); if(className) element.className=className; if(text!==undefined) element.textContent=text; host.append(element); return element;};
  const factHost = find('global-facts');
  const counterHost = find('global-counters') || factHost;
  let projectTiles=createTileProjection(), renderedTiles=null;
  function updateSources(data) {
    if (!screenActive) return;
    data = summaryData(data);
    const payload=topicData(data,'stage_global',policy()), clock=data.clock || {};
    const sameSession=!sessionId(data) || !clock.meta?.sessionId || clock.meta.sessionId===sessionId(data);
    source.update({...payload.meta,sourceFrame:payload.meta?.runtimeFrame,
      clockSourceFrame:sameSession?clock.meta?.sourceFrame:null},'多来源采样');
  }
  function drawMap(data, offlineMap = null) {
    const emptyGrid = previewMode() ? defaultEmptyGrid : null;
    const currentSession=offlineMap ? 'offline:' + offlineMap.revision : sessionId(data) ?? data.stage?.meta?.sessionId;
    const realTime = perspective?.realTimeEnabled ?? true;
    const unitInput = realTime ? data.stage_units : null;
    if (offlineMap && previousOfflineMap === offlineMap && previousMap !== null) return;
    if (previousMap === data.stage_map && previousUnits === unitInput && previousSession === currentSession && previousRealTime === realTime &&
        previousOfflineMap === offlineMap && previousEmptyGrid === emptyGrid) return;
    if(previousSession!==currentSession) {projectTiles=createTileProjection();renderedTiles=null;}
    previousMap=data.stage_map; previousUnits=unitInput; previousSession=currentSession; previousOfflineMap=offlineMap;
    previousEmptyGrid=emptyGrid;
    previousRealTime=realTime;
    const view = offlineMap || boardView(data,policy(),projectTiles,realTime), board=find('global-board'), markers=find('global-markers');
    perspective?.update(view,currentSession,emptyGrid);
    board.hidden=!view.available;
    if (mapEmpty) mapEmpty.hidden=view.available || Boolean(perspective && emptyGrid);
    if (!view.available) {
      set('global-map-empty',mapEmpty?.hidden ? '' : '地图不可用或未展示');
      board.replaceChildren(); markers.replaceChildren(); tileNodes.clear(); markerNodes.clear();
      shape=''; renderedTiles=null; projectTiles=createTileProjection();
      return;
    }
    if (perspective) return;
    if(shape !== `${view.rows}:${view.cols}`) {
      board.replaceChildren(); tileNodes.clear(); shape=`${view.rows}:${view.cols}`;
      board.style.setProperty('--map-cols',view.cols); board.style.setProperty('--map-rows',view.rows);
      markers.style.setProperty('--map-cols',view.cols); markers.style.setProperty('--map-rows',view.rows);
    }
    if(renderedTiles!==view.tiles) {
      for(const tile of view.tiles) {
        const key=`${tile.row}:${tile.col}`;
        let cell=tileNodes.get(key);
        if(!cell) {cell=append('div',board,'global-tile'); tileNodes.set(key,cell);}
        const text=tile.tileKey ?? '不可用', hint=`(${tile.col}, ${tile.row}) · ${text}\n高度 ${tile.heightType ?? '—'} · 建造类型 ${tile.buildableType ?? '—'} · 通行掩码 ${tile.passableMask ?? '—'} · 阵营掩码 ${tile.playerSideMask ?? '—'} · 高级建造掩码 ${tile.advancedBuildableMask ?? '—'}`;
        if(cell.title!==hint) cell.title=hint;
        if(cell.textContent!==`${tile.col},${tile.row}`) cell.textContent=`${tile.col},${tile.row}`;
        const styleKey=({tile_start:'start',tile_end:'end',tile_floor:'floor',tile_road:'road',tile_forbidden:'forbidden',tile_hole:'hole'})[text] || 'unknown';
        if(cell.dataset.type!==styleKey) cell.dataset.type=styleKey;
      }
      renderedTiles=view.tiles;
    }
    const wanted=new Set();
    for(const item of view.markers) {
      const key=`${item.kind}:${item.id}`; wanted.add(key);
      let marker=markerNodes.get(key);
      if(!marker) {marker=append('span',markers,'global-marker '+item.kind); markerNodes.set(key,marker);}
      const text=item.kind === 'enemy' ? '敌' : ({0:'↑',1:'→',2:'↓',3:'←'})[item.direction] || '我';
      if(marker.textContent!==text) marker.textContent=text;
      const left=`${(item.x+.5)*100/view.cols}%`, bottom=`${(item.y+.5)*100/view.rows}%`;
      if(marker.style.left!==left) marker.style.left=left;
      if(marker.style.bottom!==bottom) marker.style.bottom=bottom;
      const hint=`${item.name || item.enemyId || item.characterId || item.id} · (${item.x}, ${item.y}) · ${item.stateName || item.directionName || '—'}`;
      if(marker.title!==hint) marker.title=hint;
    }
    for(const [key,marker] of markerNodes) if(!wanted.has(key)) {marker.remove(); markerNodes.delete(key);}
  }
  function drawMapPanels(data, mapData) {
    if (!mapVisible()) return;
    const rogueMode = previewMode();
    const historical = rogueMode && holdRogueView && lastNodeReference;
    if (mapRetained) mapRetained.hidden = !(historical || (rogueMode && completedBattle && !nodeReference));
    if (rogueMode && nodeReference) {
      const {reference} = nodeReference;
      drawMap({},reference?.map);
      preview?.draw({},false,true,reference?.enemies,undefined,undefined,canEditConditions);
      return;
    }
    const reference = rogueMode && !simulator?.following ? offlineStage : null;
    const validScope = rogueMode && currentConditionScope && currentConditionScope.sessionId === data.stage?.meta?.sessionId;
    const active = validScope && appliedConditions?.scope.sessionId === currentConditionScope.sessionId &&
      appliedConditions?.scope.runId === currentConditionScope.runId &&
      appliedConditions?.scope.nodeSlot === currentConditionScope.nodeSlot ? appliedConditions : null;
    const configured = active && (offlineStage?.runConditions === active ? offlineStage.conditionPreview : active.preview);
    const fallback = shown => {
      if (!rogueMode || !simulator?.following || !offlineStage?.battleKey) return undefined;
      const currentPolicy = policy();
      if (currentPolicy.fields?.some(field => (field.id === 'stage_global.map' || field.id === 'enemy.eid') &&
          (field.collect === false || field.display === false))) return undefined;
      if (liveBattleKey(shown,currentPolicy) === offlineStage.battleKey) return offlineStage.enemies;
      return undefined;
    };
    if (rogueMode && completedBattle && !reference) {
      drawMap(completedBattle);
      preview?.draw(completedBattle,true,true,undefined,fallback(completedBattle),undefined,canEditConditions);
      return;
    }
    if (historical && !reference) {
      drawMap({},historical.map);
      preview?.draw({},false,true,historical.enemies,undefined,undefined,canEditConditions);
      return;
    }
    if (offlineOnly()) {
      drawMap({}, reference?.map);
      preview?.draw({}, false, true, reference?.enemies,undefined,undefined,canEditConditions);
      return;
    }
    drawMap(mapData,configured ? null : reference?.map);
    preview?.draw(data,online(),rogueMode,reference?.enemies,fallback(data),configured,canEditConditions);
  }

  function updateNodeReference(target, withEnemies) {
    const nextKey = target ? JSON.stringify([target.key,withEnemies ? target.inputs : null]) : null;
    if ((nodeReference?.key ?? null) === nextKey) return;
    nodeReference?.controller.abort();
    nodeReference = null;
    if (target) {
      const controller = new AbortController();
      const active = nodeReference = {key:nextKey,controller};
      simulator.loadNodeReference(target,controller.signal,withEnemies).then(reference => {
        if (controller.signal.aborted) return;
        active.reference = reference;
        if (reference?.map?.available) lastNodeReference = reference;
        if (mapPanel.open) drawMapPanels(lastFollowData,lastMapData);
      }).catch(error => {
        if (!controller.signal.aborted) void reportDiagnostic('ui.asset_unavailable',error,actionFeedback?.scope?.());
      });
    }
  }

  const projectLiveTiles = createTileProjection();
  let liveBoard, liveBoardKey;
  function updateFollowers(data = lastData) {
    if (!screenActive) return;
    lastFollowData = data;
    const visible = previewMode();
    const currentPolicy = policy();
    const blocked = id => currentPolicy.fields?.some(field => field.id === id &&
      (field.collect === false || field.display === false));
    const expanded = mapVisible();
    const canRetain = visible && data.captureEngines?.source === 'pc' && !blocked('stage_global.map');
    const retained = recap.update(data,currentPolicy.generation,online());
    completedBattle = canRetain ? retained : null;
    if ((data.captureEngines?.source && data.captureEngines.source !== 'pc') || blocked('stage_global.map')) lastNodeReference = null;
    else if (blocked('enemy.eid') && lastNodeReference?.enemies) lastNodeReference = {...lastNodeReference,enemies:undefined};
    const canFollowNode = visible && expanded && online() && !blocked('stage_global.map');
    const allowed = canFollowNode && !blocked('enemy.eid');
    const samples = [allowed,data.captureEngines?.source,data.roguelike,data.stage,data.stage_enemy_preview,currentPolicy.generation];
    const conditionsChanged = !conditionSamples || samples.some((value,index) => value !== conditionSamples[index]);
    if (conditionsChanged) {
      conditionSamples = samples;
      const next = allowed ? conditionScope(data,currentPolicy.generation) : null;
      const waitingForSample = allowed && currentConditionScope && data.captureEngines?.source === 'pc' &&
        data.stage?.meta?.sessionId === currentConditionScope.sessionId &&
        data.stage.meta.policyGeneration === currentPolicy.generation &&
        ['frame_inconsistent','read_failed'].includes(data.roguelike?.meta?.reason);
      currentConditionScope = next ?? (waitingForSample ? currentConditionScope : null);
      simulator?.setLiveRunConditions(currentConditionScope);
    }
    let battle = null, nodeTarget = null, reviewing = false;
    let active;
    if (visible && expanded && online()) {
      active = !offlineOnly() && liveBattleKey(data,currentPolicy) ? data : null;
      const target = canFollowNode ? nodeFollowTarget(data,currentPolicy.generation) : null;
      const selected = selectRoguelikeFollowSource(active,target,completedBattle);
      if (selected.battleData && (simulator?.following || deployment?.following)) {
        battle = followedBattle(selected.battleData,currentPolicy);
      }
      nodeTarget = selected.nodeTarget;
      reviewing = selected.reviewing && Boolean(battle);
    }
    holdRogueView = canRetain && !active && !nodeTarget;
    const conditionSource = conditionReadScope(data,currentPolicy.generation);
    if (conditionsChanged || editorNodeKey !== nodeTarget?.key) {
      editorNodeKey = nodeTarget?.key;
      const localScope = allowed ? conditionPreviewScope(data,conditionSource,nodeTarget) : null;
      const editorScope = nodeTarget ? localScope : currentConditionScope ?? localScope;
      canEditConditions = Boolean(editorScope);
      conditions.update(editorScope,conditionRunVerification(data,currentPolicy.generation));
    }
    const conditionedTarget = conditions.previewInputs(nodeTarget,conditionSource);
    if (simulator) updateNodeReference(conditionedTarget,allowed);
    simulator?.update({visible,expanded,battle,nodeTarget:conditionedTarget,retain:holdRogueView,reviewing});
    deployment?.update({visible,expanded,battle,nodeTarget:conditionedTarget,retain:holdRogueView,reviewing});
    if (expanded) drawMapPanels(data,lastMapData);
  }

  function followedBattle(shown,currentPolicy) {
    const stageMeta = shown.stage?.meta;
    const sameSession = shown.stage_global?.meta?.sessionId === stageMeta?.sessionId;
    const global = sameSession ? shown.stage_global : undefined;
    const key = [stageMeta?.sessionId, currentPolicy, shown.stage_map, sharedStopped({stage_global:global})];
    if (!liveBoardKey || key.some((value,index) => value !== liveBoardKey[index])) {
      liveBoard = boardView({stage_map:shown.stage_map,stage_global:global,clock:{meta:stageMeta}},currentPolicy,projectLiveTiles);
      liveBoardKey = key;
    }
    return liveBattleView(clockOnline() ? shown : {...shown,clock:null},currentPolicy,liveBoard);
  }
  function draw(data = lastData, forceMap = false) {
    if (!screenActive) return;
    lastData=data;
    const summary = summaryData(data);
    const blank = previewMode() && !summary.stage_global;
    const view=stageGlobalView(summary,policy()), payload=view.global;
    const presentation=topicDisplay.project(data,policy()), presentedView=stageGlobalView(summaryData(presentation.data),policy());
    lastMapData = presentation.data;
    const columns=view.facts.map(item => ({key:item.id,fieldId:item.fieldId}));
    let displayPayload=displayPayloads.get(payload);
    if(!displayPayload || displayPayload.policy !== policy()
        || displayPayload.meta.code !== payload.meta?.code
        || displayPayload.meta.reason !== payload.meta?.reason
        || displayPayload.meta.sessionId !== payload.meta?.sessionId) {
      const row={id:'global',fieldStates:payload.fieldStates || {},columns:Object.fromEntries(view.facts.map(item => [item.id,item.text]))};
      // Aggregates deliberately have multiple producers. Field records already
      // describe dynamic guard failures; applying the entity-wide failedBatch
      // rule would falsely invalidate independent clock/static successes. This
      // presentation-only scope omits batch verdicts, never rewrites canonical
      // metadata (raw JSON and source.update below keep the actual verdict).
      const {frameConsistent,collectionState,...presentationMeta}=payload.meta || {};
      displayPayload={meta:presentationMeta,items:[row],policy:policy()};
      displayPayloads.set(payload,displayPayload);
    }
    const row=displayPayload.items[0];
    const presented=display.project(displayPayload, {kind:'stage_global',policy:policy(),precision:2,retained:retained()},columns,(item,column)=>item.columns[column.key]);
    // The failure hold is presentation only: originals below remain canonical.
    clearTimeout(expiry);
    const deadlines=[presented.expiresAt,presentation.expiresAt].filter(value=>value!==null);
    if(deadlines.length) expiry=setTimeout(()=>draw(),Math.max(0,Math.min(...deadlines)-performance.now()+1));
    for(const item of view.facts) {
      let value=facts.get(item.id);
      if(!value) {const box=append('div',item.counter ? counterHost : factHost,'global-fact'); append('span',box,'',item.label); value=append('strong',box); facts.set(item.id,value);}
      const cell=presented.cell(row,{key:item.id});
      const pending = item.counter && cell.freshness === 'unavailable' && !cell.code && item.record.reason === 'source_unverified';
      const text = blank ? '—' : pending ? '来源待验证' : cell.text;
      if(value.textContent!==text) value.textContent=text;
      if(value.dataset.freshness!==cell.freshness) value.dataset.freshness=cell.freshness;
    }
    if (find('global-wave-detail').parentElement.open) {
      const waves = payload.waves;
      const hasWaves = Boolean(waves && Object.keys(waves).length);
      find('global-wave-detail').className = hasWaves ? 'raw-data' : 'empty-state';
      set('global-wave-detail', hasWaves ? JSON.stringify(waves, null, 2) : '当前没有可显示的波次数据。');
    }
    updateSources(data);
    if (wavePanel.open) {
      table('global-wave-table',[['enemyId','敌人 ID'],['count','数量'],['fragmentIndex','片段索引'],['actionIndex','行动索引'],['routeIndex','路线索引'],['preDelay','前置等待（秒）'],['interval','生成间隔（秒）'],['selection','确定状态'],['hiddenGroup','隐藏组'],['randomGroup','随机组'],['randomPack','随机包']].map(([key,label])=>({key,label})),presentedView.nextEnemies,(item,column)=>{
        const text=column.key==='selection' ? ({confirmed:'已确定',conditional:'条件候选'})[item.selection] || formatValue(item.selection) : formatValue(item[column.key]);
        return {text, freshness:text === '—' ? 'unverified' : retained() ? 'last_known' : presentedView.listStates.nextEnemies};
      });
    }
    set('global-wave-status',blank ? '—' : ['current','last_known'].includes(presentedView.listStates.nextEnemies) ? `${presentedView.nextEnemies.length} 项配置${presentedView.listStates.nextEnemies==='last_known'?'（旧）':''}（不是已实例化敌人）` : listLabels[presentedView.listStates.nextEnemies] || '不可用');
    if(forceMap) {previousMap=null;previousUnits=null;}
    updateFollowers(data);
  }
  return {draw, updateSources, updateFollowers,
    prepareClose() {return deployment?.prepareClose() ?? {saved:true,recoverable:false};},
    setActive(next) {
      if (screenActive === next) return;
      screenActive = next;
      perspective?.setActive(next);
      if (!next) {
        preview?.suspend();
        clearTimeout(expiry);
        nodeReference?.controller.abort();
        nodeReference = null;
        conditionSamples = null;
        appliedConditions = null;
        conditions.suspend();
        simulator?.suspend();
        deployment?.suspend();
      }
    },
    destroy(){clearTimeout(expiry);nodeReference?.controller.abort();conditions.destroy();preview?.destroy();
      mapPanel.removeEventListener('toggle',suspendFoldedPreview);
      mapSection?.removeEventListener('toggle',suspendFoldedPreview);
      perspective?.destroy();simulator?.destroy();deployment?.destroy();}};
}
