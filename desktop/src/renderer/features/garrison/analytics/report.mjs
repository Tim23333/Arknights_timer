import {bossRounds, metrics, phaseCodes, phases, seats} from './fields.mjs';

const listed = value => Array.isArray(value) ? value : [];
const map = value => value && typeof value === 'object' && !Array.isArray(value) ? value : {};
const integerKey = key => /^[1-9]\d?$/.test(key);
const known = value => typeof value === 'number' && Number.isFinite(value);
const count = value => known(value) && value >= 0 ? value : null;
const confirmed = status => ['reported', 'skipped', 'current'].includes(status);

export function display(value) {
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (known(value) || (typeof value === 'string' && value.trim())) return String(value);
  if (Array.isArray(value)) return value.map(item => Array.isArray(item) ? '—' : display(item)).join('、') || '—';
  return '—';
}

export function phaseLabel(value) {
  return (typeof value === 'string' && Object.hasOwn(phases, value) ? phases[value] : null) ?? display(value);
}

export function roundEntries(report) {
  return Object.entries(map(report?.rounds)).filter(([key, value]) => integerKey(key) && typeof value?.phase === 'string')
    .map(([key, value]) => [Number(key), value]).sort((a, b) => a[0] - b[0]);
}

function seatName(report, seat) {
  if (!seats.includes(seat)) return '—';
  const name = display(map(report?.players)[seat]);
  return name === '—' ? seat + ' 号' : name;
}

export function playerName(report, seat) {
  const label = seatName(report, seat);
  return seats.includes(seat) && report?.capture?.self === seat ? label + ' · 我' : label;
}

export function validShopRow(row) {
  return row && ['round','seat','seq','goodsType'].every(key => Number.isInteger(row[key]))
    && typeof row.kind === 'string' && Array.isArray(row.items) && row.items.length <= 32
    && row.items.every(item => item && typeof item.chessId === 'string' && Number.isInteger(item.slotId))
    && [row.hand,row.lineup].every(branch => branch == null || Array.isArray(branch.items)
      && branch.items.every(item => item && typeof item.chessId === 'string'))
    && (row.missing == null || Array.isArray(row.missing) && row.missing.length === 2
      && row.missing.every(Number.isInteger));
}

export function openReport(source) {
  const input = JSON.parse(source);
  if (!input || Array.isArray(input) || typeof input !== 'object') throw new Error('对局记录格式无效');
  const root = input.report ?? input;
  if (!root || typeof root !== 'object' || ![root.rounds, root.players].every(value => value && typeof value === 'object' && !Array.isArray(value))) {
    throw new Error('对局记录缺少席位或回合');
  }
  if (root.records !== undefined) {
    const rows = root.records, valid = row => row && typeof row === 'object' && Number.isInteger(row.round)
      && row.round >= 1 && row.round <= 99 && typeof row.type === 'string'
      && (typeof row.id === 'string' || Number.isInteger(row.id))
      && (row.items === undefined || (Array.isArray(row.items) && row.items.length <= 256));
    if (!Array.isArray(rows) || rows.length > 20000 || !rows.every(valid)) delete root.records;
  }
  const entries = roundEntries(root);
  if (!entries.length || entries.length !== Object.keys(root.rounds).length || entries.length > 200) {
    throw new Error('对局记录的回合格式无效');
  }
  if ([root.spawn_plan, root.forecastRows].some(branch => listed(branch).length > 10000) || entries.some(([, row]) =>
    ['boss_official','boss_uplink_rows','assist_pairs','protocol_pieces'].some(key => listed(row[key]).length > 5000)
      || listed(row.tokenStats?.pairs).length > 12 || listed(row.tokenStats?.evidence).length > 256
      || listed(row.wave_power?.rows).length > 2000)) throw new Error('对局记录超过展示上限');
  const segmented = Object.hasOwn(input, 'shopArchiveVersion');
  if (segmented && input.shopArchiveVersion !== 1) throw new Error('商店记录版本不受支持');
  const history = segmented ? {schema:1, rows:input.rows} : root.shopHistory;
  if (history !== undefined && (history?.schema !== 1 || !Array.isArray(history.rows)
      || !history.rows.every(validShopRow))) {
    const {shopHistory, ...base} = root;
    return {...base,shopHistoryStatus:'unavailable'};
  }
  return segmented ? {...root, shopHistory:history} : root;
}

