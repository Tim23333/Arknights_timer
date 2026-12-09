import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createWeightedCache} from '../../src/renderer/shared/data/weightedCache.mjs';

test('estimated peaks are reserved and readers pin the same loaded object', async () => {
  const disposed = [];
  const cache = createWeightedCache({maxWeight:100,maxEntries:6,maxInflight:2,
    dispose:value => disposed.push(value)});
  const gate = Promise.withResolvers();
  const a = cache.acquire('a',{peak:80,load:() => gate.promise,measure:() => 45});
  const b = cache.acquire('a',{peak:80,load:() => assert.fail('duplicate load')});
  const c = cache.acquire('c',{peak:80,load:() => assert.fail('over budget'),measure:() => 45});
  const rejected = assert.rejects(c,error => error.retryable);
  assert.equal(cache.stats.reserved,80);
  assert.equal(cache.stats.waiting,1);
  gate.resolve({value:'a'});
  const [first,second] = await Promise.all([a,b]);
  assert.equal(first.value,second.value);
  await rejected;
  first.release();
  await assert.rejects(cache.acquire('c',{peak:80,load:() => assert.fail('still pinned')}),error => error.retryable);
  second.release();
  const next = await cache.acquire('c',{peak:80,load:() => 'c',measure:() => 60});
  assert.deepEqual(disposed,[{value:'a'}]);
  next.release();
  assert.equal(cache.stats.reserved,60);
});

test('throwing decoder and excessive measured value release all reserved bytes', async () => {
  const disposed = [];
  const cache = createWeightedCache({maxWeight:100,maxEntries:3,maxInflight:1,
    dispose:value => disposed.push(value)});
  await assert.rejects(cache.acquire('broken',{peak:80,load:() => {throw Error('decode');}}),/decode/);
  await assert.rejects(cache.acquire('big',{peak:20,load:() => 'too big',measure:() => 21}),error => error.retryable);
  assert.deepEqual(disposed,['too big']);
  assert.equal(cache.stats.reserved,0);
  assert.equal(cache.stats.entries,0);
  assert.equal(await cache.use('ok',{peak:40,load:() => true},value => value),true);
});
