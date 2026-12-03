let active = null;

export function installGarrisonCatalog({activity, modes, items, operations, operators, key}) {
  const indexed = new Map([...new Set(Object.values(modes))].map(branch => {
    const {templates, recipes} = operations[branch];
    const byId = {}, equipment = {}, byChessId = new Map();
    for (const [id, chess] of Object.entries(templates)) {
      const item = items[branch][chess];
      if (item?.iconId) {
        equipment[id] = chess;
      } else {
        const template = [chess, item?.name, recipes[chess]?.material];
        byId[id] = template;
        byChessId.set(chess, template);
      }
    }
    return [branch, {byId, equipment, byChessId}];
  }));
  active = {activity, modes, indexed, operators, key};
}

export function garrisonCatalogKey() {
  return active?.key;
}

export function garrisonOperatorName(id) {
  return active && Object.hasOwn(active.operators, id) ? active.operators[id] : null;
}

export function garrisonTemplates(stageId, modeId) {
  if (!active || typeof stageId !== 'string' || !stageId.startsWith(active.activity + '_') ||
      !Object.hasOwn(active.modes,modeId)) return null;
  return active.indexed.get(active.modes[modeId]);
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
