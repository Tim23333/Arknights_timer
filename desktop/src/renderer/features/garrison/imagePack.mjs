import {loadResourceCatalog, resourceUrl} from '../../shared/resources/catalog.mjs';
import {requestJson} from '../../shared/api/diagnostics.mjs';

export async function loadImagePack() {
  const [resources, catalog] = await Promise.all([
    loadResourceCatalog(), requestJson('/api/resources/shop-catalog', {}, '商店映射不可用'),
  ]);
  if (!catalog || typeof catalog.activity !== 'string' || !catalog.activity
      || !catalog.modes || typeof catalog.modes !== 'object' || Array.isArray(catalog.modes)
      || !catalog.items || typeof catalog.items !== 'object' || Array.isArray(catalog.items)
      || Object.values(catalog.modes).some(type => typeof type !== 'string'
        || !catalog.items[type] || typeof catalog.items[type] !== 'object' || Array.isArray(catalog.items[type]))) {
    throw new Error('商店映射格式无效');
  }
  const images = new Map(resources.entries.filter(entry => entry.gameId &&
    (entry.category === 'items' || entry.category === 'effects' || entry.id.startsWith('operators/shop/')))
    .map(entry => [entry.gameId, resourceUrl(entry)]));
  return {
    image: key => images.get(key) || '',
    definition(stageId, modeId, chessId) {
      if (!catalog || typeof stageId !== 'string' || !stageId.startsWith(catalog.activity + '_')) return null;
      const type = Object.hasOwn(catalog.modes, modeId) ? catalog.modes[modeId] : null;
      const items = type && catalog.items[type];
      return items && Object.hasOwn(items, chessId) ? items[chessId] : null;
    },
  };
}