export function reportBattle(snapshot) {
  return ['waiting', 'unavailable'].includes(snapshot?.status) ? snapshot.lastBattle : snapshot;
}

export function adaptLiveReport(snapshot) {
  const battle = reportBattle(snapshot);
  if (battle !== snapshot) {
    return ownsReport(battle, battle?.betaReport) ? battle.betaReport : null;
  }
  if (!['active', 'old'].includes(snapshot?.status) || !snapshot.captureSessionId
      || !Number.isInteger(snapshot.round) || snapshot.round < 1 || !Object.hasOwn(phaseCodes, snapshot.phase)) return null;
  const report = snapshot.betaReport;
  const state = snapshot.fieldStates?.betaReport?.collectionState;
  if (['current', 'last_known'].includes(state) && ownsReport(snapshot, report)) return report;
  if (snapshot.status === 'old') return null;
  const players = snapshot.fieldStates?.players?.collectionState === 'current' ? Object.fromEntries(listed(snapshot.players)
    .filter(row => seats.includes(row?.seat) && typeof row.name === 'string').map(row => [row.seat, row.name])) : {};
  return {
    captureSessionId: snapshot.captureSessionId,
    players,
    capture: {round: snapshot.round, self: snapshot.selfSeat},
    rounds: {[snapshot.round]: {phase: phaseCodes[snapshot.phase]}},
  };
}

function ownsReport(battle, report) {
  return Boolean(battle?.captureSessionId && report?.captureSessionId === battle.captureSessionId
    && Number.isInteger(battle.round) && battle.round >= 1 && report.capture?.round === battle.round
    && typeof report.rounds?.[battle.round]?.phase === 'string');
}

const cell = (value, partial = false) => ({value: count(value), partial});
const isComplete = ({value, partial}) => value !== null && !partial;
const renderCell = item => isComplete(item) ? display(Number(item.value.toFixed(2))) : '—';
const completeZero = item => item.value === 0 && isComplete(item);
const roundSettled = row => row?.phase === 'settle' || row?.phase === 'end';
function renderMetric(metric, value, fallback = false) {
  if (metric === 'assist' && completeZero(value)) return '未协防';
  if (metric === 'assist' && value.partial && value.value > 0) return String(value.value);
  if (metric === 'assist' && fallback && !isComplete(value)) return '0';
  if (metric === 'hp' && isComplete(value) && value.value > 0) return '-' + renderCell(value);
  return renderCell(value);
}

function roundDisplay(metric, measurement, settled) {
  const text = renderMetric(metric, measurement);
  if (text !== '—') return {value:text};
  if ((metric === 'leaks' || metric === 'power') && measurement.partial && measurement.value > 0) {
    return {value:display(Number(measurement.value.toFixed(2)))};
  }
  return settled ? {value:'0', placeholder:true} : {value:text};
}

function total(cells) {
  return cells.length && cells.every(isComplete) ? cell(cells.reduce((sum, item) => sum + item.value, 0)) : cell(null);
}

/** 实时合计：把当前已观察到的回合直接相加，未出数的回合跳过，随战局推进持续更新。 */
function liveTotal(cells) {
  const known = cells.map(item => isComplete(item) ? item.value : item.token).filter(value => value != null);
  return known.length ? cell(known.reduce((sum, value) => sum + value, 0)) : cell(null);
}

function leakCell(row, seat) {
  const value = count(map(row.leaks)[seat]);
  if (value !== null) return cell(value, row.leaks_status !== 'reported');
  const fallback = count(map(row.leak_minimums)[seat]);
  return cell(fallback, true);
}

export function displayLeaks(row, seat) {
  const value = roundMetric(row, 'leaks', seat);
  return value.token > 0 ? roundDisplay('leaks', value, false).value : renderCell(value);
}

function assistCell(value, status) {
  if (!Number.isSafeInteger(value) || value < 0) return cell(null);
  if (confirmed(status)) return cell(value);
  return cell(status === 'observed' && value > 0 ? value : null, true);
}

