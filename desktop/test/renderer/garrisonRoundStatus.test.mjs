import test from 'node:test';
import assert from 'node:assert/strict';
import {createSettlementFallbackLog} from '../../src/renderer/features/garrison/analytics/settlementFallbackLog.mjs';
import {assistRows, bossChartRows, bossSummary, roundMatrix, overviewRows, playerName, waveRows} from '../../src/renderer/features/garrison/analytics/report.mjs';

test('Token supplements add to existing cells without changing ordinary zero and missing states', () => {
  const report = {players:{1:'甲',2:'乙',3:'丙'}, rounds:{2:{phase:'settle',
    leaks:{1:0,2:1}, leaks_status:'reported', hp_costs:{1:3}, assists_others:{1:11,2:0}, assists_others_status:'reported',
    tokenStats:{leaks:{1:3,3:1}, assists:{1:2}, power:{1:50}, pairs:[{killer:1,owner:2,count:2}],
      unpriced:{1:1}}}}};
  const values = (row, seat) => row[`seat${seat}`].items.map(item => item.value);
  const rows = roundMatrix(report).rows;
  assert.deepEqual(values(rows[1], 1), ['3','13','50','-3']);
  assert.deepEqual(values(rows[1], 2), ['1','未协防','—','—']);
  assert.equal(values(rows[1], 3)[0], '1');
  assert.equal(values(rows.at(-1), 1)[2], '50');
  assert.equal(overviewRows(report)[1].assist1, '13');
  assert.equal(assistRows(report, 2)[0].seat2, '2');
  assert.deepEqual(waveRows(report, 2, true)[0],
    {id:'token-1',player:'甲',action:'额外出怪',enemies:'Token',leaked:3,power:'50'});
  delete report.rounds[2].tokenStats;
  assert.deepEqual(values(roundMatrix(report).rows[1], 1), ['未漏怪','11','未漏怪','-3']);
});

test('display fallbacks are logged once per seat and round across views and preserve raw evidence', async () => {
  const events = [];
  const log = createSettlementFallbackLog('a'.repeat(32), async (_path, request) => {
    events.push(JSON.parse(request.body));
    return {ok:true};
  });
  const report = {players:{1:'甲',2:'乙'}, rounds:{1:{phase:'settle', leaks:{1:0,2:0}, leaks_status:'reported',
    hp_costs:{1:0,2:0},
    assists_others:{2:1}, assists_others_status:'observed', assist_pairs:[{killer:2,owner:1,count:1}]}}};
  const raw = JSON.stringify(report);
  const view = roundMatrix(report, 3, log);
  assert.equal(view.rows[0].seat1.items[1].value, '—');
  assert.equal(view.rows[1].seat1.items[1].value, '—');
  overviewRows(report, log);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(events.map(event => event.rounds), [{'1':[1]}]);
  assert.equal(events[0].field, 'count');
  assert.equal(JSON.stringify(report), raw);
  const missing = {players:report.players, rounds:{3:{phase:'settle'}}};
  const pairs = assistRows(missing, 3, log);
  assistRows(missing, 3, log);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(pairs[0].seat2, '—');
  assert.equal(pairs[0].total, '—');
  assert.deepEqual(events.slice(1).map(({field, rounds}) => [field, rounds]), [
    ['count', {'3':[1,2]}], ['pair', {'3':[12,21]}],
  ]);
  report.rounds[1].assists_others[1] = 2;
  assert.equal(overviewRows(report, log)[0].assist1, '2');
});

test('temporary diagnostic failure retries the same bounded batch without waiting for another render', async () => {
  const requests = [];
  const log = createSettlementFallbackLog(undefined, async (_path, options) => {
    requests.push(options.body);
    return {ok:requests.length > 1, status:requests.length === 1 ? 503 : 200};
  }, async () => {});
  for (let round = 1; round <= 25; round++) log(round, 1, 'pair', 2);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 3);
  assert.equal(requests[0], requests[1]);
  assert.equal(Object.keys(JSON.parse(requests[0]).rounds).length, 24);
  assert.deepEqual(JSON.parse(requests[2]).rounds, {'25':[12]});
});

