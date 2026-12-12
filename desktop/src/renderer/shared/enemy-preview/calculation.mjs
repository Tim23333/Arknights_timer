import {reportDiagnostic} from '../api/diagnostics.mjs';
import {createLatestTask} from '../data/latestTask.mjs';
import {buildEnemyPreview} from './model.mjs';

export function createPreviewCalculation(publish, {
  createWorker = () => typeof Worker === 'function' ? new Worker(new URL('./worker.mjs',import.meta.url),{type:'module'}) : null,
  calculate = buildEnemyPreview, report = reportDiagnostic,
} = {}) {
  let worker, workerUnavailable = false, desired;
  function retire() {
    const current = worker;
    worker = undefined;
    if (!current) return;
    current.onmessage = current.onerror = current.onmessageerror = null;
    current.terminate();
  }
  function local(task) {
    let result;
    try {result = calculate(task.input);}
    catch (error) {
      void report('ui.action_failed',error);
      result = {state:'failed',rows:[],routes:[],conditions:[]};
    }
    return {revision:task.revision,result};
  }

  function dispatch(active,task,signal) {
    return new Promise((resolve,reject) => {
      const finish = (settle,value) => {
        clearTimeout(deadline);
        signal.removeEventListener('abort',aborted);
        active.onmessage = active.onerror = active.onmessageerror = null;
        settle(value);
      };
      const aborted = () => {
        retire();
        finish(reject,signal.reason);
      };
      const deadline = setTimeout(() => finish(reject,new Error('预告计算超时')),15000);
      signal.addEventListener('abort',aborted,{once:true});
      active.onmessage = ({data}) => {
        if (active === worker && data?.revision === task.revision) finish(resolve,data);
      };
      active.onerror = event => {
        event.preventDefault();
        finish(reject,event.error ?? new Error('预告计算线程不可用'));
      };
      active.onmessageerror = () => finish(reject,new Error('预告计算结果不可读'));
      try {active.postMessage(task);} catch (error) {finish(reject,error);}
    });
  }

  const tasks = createLatestTask(async (task,signal) => {
    try {
      if (!worker && !workerUnavailable) worker = createWorker();
      if (worker) return await dispatch(worker,task,signal);
    } catch (error) {
      signal.throwIfAborted();
      retire();
      workerUnavailable = true;
      void report('ui.action_failed',error);
    }
    return task.revision === desired ? local(task) : undefined;
  });
  return {
    submit(task) {
      desired = task.revision;
      return tasks.submit(task).then(outcome => {
        if (outcome.status === 'completed' && outcome.value?.revision === desired) publish(outcome.value);
      });
    },
    cancel() {desired = undefined;tasks.cancel();retire();},
    destroy() {desired = undefined;tasks.destroy();retire();},
  };
}
