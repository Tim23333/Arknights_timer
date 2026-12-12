import {preference, reportDiagnostic} from '../../shared/api/diagnostics.mjs';
import {bindWorkbenchToggle} from '../../shared/components/workbenchToggles.mjs';
import {observedAttribute} from '../../shared/components/attributeValue.mjs';
import {createMapRenderer} from '../../shared/map/renderer.mjs';
import {entityColumnValue, formatValue} from '../../shared/data/model.mjs';
import {operatorVisual} from '../../shared/map/operators.mjs';
import {createPager} from '../../shared/components/pagination.mjs';
import {createSourceMeta} from '../../shared/data/sourceMeta.mjs';
import {createTableRenderer} from '../../shared/components/tableRenderer.mjs';
import {createSearchIndex, normalizeSearchText} from '../../shared/search/index.mjs';
import {enemyExample, previewDetail, previewMap, previewScene} from './previewData.mjs';
import {loadImagePack} from './imagePack.mjs';
import {lineupEquipment, operatorEquipment, protocolBoardPresentation, protocolHandPresentation} from './inventory.mjs';
import {createEquipmentStrip, renderEquipmentCell} from './equipmentStrip.mjs';
import {battlePlacementSnapshot, combatPhases, garrisonPieceDisplay, hasGarrisonBoard, lineupSnapshot,
  battleForDisplay, combatEnemySample, enemyPatchForBattle, garrisonBoardForDisplay, handForScene,
  retainPreparation, shopForScene, stagedPhases} from './preparation.mjs';
import {createOperationLog, legacyOperations} from './operationLog.mjs';
import {showShopHistory} from './shopHistory.mjs';
import {createArchiveOperationSource} from './archiveQueries.mjs';
import {createGarrisonAnalytics} from './analytics/panel.mjs';
import {reportBattle} from './analytics/report.mjs';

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

function maxFrame(...frames) {
  const known = frames.filter(Number.isInteger);
  return known.length ? Math.max(...known) : undefined;
}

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
    destroy: renderer.destroy,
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