function crossSeatAssists(row, seat) {
  const status = row.assists_others_status ?? row.assists_status;
  const direct = assistCell(map(row.assists_others)[seat], status);
  if (direct.value !== null) return direct;
  // Older reports can include self-rescues in "assists". Only cross-seat pairs
  // identify who helped another player. Each pair already contains its total.
  const pairs = new Map();
  for (const pair of listed(row.assist_pairs)) {
    if (pair?.killer === seat && seats.includes(pair.owner) && pair.owner !== seat &&
        Number.isSafeInteger(pair.count) && pair.count > 0) {
      pairs.set(pair.owner, Math.max(pair.count, pairs.get(pair.owner) ?? 0));
    }
  }
  if (pairs.size) return assistCell([...pairs.values()].reduce((sum, value) => sum + value, 0), 'observed');
  return cell(map(row.assists)[seat] === 0 && confirmed(row.assists_status) ? 0 : null);
}

function tokenValue(row, metric, seat) {
  const value = map(row.tokenStats?.[metric])[seat];
  if (metric === 'power') return count(value) !== null && value <= 256e20 ? value : 0;
  return Number.isSafeInteger(value) && value > 0 && value <= 256 ? value : 0;
}

function withToken(base, token) {
  return token > 0 ? {...cell((base.value ?? 0) + token, !isComplete(base)), token} : base;
}

function basePower(row, seat) {
  const wave = row.wave_power;
  const batches = listed(wave?.rows).filter(item => item?.player === seat);
  const powers = batches.map(item => count(item?.power)).filter(item => item !== null);
  if (!powers.length && !listed(wave?.confirmed_players).includes(seat)) return cell(null);
  return cell(powers.length ? powers.reduce((sum, value) => sum + value, 0) : batches.length ? null : 0,
    !listed(wave?.confirmed_players).includes(seat) || batches.some(item => (count(item.unpriced) ?? 0) > 0 || count(item.power) === null));
}

function roundMetric(row, metric, seat) {
  if (metric === 'leaks') return withToken(leakCell(row, seat), tokenValue(row, 'leaks', seat));
  if (metric === 'assist') return withToken(crossSeatAssists(row, seat), tokenValue(row, 'assists', seat));
  if (metric === 'hp') return cell(map(row.hp_costs)[seat] ?? map(row.skipped_hp_costs)[seat]);
  if (row.wave_power?.boss_groups) return cell(null);
  return withToken(basePower(row, seat), tokenValue(row, 'power', seat));
}

export function displayWavePower(row, seat) {
  const value = roundMetric(row, 'power', seat);
  return value.token > 0 ? roundDisplay('power', value, false).value : renderCell(value);
}

const emptyMatrixValues = metrics.map(() => cell(null));

export function lastRoundNumber(numbers) {
  return listed(numbers).reduce((last, round) => Number.isInteger(round) && round > last && round <= 99 ? round : last, 0);
}

function matrixItems(values, settled = false, assistFallback = settled) {
  const noLeaks = completeZero(values[0]);
  return metrics.map(([key, label], index) => {
    const measurement = values[index];
    const zeroPower = key === 'power' && (completeZero(measurement)
      || (settled && (measurement.value === null || measurement.value === 0)));
    if (noLeaks && (key === 'leaks' || zeroPower)) {
      return {key, label, value:'未漏怪', result:'no-leak'};
    }
    const result = key === 'hp' && isComplete(measurement) && measurement.value > 0 ? 'hp-loss' : null;
    const noAssist = key === 'assist' && completeZero(measurement) ? 'no-assist' : null;
    const display = roundDisplay(key, measurement, key === 'assist' ? assistFallback : settled);
    return {key, label, ...display, result: noAssist ?? result};
  });
}

// Advance in round order so a late observation cannot relabel earlier rounds.
function seatTimeline(report, seat, limit) {
  const states = new Map();
  const death = report?.eliminated?.[seat];
  let connection = 0, quit = null;
  for (let round = 1; round <= limit; round++) {
    const row = report?.rounds?.[round];
    const code = row?.seat_connections?.[seat];
    if ([1, 2, 3].includes(code)) connection = code;
    if (code === 1 || code === 2) quit = null;
    if (code === 3) quit ??= round;
    const dead = Number.isInteger(death) && death > 0 && round >= death;
    const label = dead ? '已阵亡' : quit !== null ? '已退出' : connection === 2 ? '断联' : '';
    if (label) {
      const result = row?.local_result?.seat === seat ? row.local_result : row?.peer_results?.[seat];
      const participated = listed(row?.assist_participants).includes(seat) || (result?.seat === seat && result.round === round);
      states.set(round, {label, terminalBefore: !participated && ((dead && round > death) || (quit !== null && round > quit))});
    }
  }
  return states;
}

