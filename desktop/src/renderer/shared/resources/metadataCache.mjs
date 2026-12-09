import {createWeightedCache} from '../data/weightedCache.mjs';

export const MiB = 1024 * 1024;
// JSON responses reserve the stream buffer, UTF-16 text, parsed data, and
// transient object/index work. Retained object size is measured before publish.
export const jsonPeak = encodedLimit => encodedLimit * 12;
export const resourceMetadata = createWeightedCache({maxWeight:64 * MiB,maxEntries:24,
  maxInflight:2,maxQueued:6,maxQueuedWeight:96 * MiB});

// Explicit snapshot IDs are SHA-256 hashes of immutable manifests. The current
// alias is stable for this renderer's lifetime because activation takes effect on restart.
export const metadataKey = (kind,snapshotId) => `${kind}:${snapshotId || 'current'}`;
