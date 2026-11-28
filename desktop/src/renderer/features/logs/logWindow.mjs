import {observePageErrors, reportDiagnostic, requestJson} from '../../shared/api/diagnostics.mjs';
import {createLogs} from './logs.mjs';
import {createToastStack} from '../../shared/components/toastStack.mjs';
import {clockChannelName, createClockReceiver} from '../../shared/api/clockRelay.mjs';
import {formatClock, formatValue} from '../../shared/data/model.mjs';
import {initializeColumnPreferences} from '../../shared/components/columnPreferences.mjs';

await initializeColumnPreferences();

// This entry owns only log controls and the mandatory game clock. Opening a
// log window must not duplicate any SSE subscriptions: several full
// worktables can exhaust a browser's per-origin HTTP/1.1 connection pool and
// leave ordinary log requests waiting behind long-lived streams.
const get = id => document.getElementById(id);
function set(id, text) {
  const element = get(id);
  if (element.textContent !== text) element.textContent = text;
}
function request(path, body) {
  return requestJson(path, body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {});
}
const showToast = createToastStack(get('toast-stack'));
function toast(message, level = 'info') {
  showToast({message, level, duration:level === 'error' ? 7000 : 2500});
}
observePageErrors(window, message => toast(message, "error"));
const logs = createLogs({command:(action, params) => request('/api/command', {action, params}), toast, visible:() => true});
function renderSharedClock({clock:value, connected, status}) {
  const clock = value || {};
  set('clock-time', formatClock(clock.gameTime));
  set('clock-frame', '逻辑帧 ' + formatValue(clock.fixedFrame));
  const active = status === 'shared' && connected;
  set('clock-source', status === 'waiting' ? '等待同源主工作台共享时钟'
    : ['主工作台共享', active && clock.connected ? '已连接' : '最后已知值', clock.clockSource || '—', clock.message || ''].join(' · '));
  get('clock-time').classList.toggle('source-unavailable', !active || !clock.connected);
  set('transport-status', status === 'waiting'
    ? '尚未收到主工作台时钟；请保持同一浏览器、同一地址的主工作台打开。日志可独立使用。'
    : status === 'lost' ? '未收到主工作台共享更新；时钟为最后已知值，日志可独立使用。'
    : !connected ? '主工作台的时钟通道未连接；显示最后已知值，日志可独立使用。' : '');
}
let receiver = null;
try {
  receiver = createClockReceiver({channel:new BroadcastChannel(clockChannelName), id:crypto.randomUUID(), onChange:renderSharedClock});
} catch (error) {
  void reportDiagnostic('ui.action_failed', error);
  get('clock-source').textContent = '窗口时钟共享不可用';
  get('transport-status').textContent = '当前浏览器不支持窗口时钟共享；日志可独立使用，不另建时钟连接。';
}
window.addEventListener('pagehide', () => { receiver?.close(); }, {once:true});
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
// Log reads start immediately, not behind this optional full-state bootstrap.
// It is fetched once solely for shared test-mode/session metadata, not polled.
request('/api/state').then(state => logs.metadata(state.service?.logs)).catch(error => {
  get('log-mode').textContent = '实时诊断日志（运行信息暂不可用）'; toast(error.message, 'warn');
});