function assistTotal(report, seat, lastObserved, timeline, bosses) {
  let sum = 0, applicable = false, partial = false, fallback = false;
  for (let round = 1; round <= lastObserved; round++) {
    if (timeline.get(round)?.terminalBefore || bosses.includes(round)) continue;
    applicable = true;
    const row = report.rounds[round];
    const value = row ? roundMetric(row, 'assist', seat) : cell(null);
    if (!isComplete(value)) {
      partial = true;
      if (roundSettled(row)) fallback = true;
    }
    sum += value.value ?? 0;
  }
  return {...cell(applicable ? sum : null, partial), fallback};
}

export function roundMatrix(report, forecastLimit = 0, onFallback) {
  const rounds = roundEntries(report);
  const lastObserved = rounds.at(-1)?.[0] ?? 0;
  const evidence = new Map(rounds);
  const scheduled = reportBossRounds(report);
  const bosses = scheduled.length ? scheduled : report ? bossRounds : [];
  const last = Math.max(lastRoundNumber(bosses), rounds.at(-1)?.[0] ?? 0, lastRoundNumber(report?.capture?.boss_rounds),
    lastRoundNumber(listed(report?.spawn_plan).map(item => item?.round)), lastRoundNumber([forecastLimit]));
  const columns = [{key:'round', label:'回合', width:128}];
  const rows = Array.from({length:last}, (_, index) => {
    const round = index + 1;
    const source = evidence.get(round);
    const boss = bosses.includes(round);
    const skipped = boss && !source && report?.settlement?.terminal === true && report.settlement.round < round;
    // The archived phase can already be settlement. Progression to the hidden
    // Boss is confirmed by its recorded round, independently of the last phase.
    const hiddenBossEntry = round === bossRounds[0] && boss && evidence.has(round) && evidence.has(bossRounds[1])
      && !hasBossResult(source) && !seats.some(seat => count(source.boss_totals?.[seat]) !== null);
    return {id:round, round, boss, skipped, hiddenBossEntry, phase:phaseLabel(source?.phase) + (source?.all_players_leaked === true ? ' · 全员漏怪' : '')};
  });
  if (rows.length === 0) return {columns, rows};

  const summary = {id:'total', round:'合计', phase:`${rounds.length} 回合`};
  const players = map(report?.players);
  const hp = map(report?.hp);
  const defeated = map(report?.eliminated);
  for (const seat of seats) {
    const timeline = seatTimeline(report, seat, last);
    const observations = new Map(rounds.filter(([round]) => !timeline.get(round)?.terminalBefore).map(([round, row]) => [round, metrics.map(([key]) => roundMetric(row, key, seat))]));
    const recorded = [...observations.values()];
    const eliminated = defeated[seat];
    const named = typeof players[seat] === 'string' && players[seat].trim().length > 0;
    const knownSeat = report?.capture?.self === seat || named || count(hp[seat]) !== null || Number.isInteger(eliminated);
    if (!knownSeat && !timeline.size && !recorded.some(values => values.some(item => item.value !== null))) continue;

    const key = 'seat' + seat;
    columns.push({key, label:seatName(report, seat), self:report?.capture?.self === seat,
      width:172, stateLabel:timeline.get(last)?.label});
    rows.forEach(row => {
      const values = observations.get(row.round);
      const state = timeline.get(row.round);
      const fallback = !state?.terminalBefore && !row.boss && roundSettled(evidence.get(row.round));
      const items = matrixItems(values ?? emptyMatrixValues, fallback);
      if (fallback && onFallback) {
        for (const item of items) {
          if (item.placeholder) onFallback(row.round, seat, item.key === 'assist' ? 'count' : item.key);
        }
      }
      row[key] = {items, stateLabel:state?.label};
      if (row.boss && !state?.terminalBefore) {
        const data = evidence.get(row.round);
        row[key].damage = count(data?.boss_settlement?.[seat] ?? data?.boss_damage?.[seat] ?? data?.boss_totals?.[seat]);
        row[key].percent = count(data?.boss_percent?.[seat]);
      }
    });
    // 合计行是"实时表达式"：对当前全部已观察回合求数值和，不等所有回合结束。
    const assists = assistTotal(report, seat, lastObserved, timeline, bosses);
    summary[key] = {items:matrixItems(metrics.map(([metric], index) => metric === 'assist'
      ? assists : liveTotal(recorded.map(values => values[index]))), false, assists.fallback)};
  }
  if (rounds.length) rows.push(summary);
  return {columns, rows};
}

