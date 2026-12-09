import {createReadStream,createWriteStream} from 'node:fs';
import {createHash} from 'node:crypto';
import {lstat,mkdir,open,readdir,statfs} from 'node:fs/promises';
import {Transform} from 'node:stream';
import {pipeline} from 'node:stream/promises';
import path = require('node:path');
import {INTERNAL_NAMES,READ_ONLY_SOURCE_NAMES,STORAGE_STORES} from './registry.generated';

const ROOT_NAMES = new Set<string>([...STORAGE_STORES.map(store => store.relativePath),...READ_ONLY_SOURCE_NAMES,...INTERNAL_NAMES]);
const ROOTS = STORAGE_STORES.filter(store => store.migrate).map(store => store.relativePath).sort();
const SPACE_RESERVE = 1n << 30n;

export async function sha256(file:string,signal?:AbortSignal):Promise<string> {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(file,{signal})) hash.update(chunk);
  return hash.digest('hex');
}

export async function exists(file:string):Promise<boolean> {
  try {await lstat(file);return true;}
  catch (error) {if ((error as NodeJS.ErrnoException).code === 'ENOENT') return false;throw error;}
}

export function contains(parent:string,child:string) {
  const relative = path.relative(parent,child);
  return !relative || (!path.isAbsolute(relative) && relative !== '..' && !relative.startsWith('..' + path.sep));
}

export async function inventoryRoot(root:string) {
  const names = await readdir(root);
  const unknown = names.find(name => !ROOT_NAMES.has(name));
  if (unknown) throw new Error(`有未登记的数据目录项需要确认归属：${unknown}`);
}

type Entry = {file:string;portable:string;directory:boolean;size:bigint};
async function* walk(root:string,relative:string,signal:AbortSignal):AsyncGenerator<Entry> {
  signal.throwIfAborted();
  const file = path.join(root,relative);
  const stat = await lstat(file,{bigint:true});
  const portable = relative.split(path.sep).join('/');
  if (stat.isSymbolicLink() || !(stat.isDirectory() || stat.isFile())) throw Error(`迁移目录包含不支持的文件或链接：${portable}`);
  yield {file,portable,directory:stat.isDirectory(),size:stat.size};
  if (!stat.isDirectory()) return;
  for (const child of (await readdir(file)).sort()) yield* walk(root,path.join(relative,child),signal);
}

async function* entries(root:string,signal:AbortSignal):AsyncGenerator<Entry> {
  for (const name of ROOTS) {
    signal.throwIfAborted();
    const source = path.join(root,name);
    if (!await exists(source)) continue;
    if (!(await lstat(source)).isDirectory()) throw new Error(`已登记的存储必须是普通目录：${name}`);
    yield* walk(root,name,signal);
  }
}

export async function preflightSpace(source:string,parent:string,signal:AbortSignal) {
  const disk = await statfs(parent,{bigint:true});
  const available = disk.bavail * disk.bsize;
  if (disk.bsize <= 0n || available < SPACE_RESERVE) throw new Error('迁移目标卷空间不足，无法保留完整副本和安全余量。');
  let needed = SPACE_RESERVE;
  let contentBytes = 0n;
  for await (const entry of entries(source,signal)) {
    needed += entry.directory ? disk.bsize : (entry.size + disk.bsize - 1n) / disk.bsize * disk.bsize;
    if (!entry.directory) contentBytes += entry.size;
    if (needed > available) throw new Error('迁移目标卷空间不足，无法保留完整副本和安全余量。');
  }
  return Number(contentBytes);
}

async function copyHash(source:string,target:string,signal:AbortSignal) {
  const hash = createHash('sha256');
  const hashCopy = new Transform({transform(chunk,_encoding,done) {
    hash.update(chunk);
    done(null,chunk);
  }});
  await pipeline(createReadStream(source),hashCopy,createWriteStream(target,{flags:'wx'}),{signal});
  const handle = await open(target,'r+');
  try {await handle.sync();} finally {await handle.close();}
  return hash.digest('hex');
}

export async function migrationDigest(root:string,signal:AbortSignal,copyTo?:string) {
  const hash = createHash('sha256');
  for await (const entry of entries(root,signal)) {
    const target = copyTo && path.join(copyTo,entry.portable);
    let content = '';
    if (entry.directory) {
      if (target) await mkdir(target);
    } else if (target) {
      content = await copyHash(entry.file,target,signal);
      if (await sha256(target,signal) !== content) throw new Error(`复制校验失败：${entry.portable}`);
    } else content = await sha256(entry.file,signal);
    hash.update(JSON.stringify([entry.portable,entry.directory ? 'd' : 'f',content]) + '\n');
  }
  signal.throwIfAborted();
  return hash.digest('hex');
}
