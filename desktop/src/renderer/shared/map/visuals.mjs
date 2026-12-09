import {requestJson} from '../api/diagnostics.mjs';
import {resourceUrl} from '../resources/catalog.mjs';
import {jsonPeak,metadataKey,MiB,resourceMetadata} from '../resources/metadataCache.mjs';

const deviceIdPattern = /^(trap|token)_[A-Za-z0-9_]+$/;
const visualLimit = MiB;

export function acquireMapVisuals(snapshotId) {
  const query = snapshotId ? '?snapshot=' + encodeURIComponent(snapshotId) : '';
  return resourceMetadata.acquire(metadataKey('map-visuals',snapshotId),{peak:jsonPeak(visualLimit),load() {
    return requestJson('/api/resources/map-visuals' + query,{bodyLimit:visualLimit},'地图图集不可用');
  }});
}

export async function mapVisuals(snapshotId) {
  const handle = await acquireMapVisuals(snapshotId);
  try {return handle.value;} finally {handle.release();}
}

export function deviceId(item) {
  return item.kind === 'ally' && deviceIdPattern.test(item.characterId ?? '') ? item.characterId : null;
}

export function paintAtlas(node, art, icon) {
  const {path,width,height} = art.visuals.atlases[icon.atlas];
  const [x,y,w,h] = icon.rect;
  node.style.backgroundImage = `url("${resourceUrl({path:path.slice('resources/'.length)},art.snapshotId)}")`;
  node.style.backgroundSize = `${100 * width / w}% ${100 * height / h}%`;
  node.style.backgroundPosition = `${width === w ? 0 : 100 * x / (width - w)}% ${height === h ? 0 : 100 * y / (height - h)}%`;
  node.style.aspectRatio = `${w} / ${h}`;
  node.setAttribute('aria-hidden','true');
}