export function createGarrisonWorkspace(document, {getById = id => document.getElementById(id), openContent, openDetail, notifyPreparation, notifyWarning, visible = () => true, preview = false}) {
  restorePanelState(document.getElementById('page-garrison'));
  const find = name => getById('garrison-' + name);
  const scenario = find('scenario');
  const previewRound = find('preview-round');
  const make = (tag, className, text) => {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (text !== undefined) item.textContent = text;
    return item;
  };
  const set = (name, text) => {
    const element = find(name);
    if (element.textContent !== text) element.textContent = text;
  };
  const show = (name, visible) => { find(name).hidden = !visible; };
  let map, lineupTable, previewTable, enemyTable, operationLog, enemyMeta, analytics;
  let renderedShop, renderedShopMetrics, renderedShopImagePack;
  let renderedPreviewRounds, renderedPreviewRows, previewScope;
  let previewDataKey, previewItems = [], previewSearchIndex;
  let visibleForecast = new Map();
  const search = find('preview-search');
  const reminder = find('prep-reminder');
  reminder.onchange = bindWorkbenchToggle(reminder, 'preparationReminder');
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
  let live, displayedBattle, retained, enemySample, enemyPatch, renderedScene, selectedReport, historyScene;
  const columnVisible = col => selectedColumns.get(col.key) ?? (preview ? col.default !== false : liveEnemyColumns.has(col.key));
  const getScene = () => preview ? previewScene(scenario.value) : liveScene(displayedBattle);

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

  function acceptEnemySample(patch) {
    enemyPatch = enemyPatchForBattle(live, patch);
    const data = enemyPatch ? {...displayedBattle, battleEnemies:enemyPatch.battleEnemies,
      battleClock:{sourceFrame:enemyPatch.latestKnownFrame}, fieldStates:enemyPatch.fieldStates} : displayedBattle;
    enemySample = combatEnemySample(enemySample, data, Boolean(enemyPatch));
  }

  function enemyView(data) {
    const sample = enemySample?.sample;
    const fieldStates = enemyPatch?.fieldStates ?? data.fieldStates;
    return {
      enemies: sample?.items.map(item => ({
        ...item, name: item.name || item.enemyId,
        x: item.position?.x, y: item.position?.y,
        attributes: {0: item.maxHp, 1: item.attack, 2: item.defense, 3: item.resistance},
        columns: {
          eid: item.enemyId,
          hp: item.maxHp == null ? formatValue(item.hp) : `${formatValue(item.hp)} / ${formatValue(item.maxHp)}`,
          pos: position(item.position || {}),
        },
      })),
      fieldStates: {...data.fieldStates, battleEnemies:enemySample?.record ?? fieldStates?.battleEnemies},
      enemyReadFailed: combatPhases.includes(data.phase) && fieldStates?.battleEnemies?.collectionState === 'unavailable',
      frame: sample?.sourceFrame,
      latestFrame: maxFrame(enemyPatch?.latestKnownFrame, sample?.sourceFrame, data.battleClock?.sourceFrame),
    };
  }

  function liveScene(data) {
    if (data?.status !== 'active' && data?.status !== 'old') {
      const finished = data?.lastBattle;
      if (!finished?.captureSessionId) return {ready: false, players: [], records: []};
      const interrupted = finished.finished === false;
      const presentation = garrisonBoardForDisplay(retained, finished);
      return {...finished, map:presentation.map, mapOld:true, shop:undefined, ready:true,
        settlement: interrupted ? '采集已中断' : '本局已结束',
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
    const saved = combat && data.lastPreparation?.round === data.round && data.lastPreparation.seat === data.selfSeat
      ? data.lastPreparation : null;
    const previousHand = localCommerce?.hand ?? saved?.hand?.items;
    const hasCurrentHand = Array.isArray(memoryHand) && data.fieldStates?.chessState?.collectionState === 'current';
    const deployedNow = combat && ownBoard ? battlePlacementSnapshot(data) : null;
    const deployment = combat && ownBoard ? deployedNow ?? layout?.deployment : null;
    const tableLineup = preparing ? prepared : deployment ?? localCommerce?.lineup ?? saved?.lineup;
    const squadNames = data.betaReport?.captureSessionId === data.captureSessionId
      ? data.betaReport?.capture?.protocol_squad_names : undefined;
    const storedInventory = inventory ?? saved?.preparationInventory;
    const board = protocolBoardPresentation(storedInventory, data.stageId, data.modeId, imagePack, squadNames);
    const lineup = lineupEquipment(describeLineup(tableLineup?.items, data.stageId, data.modeId),
      board, data.stageId, data.modeId, imagePack);
    const lineupOld = preparing && Boolean(prepared)
      && (!lineupNow || data.status === 'old' || lineupNow.state === 'last_known');
    const deploymentOld = Boolean(deployment)
      && (!deployedNow || data.status === 'old' || deployedNow.state === 'last_known');
    const {map: displayMap, old: mapOld} = garrisonBoardForDisplay(retained, data);
    const currentShop = shopForScene(data);
    const shop = currentShop ?? (preparing || combat ? localCommerce?.shop : undefined) ?? (combat ? saved : undefined);
    return {
      ready: true, settlement: data !== live ? '采集已中断' : undefined,
      players, ...localOperations(data), recordsVersion:data.recordsVersion,
      phase: data.phaseLabel, round: data.round,
      stageId: data.stageId, modeId: data.modeId, session: data.captureSessionId, state: data.meta.collectionState,
      lineup, combat, ...enemyView(data),
      mapLineup: combat ? describeLineup(deployment?.items, data.stageId, data.modeId)
        : ownBoard && preparing && lineup ? lineup.filter(item => item.onBoard !== false) : [],
      allyLayout: combat ? {state: deploymentOld ? 'last_known' : deployment?.state, sourceFrame: deployment?.sourceFrame}
        : {state: lineupOld ? 'last_known' : prepared?.state},
      lineupPlacedOnly: tableLineup?.placedOnly, lineupState: tableLineup?.state,
      deployedLineup: Boolean(deployment),
      lineupOld: (deployment ? deploymentOld : !preparing || lineupOld) || data.status === 'old',
      handOld: !hasCurrentHand || !preparing || data.status === 'old',
      hand: handForScene(data, previousHand, storedInventory),
      preparationInventory: storedInventory, inventoryHistorical: !preparing || data.status === 'old',
      squadNames,
      previewEnemies: planned, enemyPlan: data.enemyPlan,
      shopOld: Boolean(shop && (!currentShop || data.status === 'old' || data.fieldStates?.shop?.collectionState === 'last_known')),
      observer: data.observer, map: displayMap,
      mapOld,
      mapKey: JSON.stringify([data.captureSessionId, data.stageId, data.selfSeat, data.observedSeatCode,
        data.meta?.captureMode, displayMap?.originX, displayMap?.originY, displayMap?.rows, displayMap?.cols]),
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
    const markers = !map.realTimeEnabled ? [] : [
      ...(scene.mapLineup ?? []).map(item => marker(item, 'ally')),
      ...(scene.combat ? scene.enemies ?? [] : []).map(item => marker(item, 'enemy')),
    ];
    return {...board, key, available: true, markers, sources: {
      allyLayout: {...scene.allyLayout, state:scene.mapOld ? 'last_known' : scene.allyLayout?.state},
      enemyLayout: {
        state: scene.mapOld || scene.state === 'last_known' ? 'last_known' : scene.fieldStates?.battleEnemies?.collectionState,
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

  function drawShopMetrics(shop) {
    const {coin, level, paidRefreshCount, freeRefreshUsedCount, frozen,
      paidRefreshTotal, freeRefreshUsedTotal} = shop ?? {};
    const signature = JSON.stringify([coin, level, paidRefreshCount, freeRefreshUsedCount, frozen,
      paidRefreshTotal, freeRefreshUsedTotal, shop?.refreshCountsBasis, shop?.observedRefreshCount,
      shop?.observedRefreshTotal, shop?.unclassifiedRefreshCount]);
    if (renderedShopMetrics === signature) return;
    renderedShopMetrics = signature;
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
    const [symbol, label] = {true: ['✓', '已冻结'], false: ['×', '未冻结'], unknown: ['—', '冻结状态未知']}[freezeState];
    freeze.dataset.state = freezeState;
    freeze.textContent = symbol;
    freeze.setAttribute('aria-label', label);
    freeze.title = label;
  }

  function drawShop(scene) {
    const shop = scene.shop;
    set('shop-title', scene.shopOld ? '本席商店 · 战备记录' : '本席商店');
    drawShopMetrics(shop);
    const signature = JSON.stringify([shop?.slotCount, shop?.items]);
    if (signature === renderedShop && imagePack === renderedShopImagePack) return;
    renderedShop = signature;
    renderedShopImagePack = imagePack;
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
      priceLabel.append(token, make('span', '', price == null ? '—' : String(price)));
      priceLabel.setAttribute('aria-label', price == null ? '价格未知' : `${price} 金币`);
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
    const signature = JSON.stringify([scene.session, scene.hand, scene.stageId, scene.modeId, inventory?.hand, inventory?.seat,
      inventory?.observedAt, scene.inventoryHistorical, scene.handOld, inventory ? scene.squadNames : null]);
    if (signature === renderedHand && imagePack === renderedHandPack) return;
    renderedHand = signature;
    renderedHandPack = imagePack;
    const hand = find('hand-cards');
    const offsets = new Map([...hand.querySelectorAll('[data-equipment-key]')].map(strip =>
      [strip.dataset.equipmentKey, strip.scrollLeft]));
    const activeKey = hand.contains(document.activeElement) ? document.activeElement.dataset.equipmentKey : null;
    const restore = [];
    let focusStrip;
    const sync = protocolHandPresentation(inventory, scene.stageId, scene.modeId, imagePack, scene.squadNames);
    const observed = sync && inventoryTime(sync.observedAt);
    const remaining = new Set(sync?.items ?? []);
    const syncOperators = new Map([...remaining].filter(item => item.kind === 'operator').map(item => [item.id, item]));
    function drawCard({label, portrait, fallback}, piece, equipment, substitute, fromSync) {
      const card = make('li', 'garrison-good garrison-hand-card');
      const img = paintImage(portrait, 'garrison-portrait', 64, 64, fallback);
      const name = make('strong', '', label);
      const historical = fromSync ? scene.inventoryHistorical : scene.handOld;
      const source = historical ? '战备记录' : fromSync ? observed : null;
      name.title = [label, substitute ? '临时替代' : null, source].filter(Boolean).join(' · ');
      card.append(img.hidden ? make('span', '', label[0]) : img, name);
      const items = equipment.items ?? [];
      if (items.length || equipment.text === '未装备') {
        const strip = createEquipmentStrip(document, items);
        if (strip.tabIndex === 0) {
          const key = JSON.stringify([scene.session, scene.selfSeat, piece.id, piece.chessId, items]);
          strip.dataset.equipmentKey = key;
          if (offsets.get(key)) restore.push([strip, offsets.get(key)]);
          if (activeKey === key) focusStrip = strip;
        }
        card.append(strip);
      } else if (equipment.text) card.append(make('small', '', equipment.text));
      return card;
    }
    const cards = (scene.hand ?? []).map(piece => {
      const recorded = syncOperators.get(piece.id);
      if (recorded) remaining.delete(recorded);
      const equipment = operatorEquipment(piece, recorded, scene.stageId, scene.modeId, imagePack);
      return drawCard(chessDisplay(scene, piece), piece, equipment, piece.squadType === 1, equipment.synced);
    });
    // Independent observations can arrive between two shop reads. Mark their own time.
    for (const item of remaining) cards.push(drawCard(item, item,
      {text:item.equipmentText, items:item.equipmentItems}, false, true));
    hand.replaceChildren(...cards);
    for (const [strip, offset] of restore) strip.scrollLeft = offset;
    focusStrip?.focus({preventScroll:true});
  }

  function drawPreview(scene) {
    const follow = Number.isInteger(scene.round) ? scene.round : null;
    const plan = scene.enemyPlan;
    const rounds = [...new Set([...(plan?.rounds ?? []), ...(follow ? [follow] : [])])].sort((a, b) => a - b);
    const scope = preview ? scenario.value : scene.session;
    if (previewScope !== scope) {
      previewScope = scope;
      renderedPreviewRows = undefined;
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
    const coverage = plan?.roundStates;
    const status = coverage?.[selected]?.state;
    let coverageText = '';
    if (all && coverage) {
      const labels = {unavailable:'未取得', partial:'部分取得', last_known:'上次已知', empty:'确认无敌人'};
      coverageText = Object.entries(labels).map(([state, label]) => {
        const affected = rounds.filter(round => coverage[round]?.state === state);
        return affected.length ? `${label} · 第 ${affected.join('、')} 回合` : '';
      }).filter(Boolean).join('　');
    } else if (status) {
      coverageText = {unavailable:'尚未取得该回合预告', partial:'该回合已取得部分预告',
        last_known:'正在显示该回合上次已知的预告', empty:'已确认该回合没有预告敌人'}[status] ?? '';
    }
    set('preview-coverage', coverageText);
    show('preview-coverage', Boolean(coverageText));
    const fallback = preview && scene.frame == null ? scene.enemies : scene.previewEnemies;
    const query = normalizeSearchText(search.value);
    const entries = (all ? rounds : [selected]).map(round =>
      [round, plan?.byRound?.[round] ?? (round === follow ? fallback : undefined)]);
    const record = groupRecord(scene, 'enemyPreview');
    // These forecast columns have no logic-frame freshness budget.
    const dataKey = JSON.stringify([all, entries, plan?.bosses]);
    const rowsSignature = JSON.stringify([record.collectionState ?? record.state,
      record.code, record.reason, query, [...hiddenPreviewColumns]]);
    if (dataKey === previewDataKey && rowsSignature === renderedPreviewRows) return;
    renderedPreviewRows = rowsSignature;
    if (dataKey !== previewDataKey) {
      previewDataKey = dataKey;
      previewItems = entries.flatMap(([round, rows]) => previewRows(rows, plan?.bosses, round)
        .map(row => ({...row, originalId:row.id, id:round + '/' + row.id, round})));
      previewSearchIndex = undefined;
    }
    if (query) previewSearchIndex ??= createSearchIndex(previewItems, {
      name:{values:row => row.name, weight:0.75, pinyin:true},
      id:{values:row => row.enemyId, weight:0.25, priority:true},
    });
    const items = query ? previewSearchIndex.search(query, {preserveOrder:true}) : previewItems;
    visibleForecast = new Map(items.map(row => [row.id, row]));
    const columns = all ? [column('round', '回合', 85), ...previewDetailColumns] : previewDetailColumns;
    previewTable.update(columns.filter(col => !hiddenPreviewColumns.has(col.key)), items,
      (item, col) => col.key === 'round' ? item.round : observedAttribute(previewCell(item, col.key), record));
  }

  function render(only = null) {
    if (!visible()) return;
    const scene = getScene();
    renderedScene = scene;
    const combat = preview ? scene.frame != null : scene.combat;
    if (!only || only('garrison-shop')) drawShop(scene);
    if (!only || only('garrison-hand')) drawHand(scene);
    if (!only || only('garrison-analytics')) analytics.update(live, scene);
    else if (analytics.miniOpen()) analytics.update(live, null, false);

    const lineupTitle = scene.deployedLineup ? '已部署干员' : '战备阵容';
    if (!only || only('garrison-lineup')) {
      set('lineup-title', lineupTitle);
      find('lineup-table').setAttribute('aria-label', lineupTitle);
      if (find('lineup').open) drawLineup(scene);
    }
    if (!only || only('garrison-preview-panel')) drawPreview(scene);

    if (!only || only('garrison-battle-panel')) {
      enemyMeta.update({sourceFrame: scene.frame, latestKnownFrame: scene.latestFrame ?? scene.frame});
      show('table-actions', Boolean(enemyColumns?.length));
      find('enemy-table').parentElement.hidden = !combat;
      show('battle-message', !combat);
      show('enemy-read-failure', Boolean(scene.enemyReadFailed));
      drawEnemies(scene);
    }

    if (!only || only('garrison-map-panel')) {
      set('map-title', combat ? '战区地图' : '战备布局');
      if (find('map-panel').open) drawMap(scene);
    }
    if ((!only || only('garrison-record')) && find('record').open) drawRecords(scene);
  }

  function drawLineup(scene) {
    lineupTable.update(lineupColumns, scene.lineup || [], (item, col) => {
      if (col.key === 'equipmentText') {
        const equipment = item.equipmentText ?? '装备未采集';
        if (['装备未采集','—'].includes(equipment)) return equipment;
        const historical = scene.inventoryHistorical && (item.equipmentFromPreparation || !scene.deployedLineup);
        const text = equipment + (historical ? '（战备记录）' : scene.lineupOld ? '（上次采集）' : '');
        return item.equipmentItems?.length ? {text, content:{items:item.equipmentItems, session:scene.session}} : text;
      }
      return observedAttribute(col.key === 'position' ? position(item) : item[col.key] ?? '—',
        {collectionState:scene.lineupState ?? scene.allyLayout?.state ?? scene.state}, scene.lineupOld || scene.state === 'last_known' || !!scene.settlement);
    });
  }

  function drawMap(scene) {
    const view = getMap(scene);
    map.update(view, view.key);
  }

  function redrawEnemyPanels(visible) {
    if (!visible || !renderedScene?.combat || !map
        || (!find('battle-panel').open && !find('map-panel').open)) return;
    const scene = {...renderedScene, ...enemyView(displayedBattle)};
    enemyMeta.update({sourceFrame:scene.frame, latestKnownFrame:scene.latestFrame});
    show('enemy-read-failure', Boolean(scene.enemyReadFailed));
    drawEnemies(scene);
    if (find('map-panel').open) drawMap(scene);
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
    historyScene.operationSource = createArchiveOperationSource(report);
    redraw();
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
      const snapshot = reportBattle(live);
      showHistory(snapshot?.betaReport ?? snapshot, !preview);
    };
    initReport();
    map = createMapRenderer(find('map'), {
      deferOffscreen: true,
      adaptiveDepth: !preview,
      emptyGrid: {rows: 6, cols: 10},
      portrait: (item, visual) => imagePack.image(item.characterId) || visual?.icon,
      preferPortrait: true,
      onRealTimeChange: preview ? undefined : () => {
        if (visible() && find('map-panel').open) drawMap(getScene());
      },
    });
    loadImagePack().then(source => {
      imagePack = source;
      if (visible()) render();
    }).catch(error => {
      void reportDiagnostic('ui.asset_unavailable', error);
      // 资源缺失会让名称/图标静默回退，必须让用户知道一次，而不是只留在控制台。
      notifyWarning?.('卫戍图标未载入，已用备用图标');
    });
    lineupTable = pagedTable(find('lineup-table'), '战备阵容', {emptyMessage:'', renderContent:renderEquipmentCell});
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
      emptyMessage: '暂无场上敌人数据。',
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
    enemyMeta = createSourceMeta(find('enemy-meta'), {showStatus:false});
    scenario.onchange = () => {
      find('operation-filter').value = '';
      render();
    };

  }

  const observedBattle = (snapshot, current) => !current && snapshot?.status === 'active'
    ? {...snapshot, status:'old', meta:{...snapshot.meta, collectionState:'last_known'}}
    : snapshot;

  return {
    setActive(active) { map?.setActive(active); analytics?.setActive(active); },
    updateMini(snapshot, current) {
      if (analytics?.miniOpen()) analytics.update(observedBattle(snapshot, current), null, false);
    },
    show(columns, snapshot, current = true, visible = true, patch = null, only = null) {
      live = observedBattle(snapshot, current);
      displayedBattle = battleForDisplay(live);
      const lastBattle = displayedBattle?.lastBattle;
      const boardSnapshot = !displayedBattle?.captureSessionId && lastBattle?.captureSessionId
        ? {...lastBattle, status:'old'} : displayedBattle;
      retained = retainPreparation(retained, boardSnapshot);
      acceptEnemySample(patch);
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
      render(only);
    },
    updateEnemies(patch, visible) {
      if (preview) return;
      if (!patch) {
        enemyPatch = null;
        enemySample = undefined;
        redrawEnemyPanels(visible);
        return;
      }
      if (!enemyPatchForBattle(live, patch)) return;
      acceptEnemySample(patch);
      redrawEnemyPanels(visible);
    },
    disconnectEnemies(visible) {
      if (!enemyPatch) return;
      enemyPatch = null;
      if (enemySample) enemySample = {...enemySample, record:{...enemySample.record, collectionState:'last_known'}};
      redrawEnemyPanels(visible);
    },
    destroy() { analytics?.closeMini(); operationLog?.destroy(); enemyTable?.destroy(); previewTable?.destroy(); lineupTable?.destroy(); map?.destroy(); },
  };
}
