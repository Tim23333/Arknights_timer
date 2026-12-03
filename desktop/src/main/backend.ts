import { spawn, type ChildProcess } from 'node:child_process';
import { mkdtemp, readFile, rm, rmdir } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import path = require('node:path');
import { setTimeout as delay } from 'node:timers/promises';
import {createLatestMiniWriter,createMiniEventParser,type NativeMiniInput} from './miniTransport';
export type {NativeMiniInput} from './miniTransport';

export function loopbackOrigin(raw: string): string {
  if (!/^http:\/\/127\.0\.0\.1:[1-9][0-9]{0,4}\/?$/.test(raw) || !URL.canParse(raw)) {
    throw new Error('服务地址必须是 http://127.0.0.1 加明确的本机端口。');
  }
  return new URL(raw).origin;
}

async function verifyService(origin: string, signal: AbortSignal): Promise<void> {
  const response = await fetch(origin + '/api/health', {
    signal: AbortSignal.any([signal, AbortSignal.timeout(5000)]),
    redirect: 'error',
  });
  if (!response.ok) throw new Error('本地服务没有返回健康状态。');
  const health = await response.json() as Record<string, unknown> | null;
  if (!health || !['ok', 'degraded'].includes(String(health.status)) ||
      health.logFormat !== 'jsonl' || !health.subsystems || typeof health.sessionId !== 'string') {
    throw new Error('指定端口没有提供微风的工具包服务。');
  }
}

export interface BackendOptions {
  appPath: string;
  packaged: boolean;
  resources: string;
  executable: string;
  dataPath?: string;
}

export interface Connection {
  origin: string;
  ownsProcess: boolean;
  closed?: Promise<{code: number | null; signal: NodeJS.Signals | null}>;
  stop(): Promise<void>;
  configureMini?(configuration:Record<string, unknown>): void;
  onMiniInput?(listener:(event:NativeMiniInput) => void): () => void;
}

export async function ensureFreePort(port = process.env.BREEZE_PORT ?? '8774') {
  // Avoid starting game workers when an existing program already owns this port.
  // The child's private handshake still matters if another process wins the race afterwards.
  await new Promise<void>((resolve, reject) => {
    const probe = createServer();
    probe.once('error', cause => reject(new Error('本机端口 ' + port + ' 无法使用。请先关闭占用该端口的程序或选择其他端口。', {cause})));
    probe.listen(Number(port), '127.0.0.1', () => probe.close(() => resolve()));
  });
}

