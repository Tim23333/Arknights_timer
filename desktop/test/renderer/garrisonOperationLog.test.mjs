import test from 'node:test';
import assert from 'node:assert/strict';
import {operationRecords} from '../../src/renderer/features/garrison/operationLog.mjs';

const event = (id, type, extra = {}) => ({id, round:3, seat:1, type, chessId:'chess_a',
  position:{x:2, y:4}, sourceFrame:12, ...extra});

test('a later formation revision and replayed shop receipt keep their latest data once', () => {
  const first = event('opening', '开战阵容', {category:'作战', items:[]});
  const final = {...first, items:[{chessId:'chess_b'}]};
  const receipt = event('old', '商店购买', {category:'商店', goodsType:0, refreshSeq:4, slotId:3});
  const live = {...receipt, id:'live', instanceId:37};
  assert.deepEqual(operationRecords([first, receipt, final, live], 1), [final, live]);
});

test('legacy local openings form one row without consuming later deployments or changing native order', () => {
  const modern = event('shop', '商店购买', {category:'商店'});
  const opening = event(1, '开战部署');
  const deployed = event(2, '部署', {instanceId:7, sourceFrame:40});
  const second = event(3, '开战部署', {chessId:'chess_b', position:{x:5,y:3}, sourceFrame:15});
  const redeployed = event(4, '重新部署', {sourceFrame:70});
  const result = operationRecords([modern, opening, deployed, second, {...opening}, redeployed, {...deployed}], 1);
  assert.deepEqual(result.map(row => row.type), ['商店购买', '开战阵容', '部署', '重新部署']);
  assert.equal(result[0], modern);
  assert.deepEqual(result[1].items.map(row => [row.chessId, row.position, row.sourceFrame]),
    [['chess_a',{x:2,y:4},12], ['chess_b',{x:5,y:3},15]]);
  assert.deepEqual(result.slice(2).map(row => [row.category, row.change, row.sourceFrame]),
    [['作战','(2, 4)',40], ['作战','(2, 4)',70]]);
});

test('legacy records require a matched seat, a known event and complete combat evidence', () => {
  const known = event(1, '部署');
  for (const seat of [undefined, 0, 2, '1']) assert.deepEqual(operationRecords([known], seat), []);
  assert.deepEqual(operationRecords([null, event(1, '命中'), event(2, '合成'), event(3, '开战部署', {seat:2}),
    event(4, '部署', {sourceFrame:null}), event(5, '部署', {position:{x:null,y:0}})], 1), []);
  assert.deepEqual(operationRecords([], 1), []);
});

test('a verified legacy deployment retains the signed board row', () => {
  const [row] = operationRecords([event(7, '部署', {position:{x:3, y:-1}})], 1);
  assert.equal(row?.change, '(3, -1)');
});

test('a mixed archive keeps the modern formation at its original position and merges only missing pieces', () => {
  const shop = event('shop', '商店购买', {category:'商店'});
  const formation = event('full', '开战阵容', {category:'作战',
    items:[{chessId:'chess_a', position:{x:2,y:4}}]});
  const result = operationRecords([event(1, '开战部署'), shop, formation,
    event(2, '开战部署', {chessId:'chess_b'}), {...shop}], 1);
  assert.deepEqual(result.map(row => row.id), ['shop', 'full']);
  assert.deepEqual(result[1].items.map(item => item.chessId), ['chess_a', 'chess_b']);
  assert.equal(formation.items.length, 1);
});
