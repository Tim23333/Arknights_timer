import {failureText, preference, reportDiagnostic, requestJson} from '../../shared/api/diagnostics.mjs';
import {workspaceRequest} from '../../shared/api/workspaceStorage.mjs';
import {createRequestCache} from '../../shared/data/requestCache.mjs';
import {jsonPeak,metadataKey,MiB,resourceMetadata} from '../../shared/resources/metadataCache.mjs';
import {createWorkspacePersistence, readBrowserWorkspace} from '../../shared/data/workspacePersistence.mjs';
import {createBrowserWorkspaceRecovery} from '../../shared/data/workspaceRecovery.mjs';
import {createPlanningBoard} from './board.mjs';
import {applyDraftWrite, draftAffectedKeys, draftWriteKey, draftWriteTarget, includesLegacyDrafts,
  mergeDraftDocuments} from './draftPersistence.mjs';
import {boardFromLevel, canDeploy, cellKey, configure, coordinate, directions, emptyPlan, place,
  sanitizePlan, sanitizeSquad, summonIds, turn, withdraw} from './model.mjs';
import {createRoutePanel} from './routePanel.mjs';
import {addPortrait, addSkillIcon, createToolbox} from './toolbox.mjs';
import {applicableRules, fixedSetup, variantList} from './levelRules.mjs';
import {acquireOperatorCatalog,loadOperatorCatalog} from '../roguelike/formation.mjs';
import {initializeFollowPreference} from '../roguelike/followPreference.mjs';
import {createStagePicker} from '../roguelike/stagePicker.mjs';
import {levelPath, matchRoguelikeStage, matchStage, selector, stageQuery, supportsRoguelikeStage} from '../stage-simulator/stageMatch.mjs';
import {battleSquad, levelFromBattle, levelFromNode, levelFromSimulatorNode, matchDeploymentBattle, matchDeploymentNode,
  nodePlacementVariant} from './liveLevel.mjs';

const storageKey = 'breeze.deployment-planner.v1';
const draftSelector = ({key,snapshotId,squadSnapshotId,updateLegacySquad}) => ({key,snapshotId,squadSnapshotId,updateLegacySquad});
const url = '/api/deployment';
const MAX_IMPORT_BYTES = 1024 * 1024;
const MAX_HISTORY = 80;
const DIRECTORY_LIMIT = 2 * MiB;
const snapshotPattern = /^[a-f0-9]{64}$/;
const withSnapshot = (route, id) => id ? route + (route.includes('?') ? '&' : '?') + 'snapshot=' + encodeURIComponent(id) : route;
const labels = {characterLimit:'可部署角色数',maxLifePoint:'目标生命',initialCost:'初始费用',
  maxCost:'最大费用',costIncreaseTime:'费用回复间隔',isTrainingLevel:'训练关卡',isHardTrainingLevel:'训练难度'};
const eventNames = {deploy:'部署',withdraw:'撤退',turn:'转向'};
const variantText = {normal:'默认布置',hard:'突袭布置'};
const selectionKey = ({unit,owner,card}) => [unit,owner,card].join(':');
const stagePrompt = '请选择关卡', waitingForBattle = '等待进入 PC 肉鸽关卡';