test('unknown assists display a dash throughout and are logged only after settlement', () => {
  const fallback = [];
  const log = (...fields) => fallback.push(fields);
  const row = {phase:'loading'};
  const report = {players:{1:'甲', 2:'乙'}, rounds:{1:row}};
  const displayAssist = output => output.seat1.items.find(item => item.key === 'assist').value;

  for (const phase of ['loading', 'prep', 'self', 'assist', 'pause']) {
    row.phase = phase;
    const view = roundMatrix(report, 0, log);
    assert.equal(displayAssist(view.rows[0]), '—');
    assert.equal(displayAssist(view.rows.at(-1)), '—');
    assert.equal(overviewRows(report, log)[0].assist1, '—');
    assert.equal(assistRows(report, 1, log)[0].seat2, '—');
  }
  assert.deepEqual(fallback, []);

  Object.assign(row, {assists_others:{2:1}, assists_others_status:'observed',
    assist_pairs:[{killer:2, owner:1, count:1}]});
  assert.equal(overviewRows(report, log)[0].assist2, '1');
  row.phase = 'settle';
  const settledView = roundMatrix(report, 0, log);
  assert.equal(displayAssist(settledView.rows[0]), '—');
  assert.equal(displayAssist(settledView.rows.at(-1)), '—');
  assert.equal(overviewRows(report, log)[0].assist2, '1');
  assert.equal(assistRows(report, 1, log)[0].seat2, '—');
  assert.ok(fallback.some(entry => entry.join('/') === '1/1/pair/2'));

  row.phase = 'end';
  assert.equal(overviewRows(report, log)[0].assist1, '—');
  Object.assign(row, {assists_others:{1:0, 2:1}, assists_others_status:'reported'});
  assert.equal(overviewRows(report, log)[0].assist1, '未协防');
});

test('settled rounds preserve observed leak values and log unavailable counts and power across views', async () => {
  const row = {phase:'self', leaks:{3:0}, leaks_status:'reported',
    hp_costs:{1:7,2:2,3:4,4:1}, assists_others:{1:0,2:0,3:0,4:0}, assists_others_status:'skipped'};
  const report = {players:{1:'甲',2:'乙',3:'丙',4:'丁'}, rounds:{8:row}};
  const events = [];
  const log = createSettlementFallbackLog(undefined, async (_path, options) => {
    events.push(JSON.parse(options.body));
    return {ok:true};
  });
  const seat = number => roundMatrix(report, 9, log).rows[7]['seat' + number].items.map(item => item.value);
  assert.deepEqual(seat(1), ['—','未协防','—','-7']);
  assert.deepEqual(seat(3), ['未漏怪','未协防','—','-4']);
  assert.equal(overviewRows(report, log)[7].power3, '—');
  assert.equal(events.length, 0);

  row.phase = 'settle';
  const raw = structuredClone(report);
  assert.deepEqual(seat(1), ['—','未协防','—','-7']);
  assert.deepEqual(seat(3), ['未漏怪','未协防','未漏怪','-4']);
  const overview = overviewRows(report, log);
  assert.equal(overview[7].leaks4, '—');
  assert.equal(overview[7].power4, '—');
  assert.equal(overview[8].leaks4, '—');
  assert.equal(overview.at(-1).power4, '—');
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(events, ['leaks','power'].map(field => ({event:'garrison.settlement.display_fallback',
    field, rounds:{8:[1,2,4]}})));
  assert.deepEqual(report, raw);

  row.leak_minimums = {1:2};
  row.wave_power = {rows:[{player:1,power:120.5,unpriced:1}]};
  assert.deepEqual(seat(1), ['2','未协防','120.5','-7']);
});

