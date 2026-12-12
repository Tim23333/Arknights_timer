import {protocolFailure, protocolLabel} from '../protocol.mjs';
import {failureText, reportDiagnostic, requestJson, RequestFailure} from '../../../shared/api/diagnostics.mjs';
import {createBossDetail} from './bossDetail.mjs';
import {roundLabel, schemas} from './fields.mjs';
import {adaptLiveReport, display, hasBossResult, historySummary, lastRoundNumber, openReport,
  overviewRows, phaseLabel, reportBattle, roundEntries, roundMatrix} from './report.mjs';
import {assistRows, waveRows} from './report.mjs';
import {miniDetails} from './details.mjs';
import {choices, element, reportTable, roundMatrixTable} from './tables.mjs';
import {downloadArchive, exportArchiveBlob, readShopIdentities} from '../archiveQueries.mjs';
import {download, reportImage} from './files.mjs';
import {exampleReport} from './preview.mjs';

import {importReportFile} from './archiveFile.mjs';
import {createSettlementFallbackLog} from './settlementFallbackLog.mjs';
const maxHistory = 16;
const offlineLabels = new Map([[2, '断联'], [3, '已退出']]); // MISS_CONN, QUIT
const liveStatistics = ['hp_costs', 'leaks', 'leak_minimums', 'assists', 'boss_hp', 'boss_official', 'boss_damage', 'boss_uplink'];

function hasLiveStatistics(report) {
  return Boolean(report.settlement) || Object.values(report.rounds).some(round =>
    liveStatistics.some(field => typeof round[field] === 'number'
      || (round[field] && Object.keys(round[field]).length > 0)));
}

