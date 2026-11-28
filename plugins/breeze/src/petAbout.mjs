/* About panel adapted from dsh-whale-widget 0.4.2 (MIT). */
const sourceRepo = 'https://github.com/MeteorNOX/DeepSeek-Balance-Whale-Widget';
const timelineRepo = 'https://github.com/Tim23333/Arknights_timer';

function element(tag, classes, label) {
  const node = document.createElement(tag);
  node.className = classes;
  if (label !== undefined) node.textContent = label;
  if (tag === 'button') node.type = 'button';
  return node;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch {
    const field = document.createElement('textarea');
    const previous = document.activeElement;
    field.value = text;
    field.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
    document.body.append(field);
    try {
      field.select();
      if (!document.execCommand('copy')) throw new Error('复制失败');
    } finally {
      field.remove();
      previous?.focus({preventScroll:true});
    }
  }
}

async function checkRoute(route, validate, signal, {requestJson, reportDiagnostic}) {
  const started = performance.now();
  try {
    const value = await requestJson('/api/pet/' + route, {signal, mode:'same-origin', redirect:'error'}, '读取失败');
    if (!validate(value)) throw new Error('响应格式有误');
    return {value, detail:route + ' · ' + Math.round(performance.now() - started) + ' ms'};
  } catch (error) {
    if (!signal.aborted) void reportDiagnostic('ui.request_failed', error);
    return {status:error.status, detail:route + ' · ' + (signal.reason?.name === 'TimeoutError' ? '请求超时' : signal.aborted ? '请求已中止' : '读取失败')};
  }
}

