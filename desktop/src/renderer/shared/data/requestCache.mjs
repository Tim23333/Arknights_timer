import {CacheCapacityError,metadataBytes} from './weightedCache.mjs';

/** Small request cache. Separate completed results from the bounded pending load queue. */
export function createRequestCache(limit,{maxInflight = Math.min(2,limit),maxQueued = limit,
  maxWeight = 16 * 1024 * 1024,measure = metadataBytes} = {}) {
  if (![limit,maxInflight,maxQueued,maxWeight].every(Number.isSafeInteger) ||
      limit < 1 || maxInflight < 1 || maxQueued < 0 || maxWeight < 1) {
    throw new RangeError('请求缓存容量无效');
  }
  const ready = new Map(), pending = new Map(), queued = [];
  let active = 0, weight = 0;

  function remember(key,promise,value) {
    const bytes = measure(value);
    if (!Number.isSafeInteger(bytes) || bytes < 0 || bytes > maxWeight) return;
    while (ready.size >= limit || weight + bytes > maxWeight) {
      const oldest = ready.keys().next().value;
      weight -= ready.get(oldest).bytes;
      ready.delete(oldest);
    }
    ready.set(key,{promise,bytes});
    weight += bytes;
  }

  async function start({key,load,promise,resolve,reject}) {
    active++;
    try {
      const value = await Promise.resolve().then(load);
      remember(key,promise,value);
      resolve(value);
    } catch (error) {reject(error);}
    finally {
      pending.delete(key);
      active--;
      if (queued.length) void start(queued.shift());
    }
  }

  return {
    get(key,load) {
      const existing = ready.get(key);
      if (existing) {
        ready.delete(key);
        ready.set(key,existing);
        return existing.promise;
      }
      if (pending.has(key)) return pending.get(key);
      if (active >= maxInflight && queued.length >= maxQueued) return Promise.reject(new CacheCapacityError());
      const task = {key,load,...Promise.withResolvers()};
      pending.set(key,task.promise);
      if (active < maxInflight) void start(task);
      else queued.push(task);
      return task.promise;
    },
    get stats() {return {ready:ready.size,active,waiting:queued.length,weight};},
  };
}
