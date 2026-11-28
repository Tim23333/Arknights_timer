const pcCheckLifetimeMs = 8000;
const pcChecks = new Map([
  ['waiting_game', ['offline', '等待 Arknights.exe 启动']],
  ['waiting_connection', ['pending', '已检测到 Arknights.exe，等待游戏建立连接']],
  ['connected', ['online', '已核实 Arknights.exe 的 TCP 连接']],
  ['ambiguous_target', ['pending', '游戏进程或连接归属不唯一，等待重新核查']],
  ['discovery_unavailable', ['offline', '暂时无法读取系统进程或连接信息，将自动重试']],
]);

export function targetStatus(engines, service, {adbCurrent, pcCurrent, now = Date.now()}) {
  if (engines?.garrison_pc_only !== true) {
    const presence = adbCurrent ? service?.adb?.presence : null;
    const caption = presence === 'device' ? '已连接'
      : ['offline', 'absent'].includes(presence) ? '未连接' : '连接尚未确认';
    return {label:'选择 ADB', tone:presence === 'device' ? 'online' : 'offline', caption:'ADB ' + caption};
  }
  const label = '选择PC端';
  const check = pcCurrent ? engines.pc_check : null;
  if (check?.state === 'disabled') return {label, tone:'idle', caption:'PC 端核查已关闭'};
  if (!check || !pcChecks.has(check.state)) return {label, tone:'pending', caption:'等待 PC 客户端核查结果'};
  const checked = check.checked_at_ms;
  if (!Number.isSafeInteger(checked) || checked <= 0 || checked > now || now - checked >= pcCheckLifetimeMs) {
    return {label, tone:'pending', caption:'PC 核查结果已失效，等待重新检测'};
  }
  const [tone, caption] = pcChecks.get(check.state);
  return {label, tone, caption, expiresAt:checked + pcCheckLifetimeMs};
}

export function createPcReconnect(send, redraw) {
  let pending = null;
  let error = '';
  function reset() {
    if (pending) clearTimeout(pending.timer);
    pending = null;
    error = '';
  }
  return {
    get busy() { return pending !== null; },
    get error() { return error; },
    reset,
    observe(revision) {
      if (pending?.revision != null && Number.isSafeInteger(revision) && revision >= pending.revision) reset();
    },
    async run() {
      if (pending) return;
      error = '';
      const request = {revision:null, timer:setTimeout(() => {
        reset();
        error = '等待核验结果超时，请重试。';
        redraw();
      }, 15000)};
      pending = request;
      redraw();
      try {
        const reply = await send();
        if (pending !== request) return;
        if (reply?.accepted !== true || !Number.isSafeInteger(reply.revision) || reply.revision < 1) {
          throw new Error('未能确认核验请求，请重试。');
        }
        request.revision = reply.revision;
      } catch (failure) {
        if (pending !== request) return;
        reset();
        error = failure.message || '核验请求失败，请重试。';
      }
      redraw();
    },
  };
}
