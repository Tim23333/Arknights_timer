import {operatorVisual} from '../../shared/map/operators.mjs';
import {garrisonOperatorName, garrisonTemplates} from './squadIdentity.mjs';

export const stagedPhases = [2, 3, 101, 102, 103];
export const combatPhases = [4, 5, 6, 104];

export function battleForDisplay(snapshot) {
  const last = snapshot?.lastBattle;
  if (['active', 'old'].includes(snapshot?.status) || !last?.captureSessionId || last.finished !== false) {
    return snapshot;
  }
  const fieldStates = Object.fromEntries(Object.entries(last.fieldStates ?? {}).map(([key, field]) =>
    [key, field?.collectionState === 'current' ? {...field, collectionState: 'last_known'} : field]));
  return {...last, status: 'old', phaseLabel: '采集已中断', fieldStates,
    meta: {...last.meta, collectionState: 'last_known'}};
}

export function garrisonPieceDisplay(piece, definition, stageId, modeId) {
  // A substitute can have a different identity from the shop template.
  const template = piece.squadType === 1 ? null : definition;
  const characterId = piece.characterId || template?.characterId;
  const visual = characterId && operatorVisual({kind:'ally', characterId});
  const characterName = garrisonOperatorName(characterId);
  const fixedName = piece.squadType !== 1 && garrisonTemplates(stageId,modeId)?.byChessId.get(piece.chessId)?.[1];
  const matchingTemplate = !piece.characterId || piece.characterId === template?.characterId;
  return {
    label: characterName || visual?.definition.name || (matchingTemplate && template?.name)
      || piece.characterId || fixedName || piece.chessId,
    portrait: piece.characterId || template?.iconId || template?.characterId || null,
    characterId,
    fallback: visual?.icon,
  };
}

// An optional list of equipment IDs on this individual hand observation.
// A missing list in an older snapshot carries no evidence about its equipment.
export function hasHandEquipment(ids) {
  return Array.isArray(ids) && ids.every(id => typeof id === 'string' && id.trim().length > 0);
}

export function handEquipmentText(piece, itemName) {
  const ids = piece.equipment;
  if (!hasHandEquipment(ids)) return '装备未采集';
  if (!ids.length) return '未装备';
  return '装备：' + ids.map(id => itemName(id) || id).join('、');
}

export function hasGarrisonBoard(board) {
  return Boolean(Number.isInteger(board?.rows) && board.rows > 0
    && Number.isInteger(board.cols) && board.cols > 0
    && Number.isInteger(board.originX) && Number.isInteger(board.originY)
    && Array.isArray(board.tiles) && board.tiles.length === board.rows * board.cols);
}

function boardScope(data) {
  return JSON.stringify([data.captureSessionId, data.stageId, data.stageSeed, data.modeId, data.round,
    data.selfSeat, data.observedSeatCode, data.meta?.captureMode]);
}

function boardArea(phase) {
  if ([6, 101, 104].includes(phase)) return 'boss';
  if (phase === 4 || phase === 100 || stagedPhases.includes(phase)) return 'self';
  // Pause and settlement do not identify a new area within the same round.
  return [7, 8, 9].includes(phase) ? null : phase;
}

function canRetainBoard(board, scope, area) {
  return board?.scope === scope && (area === null || board.area === area);
}

function availableBoard(data) {
  const map = data.map;
  // The PC reader can return the entire multiplayer grid while it verifies the local area.
  const wholeFallback = data.meta?.captureMode === 'enhanced' && data.modeId?.startsWith('mode_multi_')
    && map?.scope === 'whole';
  return !wholeFallback && hasGarrisonBoard(map) ? map : undefined;
}

export function garrisonBoardForDisplay(retained, data = {}) {
  const map = availableBoard(data);
  if (map) return {map, old: data.status === 'old' || data.fieldStates?.map?.collectionState === 'last_known'};
  const previous = retained?.board;
  return {map: canRetainBoard(previous, boardScope(data), boardArea(data.phase)) ? previous.map : undefined, old: true};
}

export function lineupSnapshot(data) {
  const synced = Array.isArray(data.lineup)
    ? {items: data.lineup, placedOnly: false, state: data.fieldStates?.lineup?.collectionState} : null;
  const derived = data.preparationLineup;
  if (!Array.isArray(derived?.items)) return synced;
  const state = data.fieldStates?.preparationLineup?.collectionState;
  return state !== 'current' && synced?.state === 'current'
    ? synced : {items: derived.items, placedOnly: derived.placedOnly === true, state};
}

