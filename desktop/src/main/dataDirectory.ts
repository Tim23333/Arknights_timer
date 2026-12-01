import { createReadStream } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import { copyFile, lstat, mkdir, mkdtemp, readdir, readFile, realpath, rename, rm, writeFile } from 'node:fs/promises';
import { constants } from 'node:fs';
import path = require('node:path');

export async function sha256(file: string): Promise<string> {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest('hex');
}

function contains(parent: string, child: string) {
  const part = path.relative(parent, child);
  return !part || (!path.isAbsolute(part) && part !== '..' && !part.startsWith('..' + path.sep));
}
async function exists(file: string) {
  try { await lstat(file); return true; }
  catch (e) { if ((e as NodeJS.ErrnoException).code === 'ENOENT') return false; throw e; }
}
async function verifiedCopy(source: string, target: string) {
  const stat = await lstat(source);
  if (stat.isSymbolicLink()) throw new Error('数据目录含有链接，无法迁移：' + source);
  if (stat.isDirectory()) {
    await mkdir(target);
    for (const name of await readdir(source)) await verifiedCopy(path.join(source, name), path.join(target, name));
  } else if (stat.isFile()) {
    await copyFile(source, target, constants.COPYFILE_EXCL);
    if (await sha256(source) !== await sha256(target)) throw new Error('复制校验失败：' + source);
  } else throw new Error('遇到不支持的文件类型：' + source);
}

export class DataDirectory {
  current: string;
  pending?: string;
  constructor(readonly fallback: string, private readonly stateFile: string, readonly owned: boolean) {
    this.current = fallback;
  }
  private async save(current: string, pending?: string, migrationId?: string) {
    await mkdir(path.dirname(this.stateFile), {recursive: true});
    const temp = this.stateFile + '.' + randomUUID() + '.tmp';
    try {
      await writeFile(temp, JSON.stringify({schema: 1, current, pending, migrationId}), {flag:'wx', flush:true});
      await rename(temp, this.stateFile);
    } finally { await rm(temp, {force:true}); }
    this.current = current;
    this.pending = pending;
  }
  async init(beforeMigration?: () => Promise<void>): Promise<Error | undefined> {
    if (!this.owned || !await exists(this.stateFile)) return;
    const state = JSON.parse(await readFile(this.stateFile, 'utf8'));
    if (state.schema !== 1 || typeof state.current !== 'string' || !path.isAbsolute(state.current)) throw new Error('数据目录配置无效');
    this.current = await realpath(state.current);
    if (!state.pending) return;
    if (typeof state.pending !== 'string' || !path.isAbsolute(state.pending) ||
        (state.migrationId !== undefined && (typeof state.migrationId !== 'string' ||
         !/^[0-9a-f-]{36}$/.test(state.migrationId)))) throw new Error('待迁移数据目录配置无效');
    await beforeMigration?.();
    const id = state.migrationId ?? randomUUID();
    if (!state.migrationId) await this.save(this.current, state.pending, id);
    let published = false;
    try {
      const target = await this.destination(state.pending);
      if (await exists(target)) {
        // A crash can occur between publishing the verified directory and
        // switching the profile pointer. Only resume this exact transaction.
        const marker = path.join(target, '.breeze-migration-id');
        const markerStat = (await lstat(target)).isDirectory() && await exists(marker) ? await lstat(marker) : null;
        if (!markerStat?.isFile() || markerStat.size !== id.length || (await readFile(marker, 'utf8')) !== id) {
          throw new Error('目标目录已存在');
        }
      } else {
        await this.copyRuntimeData(target, id);
      }
      published = true;
      await this.save(target);
    } catch (e) {
      // After publication the destination is complete. Keep the pending
      // transaction and stop startup, so the old source cannot diverge.
      if (published) throw e;
      await this.save(this.current);
      return e instanceof Error ? e : new Error('迁移数据目录时出现未知错误。');
    }
  }
  private async copyRuntimeData(target: string, id: string) {
    let stage = await mkdtemp(path.join(path.dirname(target), '.breeze-migration-'));
    try {
      // Development data/ also holds game assets. Copy only runtime-owned trees.
      for (const name of ['art','backgrounds','cache','config','garrison','logs','pet','plugins']) {
        const source = path.join(this.current, name);
        if (await exists(source)) await verifiedCopy(source, path.join(stage, name));
      }
      await writeFile(path.join(stage, '.breeze-migration-id'), id, {flag:'wx', flush:true});
      if (await exists(target)) throw new Error('目标目录已存在');
      await rename(stage, target);
      stage = '';
    } finally {
      if (stage && path.dirname(stage) === path.dirname(target) && path.basename(stage).startsWith('.breeze-migration-')) {
        await rm(stage, {recursive:true, force:true});
      }
    }
  }
  private async destination(parent: string) {
    const root = await realpath(parent);
    if (!(await lstat(root)).isDirectory()) throw new Error('请选择有效的目标文件夹。');
    const target = path.join(root, '微风的工具包数据');
    const source = await realpath(this.current);
    if (contains(source, target) || contains(target, source)) {
      throw new Error('请选择数据目录以外的位置，目标子目录须尚未存在。');
    }
    return target;
  }
  async schedule(parent: string) {
    if (!this.owned) throw new Error('外部后端管理此目录。');
    await mkdir(this.current, {recursive: true});
    const target = await this.destination(parent);
    if (await exists(target)) throw new Error('目标目录已存在');
    await this.save(this.current, path.dirname(target), randomUUID());
    return target;
  }
}
