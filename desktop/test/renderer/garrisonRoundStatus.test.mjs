import test from 'node:test';
import assert from 'node:assert/strict';
import {roundMatrix, overviewRows, playerName} from '../../src/renderer/features/garrison/analytics/report.mjs';

test('the hidden Boss entry requires observed progression and yields to a late settlement, including zero', () => {
  const report = {players:{1:'一',2:'二'}, rounds:{14:{phase:'boss'}}, capture:{boss_rounds:[14,15]}};
  const fourteenth = () => roundMatrix(report, 15).rows.find(row => row.round === 14);
  assert.equal(fourteenth().hiddenBossEntry, false);
  report.rounds[15] = {phase:'prep'};
  assert.equal(fourteenth().hiddenBossEntry, true);
  // The PC archive advances the ordinary Boss row to settlement before storing it.
  Object.assign(report.rounds[14], {phase:'settle', boss_status:'observed',
    boss_protocol_rank:[{player:1, damage:120}], boss_uplink:{1:150}});
  assert.equal(fourteenth().hiddenBossEntry, true);
  delete report.rounds[15];
  assert.equal(fourteenth().hiddenBossEntry, false);
  report.rounds[15] = {phase:'settle', boss_settlement:{1:200}};
  report.rounds[14].boss_settlement = {1:0};
  assert.equal(fourteenth().hiddenBossEntry, false);
  assert.equal(fourteenth().seat1.damage, 0);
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
