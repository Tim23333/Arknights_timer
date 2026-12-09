import assert from 'node:assert/strict';
import test from 'node:test';
import {createRequestCache} from '../../src/renderer/shared/data/requestCache.mjs';

test('bounded request cache deduplicates pending work and evicts the least recently used result', async () => {
  const cache = createRequestCache(2);
  let loads = 0;
  const a = cache.get('a',() => ++loads);
  assert.equal(cache.get('a',() => assert.fail('duplicate load')),a);
  await a;
  await cache.get('b',() => ++loads);
  await cache.get('a',() => assert.fail('cache miss'));
  await cache.get('c',() => ++loads);
  await cache.get('b',() => ++loads);
  assert.equal(loads,4);
});

test('failed loads release the slot and overflow is rejected instead of bypassing concurrency', async () => {
  const cache = createRequestCache(1);
  let finish;
  const first = cache.get('a',() => new Promise(resolve => {finish = resolve;}));
  const second = cache.get('b',() => {throw new Error('offline');});
  const failed = assert.rejects(second,/offline/);
  await assert.rejects(cache.get('c',() => assert.fail('overflow started')),error => error.retryable);
  assert.equal(cache.get('a',() => assert.fail('pending entry was evicted')),first);
  assert.equal(cache.stats.active,1);
  assert.equal(cache.stats.waiting,1);
  finish('first');
  await first;
  await failed;
  await assert.rejects(cache.get('b',() => {throw new Error('offline again');}),/offline again/);
  assert.equal(await cache.get('b',() => 'recovered'),'recovered');
});
