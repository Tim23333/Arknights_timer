import {element, reportTable} from './analytics/tables.mjs';
import {createEmptyState} from '../../shared/components/emptyState.mjs';
import {garrisonTemplates, squadLookup} from './squadIdentity.mjs';
import {reportDiagnostic} from '../../shared/api/diagnostics.mjs';

export const categories = ['商店','手牌','棋盘','装备','合成','准备','作战'];
const columns = [['phaseLabel','阶段',96],['type','操作',142],['name','对象',176],['change','变化',340]]
  .map(([key,label,width]) => ({key,label,width}));
const refreshes = {free:'免费刷新',paid:'付费刷新',special:'特殊刷新'};
const phases = {2:'特殊战备',3:'战备',4:'本席战斗',5:'协防',6:'Boss 战斗',101:'Boss 等待',102:'战备',103:'特殊战备',104:'Boss 战斗'};
const deploymentTypes = new Set(['开战部署', '部署', '重新部署']);

function receiptKey(row) {
  if (![1,2,3,4].includes(row.seat) || typeof row.chessId !== 'string' || !row.chessId) return null;
  let fields;
  if (row.category === '商店' && row.type === '商店购买'
      && [row.goodsType,row.refreshSeq,row.slotId].every(Number.isSafeInteger)) {
    fields = [row.goodsType,row.refreshSeq,row.slotId];
  } else if (row.category === '合成' && ['卡牌三连合成','卡牌二连合成','装备二连合成'].includes(row.type)
      && ['operator','equipment'].includes(row.kind) && Number.isSafeInteger(row.instanceId)) {
    fields = [row.kind,row.instanceId];
  } else return null;
  return JSON.stringify([row.category,row.round,row.seat,row.chessId,...fields]);
}

export function operationRecords(records, selfSeat) {
  const result = [], seen = new Set(), formations = new Map();
  const nativeOpenings = new Map(), nativeIds = new Map(), receipts = new Map();
  for (const row of Array.isArray(records) ? records : []) {
    if (!row || !Number.isInteger(row.round) || row.round < 1) continue;
    if (categories.includes(row.category)) {
      if (row.seat != null && selfSeat != null && row.seat !== selfSeat) continue;
      const receipt = receiptKey(row);
      const index = nativeIds.get(row.id) ?? receipts.get(receipt) ?? result.length;
      const prior = result[index];
      if (prior && (prior.type !== row.type || prior.round !== row.round || prior.seat !== row.seat)) continue;
      if (row.id != null) nativeIds.set(row.id,index);
      if (receipt !== null) receipts.set(receipt,index);
      if (row.type === '开战阵容' && Array.isArray(row.items)) nativeOpenings.set(row.round,index);
      if (prior && nativeOpenings.get(row.round) === index && !Array.isArray(row.items)) continue;
      result[index] = row;
      continue;
    }
    if (row.category != null || !deploymentTypes.has(row.type) || ![1,2,3,4].includes(selfSeat)
        || row.seat !== selfSeat || typeof row.chessId !== 'string' || !row.chessId
        || !Number.isSafeInteger(row.sourceFrame) || row.sourceFrame < 0) continue;
    const {x, y} = row.position ?? {};
    if (!Number.isSafeInteger(x) || !Number.isSafeInteger(y) || x < 0) continue;
    const id = 'deployment/' + JSON.stringify([row.round, row.seat, row.id ?? [
      row.type, row.sourceFrame, row.instanceId, row.chessId, x, y]]);
    if (seen.has(id)) continue;
    seen.add(id);
    const piece = {chessId:row.chessId, characterId:row.characterId, instanceId:row.instanceId,
      position:row.position, sourceFrame:row.sourceFrame};
    const local = {round:row.round, seat:selfSeat, category:'作战'};
    if (row.type === '开战部署') {
      let formation = formations.get(row.round);
      if (!formation) {
        formation = {...local, id:'opening/' + selfSeat + '/' + row.round, type:'开战阵容', items:[]};
        formations.set(row.round, formation);
        result.push(formation);
      }
      formation.items.push(piece);
    } else {
      result.push({...local, ...piece, id, type:row.type, change:'(' + x + ', ' + y + ')'});
    }
  }
  // A resumed archive may contain both generations in the same round.
  // Retain the native row's position and enrich it with distinct legacy observations.
  const absorbed = new Set();
  for (const [round, legacy] of formations) {
    if (!nativeOpenings.has(round)) continue;
    const index = nativeOpenings.get(round), native = result[index];
    const extra = legacy.items.filter(piece => !native.items.some(other => other && piece.chessId === other.chessId
      && piece.position.x === other.position?.x && piece.position.y === other.position?.y
      && (piece.instanceId == null || other.instanceId == null || piece.instanceId === other.instanceId)));
    if (extra.length) result[index] = {...native, items:[...native.items, ...extra]};
    absorbed.add(legacy);
  }
  return absorbed.size ? result.filter(row => !absorbed.has(row)) : result;
}