export function createDeploymentWorkspace(panel, onFollow, feedback) {
  const doc = panel.ownerDocument, view = doc.defaultView;
  const find = name => panel.querySelector(`[data-deploy-${name}]`);
  const names = ['stage','open','follow','history-plan','variant','variant-label','status','squad','count','undo','redo',
    'clear','import','file','export','parameters','runes','groups','groups-panel','log','events','toolbox','toolbox-toggle'];
  const ui = Object.fromEntries(names.map(name => [name,find(name)]));
  const saveFollow = initializeFollowPreference(ui.follow, 'deployment');
  const stagePicker = createStagePicker(panel.querySelector('[data-stage-picker]'),{
    onSelect:manual,
  });
  let active = false, showingRogue = false, loading = null, level = null, key = '', variant = 'normal';
  let manualDraft, latestBattle, latestNode, followedKey, installedKey, stageIndex, fallbackGrid, awaitingGrid, pendingConfig;
  let squadStamp, showingRecap = false;
  let directory, catalog, toolbox, boardView, context, defaultStatus = stagePrompt;
  const retainedSnapshots = createRequestCache(12,{maxInflight:1,maxQueued:6});
  let catalogLease;
  const editsBeforeRestore = new Map();
  let drafts = mergeDraftDocuments();
  let observedDraft, legacyDraft, archivedPlan, variantRequest;
  let primarySnapshot, importRevision = 0, savedLoad, hydrated = false, editStamp = 0, disposed = false;
  let saveTimer, saveStarted;
  let squad = {}, plan = emptyPlan(), undo = [], redo = [], optional = new Set(), random = {};
  const board = createPlanningBoard(panel,{
    changed() {syncSquadSelection();routes.refresh();},
    canDeploy: (selection,tile) => !!context && canDeploy(context,plan,selection,tile),
    configFor, status:show,
    place(selection,tile,direction) {
      const next = place(context,plan,selection,tile,direction);
      if (next === plan) return;
      commit(next);
      show('');
    },
    turn(item,direction) {commit(turn(plan,item,direction));},
    withdraw(item) {commit(withdraw(plan,item));},
  });
  const routes = createRoutePanel(panel,board);
  const readLegacy = () => readBrowserWorkspace(view.localStorage,storageKey,
    value => value?.version === 1 && !Array.isArray(value));
  const requestDraft = (op,data,options) => {
    const reading = op === 'read-target' || op === 'history-index';
    const signal = reading ? AbortSignal.any([AbortSignal.timeout(15000),...(options?.signal ? [options.signal] : [])])
      : options?.signal;
    return workspaceRequest('deployment',op,data,{...options,signal,eventScope:feedback?.scope?.()});
  };
  const readTarget = (target,options) => requestDraft('read-target',draftSelector(target),options);
  const persistence = createWorkspacePersistence({
    request:requestDraft,readTarget,
    readLegacy,keyOf:draftWriteKey,targetOf:draftWriteTarget,applyWrite:applyDraftWrite,includesLegacy:includesLegacyDrafts,
    affectedKeys:draftAffectedKeys,recovery:createBrowserWorkspaceRecovery(() => view.localStorage,storageKey),
    onProblem(error,phase) {
      if (disposed) return;
      const label = {read:'布置恢复失败',migration:'旧布置迁移待完成',write:'布置保存失败',
        recovery:'近期布置待处理'}[phase];
      if (active && (phase === 'write' || phase === 'recovery')) show(failureText(error,'无法保存到本机，可导出当前布置'));
      feedback?.fail(label,'ui.action_failed',error,feedback.scope?.());
    },
    onSaved(change,revision) {
      if (disposed) return;
      if (observedDraft?.key === draftWriteKey(change)) observedDraft.revision = Math.max(observedDraft.revision,revision);
      feedback?.recovered('布置保存失败',feedback.scope?.());
    },
  });

  function restoreDrafts() {
    if (hydrated) return Promise.resolve();
    savedLoad ??= persistence.restore().then(({legacy,localRecovery}) => {
      if (disposed) return;
      legacyDraft = legacy;
      drafts = mergeDraftDocuments(legacy,localRecovery);
      for (const change of editsBeforeRestore.values()) drafts = applyDraftWrite(drafts,change);
      editsBeforeRestore.clear();
      hydrated = true;
      feedback?.recovered('布置恢复失败',feedback.scope?.());
    }).catch(() => {
      if (!editStamp && !disposed) {
        const saved = preference(readLegacy,null);
        if (saved) drafts = mergeDraftDocuments(saved.data);
      }
    }).finally(() => {savedLoad = null;});
    return savedLoad;
  }

  function draftTarget(key, snapshotId, squadSnapshotId, primary = primarySnapshot) {
    return {key,snapshotId,squadSnapshotId,updateLegacySquad:!squadSnapshotId || squadSnapshotId === primary};
  }

  async function loadDraft(target, signal) {
    await restoreDrafts();
    const reply = await readTarget(target,{signal});
    const durable = persistence.project(reply.data);
    return {durable,key:draftWriteKey(target),revision:reply.revision,
      drafts:persistence.project(mergeDraftDocuments(legacyDraft,reply.data))};
  }

  function setDraft(loaded) {
    drafts = loaded.drafts;
    observedDraft = loaded;
  }

  function show(message) {
    ui.status.textContent = showingRogue && (message === stagePrompt || message === waitingForBattle) ? '' : message;
  }
  function item(tag,text,parent) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = String(text);
    parent?.append(node);
    return node;
  }

  function save() {
    if (ui.follow.checked) return;
    const squadSnapshotId = catalog?.snapshotId ?? null;
    const change = {...draftTarget(key || null,key ? level.snapshotId ?? null : null,squadSnapshotId),
      plan:key ? plan : null,squad};
    const observed = observedDraft && {value:draftWriteTarget(observedDraft.durable,change),revision:observedDraft.revision};
    if (observedDraft) observedDraft.durable = applyDraftWrite(observedDraft.durable,change);
    editStamp++;
    drafts = applyDraftWrite(drafts,change);
    if (!hydrated) {
      const target = draftWriteKey(change);
      editsBeforeRestore.delete(target);
      editsBeforeRestore.set(target,change);
    }
    persistence.queue(change,{verified:hydrated,observed});
    const now = performance.now();
    saveStarted ??= now;
    view.clearTimeout(saveTimer);
    saveTimer = view.setTimeout(() => void flushPending(),Math.min(250,Math.max(0,1000 + saveStarted - now)));
  }

  function flushPending(options) {
    view.clearTimeout(saveTimer);
    saveTimer = saveStarted = undefined;
    return persistence.flush(options);
  }
  const flushOnHide = () => {persistence.checkpoint();void flushPending({keepalive:true});};
  const flushOnBlur = () => {void flushPending();};
  async function prepareClose() {
    persistence.checkpoint();
    const saved = await flushPending();
    return {saved,recoverable:persistence.checkpoint()};
  }

  function retain(id) {
    return retainedSnapshots.get(id,() => requestJson('/api/resources/retain',
      {method:'POST',signal:AbortSignal.timeout(300000),headers:{'Content-Type':'application/json'},
        body:JSON.stringify({id})},'资源快照归档失败'));
  }

  function configFor(id,record) {
    const unit = catalog?.units[id];
    if (!unit) return null;
    return squad[id] ?? configure(unit,{...record,skill:unit.skills[record?.skillIndex]?.[0]});
  }

  function marker(row, fixed = false) {
    const unit = catalog.units[row.unit];
    return {kind:'ally',id:cellKey(row),characterId:row.unit,name:row.alias || unit?.name || row.unit,
      x:row.col,y:row.row,direction:row.direction,directionName:directions[row.direction],
      planItem:row,fixed};
  }

  function chooseOperator(id,config) {
    const unit = catalog.units[id];
    if (squad[id]) {
      const next = {...squad}; delete next[id];
      const deployed = plan.placements.find(item => !item.owner && !item.card && item.unit === id);
      squad = next;
      board.cancel();
      if (deployed) plan = withdraw(plan,deployed);
      // The operator may have placements on other saved boards. They are validated when loaded.
      undo = [];redo = [];
    } else squad = {...squad,[id]:config};
    context = context ? {...context,squad} : null;
    toolbox.update(squad);
    save();
    draw();
    show(deployedMessage(unit));
  }

  function deployedMessage(unit) {
    return `${unit.name} · ${Object.values(squad).length} 人编队`;
  }

  function setConfig(id,value) {
    const unit = catalog.units[id];
    if (!squad[id]) return;
    const config = configure(unit,value);
    squad = {...squad,[id]:config};
    toolbox.update(squad);
    if (context) {
      context = {...context,squad};
      const allowed = new Set(summonIds(unit,config));
      const retired = plan.placements.filter(item => item.owner === id && !allowed.has(item.unit));
      for (const record of retired) plan = withdraw(plan,record);
      if (retired.length) {undo = [];redo = [];}
    }
    board.cancel();
    save();draw();
  }

  function syncSquadSelection() {
    const selected = board.selected ? selectionKey(board.selected) : null;
    const inspected = board.focusedPlacement ? cellKey(board.focusedPlacement) : null;
    for (const button of ui.squad.querySelectorAll('[data-selection]')) {
      const pressed = button.dataset.selection === selected || button.dataset.deployedCell === inspected;
      button.setAttribute('aria-pressed',String(pressed));
    }
  }

  function drawSquad() {
    if (!catalog) return;
    const focus = doc.activeElement;
    const prior = ui.squad.contains(focus) ? focus.dataset.selection : null;
    const scroll = ui.squad.scrollLeft;
    function card(selection, config, deployed, available, title) {
      const unit = catalog.units[selection.unit];
      if (!unit) return;
      const button = item('button',null,ui.squad);
      button.className = 'button';
      button.type = 'button';
      Object.assign(button.dataset,{unit:selection.unit,owner:selection.owner,selection:selectionKey(selection)});
      if (deployed) button.dataset.deployedCell = cellKey(deployed);
      button.title = title || unit.name;
      button.setAttribute('aria-label',title || unit.name);
      button.classList.toggle('deployed',Boolean(deployed));
      addPortrait(doc,button,unit,catalog.snapshotId);
      if (config?.skill && catalog.skills[config.skill]) {
        addSkillIcon(doc,button,catalog,catalog.skills[config.skill],unit.skills.findIndex(slot => slot[0] === config.skill) + 1);
      }
      button.disabled = !available && !deployed;
      button.draggable = available && !deployed;
      button.addEventListener('click',() => {
        if (deployed) {
          if (button.getAttribute('aria-pressed') === 'true') board.cancel();
          else find('board').shadowRoot.querySelector(`[data-cell="${cellKey(deployed)}"] .live-unit`)?.click();
        } else {
          board.select(selection);
          show(board.selected ? `选择部署位置 · ${unit.name}` : defaultStatus);
        }
      });
      button.addEventListener('dragstart',event => board.dragStart(selection,event));
      button.addEventListener('dragend',() => board.dragEnd());
    }
    ui.squad.replaceChildren();
    for (const [id,config] of Object.entries(squad)) {
      const deployed = plan.placements.find(row => !row.owner && !row.card && row.unit === id);
      card({unit:id,owner:'',card:false},config,deployed,context && !context.excluded.has(id));
      if (!deployed) continue;
      for (const unit of summonIds(catalog.units[id],config)) {
        card({unit,owner:id,card:false},null,null,catalog.units[unit]?.position !== 'NONE',
          catalog.units[unit] ? `${catalog.units[unit].name} · ${catalog.units[id].name}的召唤物` : '');
      }
    }
    for (const [unit,count] of context?.cards ?? []) {
      const used = plan.placements.filter(row => row.card && row.unit === unit).length;
      if (catalog.units[unit]) card({unit,owner:'',card:true},null,null,count > used && catalog.units[unit].position !== 'NONE',
        `${catalog.units[unit].name} · ${Math.max(0,count-used)} 张`);
    }
    if (!showingRogue && !ui.squad.childElementCount) item('small','从工具箱添加干员',ui.squad);
    syncSquadSelection();
    ui.squad.scrollLeft = scroll;
    if (prior) [...ui.squad.children].find(node => node.dataset.selection === prior)?.focus({preventScroll:true});
    if (ui.follow.checked && latestNode) {
      const count = Object.keys(squad).length;
      ui.count.textContent = count ? `${count} 人` : '';
    } else if (ui.follow.checked && !showingRecap) {
      const count = latestBattle?.squad?.length;
      ui.count.textContent = count == null ? (showingRogue ? '' : '实况编队待采集') : `实况 ${count} 人`;
    } else ui.count.textContent = Object.keys(squad).length ? `${Object.keys(squad).length} 人 · 已部署 ${plan.placements.filter(row => !row.owner && !row.card).length}` : '';
  }

  function draw() {
    if (!showingRogue) return;
    ui.undo.disabled = !undo.length;
    ui.redo.disabled = !redo.length;
    ui.clear.disabled = !plan.placements.length;
    ui.import.disabled = Boolean(latestNode && !level);
    ui.export.disabled = !level;
    ui['history-plan'].hidden = !historicalPlan();
    board.update(level ? {catalog,key,board:{...boardView, markers:[
      ...boardView.markers, ...plan.placements.map(row => marker(row)),
    ]}} : null,showingRogue);
    drawSquad();
    if (ui.log.open) {
      ui.events.replaceChildren(...plan.events.map(row => item('li',
        `${eventNames[row.kind]} · ${catalog.units[row.unit]?.name || row.unit} · ${coordinate(row)} · ${directions[row.direction]}`)));
      if (!plan.events.length) item('li','暂无操作',ui.events);
    }
    routes.refresh();
  }

  function commit(next) {
    if (next === plan) return;
    undo = [...undo,plan].slice(-MAX_HISTORY);
    redo = [];
    plan = next;
    save();draw();
  }

  function history(back) {
    const source = back ? undo : redo;
    const next = source.at(-1);
    if (!next) return;
    board.cancel();
    if (back) {redo = [...redo,plan];undo = source.slice(0,-1);}
    else {undo = [...undo,plan];redo = source.slice(0,-1);}
    plan = sanitizePlan(context,next);
    save();draw();
    show(back ? '已撤销上一步操作' : '已重做上一步操作');
  }

  function stageParams(runes) {
    ui.parameters.replaceChildren();
    if (!level) {ui.runes.replaceChildren();return;}
    for (const [name,title] of Object.entries(labels)) {
      const val = level.options[name];
      if (val === undefined) continue;
      item('dt',title,ui.parameters);
      item('dd',typeof val === 'boolean' ? (val ? '是' : '否') : val,ui.parameters);
    }
    ui.runes.replaceChildren();
    if (!runes?.length) return;
    const list = item('ul',null,ui.runes);
    for (const rule of runes) {
      const parameters = (rule.blackboard || []).map(param => `${param.key} ${param.valueStr || param.value}`).join(' · ');
      item('li',[`符文 ${rule.key}`,rule.difficultyMask,parameters].filter(Boolean).join(' · '),list);
    }
  }

  function stageGroups(groups) {
    const selected = doc.activeElement?.dataset.group;
    const available = Object.keys(level.optionalRunes || {});
    ui['groups-panel'].hidden = !available.length && !groups.length;
    ui.groups.replaceChildren();
    for (const id of available) {
      const row = item('label',null,ui.groups);
      const control = item('input',null,row);control.dataset.group = id;control.type = 'checkbox';
      control.checked = optional.has(id);
      row.append(doc.createTextNode(id));
      control.addEventListener('change',() => {
        const runes = new Set(optional);
        if (control.checked) runes.add(id);
        else runes.delete(id);
        void changeVariant(variant,runes,{});
      });
    }
    groups.forEach((choice,index) => {
      const row = item('label',catalog.units[choice.unit]?.name || choice.unit,ui.groups);
      const control = item('select',null,row);control.dataset.group = `random-${index}`;
      item('option','保留候选',control).value = '';
      for (const tile of choice.positions) item('option',coordinate(tile),control).value = cellKey(tile);
      control.value = random[index] || '';
      control.addEventListener('change',() => {
        const next = {...random};
        if (control.value) next[index] = control.value;
        else delete next[index];
        void changeVariant(variant,optional,next);
      });
    });
    if (selected) [...ui.groups.querySelectorAll('[data-group]')]
      .find(node => node.dataset.group === selected)?.focus({preventScroll:true});
  }

  function variantKey(record,next,runes = optional,groups = random) {
    const suffix = Object.keys(groups).length || runes.size ? JSON.stringify([[...runes].sort(),groups]) : '';
    return record.stage.path + ':' + next + suffix;
  }

  async function changeVariant(next,runes,groups) {
    if (ui.follow.checked) {optional = runes;random = groups;installVariant(next);return;}
    variantRequest?.abort();
    const controller = new AbortController(), record = level;
    variantRequest = controller;
    try {
      const loaded = await loadDraft(draftTarget(variantKey(record,next,runes,groups),record.snapshotId,catalog.snapshotId),
        controller.signal);
      if (controller.signal.aborted || level !== record || !active || disposed || ui.follow.checked) return;
      optional = runes;random = groups;
      setDraft(loaded);
      squad = restoredSquad();
      toolbox.update(squad);
      installVariant(next);
    } catch (error) {
      if (controller.signal.aborted || level !== record || disposed) return;
      ui.variant.value = variant;
      const setup = fixedSetup(level,variant,applicableRules(level,variant,optional),random,boardView.tiles);
      stageGroups(setup.random);
      show(failureText(error,'布置恢复失败'));
      feedback?.fail('布置恢复失败','ui.action_failed',error,feedback.scope?.());
    } finally {if (variantRequest === controller) variantRequest = null;}
  }

  function installVariant(next) {
    board.cancel();
    variant = next;
    const activeRules = applicableRules(level,variant,optional);
    const grid = boardFromLevel(level);
    const setup = fixedSetup(level,variant,activeRules,random,grid.tiles);
    key = variantKey(level,variant);
    boardView = {...grid,snapshotId:level.snapshotId,markers:setup.fixed.map(row => marker(row,true))};
    context = {catalog,squad,tiles:new Map(boardView.tiles.map(tile => [cellKey(tile),tile])),
      cards:setup.cards, fixed:new Set(setup.fixed.map(cellKey)),excluded:new Set(level.exclude)};
    const archived = level.snapshotId ? drafts.versionedPlans[level.snapshotId + '/' + key] : undefined;
    const legacy = drafts.planSnapshots[key] && drafts.planSnapshots[key] !== level.snapshotId ? null : drafts.plans[key];
    plan = sanitizePlan(context,ui.follow.checked ? null : archived ?? legacy);
    undo = [];redo = [];
    stageParams(activeRules);
    stageGroups(setup.random);
    draw();
    routes.update({...level,enemyNames:catalog.enemyNames},boardView);
  }

  function selectLevel(record) {
    level = record;
    const variants = variantList(level);
    ui['variant-label'].hidden = Boolean(latestNode) || variants.length < 2;
    ui.variant.replaceChildren(...variants.map(id => {
      const option = item('option',variantText[id]);option.value=id;return option;
    }));
  }

  function previewImport(record,operators,value,targetDrafts = drafts) {
    if (!variantList(record).includes(value.variant)) throw Error('资源快照没有此关卡变体');
    const prefix = record.stage.path + ':' + value.variant;
    const configuration = value.configuration ?? prefix;
    if (typeof configuration !== 'string' || !configuration.startsWith(prefix)) {
      throw Error('预设的关卡配置无效');
    }
    const suffix = configuration.slice(prefix.length);
    const [savedOptional,savedRandom] = suffix ? JSON.parse(suffix) : [[],{}];
    const runeIds = value.rules?.optional ?? savedOptional;
    const randomCells = value.rules?.random ?? savedRandom;
    if (!Array.isArray(runeIds) || runeIds.some(id => typeof id !== 'string' || !Object.hasOwn(record.optionalRunes,id))
        || !randomCells || typeof randomCells !== 'object' || Array.isArray(randomCells)) {
      throw Error('预设含无法识别的可选符文或随机组');
    }
    const nextOptional = new Set(runeIds);
    const grid = boardFromLevel(record);
    const setup = fixedSetup(record,value.variant,applicableRules(record,value.variant,nextOptional),randomCells,grid.tiles);
    for (const [index,cell] of Object.entries(randomCells)) {
      if (!/^(0|[1-9][0-9]*)$/.test(index) || !setup.random[index]?.positions.some(tile => cellKey(tile) === cell)) {
        throw Error('预设含无效的随机装置位置');
      }
    }
    const joined = nextOptional.size || Object.keys(randomCells).length
      ? JSON.stringify([[...nextOptional].sort(),randomCells]) : '';
    if (prefix + joined !== configuration) throw Error('预设配置与符文选择不一致');
    const existing = (record.snapshotId && targetDrafts.squadsBySnapshot[record.snapshotId]) ??
      (record.snapshotId === level?.snapshotId ? squad : undefined);
    const merged = {...sanitizeSquad(operators,existing),...sanitizeSquad(operators,value.squad)};
    const context = {catalog:operators,squad:merged,tiles:new Map(grid.tiles.map(tile => [cellKey(tile),tile])),
      cards:setup.cards,fixed:new Set(setup.fixed.map(cellKey)),excluded:new Set(record.exclude)};
    const restored = sanitizePlan(context,value.plan);
    if (restored.placements.length !== value.plan.placements.length) throw Error('预设含无法部署的单位或位置');
    return {nextOptional,randomCells,merged,restored};
  }

  const title = row => [row.code,row.name,`[${row.id}]`].filter(Boolean).join(' ');

  function loadDirectory(id = null, eventScope = feedback?.scope?.()) {
    return resourceMetadata.use(metadataKey('deployment-directory',id),{peak:jsonPeak(DIRECTORY_LIMIT),
      load:() => requestJson(withSnapshot(url + '/stages',id),{eventScope,bodyLimit:DIRECTORY_LIMIT},'离线部署关卡目录不可用')},value => value);
  }

  function loadBase(id = null, eventScope = feedback?.scope?.()) {
    return Promise.all([loadOperatorCatalog(id),loadDirectory(id,eventScope)]);
  }

  function setDirectory(stages) {
    if (directory === stages) return;
    directory = stages;
    const rows = (stages ?? []).map(row => ({
      row,label:title(row),shortPath:row.path.split('/').slice(-2).join('/'),
    }));
    const labels = new Map(), shortLabels = new Map();
    for (const {label,shortPath} of rows) {
      const shortLabel = `${label}（${shortPath}）`;
      labels.set(label,(labels.get(label) ?? 0) + 1);
      shortLabels.set(shortLabel,(shortLabels.get(shortLabel) ?? 0) + 1);
    }
    stagePicker.setOptions(rows.map(({row,label,shortPath}) => {
      const shortLabel = `${label}（${shortPath}）`;
      const display = labels.get(label) === 1 ? label :
        shortLabels.get(shortLabel) === 1 ? shortLabel : `${label}（${row.path}）`;
      return {value:row.path,label:display,name:row.name,originalLabel:label,
        identifiers:[row.code,row.id,...row.aliases]};
    }));
  }

  function setBase(operators,listing,id,loadedId = id) {
    setDirectory(listing.stages);
    if (catalog?.snapshotId === id && toolbox) return;
    catalogLease?.release();
    catalogLease = null;
    catalog = {...operators,snapshotId:id};
    const installed = catalog;
    // Only the displayed catalog and the parked manual draft can keep leases.
    void acquireOperatorCatalog(loadedId).then(handle => {
      if (!disposed && manualDraft?.catalog === installed) manualDraft.catalogLease = handle;
      else if (!disposed && catalog === installed) catalogLease = handle;
      else handle.release();
    }).catch(error => reportDiagnostic('ui.asset_unavailable',error));
    squad = ui.follow.checked ? {} : restoredSquad();
    if (toolbox) toolbox.setCatalog(catalog,squad);
    else {
      toolbox = createToolbox(panel,catalog,{onAdd:chooseOperator,onConfigure:setConfig});
      toolbox.update(squad);
    }
  }

  function restoredSquad() {
    const id = catalog.snapshotId;
    return sanitizeSquad(catalog,(id ? drafts.squadsBySnapshot[id] : undefined) ??
      (!id || id === primarySnapshot ? drafts.squad : {}));
  }

  function setCurrentBase(operators,listing) {
    primarySnapshot = operators.snapshotId ?? listing.snapshotId ?? null;
    setBase(operators,listing,primarySnapshot,null);
  }

  async function selectStage(path, snapshot = level?.snapshotId ?? null) {
    const scope = feedback?.scope?.();
    importRevision++;
    variantRequest?.abort();
    loading?.abort();
    const controller = new AbortController();
    loading = controller;
    show('正在载入离线部署关卡…');
    try {
      const [[operators,listing]] = await Promise.all([loadBase(snapshot,scope),restoreDrafts()]);
      controller.signal.throwIfAborted();
      const record = await requestJson(withSnapshot(`${url}/stage?id=${encodeURIComponent(path)}`,snapshot),
        {eventScope:scope,signal:AbortSignal.any([controller.signal,AbortSignal.timeout(15000)])},'找不到此关卡的部署配置');
      controller.signal.throwIfAborted();
      if (record.stage.path !== level?.stage.path || record.snapshotId !== level?.snapshotId) {
        const id = record.snapshotId ?? null;
        const [loaded,index] = await Promise.all([
          loadDraft(draftTarget(variantKey(record,'normal',new Set(),{}),id,id,snapshot ? primarySnapshot : id),controller.signal),
          requestDraft('history-index',{levelPath:record.stage.path,snapshotId:id},{signal:controller.signal}),
        ]);
        controller.signal.throwIfAborted();
        if (level) board.cancel();
        if (!snapshot) primarySnapshot = id;
        setDraft(loaded);
        archivedPlan = index.data?.[0] ?? null;
        setBase(operators,listing,id,snapshot);
        squad = restoredSquad();
        toolbox.update(squad);
        selectLevel(record);
        optional = new Set();random = {};
        installVariant('normal');
      }
      const stageTitle = title(record.stage);
      stagePicker.setSelection(record.stage.path,stageTitle);
      defaultStatus = stageTitle + ' · 离线部署预设' + (record.snapshotId ? ' · ' + record.snapshotId.slice(0,12) : '');
      show(defaultStatus);
      feedback?.recovered('部署关卡载入失败',scope);
      return true;
    } catch (error) {
      if (!controller.signal.aborted) {
        const queryText = ui.stage.value;
        stagePicker.setSelection(level?.stage.path ?? '',level ? title(level.stage) : '');
        ui.stage.value = queryText;
        const loaded = level ? `，保留 ${level.stage.name} 的布置` : '';
        show(failureText(error,'无法载入离线关卡') + loaded);
        feedback?.fail('部署关卡载入失败','ui.asset_unavailable',error,scope);
      }
      return false;
    } finally {
      if (loading === controller) loading = null;
    }
  }

  function manual(path, label) {
    if (ui.follow.checked) {
      ui.follow.checked = false;
      changeFollow();
    }
    ui.stage.value = label;
    void selectStage(path);
  }

  function updateBattleSquad() {
    if (!catalog || !latestBattle || followedKey !== latestBattle.key) return;
    const members = battleSquad(catalog,latestBattle.squad);
    const squadKey = JSON.stringify([latestBattle.squad?.length,members]);
    if (squadStamp === squadKey) return;
    squadStamp = squadKey;
    squad = members;
    if (context) {
      context = {...context,squad};
      plan = sanitizePlan(context,plan);
    }
    toolbox.update(squad);
    draw();
  }

  function updateNodeSquad() {
    if (!catalog || !Array.isArray(latestNode?.formation)) return;
    const members = battleSquad(catalog,latestNode.formation);
    const stamp = JSON.stringify(members);
    if (squadStamp === stamp) return;
    squadStamp = stamp;
    squad = members;
    if (context) {
      context = {...context,squad};
      plan = sanitizePlan(context,plan);
    }
    board.cancel();
    toolbox.update(squad);
    return true;
  }

  function resetFollowLevel() {
    importRevision++;
    loading?.abort();
    installedKey = undefined;
    squadStamp = undefined;
    level = boardView = context = null;
    key = '';
    squad = {}; plan = emptyPlan(); undo = []; redo = [];
    optional = new Set(); random = {};
    stagePicker.setSelection('');
    ui['groups-panel'].hidden = ui['variant-label'].hidden = true;
    stageParams();
    board.cancel();
    toolbox?.update(squad);
    routes.update(null,null);
    draw();
  }

  async function loadFollowLevel(battle) {
    const scope = feedback?.scope?.();
    const controller = new AbortController();
    loading = controller;
    const {signal} = controller;
    try {
      const [operators,listing] = await loadBase(null, scope);
      signal.throwIfAborted();
      setCurrentBase(operators,listing);
      updateBattleSquad();
      const row = matchDeploymentBattle(listing.stages,battle);
      let record;
      if (row) {
        record = await requestJson(withSnapshot(`${url}/stage?id=${encodeURIComponent(row.path)}`,listing.snapshotId),
          {signal,eventScope:scope},'找不到此关卡的部署配置');
      } else {
        stageIndex ??= requestJson('/api/stage-simulator/stages',{eventScope:scope},'播放配置目录不可用')
          .catch(error => {stageIndex = null;throw error;});
        let config;
        try {
          const index = await stageIndex;
          signal.throwIfAborted();
          const match = matchStage(index.stages,battle);
          if (match) ({config} = await requestJson('/api/stage-simulator/stage?id=' + encodeURIComponent(selector(match)),
            {signal,eventScope:scope},'播放配置不可用'));
        } catch (error) {
          signal.throwIfAborted();
          void reportDiagnostic('ui.asset_unavailable',error,scope);
        }
        signal.throwIfAborted();
        record = levelFromBattle(latestBattle,config);
        fallbackGrid = true;
        awaitingGrid = !latestBattle.board?.available;
        pendingConfig = awaitingGrid ? config : null;
      }
      signal.throwIfAborted();
      if (!record) {show(showingRogue ? '' : '已识别关卡 · 等待实况地图');return;}
      selectLevel(record);
      installedKey = battle.key;
      ui.variant.value = 'normal';
      installVariant('normal');
      stagePicker.setSelection(record.stage.path,title(record.stage));
      defaultStatus = showingRogue ? '' : record.stage.name +
        (awaitingGrid ? ' · 播放配置地块' : fallbackGrid ? ' · 实况地块' : ' · 已跟随关卡');
      show(defaultStatus);
      updateBattleSquad();
    } catch (error) {
      if (!signal.aborted) {
        void reportDiagnostic('ui.asset_unavailable',error,scope);
        show(failureText(error,'跟随关卡失败'));
      }
    } finally {if (loading === controller) loading = null;}
  }

  function syncFollow(battle) {
    latestNode = null;
    latestBattle = battle;
    if (battle?.key === installedKey && battle) {
      if (awaitingGrid && battle.board?.available) {
        const merged = levelFromBattle(battle,pendingConfig);
        const draft = plan;
        const history = [undo,redo];
        awaitingGrid = false;
        pendingConfig = null;
        selectLevel(merged);
        installVariant('normal');
        plan = sanitizePlan(context,draft);
        [undo,redo] = history;
        defaultStatus = showingRogue ? '' : merged.stage.name + ' · 实况地块';
        show(defaultStatus);
        draw();
      }
      updateBattleSquad();return;
    }
    if (followedKey === (battle?.key ?? null) && (loading || !fallbackGrid || !battle?.board)) {
      if (battle) updateBattleSquad();
      return;
    }
    followedKey = battle?.key ?? null;
    fallbackGrid = awaitingGrid = false;
    pendingConfig = null;
    resetFollowLevel();
    if (!battle) {show(waitingForBattle);return;}
    show(showingRogue ? '' : `${battle.stageName || battle.levelId} · 正在载入部署关卡…`);
    void loadFollowLevel(battle);
  }

  async function requestNodeLevel(target, listing, snapshot, options) {
    const row = matchDeploymentNode(listing.stages,target);
    if (row) {
      const record = await requestJson(withSnapshot(`${url}/stage?id=${encodeURIComponent(row.path)}`,snapshot),
        options,'找不到此关卡的部署配置');
      return levelFromNode(target,record,snapshot);
    }
    const index = await requestJson(withSnapshot('/api/stage-simulator/stages',snapshot),options,'播放配置目录不可用');
    options.signal.throwIfAborted();
    if ((index.snapshotId ?? null) !== snapshot) return null;
    const selected = matchRoguelikeStage(index.stages,target);
    if (!selected) return null;
    const stage = await requestJson('/api/stage-simulator' + stageQuery(selector(selected),snapshot),
      options,'播放配置不可用');
    if (!supportsRoguelikeStage(stage,target,selected,snapshot)) return null;
    return levelFromSimulatorNode(target,stage);
  }

  async function loadNodeLevel(target, nodeKey) {
    const scope = feedback?.scope?.();
    const controller = new AbortController();
    loading = controller;
    const {signal} = controller;
    try {
      const listing = await loadDirectory(target.snapshotId ?? null,scope);
      signal.throwIfAborted();
      const snapshot = listing.snapshotId ?? null;
      if (target.snapshotId && target.snapshotId !== snapshot) return;
      const options = {signal:AbortSignal.any([signal,AbortSignal.timeout(15000)]),eventScope:scope};
      const [operators,record] = await Promise.all([loadOperatorCatalog(snapshot),
        requestNodeLevel(target,listing,snapshot,options).catch(error => {
          signal.throwIfAborted();
          void reportDiagnostic('ui.asset_unavailable',error,scope);
          return null;
        })]);
      signal.throwIfAborted();
      if (operators.snapshotId != null && operators.snapshotId !== snapshot) return;
      setBase(operators,listing,snapshot);
      const stageName = latestNode.stageName || record?.stage.name;
      const label = title({code:record?.stage.code,name:stageName,id:target.stageId});
      stagePicker.setSelection(levelPath(target.levelId),label);
      updateNodeSquad();
      if (!record) {draw();return;}
      selectLevel(record);
      installedKey = nodeKey;
      const placementVariant = nodePlacementVariant(record,target.variant);
      ui.variant.value = placementVariant;
      installVariant(placementVariant);
    } catch (error) {
      if (!signal.aborted) void reportDiagnostic('ui.asset_unavailable',error,scope);
    } finally {if (loading === controller) loading = null;}
  }

  function syncNodeFollow(target) {
    const previousFormation = latestNode?.formation;
    latestNode = target;
    latestBattle = null;
    const nodeKey = 'node:' + JSON.stringify([target.key,target.snapshotId]);
    if (followedKey === nodeKey) {
      if (!loading && previousFormation !== target.formation && updateNodeSquad()) draw();
      return;
    }
    followedKey = nodeKey;
    fallbackGrid = awaitingGrid = false;
    pendingConfig = null;
    resetFollowLevel();
    stagePicker.setSelection(levelPath(target.levelId),title({name:target.stageName,id:target.stageId}));
    defaultStatus = '';
    show(defaultStatus);
    void loadNodeLevel(target,nodeKey);
  }

  function rememberManualDraft() {
    manualDraft = {level,key,variant,boardView,context,defaultStatus,catalog,catalogLease,directory,squad,plan,undo,redo,
      optional,random,input:ui.stage.value};
    catalogLease = null;
  }

  function changeFollow() {
    variantRequest?.abort();
    saveFollow();
    stagePicker.close();
    followedKey = undefined;
    if (ui.follow.checked) {
      rememberManualDraft();
    } else if (manualDraft) {
      latestBattle = null;
      latestNode = null;
      resetFollowLevel();
      const draft = manualDraft;
      manualDraft = null;
      ({level,key,variant,boardView,context,defaultStatus,squad,plan,undo,redo,optional,random} = draft);
      if (draft.catalog) {
        catalogLease?.release();
        catalogLease = draft.catalogLease;
        catalog = draft.catalog;
        setDirectory(draft.directory);
        toolbox.setCatalog(catalog,squad);
      } else if (catalog) {
        squad = sanitizeSquad(catalog,drafts.squadsBySnapshot[catalog.snapshotId] ?? drafts.squad);
        toolbox.update(squad);
      }
      if (level) {
        selectLevel(level);
        ui.variant.value = variant;
        const rules = applicableRules(level,variant,optional);
        stageParams(rules);
        stageGroups(fixedSetup(level,variant,rules,random,boardView.tiles).random);
        routes.update({...level,enemyNames:catalog.enemyNames},boardView);
      }
      stagePicker.setSelection(level?.stage.path ?? '',level ? title(level.stage) : '');
      ui.stage.value = draft.input;
      show(defaultStatus);
      if (!level && !catalog) active = false;
      draw();
    }
    onFollow?.();
  }

  async function importPlan(file) {
    const scope = feedback?.scope?.();
    if (!file || (latestNode && !level)) return;
    const revision = ++importRevision;
    variantRequest?.abort();
    loading?.abort();
    const target = key;
    const startingLevel = level;
    try {
      if (file.size > MAX_IMPORT_BYTES) throw Error('预设文件超过大小限制');
      const [text] = await Promise.all([file.text(),restoreDrafts()]);
      const value = JSON.parse(text);
      if (target !== key || startingLevel !== level || revision !== importRevision) return;
      if (value?.version !== 1 || typeof value.level !== 'string' || value.level.length > 240 ||
          (value.snapshotId != null && (typeof value.snapshotId !== 'string' || !snapshotPattern.test(value.snapshotId))) ||
          !Object.hasOwn(variantText,value.variant) || !Array.isArray(value.plan?.placements) ||
          !value.squad || typeof value.squad !== 'object') {
        throw Error('请选择与当前关卡和配置一致的预设文件');
      }
      let record = level, operators = catalog, listing = {stages:directory};
      if (latestNode && (value.level !== level?.stage.path || value.variant !== variant ||
          (value.snapshotId != null && value.snapshotId !== level.snapshotId))) {
        throw Error('请选择与当前节点关卡及资源版本一致的预设文件');
      }
      if (value.snapshotId && (value.snapshotId !== level?.snapshotId || value.level !== level?.stage.path)) {
        [[operators,listing],record] = await Promise.all([loadBase(value.snapshotId, scope),
          requestJson(withSnapshot(`${url}/stage?id=${encodeURIComponent(value.level)}`,value.snapshotId),
            {eventScope:scope},'找不到该快照中的离线关卡')]);
      }
      if (target !== key || startingLevel !== level || revision !== importRevision) return;
      if (!record || value.level !== record.stage.path || (value.snapshotId && value.snapshotId !== record.snapshotId)) {
        throw Error('请选择与当前关卡和配置一致的预设文件');
      }
      let loaded,index;
      if (!ui.follow.checked) {
        const id = record.snapshotId ?? null;
        const targetKey = value.configuration ?? variantKey(record,value.variant,new Set(),{});
        [loaded,index] = await Promise.all([
          loadDraft(draftTarget(targetKey,id,id)),
          requestDraft('history-index',{levelPath:record.stage.path,snapshotId:id}),
        ]);
        if (target !== key || startingLevel !== level || revision !== importRevision || ui.follow.checked) return;
      }
      const {nextOptional,randomCells,merged,restored} = previewImport(record,operators,value,loaded?.drafts);
      if (loaded) {
        setDraft(loaded);
        archivedPlan = index.data?.[0] ?? null;
      }
      board.cancel();
      if (record !== level) {
        setBase(operators,listing,record.snapshotId ?? null);
        selectLevel(record);
        stagePicker.setSelection(record.stage.path,title(record.stage));
        defaultStatus = ui.stage.value + ' · 离线部署预设 · ' + record.snapshotId.slice(0,12);
      }
      optional = nextOptional;random = randomCells;squad = merged;
      ui.variant.value = value.variant;
      installVariant(value.variant);
      toolbox.update(squad);
      commit(restored);
      show('已导入布置');
      feedback?.recovered('布置导入失败',scope);
    } catch (error) {
      if (revision !== importRevision) return;
      feedback?.fail('布置导入失败','ui.action_failed',error,scope);
      show(failureText(error,'无法导入预设'));
    }
  }

  function historicalPlan() {
    if (!level || ui.follow.checked || latestNode) return null;
    if (archivedPlan) return archivedPlan;
    // Unmigrated browser data remains available until its durable copy is verified.
    const prefix = level.stage.path + ':';
    for (const history of Object.keys(legacyDraft?.versionedPlans ?? {}).reverse()) {
      const id = history.slice(0,64), configuration = history.slice(65);
      if (id === level.snapshotId || !snapshotPattern.test(id) || !configuration.startsWith(prefix)) continue;
      const savedVariant = configuration.slice(prefix.length).split('[',1)[0];
      return {version:1,level:level.stage.path,variant:savedVariant,configuration,snapshotId:id,
        squad:legacyDraft.squadsBySnapshot?.[id] ?? {},plan:legacyDraft.versionedPlans[history]};
    }
    return null;
  }

  async function exportPlan() {
    const scope = feedback?.scope?.();
    if (!level) return;
    const stage = level.stage;
    const data = {version:1,level:stage.path,variant,configuration:key,snapshotId:level.snapshotId ?? null,squad,plan,
      rules:{optional:[...optional].sort(),random}};
    try {
      if (data.snapshotId) {
        show('正在归档预设所用的资源快照');
        await retain(data.snapshotId);
      }
      const blob = new Blob([JSON.stringify(data,null,2)],{type:'application/json'});
      const href = URL.createObjectURL(blob);
      try {
        const link = item('a');link.href = href;link.download = `微风的工具包-部署预设-${stage.id}.json`;
        link.click();
      } finally {view.setTimeout(() => URL.revokeObjectURL(href),1000);}
      show('已导出布置');
      feedback?.recovered('布置导出失败',scope);
    } catch (error) {
      feedback?.fail('布置导出失败','ui.export_failed',error,scope);
      show(failureText(error,'无法导出布置'));
    }
  }

  ui.open.addEventListener('click',stagePicker.submit);
  view.addEventListener('pagehide',flushOnHide);
  view.addEventListener('blur',flushOnBlur);
  if (ui.follow.checked) rememberManualDraft();
  ui.follow.addEventListener('change',changeFollow);
  ui.variant.addEventListener('change',() => void changeVariant(ui.variant.value,new Set(),{}));
  ui.undo.addEventListener('click',() => history(true));
  ui.redo.addEventListener('click',() => history(false));
  ui.clear.addEventListener('click',() => {
    board.cancel();
    commit([...plan.placements].reverse().reduce(withdraw,plan));
    show('已清空布置，可撤销');
  });
  ui.log.addEventListener('toggle',() => {if (ui.log.open) draw();});
  ui.import.addEventListener('click',() => ui.file.click());
  ui.file.addEventListener('change',() => {const file = ui.file.files[0];ui.file.value = '';importPlan(file);});
  ui.export.addEventListener('click',exportPlan);
  ui['history-plan'].addEventListener('click',async () => {
    const reference = historicalPlan(), record = level;
    if (!reference) return;
    try {
      let savedPlan = reference;
      if (!reference.plan) {
        const {key:configuration,snapshotId} = reference;
        const {drafts:document} = await loadDraft(draftTarget(configuration,snapshotId,snapshotId));
        if (level !== record || ui.follow.checked || disposed) return;
        const plan = document.versionedPlans[snapshotId + '/' + configuration];
        if (!plan) throw Error('历史布置已不可用');
        savedPlan = {version:1,level:record.stage.path,variant:configuration.slice(record.stage.path.length + 1).split('[',1)[0],
          configuration,snapshotId,squad:document.squadsBySnapshot[snapshotId] ?? {},plan};
      }
      void importPlan(new Blob([JSON.stringify(savedPlan)]));
    } catch (error) {show(failureText(error,'历史布置读取失败'));}
  });
  ui['toolbox-toggle'].addEventListener('click',() => {
    ui.toolbox.hidden = !ui.toolbox.hidden;
    ui['toolbox-toggle'].setAttribute('aria-expanded',String(!ui.toolbox.hidden));
  });
  panel.addEventListener('keydown',event => {
    if (!(event.ctrlKey || event.metaKey) || !context || event.target.closest('input,select,textarea')) return;
    if (event.key.toLowerCase() === 'z' || event.key.toLowerCase() === 'y') {
      event.preventDefault();history(event.key.toLowerCase() === 'z' && !event.shiftKey);
    }
  });
  board.setActive(false);
  return {get following() {return ui.follow.checked;}, update({visible,expanded,battle,nodeTarget,reviewing = false,retain = false}) {
    const showPanel = visible && expanded;
    const entering = showPanel && !active;
    board.setActive(showPanel);
    panel.hidden = !visible;
    if (showingRogue !== visible) {
      showingRogue = visible;
      if (!level) {
        board.update(null,showingRogue);
        if (!ui.stage.value && !loading) show(ui.follow.checked ? waitingForBattle : stagePrompt);
      }
      if (visible) draw();
    }
    const recapChanged = showingRecap !== reviewing;
    showingRecap = reviewing;
    if (showPanel && !active && !directory) loadDirectory()
      .then(listing => {if (active && !directory) setDirectory(listing.stages);})
      .catch(error => {void reportDiagnostic('ui.asset_unavailable',error);});
    if (ui.follow.checked && showPanel) {
      if (nodeTarget && !battle && !reviewing) syncNodeFollow(nodeTarget);
      else if (!battle && retain && level) {
        if (loading) {
          loading.abort();
          followedKey = undefined;
        }
        latestBattle = null;
        latestNode = null;
      }
      else syncFollow(battle);
    }
    if (ui.follow.checked && showPanel && recapChanged) drawSquad();
    if (!ui.follow.checked && showPanel && !active && !level) loadBase().then(async ([operators,listing]) => {
      const id = operators.snapshotId ?? listing.snapshotId ?? null;
      const loaded = await loadDraft(draftTarget(null,null,id,id));
      if (active && !disposed && !level && !ui.follow.checked) {setDraft(loaded);setCurrentBase(operators,listing);draw();}
    })
      .catch(error => {
        if (ui.follow.checked || !active) return;
        void reportDiagnostic('ui.asset_unavailable',error);
        show(failureText(error,'离线干员资料不可用'));
      });
    if (!showPanel && active) {
      stagePicker.close();
      if (loading) followedKey = undefined;
      loading?.abort();variantRequest?.abort();board.cancel();
    }
    active = showPanel;
    if (entering && level) draw();
  },suspend() {
    void flushPending();
    stagePicker.close();
    if (loading) followedKey = undefined;
    loading?.abort();
    importRevision++;
    variantRequest?.abort();
    board.cancel();
    board.setActive(false);
    active = false;
  },destroy() {
    disposed = true;
    catalogLease?.release();
    manualDraft?.catalogLease?.release();
    view.removeEventListener('pagehide',flushOnHide);
    view.removeEventListener('blur',flushOnBlur);
    flushOnHide();
    loading?.abort();variantRequest?.abort();board.destroy();routes.destroy();stagePicker.destroy();
  },prepareClose};
}
