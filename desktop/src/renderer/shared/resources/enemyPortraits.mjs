import {resourceUrl,withResourceCatalog} from './catalog.mjs';
import {metadataKey,MiB,resourceMetadata} from './metadataCache.mjs';

export const ENEMY_PORTRAIT_SIZE = 40;

export async function loadEnemyPortraits(snapshotId = null) {
  const key = metadataKey('enemy-portraits',snapshotId);
  const retained = resourceMetadata.peek(key);
  if (retained) return resourceMetadata.acquire(key,{peak:1,load:() => retained});
  // Request the parent first. A derived index never waits for its parent while
  // holding a loading slot in the same shared budget.
  return withResourceCatalog(snapshotId,catalog => resourceMetadata.acquire(key,{peak:6 * MiB,load() {
    return new Map(catalog.entries.filter(entry => entry.category === 'enemies')
      .map(entry => [entry.gameId,{path:entry.path}]));
  }}));
}

export function enemyPortraitKey(enemyId, snapshotId = null) {
  return typeof enemyId === 'string' && resourceMetadata.peek(metadataKey('enemy-portraits',snapshotId))?.has(enemyId)
    ? enemyId : null;
}

export function enemyPortraitSource(key, snapshotId = null) {
  const entry = resourceMetadata.peek(metadataKey('enemy-portraits',snapshotId))?.get(key);
  return entry ? resourceUrl(entry,snapshotId) : undefined;
}
