import {createPager} from '../../shared/components/pagination.mjs';
import {setTableEmptyState} from '../../shared/components/emptyState.mjs';
import {createStaticTableColumnOrder} from '../../shared/components/tableColumnOrder.mjs';
import {EVENT_SCOPE_LABELS, validEventScope} from '../../shared/data/eventScope.mjs';
import {createSearchIndex, normalizeSearchText} from '../../shared/search/index.mjs';

const columns = [
  {key:'seq',label:'序号'}, {key:'time',label:'时间'}, {key:'level',label:'级别'},
  {key:'scope',label:'所属区间'}, {key:'code',label:'错误码'}, {key:'thread',label:'线程'}, {key:'message',label:'消息'},
];
const searchFields = {
  message:{values:row => row.message, weight:0.60, pinyin:true},
  metadata:{values:row => [row.code, row.thread, row.event, row.level, row.scopeLabel], weight:0.40, pinyin:true},
  raw:{values:row => [row.text, row.details]},
};
const SEARCH_BATCH_SIZE = 384;

function logEntry(item) {
  const record = item.record ?? {};
  const scope = validEventScope(record.scope) ? record.scope : null;
  const context = Object.entries(record.ctx ?? {}).map(([key, value]) => `${key}=${value}`);
  const exception = record.exc?.stack || (record.exc ? `${record.exc.type}: ${record.exc.msg}` : '');
  return {
    seq:item.seq, scope, scopeLabel:EVENT_SCOPE_LABELS[scope] ?? '—',
    time:record.ts?.replace('T',' ').slice(0,23), level:(record.lvl ?? item.level)?.toUpperCase(),
    code:record.code ?? item.code, thread:record.th, message:record.msg ?? item.text ?? '',
    details:[...context, exception].filter(Boolean).join('\n'), event:record.evt, text:item.text,
  };
}

function tableRow(doc, record) {
  const row = doc.createElement('tr');
  const values = {...record, scope:record.scopeLabel};
  for (const {key} of columns) {
    const cell = row.insertCell();
    cell.dataset.columnKey = key;
    if (key === 'message' && record.details) {
      const details = doc.createElement('details');
      const summary = doc.createElement('summary');
      summary.textContent = record.message || '日志详情';
      const content = doc.createElement('pre');
      content.textContent = record.details;
      details.append(summary, content);
      cell.append(details);
    } else {
      cell.textContent = values[key] ?? '—';
      if ((key === 'thread' || key === 'code') && values[key]) cell.title = values[key];
    }
  }
  return row;
}

