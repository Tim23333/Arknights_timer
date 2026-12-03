import {preference, reportDiagnostic} from '../../shared/api/diagnostics.mjs';
import {observedAttribute} from '../../shared/components/attributeValue.mjs';
import {createMapRenderer} from '../../shared/map/renderer.mjs';
import {entityColumnValue, formatValue} from '../../shared/data/model.mjs';
import {operatorVisual} from '../../shared/map/operators.mjs';
import {createPager} from '../../shared/components/pagination.mjs';
import {createSourceMeta} from '../../shared/data/sourceMeta.mjs';
import {createTableRenderer} from '../../shared/components/tableRenderer.mjs';
import {enemyExample, previewDetail, previewMap, previewScene} from './previewData.mjs';
import {loadImagePack} from './imagePack.mjs';
import {lineupEquipment, operatorEquipment, protocolBoardPresentation, protocolHandPresentation} from './inventory.mjs';
import {battlePlacementSnapshot, combatPhases, garrisonPieceDisplay, hasGarrisonBoard, layoutKey, lineupSnapshot,
  retainPreparation, shopForScene, stagedPhases} from './preparation.mjs';
import {createOperationLog, legacyOperations} from './operationLog.mjs';
import {exportShopReport, showShopHistory} from './shopHistory.mjs';
import {createGarrisonAnalytics} from './analytics/panel.mjs';

const column = (key, label, width) => ({key, label, width});
const lineupColumns = [column('name', '干员', 138), column('position', '格位（列, 行）', 114),
  column('directionName', '朝向', 76), column('equipmentText', '已穿戴装备', 210)];
