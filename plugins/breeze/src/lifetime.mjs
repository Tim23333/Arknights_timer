/** Own only the plugin's effects; never patch browser globals or host timers. */
export function createLifetime(scheduler = globalThis) {
  const controller = new AbortController();
  const cleanups = new Set();
  const nodes = new Set();
  const timeouts = new Set(), intervals = new Set(), frames = new Set();
  let disposed = false;
  const clear = (set, cancel, id) => {
    set.delete(id);
    scheduler[cancel]?.(id);
  };
  function schedule(set, method, once, callback, ...args) {
    if (disposed) return 0;
    const id = scheduler[method]((...values) => {
      if (once) set.delete(id);
      if (!disposed) callback(...values);
    }, ...args);
    set.add(id);
    return id;
  }
  const lifetime = {
    signal: controller.signal,
    get disposed() { return disposed; },
    add(cleanup) {
      if (disposed) cleanup(); else cleanups.add(cleanup);
      return cleanup;
    },
    own(node) { if (disposed) node.remove(); else nodes.add(node); return node; },
    disown(node) { nodes.delete(node); },
    listen(target, type, handler, options) {
      if (disposed) return;
      target.addEventListener(type, handler, options);
      const capture = typeof options === 'boolean' ? options : options?.capture ?? false;
      lifetime.add(() => target.removeEventListener(type, handler, capture));
    },
    listenerScope() {
      const controller = new AbortController();
      const close = () => {cleanups.delete(close);controller.abort();};
      lifetime.add(close);
      return {signal:controller.signal,close};
    },
    observe(Observer, callback) {
      const observer = new Observer((...args) => { if (!disposed) callback(...args); });
      lifetime.add(() => observer.disconnect());
      return observer;
    },
    setTimeout:(callback, delay, ...args) => schedule(timeouts, 'setTimeout', true, callback, delay, ...args),
    clearTimeout:id => clear(timeouts, 'clearTimeout', id),
    setInterval:(callback, delay, ...args) => schedule(intervals, 'setInterval', false, callback, delay, ...args),
    clearInterval:id => clear(intervals, 'clearInterval', id),
    requestAnimationFrame:callback => schedule(frames, 'requestAnimationFrame', true, callback),
    cancelAnimationFrame:id => clear(frames, 'cancelAnimationFrame', id),
    dispose() {
      if (disposed) return;
      disposed = true;
      controller.abort();
      for (const id of timeouts) scheduler.clearTimeout(id);
      for (const id of intervals) scheduler.clearInterval(id);
      for (const id of frames) scheduler.cancelAnimationFrame?.(id);
      timeouts.clear(); intervals.clear(); frames.clear();
      const failures = [];
      const registered = [...cleanups].reverse();
      cleanups.clear();
      for (const cleanup of registered) {
        try { cleanup(); } catch (error) { failures.push(error); }
      }
      for (const node of nodes) {
        try { node.remove(); } catch (error) { failures.push(error); }
      }
      nodes.clear();
      if (failures.length) throw new AggregateError(failures, '桌宠卸载时出错');
    },
  };
  return lifetime;
}
