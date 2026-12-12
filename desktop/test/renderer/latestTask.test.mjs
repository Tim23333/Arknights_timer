import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createLatestTask} from '../../src/renderer/shared/data/latestTask.mjs';
import {createPreviewCalculation} from '../../src/renderer/shared/enemy-preview/calculation.mjs';

test('one running task and the latest of 240 successors are executed', async () => {
  const jobs = [];
  const queue = createLatestTask((input,signal) => new Promise(resolve => jobs.push({input,signal,resolve})));
  const first = queue.submit(0);
  await Promise.resolve();
  const submissions = Array.from({length:240},(_,index) => queue.submit(index + 1));
  assert.deepEqual(jobs.map(job => job.input),[0]);
  assert.deepEqual(await Promise.all(submissions.slice(0,-1)),Array(239).fill({status:'cancelled'}));
  jobs[0].resolve('first');
  assert.deepEqual(await first,{status:'completed',value:'first'});
  await Promise.resolve();
  assert.deepEqual(jobs.map(job => job.input),[0,240]);
  jobs[1].resolve('latest');
  assert.deepEqual(await submissions.at(-1),{status:'completed',value:'latest'});
  await queue.destroy();
});

test('enemy preview only transfers running input and can retire a failing worker', async () => {
  const workers = [], published = [], diagnostics = [];
  const calculation = createPreviewCalculation(value => published.push(value),{
    createWorker() {
      const worker = {inputs:[],postMessage(value) {this.inputs.push(structuredClone(value));},
        terminate() {this.closed = true;}};
      workers.push(worker);
      return worker;
    },
    calculate:value => value,
    report:event => diagnostics.push(event),
  });
  const run = revision => calculation.submit({revision,input:{payload:revision}});
  const active = run(1);
  await Promise.resolve();
  const pending = Array.from({length:240},(_,index) => run(index+2));
  const worker = workers[0];
  assert.deepEqual(worker.inputs.map(item => item.revision),[1]);
  worker.onmessage({data:{revision:1,result:'first'}});
  await active;
  assert.deepEqual(worker.inputs.map(item => item.revision),[1,241]);
  worker.onerror({preventDefault() {},error:Error('stalled')});
  await Promise.all(pending);
  assert.deepEqual(published,[{revision:241,result:{payload:241}}]);
  assert.equal(worker.closed,true);
  assert.deepEqual(diagnostics,['ui.action_failed']);
  calculation.destroy();
});

test('cancel keeps the running lease until it really settles, and destroy releases the pending task', async () => {
  const jobs = [];
  const queue = createLatestTask((input,signal) => new Promise(resolve => jobs.push({input,signal,resolve})));
  const first = queue.submit('old');
  await Promise.resolve();
  queue.cancel();
  assert.equal(jobs[0].signal.aborted,true);
  const next = queue.submit('new');
  await Promise.resolve();
  assert.equal(jobs.length,1);
  const stopped = queue.destroy();
  assert.deepEqual(await next,{status:'cancelled'});
  jobs[0].resolve('late');
  assert.deepEqual(await first,{status:'cancelled'});
  await stopped;
  assert.deepEqual(await queue.submit('closed'),{status:'cancelled'});
  assert.equal(jobs.length,1);
});
