import {loadResourceCatalog, resourceUrl} from './catalog.mjs';
let portraits = {};
let loading;

export const ENEMY_PORTRAIT_SIZE = 40;

export function loadEnemyPortraits() {
  if (!loading) {
    loading = (async () => {
      const catalog = await loadResourceCatalog();
      portraits = Object.fromEntries(catalog.entries.filter(entry => entry.category === 'enemies')
        .map(entry => [entry.gameId, resourceUrl(entry)]));
    })().catch(error => {
      loading = undefined;
      throw error;
    });
  }
  return loading;
}

export function enemyPortraitKey(enemyId) {
  return typeof enemyId === 'string' && Object.hasOwn(portraits, enemyId) ? enemyId : null;
}

export function enemyPortraitSource(key) {
  return portraits[key];
}
