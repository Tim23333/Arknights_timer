import {loadResourceCatalog, resourceUrl} from '../../shared/resources/catalog.mjs';
import {requestJson} from '../../shared/api/diagnostics.mjs';
import {installGarrisonCatalog} from './squadIdentity.mjs';

export async function loadImagePack() {
  const [resources, catalog] = await Promise.all([
    loadResourceCatalog(), requestJson('/api/resources/shop-catalog', {}, '商店映射不可用'),
  ]);
  if (!catalog || typeof catalog.activity !== 'string' || !catalog.activity
      || !catalog.modes || typeof catalog.modes !== 'object' || Array.isArray(catalog.modes)
      || !catalog.items || typeof catalog.items !== 'object' || Array.isArray(catalog.items)
      || typeof catalog.key !== 'string' || !catalog.key || !catalog.operators || !catalog.operations
      || Object.values(catalog.modes).some(type => typeof type !== 'string'
        || !catalog.items[type] || typeof catalog.items[type] !== 'object' || Array.isArray(catalog.items[type])
        || !catalog.operations[type]?.templates || !catalog.operations[type]?.recipes)) {
    throw new Error('商店映射格式无效');
  }
  const images = new Map(), portraits = new Map();
  for (const entry of resources.entries) {
    if (!entry.gameId) continue;
    if (entry.category === 'items' || entry.category === 'effects' || entry.id.startsWith('operators/shop/')) {
      images.set(entry.gameId, resourceUrl(entry));
    } else if (entry.category === 'operators') {
      portraits.set(entry.gameId, resourceUrl(entry));
    }
  }
  installGarrisonCatalog(catalog);
  return {
    catalogKey: catalog.key,
    image: key => images.get(key) || portraits.get(key) || '',
    definition(stageId, modeId, chessId) {
      if (!catalog || typeof stageId !== 'string' || !stageId.startsWith(catalog.activity + '_')) return null;
      const type = Object.hasOwn(catalog.modes, modeId) ? catalog.modes[modeId] : null;
      const items = type && catalog.items[type];
      return items && Object.hasOwn(items, chessId) ? items[chessId] : null;
    },
  };
}
