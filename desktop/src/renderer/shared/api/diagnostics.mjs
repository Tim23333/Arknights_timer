// Only fixed events and local script locations cross the diagnostic boundary.
import {validEventScope} from '../data/eventScope.mjs';
import {CacheCapacityError} from '../data/weightedCache.mjs';

const events = new Set(['ui.preference_unavailable', 'ui.asset_unavailable', 'ui.request_failed',
  'ui.action_failed', 'ui.export_failed']);
export class RequestFailure extends Error {
  constructor(message, status = 0, code = null, scope = null) {
    super(message);
    this.status = status;
    this.code = code;
    this.scope = validEventScope(scope) ? scope : null;
  }
}

export function stackFrames(error, origin) {
  if (!(error instanceof Error) || !origin || typeof error.stack !== 'string') return '';
  const frames = [];
  for (const line of error.stack.slice(0, 16000).split('\n').slice(1)) {
    const match = line.match(/(?:^|\s|\(|@)(https?:\/\/[^\s()]+):([0-9]{1,7}):([0-9]{1,7})\)?$/);
    if (!match) continue;
    const url = URL.canParse(match[1]) ? new URL(match[1]) : null;
    if (url?.origin !== origin) continue;
    const name = url.pathname.split('/').at(-1);
    if (!/^[A-Za-z][A-Za-z0-9_-]{0,50}\.m?js$/.test(name)) continue;
    frames.push(name + ':' + match[2] + ':' + match[3]);
    if (frames.length === 12) break;
  }
  return frames.join('\n');
}

export function createReporter(send, now, origin) {
  const latest = new Map();
  return async (event, error, scope) => {
    if (!events.has(event) || error instanceof RequestFailure || error?.name === 'AbortError') return;
    scope = validEventScope(scope) ? scope : null;
    const key = `${scope ?? ''}:${event}`;
    const time = now();
    if (time - (latest.get(key) ?? -Infinity) < 20000) return;
    latest.set(key, time);
    try {
      // Playback can encounter the same unsupported action on every animation frame.
      const stack = stackFrames(typeof error === 'function' ? error() : error, origin);
      await send('/api/diagnostics/event', {method:'POST', mode:'same-origin', redirect:'error',
        referrerPolicy:'no-referrer', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({event, ...(stack && {stack}), ...(scope && {scope})}), signal:AbortSignal.timeout(5000)});
    } catch { /* The reporting transport must never report itself or interrupt the UI. */ }
  };
}
export const reportDiagnostic = createReporter((...args) => fetch(...args), () => performance.now(), globalThis.location?.origin);

// User-triggered failures share the existing toast stack. Keep paths and technical
// details in the panel, and let requestJson own transport/server diagnostics.
export function createActionFeedback(notify, report = reportDiagnostic, now = () => performance.now()) {
  const faults = new Map(), lastNotice = new Map();
  const owner = (label, scope) => `${scope ?? ''}:${label}`;
  return {
    fail(label, event, error, scope = null) {
      if (error?.name === 'AbortError') return;
      scope = error instanceof RequestFailure && error.scope ? error.scope : scope;
      void report(event, error, scope);
      const code = error instanceof RequestFailure && typeof error.code === 'string' ? error.code : event;
      const key = `${scope ?? ''}:${code}`;
      faults.set(owner(label, scope), key);
      const time = now();
      if (time - (lastNotice.get(key) ?? -Infinity) < 90000) return;
      lastNotice.set(key,time);
      if (scope) notify(label, code, scope);
      else notify(label, code);
    },
    recovered(label, scope = null) {
      const source = owner(label, scope);
      const key = faults.get(source);
      if (!faults.delete(source)) return;
      if (![...faults.values()].includes(key)) lastNotice.delete(key);
    },
  };
}

export function withDiagnosticCode(text, code) {
  return typeof code === 'string' && /^[A-Z]+\.[A-Z_]+$/.test(code) ? text + ' · ' + code : text;
}

export function failureText(error, fallback) {
  return withDiagnosticCode(error?.message || fallback,error instanceof RequestFailure ? error.code : null);
}

async function boundedJson(response,limit) {
  const declared = response.headers.get('Content-Length');
  const size = declared == null || response.headers.get('Content-Encoding') ? limit : Number(declared);
  if (!Number.isSafeInteger(size) || size < 0 || size > limit) {
    await response.body?.cancel();
    throw new CacheCapacityError('资源响应超过解析预算');
  }
  const reader = response.body.getReader();
  const bytes = new Uint8Array(size);
  let length = 0;
  try {
    for (;;) {
      const {done,value} = await reader.read();
      if (done) break;
      if (length + value.length > size) {
        await reader.cancel();
        throw new CacheCapacityError('资源响应超过解析预算');
      }
      bytes.set(value,length);
      length += value.length;
    }
    return JSON.parse(new TextDecoder().decode(bytes.subarray(0,length)));
  } finally {reader.releaseLock();}
}

export async function requestJson(path, options = {}, message = '请求失败，请重试', send = fetch, report = reportDiagnostic) {
  let response;
  const {eventScope:scope, bodyLimit, ...request} = options;
  if (validEventScope(scope)) {
    const headers = new Headers(request.headers);
    headers.set('X-Breeze-Event-Scope', scope);
    request.headers = headers;
  }
  try {
    response = await send(path, {cache:'no-store', ...request,
      signal:request.signal ?? AbortSignal.timeout(15000)});
    // Error responses can be HTML or empty. The server owns their diagnostic.
    const read = () => bodyLimit ? boundedJson(response,bodyLimit) : response.json();
    const value = response.ok ? await read() : await read().catch(() => null);
    if (options.signal?.aborted && options.signal.reason?.name === 'AbortError') throw options.signal.reason;
    // Successful status reads can carry a worker's terminal error as data.
    if (!response.ok || value?.ok === false) {
      const detail = [value?.error, value?.message].find(text => typeof text === 'string' && text.trim());
      throw new RequestFailure(detail || message, response.status, typeof value?.code === 'string' ? value.code : null,
        validEventScope(value?.scope) ? value.scope : scope);
    }
    return value;
  } catch (error) {
    if (error instanceof RequestFailure || error instanceof CacheCapacityError ||
        (options.signal?.aborted && options.signal.reason?.name === 'AbortError')) throw error;
    void report('ui.request_failed', error, scope);
    throw new RequestFailure(message, response?.status ?? 0, 'UI.REQUEST_FAILED', scope);
  }
}

export function preference(operation, fallback) {
  try { return operation(); }
  catch (error) {
    void reportDiagnostic('ui.preference_unavailable', error);
    return fallback;
  }
}

export function observePageErrors(target, notify) {
  let lastNotice = -Infinity;
  function unexpected(error) {
    if (error?.name === 'AbortError') return;
    void reportDiagnostic('ui.action_failed', error);
    const time = performance.now();
    if (time - lastNotice >= 90000) {
      lastNotice = time;
      notify('页面操作失败，请重试');
    }
  }
  target.addEventListener('unhandledrejection', event => unexpected(event.reason));
  target.addEventListener('error', event => { if (event.error) unexpected(event.error); });
}
