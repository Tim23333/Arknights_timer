import {protocolStateText, sceneDiagnosticRows, sceneStatusText} from '../../features/garrison/protocol.mjs';
import {reportDiagnostic, requestJson} from '../api/diagnostics.mjs';
import {createOperationsTrend, gapLabel, historySeconds, rateOf, rateText} from './operationsTrend.mjs';
import {createOperationsComparison} from './operationsComparison.mjs';

const sources = {
  general:{key:'general', name:'通用', metric:'有效新帧产出率', axis:'有效新帧/运行秒', unit:'帧/秒', color:'#835735'},
  device:{key:'device', name:'卫戍设备', metric:'战时有效新帧产出率', axis:'战时有效新帧/观测秒', unit:'帧/秒', color:'#3c6970'},
  protocol:{key:'protocol', name:'卫戍协议', metric:'消息吞吐', axis:'已接收业务消息/秒', unit:'条/秒', color:'#3c6970'},
};
const ages = seconds => seconds < 1 ? '刚刚' : seconds < 60 ? Math.floor(seconds) + ' 秒前'
  : Math.floor(seconds / 60) + ' 分钟前';

export function sourceRows(engines, garrison, history, now, connected, clock) {
  const result = [];
  function add(key, fallback) {
    const points = history?.series[key] || [];
    const last = points.at(-1);
    const deviceInPrep = key === 'device' && last?.mode === 'combat' &&
      Number.isInteger(garrison?.phase) && ![4,5,6,104].includes(garrison.phase);
    const hostWaiting = key === 'protocol' && engines.protocol_status && engines.protocol_status !== 'capturing';
    const deviceWaiting = key === 'device' && garrison?.status && garrison.status !== 'active';
    const fresh = connected && !deviceInPrep && !deviceWaiting && !hostWaiting && last && now >= last.measuredAt && now - last.measuredAt <= 6;
    const p = fresh ? last : null;
    const lane = sources[key];
    let status = fallback;
    if (p?.mode === 'paused') status = '已暂停';
    else if (p?.mode === 'preparation') status = '战备中';
    else if (p?.mode === 'settlement') status = '结算中';
    else if (p?.mode === 'waiting') status = '等待对局';
    else if (p?.mode === 'unknown') status = '状态待确认';
    else if (p?.mode === 'finished') status = '对局已结束';
    else if (p?.mode === 'gap') status = '观测中断';
    else if (rateOf(p, key) !== null) status = key === 'protocol' ? '监听中' : key === 'device' ? '战斗中' : '采集中';
    else if (p && ['running','combat','listening'].includes(p.mode)) status = '统计中';
    let scene;
    if (key === 'protocol' && engines.source === 'pc' && engines.protocol_tool === 'enhanced' && connected) {
      scene = garrison?.meta?.captureMode === 'enhanced' ? garrison.meta : undefined;
      status += ' · ' + sceneStatusText(scene?.sceneStatus);
    }
    const protocolLabel = key === 'protocol' ? (points.findLast(p => p.metricLabel)?.metricLabel || '已解码业务消息') : null;
    const axis = protocolLabel ? protocolLabel + '/秒' : lane.axis;
    const code = key === 'device' ? garrison?.meta?.code : key === 'protocol' ? engines.protocol_code : null;
    result.push({...lane, code, scene, name:key === 'protocol' ? (engines.source === 'pc' ? '卫戍 PC' : '卫戍模拟器') : lane.name,
      axis, metric:protocolLabel || lane.metric, points, last, current:p, status:connected ? status : '后端连接中断'});
  }
  const pc = engines?.source === 'pc' && engines.pc_capture;
  if (engines?.general_enabled && !pc) add('general', clock?.connected ? '统计中' : '等待对局');
  if (engines?.general_enabled && pc) {
    const status = engines.pc_capture;
    const clockCurrent = connected && clock?.connected && clock.meta?.captureSource === 'pc'
      && clock.meta.collectionState === 'current';
    const rate = clockCurrent ? status?.metrics?.clock_publish?.uniqueFrameHz : null;
    result.push({key:'pc', name:'PC 通用', metric:'时钟新帧发布率', unit:'帧/秒',
      points:[], code:status?.code, pc:status,
      current:Number.isFinite(rate) ? {mode:'running', effectiveHz:rate} : null,
      status:connected ? status?.message || '等待 PC 客户端状态' : '后端连接中断'});
  }
  if (engines?.garrison_enabled) {
    if (engines.source === 'pc' || engines.protocol_tool === 'safe') {
      const rejoining = garrison?.status === 'waiting' && garrison.lastBattle?.finished === false &&
        ['waiting_match','waiting_connection','connected'].includes(engines.protocol_status);
      add('protocol', rejoining ? '上次采集中断 · 等待重连' : protocolStateText(engines) || '等待监听');
    } else {
      const status = {old:'观测中断', locating:'正在寻址', unavailable:'采集不可用'};
      const reason = {engine_missing:'缺少卫戍引擎', scene_finished:'对局已结束',
        device_not_running:'等待模拟器启动'}[garrison?.meta?.reason];
      add('device', garrison?.status === 'active' ? garrison.phaseLabel || '统计中' : reason || status[garrison?.status] || '等待对局');
    }
  }
  return result;
}