export function battlePlacementSnapshot(data) {
  const state = data.fieldStates?.chessState?.collectionState;
  const placement = data.chessState;
  if (!combatPhases.includes(data.phase) || !['current', 'last_known'].includes(state)
      || !Number.isInteger(data.selfSeat) || !Number.isInteger(placement?.sourceFrame)
      || placement.sourceFrame < 0 || !Array.isArray(placement.deployed)) return null;
  const items = placement.deployed.filter(row => row?.seat === data.selfSeat
    && Number.isFinite(row.x) && Number.isFinite(row.y));
  return {items, sourceFrame: placement.sourceFrame, state};
}

export const layoutKey = data => JSON.stringify([
  data.captureSessionId, data.stageId, data.round, data.phase, data.selfSeat, data.observedSeatCode, data._clockEpoch,
]);

// The independent reader fences its own clock. A slower scene clock may legally
// lag this sample, but it cannot authorize a different round, board or seat.
export function enemyPatchForBattle(scene, patch) {
  if (!patch || scene?.status !== 'active' || scene.meta?.captureMode !== 'enhanced'
      || !scene.captureSessionId || !Number.isInteger(scene._clockEpoch)
      || !Number.isInteger(scene.observedSeatCode) || !combatPhases.includes(scene.phase)
      || layoutKey(scene) !== layoutKey(patch) || scene.enemyGeneration !== patch.enemyGeneration) return null;
  const frame = patch.battleEnemies?.sourceFrame;
  const state = patch.fieldStates?.battleEnemies?.collectionState;
  // A full scene may already contain this publication (including a later TTL
  // downgrade). A confirmed recovery at the same logic frame has a new revision.
  if (Number.isSafeInteger(scene.enemyRevision) && Number.isSafeInteger(patch.enemyRevision)
      && scene.enemyRevision >= patch.enemyRevision) return null;
  if (!['current','last_known','unavailable'].includes(state)
      || ['disabled','not_collected'].includes(scene.fieldStates?.battleEnemies?.collectionState)
      || (patch.latestKnownFrame == null ? state !== 'unavailable'
        : !Number.isInteger(patch.latestKnownFrame) || patch.latestKnownFrame < 0)) return null;
  if (frame != null && (!Number.isInteger(frame) || frame < 0 || frame > patch.latestKnownFrame
      || frame !== patch.fieldStates.battleEnemies.sourceFrame || !Array.isArray(patch.battleEnemies.items))) return null;
  if (['current','last_known'].includes(state) && frame == null) return null;
  if (patch.latestKnownFrame != null && (frame ?? patch.latestKnownFrame) < (scene.battleEnemies?.sourceFrame ?? -1)) return null;
  return patch;
}

export function combatEnemySample(previous, data, independent = false) {
  if (!data?.captureSessionId || !['active','old'].includes(data.status)
      || !combatPhases.includes(data.phase)) return undefined;
  const scope = Number.isInteger(data._clockEpoch) && Number.isInteger(data.observedSeatCode)
    ? JSON.stringify([layoutKey(data), data.meta?.captureMode ?? null, data.enemyGeneration ?? null]) : null;
  const sample = data.battleEnemies;
  const record = data.fieldStates?.battleEnemies;
  const clock = data.battleClock?.sourceFrame;
  // An independent observation can be ahead of an entire slow scene, even its
  // clock. Preserve the original source frame while a connection catches up.
  if (scope && previous?.scope === scope && previous.independent && !independent
      && !['disabled','not_collected'].includes(record?.collectionState)
      && previous.sample.sourceFrame > (sample?.sourceFrame ?? -1)) {
    return {...previous, record:{...previous.record, collectionState:'last_known'}};
  }
  if (Array.isArray(sample?.items) && Number.isInteger(sample.sourceFrame) && sample.sourceFrame >= 0
      && (clock == null || sample.sourceFrame <= clock)
      && (!record || ['current','last_known'].includes(record.collectionState))) {
    return {scope, sample, independent, record: {...record, sourceFrame: sample.sourceFrame,
      collectionState: data.status === 'old' ? 'last_known' : record?.collectionState ?? 'current'}};
  }
  if (scope && previous?.scope === scope && !['not_collected','disabled'].includes(record?.collectionState)
      && (clock == null || clock >= previous.sample.sourceFrame)) {
    return {...previous, record: {...previous.record, collectionState:'last_known'}};
  }
}

