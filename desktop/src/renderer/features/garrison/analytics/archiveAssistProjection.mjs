import {seats} from './fields.mjs';

// External files can be opened offline. Keep this projection in parity with project_settled_assists.
const marker = 'verified_zero_leaks';
const isMap = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const present = value => Array.isArray(value) ? value.length > 0
  : isMap(value) ? Object.keys(value).length > 0 : Boolean(value);
const settled = value => value === 'reported' || value === 'skipped';

function verifiedZero(row, round, seat, legacySettlement) {
  if (row.leaks?.[seat] !== 0) return false;
  const state = row.sourceStates?.['leaks.' + seat];
  if (state != null && (state.collectionState !== 'current' || !['memory', 'protocol'].includes(state.source)
      || state.comparisonState === 'different')) return false;
  const results = [row.peer_results?.[seat]];
  if (row.local_result?.seat === seat) results.push(row.local_result);
  let finished = false;
  for (const result of results) {
    if (result == null) continue;
    if (result.seat !== seat || result.round !== round || result.finished !== true
        || !Array.isArray(result.escapedIds) || result.escapedIds.length
        || (Object.hasOwn(result, 'escaped') && result.escaped !== 0)
        || (Object.hasOwn(result, 'total') && Object.hasOwn(result, 'killed') && result.total !== result.killed)) return false;
    finished = true;
  }
  return finished || state != null || legacySettlement;
}

function confirmZeros(row, round, active, escapes, legacySettlement) {
  if (!active.length || !['settle', 'end'].includes(row.phase) || row.leaks_status !== 'reported'
      || [row.boss_status, row.assist_final_conflict, row.sync_leaks_conflict, row.protocol_leak_conflict, row.inferred_no_leak,
        row.assist_pairs, row.unattributed_assists].some(present)
      || settled(row.assists_others_status) || settled(row.assists_status)) return row;
  if (['sourceStates', 'peer_results', 'local_result'].some(key => Object.hasOwn(row, key) && !isMap(row[key]))) return row;
  if (escapes != null && (!Array.isArray(escapes) || escapes.some(item => item?.token !== true))) return row;
  if (Object.hasOwn(row, 'protocol_leak_totals') || Object.hasOwn(row, 'protocol_active_seats')) {
    const participants = row.protocol_active_seats, totals = row.protocol_leak_totals;
    if (!Array.isArray(participants) || !isMap(totals) || participants.length !== active.length
        || Object.keys(totals).length !== active.length
        || !active.every(seat => participants.includes(seat) && totals[seat] === 0)) return row;
  }
  for (const key of ['leaks', 'assists', 'assists_others', 'leak_minimums', 'protocol_self_leaks', 'sync_leak_totals', 'hp_costs']) {
    if (Object.hasOwn(row, key) && (!isMap(row[key]) || Object.values(row[key]).some(count => count !== 0))) return row;
  }
  if (!active.every(seat => verifiedZero(row, round, seat, legacySettlement))) return row;
  const zeros = Object.fromEntries(active.map(seat => [seat, 0]));
  return {...row, assists:zeros, assists_others:{...zeros}, assists_status:'reported', assists_others_status:'reported',
    assist_confirmation:marker};
}

function withoutDerivedAssists(row) {
  if (row.assist_confirmation !== marker) return row;
  const {assist_confirmation, ...base} = row;
  for (const name of ['assists', 'assists_others']) {
    if (isMap(base[name]) && Object.values(base[name]).every(count => count === 0) && base[name + '_status'] === 'reported') {
      delete base[name];
      delete base[name + '_status'];
    }
  }
  return base;
}

function roundIntegrity(row, active) {
  const fields = present(row.boss_status) || present(row.boss_uplink_rows) ? ['boss_settlement'] : ['leaks', 'assists_others', 'hp_costs'];
  const missing = {};
  for (const key of fields) {
    const absent = active.filter(seat => row[key]?.[seat] == null);
    if (absent.length) missing[key] = absent;
  }
  const ended = ['settle', 'end'].includes(row.phase) || row.boss_ended === true;
  const partial = Object.keys(missing).length > 0;
  return {ended, integrityState:partial ? 'partial' : 'complete', missing,
    recoveryState:ended ? (partial ? 'awaiting_evidence' : 'complete') : 'observing'};
}

export function projectArchivedAssists(report) {
  const {capture, rounds} = report;
  if (!isMap(capture)) return report;
  const enhanced = capture.transport === 'pc_memory' || capture.captureMode === 'enhanced';
  const legacySettlement = !enhanced && ['host_protocol', 'timeline_memory'].includes(capture.source);
  if ((!enhanced && !legacySettlement)
      || !seats.every(seat => report.players?.[seat] != null) || Object.keys(rounds).length > 99
      || (Object.hasOwn(capture, 'boss_rounds') && !Array.isArray(capture.boss_rounds))) return report;
  const bosses = new Set(capture.boss_rounds), quit = new Set();
  const ledger = Object.hasOwn(report, 'pcEscapeEvidence') ? report.pcEscapeEvidence : {};
  let projected = rounds;
  for (const [key, original] of Object.entries(rounds)) {
    // ECMAScript enumerates integer property keys in ascending order; openReport validates them as rounds 1–99.
    const round = Number(key);
    const row = withoutDerivedAssists(original);
    for (const seat of seats) if ([1, 2].includes(row.seat_connections?.[seat])) quit.delete(seat);
    const active = seats.filter(seat => {
      const death = report.eliminated?.[seat];
      if (!quit.has(seat) && !(Number.isInteger(death) && death > 0 && death < round)) return true;
      if (Array.isArray(row.assist_participants) && row.assist_participants.includes(seat)) return true;
      const witness = row.local_result?.seat === seat ? row.local_result : row.peer_results?.[seat];
      return witness?.round === round && witness.seat === seat;
    });
    const boss = bosses.has(round) || present(row.boss_status) || present(row.boss_uplink_rows);
    const result = boss || !isMap(ledger) ? row : confirmZeros(row, round, active, ledger[key], legacySettlement);
    if (result !== original || (!boss && active.length !== seats.length)) {
      if (projected === rounds) projected = {...rounds};
      projected[key] = {...result, integrity:roundIntegrity(result, boss ? seats : active)};
    }
    for (const seat of seats) if (row.seat_connections?.[seat] === 3) quit.add(seat);
  }
  return projected === rounds ? report : {...report, rounds:projected};
}
