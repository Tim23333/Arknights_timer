/** The optional host boundary. The plugin knows no desktop business modules. */
export class RequestFailure extends Error {
  constructor(message, status = 0, code = null) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function combinedSignal(first, second) {
  if (!first) return second;
  return first === second ? first : AbortSignal.any([first, second]);
}

export function createHost(injected = {}) {
  const reportDiagnostic = (event, error) => {
    if (error?.name === 'AbortError') return;
    return injected.reportDiagnostic?.(event, error);
  };
  const request = injected.request ?? ((...args) => globalThis.fetch(...args));
  const requestJson = injected.requestJson ?? (async (url, options = {}, message = '请求失败，请重试') => {
    const response = await request(url, {cache:'no-store', ...options,
      signal:options.signal ?? AbortSignal.timeout(15000)});
    const data = await response.json().catch(error => {
      if (response.ok) throw error;
      return null;
    });
    if (!response.ok || data?.ok === false || data?.error) {
      throw new RequestFailure(data?.error || data?.message || message, response.status, data?.code ?? null);
    }
    return data;
  });
  const preference = injected.preference ?? ((operation, fallback) => {
    try { return operation(); }
    catch (error) { void reportDiagnostic('ui.preference_unavailable', error); return fallback; }
  });
  const host = Object.freeze({
    desktop: injected.desktop === true,
    request, requestJson, reportDiagnostic, preference,
    openWorkbench:injected.openWorkbench,
    closeWorkbench:injected.closeWorkbench,
    openBackground:injected.openBackground,
    onClockOpen:injected.onClockOpen,
    onStatus:injected.onStatus,
    versionLabel:injected.versionLabel,
    layoutTransfer:injected.layoutTransfer,
    registerResources:injected.registerResources,
    forLifetime(lifetime) {
      const wrap = (send, timeout) => async (url, options = {}, ...args) => {
        lifetime.signal.throwIfAborted();
        const signal = options.signal ?? (timeout ? AbortSignal.timeout(timeout) : undefined);
        const value = await send(url, {...options, signal:combinedSignal(signal, lifetime.signal)}, ...args);
        lifetime.signal.throwIfAborted();
        return value;
      };
      return Object.freeze({...host, request:wrap(request), requestJson:wrap(requestJson, 15000)});
    },
  });
  return host;
}
