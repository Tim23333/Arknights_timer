import {existsSync, mkdirSync, renameSync, statSync} from 'node:fs';
import path = require('node:path');
import {appendHostLog, LOG_DIRECTORY_BYTES} from './logRetention';

const actions = {
  start: ['UI.DESKTOP_BACKEND_FAILED', '本地服务启动失败'],
  shutdown: ['UI.DESKTOP_BACKEND_FAILED', '本地服务关闭失败'],
  exit: ['UI.DESKTOP_BACKEND_FAILED', '本地服务意外退出'],
  load: ['UI.DESKTOP_WINDOW_FAILED', '桌面窗口加载失败'],
  renderer: ['UI.DESKTOP_WINDOW_FAILED', '桌面窗口意外退出'],
  'renderer-reload': ['UI.DESKTOP_WINDOW_FAILED', '桌面窗口已请求自动重载'],
  external: ['UI.DESKTOP_WINDOW_FAILED', '浏览器打开失败'],
  mini: ['UI.DESKTOP_WINDOW_FAILED', '独立简报操作失败'],
  'floating-note': ['UI.DESKTOP_WINDOW_FAILED', '独立便签操作失败'],
  'pick-adb': ['UI.DESKTOP_WINDOW_FAILED', '文件选择窗口打开失败'],
  migrate: ['STORAGE.MIGRATION_FAILED', '数据目录迁移失败'],
  open: ['UI.DESKTOP_DATA_FAILED', '数据目录打开失败'],
  notes: ['UI.DESKTOP_DATA_FAILED', '发行说明读取失败'],
  verify: ['UI.DESKTOP_DATA_FAILED', '发行包校验失败'],
  'npcap-detect': ['UI.DESKTOP_DEPENDENCY_FAILED', 'Npcap 依赖检测失败'],
  'npcap-install': ['UI.DESKTOP_DEPENDENCY_FAILED', 'Npcap 依赖安装失败'],
  profile: ['STORAGE.WRITE_FAILED', '桌面配置目录不可用'],
  'floating-note-position': ['STORAGE.WRITE_FAILED', '独立便签位置配置不可用'],
  'workbench-zoom': ['STORAGE.WRITE_FAILED', '前端元素缩放配置不可用'],
  cleanup: ['STORAGE.WRITE_FAILED', '启动临时文件清理失败'],
} as const;

export type HostAction = keyof typeof actions;
const errorTypes = new Set(['Error', 'TypeError', 'RangeError', 'ReferenceError', 'SyntaxError',
  'URIError', 'AggregateError', 'AbortError', 'TimeoutError']);
// Keep in sync with the desktop.failure schema in client_diagnostics.py.
const systemCodes = new Set(['EADDRINUSE', 'EPERM', 'ENOENT', 'EACCES', 'ENOSPC', 'EBUSY',
  'EEXIST', 'ENOTDIR', 'EISDIR', 'EIO', 'EMFILE', 'ENFILE', 'EROFS', 'EXDEV', 'ENOTEMPTY',
  'ETIMEDOUT', 'ECONNRESET', 'ECONNREFUSED', 'EPIPE', 'ESRCH', 'ENAMETOOLONG', 'EINVAL', 'ELOOP']);

function localTimestamp(date: Date) {
  const offset = -date.getTimezoneOffset();
  const absolute = Math.abs(offset);
  const hours = String(Math.floor(absolute / 60)).padStart(2, '0');
  const minutes = String(absolute % 60).padStart(2, '0');
  return new Date(date.getTime() + offset * 60000).toISOString().slice(0, -1)
    + (offset < 0 ? '-' : '+') + hours + ':' + minutes;
}

function locations(error: unknown): string {
  const frames = error instanceof Error ? error.stack?.slice(0, 16000).split('\n').slice(1) : [];
  return (frames ?? []).filter(line => /^\s+at /.test(line))
    .map(line => line.match(/(?:^|[/\\ (])([A-Za-z0-9_-]{1,64}\.js:\d{1,7}:\d{1,5})\)?$/)?.[1])
    .filter(Boolean).slice(0, 12).join('\n').slice(0, 1000);
}

