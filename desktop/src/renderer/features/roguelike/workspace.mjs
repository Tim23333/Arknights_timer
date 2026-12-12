import {createPager} from '../../shared/components/pagination.mjs';
import {loadResourceCatalog, removeUnavailableImage, resourceUrl} from '../../shared/resources/catalog.mjs';
import {reportDiagnostic} from '../../shared/api/diagnostics.mjs';
import {createFormationWorkspace} from './formation.mjs';
import {roguelikeLevelTopic} from './nodeFollow.mjs';

const catalogUrl = '/api/resources/roguelike-catalog';
const themeId = /^rogue_\d+$/;
const resources = [
  {key:'life',label:'目标生命',iconId:'hud-hp'}, {key:'shield',label:'护盾',iconId:'shield'},
  {key:'hope',label:'希望',iconId:'hud-population'}, {key:'gold',label:'源石锭',iconId:'hud-gold'},
];
const legacyRelicGrades = {a:'α', b:'β', c:'γ'};
const itemTypes = new Map([
  ['RELIC','藏品'], ['CAPSULE','剧目'], ['DICE_TYPE','骰子'], ['TOTEM','密文板'],
  ['FRAGMENT','思绪'], ['COPPER','通宝'], ['SCRAP','零件'],
]);
const nodeTypes = new Map([[1,'作战'],[2,'紧急作战'],[4,'首领'],[8,'商店'],[16,'休整'],[32,'事件'],
  [64,'宝藏'],[128,'娱乐'],[512,'许愿'],[2048,'远行'],[8192,'传送门'],[16384,'任务']]);

export function currentRoguelike(source, snapshot) {
  return source === 'pc' && snapshot?.meta?.captureSource === 'pc' &&
    snapshot.meta.collectionState === 'current' && snapshot.runId && themeId.test(snapshot.topicId) ? snapshot : null;
}

export function roguelikeResourceRows(snapshot) {
  const values = snapshot?.resources ?? {};
  const extras = Array.isArray(snapshot?.extraResources) ? snapshot.extraResources : [];
  const used = new Set();
  return [...resources,...extras].flatMap(spec => {
    const {key,label,iconId,maxKey,format,detail} = spec ?? {};
    if (typeof key !== 'string' || typeof label !== 'string' || used.has(key) ||
        (key === 'shield' && !Object.hasOwn(values,key))) return [];
    used.add(key);
    const value = format === 'text' ? nodeText(values[key]) || '—' : number(values[key]);
    // Target HP preserves the legacy single-value display if its maximum is hidden.
    const maximum = maxKey && value !== '—' && (key !== 'life' || Number.isFinite(values[maxKey]))
      ? '/' + number(values[maxKey]) : '';
    const icon = typeof iconId === 'string' && (/^(?:hud-|rogue_)/.test(iconId) ? iconId : `${snapshot?.topicId}_${iconId}`);
    return [{key,label,icon,text:value + maximum, detail:nodeText(detail)}];
  });
}

export function resolveItemIcon(row, catalogItems, hasIcon) {
  const id = row.itemId ?? row.id;
  const ownIcon = [row.iconId, row.itemIconGroupId, id].find(key => key && hasIcon(key));
  if (ownIcon || row.type !== 'RELIC') return ownIcon;

  const variant = /^(rogue_\d+_relic_legacy_\d+)_([abc])$/.exec(id);
  if (!variant) return undefined;
  const [, baseId, grade] = variant;
  const base = catalogItems?.[baseId];
  if (base?.type !== 'RELIC' || !base.name || row.name !== base.name + '-' + legacyRelicGrades[grade]) return undefined;
  return [base.iconId, base.itemIconGroupId, baseId].find(key => key && hasIcon(key));
}

export function battleTopic(source, stage) {
  if (source !== 'pc' || stage?.meta?.captureSource !== 'pc' || stage.meta.collectionState !== 'current') return null;
  return roguelikeLevelTopic(stage.stage?.levelId);
}

