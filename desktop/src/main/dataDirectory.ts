import {randomUUID} from 'node:crypto';
import {lstat,mkdir,readdir,readFile,realpath,rename,rm,writeFile} from 'node:fs/promises';
import {setTimeout as delay} from 'node:timers/promises';
import path = require('node:path');
import {contains,exists,inventoryRoot,migrationDigest,preflightSpace} from './storage/migrationTree';
import {STORAGE_CONTRACT_SHA256} from './storage/registry.generated';
import type {MigrationBackend,MigrationLease} from './storage/storageProcess';

export {sha256} from './storage/migrationTree';

const markerName = '.breeze-migration.json';
const targetName = '微风的工具包数据';
const NO_ABORT = new AbortController().signal;
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
type Receipt = {schema:1;contract:string;id:string;source:string;target:string;digest?:string;sourceBytes?:number};
type RetainedCopy = {path:string;bytes:number};

export class DataDirectorySelectionError extends Error {}

async function atomicRename(source:string,target:string,{replace = false,signal = NO_ABORT} = {}) {
  for (let attempt = 0;;attempt++) {
    signal.throwIfAborted();
    if (!replace && await exists(target)) throw new Error('目标目录已存在');
    try {
      await rename(source,target);
      return;
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (process.platform !== 'win32' || attempt >= 4 || !['EPERM','EACCES','EBUSY'].includes(code ?? '')) throw error;
      // Windows indexing or scanning can hold a newly created file briefly.
      await delay(50 * 2 ** attempt,undefined,{signal});
    }
  }
}

async function atomicJson(file:string,value:object,signal:AbortSignal = NO_ABORT) {
  const temp = file + '.' + randomUUID() + '.tmp';
  try {
    await writeFile(temp,JSON.stringify(value),{flag:'wx',flush:true});
    await atomicRename(temp,file,{replace:true,signal});
  } finally {await rm(temp,{force:true});}
}

async function receiptAt(root:string,expected:Receipt):Promise<Receipt|undefined> {
  if (!await exists(root) || !(await lstat(root)).isDirectory()) return;
  const file = path.join(root,markerName);
  if (!await exists(file)) return;
  const stat = await lstat(file);
  if (!stat.isFile() || stat.size > 12000) return;
  const actual = JSON.parse(await readFile(file,'utf8')) as Receipt|null;
  if (!actual || actual.schema !== 1 || actual.id !== expected.id || actual.source !== expected.source ||
      actual.target !== expected.target || actual.contract !== expected.contract) return;
  if (actual.digest !== undefined && (!/^[a-f0-9]{64}$/.test(actual.digest) ||
      typeof actual.sourceBytes !== 'number' || !Number.isSafeInteger(actual.sourceBytes) || actual.sourceBytes < 0)) return;
  return actual;
}

export class DataDirectory {
  current:string;
  pending?:string;
  retained?:RetainedCopy;
  constructor(readonly fallback:string,private readonly stateFile:string,readonly owned:boolean,
    private readonly backend?:MigrationBackend) {this.current = fallback;}

  private async save(current:string,pending?:string,id?:string,retained = this.retained,signal = NO_ABORT) {
    await mkdir(path.dirname(this.stateFile),{recursive:true});
    await atomicJson(this.stateFile,{schema:1,current,pending,migrationId:id,retained},signal);
    this.current = current;
    this.pending = pending;
    this.retained = retained;
  }

  async init(beforeMigration?:() => Promise<void>,signal:AbortSignal = NO_ABORT):Promise<Error|undefined> {
    if (!this.owned || !await exists(this.stateFile)) return;
    const state = JSON.parse(await readFile(this.stateFile,'utf8'));
    if (!state || state.schema !== 1 || typeof state.current !== 'string' || !path.isAbsolute(state.current)) {
      throw new Error('数据目录配置无效');
    }
    this.current = await realpath(state.current);
    if (state.retained && typeof state.retained.path === 'string' && path.isAbsolute(state.retained.path) &&
        Number.isSafeInteger(state.retained.bytes) && state.retained.bytes >= 0) this.retained = state.retained;
    if (state.pending === undefined) return;
    if (typeof state.pending !== 'string' || !path.isAbsolute(state.pending) ||
        (state.migrationId !== undefined && (typeof state.migrationId !== 'string' || !uuid.test(state.migrationId)))) {
      throw new Error('待迁移数据目录配置无效');
    }
    if (!this.backend) throw new Error('数据目录迁移缺少后台锁与校验服务');
    await beforeMigration?.();
    const id = state.migrationId ?? randomUUID();
    if (!state.migrationId) await this.save(this.current,state.pending,id);
    this.pending = state.pending;
    const sourceLease = await this.backend.acquire(this.current,signal);
    try {return await this.runMigration(state.pending,id,sourceLease,signal);}
    finally {await sourceLease.release();}
  }

