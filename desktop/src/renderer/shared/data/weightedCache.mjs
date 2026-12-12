export class CacheCapacityError extends Error {
  constructor(message = '资源缓存繁忙，请稍后重试') {
    super(message);
    this.name = 'CacheCapacityError';
    this.retryable = true;
  }
}

/** Estimate JSON-shaped objects without serializing a second complete copy. */
export function metadataBytes(value) {
  if (typeof value === 'string') return 32 + value.length * 2;
  if (typeof value !== 'object' || value === null) return 16;
  let bytes = 64;
  if (value instanceof Map) {
    for (const [key,item] of value) bytes += 40 + metadataBytes(key) + metadataBytes(item);
  } else if (Array.isArray(value)) {
    for (const item of value) bytes += 8 + metadataBytes(item);
  } else {
    for (const key of Object.keys(value)) bytes += 24 + metadataBytes(key) + metadataBytes(value[key]);
  }
  return bytes;
}

export function createWeightedCache({maxWeight,maxEntries,maxInflight,maxQueued = maxEntries,
  maxQueuedWeight = maxWeight,dispose = () => {}}) {
  if (![maxWeight,maxEntries,maxInflight,maxQueued,maxQueuedWeight].every(Number.isSafeInteger) ||
      maxWeight < 1 || maxEntries < 1 || maxInflight < 1 || maxQueued < 0 || maxQueuedWeight < 0) {
    throw new RangeError('资源缓存预算无效');
  }
  const entries = new Map(), waiting = new Set();
  let reserved = 0, loading = 0, queuedWeight = 0, hits = 0, evictions = 0, rejected = 0;

  function touch(entry) {
    entries.delete(entry.key);
    entries.set(entry.key,entry);
  }

  function drop(entry) {
    entries.delete(entry.key);
    reserved -= entry.weight;
    evictions++;
    dispose(entry.value);
  }

  function fit(weight) {
    while (reserved + weight > maxWeight) {
      const oldest = [...entries.values()].find(entry => entry.state === 'ready' && entry.pins === 0);
      if (!oldest) return false;
      drop(oldest);
    }
    return true;
  }

  async function start(entry) {
    entry.state = 'loading';
    entry.weight = entry.peak;
    reserved += entry.weight;
    loading++;
    try {
      const value = await Promise.resolve().then(entry.load);
      let weight;
      try {
        weight = entry.measure(value);
        if (!Number.isSafeInteger(weight) || weight < 0 || weight > entry.peak) {
          throw new CacheCapacityError('资源解析超过预算，请缩小资源或稍后重试');
        }
      } catch (error) {
        dispose(value);
        throw error;
      }
      reserved += weight - entry.weight;
      entry.weight = weight;
      entry.value = value;
      entry.state = 'ready';
      entry.resolve(value);
    } catch (error) {
      entries.delete(entry.key);
      reserved -= entry.weight;
      entry.reject(error);
    } finally {
      entry.load = entry.resolve = entry.reject = null;
      loading--;
      pump();
    }
  }

  function pump() {
    for (const entry of waiting) {
      if (loading >= maxInflight) break;
      const available = fit(entry.peak);
      if (!available && loading) break;
      waiting.delete(entry);
      queuedWeight -= entry.peak;
      if (!available) {
        // Running loads release their temporary bytes when they settle.
        entries.delete(entry.key);
        rejected++;
        entry.reject(new CacheCapacityError());
      } else void start(entry);
    }
  }

  function lease(entry) {
    entry.pins++;
    return entry.promise.then(value => {
      let released = false;
      return {value, release() {
        if (released) return;
        released = true;
        entry.pins--;
        pump();
      }};
    });
  }

  function acquire(key,{peak,load,measure = metadataBytes}) {
    const prior = entries.get(key);
    if (prior) {
      hits++;
      touch(prior);
      return lease(prior);
    }
    if (!Number.isSafeInteger(peak) || peak < 1 || peak > maxWeight) {
      rejected++;
      return Promise.reject(new CacheCapacityError());
    }
    if (entries.size >= maxEntries) {
      const oldest = [...entries.values()].find(entry => entry.state === 'ready' && entry.pins === 0);
      if (!oldest) {rejected++;return Promise.reject(new CacheCapacityError());}
      drop(oldest);
    }
    const immediate = waiting.size === 0 && loading < maxInflight && fit(peak);
    if (!immediate && (!loading || waiting.size >= maxQueued || queuedWeight + peak > maxQueuedWeight)) {
      rejected++;
      return Promise.reject(new CacheCapacityError());
    }
    const {promise,resolve,reject} = Promise.withResolvers();
    const entry = {key,peak,load,measure,promise,resolve,reject,state:'waiting',pins:0};
    entries.set(key,entry);
    const result = lease(entry);
    if (immediate) void start(entry);
    else {
      waiting.add(entry);
      queuedWeight += peak;
    }
    return result;
  }

  return {acquire,
    async use(key,options,read) {
      const handle = await acquire(key,options);
      try {return await read(handle.value);} finally {handle.release();}
    },
    peek(key) {
      const entry = entries.get(key);
      if (entry?.state !== 'ready') return;
      return entry.value;
    },
    get stats() {return {entries:entries.size,loading,waiting:waiting.size,reserved,queuedWeight,hits,evictions,rejected};},
  };
}
