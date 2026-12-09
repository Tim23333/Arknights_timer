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
function renderMetric(metric, value) {
  if (metric === 'assist' && completeZero(value)) return '未协防';
  if (metric === 'hp' && isComplete(value) && value.value > 0) return '-' + renderCell(value);
  return renderCell(value);
}

function total(cells) {
  return cells.length && cells.every(isComplete) ? cell(cells.reduce((sum, item) => sum + item.value, 0)) : cell(null);
}

/** 实时合计：把当前已观察到的回合直接相加，未出数的回合跳过，随战局推进持续更新。 */
function liveTotal(cells) {
  const known = cells.filter(isComplete);
  return known.length ? cell(known.reduce((sum, item) => sum + item.value, 0)) : cell(null);
}

function leakCell(row, seat) {
  const value = count(map(row.leaks)[seat]);
  if (value !== null) return cell(value, row.leaks_status !== 'reported');
  const fallback = count(map(row.leak_minimums)[seat]);
  return cell(fallback, true);
}

export function displayLeaks(row, seat) {
  return renderCell(leakCell(row, seat));
}

const assistCounts = row => map(row.assists_others ?? row.assists);

function roundMetric(row, metric, seat) {
  if (metric === 'leaks') return leakCell(row, seat);
  if (metric === 'assist') return cell(assistCounts(row)[seat],
    !confirmed(row.assists_others_status ?? row.assists_status));
  if (metric === 'hp') return cell(map(row.hp_costs)[seat] ?? map(row.skipped_hp_costs)[seat]);
  const wave = row.wave_power;
  if (wave?.boss_groups) return cell(null);
  const batches = listed(wave?.rows).filter(item => item?.player === seat);
  const powers = batches.map(item => count(item?.power)).filter(item => item !== null);
  if (!powers.length && !listed(wave?.confirmed_players).includes(seat)) return cell(null);
  return cell(powers.length ? powers.reduce((sum, value) => sum + value, 0) : batches.length ? null : 0,
    !listed(wave?.confirmed_players).includes(seat) || batches.some(item => (count(item.unpriced) ?? 0) > 0 || count(item.power) === null));
}

export function displayWavePower(row, seat) {
  return renderCell(roundMetric(row, 'power', seat));
}

const emptyMatrixValues = metrics.map(() => cell(null));

export function lastRoundNumber(numbers) {
  return listed(numbers).reduce((last, round) => Number.isInteger(round) && round > last && round <= 99 ? round : last, 0);
}

function matrixItems(values) {
  const noLeaks = completeZero(values[0]);
  return metrics.map(([key, label], index) => {
    const measurement = values[index];
    if (noLeaks && (key === 'leaks' || (key === 'power' && (measurement.value === null || measurement.value === 0)))) {
      return {key, label, value:'未漏怪', result:'no-leak'};
    }
    const result = key === 'hp' && isComplete(measurement) && measurement.value > 0 ? 'hp-loss' : null;
    const noAssist = key === 'assist' && completeZero(measurement) ? 'no-assist' : null;
    return {key, label, value:renderMetric(key, measurement), result: noAssist ?? result};
  });
}

// Advance in round order so a late observation cannot relabel earlier rounds.
function seatTimeline(report, seat, limit) {
  const states = new Map();
  const death = report?.eliminated?.[seat];
  let connection = 0, quit = null;
  for (let round = 1; round <= limit; round++) {
    const code = report?.rounds?.[round]?.seat_connections?.[seat];
    if ([1, 2, 3].includes(code)) connection = code;
    if (code === 3) quit ??= round;
    const dead = Number.isInteger(death) && death > 0 && round >= death;
    const label = dead ? '已阵亡' : quit !== null ? '已退出' : connection === 2 ? '断联' : '';
    if (label) states.set(round, {label, terminalBefore: (dead && round > death) || (quit !== null && round > quit)});
  }
  return states;
}

export function roundMatrix(report, forecastLimit = 0) {
  const rounds = roundEntries(report);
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
      row[key] = {items:matrixItems(values ?? emptyMatrixValues), stateLabel:state?.label};
      if (row.boss && !state?.terminalBefore) {
        const data = evidence.get(row.round);
        row[key].damage = count(data?.boss_settlement?.[seat] ?? data?.boss_damage?.[seat] ?? data?.boss_totals?.[seat]);
        row[key].percent = count(data?.boss_percent?.[seat]);
      }
    });
    // 合计行是"实时表达式"：对当前全部已观察回合求数值和，不等所有回合结束。
    summary[key] = {items:matrixItems(metrics.map((_, index) =>
      liveTotal([...observations.values()].map(values => values[index]))))};
  }
  if (rounds.length) rows.push(summary);
  return {columns, rows};
}

export function overviewRows(report) {
  const aggregate = new Map();
  const seen = new Map(roundEntries(report));
  const limit = Math.max(15, ...seen.keys());
  const timelines = new Map(seats.map(seat => [seat, seatTimeline(report, seat, limit)]));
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
        result[key] = state && (state.terminalBefore || !isComplete(value)) ? state.label : renderMetric(metric, value);
        if (seen.has(round) && !state?.terminalBefore) aggregate.set(key, [...(aggregate.get(key) ?? []), value]);
      }
    }
    return result;
  });
  return [...rows, {id: 'total', round: '合计', phase: seen.size + ' 回合',
    ...Object.fromEntries([...aggregate].map(([key, values]) => [key,
      seen.size === Math.max(0, ...seen.keys()) ? renderMetric(key.startsWith('hp') ? 'hp' : null, total(values)) : '—'])),
  }];
}

export function assistRows(report, round) {
  const row = report?.rounds?.[round];
  if (!row || (!Array.isArray(row.assist_pairs) && !confirmed(row.assists_others_status ?? row.assists_status))) return [];
  const complete = confirmed(row.assists_others_status ?? row.assists_status);
  const counts = assistCounts(row);
  const covered = new Set(seats.filter(seat => count(counts[seat]) !== null));
  const pairs = new Map();
  for (const pair of listed(row.assist_pairs)) {
    if (seats.includes(pair?.killer) && seats.includes(pair?.owner) && count(pair.count) !== null) {
      pairs.set(pair.killer + ':' + pair.owner, cell(pair.count, !complete));
    }
  }
  const matrix = seats.map(killer => seats.map(owner => pairs.get(killer + ':' + owner)
    ?? cell(complete && covered.has(killer) && covered.has(owner) ? 0 : null)));
  const byKiller = matrix.map((values, index) => ({
    id: seats[index], killer: playerName(report, seats[index]),
    ...Object.fromEntries(values.map((value, col) => ['seat' + seats[col], renderCell(value)])),
    total: renderMetric('assist', cell(counts[seats[index]], !complete)),
  }));
  return byKiller;
}

export function waveRows(report, round, onlyLeaks = false) {
  const wave = report?.rounds?.[round]?.wave_power;
  return listed(wave?.rows).flatMap((batch, index) => {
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
