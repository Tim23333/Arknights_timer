import {operatorVisual} from '../../../shared/map/operators.mjs';
import {garrisonCatalogKey, garrisonOperatorName, garrisonTemplates, squadLookup} from '../squadIdentity.mjs';

// Conflicting observations stay ambiguous regardless of their arrival order.
function remember(map, key, value) {
  if (!map.has(key)) map.set(key, value);
  else if (map.get(key) !== value) map.set(key, null);
}

function operatorName(characterId) {
  if (!characterId) return null;
  return garrisonOperatorName(characterId) || operatorVisual({kind:'ally',characterId})?.definition.name;
}

export function bossIdentities(report, round) {
  const evidence = report.shopIdentityEvidence ?? report.shopHistory?.rows;
  const entries = (Array.isArray(evidence) ? evidence : []).filter(row =>
    Number.isInteger(row?.round) && row.round > 0 && row.round <= round &&
    (!row.stageId || !report.capture?.stageId || row.stageId === report.capture.stageId) &&
    (!row.modeId || !report.capture?.modeId || row.modeId === report.capture.modeId));
  const observations = Object.entries(report.rounds ?? {}).filter(([number, row]) =>
    +number > 0 && +number <= round && Array.isArray(row?.protocol_pieces));
  const modes = new Set([report.capture?.modeId, ...entries.map(row => row.modeId),
    ...observations.map(([, row]) => row.protocol_piece_mode)].filter(Boolean));
  const mode = modes.size === 1 ? [...modes][0] : null;
  const currentKey = garrisonCatalogKey();
  const table = currentKey && currentKey === report.capture?.garrisonCatalogKey
    ? garrisonTemplates(report.capture.stageId,mode) : null;
  const templates = table?.byId, byChessId = table?.byChessId;
  const currentTypes = new Map(), previousTypes = new Map(), wireTypes = new Map();
  const characters = new Map(), previousCharacters = new Map(), pieces = new Map();
  const selection = squadLookup(report.capture?.protocol_squad_names), substitutes = new Set();
  for (const [number, row] of observations) {
    for (const entry of row.protocol_pieces) {
      if (!Array.isArray(entry) || entry.length !== 3 || !entry.every(Number.isInteger)) continue;
      const [seat, instance, template] = entry;
      if (seat < 1 || seat > 4 || instance < 0) continue;
      if (!templates && template !== -1) continue;
      const key = seat + '/' + instance;
      const type = templates?.[template]?.[0] ?? null;
      remember(+number === round ? currentTypes : previousTypes, key, type);
      remember(wireTypes, number + '/' + key, type);
    }
  }
  for (const row of entries) {
    if (!Number.isInteger(row.seat) || row.seat < 1 || row.seat > 4) continue;
    for (const branch of [row.lineup, row.hand]) {
      if (!Array.isArray(branch?.items)) continue;
      for (const item of branch.items) {
        if (!Number.isInteger(item?.id) || item.id < 0 || !item.chessId ||
            typeof item.chessId !== 'string' || (item.seat != null && item.seat !== row.seat)) continue;
        const key = row.seat + '/' + item.id;
        if (row.round === round) remember(currentTypes, key, item.chessId);
        const wireKey = row.round + '/' + key;
        if (wireTypes.has(wireKey) && wireTypes.get(wireKey) !== item.chessId) continue;
        if (row.round === round && item.squadType === 1) substitutes.add(key);
        if (typeof item.characterId === 'string' && item.characterId) {
          remember(row.round === round ? characters : previousCharacters, key + '/' + item.chessId, item.characterId);
        }
      }
    }
  }
  function templateName(seat, type) {
    const template = byChessId?.get(type);
    if (!template) return null;
    const selected = selection(seat,template);
    return selected === undefined ? template[1] : operatorName(selected);
  }
  function instanceName(seat, key, type) {
    if (!type) return null;
    const identity = key + '/' + type;
    // A name from an earlier round needs a fresh observation of this seat, instance and template.
    if (currentTypes.has(key)) {
      if (characters.has(identity)) return operatorName(characters.get(identity));
      if (substitutes.has(key)) return null;
      if (previousCharacters.has(identity)) return operatorName(previousCharacters.get(identity));
      return templateName(seat,type);
    }
    return byChessId?.get(type)?.[1];
  }
  for (const [key, type] of currentTypes) {
    const seat = key.split('/')[0];
    if (type) remember(pieces, seat + '/' + type, instanceName(seat,key,type) ?? null);
  }
  return {
    rank(row) {
      const template = templates?.[row.identifier];
      const key = row.player + '/' + template?.[0];
      return (pieces.has(key) ? pieces.get(key) : templateName(row.player,template?.[0])) || '棋子 #' + row.identifier;
    },
    attacker(row) {
      const key = row.player + '/' + row.attacker;
      const type = (currentTypes.has(key) ? currentTypes : previousTypes).get(key);
      const name = row.source === 1 && instanceName(row.player, key, type);
      if (name) return name + ' #' + row.attacker;
      const kind = ['未知来源','干员实例','法术／陷阱','无攻击实例'][row.source] ?? '未知来源';
      return row.attacker >= 0 ? kind + ' #' + row.attacker : kind;
    },
  };
}

export function bossGroups(hits) {
  const groups = new Map();
  for (const hit of Array.isArray(hits) ? hits : []) {
    if (!hit || !Number.isFinite(hit.damage) || hit.damage < 0) continue;
    const key = [hit.player,hit.attacker,hit.source].join('/');
    let group = groups.get(key);
    if (!group) {
      group = {key, player:hit.player, attacker:hit.attacker, source:hit.source, total:0, hits:[]};
      groups.set(key, group);
    }
    group.hits.push(hit);
    group.total += hit.damage;
  }
  for (const group of groups.values()) group.hits.sort((a,b) => a.sequence-b.sequence || a.ordinal-b.ordinal);
  return [...groups.values()].sort((a,b) => b.total-a.total);
}

export function bossBoards(row) {
  const valid = rows => Array.isArray(rows) ? rows.filter(r => r && Number.isInteger(r.player) && Number.isFinite(r.damage)) : [];
  const wire = valid(row.boss_protocol_rank), client = valid(row.boss_official);
  const signature = rows => JSON.stringify(rows.map(r => [r.player,r.identifier,r.damage]));
  if (wire.length && client.length && signature(wire) !== signature(client)) {
    return [['协议榜单',wire],['客户端榜单',client]];
  }
  return [['官方排行',wire.length ? wire : client]];
}