export async function connectBackend(opts: BackendOptions, signal: AbortSignal,
  report: (action: 'cleanup' | 'shutdown' | 'mini', error: unknown) => Promise<unknown>): Promise<Connection> {
  const attached = process.env.BREEZE_BACKEND_URL;
  if (attached && !opts.packaged) {
    const origin = loopbackOrigin(attached);
    await verifyService(origin, signal);
    return { origin, ownsProcess: false, async stop() {} };
  }

  const port = process.env.BREEZE_PORT ?? '8774';
  const origin = loopbackOrigin('http://127.0.0.1:' + port);
  await ensureFreePort(port);
  const workdir = opts.packaged ? path.join(opts.resources, 'backend') : path.dirname(opts.appPath);
  const command = opts.packaged ? path.join(workdir, 'breeze-backend.exe') : process.env.BREEZE_PYTHON || 'python';
  const args = [...(opts.packaged ? [] : [path.join('backend', 'run.py')]),
    '--webui', '--webui-port', port, '--desktop-host'];
  const directory = await mkdtemp(path.join(tmpdir(), 'breeze-start-'));
  const ready = path.join(directory, 'ready.json');
  let child: ChildProcess | undefined;
  let completed = false;
  let error: Error | undefined;
  let closed: NonNullable<Connection['closed']> | undefined;
  const miniListeners = new Set<(event:NativeMiniInput) => void>();
  let miniWriter:ReturnType<typeof createLatestMiniWriter>|undefined;
  const eventParser=createMiniEventParser(value=>{
    for(const listener of miniListeners){try{listener(value);}catch(reason){void report('mini',reason);}}
  },reason=>{void report('mini',reason);});
  const stop = async () => {
    if (!child || completed) return;
    miniWriter?.close();
    child.stdin?.end('quit\n');
    // Only this launched process is eligible for forced cleanup.
    const deadline = new AbortController();
    try {
      const timedOut = await Promise.race([
        closed!.then(() => false),
        delay(12000, true, {signal:deadline.signal}),
      ]);
      if (!timedOut || completed) return;
      if (!child.kill()) throw new Error('本地服务未能在关闭时限内退出。');
      await report('shutdown', new Error('本地服务关闭超时，已请求终止。'));
      await closed;
    } finally { deadline.abort(); }
  };

  try {
    signal.throwIfAborted();
    child = spawn(command, args, {
      cwd: workdir,
      env: {...process.env, BREEZE_DESKTOP_READY_FILE: ready,
        BREEZE_DESKTOP_PARENT_PID:String(process.pid),
        BREEZE_UI_ROOT: opts.packaged ? path.join(opts.resources, 'ui') : path.join(workdir, 'desktop/dist/renderer'),
        BREEZE_ART_ROOT: opts.packaged ? path.join(opts.resources, 'art') : path.join(workdir, 'resources'),
        BREEZE_PLUGIN_ROOT: opts.packaged ? path.join(opts.resources, 'plugins') : path.join(workdir, 'plugins'),
        ...(opts.dataPath ? {BREEZE_DATA_ROOT:opts.dataPath} : {}),
        ...(opts.packaged ? { BREEZE_PORTABLE_ROOT: process.env.BREEZE_PORTABLE_ROOT || path.dirname(opts.executable) } : {})},
      stdio: ['pipe', 'pipe', 'ignore'],
      windowsHide: true,
    });
    child.stdin?.on('error', (reason: NodeJS.ErrnoException) => {
      // The peer closing its stdin first is an expected shutdown race.
      if (reason.code !== 'EPIPE' && reason.code !== 'ERR_STREAM_DESTROYED') void report('shutdown', reason);
    });
    if(child.stdin)miniWriter=createLatestMiniWriter(child.stdin,reason=>{void report('mini',reason);});
    child.on('error', reason => { error = reason; });
    child.stdout?.setEncoding('utf8');
    child.stdout?.on('data', (chunk:string) => eventParser.push(chunk));
    closed = new Promise(resolve => child!.once('close', (code, signal) => {
      completed = true;
      miniWriter?.close();eventParser.close();
      miniListeners.clear();
      resolve({code, signal});
    }));
    const deadline = Date.now() + 60000;
    while (Date.now() < deadline) {
      signal.throwIfAborted();
      if (error) throw error;
      if (completed) throw new Error('后端启动失败。请检查本机端口 ' + port + ' 是否已占用，以及后端日志。');
      let json: string | undefined;
      try { json = await readFile(ready, 'utf8'); }
      catch (e) { if ((e as NodeJS.ErrnoException).code !== 'ENOENT') throw e; }
      if (json !== undefined) {
        const record = JSON.parse(json) as {url: string; pid: number};
        if (!record || typeof record.url !== 'string' || record.pid !== child.pid || loopbackOrigin(record.url) !== origin) {
          throw new Error('后端启动标识与本窗口不匹配。');
        }
        await verifyService(origin, signal);
        return {origin, ownsProcess: true, closed, stop,
          configureMini(configuration) {
            if(!completed)miniWriter?.send(configuration);
          },
          onMiniInput(listener) { miniListeners.add(listener); return () => miniListeners.delete(listener); },
        };
      }
      await delay(100, undefined, {signal});
    }
    throw new Error('等待后端启动超时，请检查程序目录的 data/logs。');
  } catch (e) {
    await stop();
    throw e;
  } finally {
    try {
      await rm(ready, {force: true});
      await rm(path.join(directory, 'ready.tmp'), {force:true});
      await rmdir(directory);
    } catch (reason) { await report('cleanup', reason); }
  }
}