export class HostDiagnostics {
  origin?: string;
  private readonly sid = new Date().toISOString().replace(/\D/g, '') + '_' + process.pid + '_desktop';
  private sequence = 0;
  private lastReload = 0;
  private suppressedReloads = 0;
  private readonly pending = new Map<HostAction, Promise<string | undefined>>();

  constructor(private readonly logRoot: () => string, private readonly logBudget = LOG_DIRECTORY_BYTES) {}

  report(action: HostAction, reason: unknown): Promise<string | undefined> {
    const active = this.pending.get(action);
    if (active) return active;
    const delivery = this.deliver(action, reason).finally(() => this.pending.delete(action));
    this.pending.set(action, delivery);
    return delivery;
  }

  async flush() {
    await Promise.allSettled(this.pending.values());
  }

  private async deliver(action: HostAction, reason: unknown): Promise<string | undefined> {
    const [code, message] = actions[action];
    const stack = locations(reason) || locations(new Error(message));
    const cause = reason instanceof Error && reason.cause instanceof Error ? reason.cause : reason;
    const rawCode = cause instanceof Error && 'code' in cause ? cause.code : undefined;
    const systemCode = typeof rawCode === 'string' && systemCodes.has(rawCode) ? rawCode : undefined;
    const payload = {event:'desktop.failure', code, action, stack, systemCode};
    if (this.origin) {
      try {
        const response = await fetch(this.origin + '/api/diagnostics/event', {
          method:'POST', redirect:'error', signal:AbortSignal.timeout(1200),
          headers:{'Content-Type':'application/json', Origin:this.origin}, body:JSON.stringify(payload),
        });
        if (response.ok && response.headers.get('content-type')?.includes('application/json')) {
          const result = await response.json();
          if (result?.ok === true) return;
        } else {
          await response.body?.cancel();
        }
      } catch {
        // The sidecar may already have exited. Persist the original failure below.
      }
    }
    const retry = action === 'renderer-reload';
    if (retry && Date.now() - this.lastReload < 20000) {
      this.suppressedReloads++;
      return;
    }
    const suppressed = retry ? this.suppressedReloads : 0;
    if (retry) { this.lastReload = Date.now(); this.suppressedReloads = 0; }
    const ctx: Record<string, string | number> = {action};
    if (suppressed) ctx.suppressed = suppressed;
    if (systemCode) ctx.systemCode = systemCode;
    const record = {
      ts:localTimestamp(new Date()), lvl:retry ? 'warn' : 'error', sev:retry ? 13 : 17, seq:++this.sequence,
      evt:'desktop.' + action, code, dom:code.startsWith('STORAGE.') ? 'storage' : 'ui', scope:'global',
      sid:this.sid, th:'ElectronMain', msg:message, ctx,
      exc:retry ? null : {type:reason instanceof Error && errorTypes.has(reason.name) ? reason.name : 'DesktopError', msg:message, stack},
    };
    const line = JSON.stringify(record) + '\n';
    try {
      const root = this.logRoot();
      mkdirSync(root, {recursive:true});
      const base = path.join(root, 'session_' + this.sid);
      const file = base + '.jsonl';
      const bytes = Buffer.byteLength(line);
      const previousSize = statSync(file, {throwIfNoEntry:false})?.size ?? 0;
      if (previousSize + bytes > 8 * 1024 * 1024) {
        for (let i = 2; i >= 0; i--) {
          const source = i === 0 ? file : base + '.' + i + '.jsonl';
          if (existsSync(source)) renameSync(source, base + '.' + (i + 1) + '.jsonl');
        }
      }
      appendHostLog(file, line, this.logBudget);
      return file;
    } catch {
      // A read-only portable directory can also prevent the fallback session itself.
      process.stderr.write(line);
    }
  }
}