export function roguelikeBattlePayload(topic, payload, stage, session) {
  const meta = payload?.meta;
  if (!session || meta?.sessionId !== session) return undefined;
  if (meta.captureSource === 'pc') return payload;
  // Aggregated stage fields may omit the transport. Require the PC stage
  // identity, session and policy generation before admitting those fields.
  if (topic === 'stage_global' && meta.captureSource == null && battleTopic('pc', stage)
      && stage.meta.sessionId === session && Number.isInteger(meta.policyGeneration)
      && stage.meta.policyGeneration === meta.policyGeneration) return payload;
  return undefined;
}

export function currentChoices(event, catalog) {
  if (!event?.stepId || !Array.isArray(event.options)) return [];
  return event.options.flatMap(option => {
    if (!option || option.visible === false) return [];
    const copy = catalog?.choices?.[option.choiceId];
    const title = option.title ?? copy?.title;
    if (!title) return [];
    const explanation = option.locked === true ? option.lockedCoverDesc ?? copy?.lockedCoverDesc
      : option.description ?? copy?.description;
    return [{title, explanation, locked:option.locked, hints:option.hints}];
  });
}

function element(document, tag, text = '', className = '') {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function gameText(document, tag, text, className = 'rogue-game-text') {
  const node = element(document, tag, '', className);
  if (typeof text !== 'string' || /\{\d+(?::[^}]+)?\}/.test(text)) return node;
  let part = node, end = 0;
  for (const match of text.matchAll(/<[^<>]+>/g)) {
    part.append(text.slice(end, match.index));
    const tone = /^<@ro\d+\.(get|lose)>$/.exec(match[0]);
    if (tone) {
      part = element(document, 'span', '', 'rogue-' + tone[1]);
      node.append(part);
    } else if (match[0] === '</>') part = node;
    end = match.index + match[0].length;
  }
  part.append(text.slice(end));
  return node;
}

const nodeText = value => typeof value === 'string' ? value : '';
const positionText = (x,y) => Number.isInteger(x) && Number.isInteger(y) ? `坐标 (${x}, ${y})` : '';

function number(value) {
  return Number.isFinite(value) ? String(value) : '—';
}