function detailsFor(lane, now) {
  const p = lane.current;
  const facts = [];
  const add = (label, value, suffix = '') => {
    if (Number.isFinite(value)) facts.push([label, rateText(value) + suffix]);
  };
  if (lane.code) facts.push(['采集状态码',lane.code]);
  if (lane.scene) facts.push(...sceneDiagnosticRows(lane.scene));
  if (lane.pc) {
    const {lastAcceptedFrame, failedScopes, metrics} = lane.pc;
    if (Number.isInteger(lastAcceptedFrame)) facts.push(['通用采集最近有效帧','F' + lastAcceptedFrame]);
    add('时钟读取耗时 P95', metrics?.clock_poll?.p95Ms, ' ms');
    add('时钟读取成功率', metrics?.clock_poll?.attempts > 0
      ? 100 * metrics.clock_poll.accepted / metrics.clock_poll.attempts : null, '%');
    for (const [scope, failure] of Object.entries(failedScopes ?? {})) facts.push([scope,failure.code]);
  }
  if (p && p.mode !== 'gap') {
    add('本窗观测时长', p.seconds, ' 秒');
    if (lane.key === 'protocol') {
      add('本窗消息', p.messages, ' 条');
      if (p.catchUp) facts.push(['接收情况','该窗口包含补收消息']);
    } else {
      add('本窗新帧', p.newFrames, ' 帧');
      add('完成采集轮数', p.rounds, ' 轮'); add('重复帧', p.duplicateFrames);
      add('迟到帧', p.lateFrames); add('发生重试', p.retryRounds, ' 轮');
      add('重试挽回', p.recoveredRounds, ' 轮'); add('最终失败', p.failedRounds, ' 轮');
      if (Number.isInteger(p.latestAcceptedFrame)) facts.push(['最近有效帧','F' + p.latestAcceptedFrame]);
      if (Number.isFinite(p.p95LoopMs)) add('整轮耗时 P95', p.p95LoopMs, ' ms');
      else if (Number.isInteger(p.rounds)) facts.push(['整轮耗时 P95', '本窗 ' + p.rounds + ' 轮 · 无估计值']);
      add('平均设备读取耗时', p.meanReadMs, ' ms');
      add('设备读取样本', p.ioRounds, ' 轮');
    }
  }
  let count = 0, covered = 0;
  for (const point of lane.points) {
    if (rateOf(point, lane.key) === null || !(point.seconds > 0) || point.measuredAt - point.seconds < now - historySeconds) continue;
    const events = lane.key === 'protocol' ? point.messages : point.newFrames;
    if (!Number.isFinite(events)) continue;
    count += events; covered += point.seconds;
  }
  if (covered) facts.push(['近 5 分钟完整窗口', rateText(count / covered) + ' ' + lane.unit + ' · 覆盖 ' + rateText(covered) + ' 秒']);
  const lastGap = lane.points.findLast(point => point.mode === 'gap');
  if (lastGap && now - lastGap.measuredAt <= historySeconds) {
    facts.push(['最近中断', ages(Math.max(0, now - lastGap.measuredAt)) + ' · ' + gapLabel(lastGap.reason)]);
    const resumed = lane.points.find(point => point.measuredAt > lastGap.measuredAt && rateOf(point, lane.key) !== null);
    if (resumed) facts.push(['恢复观测', ages(Math.max(0, now - (resumed.measuredAt - resumed.seconds)))]);
  }
  return facts.length ? facts : [['观测状态',lane.status]];
}

