import {createSearchIndex, normalizeSearchText} from '../../shared/search/index.mjs';
import {loadResourceCatalog, removeUnavailableImage, resourceUrl} from '../../shared/resources/catalog.mjs';

const searchFields = {
  name:{values:relic => relic.name,weight:0.75,pinyin:true},
  id:{values:relic => relic.id,weight:0.25,priority:true},
};

export async function conditionRelicImages(snapshotId) {
  const {entries} = await loadResourceCatalog(snapshotId);
  return new Map(entries.filter(entry => entry.id.startsWith('roguelike/')).flatMap(entry => {
    const url = resourceUrl(entry,snapshotId);
    return [entry.id.slice('roguelike/'.length),...entry.gameIds ?? []].map(id => [id,url]);
  }));
}

export function renderConditionRelics(element, host, relics, {held, overrides, images, change}) {
  if (!relics.length) return;
  const toolbar = element('div',host,null,'condition-relic-toolbar');
  const title = element('h3',toolbar,'藏品');
  const filters = element('div',toolbar,null,'condition-relic-filters');
  const search = element('input',filters);
  search.type = 'search';
  search.placeholder = '搜索藏品';
  search.setAttribute('aria-label','搜索藏品');
  const layout = element('div',host,null,'condition-relic-layout');
  const grid = element('div',layout,null,'condition-relic-grid');
  grid.setAttribute('aria-labelledby',title.id = 'condition-relics-title');
  const detail = element('div',layout,null,'condition-relic-detail');
  const buttons = [];
  let filter = 'all', index, visible, selected = overrides.keys().next().value;
  if (!selected || !relics.some(relic => relic.id === selected)) selected = relics.find(relic => held.has(relic.id))?.id;

  function image(parent, id, cssClass) {
    const src = images.get(id);
    if (!src) return;
    const img = element('img',parent,null,cssClass);
    img.src = src;
    img.alt = '';
    img.loading = 'lazy';
    img.addEventListener('error',removeUnavailableImage,{once:true});
  }

  function override(relic, value) {
    if (value === '') overrides.delete(relic.id);
    else overrides.set(relic.id,value);
    if (relic.exclusive && value > 0) for (const other of relics) {
      if (!other.exclusive || other.id === relic.id) continue;
      if (held.has(other.id)) overrides.set(other.id,0);
      else overrides.delete(other.id);
    }
    change([...overrides].map(([id,count]) => ({id,count})));
    if (filter === 'overridden') refresh();
    else {
      updateCards();
      drawDetail(value);
    }
  }

  function drawDetail(focusValue) {
    const relic = visible.find(row => row.id === selected);
    detail.replaceChildren();
    detail.hidden = !relic;
    if (!relic) return;
    const heading = element('h4',detail);
    image(heading,relic.id,'condition-relic-detail-icon');
    heading.append(relic.name);
    if (relic.detail) element('p',detail,relic.detail);
    const actions = element('fieldset',detail,null,'condition-relic-actions');
    actions.dataset.conditionEdit = '';
    actions.disabled = host.closest('form').querySelector('[data-condition-follow]').checked;
    actions.setAttribute('aria-label',`${relic.name}设置`);
    const stages = relic.stages?.map((suffix,i) => [i+1,suffix || `阶段 ${i+1}`]) ?? [[1,'手动启用']];
    const choices = [['','跟随本局'],...stages,[0,'手动排除']];
    for (const [value,label] of choices) {
      const button = element('button',actions,label,'button');
      button.type = 'button';
      button.setAttribute('aria-pressed',String(value === (overrides.get(relic.id) ?? '')));
      button.onclick = () => override(relic,value);
      if (value === focusValue) button.focus({preventScroll:true});
    }
  }

  function updateCards() {
    for (const card of grid.querySelectorAll('button[data-relic-id]')) {
      const id = card.dataset.relicId;
      const state = overrides.has(id) ? (overrides.get(id) ? 'enabled' : 'excluded') : held.has(id) ? 'held' : '';
      card.dataset.relicState = state;
      card.lastElementChild.textContent = {enabled:'手动启用',excluded:'手动排除',held:'本局持有'}[state] ?? '';
      card.setAttribute('aria-pressed',String(id === selected));
    }
  }

  function refresh() {
    const query = normalizeSearchText(search.value);
    if (query) index ??= createSearchIndex(relics,searchFields);
    const matches = query ? index.search(query) : relics;
    visible = matches.filter(({id}) => filter === 'all' || (filter === 'held' ? held.has(id) : overrides.has(id)));
    if (!visible.some(row => row.id === selected)) selected = visible[0]?.id;
    grid.replaceChildren();
    for (const relic of visible) {
      const card = element('button',grid,null,'button condition-relic-card');
      card.type = 'button';
      card.dataset.relicId = relic.id;
      card.setAttribute('aria-label',relic.name);
      const art = element('span',card,null,'condition-relic-art');
      image(art,relic.id,'condition-relic-icon');
      element('strong',card,relic.name);
      element('small',card);
      card.onclick = () => {selected = relic.id;updateCards();drawDetail();};
    }
    if (!visible.length) element('p',grid,'没有符合条件的藏品','condition-relic-empty');
    updateCards();
    drawDetail();
    for (const [value,button] of buttons) button.setAttribute('aria-pressed',String(value === filter));
  }

  for (const [value,label] of [['all','全部'],['held','本局持有'],['overridden','已覆盖']]) {
    const button = element('button',filters,label,'button');
    button.type = 'button';
    button.onclick = () => {filter = value;refresh();};
    buttons.push([value,button]);
  }
  search.oninput = event => {if (!event.isComposing) refresh();};
  search.oncompositionend = refresh;
  refresh();
}
