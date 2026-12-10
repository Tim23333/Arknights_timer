import {deviceFallbackSource, protocolTools, toolsForSource} from '../features/garrison/protocol.mjs';
import {createActionFeedback, observePageErrors, preference, reportDiagnostic, requestJson} from '../shared/api/diagnostics.mjs';
import {sourceStopped, observedAttribute} from '../shared/components/attributeValue.mjs';
import {formatValue, formatClock, fieldTopic, assessField, metaLabel, policyFields, deployView, pieData, departedView, isDepartedEnemy, enemyMonitorSnapshot, createEnemyRosterProjection, entityColumnValue, readEntityColumnInput, formatEntityColumnInput} from "../shared/data/model.mjs";
import {battleSessionTopics, createEnemyLiveFieldProjection, enemyLiveDetail, enemyLiveFieldTopics} from '../shared/data/model.mjs';
import {bindGoldFoil} from '../shared/components/goldFoil.mjs';
import {bindReportDirectory} from '../shared/components/desktopDataTools.mjs';
import {bindDependencySettings} from '../shared/components/dependencySettings.mjs';
import {bindResourceVersionSettings} from '../shared/components/resourceVersionSettings.mjs';
import {bindStorageSettings} from '../shared/components/storageSettings.mjs';
import {createWorkspaceBackground} from '../shared/components/workspaceBackground.mjs';
import {renderPie} from '../shared/components/pieChart.mjs';
import {policyChanges} from '../shared/data/policyChanges.mjs';
import {createPager} from '../shared/components/pagination.mjs';
import {createLogs} from '../features/logs/logs.mjs';
import {createAnnouncementDialog} from '../features/announcements/announcements.mjs';
import {createToastStack, TOAST_MODE} from '../shared/components/toastStack.mjs';
import {createNotificationReader} from '../shared/api/notificationJournal.mjs';
import {createTableRenderer} from '../shared/components/tableRenderer.mjs';
import {createLiveTablePaint} from '../shared/components/liveTablePaint.mjs';
import {createStaticTableColumnOrder} from '../shared/components/tableColumnOrder.mjs';
import {bindContentDialog, confirmAction, confirmOpen} from '../shared/components/confirmDialog.mjs';
import {createLatestUpdates} from '../shared/data/liveUpdates.mjs';
import {pcClockStatus, pcGarrisonClock, targetStatus} from '../shared/data/targetStatus.mjs';
import {bindPcConnectionDetails} from '../shared/components/pcConnectionDetails.mjs';
import {createFieldDisplay} from '../shared/data/fieldDisplay.mjs';
import {createSourceMeta} from '../shared/data/sourceMeta.mjs';
import {clockChannelName, createClockPublisher} from '../shared/api/clockRelay.mjs';
import {createEnemyMiniPublisher} from '../shared/api/enemyMiniRelay.mjs';
import {createDetailSelection} from '../shared/components/detailSelection.mjs';
import {createStageGlobalRenderer} from '../features/general/stageGlobal.mjs';
import {battleTopic, createRoguelikeWorkspace, roguelikeBattlePayload} from '../features/roguelike/workspace.mjs';
import {createEntityDetails} from '../shared/components/entityDetails.mjs';
import {initializeColumnPreferences} from '../shared/components/columnPreferences.mjs';
import {loadWorkbenchToggles} from '../shared/components/workbenchToggles.mjs';
import {waitForPresentation, getPresentationClient} from '../shared/api/presentation.mjs';
import {createGarrisonWorkspace} from '../features/garrison/workspace.mjs';
import {GARRISON_SCENE_NOTICE_KEY, isDetailReadNotice} from '../features/garrison/sceneNotice.mjs';
import {breezePrompt, pet} from './breeze.mjs';
import {createOperationsDrawer} from '../shared/components/operationsDrawer.mjs';
import {createSearchIndex, normalizeSearchText} from '../shared/search/index.mjs';
import {createFloatingNotes} from '../shared/components/floatingNote.mjs';

const wordmark = document.querySelector('.brand-wordmark');
wordmark.parentElement.style.setProperty('--wordmark-mask', `url("${wordmark.src}")`);
bindGoldFoil(wordmark.parentElement);

// Read once before constructing tables; never gate capture or ordinary frames on disk I/O.
await Promise.all([initializeColumnPreferences(), loadWorkbenchToggles()]);
const presentationClient=await getPresentationClient();

const ui = {data: {}, policy: {generation: 0, fields: []}, columns: {}, precision: {}, page: "overview", detail: null, busyPolicy: false, connected: false, adbCurrent: false, garrisonCurrent: true};
const floatingNotes = createFloatingNotes(window, {
  onError: error => reportDiagnostic('ui.action_failed', error),
  onReturn: () => render(),
  onAction: event => { void handleWorkspaceClick(event); },
});
const byId = id => document.getElementById(id) ?? floatingNotes.find(id);
const tables = new Map();
const pagers = new Map();
const policyOrder=createStaticTableColumnOrder(document.querySelector('.policy-table'),[
  {key:'field',label:'字段 / 来源'},{key:'collect',label:'采集'},{key:'display',label:'本地展示'},
  {key:'publish',label:'WS 发布'},{key:'dependencies',label:'依赖与粒度'},
],'field-policy');
const staleAttributeTopics = new Set();
const monitoredAttributeTopics = ['enemies','characters','stage_global','stage','rng','characterOverview'];
const fieldDisplays = {enemy:createFieldDisplay(), character:createFieldDisplay()};
const entityPaint = createLiveTablePaint();
const entityPaintScopes = new Map();
const entityPanels = {enemy:byId('overview-enemies'), character:byId('overview-characters')};
let entityPolicyFields, entityPolicies;
for (const id of ['enemy-table','enemy-departed-table','character-table']) {
  const table = byId(id);
  if (id !== 'enemy-departed-table') table.setAttribute('data-grouped-lamps','');
  const viewport = table.parentElement;
  viewport.addEventListener('pointerdown',entityPaint.pointerDown,{passive:true});
  viewport.addEventListener('scroll',entityPaint.scroll,{passive:true});
  viewport.addEventListener('dragstart',entityPaint.dragStart);
}
document.addEventListener('pointerup',entityPaint.pointerUp,true);
document.addEventListener('pointercancel',entityPaint.pointerUp,true);
document.addEventListener('dragend',entityPaint.dragEnd,true);
window.addEventListener('blur',entityPaint.release);
let enemyMiniPublisher, lastEnemyProjection;
const enemyMonitorViews = new WeakMap();
let setEnemyFastStream;
const projectEnemyRoster = createEnemyRosterProjection();
const projectEnemyLiveFields = createEnemyLiveFieldProjection();
const displayExpiry = {enemy:null, character:null};
const sourceMetadata = {enemy:createSourceMeta(byId('enemy-meta'), {showStatus:false}), character:createSourceMeta(byId('character-meta'), {showStatus:false})};
const idleEnemyReasons = new Set(['not_collected', 'capture_source_changed', 'general_engine_disabled',
  'pc_scanning', 'pc_authorizing', 'pc_waiting_game', 'pc_waiting_battle']);
let enemyRefreshTimer;
let enemyRefreshSamples = 0;
let enemyRefreshWindow = 0;
let enemyRefreshSession;
const notificationStorage = 'timeline.notifications.cursor';
const showToast = createToastStack(byId('toast-stack'), ui.page);
const battleScope = () => ui.page === TOAST_MODE.ROGUELIKE ? TOAST_MODE.ROGUELIKE : TOAST_MODE.OVERVIEW;
const pcToastKeys = new Set(['pc-capture', GARRISON_SCENE_NOTICE_KEY]);
const battleActions = new Set(['cache', 'stage-export', 'deploy-scan', 'deploy-stop', 'deploy-export', 'timer', 'mini']);
const readNotifications = createNotificationReader(
  preference(() => JSON.parse(sessionStorage.getItem(notificationStorage)), null),
  cursor => preference(() => sessionStorage.setItem(notificationStorage, JSON.stringify(cursor))),
  showToast.dismissKeys);
let policyRequest = null;
observePageErrors(window, message => toast(message, "error"));
const settingsDialog = byId('settings-dialog');
const settingsModal = bindContentDialog(settingsDialog);
const announcements = createAnnouncementDialog(byId('announcement-dialog'), markdown);
const desktopStatus = window.breezeDesktop?.dataTools('status').catch(error => {
  void reportDiagnostic('ui.action_failed', error);
  return null;
});
const readAnnouncement = async () => {
  const [source, status] = await Promise.all([window.breezeDesktop
    ? window.breezeDesktop.dataTools('notes')
    : api('/api/docs/announcements').then(result => result.markdown),desktopStatus]);
  return {markdown:source,version:status?.version ?? ui.data.version};
};
const detailDialog = byId('overlay');
const detailModal = bindContentDialog(detailDialog, releaseDetail);
let drawerCleanup = null;
let desktopVersion;
if (window.breezeDesktop) {
  void desktopStatus.then(status => {
    desktopVersion = status?.version;
    renderVersion();
  });
  const backgrounds = createWorkspaceBackground({
    openDialog(content, onDismiss) {
      openContent('背景图片管理', content);
      drawerCleanup = onDismiss;
    },
    closeDialog: detailModal.close,
    reportError: error => toast(error.message, 'error', null, '背景图片管理'),
  });
  pet.onBackgroundOpen = backgrounds.open;
}
if (window.breezeDesktop?.workbenchZoom) {
  const slider = byId('workbench-zoom');
  const output = byId('workbench-zoom-value');
  const updateLabel = () => {
    const label = slider.value + '%';
    output.value = label;
    slider.setAttribute('aria-valuetext', label);
  };
  let committed = 100, revision = 0;
  void window.breezeDesktop.workbenchZoom().then(percent => {
    committed = percent;
    slider.value = String(percent);
    updateLabel();
    byId('workbench-zoom-setting').hidden = false;
  }).catch(error => reportDiagnostic('ui.preference_unavailable', error));
  slider.addEventListener('input', updateLabel);
  slider.addEventListener('change', async () => {
    const request = ++revision;
    try {
      committed = await window.breezeDesktop.workbenchZoom(slider.valueAsNumber);
    } catch (error) {
      if (request === revision) {
        slider.value = String(committed);
        updateLabel();
        toast('前端元素缩放比未能保存，请重试。', 'error', null, null, 'workbench-zoom');
      }
      void reportDiagnostic('ui.preference_unavailable', error);
    }
  });
}
let entityDetails = null;
const detailSelection = createDetailSelection(
  target => command('detail', {...target, clientId:presentationClient}, battleScope()),
  error => toast(error.message, 'error', null, null, null, error.scope ?? battleScope()));
const actionFeedback = createActionFeedback((label,code) => toast(label,'error',null,null,'feature-' + code));
const battleFeedback = createActionFeedback((label,code,scope) =>
  toast(label,'error',null,null,'battle-feature-' + code, scope ?? TOAST_MODE.OVERVIEW));
battleFeedback.scope = battleScope;
const stageGlobal = createStageGlobalRenderer(byId('module-global'), {table:updateTable, policy:() => ui.policy, actionFeedback:battleFeedback,
  getById:byId, offlineMode:() => byId('modules').hasAttribute('data-rogue-offline'), focusWorkbench:floatingNotes.focusWorkbench,
  retained:() => staleAttributeTopics.has('stage_global'), previewMode:() => ui.page === 'roguelike',
  summaryData:data => ui.page === 'roguelike' ? {stage_global:battleModuleTopic('stage_global',data),clock:battleModuleClock(data)} : data,
  online:() => modulesOnline, clockOnline:() => currentClockSample != null, request:api, openContent});
const roguelike = createRoguelikeWorkspace(byId('page-roguelike'), {request:api});
const garrison = createGarrisonWorkspace(document, {
  getById: byId,
  openContent,
  visible: () => ui.page === 'garrison',
  preview: new URLSearchParams(location.search).get('preview') === '1',
  notifyWarning: message => toast(message, 'warn', null, null, null, TOAST_MODE.GARRISON),
  notifyPreparation: round => toast('第 ' + round + ' 回合已进入战备', 'info', null, null, null, TOAST_MODE.GARRISON),
  openDetail(item, evidence) {
    const viewer = openEntityViewer(item.name + ' · 示例详情', 'enemy', item.id, null, 'garrison-detail-enemy');
    viewer.update(evidence);
    viewer.updateClock(evidence.clock);
  },
});