function validHistory(history, sessionId) {
  return history && typeof history.sessionId === 'string' && (!sessionId || sessionId === history.sessionId)
    && Number.isSafeInteger(history.revision) && history.revision >= 0 && Number.isFinite(history.now)
    && Object.keys(sources).every(key => {
      const points = history.series?.[key];
      return Array.isArray(points) && points.every((p,i) => p && typeof p.segmentId === 'string'
        && typeof p.mode === 'string' && Number.isFinite(p.measuredAt) && p.measuredAt <= history.now
        && (i === 0 || p.measuredAt >= points[i-1].measuredAt)
        && (p.mode === 'gap' || (Number.isFinite(p.seconds) && p.seconds >= 0)));
    });
}

export function createOperationsDrawer(document, readClock = () => null, load = (signal) => requestJson('/api/operations/metrics', {signal})) {
  const find = id => document.getElementById(id);
  const dialog = find('settings-dialog'), panel = find('operations-metrics'), logs = find('operations-logs');
  const dashboard = find('operations-dashboard'), empty = find('operations-empty'), details = find('operations-detail');
  const error = find('operations-fetch-error'), plot = find('operations-plot');
  const trend = createOperationsTrend(plot, find('operations-canvas'), find('operations-cursor'));
  const comparison = createOperationsComparison(find('operations-comparison'));
  const win = document.defaultView;
  let current = {}, snapshot, receivedAt = 0, visible = false, flight, lastRequestKey, errorAt = 0;
  let tick, lastDraw, lastRows, lastFacts, wasConnected, session, requestedAt = 0;
  function element(tag, text) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function draw() {
    const now = snapshot ? snapshot.now + (win.performance.now() - receivedAt) / 1000 : 0;
    const lanes = sourceRows(current.engines, current.garrison, snapshot, now, current.connected, readClock());
    const rows = lanes.map(lane => {
      const rate = rateOf(lane.current, lane.key), seen = lane.last?.mode === 'gap'
        ? lane.points.findLast(point => point.segmentId === lane.last.segmentId && Number.isFinite(point.lastNewAt))?.lastNewAt
        : lane.last?.lastNewAt;
      const age = Number.isFinite(seen) && now >= seen ? ages(now - seen) : '—';
      return [lane.name,lane.status,lane.metric,
        rate === null ? '—' : rateText(rate) + ' ' + lane.unit,
        (lane.key === 'protocol' ? '最近消息 ' : '最近新帧 ') + age];
    });
    empty.hidden = rows.length > 0; dashboard.hidden = !empty.hidden;
    if (!rows.length) {
      empty.textContent = !current.connected ? '等待后端连接' : current.engines ? '采集引擎已关闭' : '等待读取引擎状态';
      trend.hide(); comparison.hide(); return;
    }
    const rowKey = JSON.stringify(rows);
    if (rowKey !== lastRows) {
      lastRows = rowKey;
      find('operations-sources').replaceChildren(...rows.map(([name, status, metric, value, age]) => {
        const row = element('div'); row.className = 'operations-source';
        const h = element('h3', name + ' · '); h.append(element('span',status)); row.append(h);
        if (metric) {
          const p = element('p',metric + ' '); p.append(element('strong',value)); row.append(p,element('small',age));
        }
        return row;
      }));
    }
    const historicalLanes = lanes.filter(lane => lane.key !== 'pc');
    plot.closest('figure').hidden = historicalLanes.length === 0;
    if (historicalLanes.length) trend.show(now, historicalLanes);
    else trend.hide();
    comparison.show(now, historicalLanes);
    if (!details.open) return;
    const sections = lanes.map(lane => [lane.name, detailsFor(lane, now)]);
    if (snapshot && snapshot.sessionId === current.service?.operationsSessionId && Number.isSafeInteger(snapshot.revision) && Number.isSafeInteger(current.service?.operationsRevision)) {
      const received = current.service.operationsRevision;
      const versions = [['模块流已接收',String(received)], ['趋势已应用',String(snapshot.revision)]];
      if (received > snapshot.revision && current.connected) versions.push(['显示状态','界面待更新']);
      sections.push(['当前窗口',versions]);
    }
    const factKey = JSON.stringify(sections);
    if (factKey === lastFacts) return;
    lastFacts = factKey;
    find('operations-diagnostic-rows').replaceChildren(...sections.map(([name, facts]) => {
      const section = element('section'); section.className = 'operations-diagnostics';
      const dl = element('dl');
      for (const [label,text] of facts) dl.append(element('dt',label),element('dd',text));
      section.append(element('h4',name),dl); return section;
    }));
  }

  function abort() { flight?.abort(); flight = null; }
  function stop() {
    visible = false; abort(); win.clearInterval(tick); tick = null; lastRequestKey = null; lastDraw = null; trend.hide(); comparison.hide();
  }
  function render(force = false) {
    if (!dialog.open || panel.hidden || document.hidden) { if (visible) stop(); return; }
    const opening = !visible;
    if (opening) {
      visible = true;
      tick = win.setInterval(() => render(),1000);
    }
    const {connected, service, engines, garrison} = current;
    const id = service?.operationsSessionId;
    if (id !== session || connected !== wasConnected) {
      abort(); lastRequestKey = null; error.hidden = true; errorAt = 0;
      if (session !== id || connected) snapshot = null;
      session = id; wasConnected = connected;
    }
    const key = String(service?.operationsRevision ?? '') + ':' + String(id ?? '');
    const elapsed = win.performance.now() - requestedAt;
    const retryDue = !error.hidden && win.performance.now() - errorAt >= 10000;
    // A history read can already include the revision that SSE delivers next.
    const covered = snapshot?.sessionId === id && Number.isSafeInteger(service?.operationsRevision)
      && snapshot?.revision >= service.operationsRevision;
    const changed = error.hidden && !covered && key !== lastRequestKey && elapsed >= 700;
    if (connected && !flight && (lastRequestKey === null || lastRequestKey === undefined || force === true || retryDue || changed)) {
      lastRequestKey = key;
      requestedAt = win.performance.now();
      const controller = new AbortController(); flight = controller;
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]);
      load(signal).then(history => {
        if (flight !== controller) return;
        if (!validHistory(history,id)) throw new Error('指标历史格式错误');
        snapshot = history; receivedAt = win.performance.now(); lastDraw = null; error.hidden = true;
      }).catch(reason => {
        if (flight !== controller) return;
        void reportDiagnostic('ui.request_failed', reason);
        errorAt = win.performance.now(); error.hidden = false;
      }).finally(() => {
        if (flight === controller) { flight = null; render(); }
      });
    }
    const drawKey = [connected, session, service?.operationsRevision, engines?.general_enabled, engines?.garrison_enabled,
      engines?.source, engines?.protocol_status, engines?.protocol_tool, engines?.pc_capture?.state,
      garrison?.phase, garrison?.status, garrison?.meta?.captureMode, garrison?.meta?.sceneStatus,
      garrison?.meta?.sceneCode, JSON.stringify(garrison?.meta?.sceneIssues),
      details.open, Math.floor(win.performance.now() / 1000)].join('|');
    if (opening || drawKey !== lastDraw || force === true) { lastDraw = drawKey; draw(); }
  }
  const retry = () => render(true);
  const visibility = () => render();
  details.addEventListener('toggle', visibility);
  document.addEventListener('visibilitychange', visibility);
  dialog.addEventListener('close', visibility);
  error.querySelector('button').addEventListener('click', retry);
  return {
    render,
    update(connected, engines, service, garrison) { current = {connected, engines, service, garrison}; render(); },
    logsVisible: () => dialog.open && !logs.hidden,
    destroy() {
      stop(); trend.destroy(); comparison.destroy();
      document.removeEventListener('visibilitychange', visibility);
      dialog.removeEventListener('close', visibility); details.removeEventListener('toggle', visibility);
      error.querySelector('button').removeEventListener('click', retry);
    },
  };
}
