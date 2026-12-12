import {failureText,RequestFailure,requestJson} from '../api/diagnostics.mjs';
import {confirmAction} from './confirmDialog.mjs';

const labels = {
  'user-media':'用户媒体', 'recoverable-cache':'可重建缓存', 'user-settings':'用户设置', 'user-export':'用户导出',
  'battle-archive':'战报归档', diagnostics:'诊断日志', 'plugin-data':'插件数据', 'installed-resource':'已安装资源',
  'user-workspace':'用户工作区', 'desktop-profile':'桌面资料',
  art:'用户媒体', backgrounds:'背景图', cache:'可重建缓存', config:'用户设置', exports:'用户导出',
  garrison:'卫戍归档', logs:'诊断日志', pet:'小微风数据', plugins:'插件数据',
  resource_versions:'已安装资源', storage:'用户工作区', desktop_profile:'桌面资料',
};
const sizes = ['B','KiB','MiB','GiB','TiB'];
const number = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:1});
function size(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  const unit = bytes ? Math.min(sizes.length - 1,Math.floor(Math.log(bytes) / Math.log(1024))) : 0;
  return number.format(bytes / 1024 ** Math.max(0,unit)) + ' ' + sizes[Math.max(0,unit)];
}

export function bindStorageSettings(section,{feedback,onVersionRemoved,desktop} = {}) {
  const doc = section.ownerDocument;
  const get = name => section.querySelector(`[data-storage-${name}]`);
  const status = get('status'), refreshButton = get('refresh'), maintain = get('maintain');
  const versions = get('versions');
  const openDirectory = get('open-directory'), migrate = get('migrate');
  let busy = false, statusAvailable = false;

  function node(tag,value) {
    const element = doc.createElement(tag);
    if (value !== undefined) element.textContent = value;
    return element;
  }

  function disabled() {
    refreshButton.disabled = busy;
    maintain.disabled = busy || !statusAvailable;
    openDirectory.disabled = migrate.disabled = busy;
    for (const button of versions.querySelectorAll('button')) {
      button.disabled = busy || !button.dataset.removable || !statusAvailable;
    }
  }

  function render(result) {
    if (result?.schema !== 1 || !Array.isArray(result.categories) || !Array.isArray(result.versions) ||
        !result.versions.every(version => typeof version?.id === 'string' && /^[a-f0-9]{64}$/.test(version.id))) {
      throw Error('存储状态格式无效');
    }
    get('free').textContent = size(result.freeBytes);
    get('reserved').textContent = size(result.reservedBytes);
    get('failures').textContent = result.pendingFailures ?? '—';
    get('health').textContent = result.archive?.message || (result.archive?.healthy === true
      ? '正常' : result.archive?.healthy === false ? '需要检查' : '尚未核验');
    get('categories').replaceChildren(...result.categories.filter(row => get('desktop-row').hidden ||
      (row.id !== 'desktop_profile' && row.id !== 'desktop-profile')).map(row => {
      const item = node('tr'), label = node('th',row.label || labels[row.id] || row.id);
      label.scope = 'row';
      if (row.id === 'storage' && row.bytes >= 512 * 1024 * 1024) {
        label.append(node('small','工作区已达 512 MiB，可导出并整理预设'));
      }
      item.append(label,node('td',size(row.bytes)),node('td',size(row.reclaimableBytes)),node('td',size(row.protectedBytes)));
      return item;
    }));
    versions.replaceChildren(...result.versions.map(version => {
      const row = node('li'), name = node('p',version.label || version.id.slice(0,12));
      name.title = version.id;
      if (version.reason) name.append(node('small',version.reason));
      const remove = node('button','移除');
      remove.type = 'button';
      remove.className = 'button';
      remove.setAttribute('aria-label',`移除资源版本 ${version.id.slice(0,12)}`);
      if (version.removable === true) remove.dataset.removable = version.id;
      remove.addEventListener('click',() => void removeVersion(version));
      row.append(name,remove);
      return row;
    }));
    if (!result.versions.length) versions.append(node('li','暂无已安装资源版本'));
    statusAvailable = true;
  }

  async function read() {
    const [result,host] = await Promise.allSettled([
      requestJson('/api/storage/status',{cache:'no-store'},'无法读取存储状态'),
      desktop?.dataTools('storage-details'),
    ]);
    const {profile,retained,current,pending} = host.status === 'fulfilled' ? host.value ?? {} : {};
    get('root-row').hidden = !current;
    get('pending-row').hidden = !pending;
    get('root').textContent = current ?? '—';
    get('pending').textContent = pending ?? '—';
    openDirectory.hidden = migrate.hidden = !current;
    get('desktop-row').hidden = !profile;
    get('retained-row').hidden = !retained;
    if (profile) {
      get('desktop').textContent = `缓存 ${size(profile.cacheBytes)}，其他资料 ${size(profile.profileBytes)}`;
      get('desktop').title = profile.path;
    }
    if (retained) {
      get('retained').textContent = `上次迁移保留 ${size(retained.bytes)}`;
      get('retained').title = retained.path;
    }
    if (result.status === 'rejected') throw result.reason;
    render(result.value);
  }

  async function run(action,label,working = '正在读取存储状态…',{preserveCatalog = false} = {}) {
    if (busy) return;
    busy = true;
    status.textContent = working;
    disabled();
    try {
      status.textContent = await action() || '';
      feedback?.recovered(label);
    } catch (error) {
      if (!preserveCatalog) statusAvailable = false;
      status.textContent = failureText(error,label);
      feedback?.fail(label,'ui.action_failed',error,feedback.scope?.());
    } finally {
      busy = false;
      disabled();
    }
  }

  const post = (route,data) => requestJson(route,{method:'POST',mode:'same-origin',redirect:'error',
    signal:AbortSignal.timeout(300000),headers:{'Content-Type':'application/json'},body:JSON.stringify(data)},'存储操作失败');
  async function hostAction(action, fallback) {
    // Older desktop bridges still return the same successful value. Use a
    // fixed message if a rejected IPC call has no structured public response.
    let result;
    try {result = await desktop.dataTools(action,true);}
    catch (error) {throw new Error(fallback,{cause:error});}
    if (result?.ok === false) throw new RequestFailure(result.error || fallback,0,result.code);
    return result;
  }
  const refresh = () => run(read,'无法读取存储状态');
  async function removeVersion(version) {
    if (busy || version.removable !== true) return;
    await run(async () => {
      const approved = await confirmAction({title:'移除资源版本',message:`移除资源版本 ${version.id.slice(0,12)}？`,
        confirmLabel:'移除',restoreFocus:true});
      if (!approved) return;
      status.textContent = '正在移除资源版本…';
      await post('/api/resources/remove',{id:version.id});
      onVersionRemoved?.();
      await read();
      return '资源版本已移除';
    },'资源版本移除失败','');
  }
  refreshButton.addEventListener('click',refresh);
  openDirectory.addEventListener('click',() => void run(() => hostAction('open','无法打开数据目录'),
    '无法打开数据目录','',{preserveCatalog:true}));
  migrate.addEventListener('click',() => void run(async () => {
    const destination = await hostAction('migrate','无法安排数据迁移');
    if (!destination) return;
    get('pending-row').hidden = false;
    get('pending').textContent = destination;
    return '已安排迁移，重启工具包后开始复制';
  },'无法安排数据迁移','',{preserveCatalog:true}));
  maintain.addEventListener('click',() => void run(async () => {
    const outcome = await post('/api/storage/maintain',{});
    await read();
    return Number.isFinite(outcome?.reclaimedBytes) ? `已回收 ${size(outcome.reclaimedBytes)}` : '安全回收已完成';
  },'安全回收失败','正在安全回收…'));
  disabled();
  return refresh;
}