/** Attach the diagnostics view and its menu entry. */
export function bindPetAbout(menuBox, menuRootView, menuVerEl, legacyHost = () => false, {host, lifetime}) {
  const {reportDiagnostic} = host;
  const {setTimeout, clearTimeout} = lifetime;
  lifetime.add(() => reset());
  const since = performance.now();
  const panel = element('section', 'dshwv-about');
  panel.setAttribute('aria-label','关于与自检');
  const message = element('div','dshwv-about-flash');
  message.setAttribute('role','status');
  const fields = new Map();
  const sections = new Map();
  let job;
  let timer;

  function footer() {
    const opened = menuBox.classList.contains('dshwv-about-open');
    menuVerEl.textContent = opened ? '‹ 返回' : '关于与自检';
    menuVerEl.title = opened ? '返回桌宠设置' : '关于与自检';
    menuVerEl.setAttribute('aria-label', menuVerEl.title);
    menuVerEl.setAttribute('aria-expanded', String(opened));
  }

  async function copy(text, name) {
    try {
      await copyText(text);
      message.textContent = '已复制：' + name;
    } catch (error) {
      void reportDiagnostic('ui.action_failed', error);
      message.textContent = '复制失败，请检查剪贴板权限';
    }
    if (!menuBox.classList.contains('dshwv-about-open')) return;
    message.classList.add('dshwv-about-flash-on');
    clearTimeout(timer);
    timer = setTimeout(() => message.classList.remove('dshwv-about-flash-on'), 1400);
  }

  function sectionText(name) {
    return [name, ...sections.get(name).map(key => key + '：' + fields.get(key).full)].join('\n');
  }

  function section(name, keys) {
    sections.set(name, keys);
    const wrap = element('div','dshwv-about-secwrap');
    const head = element('button','dshwv-about-sec');
    head.title = '点击复制「' + name + '」整节';
    head.append(element('span','dshwv-about-sect',name),element('span','dshwv-about-iconbtn dshwv-about-iconbtn-mark','⧉'));
    head.addEventListener('click',() => copy(sectionText(name),name));
    const body = element('div','dshwv-about-body');
    for (const key of keys) {
      const action = key === '自检' || key === '挂件已运行';
      const row = element('button','dshwv-about-row ' + (action ? 'dshwv-about-actrow' : 'dshwv-about-copyable'));
      const value = element('span','dshwv-about-v','—');
      row.append(element('span','dshwv-about-k',key),value);
      row.title = action ? '点击刷新' : '点击复制这一行';
      row.addEventListener('click', key === '自检' ? refresh : key === '挂件已运行' ? uptime : () => copy(key + '：' + fields.get(key).full,key));
      fields.set(key,{value,row,full:'—'});
      body.append(row);
    }
    wrap.append(head,body);
    panel.append(wrap);
  }

  function set(key, text, full = text, status = '') {
    const field = fields.get(key);
    field.full = full;
    field.value.textContent = text;
    field.value.className = 'dshwv-about-v' + (status ? ' dshwv-about-' + status : '');
    field.row.title = (key === '自检' || key === '挂件已运行' ? '点击刷新' : '点击复制') + '\n' + full;
  }

  function uptime() {
    const seconds = Math.floor((performance.now() - since) / 1000);
    set('挂件已运行',Math.floor(seconds / 60) + ' 分 ' + seconds % 60 + ' 秒');
  }

  const heading = element('div','dshwv-about-h');
  const refreshButton = element('button','dshwv-about-refresh','↻');
  refreshButton.setAttribute('aria-label','刷新数据');
  refreshButton.title = '刷新数据';
  refreshButton.addEventListener('click',refresh);
  heading.append(element('span','dshwv-about-name','小微风'),refreshButton);
  panel.append(heading,element('div','dshwv-about-hr'));
  section('版本与安装',['微风的工具包版本','更新渠道']);
  section('运行环境',['平台','运行时','数据位置','挂件已运行']);
  section('状态',['自检','角色资源']);
  set('更新渠道','随微风的工具包发布');

  async function refresh() {
    job?.abort();
    const current = new AbortController();
    job = current;
    const timeout = setTimeout(() => current.abort(new DOMException('请求超时', 'TimeoutError')),5000);
    set('自检','检查中…');
    uptime();
    const [about, roles] = await Promise.all([
      readAbout(current.signal),
      checkRoute('roles.json',v => v?.ok === true && Array.isArray(v.roles),current.signal,host)
    ]);
    clearTimeout(timeout);
    if (job !== current) return;
    job = undefined;
    const data = about.value;
    set('微风的工具包版本',data?.timelineVersion || '—');
    set('平台',data?.platform || '—');
    set('运行时',data?.runtime || '—');
    set('数据位置',data?.storage || '—');
    set('角色资源',roles.value ? roles.value.roles.length + ' 个' : '读取失败');
    const failed = [about,roles].filter(item => !item.value).length;
    const result = failed ? '失败（' + failed + '/2 条）' : '通过（2 条路由）';
    set('自检',result,[result,about.detail,roles.detail].join('\n'),failed ? 'bad' : 'ok');
  }

  async function readAbout(signal) {
    if (!legacyHost()) {
      const about = await checkRoute('about.json',v => v?.ok === true && ['widgetVersion','timelineVersion','runtime','platform','storage'].every(k => typeof v[k] === 'string' && v[k].length),signal,host);
      if (about.status !== 404 || signal.aborted) return about;
    }
    const size = await checkRoute('size.json',v => v?.versionLabel === 'Timeline' && typeof v.version === 'string' && !!v.version,signal,host);
    if (!size.value) return size;
    const label = host.versionLabel?.() || '';
    const timelineVersion = label.match(/^(?:微风的工具包|ARKNIGHTS TIMELINE)\s*\/\s*(.+)$/i)?.[1].trim();
    return {detail:size.detail, value:{widgetVersion:size.value.version, timelineVersion}};
  }

  const actions = element('div','dshwv-about-acts');
  for (const [name,href] of [['上游仓库',sourceRepo],['微风的工具包发布',timelineRepo + '/releases']]) {
    const link = element('a','dshwv-about-btn',name);
    link.href = href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    actions.append(link);
  }
  const all = element('button','dshwv-about-btn dshwv-about-btn-main','复制以上全部信息');
  all.addEventListener('click',() => copy(['小微风',...Array.from(sections.keys(),sectionText),sourceRepo].join('\n\n'),'诊断信息'));
  actions.append(all);
  panel.append(actions);
  menuBox.append(panel,menuVerEl,message);
  menuVerEl.style.display = '';
  menuVerEl.tabIndex = 0;
  menuVerEl.setAttribute('role','button');
  footer();

  function reset() {
    const wasOpen = menuBox.classList.contains('dshwv-about-open');
    job?.abort();
    job = undefined;
    clearTimeout(timer);
    menuBox.classList.remove('dshwv-about-open');
    message.classList.remove('dshwv-about-flash-on');
    footer();
    return wasOpen;
  }

  function toggle() {
    if (menuBox.classList.contains('dshwv-about-open')) { reset(); return; }
    menuBox.style.setProperty('--pet-about-height',menuRootView.offsetHeight + 'px');
    menuBox.style.setProperty('--pet-about-width',menuBox.offsetWidth + 'px');
    menuBox.classList.add('dshwv-about-open');
    panel.scrollTop = 0;
    footer();
    refresh();
    refreshButton.focus({preventScroll:true});
  }
  menuVerEl.addEventListener('click',toggle);
  menuVerEl.addEventListener('keydown',event => {
    if (menuVerEl.tagName === 'BUTTON' || ![' ','Enter'].includes(event.key)) return;
    event.preventDefault();
    if (!event.repeat) toggle();
  });
  menuBox.addEventListener('keydown',event => {
    if (event.key !== 'Escape' || !reset()) return;
    event.stopImmediatePropagation();
    menuVerEl.focus({preventScroll:true});
  }, true);
  return {reset};
}
