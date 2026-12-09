import {availableSkills, cellKey, configure, operatorRangePreview, professions} from './model.mjs';
import {removeUnavailableImage, resourceUrl} from '../../shared/resources/catalog.mjs';
import {createSearchIndex, normalizeSearchText} from '../../shared/search/index.mjs';

const PAGE_SIZE = 12;
const operatorSearchFields = {
  id:{values:([id]) => id, weight:0.25, priority:true},
  name:{values:([,unit]) => unit.name, weight:0.60, pinyin:true},
  aliases:{values:([,unit]) => unit.search, weight:0.15},
};

export function portraitUrl(unit, snapshotId) {
  return unit?.portrait ? resourceUrl({path:`images/operators/${unit.portrait}.png`}, snapshotId) : '';
}

export function addPortrait(doc, parent, unit, snapshotId) {
  const thumbnail = doc.createElement('span');
  thumbnail.className = 'deploy-portrait';
  thumbnail.textContent = (unit?.name || '装置').slice(0,2);
  thumbnail.setAttribute('aria-hidden','true');
  const portrait = portraitUrl(unit, snapshotId);
  if (portrait) {
    const img = doc.createElement('img');
    img.alt = '';
    img.addEventListener('error',removeUnavailableImage,{once:true});
    img.src = portrait;
    thumbnail.append(img);
  }
  parent.append(thumbnail);
}

export function addSkillIcon(doc, parent, catalog, skill, fallback) {
  const icon = doc.createElement('span');
  icon.className = 'deploy-skill-icon';
  icon.setAttribute('aria-hidden','true');
  const tile = skill && catalog.icons[skill.icon];
  if (tile) {
    const [page,x,y,rows] = tile;
    icon.style.backgroundImage = `url("${resourceUrl({path:`images/deployment/skills-${page}.webp`},catalog.snapshotId)}")`;
    icon.style.backgroundSize = `1600% ${rows * 100}%`;
    icon.style.backgroundPosition = `${x / 15 * 100}% ${rows > 1 ? y / (rows - 1) * 100 : 0}%`;
  } else icon.textContent = String(fallback);
  parent.append(icon);
}

