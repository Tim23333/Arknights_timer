import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createLatestUpdates} from '../../src/renderer/shared/data/liveUpdates.mjs';

test('clock relay invalidates immediately when another channel changes battle before a background draw', () => {
  const scheduled = [], clocks = [], draws = [];
  const updates = createLatestUpdates(cb => scheduled.push(cb), values => draws.push(values), {
    sessionTopics:['clock','stage_global'], onClock:clock => clocks.push(clock?.fixedFrame ?? null),
  });
  const data = (sessionId, fixedFrame) => ({meta:{sessionId},fixedFrame});
  updates.receive('clock', {streamId:'c', sequence:1, topic:'clock', data:data('alpha',50)});
  updates.receive('modules', {streamId:'m', sequence:1, topic:'stage_global', data:data('bravo',0)});
  updates.receive('clock', {streamId:'c', sequence:2, topic:'clock', data:data('alpha',51)});
  assert.deepEqual(clocks, [50,null]);
  updates.receive('clock', {streamId:'c', sequence:3, topic:'clock', data:data('bravo',1)});
  assert.deepEqual(clocks, [50,null,1]);
  scheduled.shift()();
  assert.equal(draws[0].clock.meta.sessionId, 'bravo');
});

test('100 clock samples schedule one draw, retaining only actual latest sample', () => {
  const draws = [], scheduled = [];
  const updates = createLatestUpdates(callback => scheduled.push(callback), values => draws.push(values));
  for (let sequence = 1; sequence <= 100; sequence++) updates.receive('clock', {streamId: 'a', sequence, topic: 'clock', data: {fixedFrame: sequence}});
  assert.equal(scheduled.length, 1);
  scheduled.shift()();
  assert.equal(draws[0].clock.fixedFrame, 100);
});

test('reconnect ignores older replay; a restarted server accepts reset sequences', () => {
  const scheduled = [], draws = [];
  const updates = createLatestUpdates(callback => scheduled.push(callback), values => draws.push(values));
  updates.receive('clock', {streamId: 'a', sequence: 10, topic: 'clock', data: {fixedFrame: 10}});
  updates.receive('clock', {streamId: 'a', sequence: 9, topic: 'clock', data: {fixedFrame: 9}});
  scheduled.shift()();
  assert.equal(draws[0].clock.fixedFrame, 10);
  updates.receive('clock', {streamId: 'b', sequence: 1, topic: 'clock', data: null});
  scheduled.shift()();
  assert.equal(draws[1].clock, null);
});