const battleWorkspaceVisible = () => ui.page === 'overview' || ui.page === 'roguelike';
const workspaceScroll = new Map();

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = String(text);
  return element;
}
function set(id, text) {
  const element = byId(id);
  if (element && element.textContent !== String(text)) element.textContent = String(text);
}

function renderVersion() {
  const version = desktopVersion || ui.data.version;
  set('toolkit-version', version ? 'v' + version.replace(/^v/i, '') : '等待读取');
}

function api(path, body, scope) {
  if (scope === undefined && (path.startsWith('/api/deployment/') || path.startsWith('/api/stage-simulator/'))) {
    scope = battleScope();
  }
  return requestJson(path, {eventScope:scope, ...(body === undefined ? {} : {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body),
  })});
}

function toast(message, level = "info", duration = null, title = null, key = null, scope) {
  if (!byId("toast-enabled").checked && level !== "error") {
    if (key) showToast.dismissKeys(current => current === key);
    return;
  }
  const input = document.querySelector(`[data-duration="${level === "error" ? "error" : level === "warn" ? "warn" : "info"}"]`);
  showToast({message, level, key, title, scope,
    duration:Math.max(10, Math.min(120000, duration ?? (Number(input.value) || 2500)))});
}

const rootOffer = {timer: null, waitingFor: null, asked: new Set(), busy: false};
const rootMissingCode = 'ADB.ROOT_MISSING';
const pendingTools = new Map();
let captureSourceChanging = false;
let renderedCaptureSource;

function captureOptions(data) {
  const engines = data?.captureEngines;
  const pending = pendingTools.get(engines?.source);
  return pending ? {...engines, protocol_tool:pending} : engines;
}

function rootOfferSerial(data) {
  const engines = captureOptions(data);
  if (engines?.protocol_tool === 'safe' || engines?.source === 'pc'
      || data?.garrison?.meta?.source === 'host_protocol') return null;
  return data?.garrison?.meta?.code === rootMissingCode ? data?.service?.adb?.serial : null;
}

/** 轮询一个 ADB 后台任务直到结束，供页面内的一次性操作复用。 */
async function runAdbJob(action, params) {
  let job = await command(action, params);
  const deadline = Date.now() + 60000;
  while (job.status === "running" || job.status === "stopping") {
    if (Date.now() > deadline) throw new Error("ADB 操作超时，请重试");
    await new Promise(resolve => setTimeout(resolve, 250));
    job = await command("adb-job", {id: job.id});
  }
  if (job.status === "error") throw new Error(job.message || "ADB 操作失败");
  return job;
}

/**
 * 检测到 adb 未以 Root 运行满 3 秒后，用居中确认弹窗询问一次是否代为获取。
 * 只询问一次（按设备地址记忆）；拒绝后可在「模拟器 → 获取 Root」手动执行。
 */
function offerAdbRoot(data) {
  const serial = rootOfferSerial(data);
  if (rootOffer.timer && rootOffer.waitingFor !== serial) {
    clearTimeout(rootOffer.timer);
    rootOffer.timer = null;
  }
  if (!serial) {
    // 恢复后清空记忆：Root 再次丢失属于新事件，应当重新询问一次。
    if (data?.garrison?.meta?.code !== rootMissingCode && rootOffer.asked.size) rootOffer.asked.clear();
    return;
  }
  const adb = data.service.adb;
  const key = String(serial);
  if (rootOffer.busy || rootOffer.asked.has(key) || rootOffer.timer) return;
  rootOffer.waitingFor = serial;
  rootOffer.timer = setTimeout(async () => {
    rootOffer.timer = null;
    if (rootOfferSerial(ui.data) !== serial) return;
    rootOffer.asked.add(key);
    rootOffer.busy = true;
    try {
      const allowed = await confirmAction({
        title: "允许微风的工具包获取 Root？",
        message: `模拟器 ${key} 的 adb 尚未以 Root 身份运行，卫戍数据无法读取。`,
        detail: "获取 Root 会重启模拟器的 adbd，连接会短暂中断（数秒）；同一模拟器上正在使用的其它工具也会受影响。",
        confirmLabel: "允许并获取",
        cancelLabel: "暂不",
      });
      if (rootOfferSerial(ui.data) !== serial) return;
      if (!allowed) {
        toast("已跳过。可在「模拟器」中手动获取 Root。", "info");
        return;
      }
      const job = await runAdbJob("adb-root", {path: adb.path, serial: adb.serial});
      toast(job.message, job.status === 'done' && job.result?.adbRoot && !job.code ? "success" : "warn");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      rootOffer.busy = false;
      if (rootOfferSerial(ui.data) !== serial) offerAdbRoot(ui.data);
    }
  }, 3000);
}

const toolOffer = {timer: null, asked: false, source:null, generation:0};

/**
 * 抓包工具不可用时，3 秒后询问是否换另一种方式（A↔B 双向）。
 * 只询问一次；用户拒绝后可在「运行设置 → 采集引擎 → 抓包方式」手动切换。
 */
function offerPacketToolFallback(data) {
  const tool = deviceFallbackSource(captureOptions(data));
  if (toolOffer.source !== tool) {
    toolOffer.source = tool;
    ++toolOffer.generation;
    if (toolOffer.timer) { clearTimeout(toolOffer.timer); toolOffer.timer = null; }
  }
  if (!tool || toolOffer.asked || toolOffer.timer || !settingsDialog.open) return;
  const next = tool === 'auto' ? 'builtin' : 'auto';
  const generation = toolOffer.generation;
  const current = () => toolOffer.generation === generation && deviceFallbackSource(captureOptions(ui.data)) === tool;
  toolOffer.timer = setTimeout(async () => {
    toolOffer.timer = null;
    if (!current()) return;
    toolOffer.asked = true;
    try {
      const accepted = await confirmAction({
        title: `切换到${protocolTools[next]}？`,
        message: `当前「${protocolTools[tool]}」不可用，协议数据无法采集。`,
        detail: next === 'builtin'
          ? '内置抓包器随微风的工具包构建，只抓取游戏战斗 TCP 流量；切换后立即重试。'
          : '包内 tcpdump 优先、缺失时回退设备自带；切换后立即重试。',
        confirmLabel: '切换并重试',
        cancelLabel: '保持现状',
      });
      if (!current()) return;
      if (!accepted) {
        toast('继续使用' + protocolTools[tool], 'info', null, null, null, TOAST_MODE.GARRISON);
        return;
      }
      await saveProtocolTool(next);
    } catch (error) {
      toast(error.message, 'error', null, null, null, TOAST_MODE.GARRISON);
    }
  }, 3000);
}

// Keep navigation and heartbeat requests ordered, including rapid mode changes.
let pageStatusRequest;
async function syncWorkbenchPage() {
  if (pageStatusRequest) return pageStatusRequest;
  pageStatusRequest = (async () => {
    let page;
    do {
      page = ui.page;
      const params = {target:'page-status', clientId:presentationClient};
      if (window.breezeDesktop && ['overview', 'garrison', 'roguelike'].includes(page)) params.workbenchMode = page;
      await command('frontend', params);
    } while (ui.page !== page);
  })();
  try { await pageStatusRequest; }
  finally { pageStatusRequest = null; }
}

const workbenchModes = new Map([
  ['overview', {name:'通用模式', engine:'general', engineName:'通用引擎'}],
  ['roguelike', {name:'肉鸽模式', engine:'general', engineName:'通用引擎'}],
  ['garrison', {name:'卫戍模式', engine:'garrison', engineName:'卫戍引擎'}],
]);
let modeSwitch;

async function requestPage(page) {
  const mode = workbenchModes.get(page);
  if (!mode || ui.page === page || modeSwitch) return;
  const key = mode.engine + '_enabled';
  const controller = modeSwitch = new AbortController();
  try {
    let initial = ui.data.captureEngines;
    if (!initial) {
      const snapshot = await api('/api/state');
      initial = ui.data.captureEngines ?? snapshot.captureEngines;
    }
    if (controller.signal.aborted) return;
    if (captureSourceChanging) throw new Error('采集来源正在切换，请稍后重试');
    if (initial?.[key] === true) return showPage(page);
    const source = initial?.source;
    const needsEngine = initial?.[key] === false;
    const confirmed = await breezePrompt.confirm({
      title:'切换到' + mode.name,
      message:'需要开启' + mode.engineName,
      confirmLabel:needsEngine ? '开启并切换' : '切换',
      signal:controller.signal,
      async onConfirm() {
        const engines = ui.data.captureEngines ?? initial;
        if (captureSourceChanging || (source && engines?.source !== source)) {
          throw new Error('采集来源已切换，请取消后重新选择');
        }
        if (engines?.[key] === false) {
          if (!needsEngine) throw new Error(mode.engineName + '已关闭，请取消后重新确认开启');
          const result = await command('capture-engine', {
            engine:mode.engine, key:'enabled', value:true, source:engines.source,
          });
          if (result?.accepted !== true) throw new Error('未能开启' + mode.engineName + '，请重试');
        }
      },
    });
    if (confirmed && !controller.signal.aborted) showPage(page);
  } catch (error) {
    if (!controller.signal.aborted) toast(error.message, 'error');
  } finally {
    if (modeSwitch === controller) modeSwitch = null;
  }
}

window.addEventListener('pagehide', () => modeSwitch?.abort());