export function overviewRows(report, onFallback) {
  const aggregate = new Map();
  const seen = new Map(roundEntries(report));
  const limit = Math.max(15, ...seen.keys());
  const timelines = new Map(seats.map(seat => [seat, seatTimeline(report, seat, limit)]));
  const bosses = reportBossRounds(report);
  const last = Math.max(0, ...seen.keys());
  const observations = [...seen.values()];
  const roster = new Set(seats.filter(seat => report?.players?.[seat] != null || report?.hp?.[seat] != null
    || report?.capture?.self === seat || timelines.get(seat).size > 0
    || observations.some(row => row.leaks?.[seat] != null || tokenValue(row, 'leaks', seat) > 0
      || roundMetric(row, 'assist', seat).value !== null)));
  const rows = Array.from({length:limit}, (_, index) => {
    const round = index + 1;
    const row = seen.get(round) ?? {};
    const result = {id: round, round, phase: phaseLabel(row.phase) + (row.all_players_leaked === true ? ' · 全员漏怪' : '')};
    for (const [metric] of metrics) {
      const values = seats.map(seat => roundMetric(row, metric, seat));
      for (const [index, seat] of seats.entries()) {
        const value = values[index];
        const key = metric + seat;
        const state = timelines.get(seat).get(round);
        const settled = roundSettled(row) && !bosses.includes(round) && !state?.terminalBefore && roster.has(seat);
        const zeroPower = settled && metric === 'power' && (value.value === null || value.value === 0)
          && completeZero(roundMetric(row, 'leaks', seat));
        const shown = zeroPower ? {value:'0'} : roundDisplay(metric, value, settled);
        if (shown.placeholder) onFallback?.(round, seat, metric === 'assist' ? 'count' : metric);
        result[key] = state && (state.terminalBefore || shown.value === '—') ? state.label : shown.value;
        if (seen.has(round) && !state?.terminalBefore) aggregate.set(key, [...(aggregate.get(key) ?? []), value]);
      }
    }
    return result;
  });
  const summary = {id: 'total', round: '合计', phase: seen.size + ' 回合',
    ...Object.fromEntries([...aggregate].map(([key, values]) => [key,
      values.some(item => item.token > 0) ? renderCell(liveTotal(values))
        : seen.size === Math.max(0, ...seen.keys()) ? renderMetric(key.startsWith('hp') ? 'hp' : null, total(values)) : '—'])),
  };
  for (const seat of seats) {
    const sum = assistTotal(report, seat, last, timelines.get(seat), bosses);
    summary['assist' + seat] = renderMetric('assist', sum, sum.fallback && roster.has(seat));
  }
  return [...rows, summary];
}

