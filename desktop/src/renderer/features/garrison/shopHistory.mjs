import {requestJson, reportDiagnostic} from '../../shared/api/diagnostics.mjs';
import {createEmptyState} from '../../shared/components/emptyState.mjs';
import {choices, element, reportTable} from './analytics/tables.mjs';
import {roundLabel} from './analytics/fields.mjs';
import {handEquipmentText} from './preparation.mjs';

const labels = {baseline:'首次观测', paid:'付费（观测）', free:'免费（观测）', special:'特殊', unknown:'未确认'};
const columns = [['roundLabel','回合',110],['seat','席位',64],['seq','刷新序号',86],['kindLabel','类型',116],
  ['level','等级',60],['remaining','免费次数',95],['slots','已观测商品',250],['gap','缺失序号',96],['sourceFrame','来源帧',80],
  ['handLabel','同期手牌',180],['boardLabel','同期棋盘',180]]
  .map(([key,label,width]) => ({key,label,width}));

async function fetchPage(session, offset, limit, round, version) {
  const query = new URLSearchParams({offset:String(offset),limit:String(limit)});
  if (round) query.set('round',round);
  if (version) query.set('version',version);
  try {
    return await requestJson('/api/garrison/shop-history/' + encodeURIComponent(session) + '?' + query,
      {}, '商店记录读取失败');
  } catch (error) {
    if (error.status === 422) return {unavailable:true,total:0,rows:[]};
    if (error.status === 404 && !version) return {total:0,rows:[]};
    throw error;
  }
}

export async function exportShopReport(report, local) {
  const session = report?.captureSessionId;
  if (!local || !/^[0-9a-f]{32}$/.test(session ?? '') || report.shopHistory) return report;
  const version = report.shopHistoryRef?.token;
  const rows = await readShopRows(session,version);
  return rows === null ? {...report,shopHistoryStatus:'unavailable'} : {...report,shopHistory:{schema:1,rows}};
}

export async function readShopRows(session,version,round = null) {
  const first = await fetchPage(session,0,200,round,version);
  if (first.unavailable) return null;
  const rows = [...first.rows];
  while (rows.length < first.total) {
    const page = await fetchPage(session,rows.length,Math.min(first.total-rows.length,200),round,version);
    if (page.unavailable) return null;
    if (!page.rows.length) throw new Error('商店归档已变化，请重新导出');
    rows.push(...page.rows);
  }
  return rows;
}

export function showShopHistory(doc, openContent, report, local, itemName = id => id, inventoryLabel = () => null) {
  const host = element(doc,'section'), bar = element(doc,'div'), select = element(doc,'select');
  const status = element(doc,'span'), tableHost = element(doc,'div');
  bar.className = 'module-toolbar pagination';
  tableHost.className = 'table-scroll';
  tableHost.id = 'garrison-shop-history-table-host';
  status.className = 'pagination-status';
  status.setAttribute('role','status');
  select.setAttribute('aria-label','按回合筛选刷新记录');
  choices(select,[['','全部回合'],...Array.from({length:15},(_,i) => [i+1,roundLabel(i+1)])],'');
  const button = text => {
    const el = element(doc,'button',text);
    el.type = 'button';
    el.className = 'button';
    return el;
  };
  const previous = button('上一页'), next = button('下一页'), reload = button('刷新记录');
  const actions = element(doc,'span');
  actions.className = 'pagination-actions';
  actions.setAttribute('role','group');
  actions.setAttribute('aria-label','商店刷新记录翻页');
  actions.append(previous,next);
  bar.append(select);
  if (local) bar.append(reload);
  bar.append(status,actions);
  host.append(bar,tableHost);
  openContent('商店刷新记录',host);
  const table = reportTable(tableHost,columns,'商店刷新记录',{paginated:false, emptyMessage:''});
  const empty = createEmptyState(doc,'暂无已观测的商店记录');
  empty.hidden = true;
  tableHost.after(empty);
  let offset = 0, revision = 0;
  const size = 25;
  async function draw() {
    const request = ++revision;
    previous.disabled = next.disabled = true;
    empty.hidden = true;
    status.textContent = '正在读取…';
    try {
      if (report?.shopHistoryStatus === 'unavailable') {
        table([]);
        status.textContent = '商店明细不可读，仍可查看本局战报。';
        return;
      }
      let page;
      if (local && /^[0-9a-f]{32}$/.test(report?.captureSessionId ?? '') && !report.shopHistory) {
        page = await fetchPage(report.captureSessionId, offset, size, select.value, report.shopHistoryRef?.token);
      } else {
        const rows = (report?.shopHistory?.rows ?? []).filter(row => !select.value || row.round === Number(select.value));
        page = {total:rows.length,rows:rows.slice(offset,offset+size)};
      }
      if (request !== revision || !host.isConnected) return;
      if (page.unavailable) {
        table([]);
        status.textContent = '商店明细不可读，仍可查看本局战报。';
        return;
      }
      const holding = (branch, row, board) => {
        if (!Array.isArray(branch?.items)) return null;
        const items = branch.items.filter(item => !board || item.onBoard !== false);
        const names = items.map(item => {
          const name = itemName(item.chessId, row, item) ?? item.chessId;
          return board ? name : name + '（' + handEquipmentText(item, id => itemName(id, row)) + '）';
        }).join('、');
        return (names || '空') + (Number.isInteger(branch.sourceFrame) ? ' · F' + branch.sourceFrame : '');
      };
      table(page.rows.map((row, i) => ({...row,id:offset+i,roundLabel:roundLabel(row.round),kindLabel:labels[row.kind] ?? '未确认',
        remaining:(row.freeBefore ?? '—') + ' → ' + (row.freeAfter ?? '—'),
        gap:row.missing?.join('–') ?? '—', handLabel:[holding(row.hand,row,false), inventoryLabel(row)].filter(Boolean).join(' ／ ') || '—',
        boardLabel:holding(row.lineup,row,true) ?? '—',
        slots:row.items.map(item => (item.slotId + 1) + ' · ' + itemName(item.chessId,row,item) + '（' + item.price + '）').join('、') || '空槽'})));
      previous.disabled = offset === 0;
      next.disabled = offset+size >= page.total;
      empty.hidden = page.total > 0;
      status.textContent = page.total ? '第 ' + (1+Math.floor(offset/size)) + ' / ' + Math.ceil(page.total/size) + ' 页 · 共 ' + page.total + ' 条' : '';
    } catch (error) {
      if (request !== revision) return;
      void reportDiagnostic('ui.request_failed', error);
      table([]);
      status.textContent = '商店记录读取失败，请重新打开或刷新。';
    }
  }
  select.onchange = () => { offset = 0; void draw(); };
  previous.onclick = () => { offset = Math.max(0,offset-size); void draw(); };
  next.onclick = () => { offset += size; void draw(); };
  reload.onclick = () => void draw();
  void draw();
}

