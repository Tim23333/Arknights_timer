import {garrisonPieceDisplay, hasHandEquipment} from './preparation.mjs';
import {garrisonTemplates, squadLookup} from './squadIdentity.mjs';

const labels = {operator:'干员', equipment:'装备', trap:'陷阱'};
const nonnegative = value => Number.isInteger(value) && value >= 0;
const knownTemplates = ids => Array.isArray(ids) && ids.every(nonnegative);

export function inventoryChessId(stageId, modeId, kind, templateId) {
  const table = garrisonTemplates(stageId,modeId);
  if (!table || !nonnegative(templateId)) return null;
  if (kind === 'operator') return table.byId[templateId]?.[0] ?? null;
  if (kind === 'equipment' || kind === 'trap') return table.equipment[templateId] ?? null;
  return null;
}

function presentEquipment(piece, stageId, modeId, imagePack) {
  const direct = hasHandEquipment(piece.equipment);
  const ids = direct ? piece.equipment : piece.equipmentTemplates;
  if (!direct && !knownTemplates(ids)) return {text:'装备未采集', items:[]};
  const items = ids.map(id => {
    const chessId = direct ? id : inventoryChessId(stageId, modeId, 'equipment', id);
    const definition = chessId && imagePack?.definition?.(stageId, modeId, chessId);
    return {name:definition?.name || (direct ? id : '装备 #' + id),
      src:imagePack?.image?.(definition?.iconId || chessId) || ''};
  });
  return {text:items.length ? '装备：' + items.map(item => item.name).join('、') : '未装备', items};
}

function presentCards(snapshot, area, stageId, modeId, imagePack, squadNames) {
  if (!Array.isArray(snapshot?.[area]) || ![1, 2, 3, 4].includes(snapshot.seat)) return null;
  const selection = squadLookup(squadNames);
  const table = garrisonTemplates(stageId,modeId);
  const definition = chessId => chessId && imagePack?.definition?.(stageId,modeId,chessId);
  const items = [], slots = new Set(), instances = new Set();
  const board = area === 'board';
  for (const card of snapshot[area]) {
    if (!card || !Object.hasOwn(labels,card.kind) || !nonnegative(card.id) ||
        !nonnegative(card.templateId)) return null;
    if (board ? card.kind !== 'operator' || !nonnegative(card.x) || !nonnegative(card.y)
      : !nonnegative(card.slot)) return null;
    const slot = board ? card.x + ',' + card.y : card.slot;
    const key = card.kind + '/' + card.id;
    if (slots.has(slot) || instances.has(key)) return null;
    slots.add(slot);
    instances.add(key);
    const chessId = inventoryChessId(stageId,modeId,card.kind,card.templateId);
    const entry = definition(chessId);
    const generic = labels[card.kind] + ' #' + card.templateId;
    if (card.kind !== 'operator') {
      items.push({...card,chessId,label:entry?.name || generic,portrait:entry?.iconId ?? null,fallback:null});
      continue;
    }
    const selected = selection(snapshot.seat,table?.byId[card.templateId]);
    const characterId = card.characterId || (card.squadType === 1 ? null : selected);
    const ambiguous = selected === null && !characterId;
    const display = garrisonPieceDisplay({...card,chessId,characterId},entry,stageId,modeId);
    const equipment = presentEquipment(card,stageId,modeId,imagePack);
    items.push({...card,chessId,seat:snapshot.seat,label: (!ambiguous && display.label && display.label !== chessId) ? display.label : generic,
      characterId:ambiguous ? null : display.characterId, portrait:ambiguous ? null : display.portrait,fallback:ambiguous ? null : display.fallback,
      equipmentText:equipment.text, equipmentItems:equipment.items});
  }
  return items;
}

export function protocolHandPresentation(snapshot, stageId, modeId, imagePack, squadNames = []) {
  const items = presentCards(snapshot,'hand',stageId,modeId,imagePack,squadNames);
  if (!items) return null;
  return {items:items.sort((a,b) => a.slot-b.slot),
    observedAt:typeof snapshot.observedAt === 'string' ? snapshot.observedAt : null,
    unplacedCount:nonnegative(snapshot.unplacedCount) ? snapshot.unplacedCount : null};
}

export function protocolBoardPresentation(snapshot, stageId, modeId, imagePack, squadNames = []) {
  return presentCards(snapshot,'board',stageId,modeId,imagePack,squadNames)?.map(card => ({
    ...card, name:card.label, directionName:['上','右','下','左'][card.direction],
  })) ?? null;
}

// Instance and template must agree. A tile or operator name can be reused after a move or sale.
export function operatorEquipment(row, holder, stageId, modeId, imagePack) {
  const samePiece = holder && holder.id === row.id && holder.chessId && row.chessId === holder.chessId
    && (row.seat == null || row.seat === holder.seat);
  if (!hasHandEquipment(row.equipment) && !knownTemplates(row.equipmentTemplates)
      && samePiece && knownTemplates(holder.equipmentTemplates)) {
    return {text:holder.equipmentText, items:holder.equipmentItems, synced:true};
  }
  return {...presentEquipment(row,stageId,modeId,imagePack), synced:false};
}

export function lineupEquipment(rows, board, stageId, modeId, imagePack) {
  if (!Array.isArray(rows)) return board?.map(row => ({...row, equipmentFromPreparation:true}));
  const holders = new Map(board?.map(item => [item.id,item]));
  return rows.map(row => {
    if (row.onBoard === false) return {...row, equipmentText:'—'};
    const gear = operatorEquipment(row,holders.get(row.id),stageId,modeId,imagePack);
    return {...row, equipmentText:gear.text, equipmentItems:gear.items, equipmentFromPreparation:gear.synced};
  });
}
