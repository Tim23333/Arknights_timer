import test from 'node:test';
import assert from 'node:assert/strict';
import {roundMatrix} from '../../src/renderer/features/garrison/analytics/report.mjs';
import {captureDetails} from '../../src/renderer/features/garrison/analytics/details.mjs';

test('a source discrepancy keeps the selected zero and exposes its provenance', () => {
  const report = {players:{1:'一'}, capture:{self:1}, rounds:{5:{phase:'settle', leaks:{1:0},
    leaks_status:'reported', sourceStates:{'leaks.1':{collectionState:'current',source:'memory',comparisonState:'different'}}}},
    evidenceState:{persistenceState:'pending',committedWatermark:4,evidenceWatermark:5,evidenceGaps:0}};
  const cell = roundMatrix(report).rows.find(row => row.round === 5).seat1;
  assert.equal(cell.items[0].value, '未漏怪');
  assert.ok(captureDetails(report).some(([key, value]) => key === '来源差异' && value.includes('采用内存')));
  assert.ok(captureDetails(report).some(([key, value]) => key === '关键证据保存' && value === '待提交'));
});

test('Boss values fall back per seat and preserve a selected zero', () => {
  const report = {players:{1:'一',2:'二'}, rounds:{14:{phase:'settle',boss_settlement:{1:0},boss_damage:{2:30}}}};
  const row = roundMatrix(report).rows.find(row => row.round === 14);
  assert.equal(row.seat1.damage, 0);
  assert.equal(row.seat2.damage, 30);
});