function showPage(page) {
  const next = byId("page-" + page) ? page : "overview";
  const previous = ui.page;
  if (previous !== next) {
    workspaceScroll.set(previous, {left:window.scrollX, top:window.scrollY});
    if (battleWorkspaceVisible()) {
      resetEnemyRefresh();
      clearEntityTablePaint();
      stageGlobal.setActive(false);
    }
    if (previous === 'garrison') garrison.setActive(false);
    if (previous === 'roguelike') roguelike.setActive(false);
    if (detailDialog.open) detailModal.close();
  }
  ui.page = next;
  floatingNotes.setMode(next);
  showToast.setMode(ui.page);
  void syncWorkbenchPage().catch(error => reportDiagnostic('ui.action_failed', error));
  if (battleWorkspaceVisible()) {
    const battlePage = byId('page-' + ui.page);
    const modules = byId('modules');
    if (modules.parentElement !== battlePage) battlePage.append(modules);
    set('overview-global-title', ui.page === 'roguelike' ? '局内状态' : '关卡全局状态');
  }
  for (const element of document.querySelectorAll(".content > .page")) element.classList.toggle("active", element.id === "page-" + ui.page);
  for (const button of document.querySelectorAll('#pet-menu [data-page]')) {
    if (button.dataset.page === ui.page) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  stageGlobal.setActive(battleWorkspaceVisible());
  garrison.setActive(ui.page === 'garrison');
  roguelike.setActive(ui.page === 'roguelike');
  if (battleWorkspaceVisible()) renderBattleCaptureSource(ui.data.captureEngines?.source === 'pc');
  render();
  if (previous !== next) {
    const position = workspaceScroll.get(next) ?? {left:0, top:0};
    window.scrollTo({...position, behavior:'instant'});
  }
}

function renderSettings(data) {
  const ws = data.service?.ws || {};
  const engines = captureOptions(data);
  const pcSource = engines?.source === 'pc';
  const available = toolsForSource(engines?.source);
  const tool = available.includes(engines?.protocol_tool) ? engines.protocol_tool : pcSource ? 'safe' : null;
  byId('garrison-protocol-settings').hidden = available.length === 0;
  for (const input of document.querySelectorAll('[data-protocol-tool]')) {
    const checked = input.value === tool;
    if (input.checked !== checked) input.checked = checked;
    const visible = available.includes(input.value);
    input.parentElement.toggleAttribute('hidden', !visible);
    input.toggleAttribute('disabled',!visible || !tool || pendingTools.has(engines?.source));
  }
  for (const input of document.querySelectorAll('[data-engine]')) {
    if (input.dataset.saving) continue;
    const value = data.captureEngines?.[input.dataset.engine + '_' + input.dataset.engineKey];
    input.toggleAttribute('disabled', typeof value !== 'boolean');
    if (input.checked !== (value === true)) input.checked = value === true;
  }
  offerPacketToolFallback(data);
  if (document.activeElement !== byId("ws-toggle")) byId("ws-toggle").checked = !!ws.enabled;
  for (const input of document.querySelectorAll("[data-setting]")) if (document.activeElement !== input && !input.disabled) input.checked = !!data.options?.[input.dataset.setting]?.[input.dataset.key];
  if (data.options?.toast && document.activeElement !== byId("toast-enabled")) byId("toast-enabled").checked = data.options.toast.enabled !== false;
}

bindReportDirectory(document, msg => toast(msg, 'error'));
const detectDependencies = bindDependencySettings(document, window.breezeDesktop);
const refreshResourceVersions = bindResourceVersionSettings(byId('resource-versions'),actionFeedback);
const refreshStorage = bindStorageSettings(byId('settings-storage'),{feedback:actionFeedback,onVersionRemoved:refreshResourceVersions,
  desktop:window.breezeDesktop?.dataTools ? window.breezeDesktop : undefined});
function selectSettingsView(view) {
  for (const button of settingsDialog.querySelectorAll('[data-settings-view]')) {
    const selected = button.dataset.settingsView === view;
    button.setAttribute('aria-pressed', String(selected));
    button.classList.toggle('primary', selected);
    byId(button.getAttribute('aria-controls')).hidden = !selected;
  }
  operations.render();
  if (view === 'general') void detectDependencies();
  if (view === 'storage') void refreshStorage();
}

function openSettings(view = "general") {
  settingsModal.open();
  selectSettingsView(view);
  renderSettings(ui.data);
  if (view === 'general' && byId('resource-versions')?.open) void refreshResourceVersions();
}

function releaseDetail() {
  drawerCleanup?.();
  drawerCleanup = null;
  ui.detail = null;
  detailSelection.replace(null);
}

function openContent(title, content, detail = null) {
  floatingNotes.focusWorkbench();
  drawerCleanup?.();
  drawerCleanup = null;
  set("drawer-title", title);
  byId("drawer-tabs").replaceChildren();
  const body = byId("drawer-body");
  body.replaceChildren(content);
  body.scrollTop = 0;
  ui.detail = detail;
  detailSelection.replace(detail);
  detailModal.open();
  detailDialog.querySelector(".close-button").focus({preventScroll:true});
}
function openEntityViewer(title, kind, id, demand = null, orderKeyPrefix) {
  openContent(title, node('div'), demand);
  const drawer = byId('overlay').querySelector('.drawer');
  drawer.classList.add('entity-drawer');
  const viewer = createEntityDetails(kind,id,byId('drawer-tabs'),{orderKeyPrefix});
  byId('drawer-body').replaceChildren(viewer.element);
  drawerCleanup = () => {
    viewer.destroy();
    if (entityDetails === viewer) entityDetails = null;
    drawer.classList.remove('entity-drawer');
  };
  return viewer;
}

function openEntityDetails(kind, item, historical = false) {
  if (!item) return toast('对象已更新，请重新选择', 'warn');
  historical ||= kind === 'enemy' && isDepartedEnemy(item);
  const basicMeta = entitySnapshot(kind)?.meta || {};
  const target = {kind, id:String(item.id), historical, sessionId:basicMeta.sessionId,
    generation:ui.policy.generation, ...(historical ? {snapshot:structuredClone(item), basicMeta:structuredClone(basicMeta)} : {})};
  // History is a frozen projected snapshot: never request a retired address.
  entityDetails = openEntityViewer(item.name || (kind === 'enemy' ? '敌人详情' : '干员详情'),kind,target.id,historical ? null : target);
  ui.detail = target;
  renderEntityDetails();
}

function renderEntityDetails() {
  if (!ui.detail || !entityDetails) return;
  const target = ui.detail;
  const basicTopic = entitySnapshot(target.kind) || {};
  const detailTopic = battleModuleTopic(target.kind + '_detail') || {};
  if (target.sessionId !== basicTopic.meta?.sessionId || target.generation !== ui.policy.generation) {
    detailModal.close();
    toast('战局或字段策略已更新，请重新打开详情', 'info');
    return;
  }
  if (sourceStopped(basicTopic.meta)) {
    detailModal.close();return;
  }
  const current=basicTopic.items?.find(item=>String(item.id)===target.id);
  if (!target.historical && basicTopic.meta?.collectionState==='current') {
    if (target.kind === 'enemy' && isDepartedEnemy(current) || (!current && target.lastBasic)) {
      // A confirmed departure is not a transient failed sample. Freeze only
      // the last accepted basic snapshot and release the live target once.
      detailSelection.replace(null);target.historical=true;
      target.snapshot=structuredClone(current || target.lastBasic);
      target.basicMeta=structuredClone(current?basicTopic.meta:target.lastBasicMeta);
    } else if(current) {
      target.lastBasic=current;target.lastBasicMeta=basicTopic.meta;
    }
  }
  const detail = target.kind === 'enemy' && !target.historical && current
    ? enemyLiveDetail(detailTopic, basicTopic.meta, target.id, ui.data.enemy_skills_live, ui.data.enemy_buffs_live,
      ui.data.enemy_global_buffs_live)
    : {row:detailTopic.items?.find(item => String(item.id) === target.id), meta:detailTopic.meta};
  const view = entityDetails.update({
    basic:target.historical ? target.snapshot : current,
    detail:target.historical ? null : detail.row,
    basicMeta:target.historical ? target.basicMeta : basicTopic.meta,
    detailMeta:target.historical ? {} : detail.meta,
    policy:ui.policy,historical:target.historical,connected:ui.connected,
  });
  set('drawer-title',view.title + (target.historical ? ' · 历史快照' : ' · 详情'));
  entityDetails.updateClock(ui.data.clock);
}

function rawBlock(title, data) {
  const block = node("details", "raw-block");
  block.open = true;
  const pre = node('pre', 'raw-data');
  block.append(node('summary', '', title));
  // Overview drawers can contain top-level entity/event lists too. Keep their
  // original complete JSON as the default; optional paging only projects a copy.
  const lists = Object.entries(data || {}).filter(([, value]) => Array.isArray(value));
  const controls = new Map();
  const draw = () => {
    const projection = {...data};
    for (const [key, values] of lists) projection[key] = controls.get(key).slice(values).items;
    pre.textContent = JSON.stringify(projection, null, 2);
  };
  for (const [key] of lists) { const pager = createPager(title + ' · ' + key, draw, 0); controls.set(key, pager); block.append(pager.element); }
  block.append(pre); draw();
  return block;
}

/** Use text nodes for Markdown, so local docs cannot execute HTML or scripts. */
function markdown(source) {
  const body = node("div", "doc-content");
  function paragraph(text, tag = "p") {
    const result = node(tag);
    let end = 0;
    for (const match of text.matchAll(/\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\((https:\/\/[^\s)]+)\)/g)) {
      result.append(text.slice(end, match.index));
      if (match[1] !== undefined) result.append(node("strong", "", match[1]));
      else if (match[2] !== undefined) result.append(node("code", "", match[2]));
      else if (URL.canParse(match[4])) {
        const link = node("a", "", match[3]);
        link.href = match[4];
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        result.append(link);
      } else result.append(match[0]);
      end = match.index + match[0].length;
    }
    result.append(text.slice(end));
    return result;
  }
  let code = null;
  for (const line of String(source).split(/\r?\n/)) {
    if (line.startsWith("```")) { if (code) { body.append(code); code = null; } else code = node("pre"); continue; }
    if (code) { code.textContent += line + "\n"; continue; }
    const heading = /^(#{1,6})\s+(.+)$/.exec(line);
    if (heading) body.append(paragraph(heading[2], "h" + heading[1].length));
    else if (/^\s*[-*]\s/.test(line)) body.append(paragraph("• " + line.replace(/^\s*[-*]\s/, "")));
    else if (line.trim()) body.append(paragraph(line));
  }
  if (code) body.append(code);
  return body;
}

function updateTable(id, columns, items, values) {
  const table = byId(id);
  const page = displayPage(id, table.parentElement, items);
  let cached = tables.get(id);
  if (!cached) {
    cached = createTableRenderer(table, {
      enemyPortraits:id === 'enemy-table' || id === 'enemy-departed-table',
      incrementalCells:id === 'enemy-table' || id === 'character-table',
    });
    tables.set(id, cached);
  }
  cached.update(columns, page.items, values, page.offset);
}

function displayPage(id, container, items, changed = render) {
  let pager = pagers.get(id);
  if (!pager || !pager.element.isConnected) {
    pager = createPager(id, changed); pagers.set(id, pager);
    container.before(pager.element);
  }
  return pager.slice(items);
}

function entityColumns(kind, items) {
  const supplied = ui.data.columns?.[kind] || [];
  const all = supplied.length ? supplied : Object.keys(items[0] || {}).filter(key => !["columns", "fieldStates"].includes(key)).map(key => ({key, label: key, default: true, path: key}));
  if (entityPolicyFields !== ui.policy.fields) {
    entityPolicyFields = ui.policy.fields;
    entityPolicies = new Map(entityPolicyFields.map(field => [field.id,field]));
  }
  const chosen = all.filter(column => {
    const field = entityPolicies.get(`${kind}.${column.key}`);
    if (field && !field.display) return false;
    return ui.columns[kind]?.[column.key] ?? column.default !== false;
  });
  return [...chosen.filter(column => column.key !== "detail"), {key: "detail", label: "详情"}];
}

function resetEnemyRefresh() {
  clearInterval(enemyRefreshTimer);
  enemyRefreshTimer = undefined;
  enemyRefreshSamples = 0;
  set('enemy-refresh-rate', '— Hz');
}

function updateEnemyReadout(meta, newSnapshot) {
  const state = meta?.collectionState ?? meta?.state;
  const active = state === 'current' || (state === 'unavailable'
    && !sourceStopped(meta) && !idleEnemyReasons.has(meta.reason));
  const stale = staleAttributeTopics.has('enemies');
  const failed = active && (stale || state === 'unavailable');
  byId('enemy-read-failure').toggleAttribute('hidden', !failed);
  if (!active || stale) {
    resetEnemyRefresh();
    return;
  }
  if (meta.sessionId !== enemyRefreshSession) {
    resetEnemyRefresh();
    enemyRefreshSession = meta.sessionId;
  }
  if (newSnapshot && state === 'current') enemyRefreshSamples++;
  if (enemyRefreshTimer !== undefined) return;
  enemyRefreshWindow = performance.now();
  enemyRefreshTimer = setInterval(() => {
    const now = performance.now();
    set('enemy-refresh-rate', (1000 * enemyRefreshSamples / (now - enemyRefreshWindow)).toFixed(1) + ' Hz');
    enemyRefreshSamples = 0;
    enemyRefreshWindow = now;
  }, 1000);
}

function renderEntities(kind, liveUpdate = false) {
  if (!battleWorkspaceVisible()) return;
  const domain = kind === "enemy" ? "enemies" : "characters";
  const payload = entitySnapshot(kind) || {};
  const columns = entityColumns(kind, payload.items || []);
  const precision = ui.precision[kind] ?? 2;
  const valueOf = (item, column, index) => entityColumnValue(item,column,index,precision);
  const retained = staleAttributeTopics.has(domain);
  const {page} = ui;
  const source = ui.data.captureEngines?.source;
  const view = fieldDisplays[kind].observe(payload,
    {kind, retained, policy:ui.policy, precision, source}, columns, readEntityColumnInput,
    (value, column) => formatEntityColumnInput(value, column, precision), valueOf);
  if (kind === 'enemy') {
    const samePayload = lastEnemyProjection?.payload === payload;
    lastEnemyProjection = {payload, columns, view, precision};
    updateEnemyReadout(payload.meta,!samePayload);
    if (samePayload) enemyMiniPublisher?.publish();
  }
  const scope = JSON.stringify([page,source,payload.meta?.sessionId,ui.policy.generation,retained,
    sourceStopped(payload.meta),payload.meta?.collectionState === 'not_collected']);
  const immediate = !liveUpdate || source !== 'pc' || entityPaintScopes.get(kind) !== scope;
  entityPaintScopes.set(kind,scope);
  entityPaint.submit(kind,() => {
    if (ui.page === page && ui.data.captureEngines?.source === source && entityPanels[kind].open) {
      paintEntityTable(kind,payload,columns,view);
    }
  },immediate);
  clearTimeout(displayExpiry[kind]);
  if (view.expiresAt !== null) {
    // Expire even when the failed producer stops sending packets. This is a
    // one-shot deadline for existing values, not a new polling/update rate.
    displayExpiry[kind] = setTimeout(() => renderEntities(kind), Math.max(1, view.expiresAt - performance.now() + 1));
  }
}

function clearEntityTablePaint() {
  entityPaint.close();
  entityPaintScopes.clear();
  for (const timer of Object.values(displayExpiry)) clearTimeout(timer);
}

function retainedEnemyCells(projection) {
  if (!projection) return;
  const {view, columns} = projection;
  // A mini window can receive multiple packets between main-table observations.
  // Materialize the held evidence at most once for that published view.
  return projection.retainedCells ??= Object.fromEntries(view.rows.map((row, index) => [String(row.id),
    Object.fromEntries(columns.map(column => [column.key, view.cell(row, column, index)]))]));
}

function paintEntityTable(kind,payload,columns,view) {
  let items = view.rows;
  if (kind === 'enemy') {
    renderDeparted({...payload,items});
    if (byId('hide-departed').checked) items = items.filter(item => !isDepartedEnemy(item) && !['dead','removed'].includes(item.lifecycle));
  } else if (!byId('show-tokens').checked) items = items.filter(item => ['operator','干员'].includes(item.kind));
  updateTable(kind + '-table',columns,items,view.cell);
  sourceMetadata[kind].update(payload.meta);
}

// The two pages share controls and stream subscriptions. Scope only what the
// roguelike panels display; the general page still owns its full sample history.
function battleModuleTopic(topic, data = ui.data) {
  const payload = topic === 'enemies' ? enemyMonitorView(data.enemies) : data[topic];
  const source = data.captureEngines?.source;
  if ((topic === 'enemies' || topic === 'characters') && source && payload?.meta?.captureSource &&
      payload.meta.captureSource !== source) return undefined;
  if (ui.page !== 'roguelike') return payload;
  return roguelikeBattlePayload(topic,payload,data.stage,rogueMonitorSession);
}

function enemyMonitorView(payload) {
  if (!payload || typeof payload !== 'object') return payload;
  if (!enemyMonitorViews.has(payload)) enemyMonitorViews.set(payload, enemyMonitorSnapshot(payload));
  return enemyMonitorViews.get(payload);
}

function battleModuleClock(data) {
  const clock = battleModuleTopic('clock',data);
  if (ui.page !== 'roguelike') return clock;
  return clock?.connected && clock === currentClockSample && clock.meta.collectionState === 'current' ? clock : undefined;
}

function entitySnapshot(kind) {
  if (kind !== 'enemy') return battleModuleTopic('characters');
  const roster = projectEnemyRoster(battleModuleTopic('enemies'), battleModuleTopic('enemy_fast'));
  return projectEnemyLiveFields(roster, ui.data.enemy_skills_live, ui.data.enemy_paths_live);
}

function renderDeploy() {
  const deploy = battleModuleTopic('deploy') || {};
  const stage = battleModuleTopic('stage') || {};
  const view = deployView(stage, deploy);
  updateTable("deploy-table", view.columns, view.rows, (item, column) => observedAttribute(item.values[column.key], {collectionState:'historical'}));
  const facts = byId("stage-facts");
  const value = JSON.stringify(view.facts);
  if (facts.dataset.value !== value) {
    facts.dataset.value = value;
    facts.replaceChildren();
    for (const fact of view.facts) {
      const card = node("div");
      const reading = node("strong", "", fact.value);
      card.append(node("small", "", fact.label), reading);
      facts.append(card);
    }
  }
}

function renderDeparted(payload) {
  if (!battleWorkspaceVisible()) return;
  const items = payload.items || [];
  set('departed-count', `${items.filter(isDepartedEnemy).length} 条`);
  if (!byId('departed-enemies').open) return;
  const view = departedView(items, byId('departed-filter').value, ui.precision.enemy ?? 2);
  set('departed-status', ui.connected ? '本局历史记录 · 不额外读取离场对象' : '后端连接中断 · 最后已知历史记录');
  updateTable('enemy-departed-table', [
    {key: 'name', label: '名称', width: 120}, {key: 'code', label: '编号', width: 70},
    {key: 'enemyId', label: '敌人 ID', width: 200}, {key: 'reason', label: '离场原因', width: 180},
    {key: 'finishReason', label: '原始原因编号', width: 110},
    {key: 'endFrame', label: '观测离场帧', width: 110}, {key: 'hp', label: '最后观测血量', width: 170},
    {key: 'hpFrame', label: '血量来源帧', width: 110}, {key: 'position', label: '最后观测位置', width: 140},
    {key: 'positionFrame', label: '位置来源帧', width: 110}, {key: 'history', label: '历史快照', width: 100},
  ].filter(column => {
    const fieldId = {name: 'name', code: 'code', enemyId: 'eid', finishReason: 'finish_reason', endFrame: 'end_frame',
      hp: 'hp', hpFrame: 'hp', position: 'pos', positionFrame: 'pos'}[column.key];
    if (column.key === 'reason') return ['enemy.end_reason', 'enemy.finish_reason'].some(
      id => ui.policy.fields.find(field => field.id === id)?.display !== false);
    return !fieldId || ui.policy.fields.find(field => field.id === `enemy.${fieldId}`)?.display !== false;
  }), view.rows, (row, column) => observedAttribute(row.values[column.key], {collectionState:'historical'}));
}

function renderCaptureControls() {
  if (!battleWorkspaceVisible()) return;
  const controls = new Set(document.querySelectorAll('[data-capture-field]'));
  for (const panel of Object.values(entityPanels)) {
    for (const input of panel.querySelectorAll('[data-capture-field]')) controls.add(input);
  }
  for (const input of controls) {
    const field = ui.policy.fields.find(field => field.id === input.dataset.captureField);
    input.checked = !!field?.collect;
    input.toggleAttribute('disabled',ui.busyPolicy || !field);
  }
}

function openCharacterOverview() {
  const panel = node('div');
  panel.id = 'character-overview-charts';
  panel.append(node('p', 'overview-note', '本局累计，含已撤退干员的最后已知累计值；同一干员取最大累计值，召唤物/装置不单独计入。'));
  const status = node('p', 'overview-note'); status.id = 'character-overview-status'; panel.append(status);
  const charts = node('div', 'character-charts');
  for (const [metric, title] of [['damage', '干员总输出占比'], ['healing', '干员治疗量占比']]) {
    const figure = node('section', 'character-chart');
    figure.append(node('h3', '', title));
    const pie = node('div', 'character-pie'); pie.id = `overview-${metric}-pie`; pie.setAttribute('role', 'img');
    figure.append(pie);
    const note = node('p', 'overview-note'); note.id = `overview-${metric}-note`; figure.append(note);
    const shell = node('div', 'table-scroll');
    const table = node('table', 'data-table'); table.id = `overview-${metric}-table`;
    table.append(node('thead'), node('tbody')); shell.append(table); figure.append(shell);
    tables.delete(table.id); // Each newly opened drawer owns a fresh table DOM.
    charts.append(figure);
  }
  panel.append(charts);
  openContent('全局总伤饼图', panel);
  renderCharacterOverview();
}

function renderCharacterOverview() {
  if (!detailDialog.open || !byId('character-overview-charts')) return;
  const overview = battleModuleTopic('characterOverview') || {};
  const freshness = ui.connected ? metaLabel(overview.meta) : '后端连接中断 · 以下为最后已知累计';
  set('character-overview-status', `${freshness} · 全局总伤 ${formatValue(overview.globalTotal)}`);
  for (const metric of ['damage', 'healing']) {
    const enabled = overview.available && overview[`${metric}Available`];
    const chart = pieData(enabled ? overview.rows || [] : [], metric);
    const pie = byId(`overview-${metric}-pie`);
    renderPie(pie, enabled ? chart : null, {title:`${metric === 'damage' ? '总输出' : '总治疗'}，${chart.rows.length} 名干员`,
      empty:enabled ? '暂无数据' : '暂无可用数据'});
    set(`overview-${metric}-note`, enabled ? `干员 ${chart.rows.length}${chart.missing ? ` · ${chart.missing} 名干员该值不可用，未计入` : ''}` : '请检查对应统计的采集/展示开关，以及干员监控状态。');
    updateTable(`overview-${metric}-table`, [{key: 'name', label: '干员'}, {key: 'value', label: '累计值'}, {key: 'ratio', label: '占比'}], chart.rows,
      (item, column) => observedAttribute(column.key === 'ratio' ? `${item.ratio.toFixed(1)}%` : formatValue(item[column.key]), overview.meta, staleAttributeTopics.has('characterOverview')));
    for (const row of byId(`overview-${metric}-table`).tBodies[0].rows) {
      const item = chart.rows.find(item => tables.get(`overview-${metric}-table`)?.rowFor(item.id) === row);
      if (item) row.cells[0].style.borderLeft = `5px solid ${item.color}`;
    }
  }
}

function renderRng() {
  const rng = battleModuleTopic('rng') || {};
  const roles = rng.by_role || {};
  const container = byId("rng-panels");
  for (const role of ["imp", "trivial"]) {
    let panel = byId("rng-" + role);
    if (!panel) {
      panel = node("section", "rng-panel"); panel.id = "rng-" + role;
      const heading = node("div", "rng-panel-head"); heading.append(node("h2", "", role === "imp" ? "战斗随机" : "表现随机"));
      const button = node("button", "button quiet", "导出 JSON"); button.dataset.action = "rng-export-" + role; heading.append(button);
      const meta = node("div", "rng-meta"); meta.id = "rng-" + role + "-meta";
      for (const [key, prefix] of [['status','状态 '],['cursor',' · 游标 '],['cursor2',' / '],['total',' · 已消耗 '],['rate',' · 速率 ']]) {
        const value = node('span', '');
        value.dataset.rngField = key;
        meta.append(document.createTextNode(prefix), value);
      }
      const layout = node("div", "rng-tables");
      for (const [key, label] of [["predictions", "未来预测"], ["history", "最近消耗"]]) {
        const block = node("div"); const table = node("table"); table.id = `rng-${role}-${key}`; table.append(node("thead"), node("tbody")); block.append(node("h3", "", label), table); layout.append(block);
      }
      panel.append(heading, meta, layout); container.append(panel);
    }
    // Keep every engine field and all predicted/history values; never synthesize.
    const engine = roles[role] || {};
    for (const node of byId('rng-' + role + '-meta').children) {
      const key = node.dataset.rngField;
      const text = key === 'status' && !engine.status ? '等待扫描' : formatValue(engine[key]);
      if (node.textContent !== text) node.textContent = text;
    }
    for (const key of ["predictions", "history"]) {
      const entries = engine[key] || [];
      const keys = [...new Set(entries.flatMap(entry => Object.keys(entry)))];
      const tableId = `rng-${role}-${key}`;
      // Empty samples remove rows, not the previously known column schema.
      const previousColumns = tables.get(tableId)?.defaultColumns;
      const defaultKeys = key === 'predictions' ? ['n','raw','frac'] : ['seq','raw','frac','ts'];
      const columns = !keys.length && previousColumns?.length ? previousColumns :
        (keys.length ? keys : defaultKeys).map(key => ({key, label: ({n: "第几发", seq: "序号", frac: "值", raw: "原始整数", ts: "时间戳"})[key] || key}));
      const evidence = key === 'history' ? {collectionState:'historical'} : (rng.fieldStates?.['rng.' + key] ?? rng.meta);
      updateTable(tableId, columns, entries, (entry, column) => observedAttribute(formatValue(entry[column.key], 6), evidence, staleAttributeTopics.has('rng')));
    }
  }
}

// Identity also guards against a queued pre-disconnect draw landing after reconnect.
let currentClockSample = null;
let currentGarrisonClockSample = null;
function renderPetClock() {
  const clock = ui.data.clock || {};
  const engines = ui.data.captureEngines;
  const pc = engines?.source === 'pc';
  if (pc && ui.page === 'garrison') {
    const fastSample = ui.data.garrison_clock === currentGarrisonClockSample ? currentGarrisonClockSample : null;
    pet.updateClock(pcGarrisonClock(captureEnginesCurrent ? engines : null, ui.data.garrison,
      modulesOnline && ui.garrisonCurrent, fastSample));
    return;
  }
  const clockMatchesSource = (clock.meta?.captureSource === 'pc') === pc;
  const available = clock === currentClockSample && clock.connected && clockMatchesSource
    && clock.meta?.collectionState === 'current';
  const frame = available ? formatValue(clock.fixedFrame) : '—';
  pet.updateClock({
    time: available ? formatClock(clock.gameTime) : '—',
    frame: frame === '—' ? frame : 'F' + frame,
    source: available ? '' : pcClockStatus(pc && captureEnginesCurrent ? engines.pc_capture?.state : null),
  });
}

function renderClock() {
  if (pet.clockVisible()) renderPetClock();
  if (!battleWorkspaceVisible()) {
    if (ui.detail) entityDetails?.updateClock(battleModuleClock(ui.data) || {});
    return;
  }
  const clock = battleModuleClock(ui.data);
  const blank = ui.page === 'roguelike' && !clock;
  stageGlobal.updateSources(ui.data);
  for (const [key,id,label,formatter] of [['gameTime','global-time','',formatClock],['fixedFrame','global-frame','逻辑帧 ',formatValue]]) {
    const field=ui.policy.fields.find(field => field.id === 'stage_global.'+key);
    set(id,label+(blank ? '—' : field?.display === false ? '未展示' : field?.collect === false ? '未采集' : formatter(clock?.[key])));
  }
  const showRealPlay = ui.page === 'roguelike' || ui.data.captureEngines?.source === 'pc';
  byId('global-real-play').hidden = !showRealPlay;
  if (showRealPlay) {
    const field = ui.policy.fields.find(item => item.id === 'battle.realPlayTime');
    const current = clock && clock === currentClockSample && clock.meta?.captureSource === 'pc'
      && clock.meta.collectionState === 'current';
    const value = current ? clock.realPlayTime : null;
    set('global-real-time', blank ? '—' : field?.display === false ? '未展示'
      : field?.collect === false ? '未采集' : formatClock(value));
  }
  entityDetails?.updateClock(clock || {});
}

let captureEnginesCurrent = false;
let modulesOnline = false;
let pcDetails = null;
let rogueMonitorSession = null;
function renderTargetStatus() {
  const button = byId('adb-select');
  const engines = ui.data.captureEngines;
  const pc = engines?.source === 'pc';
  const {label, tone, caption} = targetStatus(engines, ui.data.service, {
    adbCurrent:ui.adbCurrent, pcCurrent:captureEnginesCurrent, page:ui.page,
  });
  set('target-select-label', label);
  const description = label + '，' + caption;
  if (button.dataset.tone !== tone) button.dataset.tone = tone;
  if (button.title !== caption) button.title = caption;
  if (button.getAttribute('aria-label') !== description) {
    button.setAttribute('aria-label', description);
  }
  if (detailDialog.open && pcDetails) {
    if (pc) pcDetails.update({engines:captureEnginesCurrent ? engines : null, online:modulesOnline});
    else detailModal.close();
  }
  if (pc && byId('adb-path')) detailModal.close();
}

function renderCaptureSource(engines) {
  const pc = engines?.source === 'pc';
  setEnemyFastStream?.(pc);
  byId('capture-source').toggleAttribute('disabled', !engines?.source || captureSourceChanging);
  if (renderedCaptureSource === pc) return false;
  renderedCaptureSource = pc;
  if (!pc) {
    delete ui.data.roguelike;
    showToast.dismissKeys(key => pcToastKeys.has(key));
  }
  set('capture-source', pc ? '切换至模拟器' : '切换至PC端');
  for (const control of document.querySelectorAll('.overview-tools button, .top-command [data-action="cache"]')) {
    control.toggleAttribute('disabled', pc);
  }
  if (battleWorkspaceVisible()) renderBattleCaptureSource(pc);
  return true;
}

function renderBattleCaptureSource(pc) {
  for (const control of byId('modules').querySelectorAll('button[data-action]')) {
    const action = control.dataset.action;
    if (action.endsWith('-scan') || action.endsWith('-stop') || action.endsWith('-export') || action === 'mini') {
      control.toggleAttribute('hidden', pc);
    }
  }
}

function render(changed = null) {
  const has = key => !changed || changed.has(key);
  const data = ui.data;
  const previousSession = rogueMonitorSession;
  if (ui.page !== 'roguelike') rogueMonitorSession = null;
  else if (has('stage') || has('stage_global') || has('captureEngines')) {
    const session = data.stage?.meta?.sessionId;
    const ended = data.stage_global?.meta?.sessionId === session &&
      ['END','FINISHED'].includes(data.stage_global?.runtime?.state);
    rogueMonitorSession = modulesOnline && !staleAttributeTopics.has('stage') && !ended && battleTopic(data.captureEngines?.source, data.stage)
      ? session ?? null : null;
  }
  const battleChanged = previousSession !== rogueMonitorSession;
  if (has('policyGeneration')) renderCaptureControls();
  if (battleWorkspaceVisible() && (battleChanged || has('characterOverview'))) renderCharacterOverview();
  if (has('version')) renderVersion();
  if (has('service') || has('garrison') || has('captureEngines')) offerAdbRoot(data);
  if (has('captureEngines') && !settingsDialog.open) offerPacketToolFallback(data);
  if (has('options')) {
    if (data.options?.toast && document.activeElement !== byId('toast-enabled') && !byId('toast-enabled').disabled) byId('toast-enabled').checked = data.options.toast.enabled !== false;
    for (const input of document.querySelectorAll('[data-duration]')) {
      const duration = data.options?.toast?.duration_ms?.[input.dataset.duration];
      if (document.activeElement !== input && duration !== undefined && input.value !== String(duration)) input.value = duration;
    }
  }
  if (has("service")) logs.metadata(data.service?.logs);
  if (has("service") || has("garrison") || has("captureEngines")) {
    operations.update(modulesOnline, data.captureEngines, data.service, data.garrison);
  }
  const sourceChanged = has('captureEngines') && renderCaptureSource(data.captureEngines);
  if (battleChanged || has('clock') || has('policyGeneration') || sourceChanged) renderClock();
  else if ((has('captureEngines') || (ui.page === 'garrison' && (has('garrison') || has('garrison_clock'))))
      && pet.clockVisible()) renderPetClock();
  if (has("service") || has("captureEngines")) renderTargetStatus();
  if (battleWorkspaceVisible() && (has('stage') || has('captureEngines'))) {
    const stageMatchesSource = (data.stage?.meta?.captureSource === 'pc') === (data.captureEngines?.source === 'pc');
    const stageName = stageMatchesSource && (data.stage?.stage?.name || data.stage?.name || data.stage?.stageId ||
      data.stage?.stage?.levelId) || '—';
    if (ui.page === 'overview') set('stage-name', stageName);
    if (ui.page === 'roguelike') {
      set('roguelike-stage-name', modulesOnline && battleTopic(data.captureEngines?.source, data.stage) ? stageName : '—');
    }
  }
  if (has('columns') || has('garrison')) {
    renderGarrisonWorkspace();
  }
  if (ui.page === 'roguelike' && (has('roguelike') || has('stage') || has('captureEngines') || has('policyGeneration'))) {
    const modules = byId('modules');
    modules.hidden = false;
    modules.toggleAttribute('data-rogue-offline', !modulesOnline || !battleTopic(data.captureEngines?.source, data.stage));
    roguelike.draw(data, modulesOnline, ui.policy.generation);
  }
  if (battleWorkspaceVisible()) {
    if (ui.page === 'overview') byId('modules').removeAttribute('data-rogue-offline');
    if ((has('stage_global') || has('stage_map') || has('stage_units') || has('stage_enemy_preview') ||
        ui.page === 'roguelike' && has('roguelike') ||
        has('stage') || has('captureEngines') || has('policyGeneration')) && byId('overview-global').open) {
      stageGlobal.draw(data, has('policyGeneration'));
    } else if (ui.page === 'roguelike' && (has('clock') || has('stage') || has('stage_map') ||
        has('stage_units') || has('stage_enemy_preview') || has('stage_global') || has('roguelike') ||
        has('captureEngines') || has('policyGeneration'))) {
      stageGlobal.updateFollowers(data);
    }
    const liveTableUpdate = changed && !battleChanged && !sourceChanged && !has('columns') && !has('policyGeneration');
    const redrawTables = battleChanged || sourceChanged || has('columns') || has('policyGeneration');
    if ((redrawTables || has('enemies')) && entityPanels.enemy.open) renderEntities('enemy',liveTableUpdate);
    if ((redrawTables || has('characters')) && entityPanels.character.open) renderEntities('character',liveTableUpdate);
    if ((battleChanged || has('deploy') || has('stage')) && byId("overview-deploy").open) renderDeploy();
    if ((battleChanged || has('rng')) && byId("overview-rng").open) renderRng();
  }
  if (settingsDialog.open && (has('captureEngines') || has('options') || has('service'))) renderSettings(data);
  if (ui.detail && (battleChanged || has(ui.detail.kind === 'enemy' ? 'enemies' : 'characters') ||
    has(ui.detail.kind + '_detail') || has('policyGeneration'))) renderEntityDetails();
}

function renderGarrisonWorkspace() {
  if (ui.page === 'garrison') {
    garrison.show(ui.data.columns?.enemy, ui.data.garrison, ui.garrisonCurrent, true, ui.data.garrison_enemies);
  } else {
    garrison.updateMini(ui.data.garrison, ui.garrisonCurrent);
  }
}

let indexedPolicyFields, fieldSearchIndex;
function renderPolicy() {
  const body = byId("field-body");
  const query = normalizeSearchText(byId("field-search").value);
  body.replaceChildren();
  if (query && indexedPolicyFields !== ui.policy.fields) {
    indexedPolicyFields = ui.policy.fields;
    fieldSearchIndex = createSearchIndex(indexedPolicyFields, {
      name:{values:field => field.label, weight:0.55, pinyin:true},
      id:{values:field => field.id, weight:0.30, priority:true},
      group:{values:field => [field.domain, field.group], weight:0.15, pinyin:true},
    });
  }
  const filtered = query ? fieldSearchIndex.search(query, {preserveOrder:true}) : ui.policy.fields;
  const page = displayPage('fields', body.closest('.policy-scroll'), filtered, renderPolicy);
  for (const field of page.items) {
    const row = node("tr"); const name = node("td", "field-name");
    name.append(node("strong", "", field.label || field.id), node("small", "", field.id + " · " + (field.paths || []).join(", ")));
    row.append(name);
    for (const layer of ["collect", "display", "publish"]) {
      const cell = node("td"); const toggle = node("button", "toggle");
      toggle.setAttribute("role", "switch"); toggle.setAttribute("aria-checked", String(!!field[layer]));
      toggle.setAttribute("aria-label", (field.label || field.id) + " · " + ({collect: "采集", display: "本地展示", publish: "WS 发布"})[layer]);
      toggle.disabled = ui.busyPolicy || (layer === "collect" && !!(field.captureRequired || field.capture_required || field.required));
      toggle.dataset.field = field.id; toggle.dataset.layer = layer; cell.append(toggle); row.append(cell);
    }
    const domainLabel = field.domain === 'stage_global' ? '关卡全局状态' : field.domain;
    const groupLabel = field.domain === 'stage_global' ? ({clock_reference:'主时钟引用',identity:'关卡身份',map_identity:'地图标识',runtime:'战斗运行状态',mode:'游戏模式',waves:'波次与门控',wave_enemies:'下一波敌人配置',map:'地图配置',map_runtime:'当前地块',layout:'当前布局',enemy_layout:'当前敌方布局',ally_layout:'当前我方布局'})[field.group] || field.group : field.group;
    row.append(node("td", "granularity", domainLabel + " / " + groupLabel + ((field.dependencies || field.deps || []).length ? " · 依赖 " + (field.dependencies || field.deps).join(", ") : "") + (!field.collect ? " · 未采集" : "")));
    body.append(row);
  }
  set("field-count", `${filtered.length} / ${ui.policy.fields.length} 个字段`);
  policyOrder.apply();
}

function confirmDependencyChanges(fields) {
  return new Promise(resolve => {
    const content = node('div');
    content.append(node('p', '', '以下字段依赖此采集来源，继续将一并关闭它们的采集（不会改变展示及 WS 发布开关）：'));
    const list = node('ul');
    for (const field of fields) list.append(node('li', '', `${field.label || field.id}（${field.id}）`));
    const actions = node('div', 'adb-actions');
    const cancel = node('button', 'button', '取消');
    const apply = node('button', 'button primary', '确认一并关闭');
    actions.append(cancel, apply); content.append(list, actions);
    openContent('确认关闭依赖字段', content);
    drawerCleanup = () => resolve(false);
    cancel.onclick = detailModal.close;
    apply.onclick = () => { drawerCleanup = null; detailModal.close(); resolve(true); };
  });
}

async function updatePolicy(id, layer, enabled = null) {
  const field = ui.policy.fields.find(field => field.id === id);
  if (!field || ui.busyPolicy) return;
  ui.busyPolicy = true; renderPolicy(); renderCaptureControls();
  try {
    const registry = ui.policy.fields;
    const generation = ui.policy.generation;
    const changes = policyChanges(registry, id, layer, enabled === null ? !field[layer] : enabled);
    const dependents = registry.filter(item => item.id !== id && changes[item.id]);
    if (dependents.length && !await confirmDependencyChanges(dependents)) return;
    // A concurrent policy change is rejected by the backend generation check.
    const result = await api("/api/policy", {generation, fields: changes});
    ui.policy = policyFields({...result, registry: result.registry || registry});
    const enabledCollection = layer === 'collect' && changes[id].collect;
    toast((field.label || id) + (enabledCollection
      ? " · 已开启采集。缺少数据时可重新扫描"
      : " · 策略已保存"), "success");
  } catch (error) { toast(error.message, "error"); ui.policy = policyFields(await api("/api/policy").catch(() => ui.policy)); }
  finally { ui.busyPolicy = false; renderPolicy(); render(); }
}

function command(action, params = {}, scope) {
  const scopedParams = scope === TOAST_MODE.ROGUELIKE ? {...params, eventScope:scope} : params;
  return api('/api/command', {action, params:scopedParams}, scope);
}

function download(name, payload) {
  const link = node('a');
  let url;
  try {
    url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], {type:'application/json'}));
    link.href = url;
    link.download = name + '.json';
    document.body.append(link);
    link.click();
  } catch (error) {
    void reportDiagnostic('ui.export_failed', error);
    throw new Error('文件导出失败，请重试');
  } finally {
    link.remove();
    if (url) setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

/** Keep ADB form state independent of the 100 ms telemetry refresh.
 * Discovery uses pollable backend jobs; only explicit apply switches readers.
 * The local picker belongs to this computer, not the browser upload sandbox.
 */
function openAdbDrawer() {
  const form = node("form", "adb-form");
  const path = node("input"); path.type = "text"; path.id = "adb-path"; path.value = ui.data.service?.adb?.path || "";
  const serial = node("input"); serial.type = "text"; serial.id = "adb-serial"; serial.value = ui.data.service?.adb?.serial || ""; serial.maxLength = 256;
  const paths = node("select"); paths.id = "adb-paths"; paths.setAttribute("aria-label", "探测到的 ADB 程序"); paths.hidden = true;
  const devices = node("select"); devices.id = "adb-devices"; devices.setAttribute("aria-label", "设备列表"); devices.hidden = true;
  const pathLabel = node("label", "", "ADB 可执行文件"); pathLabel.htmlFor = path.id;
  const serialLabel = node("label", "", "设备地址 / 序列号"); serialLabel.htmlFor = serial.id;
  serial.placeholder = "例如 127.0.0.1:16384；只有一个在线设备时可留空";
  const pathActions = node("div", "adb-actions");
  const deviceActions = node("div", "adb-actions");
  const browse = node("button", "button", "浏览 adb.exe…");
  const detect = node("button", "button", "自动探测运行中模拟器");
  const refresh = node("button", "button", "刷新设备地址");
  const rootButton = node("button", "button", "获取 Root");
  const current = node("button", "button", "读取当前配置");
  for (const button of [browse, detect, refresh, rootButton, current]) button.type = "button";
  pathActions.append(browse);
  deviceActions.append(detect, refresh, rootButton, current);
  const status = node("p", "adb-status");
  status.setAttribute("role", "status"); status.setAttribute("aria-live", "polite");
  const footer = node("div", "adb-actions");
  const apply = node("button", "button primary", "使用此 ADB"); apply.type = "submit";
  const cancel = node("button", "button", "取消操作"); cancel.type = "button"; cancel.disabled = true;
  footer.append(apply, cancel);
  form.append(pathLabel, path, paths, pathActions, serialLabel, serial, devices, deviceActions, status, footer);
  const controls = [path, serial, paths, devices, browse, detect, refresh, rootButton, current, apply];
  let alive = true; let busy = false; let jobId = null; let cancelRequested = false;
  const setBusy = value => { busy = value; for (const control of controls) control.disabled = value; cancel.disabled = !value; form.setAttribute("aria-busy", String(value)); };
  const cancelJob = async () => {
    cancelRequested = true;
    if (!jobId) return;
    const job = await command("adb-cancel", {id: jobId});
    if (alive) status.textContent = job.message;
  };
  paths.onchange = () => { path.value = paths.value; devices.hidden = true; status.textContent = "已选择另一个 ADB，请刷新设备地址。"; };
  devices.onchange = () => { if (devices.value) serial.value = devices.value; };
  path.oninput = () => { devices.hidden = true; };
  const showResult = result => {
    if (!result) return;
    if (result.path !== undefined) path.value = result.path;
    if (result.serial !== undefined) serial.value = result.serial;
    if (result.candidates?.length) {
      paths.replaceChildren();
      for (const item of result.candidates) {
        const option = node("option", "", `${item.process_name} → ${item.adb_path}`); option.value = item.adb_path; paths.append(option);
      }
      paths.value = result.path; paths.hidden = false;
    }
    if (result.devices) {
      const placeholder = node("option", "", "请选择设备（也可手动填写地址）"); placeholder.value = "";
      devices.replaceChildren(placeholder);
      for (const item of result.devices) {
        const state = {device: "在线", offline: "离线", unauthorized: "未授权"}[item.state] || item.state;
        const option = node("option", "", `${item.serial} · ${state}${item.description ? " · " + item.description : ""}`);
        option.value = item.serial; option.disabled = item.state !== "device"; devices.append(option);
      }
      devices.value = result.devices.some(item => item.serial === serial.value && item.state === "device") ? serial.value : "";
      devices.hidden = false;
    }
  };
  const run = async name => {
    if (busy) return;
    cancelRequested = false; setBusy(true);
    status.textContent = name === "adb-browse" ? "请在本机文件窗口中选择 adb.exe…"
      : name === "adb-root" ? "正在申请 Root（会重启 adbd，连接可能短暂中断）…"
      : "正在验证与探测，耗时取决于模拟器及 ADB 响应…";
    try {
      if (name === "adb-browse" && window.breezeDesktop?.pickAdbExecutable) {
        cancel.disabled = true;
        const selected = await window.breezeDesktop.pickAdbExecutable();
        if (alive) {
          if (selected) {
            path.value = selected;
            devices.hidden = true;
            paths.hidden = true;
          }
          status.textContent = selected ? "已选好程序，请刷新设备地址或确认使用。" : "已取消选择。";
        }
        return;
      }
      let job = await command(name, {path: path.value.trim(), serial: serial.value.trim()});
      jobId = job.id;
      if (!alive || cancelRequested) await cancelJob();
      const deadline = Date.now() + 180000;
      while (alive && ["running", "stopping"].includes(job.status)) {
        if (Date.now() >= deadline) { await cancelJob(); throw new Error("ADB 操作等待超时，已请求取消，请稍后重试"); }
        status.textContent = job.message;
        await new Promise(resolve => setTimeout(resolve, 250));
        if (alive) job = await command("adb-job", {id: jobId});
      }
      if (!alive) return;
      status.textContent = job.message;
      if (job.status === "error") throw new Error(job.message);
      if (job.status === "done") {
        showResult(job.result);
        if (name === "adb") {
          toast(job.message, job.result?.persisted === false ? "warn" : "success");
          jobId = null; detailModal.close();
        } else if (name === "adb-root") {
          toast(job.message, job.result?.adbRoot && !job.code ? "success" : "warn");
        } else if (name !== "adb-browse") toast(job.message, job.result?.devices?.some(item => item.state === "device") ? "success" : "warn");
      }
    } catch (error) {
      if (jobId) await command("adb-cancel", {id: jobId}).catch(() => {});
      if (alive) { status.textContent = error.message; toast(error.message, "error"); }
    } finally { jobId = null; if (alive) setBusy(false); }
  };
  browse.onclick = () => run("adb-browse"); detect.onclick = () => run("adb-detect"); refresh.onclick = () => run("adb-devices");
  rootButton.onclick = () => run("adb-root");
  cancel.onclick = () => cancelJob().catch(error => { if (alive) toast(error.message, "error"); });
  current.onclick = async () => { setBusy(true); try { showResult(await command("adb")); status.textContent = "已读取主程序当前配置；点击刷新设备地址以验证在线状态。"; } catch (error) { toast(error.message, "error"); } finally { if (alive) setBusy(false); } };
  form.onsubmit = event => { event.preventDefault(); run("adb"); };
  openContent("选择 ADB", form);
  drawerCleanup = () => { alive = false; if (busy) cancelJob().catch(() => {}); };
}

async function action(name) {
  let scope = TOAST_MODE.GLOBAL;
  if (name === 'garrison-enable') scope = TOAST_MODE.GARRISON;
  else if (name === 'auto-address-once' || name === 'full-refresh') scope = TOAST_MODE.OVERVIEW;
  else if (battleActions.has(name) || /^(enemy|character|rng)-/.test(name)) scope = battleScope();
  try {
    if (ui.page === 'roguelike' && !rogueMonitorSession &&
        (name === 'stage-export' || name === 'deploy-export' || name.startsWith('rng-export-'))) {
      return toast('当前没有可导出的肉鸽战斗数据', 'info', null, null, null, TOAST_MODE.ROGUELIKE);
    }
    if (name === 'capture-source') {
      const engines = ui.data.captureEngines;
      if (!engines?.source || captureSourceChanging) return;
      captureSourceChanging = true;
      renderCaptureSource(engines);
      try {
        await command('capture-source', {source: engines.source === 'pc' ? 'emulator' : 'pc'});
      } finally {
        captureSourceChanging = false;
        renderCaptureSource(ui.data.captureEngines);
      }
      return;
    }
    if (name === 'settings') return openSettings();
    if (name === 'garrison-enable') return await command('capture-engine', {engine:'garrison', key:'enabled', value:true});
    if (name === 'logs' || name === 'diagnostics') return openSettings('logs');
    if (name === "ws-check") return runWsCheck();
    if (name === "announcements") {
      return announcements.open(await readAnnouncement());
    }
    if (["guide", "api"].includes(name)) { const data = await api("/api/docs/" + name); return openContent(name === "guide" ? "使用教程" : "WS 接口说明", markdown(data.markdown)); }
    if (name === "adb") {
      if (ui.data.captureEngines?.source !== 'pc') return openAdbDrawer();
      openContent('PC端模式', byId('pc-mode-template').content.cloneNode(true));
      pcDetails = bindPcConnectionDetails(byId('pc-mode-details'), () => command('pc-redetect'));
      drawerCleanup = () => { pcDetails.close(); pcDetails = null; };
      return renderTargetStatus();
    }
    if (name.endsWith("-columns")) {
      const kind = name.startsWith("enemy") ? "enemy" : "character"; const list = node("div", "column-list");
      ui.columns[kind] ||= {};
      for (const column of ui.data.columns?.[kind] || []) { const label = node("label"); const checkbox = node("input"); checkbox.type = "checkbox"; checkbox.setAttribute("role", "switch"); checkbox.checked = ui.columns[kind][column.key] ?? column.default !== false; checkbox.onchange = () => { ui.columns[kind][column.key] = checkbox.checked; renderEntities(kind); }; label.append(checkbox, node("span", "", column.label)); list.append(label); }
      const labels = [...list.children];
      const draw = () => { list.replaceChildren(...pager.slice(labels).items); };
      const pager = createPager('可选显示字段设置', draw, 0), content = node('div');
      content.append(pager.element, list); draw();
      return openContent("可选显示字段设置", content);
    }
    if (name.endsWith("-precision")) {
      const kind = name.startsWith("enemy") ? "enemy" : "character";
      const label = node("label", "number-setting", "小数位 ");
      const input = node("input");
      input.type = "number"; input.min = "0"; input.max = "6"; input.step = "1";
      input.value = ui.precision[kind] ?? 2;
      input.onchange = async () => {
        const places = Math.max(0, Math.min(6, Math.trunc(input.valueAsNumber || 0)));
        input.value = ui.precision[kind] = places;
        renderEntities(kind);
        try { await command("precision", {kind, places}, scope); }
        catch (error) { toast(error.message, "error", null, null, null, scope); }
      };
      label.append(input);
      return openContent("小数位设置", label);
    }
    if (name.endsWith("-fit")) {
      const tableId = name.startsWith("enemy") ? "enemy-table" : "character-table";
      const fitted = tables.get(tableId)?.layout.fit();
      return toast(fitted ? "列宽已按当前页调整" : "表格尚未就绪", fitted ? "success" : "warn", null, null, null, scope);
    }
    if (name === "character-overview") return openCharacterOverview();
    if (name.startsWith("rng-export-")) {
      const result = await command('rng-export', {role:name.slice(11)}, scope);
      return download(name, result.payload);
    }
    const result = await command(name, {}, scope);
    if (result.window === 'enemy-mini') window.open('/enemy-mini/', '_blank', 'noopener');
    if (result.window === 'addressing') window.open('/addressing/', '_blank', 'noopener');
    if (result.url) window.open(result.url, "_blank", "noopener");
    if (result.payload) download("微风的工具包-" + name, result.payload);
    if (result.message) toast(result.message, "success", null, null, null, scope);
  } catch (error) { toast(error.message, "error", null, null, null, error.scope ?? scope); }
}

async function runWsCheck() {
  const fields = ui.policy.fields.filter(field => field.publish);
  const url = ui.data.service?.ws?.gameUrl;
  if (!fields.length) return toast("先选一个字段，开启 WS 发布", "warn");
  if (!url) return toast("后端未提供游戏 WebSocket 地址", "error");
  const button = byId("ws-check"); button.disabled = true;
  set("ws-check-results", "直接连接游戏端点，等待实际字段值（最多 8 秒）…");
  const results = new Map(); const received = new Set(); const errors = new Map(); let socket; let done = false; let timer;
  const finish = reason => {
    if (done) return; done = true; clearTimeout(timer); socket?.close(); button.disabled = false;
    const host = byId("ws-check-results"); host.replaceChildren(); const list = node("ul"); let passed = 0;
    const entries = fields.map(field => {
      const topic = fieldTopic(field);
      const result = !field.collect ? {status: "not_collected", text: "未采集"} : results.get(field.id) || {status: "unavailable", text: errors.get(topic) || reason || (received.has(topic) ? "主题已收到，字段未验证" : "未收到主题")};
      if (result.status === 'received') passed++;
      return {label: field.label || field.id, ...result};
    });
    const draw = () => { list.replaceChildren(); for (const entry of pager.slice(entries).items) list.append(node('li', entry.status === 'received' ? 'check-ok' : 'check-warn', `${entry.label} — ${entry.text}`)); };
    const pager = createPager('WS 自检结果', draw);
    host.append(node("strong", "", `检测结束 · ${passed} / ${fields.length} 个字段收到有效值`), pager.element, list); draw();
    toast(reason || `收到了 ${passed} / ${fields.length} 个字段的有效值`, reason ? "error" : "info");
  };
  try {
    socket = new WebSocket(url); timer = setTimeout(() => finish(""), 8000);
    socket.onopen = () => {
      const topics = Object.fromEntries([...new Set(fields.filter(field => field.collect).map(fieldTopic))].filter(topic => !["ops", "service"].includes(topic)).map(topic => [topic, {rateHz: 1, ...(["enemy_detail", "character_detail"].includes(topic) ? {scope: "all"} : {})}]));
      socket.send(JSON.stringify({type: "subscribe", requestId: "webui-field-self-check", topics}));
    };
    socket.onmessage = event => {
      let message; try { message = JSON.parse(event.data); } catch (error) {
        void reportDiagnostic('ui.request_failed', error); finish('自检响应无法读取'); return;
      }
      if (message.type === "subscription.updated") for (const [topic, value] of Object.entries(message.data?.topics || {})) if (value.error) errors.set(topic, value.error);
      if (!message.type?.endsWith(".updated") || message.type === "subscription.updated") return;
      const topic = message.type.slice(0, -8); received.add(topic);
      for (const field of fields.filter(field => fieldTopic(field) === topic)) { const result = assessField(field, message.data); if (results.get(field.id)?.status !== "received") results.set(field.id, result); }
    };
    socket.onerror = () => finish("连不上本地 WS 服务，请检查服务状态");
    socket.onclose = () => { if (!done) finish("检测期间连接关闭"); };
  } catch (error) {
    void reportDiagnostic('ui.request_failed', error);
    finish("无法打开本地 WS 连接，请检查服务地址");
  }
}

function showNotifications() {
  for (const item of readNotifications(ui.data.notifications)) {
    if (isDetailReadNotice(item)) continue;
    if (pcToastKeys.has(item.key) && ui.data.captureEngines?.source !== 'pc') continue;
    if (item.key === 'garrison-engine' && item.code === rootMissingCode && rootOfferSerial(ui.data)) {
      if (item.key) showToast.dismissKeys(key => key === item.key);
      continue;
    }
    const level = ['success','error','warn'].includes(item.semantic) ? item.semantic : item.level;
    const scope = item.scope ?? (item.modes?.length === 1 ? item.modes[0] : undefined);
    if (item.modes?.length > 1 && !scope) continue;
    toast(item.text, level, item.duration, item.title, item.key, scope);
  }
}

async function updatePolicies() {
    if (!ui.busyPolicy && !policyRequest && (!ui.policy.fields.length || (ui.data.policyGeneration !== undefined && ui.data.policyGeneration !== ui.policy.generation))) {
      policyRequest = api('/api/policy');
      try {
        ui.policy = policyFields(await policyRequest); renderPolicy(); renderCaptureControls();
        // A paused producer may send only one policy-change snapshot. Reapply
        // it after registry loading instead of waiting for another game frame.
        render(new Set(['policyGeneration']));
      }
      finally { policyRequest = null; }
    }
}

async function startLive() {
  let warned = false;
  await waitForPresentation(syncWorkbenchPage, () => {
    if (!warned) toast('工作台连接失败，正在重试', 'warn');
    warned = true;
  });
  // Bootstrap once; every page independently consumes the same accepted backend
  // snapshots. Opening a page never retires desktop or another web consumer.
  try {
    ui.data = await api('/api/state');
  } catch (error) { toast(error.message, 'error'); }
  render();
  showNotifications();
  let clockPublisher = null, relayClock = ui.data.clock ?? null;
  try {
    clockPublisher = createClockPublisher({channel:new BroadcastChannel(clockChannelName), id:crypto.randomUUID()});
    clockPublisher.update(relayClock, false);
  } catch (error) { void reportDiagnostic('ui.action_failed', error); }
  const connected = new Set();
  let miniFull = ui.data.enemies, miniFast;
  const projectMiniRoster = createEnemyRosterProjection();
  const miniRoster = () => projectMiniRoster(enemyMonitorView(miniFull), miniFast);
  try {
    enemyMiniPublisher = createEnemyMiniPublisher({
      onDetail(id) {
        const item = miniRoster()?.items?.find(row => String(row.id) === id);
        if (item) openEntityDetails('enemy', item);
      },
      readSnapshot() {
        const projection = lastEnemyProjection;
        const payload = miniRoster() || {};
        return {payload,
          columns:tables.get('enemy-table')?.columns || entityColumns('enemy', payload.items || []),
          policy:ui.policy, precision:ui.precision.enemy ?? 2, connected:connected.has('modules'),
          projectionMeta:projection?.payload.meta, projectionPrecision:projection?.precision,
          retainedRows:projection?.view.rows,
          retainedCells:retainedEnemyCells(projection),
          expiresInMs:projection?.view.expiresAt == null ? null : Math.max(0, projection.view.expiresAt - performance.now()),
        };
      },
    });
  } catch (error) { void reportDiagnostic('ui.action_failed', error); }
  // Accept/relay outside requestAnimationFrame: a background worktable may not
  // draw, but its visible log window must still receive the actual new sample.
  const publishClock = clock => {
    relayClock = clock;
    currentClockSample = connected.has('clock') ? clock : null;
    clockPublisher?.update(relayClock, connected.has('clock'));
  };
  let notificationsWhileHidden = false;
  const updates = createLatestUpdates(floatingNotes.schedule, values => {
    for (const [key, value] of Object.entries(values)) {
      if (value === null) delete ui.data[key]; else ui.data[key] = value;
    }
    const keys = new Set(Object.keys(values));
    if (document.hidden) {
      notificationsWhileHidden ||= keys.has('notifications');
      if (keys.has('garrison')) ui.garrisonCurrent = connected.has('modules');
      if (keys.has('garrison_enemies') && !connected.has('enemy-fast')) delete ui.data.garrison_enemies;
      const open = floatingNotes.isOpen;
      const has = (...topics) => topics.some(topic => keys.has(topic));
      if (ui.page === 'garrison' && has('garrison','garrison_enemies','columns')) {
        garrison.show(ui.data.columns?.enemy, ui.data.garrison, ui.garrisonCurrent, true, ui.data.garrison_enemies, open);
      }
      if (open('overview-enemies') && has('enemies','enemy_fast','enemy_skills_live','enemy_paths_live',
        'columns','captureEngines','policyGeneration')) renderEntities('enemy');
      if (open('overview-characters') && has('characters','columns','captureEngines','policyGeneration')) renderEntities('character');
      if (open('overview-deploy') && has('deploy','stage','captureEngines')) renderDeploy();
      if (open('overview-rng') && has('rng','captureEngines')) renderRng();
      if (open('overview-global') && has('clock','stage_global','stage_map','stage_units','stage_enemy_preview',
        'stage','roguelike','captureEngines','policyGeneration')) stageGlobal.draw(ui.data, keys.has('policyGeneration'));
      if (open('roguelike-overview') && has('roguelike','stage','captureEngines','policyGeneration')) {
        roguelike.draw(ui.data, modulesOnline, ui.policy.generation);
      }
      return;
    }
    if (keys.delete('garrison_enemies')) {
      if (!connected.has('enemy-fast')) delete ui.data.garrison_enemies;
      else if (ui.page === 'garrison' && ui.garrisonCurrent && connected.has('modules')
          && !keys.has('garrison') && !keys.has('columns')) {
        garrison.updateEnemies(ui.data.garrison_enemies, true);
      }
      if (!keys.size) return;
    }
    if (keys.has('enemy_fast') || keys.has('enemy_skills_live') || keys.has('enemy_paths_live')) keys.add('enemies');
    if (keys.has('enemy_buffs_live') || keys.has('enemy_global_buffs_live')) keys.add('enemy_detail');
    if (keys.has('garrison')) ui.garrisonCurrent = connected.has('modules');
    if (keys.size === 1 && keys.has('garrison_clock')) {
      if (ui.page === 'garrison' && pet.clockVisible()) renderPetClock();
      return;
    }
    if (keys.size === 1 && keys.has('clock')) {
      renderClock();
      if (ui.page === 'roguelike') stageGlobal.updateFollowers(ui.data);
      return;
    }
    render(keys);
    if (keys.has('notifications')) showNotifications();
    updatePolicies().catch(error => toast(error.message, 'error'));
  }, {sessionTopics:battleSessionTopics, onClock:publishClock, onSessionChange:clearEntityTablePaint,
    initialSession:ui.data.stage_global?.meta?.sessionId || ui.data.clock?.meta?.sessionId || null,
    initialOrder:ui.data.stage_global?.meta || ui.data.clock?.meta || null});
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) return;
    render();
    if (notificationsWhileHidden) {
      notificationsWhileHidden = false;
      showNotifications();
    }
    updatePolicies().catch(error => toast(error.message, 'error'));
  });
  const channels = ['clock', 'modules', ...(ui.data.enemyFastStream ? ['enemy-fast'] : [])];
  let acceptedCaptureSource = ui.data.captureEngines?.source;
  const sources = channels.map(channel => {
    let source, retry, closed=false;
    let enabled = channel !== 'enemy-fast' || ui.data.captureEngines?.source === 'pc';
    const status = active => {
      if (active) connected.add(channel); else connected.delete(channel);
      ui.connected = connected.has('clock') && connected.has('modules');
      if (channel === 'enemy-fast') {
        if (!active) {
          delete ui.data.enemy_fast;
          delete ui.data.garrison_enemies;
          if (ui.page === 'garrison') garrison.disconnectEnemies(true);
          for (const topic of enemyLiveFieldTopics) delete ui.data[topic];
          miniFast = null;
          enemyMiniPublisher?.publish();
          render(new Set(['enemies','enemy_detail']));
        }
        return;
      }
      if (channel === 'clock' && !active) {
        currentClockSample = null;
        currentGarrisonClockSample = null;
        if (ui.page === 'roguelike') stageGlobal.updateFollowers(ui.data);
      }
      if (channel === 'modules' && !active && ui.garrisonCurrent) {
        ui.garrisonCurrent = false;
        renderGarrisonWorkspace();
      }
      if (channel === 'modules') {
        modulesOnline = active;
        if (!active) {
          ui.adbCurrent = false;
          captureEnginesCurrent = false;
          delete ui.data.roguelike;
          delete ui.data.stage_enemy_preview;
          for (const topic of monitoredAttributeTopics) staleAttributeTopics.add(topic);
          render(new Set([...monitoredAttributeTopics, 'roguelike', 'stage_enemy_preview']));
        }
        renderTargetStatus();
        enemyMiniPublisher?.publish();
      }
      operations.update(modulesOnline, ui.data.captureEngines, ui.data.service, ui.data.garrison);
      renderClock();
      renderEntityDetails();
      if (channel === 'clock' && !active) clockPublisher?.update(relayClock, false);
    };
    const receive = event => {
      try {
        const message = JSON.parse(event.data);
        if (!connected.has(channel) && source.readyState === EventSource.OPEN && typeof message?.topic === 'string') status(true);
        const clockReplay = channel === 'clock' && connected.has(channel)
          && ((message?.topic === 'clock' && currentClockSample === null)
            || (message?.topic === 'garrison_clock' && currentGarrisonClockSample === null));
        // A new SSE connection replays the current slot, which can have the
        // same sequence as the last accepted snapshot in a paused scene.
        const allowReplay = channel === 'modules' && connected.has('modules')
          && (staleAttributeTopics.has(message?.topic) || (!ui.garrisonCurrent && message?.topic === 'garrison')
            || (!ui.adbCurrent && message?.topic === 'service')
            || (!ui.data.roguelike && message?.topic === 'roguelike')
             || (!ui.data.stage_enemy_preview && message?.topic === 'stage_enemy_preview')
            || (!captureEnginesCurrent && message?.topic === 'captureEngines'));
        const fastReplay = channel === 'enemy-fast' && connected.has(channel)
          && (message.topic === 'garrison_enemies' ? !ui.data.garrison_enemies : miniFast == null);
        const accepted = updates.receive(channel, message, {allowReplay: allowReplay || clockReplay || fastReplay});
        if (accepted && channel === 'clock' && message.topic === 'garrison_clock') {
          currentGarrisonClockSample = connected.has('clock') ? message.data : null;
        }
        if (accepted && message.topic === 'captureEngines' && acceptedCaptureSource !== message.data?.source) {
          acceptedCaptureSource = message.data?.source;
          clearEntityTablePaint();
        }
        if (accepted && message.topic === 'enemies') {
          miniFull = message.data;
          enemyMiniPublisher?.publish();
        }
        if (accepted && message.topic === 'enemy_fast') {
          miniFast = message.data;
          enemyMiniPublisher?.publish();
        }
        if (accepted && ['clock','stage_global','stage_map','stage_units'].includes(message.topic)) {
          const session = message.data?.meta?.sessionId;
          if (typeof session === 'string' && miniFull?.meta?.sessionId && miniFull.meta.sessionId !== session) {
            miniFull = {items:[], meta:{sessionId:session, policyGeneration:ui.policy.generation,
              collectionState:'waiting', reason:'session_changed'}};
            miniFast = null;
            enemyMiniPublisher?.publish();
          }
        }
        if (accepted && channel === 'modules' && connected.has(channel)) staleAttributeTopics.delete(message.topic);
        if (accepted && channel === 'modules' && message.topic === 'service') ui.adbCurrent = connected.has(channel);
        if (accepted && channel === 'modules' && message.topic === 'captureEngines') captureEnginesCurrent = connected.has(channel);
      }
      catch (error) {
        void reportDiagnostic('ui.request_failed', error);
        status(false);
      }
    };
    function connect() {
      if (closed || !enabled) return;
      source = new EventSource('/api/stream/' + channel+'?client='+encodeURIComponent(presentationClient));
      source.onopen = () => status(true);
      source.onmessage = receive;
      source.onerror = () => {
        status(false);
        // HTTP 409/503 makes EventSource terminal, unlike a dropped socket.
        // Retry one connection at a time while the owner watcher can retire us.
        if (source?.readyState === 2 && !closed && enabled) {
          source.close(); clearTimeout(retry); retry=setTimeout(connect,2000);
        }
      };
    }
    if (channel === 'enemy-fast') setEnemyFastStream = value => {
      if (value === enabled) return;
      enabled = value;
      if (enabled) connect();
      else {
        clearTimeout(retry);
        source?.close();
        source = null;
        status(false);
      }
    };
    connect();
    return {close(){closed=true;clearTimeout(retry);source?.close();}};
  });
  // A small heartbeat releases stale web detail demand after an abandoned
  // tab. Transport failures do not retire healthy desktop or web consumers.
  let heartbeatPending=false;
  const watchTimer = setInterval(() => {
    if (heartbeatPending) return;
    heartbeatPending=true;
    syncWorkbenchPage()
      .catch(()=>{}).finally(()=>{heartbeatPending=false;});
  }, 2000);
  window.addEventListener('pagehide', () => {
    clearEntityTablePaint();
    clearInterval(watchTimer);
    operations.destroy();
    sources.forEach(source => source.close());
    clockPublisher?.close();
    enemyMiniPublisher?.close();
    stageGlobal.destroy();
    garrison.destroy();
  }, {once: true});
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
}

