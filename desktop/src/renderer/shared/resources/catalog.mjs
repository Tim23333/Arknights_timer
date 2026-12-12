import {reportDiagnostic, requestJson} from '../api/diagnostics.mjs';
import {jsonPeak,metadataKey,MiB,resourceMetadata} from './metadataCache.mjs';

const plugins = new Map();
const catalogLimit = 4 * MiB;

export function removeUnavailableImage(event) {
  void reportDiagnostic('ui.asset_unavailable');
  event.currentTarget.remove();
}

export function resourceUrl(entry, snapshotId = null) {
  if (!entry || typeof entry.path !== 'string' || !entry.path || entry.path.startsWith('/')
      || entry.path.split('/').some(part => part === '..' || part.includes('\\'))) {
    throw new Error('图片资源路径无效');
  }
  const path = entry.path.split('/').map(encodeURIComponent).join('/');
  return snapshotId ? `/api/resources/asset/${encodeURIComponent(snapshotId)}/${path}` : '/resources/' + path;
}

function catalogLoad(snapshotId) {
  const query = snapshotId ? '?snapshot=' + encodeURIComponent(snapshotId) : '';
  return {peak:jsonPeak(catalogLimit), async load() {
    try {
      const catalog = await requestJson('/resources/catalog.json' + query,{bodyLimit:catalogLimit},'图片资源清单不可用');
      if (catalog?.version !== 1 || !Array.isArray(catalog.entries)) throw new Error('图片资源清单格式无效');
      const ids = new Set();
      for (const entry of catalog.entries) {
        if (typeof entry.id !== 'string' || ids.has(entry.id)) throw new Error('图片资源标识无效');
        ids.add(entry.id);
        resourceUrl(entry);
      }
      return catalog;
    } catch (error) {
      void reportDiagnostic('ui.asset_unavailable',error);
      throw error;
    }
  }};
}

export function withResourceCatalog(snapshotId,read) {
  return resourceMetadata.use(metadataKey('catalog',snapshotId),catalogLoad(snapshotId),read);
}

export function acquireResourceCatalog(snapshotId) {
  return resourceMetadata.acquire(metadataKey('catalog',snapshotId),catalogLoad(snapshotId));
}

export function loadResourceCatalog(snapshotId = null) {
  return withResourceCatalog(snapshotId,catalog => catalog);
}

export function registerPluginResources(catalog) {
  const namespace = catalog?.namespace;
  if (typeof namespace !== 'string' || !Array.isArray(catalog.entries)) throw new Error('插件资源清单无效');
  if (plugins.has(namespace)) throw new Error('插件资源命名空间已注册');
  plugins.set(namespace, catalog);
  return () => { if (plugins.get(namespace) === catalog) plugins.delete(namespace); };
}
