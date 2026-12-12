// Back the upstream dictionary imports with the application's indexed resource pack.
import {requestJson} from '../../../../../shared/api/diagnostics.mjs';
export const enemyDatabase = Object.create(null);
export const enemySkills = Object.create(null);
export const trapLookup = Object.create(null);
export const trapSkills = Object.create(null);
export const termDesc = Object.create(null);

const dictionaries = {enemyDatabase, enemySkills, trapLookup, trapSkills, termDesc};
let request, loadedSnapshot;

export function hydrateTomimiTables(snapshotId = null) {
  if (request && snapshotId !== loadedSnapshot) {
    // The original runtime shares these dictionaries for the renderer lifetime.
    return Promise.reject(new Error('播放查询表与关卡资源版本不一致'));
  }
  loadedSnapshot = snapshotId;
  const query = snapshotId ? `?snapshot=${encodeURIComponent(snapshotId)}` : '';
  request ??= requestJson('/api/stage-simulator/tables' + query,{},'Tomimi 播放查询表不可用').then(value => {
    for (const key of Object.keys(dictionaries)) {
      if (!value[key] || typeof value[key] !== 'object' || Array.isArray(value[key])) {
        throw Error('Tomimi 播放查询表格式无效');
      }
    }
    for (const [key, table] of Object.entries(dictionaries)) Object.assign(table, value[key]);
  }).catch(error => { request = null; throw error; });
  return request;
}
