import {buildEnemyPreview, retainEnemyObservations} from './model.mjs';
import {loadEnemyPortraits} from '../resources/enemyPortraits.mjs';
import {removeUnavailableImage} from '../resources/catalog.mjs';
import {reportDiagnostic} from '../api/diagnostics.mjs';
import {createPreviewCalculation} from './calculation.mjs';
import {createTableRenderer} from '../components/tableRenderer.mjs';
import {setTableEmptyState} from '../components/emptyState.mjs';
import {createPreviewDetails, detailIcon, enemyPreviewAttributes, formatPreviewStat as format,
  previewPortrait, tomimiStats} from './details.mjs';

const modeText = {base:'出怪预设', preview:'本局推演', actual:'出场实测'};
const conditionText = {confirmed:'已排入调度', scheduled:'关卡配置', conditional:'分支待确定'};
const typeText = {NORMAL:'普通',ELITE:'精英',BOSS:'领袖'};
const routeName = id => id?.replace(/^normal:/, '路线 ').replace(/^extra:/, '额外路线 ') || '—';
const ruleName = ({id, name}) => ({enemy_max_hp_down:'敌人最大生命降低',enemy_atk_down:'敌人攻击降低'})[name] || name || id;
const statName = {hp:'最大生命',atk:'攻击',def:'防御',res:'法术抗性',ms:'移动速度',
  attackSpeed:'攻击速度',baseAttackTime:'基础攻击间隔'};
const previewFields = new Set(['hp','atk','def']);
const statWidths = {hp:104,aspd:96,range:96,lifepoint:96};
const tableColumns = rogue => [
  {key:'name',label:'敌人',width:170},
  ...(rogue ? [{key:'type',label:'地位',width:76}] : []),
  ...enemyPreviewAttributes.filter(([key]) => rogue || previewFields.has(key))
    .map(([key,label]) => ({key,label,width:statWidths[key] || 76})),
  {key:'intel',label:'情报',width:68},
];