export function legacyOperations(report) {
  const seat = report?.capture?.self;
  if (!Number.isInteger(seat) || !Array.isArray(report?.shopHistory?.rows)) return [];
  return report.shopHistory.rows.filter(r => r?.seat === seat && Object.hasOwn(refreshes,r.kind) && !r.missing
      && (r.kind !== 'special' || Number.isInteger(r.freeBefore)))
    .map(r => ({id:[r.round,r.seat,r.goodsType,r.seq].join('/'), round:r.round, phase:r.phase,
      category:'商店', type:refreshes[r.kind], change:'刷新序号 ' + r.seq}));
}

export function createOperationLog(host, filter, display) {
  const doc = host.ownerDocument;
  let identity, signature, pack, groups = new Map(), expansion = new Map(), currentRound;
  let latest;
  for (const category of categories) filter.append(new Option(category,category));
  filter.onchange = () => { signature = null; if (latest) update(...latest); };

  function update(scene, imagePack) {
    latest = [scene,imagePack];
    const records = scene.records ?? [];
    const live = !scene.historical && !scene.settlement;
    const next = JSON.stringify([scene.session,scene.round,scene.selfSeat,scene.modeId,scene.stageId,scene.squadNames,live,filter.value,scene.recordsVersion ?? records,scene.message,scene.operationSource?.key]);
    if (next === signature && pack === imagePack) return;
    signature = next;
    pack = imagePack;
    if (identity !== scene.session) {
      identity = scene.session;
      for (const group of groups.values()) group.requestAbort?.abort();
      groups.clear(); expansion.clear(); host.replaceChildren(); currentRound = null;
    }
    const byRound = new Map();
    const archiveSource = scene.operationSource;
    for (const row of operationRecords(records, scene.selfSeat)) {
      if (filter.value && row.category !== filter.value) continue;
      if (!byRound.has(row.round)) byRound.set(row.round,[]);
      byRound.get(row.round).push(row);
    }
    if (archiveSource && (!filter.value || filter.value === '商店')) {
      for (const n of archiveSource.rounds) if (!byRound.has(n)) byRound.set(n,[]);
    }
    if (!filter.value && live && Number.isInteger(scene.round) && !byRound.has(scene.round)) {
      byRound.set(scene.round,[]);
    }
    const rounds = [...byRound.keys()].sort((a,b) => b-a);
    const active = byRound.has(scene.round) ? scene.round : rounds[0];
    const changedRound = currentRound !== active;
    currentRound = active;
    const template = garrisonTemplates(scene.stageId,scene.modeId);
    const lookup = squadLookup(scene.squadNames);
    function subject(piece,seat) {
      if (!piece || typeof piece !== 'object') return '';
      if (typeof piece.name === 'string') return piece.name;
      if (typeof piece.chessId !== 'string') return '';
      const characterId = piece.characterId || lookup(seat,template?.byChessId.get(piece.chessId));
      return display(scene,{...piece,characterId}).label ?? '';
    }
    function cells(row) {
      let name = subject(row,row.seat), change = row.change;
      if (row.material) change = (subject({chessId:row.material},row.seat) || row.material) + ' × ' + row.count + ' → ' + name;
      if (row.replaced) change = subject(row.replaced,row.seat) + ' → ' + name;
      if (row.other) name = [name,subject(row.other,row.seat)].filter(Boolean).join(' · ');
      if (Array.isArray(row.items)) {
        name = row.items.length + ' 枚棋子';
        change = row.items.map(item => {
          const label = subject(item,row.seat);
          return label && Number.isInteger(item?.position?.x) && Number.isInteger(item?.position?.y)
            ? label + ' (' + item.position.x + ', ' + item.position.y + ')' : label;
        }).filter(Boolean).join('、');
      }
      return {...row,name:name || '—',change:change || '—',phaseLabel:phases[row.phase] ?? (row.category === '作战' ? '作战' : '—')};
    }
    for (const [n,group] of groups) {
      if (!byRound.has(n)) { group.requestAbort?.abort();group.node.remove();groups.delete(n); }
    }
    if (!rounds.length) {
      host.replaceChildren(createEmptyState(doc,scene.message || '暂无符合条件的本席操作。'));
      return;
    }
    if (!groups.size) host.replaceChildren();
    let previous = null;
    for (const n of rounds) {
      let group = groups.get(n);
      if (!group) {
        const node = element(doc,'details'), summary = element(doc,'summary'), scroll = element(doc,'div');
        node.className = 'raw-block';
        scroll.className = 'table-scroll';
        scroll.id = 'garrison-operations-' + n + '-host';
        node.append(summary,scroll);
        group = {node,summary,scroll};
        groups.set(n,group);
        node.addEventListener('toggle', () => {
          if (groups.get(n) !== group) return;
          if (node.open !== group.expected) expansion.set(n,node.open);
          group.expected = undefined;
          if (node.open) group.paint();
          else if (group.archiveState) {
            group.requestAbort?.abort();
            group.archiveState = null;
            group.table?.([]);
          }
        });
      }
      const {node,summary,scroll} = group;
      const rows = byRound.get(n);
      const title = '第 ' + n + ' 回合 · ' + rows.length + ' 条';
      if (summary.textContent !== title) summary.textContent = title;
      group.paint = () => {
        group.table ??= reportTable(scroll,columns,'本席操作记录 · 第 ' + n + ' 回合', {paginated:!archiveSource});
        if (!archiveSource) {group.table(rows.map(cells));return;}
        if (!group.archiveControls) {
          const bar = element(doc,'div'), previous = element(doc,'button','上一页');
          const next = element(doc,'button','下一页'), status = element(doc,'span');
          bar.className = 'module-toolbar pagination';
          previous.type = next.type = 'button';
          previous.className = next.className = 'button';
          status.className = 'pagination-status';
          status.setAttribute('role','status');
          bar.append(previous,status,next);
          node.insertBefore(bar,scroll);
          group.archiveControls = {previous,next,status};
          previous.onclick = () => {group.archiveState.offset = Math.max(0,group.archiveState.offset-25);group.paint();};
          next.onclick = () => {group.archiveState.offset += 25;group.paint();};
        }
        if (group.archiveState?.source !== archiveSource) {
          group.requestAbort?.abort();
          group.archiveState = {source:archiveSource,offset:0};
        }
        const state = group.archiveState;
        const {previous,next,status} = group.archiveControls;
        if (state.pageOffset === state.offset && state.page) {
          group.table(state.page.rows.map(cells));
          summary.textContent = '第 ' + n + ' 回合 · ' + state.page.total + ' 条';
          status.textContent = state.page.total ? (1+Math.floor(state.offset/25))+' / '+Math.ceil(state.page.total/25) : '';
          previous.disabled = state.offset === 0;
          next.disabled = state.offset + 25 >= state.page.total;
          return;
        }
        if (state.loadingOffset === state.offset) return;
        group.requestAbort?.abort();
        group.requestAbort = new AbortController();
        state.loadingOffset = state.offset;
        previous.disabled = next.disabled = true;
        status.textContent = '正在读取…';
        const requestedOffset = state.offset;
        void archiveSource.loadPage(n,requestedOffset,25,{signal:group.requestAbort.signal}).then(page => {
          if (group.archiveState !== state || groups.get(n) !== group || !node.open) return;
          state.page=page;state.pageOffset=requestedOffset;state.loadingOffset=undefined;
          group.paint();
        }).catch(error => {
          if (group.archiveState !== state || groups.get(n) !== group || !node.open) return;
          if (error?.name === 'AbortError') return;
          void reportDiagnostic('ui.request_failed',error);
          state.loadingOffset=undefined;
          status.textContent = '操作记录读取失败，请重新打开本回合。';
          group.table([]);
        });
      };
      if (!group.initialized || changedRound) {
        group.expected = expansion.get(n) ?? (n === active || (rounds.length === 1 && Boolean(filter.value)));
        node.open = group.expected;
      }
      group.initialized = true;
      const at = previous ? previous.nextElementSibling : host.firstElementChild;
      if (at !== node) host.insertBefore(node,at);
      if (node.open) group.paint();
      previous = node;
    }
  }
  return {update,destroy() {
    for (const group of groups.values()) group.requestAbort?.abort();
    groups.clear();expansion.clear();latest=null;host.replaceChildren();
  }};
}
