import {operatorVisual} from '../../shared/map/operators.mjs';
import catalog from './analytics/bossCatalog.mjs';
import {garrisonTemplates} from './squadIdentity.mjs';

export const stagedPhases = [2, 3, 101, 102, 103];
export const combatPhases = [4, 5, 6, 104];

export function garrisonPieceDisplay(piece, definition, stageId, modeId) {
  // A substitute can have a different identity from the shop template.
  const template = piece.squadType === 1 ? null : definition;
  const characterId = piece.characterId || template?.characterId;
  const visual = characterId && operatorVisual({kind:'ally', characterId});
  const characterName = Object.hasOwn(catalog.operators, characterId) ? catalog.operators[characterId] : null;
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

export function retainPreparation({preview, commerce, layout, inventory} = {}, data) {
  if (!data?.captureSessionId || !['active', 'old'].includes(data.status)) return {};
  const scope = JSON.stringify([data.captureSessionId, data.round, data.selfSeat, data.observedSeatCode]);
  if (preview?.scope !== scope) preview = undefined;
  const seatKnown = Number.isInteger(data.selfSeat);
  if (commerce?.session !== data.captureSessionId || (seatKnown && commerce.seat !== data.selfSeat)) {
    commerce = undefined;
  }
  const layoutScope = layoutKey(data);
  if (layout?.scope !== layoutScope) layout = undefined;
  inventory = inventoryForRound(inventory, data);
  if (data.status === 'active') {
    const current = key => data.fieldStates?.[key]?.collectionState === 'current';
    const preparing = stagedPhases.includes(data.phase);
    const observed = preparing && seatKnown ? lineupSnapshot(data) : null;
    const lineup = observed?.state === 'current' ? observed : layout?.lineup;
    const placement = battlePlacementSnapshot(data);
    layout = {scope: layoutScope, map: current('map') && hasGarrisonBoard(data.map) ? data.map : layout?.map, lineup,
      deployment: placement?.state === 'current' ? placement : layout?.deployment};
    if (preparing) {
      preview = {scope, enemies: current('enemyPreview') ? data.enemyPreview : preview?.enemies};
      inventory = data.preparationInventory?.phase === data.phase
        ? inventoryForRound(data.preparationInventory, data) : undefined;
    }
    if (preparing && seatKnown) {
      commerce = {session: data.captureSessionId, seat: data.selfSeat, round: data.round,
        lineup: observed?.state === 'current' ? observed : commerce?.round === data.round ? commerce?.lineup : undefined,
        hand: current('chessState') && Array.isArray(data.chessState?.hand)
          ? data.chessState.hand : commerce?.round === data.round ? commerce?.hand : undefined};
    }
  }
  return {preview, commerce, layout, inventory};
}