export function createRoguelikeWorkspace(root, {request}) {
  const document = root.ownerDocument;
  const panel = root.querySelector('#roguelike-overview') ?? root;
  const find = key => panel.querySelector(`[data-rogue="${key}"]`);
  const set = (key, text) => { if (find(key).textContent !== text) find(key).textContent = text; };
  const itemSection = find('item-section');
  const formation = createFormationWorkspace(find('formation'), find('operators'), () => active);
  const select = find('catalog-theme');
  const images = new Map();
  const catalogs = new Map();
  let listLoading = false, listError = false, iconsRequested = false;
  let retryIconsAfter = 0;
  let topics = [], source, live, activeTopic, browseTopic = '';
  let scope = 'held', kind = 'relic', layout = 'list', ticketKind = 'RECRUIT_TICKET';
  let initialized, itemSignature;
  let active = false, resourcesChanged = false, displayedTopics;
  const renderedNodeParts = new Map();
  const pager = createPager('物品', renderItems, 20);
  find('pager').append(pager.element);

  function image(id, size, className) {
    const asset = images.get('roguelike/' + id);
    if (!asset) return null;
    const img = element(document, 'img', '', className);
    img.src = resourceUrl(asset);
    img.alt = '';
    img.width = img.height = size;
    img.loading = 'lazy';
    img.addEventListener('error',removeUnavailableImage,{once:true});
    return img;
  }

  function itemImage(row, size, className, catalogItems) {
    const key = resolveItemIcon(row, catalogItems, id => images.has('roguelike/' + id));
    return key ? image(key, size, className) : null;
  }

  function loadImages() {
    if (iconsRequested || performance.now() < retryIconsAfter) return;
    iconsRequested = true;
    loadResourceCatalog().then(record => {
      for (const entry of record.entries) {
        if (!entry.id.startsWith('roguelike/')) continue;
        images.set(entry.id, entry);
        for (const id of entry.gameIds ?? []) images.set('roguelike/' + id, entry);
      }
      resourcesChanged = true;
      if (active && initialized) { renderProgress(); renderNodes(); renderTickets(); renderItems(); }
    }).catch(error => {
      iconsRequested = false;
      retryIconsAfter = performance.now() + 30000;
      void reportDiagnostic('ui.asset_unavailable',error);
    });
  }

  function loadTopics() {
    if (topics.length || listLoading || listError) return;
    listLoading = true;
    request(catalogUrl).then(value => {
      if (!Array.isArray(value?.topics) || !value.topics.length || value.topics.some(topic =>
        !themeId.test(topic.id) || typeof topic.name !== 'string')) throw new Error('主题目录格式无效');
      topics = value.topics;
      resourcesChanged = true;
      if (active) renderTopicOptions();
    }).catch(error => {listError = true;void reportDiagnostic('ui.asset_unavailable',error);}).finally(() => {
      listLoading = false;
      if (active && initialized) { renderProgress(); renderItems(); }
    });
  }

  function loadTopic(topic) {
    if (!topic || !themeId.test(topic) || catalogs.has(topic)) return;
    catalogs.set(topic, 'loading');
    request(catalogUrl + '?topic=' + encodeURIComponent(topic)).then(value => {
      if (value?.id !== topic || !value.items || !value.choices || !value.scenes) throw new Error('主题数据格式无效');
      catalogs.set(topic, value);
    }).catch(error => {catalogs.set(topic,'error');void reportDiagnostic('ui.asset_unavailable',error);}).finally(() => {
      resourcesChanged = true;
      if (active && initialized) { renderProgress(); renderEvent(); renderTickets(); renderItems(); }
    });
  }

  function renderTopicOptions() {
    if (!topics.length || displayedTopics === topics) return;
    displayedTopics = topics;
    select.replaceChildren(...topics.map(topic => new Option(topic.name, topic.id)));
    select.value = browseTopic || activeTopic || topics[0].id;
  }

  function renderTheme() {
    const frame = find('theme');
    const placeholder = frame.querySelector('span');
    const displayed = frame.querySelector('img');
    const assetId = 'theme-' + activeTopic;
    const art = images.get('roguelike/' + assetId);
    const label = live?.themeName || topics.find(topic => topic.id === activeTopic)?.name || '主题';
    if (displayed && art && displayed.getAttribute('src') === resourceUrl(art)) {
      displayed.alt = label;
      if (displayed.complete && displayed.naturalWidth) {
        displayed.hidden = false;
        placeholder.hidden = true;
      }
      return;
    }
    displayed?.remove();
    placeholder.hidden = false;
    if (!art) return;
    const banner = image(assetId, 160);
    banner.alt = label;
    banner.loading = 'eager';
    banner.hidden = true;
    banner.addEventListener('load', () => {
      if (!active || banner.parentElement !== frame) {
        resourcesChanged = true;
        return;
      }
      banner.hidden = false;
      placeholder.hidden = true;
    }, {once:true});
    frame.append(banner);
  }

  function renderProgress() {
    renderTheme();
    set('difficulty', Number.isFinite(live?.difficulty) ? number(live.difficulty) : '—');
    set('run-number', nodeText(live?.runNumber) || '—');
    renderNodes();
    const summary = roguelikeResourceRows(live);
    paintNodePart('resources',JSON.stringify(summary),() => summary.map(({key,label,icon,text,detail}) => {
      const row = element(document, 'div');
      row.dataset.resource = key;
      if (detail) row.title = detail;
      const asset = (icon && image(icon,16)) || (key === 'diceRolls' && image('rogue_2_dice_1',16));
      if (asset) row.append(asset);
      row.append(element(document,'dt',label),element(document,'dd',text));
      return row;
    }),true);
  }

  function renderNodes() {
    const current = live?.currentNode;
    const selection = live?.selectedNode;
    drawNode(current,'node',live?.floor,live?.areaName);
    const collapse = live?.topicId === 'rogue_3' ? live.resources : null;
    find('area').title = Number.isFinite(collapse?.collapseLevel) && Number.isFinite(collapse?.collapseValue)
      ? `坍缩等级 ${collapse.collapseLevel}　坍缩值 ${collapse.collapseValue}` : '';
    const sameArea = Boolean(selection?.zoneId && selection.zoneId === current?.zoneId);
    drawNode(selection,'selected',sameArea ? live?.floor : undefined,sameArea ? live?.areaName : undefined);
    const entry = selection?.entry;
    paintNodePart('selected-entry',JSON.stringify(entry),() => [
      entry?.mode && element(document,'span',entry.mode),
      ...(Array.isArray(entry?.costs) ? entry.costs.flatMap(cost => {
        if (!nodeText(cost.label) || !Number.isFinite(cost.amount) || cost.amount === 0) return [];
        const row = element(document,'span','', 'rogue-node-effect');
        const icon = cost.iconId && image(cost.iconId,16);
        if (icon) row.append(icon);
        row.append(element(document,'span',`${cost.label} ${cost.amount > 0 ? '−' : '+'}${Math.abs(cost.amount)}`));
        return [row];
      }) : []),
      entry?.blockedReason && gameText(document,'span',entry.blockedReason),
    ],true);
  }

  function paintNodePart(key, signature, content, withImages = false) {
    const stamp = withImages ? [signature, images.size] : [signature];
    const previous = renderedNodeParts.get(key);
    if (previous && stamp.every((value,index) => value === previous[index])) return;
    renderedNodeParts.set(key,stamp);
    const children = content().filter(Boolean);
    const host = find(key);
    host.replaceChildren(...children);
    host.hidden = !children.some(child => child.textContent || child.matches('img'));
  }

  function drawNode(node, prefix, defaultFloor, defaultArea) {
    const current = prefix === 'node';
    const coordinate = positionText(node?.x ?? node?.depth,node?.y ?? node?.index);
    const type = nodeText(node?.typeLabel) || nodeTypes.get(node?.renderType) || '';
    const title = nodeText(node?.name);
    const name = (title && title !== coordinate ? title : '') || nodeText(node?.stageName) || type || coordinate;
    set(prefix,name);
    const floor = node?.floor ?? defaultFloor;
    for (const [key,text] of Object.entries({
      [current ? 'floor' : 'selected-floor']:Number.isInteger(floor) ? `第 ${floor} 层` : '',
      [current ? 'area' : 'selected-area']:nodeText(node?.areaName ?? defaultArea),
      [prefix + '-position']:coordinate === name ? '' : coordinate,
      [prefix + '-type']:type === name ? '' : type,
    })) {
      set(key,text);
      find(key).hidden = !text;
    }
    const icon = nodeText(node?.iconId);
    paintNodePart(prefix + '-icon',icon,() => icon ? [image(icon,22)] : [],true);
    const desc = nodeText(node?.description);
    paintNodePart(current ? 'current-node-description' : 'node-description',desc,
      () => desc ? [gameText(document,'span',desc)] : []);
    const effects = Array.isArray(node?.effects) ? node.effects : [];
    paintNodePart(prefix + '-effects',JSON.stringify(effects),() => effects.flatMap(effect => {
      if (!nodeText(effect.name) && !nodeText(effect.description)) return [];
      const row = element(document,'span','','rogue-node-effect');
      const icon = nodeText(effect.iconId) && image(effect.iconId,18);
      if (icon) row.append(icon);
      if (effect.name) row.append(gameText(document,'strong',effect.name));
      if (effect.description) row.append(gameText(document,'span',effect.description,'rogue-node-effect-description'));
      return [row];
    }),true);
  }

  function renderEvent() {
    const event = live?.event;
    const catalog = catalogs.get(activeTopic);
    const choices = currentChoices(event, catalog);
    set('event-title', event?.title || catalog?.scenes?.[event?.sceneId]?.title || '');
    set('event-status', choices.length ? '' : event ? '等待读取当前选项' : '进入事件后显示选项');
    find('event-status').hidden = choices.length > 0;
    find('choices').replaceChildren(...choices.map(choice => {
      const li = element(document, 'li');
      const heading = element(document, 'div', '', 'rogue-choice-heading');
      heading.append(gameText(document, 'strong', choice.title, ''));
      if (typeof choice.locked === 'boolean') heading.append(element(document, 'span',
        choice.locked ? '锁定' : '可选', 'rogue-choice-state'));
      li.append(heading);
      if (choice.explanation) li.append(gameText(document, 'p', choice.explanation));
      if (Array.isArray(choice.hints)) for (const hint of choice.hints) {
        if (typeof hint === 'string' && hint) li.append(gameText(document, 'p', hint));
      }
      return li;
    }));
  }

  function renderTickets() {
    const all = live?.tickets;
    const catalog = catalogs.get(activeTopic);
    const rows = (Array.isArray(all) ? all : []).filter(row => {
      const type = row.type ?? catalog?.items?.[row.itemId]?.type;
      return ticketKind === 'SPECIAL' ? type !== 'RECRUIT_TICKET' && type !== 'UPGRADE_TICKET' : type === ticketKind;
    });
    find('tickets-table').hidden = !rows.length;
    find('tickets-status').hidden = !!rows.length;
    set('tickets-status', Array.isArray(all) ? '当前未采到该分类的券种记录' : '等待券种数据');
    set('obtained', live?.ticketCoverage === 'run' ? '本局获得' : '观测获得');
    set('spent', live?.ticketCoverage === 'run' ? '本局使用' : '观测使用');
    find('tickets').replaceChildren(...rows.map(row => {
      const tr = element(document, 'tr');
      const info = {...catalog?.items?.[row.itemId], ...row};
      const name = element(document, 'td');
      const label = element(document, 'span', '', 'rogue-ticket-label');
      const icon = itemImage(info, 28, 'rogue-ticket-icon');
      if (icon) label.append(icon);
      label.append(element(document, 'span', info.name || row.itemId));
      name.append(label);
      tr.append(name, ...[row.held, row.obtained, row.spent].map(value => element(document, 'td', number(value))));
      return tr;
    }));
  }

  function renderItems() {
    if (!active) return;
    if (!itemSection.open) return;
    select.hidden = scope !== 'catalog';
    const topic = scope === 'catalog' ? select.value : activeTopic;
    loadTopic(topic);
    const catalog = catalogs.get(topic);
    const unavailable = catalog === 'error' || (scope === 'catalog' && listError);
    find('catalog-retry').hidden = !unavailable;
    const special = kind === 'special';
    const owned = special ? live?.specialItems : live?.items;
    const type = special ? catalog?.specialItemType : 'RELIC';
    const entries = scope === 'catalog' ? Object.entries(catalog?.items ?? {}).map(([id, row]) => ({...row, id}))
      : Array.isArray(owned) ? owned.map(row => ({...catalog?.items?.[row.itemId], ...row, id:row.itemId})) : [];
    const filtered = entries.filter(row => row.id && type && row.type === type);
    const page = pager.slice(filtered);
    const total = scope === 'held' && type === 'SCRAP' && Number.isFinite(live?.scrapTotalValue)
      ? `总估价 ${number(live.scrapTotalValue)}` : '';
    set('item-count',[filtered.length ? `${filtered.length} 种` : '',total].filter(Boolean).join('　'));
    set('items-status', page.items.length ? '' : unavailable ? '主题图鉴读取失败'
      : (scope === 'catalog' || (special && live)) && (!catalog || catalog === 'loading') ? '正在读取主题图鉴'
        : scope === 'held' && special && live?.unavailableSections?.includes('specialItems') ? '本局特殊道具读取不可用'
        : scope === 'held' && !Array.isArray(owned) ? '等待持有道具数据' : '暂无符合条件的物品');
    find('items-status').hidden = page.items.length > 0;
    find('pager').hidden = !page.items.length;
    const signature = JSON.stringify([topic, scope, layout, images.size, !!catalog?.items, page.items]);
    if (signature === itemSignature) return;
    itemSignature = signature;
    const items = find('items');
    items.dataset.layout = layout;
    items.replaceChildren(...page.items.map(row => {
      const item = element(document, 'details', '', 'rogue-item');
      const summary = element(document, 'summary');
      const art = element(document, 'span', '', 'rogue-item-art');
      const icon = itemImage(row, 32, 'rogue-item-icon', catalog?.items);
      if (icon) art.append(icon);
      const name = element(document, 'strong', row.name || row.id, 'rogue-item-name');
      name.title = name.textContent;
      const meta = element(document, 'span', '', 'rogue-item-meta');
      meta.append(element(document, 'small', itemTypes.get(row.type) || '特殊道具', 'rogue-item-kind'));
      if (scope === 'held') meta.append(element(document, 'small', `×${number(row.count)}`, 'rogue-item-quantity'));
      if (scope === 'held' && row.type === 'DICE_TYPE' && Number.isInteger(row.rolls)) {
        meta.append(element(document, 'small', `可投掷 ${row.rolls} 次`));
      }
      const description = gameText(document, 'p', row.usage || row.description || '暂无效果说明');
      if (layout === 'grid') description.tabIndex = 0;
      summary.append(art, name, meta);
      item.append(summary, description);
      return item;
    }));
  }

  function choose(dataset, selected) {
    for (const button of panel.querySelectorAll(`[data-rogue-${dataset}]`)) {
      button.setAttribute('aria-pressed', String(button.getAttribute(`data-rogue-${dataset}`) === selected));
    }
  }

  panel.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button === find('catalog-retry')) {
      listError = false;
      retryIconsAfter = 0;
      loadImages();
      for (const [id, value] of catalogs) if (value === 'error') catalogs.delete(id);
      loadTopics(); renderItems(); return;
    }
    const {rogueTicket, rogueScope, rogueKind, rogueLayout} = button.dataset;
    if (rogueTicket) { ticketKind = rogueTicket; choose('ticket', ticketKind); renderTickets(); }
    if (rogueScope) { scope = rogueScope; choose('scope', scope); }
    if (rogueKind) { kind = rogueKind; choose('kind', kind); }
    if (rogueLayout) { layout = rogueLayout; choose('layout', layout); }
    if (rogueScope || rogueKind || rogueLayout) { pager.first(); renderItems(); }
  });
  itemSection.addEventListener('toggle', () => { if (active && itemSection.open) { loadTopics(); loadImages(); renderItems(); } });
  select.addEventListener('change', () => { browseTopic = select.value; pager.first(); renderItems(); });

  return {
    setActive(visible) { active = visible; if (!visible) formation.suspend(); },
    draw(data, fresh, policyGeneration) {
      if (!active) return;
      const nextSource = data.captureEngines?.source;
      const snapshot = data.roguelike;
      const matchesPolicy = policyGeneration == null || snapshot?.meta?.policyGeneration === policyGeneration;
      const nextLive = fresh && matchesPolicy ? currentRoguelike(nextSource, snapshot) : null;
      const nextTopic = nextLive?.topicId || (fresh ? battleTopic(nextSource, data.stage) : null);
      if (initialized && !resourcesChanged && source === nextSource && activeTopic === nextTopic && live === nextLive) {
        formation.refreshIfPending();
        return;
      }
      const runChanged = live?.runId !== nextLive?.runId;
      initialized = true;
      source = nextSource;
      live = nextLive;
      activeTopic = nextTopic;
      resourcesChanged = false;
      renderTopicOptions();
      if (!browseTopic && activeTopic && topics.some(topic => topic.id === activeTopic)) select.value = activeTopic;
      if (runChanged) pager.first();
      loadTopics();
      loadImages();
      if (live) loadTopic(activeTopic);
      formation.draw(live);
      renderProgress(); renderEvent(); renderTickets(); renderItems();
    },
  };
}
