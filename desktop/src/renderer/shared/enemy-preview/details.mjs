import {enemyPortraitKey, enemyPortraitSource} from '../resources/enemyPortraits.mjs';
import {removeUnavailableImage} from '../resources/catalog.mjs';
import {failureText, reportDiagnostic} from '../api/diagnostics.mjs';
import {createRequestCache} from '../data/requestCache.mjs';

export const formatPreviewStat = value => Number.isFinite(value)
  ? value.toLocaleString('zh-CN', {maximumFractionDigits:2}) : '—';

export const enemyPreviewAttributes = [
  ['hp','最大生命'], ['atk','攻击'], ['aspd','攻击间隔'], ['range','攻击范围'],
  ['def','防御'], ['res','法抗'], ['weight','重量'], ['ms','移速'], ['lifepoint','损失生命'],
];

export function tomimiStats(stats = {}) {
  const {baseAttackTime,attackSpeed} = stats;
  const aspd = Number.isFinite(baseAttackTime) && Number.isFinite(attackSpeed) && attackSpeed > 0
    ? baseAttackTime / (Math.min(600,Math.max(10,attackSpeed)) / 100) : stats.aspd ?? null;
  return {...stats,aspd};
}

export function previewPortrait(doc,row,snapshotId) {
  const key = enemyPortraitKey(row.template,snapshotId) || enemyPortraitKey(row.key,snapshotId);
  if (!key) return null;
  const img = doc.createElement('img');
  img.src=enemyPortraitSource(key,snapshotId);
  img.className='enemy-preview-portrait';
  img.alt='';
  img.width=40;
  img.height=40;
  img.loading='lazy';
  img.addEventListener('error',removeUnavailableImage,{once:true});
  return img;
}

export function detailIcon(doc) {
  const svg=doc.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 24 24');
  svg.setAttribute('aria-hidden','true');
  const path=doc.createElementNS(svg.namespaceURI,'path');
  path.setAttribute('d','M6 4h8l4 4v12H6z M14 4v5h4 M9 13h6 M9 16h6');
  svg.append(path);
  return svg;
}

export function createPreviewDetails(doc, {request,openContent}) {
  const cache = createRequestCache(128);
  const make = (tag,parent,text) => {
    const element=doc.createElement(tag);
    if (text) element.textContent=text;
    parent?.append(element);
    return element;
  };
  function load(id,snapshotId) {
    const query = new URLSearchParams({id});
    if (snapshotId) query.set('snapshot',snapshotId);
    const key = String(query);
    const fetchDetail = () => request('/api/resources/enemy-preview?'+key);
    return snapshotId ? cache.get(key,fetchDetail) : fetchDetail();
  }
  function showIntelligence(body, intelligence) {
    body.replaceChildren();
    const showImmunities = immunities => {
      if (immunities?.length) make('p',body,`免疫【${immunities.join('，')}】`);
    };
    showImmunities(intelligence?.immunities);
    for (const {title,immunities,entries} of intelligence?.sections ?? []) {
      if (title) make('h3',body,title);
      showImmunities(immunities);
      if (!entries.length) continue;
      const list=make('ul',body);
      for (const entry of entries) {
        const block=make('li',list);
        if (entry.title || entry.timing) {
          const line=make('div',block);
          line.className='enemy-preview-intelligence-heading';
          if (entry.title) make('strong',line,entry.title);
          if (entry.timing) make('span',line,entry.timing);
          if (entry.timingLabel) make('span',line,entry.timingLabel).className='enemy-preview-intelligence-label';
        }
        if (entry.text) make('p',block,entry.text).className='enemy-preview-intelligence-text';
      }
    }
    if (!body.childElementCount) make('p',body,'暂无 Tomimi 情报').setAttribute('role','status');
  }
  return (row, rowStats, snapshotId) => {
    const root=make('section');
    root.className='enemy-preview-drawer';
    const summary=make('section',root);
    summary.className='enemy-preview-drawer-summary';
    const heading=make('div',summary);
    heading.className='enemy-preview-drawer-heading';
    const portrait=previewPortrait(doc,row,snapshotId);
    if (portrait) heading.append(portrait);
    const title=row.name || row.key;
    make('strong',heading,title);
    const values=tomimiStats(rowStats);
    const stats=make('dl',summary);
    for (const [key,label] of enemyPreviewAttributes) {
      if (!Number.isFinite(values[key])) continue;
      make('dt',stats,label);
      make('dd',stats,formatPreviewStat(values[key]) + (key === 'aspd' ? ' 秒' : ''));
    }
    const body=make('section',root);
    body.className='enemy-preview-drawer-intelligence';
    body.setAttribute('aria-label','Tomimi 情报');
    const status=make('p',body,'正在读取情报');
    status.setAttribute('role','status');
    openContent(title + ' · 情报',root);
    load(row.template || row.key,snapshotId).then(item => showIntelligence(body,item.intelligence))
      .catch(error => {
        void reportDiagnostic('ui.asset_unavailable',error);
        status.textContent=failureText(error,'敌人情报暂不可用');
      });
  };
}