export function createToolbox(panel, catalog, {onAdd,onConfigure}) {
  const doc = panel.ownerDocument;
  const find = name => panel.querySelector(`[data-deploy-${name}]`);
  const search = find('search'), list = find('catalog'), counter = find('results'), prev = find('catalog-prev'),
    next = find('catalog-next'), filters = find('filters');
  const ordering = new Intl.Collator('zh-CN');
  const eligible = units => Object.entries(units).filter(([,unit]) => unit.recruitable)
    .sort(([,a],[,b]) => b.rarity - a.rarity || ordering.compare(a.name,b.name));
  let candidates = eligible(catalog.units);
  let searchIndex;
  let page = 0, squad = {}, matches = candidates;
  const filterSort = {profession:new Set(),rarity:new Set()};
  const drafts = new Map();
  let expandedRange = '', skillMode = true;

  function element(tag,parent,text,className) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    parent?.append(node);
    return node;
  }

  function button(parent,text,label,action) {
    const node = element('button',parent,text,'button');
    node.type = 'button';
    node.setAttribute('aria-label',label);
    node.addEventListener('click',action);
    return node;
  }

  function filter(group, title, options) {
    const field = element('fieldset',filters);
    element('legend',field,title);
    for (const [key,label] of options) {
      const wrap = element('label',field);
      const input = element('input',wrap);
      input.type = 'checkbox';
      wrap.append(doc.createTextNode(label));
      input.addEventListener('change',() => {
        if (input.checked) filterSort[group].add(key);
        else filterSort[group].delete(key);
        applyFilter();
      });
    }
  }

  function previewRange(card,id,config) {
    const frame = element('div',card,null,'deploy-range-preview');
    const controls = element('div',frame,null,'deploy-card-controls');
    for (const [isSkill,label] of [[false,'普通范围'],[true,'技能范围']]) {
      const toggle = button(controls,label,label,() => {skillMode=isSkill;render();});
      toggle.dataset.control = isSkill ? 'range-skill' : 'range-normal';
      toggle.setAttribute('aria-pressed',String(skillMode === isSkill));
    }
    const cells = operatorRangePreview(catalog,id,config,{row:0,col:0},1,skillMode);
    if (!cells.length) {element('small',frame,'暂无配置范围');return;}
    const minCol = Math.min(0,...cells.map(cell => cell.col)), maxCol = Math.max(0,...cells.map(cell => cell.col));
    const minRow = Math.min(0,...cells.map(cell => cell.row)), maxRow = Math.max(0,...cells.map(cell => cell.row));
    const grid = element('div',frame,null,'deploy-range-grid');
    grid.style.gridTemplateColumns = `repeat(${maxCol-minCol+1},1fr)`;
    grid.setAttribute('role','img');
    grid.setAttribute('aria-label',`朝右时覆盖 ${cells.length} 格`);
    const positions = new Set(cells.map(cellKey));
    for (let row = maxRow; row >= minRow; row--) {
      for (let col = minCol; col <= maxCol; col++) {
        const cell = element('span',grid);
        if (positions.has(cellKey({row,col}))) cell.classList.add('in-range');
        if (!row && !col) cell.classList.add('origin');
      }
    }
  }

  function addControls(card,id,unit,config,edit) {
    const phase = element('div',card,null,'deploy-card-controls');
    phase.setAttribute('aria-label','精英阶段');
    for (const [index] of unit.phases.entries()) {
      const toggle = button(phase,`精${index}`,`${unit.name} 精英阶段 ${index}`,
        () => edit({...config,phase:index}));
      toggle.dataset.control = `phase-${index}`;
      toggle.setAttribute('aria-pressed',String(config.phase === index));
    }
    const available = new Set(availableSkills(unit,config.phase).map(([key]) => key));
    const bar = element('div',card,null,'deploy-card-controls');
    unit.skills.forEach(([key],index) => {
      const skill = catalog.skills[key];
      const toggle = button(bar,null,`${unit.name} · ${skill.name}`,() => edit({...config,skill:key}));
      toggle.dataset.control = `skill-${index}`;
      toggle.title = skill.name;
      toggle.disabled = !available.has(key);
      toggle.setAttribute('aria-pressed',String(config.skill === key));
      addSkillIcon(doc,toggle,catalog,skill,index+1);
    });
    if (unit.skills.length) {
      const levels = element('select',bar);
      levels.dataset.control = 'level';
      levels.setAttribute('aria-label',`${unit.name} 技能等级`);
      const max = config.phase === 2 ? 10 : config.phase === 1 ? 7 : 4;
      for (let level = 1; level <= max; level++) {
        const opt = element('option',levels,level > 7 ? `专${level - 7}` : `Lv.${level}`);
        opt.value = String(level);
      }
      levels.value = String(config.level);
      levels.addEventListener('change',() => edit({...config,level:Number(levels.value)}));
    }
    const range = button(bar,'▦',`查看 ${unit.name} 的配置范围`,() => {expandedRange=expandedRange===id?'':id;render();});
    range.dataset.control = 'range';
    range.setAttribute('aria-expanded',String(expandedRange === id));
    if (expandedRange === id) previewRange(card,id,config);
  }

  function card(id,unit) {
    const item = element('article',null,null,'deploy-card');
    item.dataset.operator = id;
    const head = element('div',item,null,'deploy-card-heading');
    addPortrait(doc,head,unit,catalog.snapshotId);
    const body = element('div',head,null,'deploy-card-identity');
    element('strong',body,unit.name);
    element('small',body,`${professions[unit.profession] || '—'} · ${'★'.repeat(unit.rarity)}`);
    const added = Boolean(squad[id]);
    const config = squad[id] ?? drafts.get(id) ?? configure(unit);
    const toggle = button(head,added ? '−' : '+',`${added ? '移出编队' : '加入编队'} · ${unit.name}`,() => onAdd(id,config));
    toggle.dataset.control = 'add';
    toggle.setAttribute('aria-pressed',String(added));
    item.classList.toggle('in-squad',added);
    addControls(item,id,unit,config,value => {
      if (added) onConfigure(id,value);
      else {drafts.set(id,configure(unit,value));render();}
    });
    return item;
  }

  function render() {
    const visible = matches.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
    const active = doc.activeElement, activeId = active?.closest('[data-operator]')?.dataset.operator,
      activeControl = active?.dataset.control;
    const scroll = list.scrollTop;
    list.replaceChildren(...visible.map(([id,unit]) => card(id,unit)));
    if (!matches.length) element('p',list,'没有符合条件的干员','empty-state');
    list.scrollTop = scroll;
    if (activeId && activeControl) {
      [...list.children].find(node => node.dataset.operator === activeId)
        ?.querySelector(`[data-control="${activeControl}"]`)?.focus({preventScroll:true});
    }
    counter.textContent = `${page + 1}/${Math.max(1,Math.ceil(matches.length / PAGE_SIZE))} · ${matches.length} 人`;
    prev.disabled = !page;
    next.disabled = (page + 1) * PAGE_SIZE >= matches.length;
  }

  function applyFilter() {
    page = 0;
    const query = normalizeSearchText(search.value);
    if (query) searchIndex ??= createSearchIndex(candidates, operatorSearchFields);
    matches = (query ? searchIndex.search(query) : candidates).filter(([,unit]) =>
      (!filterSort.profession.size || filterSort.profession.has(unit.profession)) &&
      (!filterSort.rarity.size || filterSort.rarity.has(unit.rarity)));
    list.scrollTop = 0;
    render();
  }

  filter('profession','职业',Object.entries(professions));
  filter('rarity','星级',Array.from({length:6},(_,index) => [index+1,`${index+1}★`]));
  search.addEventListener('input',event => {if (!event.isComposing) applyFilter();});
  prev.addEventListener('click',() => {page--;list.scrollTop=0;render();});
  next.addEventListener('click',() => {page++;list.scrollTop=0;render();});
  return {
    update(nextSquad) {squad = nextSquad;render();},
    setCatalog(next, nextSquad) {
      catalog = next;
      squad = nextSquad;
      candidates = eligible(catalog.units);
      searchIndex = undefined;
      drafts.clear();
      applyFilter();
    },
  };
}
