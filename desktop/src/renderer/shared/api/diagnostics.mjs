// Only fixed events and local script locations cross the diagnostic boundary.
const events = new Set(['ui.preference_unavailable', 'ui.asset_unavailable', 'ui.request_failed',
  'ui.action_failed', 'ui.export_failed']);
export class RequestFailure extends Error {
  constructor(message, status = 0, code = null) {
    super(message);
    this.status = status;
    this.code = code;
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
  return async (event, error) => {
    if (!events.has(event) || error instanceof RequestFailure || error?.name === 'AbortError') return;
    const time = now();
    if (time - (latest.get(event) ?? -Infinity) < 20000) return;
    latest.set(event, time);
    try {
      const stack = stackFrames(error, origin);
      await send('/api/diagnostics/event', {method:'POST', mode:'same-origin', redirect:'error',
        referrerPolicy:'no-referrer', headers:{'Content-Type':'application/json'},
        body:JSON.stringify(stack ? {event, stack} : {event}), signal:AbortSignal.timeout(5000)});
    } catch { /* The reporting transport must never report itself or interrupt the UI. */ }
  };
}
export const reportDiagnostic = createReporter((...args) => fetch(...args), () => performance.now(), globalThis.location?.origin);

export async function requestJson(path, options = {}, message = '请求失败，请重试', send = fetch, report = reportDiagnostic) {
  let response;
  try {
    response = await send(path, {cache:'no-store', ...options,
      signal:options.signal ?? AbortSignal.timeout(15000)});
    // Error responses can be HTML or empty. The server owns their diagnostic.
    const value = response.ok ? await response.json() : await response.json().catch(() => null);
    if (options.signal?.aborted && options.signal.reason?.name === 'AbortError') throw options.signal.reason;
    // Successful status reads can carry a worker's terminal error as data.
    if (!response.ok || value?.ok === false) {
      const detail = [value?.error, value?.message].find(text => typeof text === 'string' && text.trim());
      throw new RequestFailure(detail || message, response.status, typeof value?.code === 'string' ? value.code : null);
    }
    return value;
  } catch (error) {
    if (error instanceof RequestFailure || (options.signal?.aborted && options.signal.reason?.name === 'AbortError')) throw error;
    void report('ui.request_failed', error);
    throw new RequestFailure(message, response?.status ?? 0, 'UI.REQUEST_FAILED');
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
