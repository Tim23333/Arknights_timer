import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createCheckpoints} from '../../src/renderer/features/stage-simulator/original/checkpoints.mjs';

test('checkpoint eviction retains time zero and keeps the copy reservation outside the LRU', () => {
  const cache = createCheckpoints({limit:2400,copy:550});
  const state = time => ({randomState:time,enemies:[{hp:time}]});
  const save = second => cache.capture(second,() => state(second),() => state(second));
  assert.equal(save(0),true);
  for (let second=1;second<80;second++) assert.equal(save(second),true);
  assert.equal(cache.get(0).randomState,0);
  assert.equal(cache.get(1),undefined);
  assert.equal(cache.get(79).enemies[0].hp,79);
  assert.ok(cache.stats.retained <= 1300);
  cache.clear();
  assert.deepEqual(cache.stats,{entries:0,retained:0});
});

test('oversized checkpoint is rejected before the clone is called', () => {
  const cache = createCheckpoints({limit:1600,copy:400});
  assert.equal(cache.capture(0,() => assert.fail('unexpected copy'),() => new Uint8Array(1600)),false);
  assert.deepEqual(cache.stats,{entries:0,retained:0});
});