export function assistRows(report, round, onFallback) {
  const row = report?.rounds?.[round];
  if (!row) return [];
  const settled = roundSettled(row);
  const status = row.assists_others_status ?? row.assists_status;
  const complete = confirmed(status);
  const counts = new Map(seats.map(seat => [seat, crossSeatAssists(row, seat)]));
  const combined = new Map(seats.map(seat => [seat, withToken(counts.get(seat), tokenValue(row, 'assists', seat))]));
  const tokens = new Map();
  for (const pair of listed(row.tokenStats?.pairs).slice(0, 12)) {
    if (seats.includes(pair?.killer) && seats.includes(pair.owner) && pair.killer !== pair.owner
        && Number.isSafeInteger(pair.count) && pair.count > 0 && pair.count <= 256) {
      const key = pair.killer + ':' + pair.owner;
      tokens.set(key, Math.max(tokens.get(key) ?? 0, pair.count));
    }
  }
  const covered = new Set(seats.filter(seat => combined.get(seat).value !== null));
  if (!Array.isArray(row.assist_pairs) && !complete && !covered.size && !tokens.size
      && !seats.some(seat => report.players?.[seat] != null)) return [];
  const pairs = new Map();
  for (const pair of listed(row.assist_pairs)) {
    if (seats.includes(pair?.killer) && seats.includes(pair?.owner) && pair.owner !== pair.killer &&
        Number.isSafeInteger(pair.count) && pair.count >= 0) {
      const key = pair.killer + ':' + pair.owner;
      pairs.set(key, assistCell(Math.max(pair.count, pairs.get(key)?.value ?? 0), status));
    }
  }
  const matrix = seats.map(killer => {
    const knownPairs = seats.map(owner => pairs.get(killer + ':' + owner));
    const sum = knownPairs.reduce((total, item) => total + (item?.value ?? 0), 0);
    const accounted = isComplete(counts.get(killer)) && counts.get(killer).value === sum;
    return knownPairs.map((item, index) => {
      const owner = seats[index];
      const base = item ?? cell(accounted && counts.get(owner).value !== null ? 0 : null);
      return withToken(base, tokens.get(killer + ':' + owner));
    });
  });
  const states = seats.map(seat => seatTimeline(report, seat, round).get(round));
  const byKiller = matrix.map((values, index) => {
    const state = states[index];
    const knownSeat = covered.has(seats[index]) || report.players?.[seats[index]] != null;
    const total = renderMetric('assist', combined.get(seats[index]), settled && knownSeat);
    if (knownSeat && !state?.terminalBefore && total === '0') onFallback?.(round, seats[index], 'count');
    return {id: seats[index], killer: playerName(report, seats[index]),
      ...Object.fromEntries(values.map((value, col) => {
        const active = knownSeat && (covered.has(seats[col]) || report.players?.[seats[col]] != null)
          && !state?.terminalBefore && !states[col]?.terminalBefore;
        const text = value.value === null ? (settled ? '0' : '—') : String(value.value);
        if (settled && active && col !== index && value.value === null)
          onFallback?.(round, seats[index], 'pair', seats[col]);
        return ['seat' + seats[col], active || (value.token > 0 && !state?.terminalBefore && !states[col]?.terminalBefore) ? text : '—'];
      })),
      total: state && (state.terminalBefore || total === '—') ? state.label : total};
  });
  return byKiller;
}

export function waveRows(report, round, onlyLeaks = false) {
  const row = report?.rounds?.[round] ?? {};
  const wave = row.wave_power;
  const ordinary = listed(wave?.rows).flatMap((batch, index) => {
    if (!batch || typeof batch !== 'object') return [];
    const enemies = listed(batch.enemies).filter(enemy => enemy && typeof enemy === 'object');
    const confirmedSeat = listed(wave.confirmed_players).includes(batch.player);
    const completeBatch = Number.isInteger(batch.action) && batch.action >= -1 && confirmedSeat;
    const leaked = batch.leaked ?? (enemies.length === 1 ? enemies[0].leaked : undefined);
    if (onlyLeaks && !(known(leaked) && leaked > 0 && confirmedSeat)) return [];
    return [{
      id: index, player: wave.boss_groups ? '战区 ' + display(batch.player)
        : seats.includes(batch.player) ? playerName(report, batch.player) : '公共编排',
      action: batch.action === -2 ? '未定位' : batch.action === -1 ? '额外出怪' : batch.action,
      enemies: enemies.map(enemy => display(enemy.name ?? enemy.id)).join(' / '),
      planned: batch.planned ?? (enemies.length === 1 ? enemies[0].planned : undefined),
      leaked: confirmedSeat ? leaked : undefined,
      unit: enemies.map(enemy => display(enemy.unit_power)).join(' / '),
      power: renderCell(cell(batch.power, !completeBatch || (count(batch.unpriced) ?? 0) > 0)),
    }];
  });
  if (wave?.boss_groups) return ordinary;
  for (const seat of seats) {
    const leaked = tokenValue(row, 'leaks', seat);
    if (!leaked) continue;
    const power = tokenValue(row, 'power', seat);
    const missing = tokenValue(row, 'unpriced', seat);
    ordinary.push({id:'token-' + seat, player:playerName(report, seat), action:'额外出怪',
      enemies:'Token', leaked, power:power || !missing ? renderCell(cell(power)) : '—'});
  }
  return ordinary;
}

export function hasBossResult(row) {
  return [row?.boss_settlement, row?.boss_damage, row?.boss_percent]
    .some(values => seats.some(seat => count(map(values)[seat]) !== null));
}