  private async runMigration(parent:string,id:string,lease:MigrationLease,signal:AbortSignal) {
    const storage = this.backend!;
    const scoped = AbortSignal.any([signal,lease.signal]);
    let published = false;
    let targetLease:MigrationLease|undefined;
    try {
      const target = await this.destination(parent);
      const expected:Receipt = {schema:1,contract:STORAGE_CONTRACT_SHA256,id,source:this.current,target};
      let receipt:Receipt|undefined;
      if (await exists(target)) {
        const marker = path.join(target,markerName);
        if (await exists(marker)) {
          // An interrupted commit and an unreadable receipt cannot safely be
          // distinguished. Keep the pending record for explicit recovery.
          published = true;
          receipt = await receiptAt(target,expected);
          if (!receipt?.digest) throw new Error('迁移回执不匹配或损坏，已保留两份目录和待恢复记录。');
        }
        if (!receipt?.digest) {
          const oldMarker = path.join(target,'.breeze-migration-id');
          if (await exists(oldMarker) && (await lstat(oldMarker)).isFile() &&
              (await lstat(oldMarker)).size === id.length && (await readFile(oldMarker,'utf8')) === id) {
            published = true;
            throw new Error('旧迁移缺少完整数据校验，已保留两份目录，无法自动切换。');
          }
          throw new Error('目标目录已存在');
        }
      } else {
        receipt = await this.publish(expected,scoped);
        published = true;
      }
      // A new directory does not exist to be locked before atomic publication.
      // If another owner won immediately after it appeared, keep the pending
      // transaction and prevent the source from starting as a second writer.
      targetLease = await storage.acquire(target,scoped);
      const commitScope = AbortSignal.any([scoped,targetLease.signal]);
      await inventoryRoot(target);
      if (receipt.digest !== await migrationDigest(target,commitScope) ||
          receipt.digest !== await migrationDigest(this.current,commitScope)) {
        throw new Error('迁移副本或原目录已变化，已保留原数据和待恢复记录。');
      }
      await storage.validate(target,commitScope);
      commitScope.throwIfAborted();
      if (typeof receipt.sourceBytes !== 'number') throw new Error('迁移回执缺少原目录用量。');
      await this.save(target,undefined,undefined,{path:this.current,bytes:receipt.sourceBytes},commitScope);
      return undefined;
    } catch (error) {
      if (published || scoped.aborted) throw error;
      await this.save(this.current);
      return error instanceof Error ? error : new Error('迁移数据目录失败。');
    } finally {await targetLease?.release();}
  }

  private async publish(expected:Receipt,signal:AbortSignal):Promise<Receipt> {
    const {target,source,id} = expected;
    const parent = path.dirname(target);
    const stage = path.join(parent,'.breeze-migration-' + id);
    const owned = async () => path.dirname(stage) === parent && contains(parent,stage) &&
      Boolean(await receiptAt(stage,expected));
    if (await exists(stage)) {
      if (!await owned()) {
        if (!(await lstat(stage)).isDirectory() || (await readdir(stage)).length) {
          throw new Error('存在来源不明的迁移暂存目录，已保留内容。');
        }
      } else await rm(stage,{recursive:true,maxRetries:4,retryDelay:100});
    }
    if (!await exists(stage)) await mkdir(stage);
    await atomicJson(path.join(stage,markerName),expected);
    let published = false;
    try {
      await inventoryRoot(source);
      const sourceBytes = await preflightSpace(source,parent,signal);
      const digest = await migrationDigest(source,signal,stage);
      await this.backend!.validate(stage,signal);
      const receipt = {...expected,digest,sourceBytes};
      await atomicJson(path.join(stage,markerName),receipt);
      signal.throwIfAborted();
      await atomicRename(stage,target,{signal});
      published = true;
      return receipt;
    } finally {
      if (!published && await owned()) await rm(stage,{recursive:true,force:true,maxRetries:4,retryDelay:100});
    }
  }

  private async destination(parent:string) {
    const root = await realpath(parent);
    if (!(await lstat(root)).isDirectory()) throw new DataDirectorySelectionError('请选择有效的目标文件夹。');
    const target = path.join(root,targetName);
    const source = await realpath(this.current);
    if (contains(source,target) || contains(target,source)) {
      throw new DataDirectorySelectionError('请选择当前数据目录以外的目标位置。');
    }
    return target;
  }

  async schedule(parent:string) {
    if (!this.owned) throw new Error('外部后端管理此目录。');
    await mkdir(this.current,{recursive:true});
    const target = await this.destination(parent);
    if (await exists(target)) throw new DataDirectorySelectionError('目标目录已存在');
    await this.save(this.current,path.dirname(target),randomUUID());
    return target;
  }
}