test('observed assists display plain counts in the matrix, pair details, image data and totals', () => {
  const report = {players:{1:'一',2:'二',3:'三'}, rounds:{
    1:{phase:'settle', seat_connections:{3:3}, assists_others:{1:0,2:2}, assists_others_status:'reported'},
    2:{phase:'settle', assists_others:{1:0,2:1,3:0}, assists_others_status:'observed',
      assist_pairs:[{killer:2,owner:1,count:1}]},
  }};
  const rows = roundMatrix(report).rows;
  const value = (row, seat) => row['seat' + seat].items.find(item => item.key === 'assist').value;
  assert.equal(value(rows[1],2),'1');
  assert.equal(value(rows[1],1),'—');
  assert.equal(value(rows[0],1),'未协防');
  assert.equal(value(rows.at(-1),2),'3');
  assert.equal(rows[1].seat3.stateLabel,'已退出');
  const detail = assistRows(report,2);
  assert.equal(detail[1].seat1,'1');
  assert.equal(detail[1].seat2,'—');
  assert.equal(detail[1].total,'1');
  assert.equal(detail[2].total,'已退出');
  const overview = overviewRows(report);
  assert.equal(overview[1].assist2,'1');
  assert.equal(overview[1].assist3,'已退出');
  assert.equal(overview.at(-1).assist2,'3');
});

test('missing round coverage allows only a positive cumulative lower bound', () => {
  const report = {players:{1:'一'}, rounds:{2:{phase:'settle', assists_others:{1:3}, assists_others_status:'reported'}}};
  const assist = row => row.seat1.items.find(item => item.key === 'assist').value;
  assert.equal(assist(roundMatrix(report).rows.at(-1)), '3');
  assert.equal(overviewRows(report).at(-1).assist1, '3');
  report.rounds[2].assists_others[1] = 0;
  assert.equal(assist(roundMatrix(report).rows.at(-1)), '—');
  report.rounds[1] = {phase:'settle'};
  assert.equal(assist(roundMatrix(report).rows.at(-1)), '—');
  report.rounds[1] = {phase:'settle', assists:{1:0}, assists_status:'reported'};
  assert.equal(assist(roundMatrix(report).rows.at(-1)), '未协防');
  assert.equal(overviewRows(report).at(-1).assist1, '未协防');
});

test('a round-local participation witness keeps a recorded assist visible after an earlier exit', () => {
  const report = {players:{1:'一',2:'二'}, rounds:{
    3:{phase:'settle', seat_connections:{2:3}},
    4:{phase:'settle', assist_participants:[2], assists_others:{2:1}, assists_others_status:'observed'},
    5:{phase:'prep'},
    6:{phase:'settle', seat_connections:{2:1}, assists_others:{2:2}, assists_others_status:'reported'}
  }};
  const rows = overviewRows(report);
  assert.deepEqual([rows[3].assist2, rows[4].assist2, rows[5].assist2], ['1','已退出','2']);
  assert.equal(assistRows(report,4)[1].total, '1');
});

test('legacy totals that include self-rescues retain only evidenced cross-seat counts', () => {
  for (const source of ['host_protocol', 'timeline_memory']) {
    const row = {phase:'settle', assists:{1:3, 2:6, 3:0}, assists_status:'reported',
      assist_pairs:[{killer:1, owner:1, count:3}, {killer:2, owner:1, count:2}, {killer:2, owner:1, count:1}]};
    const report = {capture:{source}, players:{1:'一',2:'二',3:'三'}, rounds:{4:row}};
    const view = overviewRows(report).find(item => item.round === 4);
    assert.deepEqual([view.assist1, view.assist2, view.assist3], ['—','2','未协防']);
    const details = assistRows(report,4);
    assert.equal(details[1].seat1, '2');
    assert.equal(details[1].total, '2');
    assert.equal(details[1].seat3, '—');
    row.assists_others = {1:0,2:3,3:0};
    assert.equal(assistRows(report,4)[1].seat3, '—');
    row.assists_others[2] = 2;
    assert.equal(assistRows(report,4)[1].seat3, '0');
  }
});

test('round 15 preserves round 14 seats while settlement is pending and accepts late zero damage', () => {
  const report = {players:{1:'一',2:'二'}, rounds:{14:{phase:'settle',boss_status:'observed',
    boss_protocol_rank:[{player:1,damage:120}],boss_uplink:{1:150}}}, capture:{boss_rounds:[14,15]}};
  const fourteenth = () => roundMatrix(report, 15).rows.find(row => row.round === 14);
  assert.equal(fourteenth().seat1.uplink, null); // forecast alone is insufficient
  report.rounds[15] = {phase:'prep'};
  assert.equal(fourteenth().seat1.uplink, 150);
  assert.equal(fourteenth().seat2.uplink, null);
  assert.equal(fourteenth().seat1.damage, null);
  assert.equal(fourteenth().seat1.percent, null);
  assert.equal(bossSummary(report,14)[0].round14, '—');
  report.rounds[15] = {phase:'settle', boss_settlement:{1:200}};
  report.rounds[14].boss_settlement = {1:0};
  assert.equal(fourteenth().seat1.damage, 0);
  assert.equal(fourteenth().seat2.damage, null);
});

