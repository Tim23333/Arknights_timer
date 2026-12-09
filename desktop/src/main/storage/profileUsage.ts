import {lstat,opendir} from 'node:fs/promises';
import path = require('node:path');

const cacheDirectories = new Set(['Cache','Code Cache','GPUCache','DawnGraphiteCache',
  'DawnWebGPUCache','GrShaderCache','ShaderCache']);

async function directoryBytes(root:string):Promise<number> {
  try {
    const info = await lstat(root);
    if (!info.isDirectory() || info.isSymbolicLink()) return 0;
    let bytes = 0;
    for await (const entry of await opendir(root)) {
      const file = path.join(root,entry.name);
      if (entry.isDirectory()) bytes += await directoryBytes(file);
      else if (entry.isFile()) {
        try {bytes += (await lstat(file)).size;}
        catch (error) {if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;}
      }
    }
    return bytes;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return 0;
    throw error;
  }
}

export async function profileUsage(profile:string) {
  let cacheBytes = 0, profileBytes = 0;
  for await (const entry of await opendir(profile)) {
    const file = path.join(profile,entry.name);
    if (entry.isDirectory()) {
      const bytes = await directoryBytes(file);
      if (cacheDirectories.has(entry.name)) cacheBytes += bytes;
      else profileBytes += bytes;
    } else if (entry.isFile()) {
      try {profileBytes += (await lstat(file)).size;}
      catch (error) {if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;}
    }
  }
  return {path:profile,cacheBytes,profileBytes};
}