/** Session-scoped incremental diagnostics with independent popup and complete disk exports. */
export function createLogs({command, toast, visible, openPopup}) {
  const get = id => document.getElementById(id);
  const table = get('log-table');
  const columnOrder=createStaticTableColumnOrder(table,columns);
  const scopeFilter = get('logs-scope');
  const searchInput = get('logs-search');
  const expanded = new Set();
  columnOrder.apply();
  let rows = [], cursor = 0, session = null, pausedRows = null, busy = false, loaded = false, stopped = false;
  let renderedSession = null;
  let timer, generation = 0;
  let query = '', searchMatches = new WeakMap(), searchTimer;
  const pager = createPager('实时日志', () => { get('logs-follow').checked = false; render(); }, 15);
  table.parentElement.before(pager.element);
  function resetSearch() {
    clearTimeout(searchTimer);
    searchTimer = undefined;
    searchMatches = new WeakMap();
  }
  function indexMatches(batch) {
    const matched = new Set(createSearchIndex(batch, searchFields).search(query));
    for (const row of batch) searchMatches.set(row, matched.has(row));
  }
  function filterSearch(source) {
    if (!query) return source;
    if (searchTimer !== undefined) return null;
    const pending = source.filter(row => !searchMatches.has(row));
    if (pending.length > SEARCH_BATCH_SIZE) {
      let offset = 0;
      const step = () => {
        indexMatches(pending.slice(offset, offset + SEARCH_BATCH_SIZE));
        offset += SEARCH_BATCH_SIZE;
        if (offset < pending.length) {
          searchTimer = setTimeout(step, 0);
        } else {
          searchTimer = undefined;
          render();
        }
      };
      // Yield between batches so a large log history does not block typing.
      searchTimer = setTimeout(step, 0);
      return null;
    }
    if (pending.length) indexMatches(pending);
    return source.filter(row => searchMatches.get(row));
  }
  function adoptSession(id) {
    if (session === id) return;
    if (session === null) { session = id; return; }
    generation++;
    session = id;
    rows = []; cursor = 0; loaded = false; pausedRows = null;
    resetSearch();
    expanded.clear();
    get('logs-paused').checked = false;
    get('logs-export').hidden = true;
    get('log-task-status').textContent = '';
  }
  function render() {
    if (!visible()) return;
    const scope = scopeFilter.value;
    let source = pausedRows ?? rows;
    if (scope) source = source.filter(row => scope === (row.scope ?? 'unknown'));
    source = filterSearch(source);
    if (!source) return;
    let page = pager.slice(source);
    if (get('logs-follow').checked && !pausedRows) { pager.last(); page = pager.slice(source); }
    const body = table.tBodies[0];
    const emptyText = !loaded ? '正在读取日志…' : query || scope ? '没有匹配的日志' : pausedRows ? '暂停时没有可显示的日志' : '暂无日志（或已清空显示），等待新日志';
    const signature = JSON.stringify([session, page.items.map(row => row.seq), page.items.length ? null : emptyText]);
    if (body.dataset.signature === signature) return;
    body.dataset.signature = signature;
    if (renderedSession !== session) {
      body.replaceChildren();
      renderedSession = session;
    }
    const visibleRows = new Set(page.items.map(row => String(row.seq)));
    const existingRows = new Map();
    for (const row of [...body.rows]) {
      if (visibleRows.has(row.dataset.sequence)) existingRows.set(row.dataset.sequence, row);
      else row.remove();
    }
    let index = 0;
    for (const row of page.items) {
      const key = String(row.seq);
      const tr = existingRows.get(key) ?? tableRow(document, row);
      if (!existingRows.has(key)) {
        tr.dataset.sequence = key;
        const details = tr.querySelector('details');
        if (details) {
          details.open = expanded.has(row.seq);
          details.ontoggle = () => {
            if (!details.isConnected) return;
            if (details.open) expanded.add(row.seq);
            else expanded.delete(row.seq);
          };
        }
      }
      if (body.rows[index] !== tr) body.insertBefore(tr, body.rows[index] ?? null);
      index++;
    }
    setTableEmptyState(table, page.items.length ? '' : emptyText);
    columnOrder.apply();
    if (get('logs-follow').checked && !pausedRows) table.parentElement.scrollTop = table.parentElement.scrollHeight;
  }
  get('logs-paused').onchange = event => { pausedRows = event.target.checked ? [...rows] : null; render(); };
  get('logs-follow').onchange = render;
  searchInput.oninput = event => {
    if (event.isComposing) return;
    const nextQuery = normalizeSearchText(searchInput.value);
    if (nextQuery === query) return;
    query = nextQuery;
    resetSearch();
    render();
  };
  scopeFilter.onchange = render;
  get('logs-clear').onclick = () => { rows = []; expanded.clear(); if (pausedRows) pausedRows = []; resetSearch(); render(); toast('已清空列表，日志文件仍在'); };
  if (get('logs-popup')) get('logs-popup').onclick = openPopup;
  if (get('logs-window')) {
    // A native link gives embedded browsers a complete navigation target rather
    // than a named window.open popup which can remain at about:blank.
    get('logs-window').href = new URL('/logs.html', location.href).href;
  }
  for (const button of document.querySelectorAll('[data-log-command]')) button.onclick = async () => {
    if (busy) return;
    busy = true;
    const started = generation;
    const current = () => !stopped && started === generation;
    if (button.dataset.logCommand === 'logs-export') get('logs-export').hidden = true;
    const controls = [...document.querySelectorAll('[data-log-command]')]; controls.forEach(control => control.disabled = true);
    try {
      let job = await command(button.dataset.logCommand, {format: button.dataset.format || 'zip'});
      if (!current()) return;
      if (!job.id) { toast(job.message, 'success'); return; }
      get('log-task-status').textContent = job.message;
      const deadline = Date.now() + 180000;
      while (job.status === 'running' && Date.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 500));
        if (!current()) return;
        job = await command('logs-job', {id: job.id});
        if (!current()) return;
      }
      if (job.status === 'running') {
        const message = '任务仍在后台运行，稍后查看日志目录';
        get('log-task-status').textContent = message;
        toast(message, 'info');
        return;
      }
      if (job.status !== 'done') throw new Error(job.message || '日志任务失败');
      if (job.result?.url) {
        // Keep the canonical export in the program-relative log directory.
        // A browser download is an explicit optional second copy.
        const anchor = get('logs-download'); anchor.href = job.result.url; anchor.download = job.result.filename;
        get('logs-export').hidden = false;
      }
      const message = job.message + (job.result?.url ? `：${job.result.filename}（已保存到日志目录；可选择下载副本）` : '');
      get('log-task-status').textContent = message;
      toast(job.result?.url ? '日志已保存到日志目录' : job.message, 'success');
    } catch (error) {
      if (current()) { get('log-task-status').textContent = error.message; toast(error.message, 'error'); }
    }
    finally { busy = false; controls.forEach(control => control.disabled = false); }
  };
  async function poll() {
    const started = generation;
    try {
      // Populate a newly opened background window once as well. Thereafter
      // hidden windows do not continuously poll or consume extra resources.
      if (visible() && (!loaded || !document.hidden)) {
        const requestedCursor = cursor;
        let snapshot = await command('logs-read', {after: requestedCursor, limit: 10000});
        if (stopped || generation !== started) return;
        if (snapshot.sessionId !== session && requestedCursor > 0) {
          // A restarted backend may return an empty page for the old cursor.
          // Do not adopt its last sequence and permanently skip its early rows.
          snapshot = await command('logs-read', {after: 0, limit: 10000});
        }
        if (stopped || generation !== started) return;
        adoptSession(snapshot.sessionId);
        if (get('log-task-status').textContent.startsWith('日志读取失败：')) get('log-task-status').textContent = '日志连接已恢复；网页缓存最近 10000 行。';
        if (snapshot.gap) get('log-task-status').textContent = '部分早期行已离开网页缓存，可通过完整日志导出查看。';
        rows.push(...snapshot.items.map(logEntry)); rows = rows.slice(-10000);
        if (rows.length && expanded.size) for (const seq of expanded) {
          if (seq < rows[0].seq) expanded.delete(seq);
        }
        cursor = snapshot.nextCursor; loaded = true;
        get('log-path').textContent = snapshot.logPath;
        render();
      }
    } catch (error) {
      if (!stopped && generation === started) get('log-task-status').textContent = '日志读取失败：' + error.message;
    }
    finally { if (!stopped) timer = setTimeout(poll, 750); }
  }
  window.addEventListener('pagehide', () => { stopped = true; clearTimeout(timer); resetSearch(); }, {once:true});
  render();
  poll();
  return {metadata(meta) {
    if (!meta) return;
    if (meta.sessionId) adoptSession(meta.sessionId);
    get('log-mode').textContent = meta.testMode ? '测试模式 · 共享诊断日志' : '源程序实时诊断日志';
    get('log-path').textContent = meta.logPath; render();
  }};
}
