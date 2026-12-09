import {spawn} from 'node:child_process';
import {createInterface} from 'node:readline';
import {backendCommand,type BackendLocation} from './backendCommand';

export interface MigrationLease {
  signal:AbortSignal;
  release():Promise<void>;
}

export interface MigrationBackend {
  acquire(root:string,signal:AbortSignal):Promise<MigrationLease>;
  validate(root:string,signal:AbortSignal):Promise<void>;
}

export function createMigrationBackend(location:BackendLocation): MigrationBackend {
  const launch = backendCommand(location);

  function start(flag:string,root:string,signal:AbortSignal) {
    signal.throwIfAborted();
    const child = spawn(launch.command,[...launch.prefix,flag,root],{
      cwd:launch.cwd,env:{...launch.env,PYTHONIOENCODING:'utf-8'},
      stdio:['pipe','pipe','pipe'],windowsHide:true,
    });
    const lines = createInterface({input:child.stdout});
    let detail = '';
    let spawnError:Error|undefined;
    child.stdin.on('error',() => {});
    child.on('error',error => {spawnError = error;});
    child.stderr.setEncoding('utf8').on('data',chunk => {
      if (detail.length < 2048) detail += String(chunk).slice(0,2048 - detail.length);
    });
    const exited = new Promise<number|null>(resolve => child.once('close',resolve));
    const abort = () => {child.stdin.end();child.kill();};
    signal.addEventListener('abort',abort,{once:true});
    void exited.then(() => {lines.close();signal.removeEventListener('abort',abort);});

    async function verify(marker:string,operation:string) {
      const received = new Promise<boolean>(resolve => {
        lines.on('line',line => {if (line === marker) resolve(true);});
      });
      if (!await Promise.race([received,exited.then(() => false)])) {
        signal.throwIfAborted();
        throw new Error(`${operation}失败${detail.trim() ? '，' + detail.trim() : ''}`,{cause:spawnError});
      }
    }
    return {child,exited,verify};
  }

  return {
    async acquire(root,signal) {
      const handshake = new AbortController();
      const deadline = setTimeout(() => handshake.abort(new Error('等待数据目录锁超时')),30000);
      let proc;
      try {
        proc = start('--storage-lock',root,AbortSignal.any([signal,handshake.signal]));
        await proc.verify('BREEZE_STORAGE_LOCKED','锁定数据目录');
      } finally {clearTimeout(deadline);}
      const ownership = new AbortController();
      let released = false;
      void proc.exited.then(() => {
        if (!released) ownership.abort(new Error('数据目录锁在迁移过程中丢失'));
      });
      return {signal:ownership.signal,async release() {
        if (!released) {released = true;proc.child.stdin.end();}
        await proc.exited;
      }};
    },
    async validate(root,signal) {
      const proc = start('--storage-validate',root,signal);
      proc.child.stdin.end();
      await proc.verify('BREEZE_STORAGE_VALIDATED','验证迁移数据');
      if (await proc.exited !== 0) throw new Error('验证迁移数据进程异常退出');
    },
  };
}
