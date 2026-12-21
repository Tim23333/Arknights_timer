import {bossBoards, bossGroups, bossIdentities} from './bossSources.mjs';
import {garrisonCatalogKey} from '../squadIdentity.mjs';
import {bossChartRows, playerName} from './report.mjs';
import {pieData} from '../../../shared/data/model.mjs';
import {renderPie} from '../../../shared/components/pieChart.mjs';
import {createPager} from '../../../shared/components/pagination.mjs';
import {createEmptyState} from '../../../shared/components/emptyState.mjs';

const number = value => Number.isFinite(value) ? value.toLocaleString('en-US') : '—';

export function createBossDetail(root, onSeat) {
  const doc = root.ownerDocument;
  function node(tag, text) {
    const el = doc.createElement(tag);
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function table(headers, rows) {
    const el = node('table');
    const head = el.createTHead().insertRow();
    for (const label of headers) head.append(node('th',label));
    const body = el.createTBody();
    for (const values of rows) {
      const tr = body.insertRow();
      for (const value of values) tr.insertCell().append(value);
    }
    return el;
  }
  function action(label, click, disabled = false) {
    const b = node('button',label);
    b.type = 'button'; b.className = 'button'; b.disabled = disabled; b.onclick = click;
    return b;
  }
  function overview(rows) {
    const section = node('section');
    section.className = 'beta-boss-overview';
    if (rows.some(row => row.damage == null && row.uplink != null)) {
      section.append(node('h4','伤害明细'),
        table(['玩家','本端上报合计','结算伤害'], rows.map(row => [row.name,number(row.uplink),number(row.damage)])),
        node('p','本端上报可能不完整。结算伤害未齐，暂不计算占比。'));
      return section;
    }
    const heading = node('h4','总览饼图');
    const figure = node('figure');
    figure.className = 'beta-boss-chart';
    const pie = node('div');
    pie.className = 'character-pie';
    pie.setAttribute('role','img');
    const chart = pieData(rows, 'damage');
    renderPie(pie, chart.missing ? null : chart, {title:'Boss 伤害占比',
      empty:chart.rows.length ? '伤害数据未齐' : '暂无可用伤害'});
    const legend = node('ul');
    legend.className = 'beta-boss-legend';
    for (const row of rows) {
      const slice = chart.rows.find(item => item.id === row.id);
      const item = node('li');
      const swatch = node('span');
      swatch.className = 'beta-boss-swatch';
      swatch.setAttribute('aria-hidden','true');
      if (!chart.missing && slice) swatch.style.backgroundColor = slice.color;
      const fraction = !chart.missing && chart.total > 0 && slice ? ' · '+slice.ratio.toFixed(1)+'%' : '';
      item.append(swatch, node('strong', row.name), node('small', number(row.damage) + fraction));
      legend.append(item);
    }
    figure.append(pie, legend);
    section.append(heading, figure);
    return section;
  }
  function select(label, options, active, handler) {
    const el = node('select');
    el.setAttribute('aria-label',label);
    for (const [key, text] of options) {
      const option = node('option',text); option.value = key; el.append(option);
    }
    el.value = active; el.onchange = () => handler(el.value);
    return el;
  }
  let report, round, seat, roster, cacheRow, cacheHistory, cacheSquads, cacheCatalog, names, groups, boards;
  let board = 0, opened = '', signature;
  const sourcePager = createPager('本端上报来源', () => { opened=''; hitPager.first(); draw(); }, 4);
  const hitPager = createPager('逐次上报', draw, 3);
  function resetSources() {
    sourcePager.first(); hitPager.first(); opened='';
  }
  function draw() {
    onSeat(round, seat);
    const myGroups = groups.filter(g => g.player===seat);
    const {items:visible,page} = sourcePager.slice(myGroups);
    const detail = visible.find(g => g.key===opened);
    const {items:hits,page:hitPage} = hitPager.slice(detail?.hits ?? []);
    const rank = boards[board]?.[1] ?? boards[0][1];
    const ranked = rank.map((r,i) => [String(i+1),names.rank(r),playerName(report,r.player),number(r.damage)]);
    const seats = roster.map(s => [s,playerName(report,s)]);
    const chartRows = bossChartRows(report, round);
    const selected = chartRows.find(row => row.id === seat);
    const settlement = number(selected?.damage);
    const next = JSON.stringify([round,seat,seats,ranked,chartRows,settlement,boards.length,board,page,hitPage,opened,myGroups.length,
      visible.map(g => [g.key,names.attacker(g),g.total,g.hits.length]),hits]);
    if (next===signature) return;
    signature=next;
    const focused = root.contains(doc.activeElement) ? doc.activeElement : null;
    const focus = focused?.getAttribute('aria-label');
    const left=node('section'), right=node('section');
    left.className = 'beta-boss-ranking';
    right.className = 'beta-boss-sources';
    left.append(node('h4','官方排行'));
    if (boards.length>1) left.append(select('榜单来源',boards.map(([label],i)=>[i,label]),board,v=>{board=+v;draw();}));
    left.append(ranked.length ? table(['名次','棋子','所属玩家','伤害'],ranked) : createEmptyState(doc,'暂无榜单记录'));
    const bar=node('header');
    bar.append(node('h4','本端上报来源'),select('查看玩家',seats,seat,v=>{seat=+v;resetSources();draw();}));
    right.append(bar);
    if (visible.length) {
      const rows=visible.map(g=>{
        const b=action(names.attacker(g),()=>{opened=opened===g.key?'':g.key;hitPager.first();draw();});
        b.className='ledger-disclosure boss-source-toggle';
        b.setAttribute('aria-expanded',String(opened===g.key));
        b.setAttribute('aria-label',names.attacker(g));
        return [b,number(g.hits.length),number(g.total)];
      });
      const list=table(['攻击来源','上报次数','累计伤害'],rows);
      right.append(list);
      if (detail) {
        const inset=list.tBodies[0].insertRow(visible.indexOf(detail)+1).insertCell();
        inset.colSpan=3; inset.className='boss-hit-trace';
        inset.append(table(['上报序号','消息内序号','本次伤害'],hits.map(h=>[number(h.sequence),number(h.ordinal),number(h.damage)])));
        inset.append(hitPager.element);
      }
      right.append(sourcePager.element);
    } else if (selected?.uplink != null && selected.damage == null) {
      right.append(node('p','本端上报合计 ' + number(selected.uplink) + '，暂无逐次上报明细。'));
    } else right.append(node('p','结算伤害 ' + settlement));
    root.replaceChildren(left,overview(chartRows),right);
    if (focused?.isConnected) focused.focus({preventScroll:true});
    else if (focus) [...root.querySelectorAll('[aria-label]')].find(el=>el.getAttribute('aria-label')===focus)?.focus({preventScroll:true});
  }
  let identity, hitRows;
  return (value, n, players, selected, scope) => {
    if (round!==n || scope!==identity) {
      seat=value.capture?.self; resetSources();board=0;cacheRow=null;signature=null;
    }
    identity=scope; report=value; round=n; roster=players;
    if (selected!=null && seat!==selected) {seat=selected;resetSources();}
    if (!players.includes(seat)) seat=players[0];
    const row=value.rounds[n] ?? {};
    const squads = value.capture?.protocol_squad_names;
    const catalog = garrisonCatalogKey();
    const identityRows = value.shopIdentityEvidence ?? value.shopHistory?.rows;
    if (row!==cacheRow || cacheHistory!==identityRows || cacheSquads!==squads || cacheCatalog!==catalog) {
      names=bossIdentities(value,n);
      if (!groups || hitRows !== row.boss_uplink_rows) {
        hitRows=row.boss_uplink_rows;
        groups=bossGroups(hitRows);
      }
      boards=bossBoards(row);
      if (board>=boards.length) board=0;
      cacheRow=row; cacheHistory=identityRows; cacheSquads=squads; cacheCatalog=catalog;
    }
    draw();
  };
}
