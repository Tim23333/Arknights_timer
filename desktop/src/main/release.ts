import {readFile, stat} from 'node:fs/promises';
import path = require('node:path');
import {sha256} from './dataDirectory';

export async function verifyRelease(zip: string) {
  const manifestPath = zip + '.release.json';
  const manifestStat = await stat(manifestPath).catch((cause: NodeJS.ErrnoException) => {
    if (cause.code !== 'ENOENT') throw cause;
    throw new Error('同目录缺少发行清单 ' + path.basename(manifestPath), {cause});
  });
  if (manifestStat.size > 128 * 1024) throw new Error('发行清单过大。');
  const contents = await readFile(manifestPath, 'utf8');
  let manifest;
  try { manifest = JSON.parse(contents); }
  catch (cause) { throw new Error('发行清单不是有效的 JSON 文件。', {cause}); }
  if (!manifest || typeof manifest !== 'object' || typeof manifest.version !== 'string' || typeof manifest.sha256 !== 'string' ||
    manifest.schema !== 1 || manifest.product !== '微风的工具包' || manifest.file !== path.basename(zip)
    || !/^\d+\.\d+\.\d+(?:_dev)?$/.test(manifest.version) || (await stat(zip)).size !== manifest.bytes
    || !/^[a-f0-9]{64}$/.test(manifest.sha256) || (await sha256(zip)) !== manifest.sha256) throw new Error('发行清单或 ZIP 校验失败。');
  return {version:manifest.version, sha256:manifest.sha256};
}
