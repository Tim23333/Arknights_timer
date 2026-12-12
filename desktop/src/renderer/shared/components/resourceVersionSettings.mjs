import {failureText, reportDiagnostic, requestJson, withDiagnosticCode} from '../api/diagnostics.mjs';

const route = '/api/resources';
const groups = {
  'map-visuals':'地图视觉', levels:'关卡与路线', 'game-data':'游戏资料表',
  'game-images':'游戏图像', simulation:'离线模拟',
};
const shortId = id => id?.slice(0,12) || '—';
function versionStatus(next, action = '') {
  const problem = typeof next.problem === 'string' && next.problem
    ? withDiagnosticCode(next.problem,next.problemCode) : '';
  return [action, problem].filter(Boolean).join('。');
}

export function bindResourceVersionSettings(section, feedback) {
  if (!section) return () => {};
  const element = key => section.querySelector(`[data-resource-${key}]`);
  const select = element('select'), enable = element('enable'), rollback = element('rollback');
  const upload = element('import'), file = element('file'), status = element('status');
  let state = {}, busy = false;

  function buttons() {
    upload.disabled = busy;
    select.disabled = busy || !select.options.length;
    enable.disabled = busy || !select.value || select.value === (state.pending || state.active);
    rollback.disabled = busy || !state.previous || state.previous === state.active || state.previous === state.pending;
  }

  function render(next) {
    if (!Array.isArray(next?.installed) || next.installed.some(id => typeof id !== 'string')) {
      throw Error('资源版本目录格式无效');
    }
    state = next;
    const current = next.manifest;
    const game = current?.game;
    element('game').textContent = game ? [game.region,game.clientVersion,game.resVersion].join(' / ') : '未登记';
    const active = element('active');
    active.textContent = current ? `修订 ${current.revision} · ${shortId(next.active)}` : '内置兼容模式';
    active.title = next.active || '';
    element('pending').textContent = shortId(next.pending);
    element('pending').title = next.pending || '';
    const previous = select.value;
    select.replaceChildren(...next.installed.map(id => {
      const option = section.ownerDocument.createElement('option');
      option.value = id;
      option.textContent = shortId(id) + (id === next.bundled ? ' · 内置' : '')
        + (id === next.active ? ' · 当前' : '') + (id === next.pending ? ' · 待启用' : '');
      return option;
    }));
    if (next.installed.includes(previous)) select.value = previous;
    else if (next.pending || next.active) select.value = next.pending || next.active;
    element('packs').replaceChildren(...Object.entries(current?.packs ?? {}).map(([name,pack]) => {
      const row = section.ownerDocument.createElement('li');
      const entries = Object.values(pack.files);
      const size = (entries.reduce((sum,item) => sum + item.bytes,0) / 1048576).toFixed(2);
      const revision = pack.dataVersion || pack.revision?.slice(0,12) || '';
      row.textContent = `${groups[name] ?? name} · ${entries.length} 项 · ${size} MiB${revision ? ' · ' + revision : ''}`;
      return row;
    }));
    buttons();
  }

  async function run(operation, label) {
    if (busy) return;
    busy = true;
    buttons();
    try {
      await operation();
      if (label) feedback?.recovered(label);
    } catch (error) {
      status.textContent = failureText(error,label || '无法读取资源版本');
      if (label && feedback) feedback.fail(label,'ui.action_failed',error);
      else void reportDiagnostic('ui.asset_unavailable',error);
    }
    finally {busy = false;buttons();}
  }

  const read = () => requestJson(route + '/versions',{},'无法读取资源版本');
  const refresh = () => run(async () => {
    const next = await read();
    render(next);
    status.textContent = versionStatus(next, next.pending && !next.problem ? '待启用资源将在下次启动时校验并加载' : '');
  });
  const queue = id => run(async () => {
    const next = await requestJson(route + '/activate',{method:'POST',signal:AbortSignal.timeout(300000),
      headers:{'Content-Type':'application/json'},body:JSON.stringify({id})},'无法安排资源切换');
    render(next);
    status.textContent = versionStatus(next, next.pending ? '已安排切换，重启工具包后生效' : '已取消待启用版本');
  },'资源切换失败');
  section.addEventListener('toggle',() => {if (section.open) void refresh();});
  select.addEventListener('change',buttons);
  enable.addEventListener('click',() => void queue(select.value));
  rollback.addEventListener('click',() => void queue(state.previous));
  upload.addEventListener('click',() => file.click());
  file.addEventListener('change',() => {
    const archive = file.files[0];
    file.value = '';
    if (!archive) return;
    void run(async () => {
      status.textContent = '正在导入并校验资源包…';
      const {id} = await requestJson(route + '/install',{method:'POST',
        headers:{'Content-Type':'application/octet-stream'},body:archive,
        signal:AbortSignal.timeout(300000)},'资源包导入失败');
      let next;
      try {
        next = await read();
        render(next);
      }
      catch (error) {
        void reportDiagnostic('ui.asset_unavailable',error);
        status.textContent = '资源包已安装，重新打开本栏可刷新目录。' + failureText(error,'目录暂不可用');
        return;
      }
      select.value = id;
      status.textContent = versionStatus(next, '资源包已安装，可以安排下次启动启用');
    },'资源包导入失败');
  });
  buttons();
  return refresh;
}
