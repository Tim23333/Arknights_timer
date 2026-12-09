import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createLatestTask} from '../../src/renderer/shared/data/latestTask.mjs';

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