export function createGarrisonAnalytics(host, {preview = false, showHistory:showShop, onSource, strategyImage = () => ''} = {}) {
  const doc = host.ownerDocument;
  const get = name => host.querySelector('#beta-' + name) ?? doc.getElementById('beta-' + name);
  const tabs = [...host.querySelectorAll('.beta-tabs [role="tab"]')];
  const tableState = new Map();
  const desktop = doc.defaultView?.breezeDesktop;
  let workspaceVisible = true;
  let miniChannel, miniShown = false, lastMini = '', removeMiniListener;
  const history = new Map();
  let archivedRows = [], openedArchive = null;
  let historyRequest = 0, archiveRequest = 0;
  let live = null, source = null, serial = 0, active = 'rounds', started = false;
  let liveSession = null, liveState = 'waiting';
  let captureMeta;
  const fallbackLogs = new Map();
  function fallbackLog(value) {
    if (preview || !value) return undefined;
    const session = value.captureSessionId;
    const validSession = /^[0-9a-f]{32}$/.test(session ?? '') ? session : undefined;
    const key = validSession ?? source;
    const logFallback = fallbackLogs.get(key) ?? createSettlementFallbackLog(validSession);
    fallbackLogs.delete(key);
    fallbackLogs.set(key, logFallback);
    if (fallbackLogs.size > maxHistory + 2) fallbackLogs.delete(fallbackLogs.keys().next().value);
    return logFallback;
  }
  let cachedOverview = null, cachedReport = null;
  let drawMatrix, cachedMatrix, matrixReport, matrixLimit;
  const roundHost = get('rounds-table-host');
  let expandedRound = null, expandedSession = null;
  const detailRow = element(doc, 'tr');
  detailRow.className = 'beta-round-detail-row';
  detailRow.setAttribute('data-table-detail', '');
  detailRow.id = 'beta-expanded-round';
  const detailCell = element(doc, 'td');
  detailRow.append(detailCell);
  const standardDetail = element(doc,'div'), bossDetail = element(doc,'div');
  bossDetail.className = 'beta-boss-spread';
  detailCell.append(standardDetail,bossDetail);
  let highlightedSeat;
  function setBossSeat(round, seat) {
    const button = roundHost.querySelector(`.beta-boss-seat[data-round="${round}"][data-boss-seat="${seat}"]`);
    if (button === highlightedSeat) return;
    highlightedSeat?.removeAttribute('aria-pressed');
    button?.setAttribute('aria-pressed','true');
    highlightedSeat = button;
  }
  const drawBoss = createBossDetail(bossDetail,setBossSeat);
  let pickedSeat = null, identityKey = '', rosterRows = null;
  function loadBossRoster(value, round) {
    const row = value.rounds?.[round];
    if (!row || !(row.boss_protocol_rank?.length || row.boss_official?.length || row.boss_uplink_rows?.length)) return value;
    if (value.shopHistory || preview || (source && !source.startsWith('archive-'))) return value;
    const session = value.captureSessionId;
    if (!/^[0-9a-f]{32}$/.test(session ?? '')) return value;
    const version = value.shopHistoryRef?.token;
    const key = [session,version,source,round,source ? null : value.capture?.round].join('/');
    if (key !== identityKey) {
      identityKey = key;
      rosterRows = null;
      // A current Boss instance may only have its character ID in an earlier hand snapshot.
      void readShopIdentities(value,round).then(rows => {
        if (identityKey !== key) return;
        rosterRows = rows;
        render();
      }).catch(error => {
        if (identityKey === key) void reportDiagnostic('ui.request_failed',error);
      });
    }
    return rosterRows ? {...value,shopIdentityEvidence:rosterRows} : value;
  }
  function detailTable(key, title) {
    const section = element(doc, 'section');
    section.append(element(doc, 'h4', title));
    const scroll = element(doc, 'div');
    scroll.id = 'beta-inline-' + key + '-host';
    scroll.className = 'table-scroll';
    section.append(scroll);
    standardDetail.append(section);
    return reportTable(scroll, schemas[key], title);
  }
  let drawWaves, drawAssists, leakFilter, unlocatedCount;
  const makeDetailControls = () => {
    const label = element(doc, 'label');
    label.className = 'check';
    leakFilter = element(doc, 'input');
    leakFilter.type = 'checkbox';
    leakFilter.setAttribute('role','switch');
    leakFilter.onchange = render;
    label.append(leakFilter, doc.createTextNode('只看已确认漏怪'));
    unlocatedCount = element(doc, 'span');
    const bar = element(doc, 'div');
    bar.className = 'module-toolbar';
    bar.append(label, unlocatedCount);
    standardDetail.append(bar);
  };
  function renderRoundDetail(value, columns) {
    const session = source ?? liveSession ?? (preview ? 'preview' : null);
    if (session !== expandedSession) expandedRound = null;
    expandedSession = session;
    let selected;
    for (const button of roundHost.querySelectorAll('.beta-round-disclosure')) {
      const open = Number(button.dataset.round) === expandedRound;
      if (button.getAttribute('aria-expanded') !== String(open)) button.setAttribute('aria-expanded', String(open));
      if (open) {
        selected = button;
        button.setAttribute('aria-controls', detailRow.id);
      } else if (button.hasAttribute('aria-controls')) button.removeAttribute('aria-controls');
    }
    if (!selected || selected.disabled) {
      detailRow.remove();
      if (!rosterRows) identityKey='';
      setBossSeat(null,null);
      return;
    }
    const tr = selected.closest('tr');
    if (tr.nextElementSibling !== detailRow) tr.after(detailRow);
    detailCell.colSpan = columns.length;
    const isBoss = Boolean(cachedMatrix?.rows.find(row => row.round===expandedRound)?.boss);
    standardDetail.hidden = isBoss;
    bossDetail.hidden = !isBoss;
    if (isBoss) {
      const players = columns.filter(column => column.key.startsWith('seat')).map(column => Number(column.key.slice(4)));
      drawBoss(loadBossRoster(value,expandedRound),expandedRound,players,pickedSeat,session ?? value?.captureSessionId);
      pickedSeat = null;
      return;
    }
    setBossSeat(null,null);
    if (!leakFilter) makeDetailControls();
    drawWaves ??= detailTable('waves', '出怪批次与漏怪');
    drawAssists ??= detailTable('assists', '协防击杀归属');
    const wave = value?.rounds?.[expandedRound]?.wave_power;
    const unlocated = Array.isArray(wave?.rows)
      ? wave.rows.filter(item => item?.action === -2 && Number.isSafeInteger(item.leaked) && item.leaked > 0)
        .reduce((sum, item) => sum + item.leaked, 0) : 0;
    unlocatedCount.textContent = unlocated ? '已观测但未定位批次 · ' + unlocated : '';
    drawWaves(waveRows(value, expandedRound, leakFilter.checked));
    drawAssists(assistRows(value, expandedRound, fallbackLog(value)));
  }
  roundHost.addEventListener('click', event => {
    const button = event.target.closest('.beta-round-disclosure,.beta-boss-seat');
    if (!button) return;
    const round = Number(button.dataset.round);
    pickedSeat = button.dataset.bossSeat ? Number(button.dataset.bossSeat) : null;
    expandedRound = !pickedSeat && expandedRound === round ? null : round;
    render();
  });
  let liveRoundLimit = 0, playerScene = null;
  const message = (value, error = false) => {
    const target = get('report-message');
    target.hidden = !value;
    target.textContent = value;
    target.toggleAttribute('data-error', error);
  };
  const report = () => history.get(source)?.report ?? (openedArchive?.id === source ? openedArchive.report : null)
    ?? (preview ? exampleReport : live);
  const overview = value => {
    if (value !== cachedReport || !cachedOverview) {
      cachedReport = value;
      cachedOverview = overviewRows(value, fallbackLog(value));
    }
    return cachedOverview;
  };

  function table(key, label, options) {
    if (!tableState.has(key)) {
      tableState.set(key, reportTable(get(key + '-table-host'), schemas[key], label, options));
    }
    return tableState.get(key);
  }

  function select(name, focus = false) {
    active = name;
    for (const tab of tabs) {
      const chosen = tab.id === 'beta-tab-' + name;
      tab.setAttribute('aria-selected', String(chosen));
      tab.classList.toggle('primary', chosen);
      tab.tabIndex = chosen ? 0 : -1;
      get(tab.id.replace('beta-tab-','')).hidden = !chosen;
      if (chosen && focus) tab.focus();
    }
    render();
    if (name === 'history' && !preview) void refreshHistory();
  }

  function renderRounds(value) {
    drawMatrix ??= roundMatrixTable(get('rounds-table-host'));
    const limit = value && value === live ? liveRoundLimit : 0;
    if (!cachedMatrix || value !== matrixReport || limit !== matrixLimit) {
      matrixReport = value;
      matrixLimit = limit;
      cachedMatrix = roundMatrix(value, limit, fallbackLog(value));
    }
    const scene = !source && (preview || playerScene?.session === value?.captureSessionId) ? playerScene : null;
    const columns = cachedMatrix.columns.map(column => {
      if (column.key === 'round') return column;
      const seat = Number(column.key.slice(4));
      const player = scene?.players?.find(item => item.id === seat);
      const hp = player?.hp ?? value?.hp?.[seat];
      const eliminated = value?.eliminated?.[seat];
      const offline = offlineLabels.get(player?.connectionCode);
      const status = Number.isInteger(eliminated) && eliminated > 0 ? '已阵亡' : offline ?? column.stateLabel;
      const ready = scene && scene.frame == null && !scene.settlement && typeof player?.ready === 'boolean'
        ? (player.ready ? '已准备' : '未准备') : '—';
      const details = [['生命', display(hp)], ['在线状态', offline ?? display(player?.connection)], ['是否准备', ready]];
      return {...column, player:{strategy:player?.strategyName, details, status, observed:scene?.observer === seat,
        bandId:player?.bandId, image:player?.bandId ? strategyImage(player.bandId) : ''}};
    });
    const activeReport = !source && (preview ? !scene?.settlement : ['current', 'old', 'phase'].includes(liveState));
    const currentRound = activeReport ? (preview ? scene?.round : value?.capture?.round) : null;
    // Keep the historical highlight separate from the live round used to project player status.
    const reviewRound = !activeReport && hasBossResult(value?.rounds?.[14]) ? 14 : null;
    drawMatrix(cachedMatrix.rows, columns, currentRound, reviewRound);
    renderRoundDetail(value, columns);
  }

  function renderHistory() {
    const rows = [...history.values(), ...archivedRows].sort((a,b) => b.mtime - a.mtime);
    const selection = choices(get('history-selection'), [['','选择对局'],...rows.map(row => [row.id,row.file])]);
    get('history-open').disabled = !selection;
    table('history','历史对局',{rowOpen:row => showHistory(row.id)})(rows);
  }

  async function refreshHistory() {
    if (preview) return;
    const request = ++historyRequest;
    try {
      const {reports} = await requestJson('/api/garrison/reports', {}, '战报目录不可读');
      if (request !== historyRequest) return;
      archivedRows = reports.filter(row => /^[0-9a-f]{32}$/.test(row.id)).map(row => ({
        ...row, archiveId: row.id, id: 'archive-' + row.id,
        time: new Date(row.mtime).toLocaleString('zh-CN'),
        progress: row.round ? '第 ' + row.round + ' 回合 · ' + phaseLabel(row.phase) : '—',
        players: row.players.join('、'),
        leaks: row.leakBound || row.leakPartial ? '—' : display(row.leaks),
        file: row.id + '.json',
      }));
      if (active === 'history') renderHistory();
    } catch (error) {
      if (request === historyRequest) void reportDiagnostic('ui.request_failed', error);
      if (request === historyRequest && active === 'history') message('读取本地战报历史失败', true);
    }
  }

  async function showHistory(id) {
    const request = ++archiveRequest;
    if (!history.has(id)) {
      const record = archivedRows.find(row => row.id === id);
      if (!record) return;
      try {
        const response = await fetch('/api/garrison/reports/' + record.archiveId);
        if (!response.ok) throw new RequestFailure('战报不可读', response.status);
        const value = openReport(await response.text());
        if (request !== archiveRequest) return;
        openedArchive = {id, report: value};
      } catch (error) {
        if (request === archiveRequest) {
          void reportDiagnostic('ui.request_failed', error);
          message('读取战报失败', true);
        }
        return;
      }
    }
    source = id;
    message('');
    select('rounds');
  }

  function renderMini(value) {
    if (!miniShown) return;
    const round = value?.capture?.round ?? roundEntries(value).at(-1)?.[0];
    const mini = miniDetails(value,round,overview(value));
    const phase = value?.rounds?.[round]?.phase;
    const title = (round ? '第 ' + round + ' 回合 · ' + phaseLabel(phase) : '等待对局数据')
      + (mini.alert ? ' · ' + mini.alert : '');
    const snapshot = {title, mini, source:get('report-source').textContent};
    const signature = JSON.stringify(snapshot);
    if (lastMini !== signature) {
      lastMini = signature;
      miniChannel?.postMessage(snapshot);
    }
  }

  function render() {
    if (!workspaceVisible) {
      if (miniShown) renderMini(report());
      return;
    }
    const value = report();
    onSource?.(source ? value : null, Boolean(source && openedArchive?.id === source),source);
    const controls = [get('report-export'),get('report-image')];
    const mode = source ? (openedArchive?.id === source ? 'archive' : 'imported') : preview ? 'example' : liveState;
    const label = {
      imported: '已导入的对局', archive: '本地战报', example: '示例数据',
      waiting: protocolLabel(captureMeta?.reason) === '—' ? '等待进入卫戍对局' : protocolLabel(captureMeta.reason),
      disabled: '卫戍引擎已关闭', unavailable: '卫戍采集暂不可用',
      current: '微风的工具包 · 实时战报', ended: '最近一局 · 已结束',
      old: '微风的工具包 · 最后有效样本 · 旧', phase: '实时阶段 · 等待战报统计',
      interrupted: '最近一次采样 · 已中断',
    }[mode];
    const sampleCoverage = mode === 'old' ? '当前保留同一回合的上一次有效样本。' : '';
    const captureFailure = !source && !preview && protocolFailure(captureMeta?.reason, captureMeta?.code);
    const coverage = [...new Set([sampleCoverage, captureFailure,
      protocolFailure(value?.capture?.protocol_status, value?.capture?.protocol_code)].filter(Boolean))].join(' ');
    const labelNode = get('report-source'), coverageMessage = get('report-coverage');
    const hideSource = ['phase', 'current', 'ended', 'interrupted'].includes(mode);
    get('report-enable').hidden = mode !== 'disabled';
    if (labelNode.hidden !== hideSource) labelNode.hidden = hideSource;
    if (labelNode.textContent !== label) labelNode.textContent = label;
    const hideCoverage = mode === 'interrupted' || !coverage;
    if (coverageMessage.hidden !== hideCoverage) coverageMessage.hidden = hideCoverage;
    if (coverageMessage.textContent !== (coverage ?? '')) coverageMessage.textContent = coverage ?? '';
    controls.forEach(button => { button.disabled = !roundEntries(value).length; });
    get('report-live').disabled = !source;
    renderMini(value);
    if (!host.open) return;
    ({rounds:renderRounds, history:renderHistory})[active](value);
  }

  async function importReports(event) {
    const input = event.currentTarget;
    const files = [...input.files];
    input.value = '';
    if (!files.length) return;
    const request = ++archiveRequest;
    let loaded = 0, failed = 0;
    for (const file of files.slice(0,maxHistory)) {
      try {
        const value = await importReportFile(file);
        if (request !== archiveRequest) return;
        const id = String(++serial);
        const time = file.lastModified ? new Date(file.lastModified).toLocaleString('zh-CN') : '';
        if (history.size === maxHistory) history.delete(history.keys().next().value);
        history.set(id, {id, mtime:file.lastModified, report:value, ...historySummary(value,file.name,time)});
        source = id;
        loaded += 1;
      } catch (error) {
        if (request !== archiveRequest) return;
        void reportDiagnostic('ui.action_failed', error);
        failed += 1;
      }
    }
    if (loaded && request === archiveRequest) select('rounds');
    const skipped = failed + Math.max(0,files.length-maxHistory);
    if (request === archiveRequest) message('已导入 ' + loaded + ' 份' + (skipped ? '，跳过 ' + skipped + ' 份无效或超限记录' : ''), Boolean(skipped));
  }

  function bind() {
    if (started) return;
    started = true;
    if (desktop?.miniWindow) {
      const button = get('popout'), toggle = get('passthrough');
      button.hidden = false;
      try {
        miniChannel = new BroadcastChannel('breeze.garrison.mini');
      } catch (error) {
        void reportDiagnostic('ui.action_failed', error);
        button.disabled = true;
        button.title = '当前环境不支持独立简报';
      }
      let lastPassthrough = false;
      function apply(state) {
        lastPassthrough = state.passthrough;
        miniShown = state.open;
        get('passthrough-label').hidden = !state.open;
        toggle.checked = state.passthrough;
        if (!miniShown) lastMini = '';
        else renderMini(report());
      }
      const action = async operation => {
        try {
          apply(await desktop.miniWindow(operation));
        } catch {
          // Electron records native IPC failures with their operation and source location.
          toggle.checked = lastPassthrough;
          message('简报窗口操作失败，请重试', true);
        }
      };
      if (miniChannel) miniChannel.onmessage = event => {
        if (event.data === 'ready') { lastMini = ''; void action('status'); }
      };
      removeMiniListener = desktop.onMiniState(apply);
      button.onclick = () => action('open');
      toggle.onchange = () => action(toggle.checked ? 'ignore' : 'interact');
      void action('status');
    }
    tabs.forEach((tab, index) => {
      const name = tab.id.replace('beta-tab-','');
      tab.onclick = () => select(name);
      tab.onkeydown = event => {
        const next = {ArrowLeft:(index+tabs.length-1)%tabs.length, ArrowRight:(index+1)%tabs.length,
          Home:0, End:tabs.length-1}[event.key];
        if (next !== undefined) {
          event.preventDefault();
          select(tabs[next].id.replace('beta-tab-',''), true);
        }
      };
    });
    get('history-selection').onchange = render;
    get('history-refresh').onclick = () => { renderHistory(); void refreshHistory(); };
    get('history-open').onclick = () => showHistory(get('history-selection').value);
    get('report-input').onchange = importReports;
    get('report-live').onclick = () => { ++archiveRequest; source = null; message(''); select('rounds'); };
    get('shop-history').onclick = () => showShop(report(), !preview && (!source || openedArchive?.id === source));
    const exportButton = get('report-export');
    exportButton.onclick = async () => {
      exportButton.disabled = true;
      try {
        const value = report();
        const local = !preview && (!source || openedArchive?.id === source);
        if (local && /^[0-9a-f]{32}$/.test(value?.captureSessionId ?? '') && !value.shopHistory) {
          if (await downloadArchive(doc,value)) message('已导出卫戍战报');
          return;
        }
        const blob = await exportArchiveBlob(value,false);
        download(doc,blob,'微风的工具包-卫戍战报.json');
        if (value.shopHistoryStatus === 'unavailable') message('已导出战报，商店明细不可读', true);
      } catch (error) {
        void reportDiagnostic('ui.export_failed', error, 'garrison');
        const detail = error instanceof RequestFailure ? failureText(error,'导出失败，请重新读取当前记录')
          : '导出失败，请重新读取当前记录';
        message(detail, true);
      } finally {exportButton.disabled = false;}
    };
    get('report-image').onclick = async () => {
      try {
        const value = report();
        const image = await reportImage(doc, value, fallbackLog(value));
        download(doc, image, '微风的工具包-卫戍战报.png');
      } catch (error) {
        void reportDiagnostic('ui.export_failed', error);
        message('无法生成战报图片', true);
      }
    };
    host.ontoggle = () => render();
  }

  return {
    setActive(visible) { workspaceVisible = visible; },
    miniOpen: () => miniShown,
    closeMini() { miniChannel?.close(); removeMiniListener?.(); },
    update(snapshot, scene = null, visible = true) {
      workspaceVisible = visible;
      bind();
      captureMeta = snapshot?.meta;
      const next = adaptLiveReport(snapshot);
      const sameRound = liveSession && snapshot?.captureSessionId === liveSession
        && live?.capture?.round === snapshot.round;
      if (!next && sameRound && snapshot.status === 'old') {
        liveState = 'old';
      } else {
        const battle = reportBattle(snapshot);
        const forecast = next ? lastRoundNumber(battle?.enemyPlan?.rounds) : 0;
        liveRoundLimit = next?.captureSessionId && next.captureSessionId === live?.captureSessionId
          ? Math.max(liveRoundLimit, forecast) : forecast;
        liveSession = next?.captureSessionId;
        live = next;
        const stale = snapshot?.status === 'old' || snapshot?.fieldStates?.betaReport?.collectionState === 'last_known';
        liveState = !live ? (['disabled', 'unavailable'].includes(snapshot?.status) ? snapshot.status : 'waiting')
          : battle !== snapshot ? (battle.finished === false ? 'interrupted' : 'ended')
          : live !== snapshot.betaReport || !hasLiveStatistics(live) ? 'phase'
          : stale ? 'old' : 'current';
      }
      playerScene = scene;
      render();
    },
  };
}