export function reportBossRounds(report) {
  const rounds = listed(report?.capture?.boss_rounds).filter(round => Number.isInteger(round) && round > 0 && round <= 99);
  const observed = roundEntries(report).filter(([, row]) => row.phase === 'boss' || hasBossResult(row)
    || seats.some(seat => count(map(row.boss_totals)[seat]) > 0)
    || listed(row.boss_official).length || listed(row.boss_protocol_rank).length || listed(row.boss_uplink_rows).length).map(([round]) => round);
  const legacy = !report?.captureSessionId && !rounds.length ? bossRounds : [];
  return [...new Set([...rounds, ...observed, ...legacy])].sort((a, b) => a - b);
}

export function bossChartRows(report, round) {
  const row = report?.rounds?.[round];
  const result = [row?.boss_settlement, row?.boss_damage, row?.boss_totals]
    .find(values => seats.some(seat => count(map(values)[seat]) !== null));
  const damage = map(result);
  const eliminated = map(report?.eliminated);
  const players = map(report?.players);
  const hp = map(report?.hp);
  return seats.filter(seat => count(damage[seat]) !== null
    || (!(Number.isInteger(eliminated[seat]) && eliminated[seat] < round)
      && (Object.hasOwn(players, seat) || count(hp[seat]) !== null || report?.capture?.self === seat)))
    .map(seat => ({id:seat, name:playerName(report, seat), damage:count(damage[seat])}));
}

export function bossSummary(report, detailRound, rounds = reportBossRounds(report)) {
  return seats.map(seat => {
    const timeline = seatTimeline(report, seat, Math.max(detailRound || 0, ...rounds));
    const rows = Object.fromEntries(rounds.map(round => {
      const row = report?.rounds?.[round];
      const percent = count(map(row?.boss_percent)[seat]);
      const damage = count(map(row?.boss_settlement)[seat] ?? map(row?.boss_damage)[seat]
        ?? map(row?.boss_totals)[seat]);
      return ['round' + round, percent !== null
        ? percent + '%' + (damage !== null ? ' · ' + display(damage) : '')
        : damage === null ? timeline.get(round)?.label ?? '—' : display(damage)];
    }));
    const details = report?.rounds?.[detailRound];
    const ranks = listed(details?.boss_protocol_rank ?? details?.boss_official)
      .filter(item => item?.player === seat && count(item.damage) !== null);
    return {id: seat, player: playerName(report, seat), ...rows,
      uplink: renderCell(cell(map(details?.boss_uplink)[seat],
        report?.capture?.capture_coverage !== 'observed' || details?.boss_uplink_dropped > 0)),
      rank: renderCell(total(ranks.map(item => cell(item.damage))))};
  });
}

export function damageRows(report, round) {
  const row = report?.rounds?.[round];
  const ids = ['未知', '干员', '法术／陷阱', '无攻击实例'];
  return [
    ...Object.entries(map(row?.boss_settlement)).filter(([seat, damage]) => seats.includes(Number(seat)) && count(damage) !== null)
      .map(([seat, damage]) => ({id:'settlement' + seat, source:'游戏结算', player:playerName(report, Number(seat)), damage})),
    ...listed(row?.boss_protocol_rank).filter(Boolean).map((item, index) => ({
      id: 'wire-rank' + index, source: '协议榜单', player: playerName(report, item.player),
      unit: item.identifier, type: '棋子', damage: item.damage,
    })),
    ...listed(row?.boss_official).filter(Boolean).map((item, index) => ({
      id: 'rank' + index, source: typeof item.source === 'string' ? item.source : '官方榜单',
      player: playerName(report, item.player),
      unit: item.identifier, type: '棋子', damage: item.damage,
    })),
    ...listed(row?.boss_uplink_rows).filter(Boolean).map((item, index) => ({
      id: 'uplink' + index, source: '本端上报', player: playerName(report, item.player),
      unit: item.attacker, type: Number.isInteger(item.source) && item.source >= 0 && item.source < ids.length ? ids[item.source] : display(item.source), damage: item.damage,
      sequence: item.sequence, ordinal: item.ordinal,
    })),
  ];
}

export function historySummary(report, file, time) {
  const rounds = roundEntries(report);
  const [round, last] = rounds.at(-1) ?? [];
  return {time, progress: round ? '第 ' + round + ' 回合 · ' + phaseLabel(last.phase) : '—',
    players: seats.map(seat => map(report?.players)[seat]).filter(name => typeof name === 'string').join('、'),
    file};
}
