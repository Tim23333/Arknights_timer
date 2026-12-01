import {requestJson} from '../api/diagnostics.mjs';

let pending;
const plugins = new Map();

export function resourceUrl(entry) {
  if (!entry || typeof entry.path !== 'string' || !entry.path || entry.path.startsWith('/')
      || entry.path.split('/').some(part => part === '..' || part.includes('\\'))) {
    throw new Error('图片资源路径无效');
  }
  return '/resources/' + entry.path.split('/').map(encodeURIComponent).join('/');
}

export function loadResourceCatalog() {
  if (!pending) {
    pending = requestJson('/resources/catalog.json', {}, '内置图片资源清单不可用').then(catalog => {
      if (catalog?.version !== 1 || !Array.isArray(catalog.entries)) throw new Error('图片资源清单格式无效');
      const ids = new Set();
      for (const entry of catalog.entries) {
        if (typeof entry.id !== 'string' || ids.has(entry.id)) throw new Error('图片资源标识无效');
        ids.add(entry.id);
        resourceUrl(entry);
      }
      return catalog;
    }).catch(error => { pending = undefined; throw error; });
  }
  return pending;
}

export function registerPluginResources(catalog) {
  const namespace = catalog?.namespace;
  if (typeof namespace !== 'string' || !Array.isArray(catalog.entries)) throw new Error('插件资源清单无效');
  if (plugins.has(namespace)) throw new Error('插件资源命名空间已注册');
  plugins.set(namespace, catalog);
  return () => { if (plugins.get(namespace) === catalog) plugins.delete(namespace); };
}
