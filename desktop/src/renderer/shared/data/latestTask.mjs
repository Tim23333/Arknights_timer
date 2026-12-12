const cancelled = Object.freeze({status:'cancelled'});

/** A replaceable request may wait, while the running request owns its slot until it settles. */
export function createLatestTask(run, {cancelRunningOnSubmit = false} = {}) {
  let running, pending, disposed = false, idle = Promise.resolve(), settleIdle;

  async function execute(request) {
    const {signal} = request.controller;
    try {
      await Promise.resolve();
      const value = signal.aborted ? undefined : await run(request.input,signal);
      request.resolve(signal.aborted ? cancelled : {status:'completed',value});
    } catch (error) {
      if (signal.aborted) request.resolve(cancelled);
      else request.reject(error);
    } finally {
      running = pending;
      pending = undefined;
      if (running) void execute(running);
      else settleIdle();
    }
  }

  function cancel() {
    pending?.resolve(cancelled);
    pending = undefined;
    running?.controller.abort();
    return idle;
  }

  return {
    submit(input) {
      if (disposed) return Promise.resolve(cancelled);
      return new Promise((resolve,reject) => {
        const request = {input,resolve,reject,controller:new AbortController()};
        if (running) {
          pending?.resolve(cancelled);
          pending = request;
          if (cancelRunningOnSubmit) running.controller.abort();
        } else {
          running = request;
          idle = new Promise(done => {settleIdle = done;});
          void execute(request);
        }
      });
    },
    cancel,
    get busy() {return Boolean(running);},
    drain() {return idle;},
    destroy() {disposed = true;return cancel();},
  };
}