for (const input of document.querySelectorAll('[data-capture-field]')) input.onchange = () => updatePolicy(input.dataset.captureField, 'collect', input.checked);

async function handleWorkspaceClick(event) {
  const page = event.target.closest("[data-page]"); if (page) return requestPage(page.dataset.page);
  const tab = event.target.closest('[data-settings-view]'); if (tab) return selectSettingsView(tab.dataset.settingsView);
  const field = event.target.closest("[data-field]"); if (field) return updatePolicy(field.dataset.field, field.dataset.layer);
  const detail = event.target.closest("[data-detail-kind]");
  const history = event.target.closest('[data-history-entity]');
  if (history) {
    const item = battleModuleTopic('enemies')?.items?.find(item => String(item.id) === history.dataset.historyEntity);
    if (!isDepartedEnemy(item)) return toast('本局记录已更新，请重新选择', 'warn');
    // A frozen projected snapshot is inspectable without subscribing to detail
    // or dereferencing a recycled address. Keep its original session/frame tags.
    openEntityDetails('enemy',item,true);
    return;
  }
  if (detail) { const kind = detail.dataset.detailKind; const item = entitySnapshot(kind)?.items?.find(item => String(item.id) === detail.dataset.entity); openEntityDetails(kind,item); return; }
  const button = event.target.closest("[data-action]"); if (button) action(button.dataset.action);
}
document.addEventListener("click", handleWorkspaceClick);
byId("field-search").oninput = renderPolicy;
byId("hide-departed").onchange = () => renderEntities("enemy"); byId("show-tokens").onchange = () => renderEntities("character");
byId('departed-filter').onchange = () => renderDeparted(battleModuleTopic('enemies') || {});
byId('departed-enemies').addEventListener('toggle', () => renderDeparted(battleModuleTopic('enemies') || {}));
byId("ws-toggle").onchange = async event => { event.target.disabled = true; try { const result = await command("ws-toggle", {enabled: event.target.checked}); toast(result.message || "WS 服务配置已更新", "success"); } catch (error) { toast(error.message, "error"); event.target.checked = !event.target.checked; } finally { event.target.disabled = false; } };
byId("rng-count").onchange = async event => { const count = Math.max(1, Math.min(500, Math.round(Number(event.target.value)) || 18)); event.target.value = count; try { await command("rng-count", {count}); } catch (error) { toast(error.message, "error"); } };
const toastExamples = {
  info: '新的设置已保存。',
  warn: '对象已更新，请重新选择。',
  error: '请求失败，请检查连接后重试。'
};
for (const button of document.querySelectorAll('[data-toast-preview]')) {
  const level = button.dataset.toastPreview;
  button.onclick = () => toast(toastExamples[level], level, null, '提示预览');
}
byId("toast-enabled").onchange = async event => { try { await command("setting", {section: "toast", key: "enabled", value: event.target.checked}); } catch (error) { event.target.checked = !event.target.checked; toast(error.message, "error"); } };
for (const input of document.querySelectorAll("[data-duration]")) input.onchange = async () => { const value = Math.max(10, Math.min(120000, input.value === "" ? Number(input.defaultValue) : Math.round(Number(input.value)))); input.value = value; try { await command("setting", {section: "toast", key: "duration_ms", value: {[input.dataset.duration]: value}}); } catch (error) { toast(error.message, "error"); } };
for (const input of document.querySelectorAll("[data-setting]")) input.onchange = async () => { input.disabled = true; try { await command("setting", {section: input.dataset.setting, key: input.dataset.key, value: input.checked}); } catch (error) { input.checked = !input.checked; toast(error.message, "error"); } finally { input.disabled = false; } };
for (const input of document.querySelectorAll('[data-engine]')) input.onchange = async () => {
  const value = input.checked;
  input.dataset.saving = 'true';
  input.disabled = true;
  try {
    await command('capture-engine', {engine: input.dataset.engine, key: input.dataset.engineKey, value});
  } catch (error) {
    input.checked = !value;
    toast(error.message, 'error');
  } finally {
    delete input.dataset.saving;
    input.disabled = false;
  }
};
async function saveProtocolTool(value) {
  const source = ui.data.captureEngines?.source;
  if (!toolsForSource(source).includes(value) || pendingTools.has(source)) return;
  const previous = ui.data.captureEngines?.protocol_tool;
  pendingTools.set(source, value);
  offerAdbRoot(ui.data);
  renderSettings(ui.data);
  try {
    await command('capture-engine', {engine:'protocol', key:'tool', value, source});
    if (ui.data.captureEngines?.source === source && ui.data.captureEngines.protocol_tool === previous) {
      ui.data.captureEngines = {...ui.data.captureEngines, protocol_tool:value};
    }
    toast('已切换到' + protocolTools[value], 'success');
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    pendingTools.delete(source);
    renderSettings(ui.data);
  }
}
for (const input of document.querySelectorAll('[data-protocol-tool]')) input.onchange = () => {
  if (input.checked) void saveProtocolTool(input.value);
};
const inActiveWorkspace = element => {
  const page = element.closest('.page');
  return !page || page.id === 'page-' + ui.page;
};
for (const slot of document.querySelectorAll(".index-note")) slot.addEventListener("toggle", () => {
  if (!inActiveWorkspace(slot)) return;
  if (slot.id === 'overview-enemies' && !slot.open) resetEnemyRefresh();
  render();
});
for (const block of document.querySelectorAll(".raw-block")) {
  block.addEventListener("toggle", () => { if (block.open && inActiveWorkspace(block)) render(); });
}
document.addEventListener("keydown", event => {
  // 确认弹窗自己处理 ESC；不要让同一个按键顺带关掉下层抽屉/迷你窗。
  if (confirmOpen() || document.querySelector('dialog[open]')) return;
  if (event.key === "Escape") pet.close(true);
});
pet.onClockOpen = renderPetClock;
if (pet.clockVisible()) renderPetClock();
const operations = createOperationsDrawer(document, () => currentClockSample);
const logs = createLogs({command, toast,
  visible: operations.logsVisible,
});
const initialView = new URLSearchParams(location.search).get('view');
window.breezeDesktop?.onWorkspaceClose?.(() => stageGlobal.prepareClose());
if (initialView === 'logs') {
  // Keep old bookmarked log links, but do not start the full worktable streams.
  location.replace(new URL('/logs.html', location.href).href);
} else {
  ui.policy = policyFields(await api("/api/policy").catch(error => { toast(error.message, "error"); return ui.policy; })); renderPolicy(); void startLive().catch(error => {
    void reportDiagnostic('ui.action_failed', error);
    toast('工作台连接失败，请刷新重试', 'error');
  });
  if (initialView === 'garrison' || initialView === 'roguelike') showPage(initialView);
  if (window.breezeDesktop) void announcements.openAtStartup(readAnnouncement);
}