function setupPanelExpansion(layout) {
  const doc = layout.ownerDocument;
  const template = doc.getElementById('map-panel-expand-template');
  const reduced = doc.defaultView.matchMedia('(prefers-reduced-motion: reduce)');
  const caption = doc.querySelector('.workbench-caption');
  const rootStyle = doc.documentElement.style;
  let expanded = null, requested = null, transition = null, fade = null, capturePanes = [];
  const controls = [...layout.querySelectorAll(':scope > [data-map-panel]')].map(pane => {
    const button = template.content.firstElementChild.cloneNode(true);
    const title = pane.getAttribute('aria-label');
    button.setAttribute('aria-controls',pane.id);
    button.setAttribute('aria-label','展开' + title);
    pane.querySelector('[data-panel-toolbar]').append(button);
    return {pane,button,caption:button.querySelector('span'),title};
  });

  function inViewport(candidates) {
    if (!candidates.length) return candidates;
    const viewport = layout.ownerDocument;
    const {clientWidth,clientHeight} = viewport.documentElement;
    const captionBottom = viewport === doc ? Math.max(0,caption?.getBoundingClientRect().bottom ?? 0) : 0;
    return candidates.filter(pane => {
      const {left,top,right,bottom,width,height} = pane.getBoundingClientRect();
      return width > 0 && height > 0 && right > 0 && left < clientWidth && bottom > captionBottom && top < clientHeight;
    });
  }

  function apply(next, trigger) {
    if (next) {
      layout.style.setProperty('--expanded-panel-height',layout.offsetHeight + 'px');
      layout.dataset.expandedPanel = next.pane.dataset.mapPanel;
    } else {
      delete layout.dataset.expandedPanel;
      layout.style.removeProperty('--expanded-panel-height');
    }
    expanded = next;
    for (const control of controls) {
      const {pane,button,caption,title} = control;
      const active = control === next;
      const label = active ? '收起' : '展开';
      const suppressed = Boolean(next && !active);
      pane.toggleAttribute('data-panel-suppressed',suppressed);
      pane.toggleAttribute('inert',suppressed || pane.hasAttribute('data-panel-reveal-pending'));
      button.setAttribute('aria-expanded',String(active));
      button.setAttribute('aria-label',label + title);
      caption.textContent = label;
    }
    trigger?.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'});
  }

  function clearCapture() {
    delete layout.dataset.panelTransition;
    for (const pane of capturePanes) pane.removeAttribute('data-panel-capture');
    capturePanes = [];
    rootStyle.removeProperty('--enemy-preview-motion-from');
    rootStyle.removeProperty('--enemy-preview-motion-to');
  }

  function revealPane(pane) {
    pane.removeAttribute('data-panel-reveal-pending');
    pane.toggleAttribute('inert',pane.hasAttribute('data-panel-suppressed'));
  }

  function stopMotion() {
    const previous = transition;
    transition = null;
    if (!previous) return;
    previous.motion.skipTransition();
    for (const animation of previous.fades) animation.cancel();
    for (const {pane} of controls) {
      if (pane.hasAttribute('data-panel-reveal-pending')) revealPane(pane);
    }
    clearCapture();
    delete layout.dataset.panelRestoring;
  }

  function show(next, trigger, animate = false) {
    requested = next;
    stopMotion();
    fade?.cancel();
    const moving = next ?? expanded;
    if (!animate || next === expanded || reduced.matches || !doc.startViewTransition || layout.ownerDocument !== doc) {
      apply(next,trigger);
      if (animate && moving) {
        fade = layout.animate([{opacity:.8},{opacity:1}],{
          duration:120,easing:'cubic-bezier(0.23, 1, 0.32, 1)',
        });
      }
      return;
    }

    const {pane} = moving;
    const from = pane.getBoundingClientRect();
    // Keep the three live panels out of the moving snapshot when the grid returns.
    const peers = next ? [] : controls.filter(control => control !== moving && !control.pane.hidden);
    if (peers.length) {
      layout.dataset.panelRestoring = '';
      for (const peer of peers) peer.pane.setAttribute('data-panel-reveal-pending','');
    }
    const departing = next ? controls
      .filter(control => control !== moving && !control.pane.hidden && !control.pane.hasAttribute('data-panel-suppressed'))
      .map(control => control.pane) : [];
    capturePanes = [pane,...inViewport(departing)];
    for (const capturedPane of capturePanes) capturedPane.setAttribute('data-panel-capture','');
    layout.dataset.panelTransition = pane.dataset.mapPanel;
    const motion = doc.startViewTransition({
      types:['enemy-preview-panels'],
      update:() => {
        if (transition !== active) return;
        apply(next,trigger);
        const to = pane.getBoundingClientRect();
        if (!to.width || !to.height) return;
        // Keep the destination snapshot fixed and map it to the original bounds on the compositor.
        rootStyle.setProperty('--enemy-preview-motion-from',
          `translate(${from.x}px, ${from.y}px) scale(${from.width / to.width}, ${from.height / to.height})`);
        rootStyle.setProperty('--enemy-preview-motion-to', `translate(${to.x}px, ${to.y}px) scale(1)`);
      },
    });
    const active = {motion,fades:[]};
    transition = active;
    const captured = () => {
      if (transition !== active) return;
      clearCapture();
      if (!peers.length) {
        stopMotion();
        return;
      }
      const returning = peers.map(({pane}) => pane);
      const visible = inViewport(returning);
      active.fades = visible.map(item => item.animate([{opacity:0},{opacity:1}],{duration:100,easing:'ease-out'}));
      for (const item of returning) revealPane(item);
      void Promise.allSettled(active.fades.map(animation => animation.finished)).then(() => {
        if (transition === active) stopMotion();
      });
    };
    motion.finished.then(captured,captured);
  }

  const visibility = new MutationObserver(() => {
    if (requested?.pane.hidden || expanded?.pane.hidden) show(null);
  });
  layout.closest('details.index-note')?.addEventListener('breeze-note-document-changed', () => {
    stopMotion();
    fade?.cancel();
    if (requested || expanded) apply(requested);
  });
  for (const control of controls) {
    const {pane,button} = control;
    visibility.observe(pane,{attributes:true,attributeFilter:['hidden']});
    button.addEventListener('click',event => show(requested === control ? null : control,button,event.detail > 0));
  }
}

