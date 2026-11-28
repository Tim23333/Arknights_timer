import {protocolStateText} from '../../features/garrison/protocol.mjs';

const modeLabels = {paused: '游戏已暂停', running: '正在采集', mixed: '含暂停或状态切换', unknown: '游戏状态未知'};
const garrisonLabels = {active: '正在采集', old: '保留旧样本', disabled: '已关闭',
  locating: '正在寻址', waiting: '等待卫戍关卡', unavailable: '采集不可用'};
const valueText = (value, suffix) => Number.isFinite(value) ? value.toFixed(1) + suffix : '—';
const frameText = frame => Number.isInteger(frame) ? 'F' + frame : '—';

export function createOperationsDrawer(document) {
  const find = id => document.getElementById(id);
  const dialog = find('settings-dialog');
  const metrics = find('operations-metrics');
  const logs = find('operations-logs');
  const set = (key, value) => {
    const element = find('operations-' + key);
    if (element.textContent !== value) element.textContent = value;
  };
  let current = {};

  function render() {
    if (!dialog.open || metrics.hidden) return;
    const {connected, engines, service, garrison} = current;
    const sample = connected ? service?.captureMetrics : null;
    set('status', !connected ? '后端连接断开' : engines?.general_enabled === false ? '已关闭'
      : sample ? modeLabels[sample.mode] ?? '正在采集' : '等待有效统计窗口');
    set('effective', valueText(sample?.effectiveHz, ' 帧/秒'));
    set('sample', valueText(sample?.sampleHz, ' Hz'));
    set('rejected', valueText(sample?.guardRejectedPercent, '%'));
    set('window', sample ? sample.seconds.toFixed(1) + ' 秒 · ' + sample.rounds + ' 轮' : '等待统计窗口');
    set('frame', frameText(sample?.latestAcceptedFrame));
    set('latency', valueText(sample?.meanLoopMs, ' ms'));
    set('io', valueText(sample?.meanReadMs, ' ms'));

    const view = connected ? garrison : null;
    const combat = view?.status === 'active' && [4, 5, 6, 104].includes(view.phase) ? service?.garrisonMetrics : null;
    set('garrison-effective', valueText(combat?.effectiveHz, ' 帧/秒'));
    set('garrison-sample', valueText(combat?.sampleHz, ' Hz'));
    const host = engines?.protocol_tool === 'safe' || engines?.garrison_pc_only === true;
    set('garrison-status', !connected ? '后端连接断开' : host ? protocolStateText(engines)
      : garrisonLabels[view?.status] ?? '等待卫戍引擎');
    set('garrison-phase', view?.phaseLabel || '—');
    set('garrison-frame', frameText(view?.battleEnemies?.sourceFrame));
    set('garrison-source', view?.fieldStates?.battleEnemies?.collectionState === 'last_known'
      ? '最后有效样本 · 旧' : view?.battleEnemies ? '同帧样本' : '');
  }

  return {
    render,
    update(connected, engines, service, garrison) {
      current = {connected, engines, service, garrison};
      render();
    },
    logsVisible: () => dialog.open && !logs.hidden,
  };
}