function inventoryForRound(inventory, data) {
  const ownBoard = data.selfSeat === data.observedSeatCode || (data.observedSeatCode === -1
    && /^(mode_single_|mode_training_)/.test(data.modeId));
  return ownBoard && [1, 2, 3, 4].includes(data.selfSeat) && inventory?.source === 'protocol_preparation'
    && inventory.session === data.captureSessionId && inventory.seat === data.selfSeat
    && Number.isInteger(data.round) && inventory.round === data.round ? inventory : undefined;
}

export function shopForScene(data) {
  const shop = data.shop;
  const state = data.fieldStates?.shop?.collectionState;
  if (!['active', 'old'].includes(data.status) || !data.captureSessionId
      || ![1, 2, 3, 4].includes(data.selfSeat) || !Number.isInteger(data.round)
      || !Array.isArray(shop?.items) || (state && !['current', 'last_known'].includes(state))) return undefined;
  // The protocol shelf carries its origin. Memory snapshots are already scoped by the backend.
  if ((Object.hasOwn(shop, 'seat') && shop.seat !== data.selfSeat)
      || (Object.hasOwn(shop, 'round') && shop.round !== data.round)
      || (Object.hasOwn(shop, 'phase') && shop.phase !== data.phase)) return undefined;
  return shop;
}

export function handForScene(data, previousHand, inventory) {
  if (![1, 2, 3, 4].includes(data.selfSeat)) return undefined;
  const current = data.chessState?.hand;
  const state = data.fieldStates?.chessState?.collectionState;
  if (Array.isArray(current) && (state === 'current' || (data.status === 'old' && state === 'last_known'))) return current;
  if (combatPhases.includes(data.phase) || !inventory) return previousHand;
}

export function retainPreparation({preview, commerce, layout, inventory, board} = {}, data) {
  if (!data?.captureSessionId || !['active', 'old'].includes(data.status)) return {};
  const scope = JSON.stringify([data.captureSessionId, data.round, data.selfSeat, data.observedSeatCode]);
  const terrainScope = boardScope(data);
  const area = boardArea(data.phase);
  if (!canRetainBoard(board, terrainScope, area)) board = undefined;
  if (preview?.scope !== scope) preview = undefined;
  const seatKnown = Number.isInteger(data.selfSeat);
  if (commerce?.session !== data.captureSessionId || (seatKnown && commerce.seat !== data.selfSeat)) {
    commerce = undefined;
  }
  const layoutScope = layoutKey(data);
  if (layout?.scope !== layoutScope) layout = undefined;
  inventory = inventoryForRound(inventory, data) ?? (data.status === 'old'
    ? inventoryForRound(data.preparationInventory, data) : undefined);
  if (data.status === 'active') {
    const current = key => data.fieldStates?.[key]?.collectionState === 'current';
    const confirmedMap = current('map') ? availableBoard(data) : undefined;
    if (confirmedMap) board = {scope:terrainScope, area:area ?? board?.area ?? null, map:confirmedMap};
    const preparing = stagedPhases.includes(data.phase);
    const observed = preparing && seatKnown ? lineupSnapshot(data) : null;
    const lineup = observed?.state === 'current' ? observed : layout?.lineup;
    const placement = battlePlacementSnapshot(data);
    layout = {scope: layoutScope, lineup,
      deployment: placement?.state === 'current' ? placement : layout?.deployment};
    if (preparing) {
      preview = {scope, enemies: current('enemyPreview') ? data.enemyPreview : preview?.enemies};
      inventory = data.preparationInventory?.phase === data.phase
        ? inventoryForRound(data.preparationInventory, data) : undefined;
    }
    if (preparing && seatKnown) {
      const sameShelf = commerce?.round === data.round && commerce.phase === data.phase && commerce.stage === data.stageId
        && commerce.observedSeat === data.observedSeatCode && commerce.mode === data.meta?.captureMode;
      const shopState = data.fieldStates?.shop?.collectionState;
      commerce = {session: data.captureSessionId, seat: data.selfSeat, round: data.round, phase: data.phase,
        observedSeat: data.observedSeatCode, stage: data.stageId, mode: data.meta?.captureMode,
        shop: shopForScene(data) ?? (sameShelf && shopState === 'unavailable' ? commerce.shop : undefined),
        lineup: observed?.state === 'current' ? observed : commerce?.round === data.round ? commerce?.lineup : undefined,
        hand: current('chessState') && Array.isArray(data.chessState?.hand)
          ? data.chessState.hand : commerce?.round === data.round ? commerce?.hand : undefined};
    }
  }
  return {preview, commerce, layout, inventory, board};
}