export function createEnemyPreviewWorkspace(doc, map, {request,openContent,openConditions,visible = () => true}) {
  const layout = doc.getElementById('enemy-preview-layout');
  setupPanelExpansion(layout);
  const panel = doc.getElementById('enemy-preview-side');
  const detail = doc.getElementById('enemy-preview-detail');
  const history = new Map();
  let selected = '', route = '', wave = '', mode = 'base', showCandidates = true, pc = false;
  let session = '', revision = 0, wasRogue = false;
  let conditionAvailable = false;
  let preview = buildEnemyPreview(), requested, controlsKey, panelKey;
  const runCalculation = createPreviewCalculation(data => {
    if (data.revision !== revision) return;
    if (preview.state === 'offline' && data.result.state === 'current') {
      selected=''; route=''; wave=''; mode=wasRogue ? 'preview' : 'base';
    }
    preview = data.result;
    render();
  });
  const showDetails = createPreviewDetails(doc,{request,openContent});
  let assetRequest = null, assetSnapshot, portraitsReady = false, retryAssetsAfter = 0, portraitLease;

  const status = make('p',panel,null,'empty-state');
  const controls = make('div',panel);
  const tableShell = make('div',panel,null,'table-shell');
  const scroll = make('div',tableShell,null,'table-scroll');
  const table = make('table',scroll,null,'data-table enemy-preview-table');
  table.id = 'enemy-preview-table';
  table.setAttribute('aria-label','敌人预告');
  table.createTHead();
  table.createTBody();
  const tableRenderer = createTableRenderer(table, {
    showFit:true,
    emptyMessage:'',
    renderHeader(header,column) {
      header.scope = 'col';
      header.dataset.statKey = column.key === 'name' ? 'enemy' : column.key;
    },
    renderContent:renderTableContent,
    renderRow(row,item) {
      row.classList.toggle('selected',item.selected);
      if (item.summary) row.dataset.condition = item.summary;
      else delete row.dataset.condition;
    },
  });

  function loadAssets(snapshotId = null) {
    if (assetSnapshot === snapshotId && (assetRequest || performance.now() < retryAssetsAfter)) return;
    assetSnapshot = snapshotId;
    portraitLease?.release();
    portraitLease = null;
    portraitsReady = false;
    const pending = loadEnemyPortraits(snapshotId).then(lease => {
      if (assetRequest !== pending) {lease.release();return;}
      portraitLease = lease;
      portraitsReady = true;
      retryAssetsAfter = 0;
      panelKey = null;
      render();
    }).catch(error => {
      if (assetRequest !== pending) return;
      assetRequest = null;
      retryAssetsAfter = performance.now() + 30000;
      void reportDiagnostic('ui.asset_unavailable',error);
    });
    assetRequest = pending;
  }

  function make(tag, parent, value, className) {
    const element = doc.createElement(tag);
    if (value != null) element.textContent = value;
    if (className) element.className = className;
    parent?.append(element);
    return element;
  }
  function button(parent,text,click,pressed) {
    const item = make('button',parent,text,'button');
    item.type = 'button';
    if (pressed !== undefined) item.setAttribute('aria-pressed', String(pressed));
    item.addEventListener('click',click);
    return item;
  }
  function dropdown(parent, title, values, value, change) {
    const label = make('label',parent,title + ' ');
    const select = make('select',label);
    for (const [key, name] of values) {
      const option = make('option',select,name);
      option.value = key;
    }
    select.value = value;
    select.addEventListener('change',() => change(select.value));
    return select;
  }
  const selectRoute = id => { route = route === id ? '' : id; selected = ''; render(); };
  const shownRows = () => (mode === 'preview' ? preview.rows : preview.actualRows || preview.rows);
  function visibleActions(row) {
    return row.actions.filter(item => (showCandidates || item.condition !== 'conditional') &&
      (!route || item.routeId === route) && (!wave || String(item.wave) === wave));
  }

  const noRoutes = [];
  let routeInputs, displayedRoutes = noRoutes;
  function drawRoutes() {
    if (preview.tomimiReference || (!pc && preview.state !== 'offline')) {
      map?.showRoutes(noRoutes);
      return;
    }
    const rows = shownRows();
    const inputs = [preview,rows,route,wave,selected,showCandidates];
    if (routeInputs && inputs.every((value,index) => value === routeInputs[index])) {
      map?.showRoutes(displayedRoutes,selectRoute);
      return;
    }
    routeInputs = inputs;
    const shown = new Map();
    const associated = new Set(rows.flatMap(row => row.actions.map(item => item.routeId)));
    const selectedRow = rows.find(row => row.key === selected);
    for (const row of selectedRow ? [selectedRow] : rows) {
      for (const item of visibleActions(row)) {
        const candidate = item.condition === 'conditional' && shown.get(item.routeId) !== false;
        shown.set(item.routeId,candidate);
      }
    }
    displayedRoutes = preview.routes.filter(item =>
      (!route || route === item.id) && (shown.has(item.id) ||
        (!selectedRow && !wave && !associated.has(item.id))))
      .map(item => ({...item, label:routeName(item.id), candidate:shown.get(item.id), selected:item.id === route,
        animated:true, speed:'normal'}));
    map?.showRoutes(displayedRoutes,selectRoute);
  }

  function tableCells(row) {
    const sequence = [...history.values()].filter(item => item.key === row.key);
    if (mode === 'actual') return sequence[0]?.values
      ? Object.fromEntries(Object.entries(sequence[0].values).map(([key,value]) => [key,value.value])) : {};
    return mode === 'preview' ? row.preview : row.base;
  }

  function actionSummary(row,actions) {
    const labels = new Set(actions.map(item => conditionText[item.condition]).filter(Boolean));
    if (mode === 'preview' && (row.missing.length || preview.conditions.length)) labels.add('部分修正待核验');
    return [...labels].join('、');
  }

  function openIntelligence(id) {
    const row = shownRows().find(item => item.key === id);
    if (row) showDetails(row,tableCells(row),preview.snapshotId);
  }

  function renderTableContent(cell, {kind,id,name,template,summary,selected:active,portraitReady}) {
    let control = cell.firstElementChild;
    if (kind === 'intel') {
      if (!control) {
        control = button(cell,'',() => openIntelligence(id));
        control.classList.add('enemy-preview-info');
        control.append(detailIcon(doc));
      }
      control.title = '情报';
      control.setAttribute('aria-label',name + ' · 情报');
      return;
    }
    if (!control) {
      control = button(cell,'',() => { selected=id;render(); });
      control.classList.add('enemy-preview-identity');
      make('span',control).dataset.statKey = 'name';
    }
    const portraitId = `${preview.snapshotId || ''}:${template || id}`;
    if (portraitReady && control.dataset.portraitId !== portraitId) {
      control.querySelector('img')?.remove();
      const portrait = previewPortrait(doc,{key:id,template},preview.snapshotId);
      if (portrait) control.prepend(portrait);
      control.dataset.portraitId = portraitId;
    }
    control.lastElementChild.textContent = name;
    control.setAttribute('aria-pressed',String(active));
    control.title = summary || name;
    if (summary) control.setAttribute('aria-description',summary);
    else control.removeAttribute('aria-description');
  }

  function drawPanelControls(rows, ready) {
    const waves = [...new Set(rows.flatMap(row => row.actions.map(item => item.wave)
      .filter(Number.isInteger)))].sort((a,b) => a-b);
    const modes = preview.configured ? ['base','actual'] : !ready || preview.state === 'offline' ? []
      : ['base',...(preview.context ? ['preview'] : []),'actual'];
    const missingDefinitions = Boolean(preview.issues?.enemyDefinitions?.length);
    const hasIssue = Boolean(preview.issues?.actions || preview.issues?.routes || missingDefinitions);
    const key = JSON.stringify([preview.routes.map(item => item.id),waves,route,wave,showCandidates,modes,mode,
      preview.hypothetical,preview.configured,hasIssue,missingDefinitions,ready,wasRogue,conditionAvailable]);
    if (key === controlsKey) return;
    controlsKey = key;
    controls.replaceChildren();
    const filters = make('div',controls,null,'enemy-preview-filters');
    dropdown(filters,'路线',[['','全部路线'],...preview.routes.map(item => [item.id, routeName(item.id)])],
      route,value => { route=value; selected=''; render(); }).disabled = !ready;
    dropdown(filters,'波次',[['','全部波次'],...waves.map(index => [String(index), `第 ${index + 1} 波`])],
      wave,value => {wave=value; selected=''; render();}).disabled = !ready;
    const candidates = make('label',filters);
    const check = make('input',candidates);
    check.type='checkbox';
    check.checked=showCandidates;
    check.disabled=!ready;
    candidates.append(' 显示候选');
    check.addEventListener('change',() => {showCandidates=check.checked;render();});
    if (wasRogue && openConditions) {
      const conditionButton = button(filters,'条件设置',() => openConditions(conditionButton));
      conditionButton.id = 'roguelike-condition-button';
      conditionButton.classList.add('roguelike-condition-button');
      conditionButton.disabled = !conditionAvailable;
      conditionButton.setAttribute('aria-haspopup','dialog');
      conditionButton.setAttribute('aria-controls','roguelike-conditions-dialog');
    }
    if (hasIssue) make('p',controls,preview.issues?.enemyDefinitions?.length
      ? '部分敌人缺少可核验的数值资料' : '部分路线或出怪配置读取不可用');
    if (modes.length) {
      const modeControls = make('div',controls,null,'enemy-preview-condition-actions');
      for (const key of modes) {
        button(modeControls,(key === 'preview' && preview.hypothetical) || (key === 'base' && preview.configured) ? '条件预览' : modeText[key],
          () => {mode=key;render();},mode === key);
      }
    }
  }

  function drawPanel() {
    const rows = shownRows();
    const nextKey = JSON.stringify([pc, wasRogue, route, wave, selected, mode, showCandidates,preview.levelId,
      rows, preview.routes, preview.issues, preview.state, preview.hypothetical, preview.conditions,preview.tomimiReference,
      preview.configured,conditionAvailable,
      mode === 'actual' ? [...history.values()] : null]);
    if (nextKey === panelKey) return;
    panelKey = nextKey;
    panel.hidden = !(pc || wasRogue);
    layout.classList.toggle('has-preview', !panel.hidden);
    const offline = preview.state === 'offline';
    const ready = offline || (pc && preview.state === 'current');
    const failed = preview.state === 'failed';
    status.hidden = !failed && (Boolean(preview.tomimiReference || preview.nodeTargetKey) || (!offline && (ready || wasRogue)));
    status.className = offline ? 'enemy-preview-offline-source' : 'empty-state';
    status.textContent = status.hidden ? '' : offline ? '离线关卡配置 · ' + (preview.name || preview.levelId)
      : failed ? preview.message || '预告计算失败' : '等待当前战局的敌人预设';
    controls.hidden = tableShell.hidden = !ready && !wasRogue;
    if (!controls.hidden) drawPanelControls(rows,ready);
    if (!ready) {
      tableRenderer.update(tableColumns(wasRogue), [], () => '');
      return;
    }
    const items = [];
    for (const row of rows) {
      const actions = visibleActions(row);
      if ((route || wave || !showCandidates && row.actions.length) && !actions.length) continue;
      items.push({id:row.key,template:row.template,name:row.name || row.key,selected:row.key === selected,
        type:row.types?.map(type => typeText[type] || type).join('、') || '—',
        summary:[actionSummary(row,actions),...(row.missing ?? [])].filter(Boolean).join('；'),stats:tomimiStats(tableCells(row))});
    }
    tableRenderer.update(tableColumns(wasRogue),items,(item,{key}) => {
      if (key === 'name') {
        const {id,template,name,summary,selected} = item;
        return {text:name,title:summary || name,
          content:{kind:key,id,template,name,summary,selected,portraitReady:portraitsReady}};
      }
      if (key === 'intel') return {text:'情报',content:{kind:key,id:item.id,name:item.name}};
      return key === 'type' ? item.type : format(item.stats[key]);
    });
    if (!items.length) setTableEmptyState(table,'当前筛选下没有敌人');
  }

  function drawDetail() {
    const row = shownRows().find(item => item.key === selected);
    const path = preview.routes.find(item => item.id === route);
    detail.replaceChildren();
    detail.hidden = (!pc && preview.state !== 'offline') || (!row && !path);
    if (detail.hidden) return;
    if (path) {
      make('strong',detail,routeName(path.id));
      const labels = {start:'起点',end:'终点',checkpoint:'途经'};
      const list = make('ol',detail);
      for (const point of path.points) {
        const label = Number.isInteger(point.row) ? `${labels[point.kind]} (${point.row}, ${point.col})` :
          `等待或事件 · 类型 ${point.type} · ${format(point.seconds)} 秒`;
        make('li',list,label);
      }
    }
    if (!row) return;
    make('strong',detail,row.name || row.key);
    for (const key of Object.keys(row.base)) {
      const value = mode === 'preview' ? row.preview[key] : row.base[key];
      if (mode !== 'actual') make('p',detail,`${statName[key] || key} ${format(row.base[key])}` +
        (mode === 'preview' && value !== row.base[key] ? ` → ${format(value)}` : ''));
    }
    if (mode === 'preview') {
      for (const group of row.groups) make('p',detail,ruleName(group) + ' · ' + group.mods
        .map(mod => `${statName[mod.key] || mod.key} ${mod.mode === 'mul' ? '×' : '+'}${format(mod.value)}`).join('、'));
      if (preview.conditions.length) make('p',detail,'待核验 · ' + preview.conditions.join('、'));
    }
    if (mode !== 'actual') for (const issue of row.missing ?? []) make('p',detail,issue);
    if (mode === 'actual') {
      const matches = [...history.values()].filter(item => item.key === row.key);
      for (const item of matches) make('p',detail,`实体 ${item.id} · ` +
        Object.entries(item.values).map(([key, datum]) =>
          `${statName[key] || key} ${format(datum.value)}（帧 ${datum.frame}）`).join(' · '));
      if (!matches.length) make('p',detail,'等待有效的出场属性');
    }
  }

  let needsPaint = false;
  function render() {
    if (!visible()) { needsPaint = true; return; }
    needsPaint = false;
    drawPanel();
    drawDetail();
    drawRoutes();
  }

  function calculate(snapshot,stage) {
    void runCalculation.submit({revision:++revision,input:{snapshot,stage}})
      .catch(error => reportDiagnostic('ui.action_failed',error));
  }
  function cancelCalculation() {
    revision++;
    requested = undefined;
    runCalculation.cancel();
  }
  function suspend() {
    cancelCalculation();
    assetRequest = null;
    portraitLease?.release();
    portraitLease = null;
    portraitsReady = false;
    retryAssetsAfter = 0;
  }
  return {suspend,destroy() {
    suspend();
    runCalculation.destroy();
    history.clear();
    tableRenderer.destroy();
  },draw(data, online, rogueMode, offline, fallback, configured, canSetConditions = false) {
    if (!visible()) return;
    const snapshot = data.stage_enemy_preview;
    const stage = data.stage;
    const sourceChanged = pc !== (data.captureEngines?.source === 'pc');
    pc = data.captureEngines?.source === 'pc';
    const identity = pc && online && stage?.meta?.collectionState === 'current' &&
      stage.meta.captureSource === 'pc' ? [stage.meta.sessionId,stage.meta.policyGeneration,stage.stage?.levelId].join(':') : '';
    const matching = identity && snapshot?.meta?.captureSource === 'pc' &&
      snapshot.meta.sessionId === stage.meta.sessionId && snapshot.meta.policyGeneration === stage.meta.policyGeneration &&
      snapshot.levelId === stage.stage?.levelId && snapshot.meta.collectionState === 'current';
    const availabilityChanged = conditionAvailable !== canSetConditions;
    conditionAvailable = canSetConditions;
    const reference = configured ?? offline ?? (identity && !matching ? fallback : null);
    if (pc || reference) loadAssets(reference?.snapshotId ?? null);
    if (reference) {
      const referenceSession = !configured && offline ? reference.nodeTargetKey ?? '' : identity;
      if (preview === reference && referenceSession === session && !availabilityChanged && mode !== 'actual') {
        if (needsPaint) render();
        return;
      }
      const entering = preview.state !== 'offline' || preview.levelId !== reference.levelId || session !== referenceSession ||
        Boolean(preview.configured) !== Boolean(reference.configured);
      if (entering) {
        selected=''; route=''; wave=''; mode='base';
        if ((!configured && offline) || session !== referenceSession) history.clear();
      }
      if (configured && matching) retainEnemyObservations(history,snapshot.observed);
      session=referenceSession; cancelCalculation(); wasRogue=true; preview=reference;
      render();
      return;
    }
    if (preview.state === 'offline' && !matching) {
      preview=buildEnemyPreview(); cancelCalculation();
      selected=''; route=''; wave=''; mode=rogueMode ? 'preview' : 'base';
      render();
    }
    if (identity !== session || sourceChanged) {
      session=identity;history.clear();selected='';route='';wave='';
      mode=rogueMode ? 'preview' : 'base';preview=buildEnemyPreview();cancelCalculation();
      render();
    }
    if (rogueMode !== wasRogue) {
      wasRogue=rogueMode;mode=rogueMode ? 'preview' : 'base';
      render();
    }
    if (matching) {
      retainEnemyObservations(history,snapshot.observed);
    }
    const input = matching ? snapshot : null;
    // Renderer snapshots are replaced, not mutated. Retaining the same reference
    // avoids allocating a second full serialized copy just to deduplicate draws.
    if (requested?.identity === identity && requested.input === input && requested.rogueMode === rogueMode) {
      if (availabilityChanged || needsPaint) render(); else drawRoutes();
      return;
    }
    requested = {identity,input,rogueMode};
    if (!input) {
      runCalculation.cancel();revision++;preview=buildEnemyPreview();render();return;
    }
    calculate(rogueMode ? input : {...input,context:undefined},stage);
  }};
}