test('hidden Boss transition keeps uplinks separate from player settlements and rankings', () => {
  const report = {players:{1:'一',2:'二',3:'三',4:'四'},capture:{boss_rounds:[14,15]},rounds:{
    14:{phase:'settle',boss_hp:1000,boss_uplink:{1:120,2:0,3:-1},boss_uplink_dropped:2,
      boss_protocol_rank:[{player:4,identifier:12,damage:400}]},
    15:{phase:'settle',boss_settlement:{1:450},boss_uplink:{2:333}},
  }};
  const before = JSON.stringify(report);
  const view = value => bossChartRows(value,14).map(r => [r.damage,r.uplink,r.percent]);
  assert.deepEqual(view(report), [[null,120,null],[null,0,null],[null,null,null],[null,null,null]]);
  assert.deepEqual(view(JSON.parse(before)),view(report));
  assert.equal(bossChartRows(report,15)[1].uplink,null);
  assert.equal(JSON.stringify(report),before);
  Object.assign(report.rounds[14],{boss_settlement:{1:0},boss_damage:{2:20},boss_percent:{1:0,2:2}});
  assert.deepEqual(view(report).slice(0,2),[[0,120,0],[20,0,2]]);
  assert.equal(roundMatrix(report).rows[13].seat1.damage,0);
});

test('round headers identify the saved local seat even with duplicate or missing names', () => {
  const report = {players:{1:'同名', 2:'同名'}, rounds:{1:{phase:'prep'}}, capture:{self:2}};
  const columns = value => roundMatrix(value).columns.filter(column => column.key !== 'round');
  assert.deepEqual(columns(report).map(({label, self}) => [label, self]), [['同名', false], ['同名', true]]);
  assert.equal(playerName(report, 2), '同名 · 我');
  assert.equal(columns({...report, players:{1:'同名'}}).find(col => col.self).label, '2 号');
  assert.equal(columns({...report, capture:{}}).some(col => col.self), false);
});

test('exit, death and reversible disconnect follow the seat across future boss rows and archive export', () => {
  const report = {players:{1:'一', 2:'二', 3:'三'}, eliminated:{2:12}, rounds:{
    9:{phase:'settle', leaks_status:'reported', leaks:{1:17}},
    10:{phase:'settle', seat_connections:{3:2}},
    11:{phase:'settle'},
    12:{phase:'settle', seat_connections:{1:3, 3:1}, leaks_status:'reported', leaks:{1:1}, hp_costs:{2:4}},
    13:{phase:'prep', leaks_status:'reported', leaks:{1:2}},
  }};
  const {rows} = roundMatrix(JSON.parse(JSON.stringify(report)));
  const seat = (round, id) => rows.find(row => row.round === round)['seat' + id];
  assert.equal(seat(9, 1).stateLabel, undefined);
  assert.equal(seat(9, 1).items[0].value, '17');
  for (const round of [10, 11]) assert.equal(seat(round, 3).stateLabel, '断联');
  assert.equal(seat(12, 3).stateLabel, undefined);
  assert.equal(seat(12, 1).items[0].value, '1');
  assert.equal(seat(12, 2).items[3].value, '-4');
  for (const round of [13, 14, 15]) {
    assert.equal(seat(round, 1).stateLabel, '已退出');
    assert.equal(seat(round, 2).stateLabel, '已阵亡');
    assert.ok(seat(round, 1).items.every(item => item.value === '—'));
  }
  assert.equal(seat('合计', 1).items[0].value, '18');
  const overview = overviewRows(report);
  assert.equal(overview[13].leaks1, '已退出');
  assert.equal(overview[14].hp2, '已阵亡');
});
