const MiB = 1024 * 1024;
export const CHECKPOINT_INTERVAL = 8;
const CHECKPOINT_LIMIT = 128 * MiB;
// The simulation visitor materializes one full record and restoration clones
// one. Keep them out of the retained LRU budget even if they do not overlap.
const CHECKPOINT_COPY = 16 * MiB;

export function checkpointBytes(value,seen = new WeakSet()) {
  if (typeof value === 'string') return 32 + value.length * 2;
  if (value === null || typeof value !== 'object') return 16;
  if (seen.has(value)) return 8;
  seen.add(value);
  if (ArrayBuffer.isView(value)) return 64 + value.byteLength;
  if (value instanceof ArrayBuffer) return 32 + value.byteLength;
  let size = 64;
  if (value instanceof Map) {
    for (const [key,data] of value) size += 40 + checkpointBytes(key,seen) + checkpointBytes(data,seen);
  } else if (Array.isArray(value) || value instanceof Set) {
    for (const child of value) size += 16 + checkpointBytes(child,seen);
  } else {
    for (const [key,data] of Object.entries(value)) size += 32 + checkpointBytes(key,seen) + checkpointBytes(data,seen);
  }
  return size;
}

export function createCheckpoints({limit = CHECKPOINT_LIMIT,copy = CHECKPOINT_COPY} = {}) {
  const records = new Map();
  const retainedLimit = limit - 2 * copy;
  let retained = 0;
  function prepare(make,inspect) {
    if (checkpointBytes(inspect()) > copy) return;
    const value = make();
    const weight = checkpointBytes(value);
    if (weight <= copy && weight <= retainedLimit) return {weight,value};
  }
  function adopt(time,entry) {
    if (records.has(time)) return true;
    if (!entry) return false;
    while (retained + entry.weight > retainedLimit) {
      const oldest = [...records.keys()].find(second => second !== 0);
      if (oldest === undefined) return false;
      retained -= records.get(oldest).weight;
      records.delete(oldest);
    }
    records.set(time,entry);
    retained += entry.weight;
    return true;
  }
  return {
    get(time) {
      const saved = records.get(time);
      if (!saved) return;
      records.delete(time);
      records.set(time,saved);
      return saved.value;
    },
    prepare,adopt,
    capture(time,make,inspect) {return records.has(time) || adopt(time,prepare(make,inspect));},
    clear() {records.clear();retained = 0;},
    get stats() {return {entries:records.size,retained};},
  };
}