const previewColumns = [
  column('name', '敌人', 190), column('enemyId', '敌人 ID', 200), column('count', '预告数量', 92),
  column('actionIndex', '出怪动作序号', 116), column('typeCode', '敌人类型', 128),
  column('hp', '预览生命', 158), column('attack', '预览攻击', 97), column('defense', '预览防御', 97),
  column('resistance', '预览法抗', 97), column('skills', '预览技能', 230),
];
const previewDetailColumns = [
  ...previewColumns.map(col => ({...col, freshnessPolicy: {confirmedWhenPresent: true}})),
  column('detail', '详情', 79),
];
const sourcePlayerColumn = column('sourcePlayer', '来源玩家', 104);
const liveEnemyColumns = new Set(['row', 'name', 'eid', 'hp', 'pos', 'attr_1', 'attr_2', 'attr_3']);
const position = item => item.x == null || item.y == null ? '—' : `(${formatValue(item.x)}, ${formatValue(item.y)})`;
const bossLabels = new Map([['boss', '普通 Boss'], ['hidden', '隐藏 Boss 候选']]);
const syncTimeFormat = new Intl.DateTimeFormat('zh-CN', {hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23'});

function inventoryTime(value) {
  const time = Date.parse(value);
  return Number.isFinite(time) ? '战备同步 ' + syncTimeFormat.format(time) : '战备同步';
}

export function previewCell(item, key) {
  if (key === 'typeCode') return bossLabels.get(item.bossRole) ?? item.typeCode ?? '';
  if (['name', 'enemyId', 'count', 'actionIndex'].includes(key)) return item[key] ?? '';
  const details = item.preview;
  if (!details) return '';
  let value;
  if (key === 'skills') {
    value = details.skills?.join('、') ?? '';
  } else if (key === 'hp') {
    const [hp, maxHp] = [details.hp, details.maxHp].map(number => Number.isFinite(number) ? formatValue(number) : '');
    value = hp && maxHp ? hp + ' / ' + maxHp : hp || (maxHp ? '上限 ' + maxHp : '');
  } else {
    value = Number.isFinite(details[key]) ? formatValue(details[key]) : '';
  }
  return value;
}

export function previewRows(rows, bosses, round) {
  const spawns = (rows ?? []).map((item, index) => ({...item, id: item.id ?? `${round}:${index}`}));
  const leaders = [];
  if (Number.isInteger(round)) {
    for (const [role, boss] of Object.entries(bosses ?? {})) {
      if (boss.round !== round || !bossLabels.has(role)) continue;
      const matching = spawns.filter(row => boss.enemyId && row.enemyId === boss.enemyId && row.preview && row.count == null);
      const item = matching.length === 1 ? spawns.splice(spawns.indexOf(matching[0]), 1)[0] : {};
      leaders.push({...item, id: item.id ?? `boss:${round}:${role}:${boss.id}`, bossRole: role,
        enemyId: boss.enemyId, name: item.name ?? boss.name, portraitEnemyId: boss.portraitEnemyId});
    }
  }
  return [...leaders, ...spawns];
}

function pagedTable(table, label, options) {
  const renderer = createTableRenderer(table, options);
  let view;
  const draw = () => {
    const page = pager.slice(view.items);
    renderer.update(view.columns, page.items, view.cell, page.offset);
  };
  const pager = createPager(label, draw, 5);
  table.parentElement.before(pager.element);
  return {
    firstPage: pager.first,
    update(columns, items, cell) {
      pager.element.hidden = !items.length;
      view = {columns, items, cell};
      draw();
    },
  };
}

function restorePanelState(page) {
  const key = 'garrison.openPanels';
  const panels = [...page.querySelectorAll('details[id]')];
  const view = page.ownerDocument.defaultView;
  try {
    const saved = JSON.parse(view.sessionStorage.getItem(key) ?? '[]');
    if (Array.isArray(saved)) {
      const openPanels = new Set(saved);
      for (const panel of panels) panel.open = openPanels.has(panel.id);
    }
  } catch (error) {
    void reportDiagnostic('ui.preference_unavailable', error);
  }
  page.addEventListener('toggle', event => {
    if (!panels.includes(event.target)) return;
    try {
      const opened = panels.filter(panel => panel.open).map(panel => panel.id);
      view.sessionStorage.setItem(key, JSON.stringify(opened));
    } catch (error) {
      void reportDiagnostic('ui.preference_unavailable', error);
    }
  }, true);
}

export function createGarrisonWorkspace(document, {openContent, openDetail, notifyPreparation, notifyWarning, preview = false}) {
  restorePanelState(document.getElementById('page-garrison'));
  const find = name => document.getElementById('garrison-' + name);
  const scenario = find('scenario');
  const previewRound = find('preview-round');
  const make = (tag, className, text) => {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (text !== undefined) item.textContent = text;
    return item;
  };
  const set = (name, text) => { find(name).textContent = text; };
  const show = (name, visible) => { find(name).hidden = !visible; };
  let map, lineupTable, previewTable, enemyTable, operationLog, enemyMeta, analytics;
  let renderedShop, renderedShopImagePack;
  let renderedPreviewRounds, previewScope;
  let visibleForecast = new Map();
  const search = find('preview-search');
  const reminder = find('prep-reminder');
  const preferenceKey = 'garrison.preparationReminder';
  reminder.checked = preference(() => localStorage.getItem(preferenceKey) === 'true', false);
  reminder.onchange = () => preference(() => localStorage.setItem(preferenceKey, String(reminder.checked)));
  let remindedSession, reminded = new Set();
  function resumeReminders(session) {
    if (remindedSession === session) return;
    remindedSession = session;
    try {
      const saved = JSON.parse(sessionStorage.getItem('garrison.remindedRounds') ?? 'null');
      reminded = new Set(saved?.session === session && Array.isArray(saved.rounds) ? saved.rounds : []);
    } catch (error) {
      void reportDiagnostic('ui.preference_unavailable', error);
      reminded = new Set();
    }
  }
  let enemyColumns;
  const selectedColumns = new Map();
  const hiddenPreviewColumns = new Set();
  let imagePack = {image: () => '', definition: () => null};
  let live, retained, selectedReport, historyScene;
  const columnVisible = col => selectedColumns.get(col.key) ?? (preview ? col.default !== false : liveEnemyColumns.has(col.key));
  const getScene = () => preview ? previewScene(scenario.value) : liveScene(live);

  function describeLineup(items, stageId, modeId) {
    return items?.map(item => {
      const {label, characterId} = chessDisplay({stageId, modeId}, item);
      const {x, y, directionCode: direction} = item.position ?? item;
      return {...item, name: label,
        characterId, x, y, direction,
        directionName: ['上', '右', '下', '左'][direction]};
    });
  }

  function localOperations(battle) {
    const report = battle.captureSessionId && battle.betaReport?.captureSessionId === battle.captureSessionId
      ? battle.betaReport : null;
    const seat = [1,2,3,4].includes(battle.selfSeat) ? battle.selfSeat : report?.capture?.self;
    const archived = report?.capture?.self === seat ? report?.records : null;
    return {selfSeat:seat, records:battle.records ?? archived ?? []};
  }

  function liveScene(data) {
    if (data?.status !== 'active' && data?.status !== 'old') {
      const finished = data?.lastBattle;
      if (!finished?.captureSessionId) return {ready: false, players: [], records: []};
      const interrupted = finished.finished === false;
      return {...finished, shop: undefined, ready: true, settlement: interrupted ? '采集已中断' : '本局已结束',
        squadNames:finished.betaReport?.capture?.protocol_squad_names,
        phase: interrupted ? '采集已中断' : '已结束', session: finished.captureSessionId, ...localOperations(finished),
        players: (finished.players ?? []).map(player => ({...player, id: player.seat}))};
    }
    const players = (data.players || []).map(player => ({...player, id: player.seat}))
      .sort((a, b) => Number(b.id === data.selfSeat) - Number(a.id === data.selfSeat) || a.id - b.id);
    const {preview: preparation, commerce, layout, inventory} = retained ?? {};
    const combat = combatPhases.includes(data.phase);
    const preparing = stagedPhases.includes(data.phase);
    const planned = data.enemyPreview ?? (combat ? preparation?.enemies : undefined);
    const lineupNow = Number.isInteger(data.selfSeat) ? lineupSnapshot(data) : null;
    const prepared = lineupNow ?? layout?.lineup;
    const localCommerce = commerce?.round === data.round && commerce?.seat === data.selfSeat ? commerce : null;
    const singleView = /^(mode_single_|mode_training_)/.test(data.modeId ?? '')
      && players.length === 1 && players[0].id === data.selfSeat;
    const ownBoard = Number.isInteger(data.selfSeat)
      && (singleView || data.selfSeat === data.observedSeatCode);
    const memoryHand = data.chessState?.hand;
    const previousHand = localCommerce?.hand;
    const hasCurrentHand = Array.isArray(memoryHand) && data.fieldStates?.chessState?.collectionState === 'current';
    const deployedNow = combat && ownBoard ? battlePlacementSnapshot(data) : null;
    const deployment = combat && ownBoard ? deployedNow ?? layout?.deployment : null;
    const tableLineup = preparing ? prepared : deployment ?? localCommerce?.lineup;
    const squadNames = data.betaReport?.captureSessionId === data.captureSessionId
      ? data.betaReport?.capture?.protocol_squad_names : undefined;
    const board = protocolBoardPresentation(inventory, data.stageId, data.modeId, imagePack, squadNames);
    const lineup = lineupEquipment(describeLineup(tableLineup?.items, data.stageId, data.modeId),
      board, data.stageId, data.modeId, imagePack);
    const lineupOld = preparing && Boolean(prepared)
      && (!lineupNow || data.status === 'old' || lineupNow.state === 'last_known');
    const deploymentOld = Boolean(deployment)
      && (!deployedNow || data.status === 'old' || deployedNow.state === 'last_known');
    const mapNow = hasGarrisonBoard(data.map) ? data.map : null;
    const battleEnemies = data.battleEnemies?.items.map(item => ({
      ...item, name: item.name || item.enemyId,
      x: item.position?.x, y: item.position?.y,
      attributes: {0: item.maxHp, 1: item.attack, 2: item.defense, 3: item.resistance},
      columns: {
        eid: item.enemyId,
        hp: item.maxHp == null ? formatValue(item.hp) : `${formatValue(item.hp)} / ${formatValue(item.maxHp)}`,
        pos: position(item.position || {}),
      },
    }));
    const shop = shopForScene(data);
    return {
      ready: true,
      players, ...localOperations(data), recordsVersion:data.recordsVersion,
      phase: data.phaseLabel, round: data.round,
      stageId: data.stageId, modeId: data.modeId, session: data.captureSessionId, state: data.meta.collectionState,
      lineup, enemies: battleEnemies, combat,
      mapLineup: combat ? describeLineup(deployment?.items, data.stageId, data.modeId)
        : ownBoard && preparing && lineup ? lineup.filter(item => item.onBoard !== false) : [],
      allyLayout: combat ? {state: deploymentOld ? 'last_known' : deployment?.state, sourceFrame: deployment?.sourceFrame}
        : {state: lineupOld ? 'last_known' : prepared?.state},
      lineupPlacedOnly: tableLineup?.placedOnly, lineupState: tableLineup?.state,
      deployedLineup: Boolean(deployment),
      lineupOld: (deployment ? deploymentOld : !preparing || lineupOld) || data.status === 'old',
      handOld: !hasCurrentHand || !preparing || data.status === 'old',
      hand: inventory && !hasCurrentHand ? undefined : Number.isInteger(data.selfSeat) ? memoryHand ?? previousHand : undefined,
      preparationInventory: inventory, inventoryHistorical: !preparing || data.status === 'old',
      squadNames,
      previewEnemies: planned, enemyPlan: data.enemyPlan,
      fieldStates: data.fieldStates, observer: data.observer, map: mapNow ?? layout?.map,
      mapOld: !mapNow || data.status === 'old' || data.fieldStates?.map?.collectionState === 'last_known',
      mapKey: layoutKey(data),
      frame: data.battleEnemies?.sourceFrame, latestFrame: data.battleClock?.sourceFrame,
      battleClock: data.battleClock,
      shop: shop && {...shop, items: shop.items.map(item => {
        const identity = shop.characterIdentities?.[item.chessId];
        const {label, portrait} = chessDisplay(data, {...item, ...identity});
        return [label === item.chessId ? `商品槽 ${item.slotId + 1}` : label,
          portrait, item.price, item.slotId, identity?.squadType === 1];
      })},
    };
  }

  function getMap(scene) {
    if (preview) return previewMap(scene, scenario.value);
    const key = scene.mapKey ?? 'garrison:idle';
    const board = scene.map;
    if (!hasGarrisonBoard(board)) return {key, available: false};
    const marker = (item, kind) => ({...item, kind,
      x: item.x - board.originX, y: item.y - board.originY});
    const markers = [
      ...(scene.mapLineup ?? []).map(item => marker(item, 'ally')),
      ...(scene.combat ? scene.enemies ?? [] : []).map(item => marker(item, 'enemy')),
    ];
    return {...board, key, available: true, markers, sources: {
      allyLayout: scene.allyLayout ?? {},
      enemyLayout: {
        state: scene.state === 'last_known' ? 'last_known' : scene.fieldStates?.battleEnemies?.collectionState,
        sourceFrame: scene.frame,
      },
    }};
  }

  function paintImage(key, className, width, height, fallback = '') {
    const source = imagePack.image(key) || fallback;
    const image = make('img', className);
    image.alt = '';
    image.width = width;
    image.height = height;
    if (source) image.src = source;
    else image.hidden = true;
    return image;
  }

  function groupRecord(scene, key) {
    return scene.fieldStates?.[key] ?? {collectionState:scene.state};
  }

  function drawShop(scene) {
    const shop = scene.shop;
    const signature = JSON.stringify(shop);
    if (signature === renderedShop && imagePack === renderedShopImagePack) return;
    renderedShop = signature;
    renderedShopImagePack = imagePack;
    const {coin, level, paidRefreshCount, freeRefreshUsedCount, frozen,
      paidRefreshTotal, freeRefreshUsedTotal} = shop ?? {};
    set('coin', formatValue(coin));
    set('shop-level', level == null ? '—' : `Lv.${level}`);
    set('paid-refresh', formatValue(paidRefreshCount));
    set('free-refresh', formatValue(freeRefreshUsedCount));
    set('paid-refresh-total', formatValue(paidRefreshTotal));
    set('free-refresh-total', formatValue(freeRefreshUsedTotal));
    const sequenceOnly = shop?.refreshCountsBasis === 'protocol_sequence';
    find('refresh-title').closest('.garrison-refresh-field').toggleAttribute('data-sequence-only', sequenceOnly);
    set('observed-refresh', formatValue(shop?.observedRefreshCount));
    set('observed-refresh-total', formatValue(shop?.observedRefreshTotal));
    find('refresh-title').title = sequenceOnly ? '本局接入后，同回合货架序号的增量。付费与免费类型未知。'
      : shop?.refreshCountsBasis === 'observed'
      ? `本局接入后的已确认刷新${shop.unclassifiedRefreshCount ? ` · 本回合 ${shop.unclassifiedRefreshCount} 次类型未确认` : ''}`
      : '';
    const freeze = find('freeze');
    const freezeState = typeof frozen === 'boolean' ? String(frozen) : 'unknown';
    const [symbol, label] = {true: ['√', '已冻结'], false: ['×', '未冻结'], unknown: ['—', '冻结状态未知']}[freezeState];
    freeze.dataset.state = freezeState;
    freeze.textContent = symbol;
    freeze.setAttribute('aria-label', label);
    freeze.title = label;
    const panel = find('shop');
    const coinImage = imagePack.image('coin');
    panel.toggleAttribute('data-coin', Boolean(coinImage));
    if (coinImage) panel.style.setProperty('--shop-coin-sprite', `url("${coinImage}")`);
    else panel.style.removeProperty('--shop-coin-sprite');
    const goods = find('goods');
    goods.replaceChildren();
    if (!shop) return;
    const occupied = new Map(shop.items.map((item, index) => [item[3] ?? index, item]));
    const capacity = Math.max(shop.slotCount ?? 0, ...Array.from(occupied.keys(), slot => slot + 1));
    goods.style.setProperty('--garrison-slots', String(Math.max(1, capacity)));
    goods.append(...Array.from({length: capacity}, (_, slot) => {
      const item = make('li', 'garrison-good');
      item.dataset.slot = String(slot);
      const product = occupied.get(slot);
      if (!product) {
        item.classList.add('garrison-good-empty');
        item.append(make('span', '', '空槽'));
        return item;
      }
      const [label, imageId, price, , backup] = product;
      const fallback = imageId?.startsWith('char_')
        ? operatorVisual({kind: 'ally', characterId: imageId})?.icon : '';
      const priceLabel = make('b', '');
      const token = make('span', 'garrison-coin garrison-coin-small');
      token.setAttribute('aria-hidden', 'true');
      priceLabel.append(token, make('span', '', String(price)));
      priceLabel.setAttribute('aria-label', `${price} 金币`);
      const portrait = paintImage(imageId, 'garrison-portrait', 64, 64, fallback);
      const name = make('strong', '', label);
      name.title = backup ? `${label} · 临时替代` : label;
      item.append(portrait.hidden ? make('span', '', label[0]) : portrait, name, priceLabel);
      return item;
    }));
  }

  function chessDisplay(scene, item) {
    const definition = imagePack.definition(scene.stageId, scene.modeId, item.chessId);
    return garrisonPieceDisplay(item, definition, scene.stageId, scene.modeId);
  }

  let renderedHand, renderedHandPack;
  function drawHand(scene) {
    const inventory = scene.preparationInventory;
    const signature = JSON.stringify([scene.hand, scene.stageId, scene.modeId, inventory?.hand, inventory?.seat,
      inventory?.observedAt, scene.inventoryHistorical, scene.handOld, inventory ? scene.squadNames : null]);
    if (signature === renderedHand && imagePack === renderedHandPack) return;
    renderedHand = signature;
    renderedHandPack = imagePack;
    const sync = protocolHandPresentation(inventory, scene.stageId, scene.modeId, imagePack, scene.squadNames);
    const observed = sync && inventoryTime(sync.observedAt);
    const remaining = new Set(sync?.items ?? []);
    const syncOperators = new Map([...remaining].filter(item => item.kind === 'operator').map(item => [item.id, item]));
    function drawCard({label, portrait, fallback}, equipment, substitute, fromSync) {
      const card = make('li', 'garrison-good garrison-hand-card');
      const img = paintImage(portrait, 'garrison-portrait', 64, 64, fallback);
      const name = make('strong', '', label);
      name.title = label;
      card.append(img.hidden ? make('span', '', label[0]) : img, name);
      if (substitute) card.append(make('small', '', '临时替代'));
      if (equipment) card.append(make('small', 'garrison-hand-equipment', equipment));
      const historical = fromSync ? scene.inventoryHistorical : scene.handOld;
      if (fromSync || historical) card.append(make('small', '', historical ? '战备记录' : observed));
      return card;
    }
    const cards = (scene.hand ?? []).map(piece => {
      const recorded = syncOperators.get(piece.id);
      if (recorded) remaining.delete(recorded);
      const equipment = operatorEquipment(piece, recorded, scene.stageId, scene.modeId, imagePack);
      return drawCard(chessDisplay(scene, piece), equipment.text, piece.squadType === 1, equipment.synced);
    });
    // Independent observations can arrive between two shop reads. Mark their own time.
    for (const item of remaining) cards.push(drawCard(item, item.equipmentText, false, true));
    find('hand-cards').replaceChildren(...cards);
  }

  function drawPreview(scene) {
    const follow = Number.isInteger(scene.round) ? scene.round : null;
    const plan = scene.enemyPlan;
    const rounds = [...new Set([...(plan?.rounds ?? []), ...(follow ? [follow] : [])])].sort((a, b) => a - b);
    const scope = preview ? scenario.value : scene.session;
    if (previewScope !== scope) {
      previewScope = scope;
      previewRound.value = '';
      previewTable.firstPage();
    }
    const signature = JSON.stringify([follow, rounds]);
    if (signature !== renderedPreviewRounds) {
      renderedPreviewRounds = signature;
      const selection = previewRound.value;
      previewRound.replaceChildren(new Option(follow ? `选择回合 · 当前第 ${follow} 回合` : '选择回合', ''),
        new Option('全部回合', 'all'), ...rounds.map(round => new Option(`第 ${round} 回合`, round)));
      if (selection === 'all') previewRound.value = 'all';
      if (rounds.includes(Number(selection))) previewRound.value = selection;
    }
    previewRound.disabled = !rounds.length;
    if (!find('preview-panel').open) return;
    const all = previewRound.value === 'all';
    const selected = previewRound.value ? Number(previewRound.value) : follow;
    const fallback = preview && scene.frame == null ? scene.enemies : scene.previewEnemies;
    const query = search.value.trim().toLowerCase();
    const items = [];
    for (const round of all ? rounds : [selected]) {
      const rows = plan?.byRound?.[round] ?? (round === follow ? fallback : undefined);
      for (const row of previewRows(rows, plan?.bosses, round)) {
        if (query && ![row.name,row.enemyId].some(value => String(value ?? '').toLowerCase().includes(query))) continue;
        items.push({...row, originalId:row.id, id:round + '/' + row.id, round});
      }
    }
    visibleForecast = new Map(items.map(row => [row.id, row]));
    const columns = all ? [column('round', '回合', 85), ...previewDetailColumns] : previewDetailColumns;
    previewTable.update(columns.filter(col => !hiddenPreviewColumns.has(col.key)), items,
      (item, col) => col.key === 'round' ? item.round : observedAttribute(previewCell(item, col.key), groupRecord(scene, 'enemyPreview')));
  }

  function render() {
    const scene = getScene();
    const ready = preview ? scene.players.length > 0 : scene.ready;
    const inSession = ready && !scene.settlement;
    const old = scene.state === 'last_known';
    const combat = preview ? scene.frame != null : scene.combat;
    drawShop(scene);
    drawHand(scene);
    analytics.update(live, scene);

    const lineupTitle = scene.deployedLineup ? '已部署干员' : '战备阵容';
    set('lineup-title', lineupTitle);
    find('lineup-table').setAttribute('aria-label', lineupTitle);
    if (find('lineup').open) drawLineup(scene);
    drawPreview(scene);

    const enemyOld = old || scene.fieldStates?.battleEnemies?.collectionState === 'last_known';
    const battleItems = combat ? scene.enemies : undefined;
    const battleStatus = !inSession ? '等待对局' : combat ? '等待有效样本' : '尚未作战';
    enemyMeta.update({sourceFrame: scene.frame, latestKnownFrame: scene.latestFrame ?? scene.frame},
      Array.isArray(battleItems) ? enemyOld ? '最后有效样本 · 旧' : '本次读取成功' : battleStatus);
    show('table-actions', Boolean(enemyColumns?.length));
    find('enemy-table').parentElement.hidden = !combat || !Array.isArray(battleItems);
    show('battle-message', !combat || !Array.isArray(battleItems));
    set('battle-message', combat ? '正在等待当前战斗的场上敌人数据。' : '进入作战后显示场上敌人。');
    drawEnemies(scene);

    set('map-title', combat ? '战区地图' : '战备布局');
    if (find('map-panel').open) drawMap(scene);
    if (find('record').open) drawRecords(scene);
  }

  function drawLineup(scene) {
    lineupTable.update(lineupColumns, scene.lineup || [], (item, col) => {
      if (col.key === 'equipmentText') {
        const equipment = item.equipmentText ?? '装备未采集';
        if (['装备未采集','—'].includes(equipment)) return equipment;
        if (scene.inventoryHistorical && (item.equipmentFromPreparation || !scene.deployedLineup)) return equipment + '（战备记录）';
        return scene.lineupOld ? equipment + '（上次采集）' : equipment;
      }
      return observedAttribute(col.key === 'position' ? position(item) : item[col.key] ?? '—',
        {collectionState:scene.lineupState ?? scene.allyLayout?.state ?? scene.state}, scene.lineupOld || scene.state === 'last_known' || !!scene.settlement);
    });
  }

  function drawMap(scene) {
    const view = getMap(scene);
    map.update(view, view.key);
  }

  function drawEnemies(scene) {
    if (!find('battle-panel').open) return;
    const combat = preview ? scene.frame != null : scene.combat;
    const items = combat ? scene.enemies ?? [] : [];
    const columns = (enemyColumns || []).filter(col => col.key !== 'detail' && columnVisible(col));
    if (preview) columns.splice(Math.min(2, columns.length), 0, sourcePlayerColumn);
    const names = new Map(scene.players.map(player => [player.id, player.name]));
    const rows = preview ? items.map(item => ({...item, ...enemyExample(item, names)})) : items;
    if (preview) columns.push(column('detail', '详情', 64));
    enemyTable.update(columns, rows, (item, col, index) => {
      const value = entityColumnValue(item, col, index);
      if (col.key === 'row') return value;
      const group = groupRecord(scene, 'battleEnemies');
      const fieldId = col.fieldId ?? 'enemy.' + col.key;
      const record = item.fieldStates?.[fieldId] ?? group;
      return {...observedAttribute(value, record, scene.state === 'last_known' || group.collectionState === 'last_known' || !!scene.settlement), fieldId};
    });
  }

  function setColumnOptions(host, columns, visible, change) {
    const options = columns.filter(col => col.key !== 'detail').map(col => {
      const label = make('label', '');
      const input = make('input', '');
      input.type = 'checkbox';
      input.setAttribute('role', 'switch');
      input.checked = visible(col);
      input.onchange = () => change(col.key, input.checked);
      label.append(input, make('span', '', col.label));
      return label;
    });
    host.replaceChildren(...options);
  }

  function setEnemyColumns(columns) {
    if (columns === enemyColumns) return;
    enemyColumns = columns;
    setColumnOptions(find('column-options'), columns || [], columnVisible, (key, visible) => {
      selectedColumns.set(key, visible);
      drawEnemies(getScene());
    });
  }

  function drawRecords(scene) {
    const selected = historyScene && !currentReportCatalog(historyScene.catalogKey)
      ? {...historyScene, stageId:undefined} : historyScene;
    operationLog?.update(selected ?? scene,imagePack);
  }

  function selectOperationReport(report, local, source) {
    if (selectedReport === report) return;
    selectedReport = report;
    historyScene = report ? {session:source, historical:true, round:report.capture?.round, selfSeat:report.capture?.self,
      stageId:report.capture?.stageId, modeId:report.capture?.modeId, squadNames:report.capture?.protocol_squad_names,
      catalogKey:report.capture?.garrisonCatalogKey,
      records:report.records ?? legacyOperations(report)} : null;
    const redraw = () => { if (find('record').open) drawRecords(getScene()); };
    redraw();
    if (!report || !local || report.records || report.shopHistory || !report.shopHistoryRef) return;
    historyScene.message = '正在读取本局商店记录…';
    redraw();
    void exportShopReport(report,true).then(full => {
      if (selectedReport !== report) return;
      historyScene.records = legacyOperations(full);
      historyScene.message = full.shopHistoryStatus === 'unavailable' ? '本局商店记录不可读。' : '';
      redraw();
    }).catch(error => {
      void reportDiagnostic('ui.request_failed',error);
      if (selectedReport === report) { historyScene.message = '本局商店记录读取失败。'; redraw(); }
    });
  }

  const currentReportCatalog = key => imagePack.catalogKey && imagePack.catalogKey === key;
  const showHistory = (report, local) => showShopHistory(document, openContent, report, local,
      (id, row, piece) => chessDisplay({stageId:currentReportCatalog(report?.capture?.garrisonCatalogKey)
        ? row.stageId ?? report?.capture?.stageId : undefined,
        modeId:row.modeId ?? report?.capture?.modeId}, piece ?? {chessId:id}).label,
      row => {
        const snapshot = row.preparationInventory;
        if (!currentReportCatalog(report?.capture?.garrisonCatalogKey) ||
            snapshot?.source !== 'protocol_preparation' || snapshot.session !== report?.captureSessionId || snapshot.seat !== row.seat
            || snapshot.round !== row.round || snapshot.phase !== row.phase
            || snapshot.refreshSeq !== row.seq || snapshot.goodsType !== row.goodsType) return null;
        const sync = protocolHandPresentation(snapshot, row.stageId ?? report?.capture?.stageId,
          row.modeId ?? report?.capture?.modeId, imagePack, report?.capture?.protocol_squad_names);
        if (!sync) return null;
        const names = sync.items.map(item => item.equipmentText ? item.label + '（' + item.equipmentText + '）' : item.label);
        if (sync.unplacedCount) names.push(`${sync.unplacedCount} 件位置未确认`);
        return inventoryTime(sync.observedAt) + ' · ' + (names.join('、') || '空');
      });
  function initReport() {
    analytics ??= createGarrisonAnalytics(find('analytics'), {preview, showHistory, onSource:selectOperationReport, strategyImage: bandId => imagePack.image(bandId)});
  }
  document.defaultView?.breezeDesktop?.miniWindow?.('status').then(state => {
    if (state.open && !analytics) {
      initReport();
      analytics.update(live, null, false);
    }
  }).catch(error => {
    void reportDiagnostic('ui.action_failed', error);
    notifyWarning?.('无法读取独立简报状态');
  });
  function initialize() {
    scenario.closest('label').hidden = !preview;
    find('shop-history').onclick = () => {
      const snapshot = live?.status === 'waiting' ? live.lastBattle : live;
      showHistory(snapshot?.betaReport ?? snapshot, !preview);
    };
    initReport();
    map = createMapRenderer(find('map'), {
      emptyGrid: {rows: 6, cols: 10},
      portrait: (item, visual) => imagePack.image(item.characterId) || visual?.icon,
    });
    loadImagePack().then(source => {
      imagePack = source;
      if (document.getElementById('page-garrison').classList.contains('active')) render();
    }).catch(error => {
      void reportDiagnostic('ui.asset_unavailable', error);
      // 资源缺失会让名称/图标静默回退，必须让用户知道一次，而不是只留在控制台。
      notifyWarning?.('卫戍图标未载入，已用备用图标');
    });
    lineupTable = pagedTable(find('lineup-table'), '战备阵容', {emptyMessage: ''});
    previewTable = pagedTable(find('preview-table'), '卫戍战备预告', {
      showFit: true,
      enemyPortraits: true,
      emptyMessage: '该回合暂无已确认的敌人预告。',
      onDetail: id => {
        const item = visibleForecast.get(id);
        if (!item) return;
        const scene = getScene();
        const example = preview && scene.enemies?.find(enemy => enemy.id === item.originalId && enemy.initialized);
        if (example) return openDetail(example, previewDetail(example, scene));
        const details = make('dl', 'forecast-details');
        const sources = {level_manager:'关卡计划', protocol_opening:'开局计划', scene_sync:'当场预告'};
        for (const [label, value] of [['敌人 ID', item.enemyId], ['出怪回合', item.round],
          ['首次观测回合', item.firstSeenRound], ['来源', sources[item.source] ?? item.source ?? (item.bossRole ? 'Boss 计划' : undefined)],
          ['归属席位', item.ownerSeat], ['战区', item.warzone], ['预览来源帧', item.preview?.sourceFrame]]) {
          if (value != null) details.append(make('dt', '', label), make('dd', '', String(value)));
        }
        openContent?.(item.name || item.enemyId || '敌人预告', details);
      },
    });
    setColumnOptions(find('preview-column-options'), previewColumns, col => !hiddenPreviewColumns.has(col.key),
      (key, visible) => {
        if (visible) hiddenPreviewColumns.delete(key);
        else hiddenPreviewColumns.add(key);
        drawPreview(getScene());
      });
    search.oninput = () => { previewTable.firstPage(); drawPreview(getScene()); };
    previewRound.onchange = () => {
      previewTable.firstPage();
      drawPreview(getScene());
    };
    find('preview-panel').ontoggle = () => {
      const panel = find('preview-panel');
      if (panel.open) drawPreview(getScene());
    };
    enemyTable = pagedTable(find('enemy-table'), '卫戍战时敌人', {
      showFit: true,
      enemyPortraits: true,
      emptyMessage: '当前有效样本中没有场上敌人。',
      onDetail: id => {
        if (!preview) return;
        const scene = getScene();
        const item = scene.enemies?.find(enemy => enemy.id === id);
        if (item && (scene.frame != null || item.initialized)) openDetail(item, previewDetail(item, scene));
      },
    });
    find('battle-panel').addEventListener('toggle', event => {
      if (event.currentTarget.open) drawEnemies(getScene());
    });
    operationLog = createOperationLog(find('operation-rounds'),find('operation-filter'),chessDisplay);
    for (const [key, draw] of [['lineup',drawLineup], ['record',drawRecords], ['map-panel',drawMap]]) {
      find(key).ontoggle = event => { if (event.currentTarget.open) draw(getScene()); };
    }
    enemyMeta = createSourceMeta(find('enemy-meta'));
    scenario.onchange = () => {
      find('operation-filter').value = '';
      render();
    };

  }

  return {
    show(columns, snapshot, current = true, visible = true) {
      live = !current && snapshot?.status === 'active'
        ? {...snapshot, status:'old', meta:{...snapshot.meta, collectionState:'last_known'}}
        : snapshot;
      retained = retainPreparation(retained, live);
      if (current && live?.status === 'active' && live.captureSessionId && Number.isInteger(live.round)
          && stagedPhases.includes(live.phase)) {
        resumeReminders(live.captureSessionId);
        if (reminder.checked && !reminded.has(live.round)) {
          reminded.add(live.round);
          preference(() => sessionStorage.setItem('garrison.remindedRounds', JSON.stringify({session:remindedSession, rounds:[...reminded]})));
          notifyPreparation?.(live.round);
        }
      }
      if (!visible) {
        if (analytics?.miniOpen()) analytics.update(live, null, false);
        return;
      }
      if (!map) initialize();
      setEnemyColumns(columns);
      render();
    },
    destroy() { analytics?.closeMini(); map?.destroy(); },
  };
}
