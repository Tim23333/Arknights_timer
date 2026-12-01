import catalog from './analytics/bossCatalog.mjs';

const indexed = new Map([...new Set(Object.values(catalog.modes))].map(key => {
  const byId = catalog[key];
  return [key, {key, byId, byChessId:new Map(Object.values(byId).map(template => [template[0], template]))}];
}));

export function garrisonTemplates(stageId, modeId) {
  if (typeof stageId !== 'string' || !stageId.startsWith('act3autochess_') ||
      !Object.hasOwn(catalog.modes,modeId)) return null;
  return indexed.get(catalog.modes[modeId]);
}

// undefined = no selection, null = contradictory selections for the same slot.
export function squadLookup(slots) {
  const squads = new Map();
  if (Array.isArray(slots)) for (const slot of slots) {
    if (!Array.isArray(slot) || slot.length !== 3) continue;
    const [seat, chessId, characterId] = slot;
    if (!Number.isInteger(seat) || seat < 1 || seat > 4 || !chessId || typeof chessId !== 'string' ||
        !characterId || typeof characterId !== 'string') continue;
    const key = seat + '/' + chessId;
    if (!squads.has(key)) squads.set(key,characterId);
    else if (squads.get(key) !== characterId) squads.set(key,null);
  }
  return (seat, template) => {
    if (!template) return undefined;
    const exact = squads.get(seat + '/' + template[0]);
    const normal = template[2] ? squads.get(seat + '/' + template[2]) : undefined;
    if (exact === undefined) return normal;
    if (normal !== undefined && normal !== exact) return null;
    return exact;
  };
}
