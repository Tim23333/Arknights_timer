import test from 'node:test';
import assert from 'node:assert/strict';
import {createAddressingRequests} from '../../src/renderer/features/addressing/requests.mjs';

function harness() {
  const jobs=[],states=[],errors=[],ticks=new Map();let next=0;
  const controller=createAddressingRequests({request:(operation,values,signal)=>new Promise((resolve,reject)=>jobs.push({operation,values,signal,resolve,reject})),
    onState:value=>states.push(value),onError:error=>errors.push(error),clientId:'test-page',
    timers:{setTimeout:fn=>(ticks.set(++next,fn),next),clearTimeout:id=>ticks.delete(id)}});
  return {controller,jobs,states,errors,ticks,flush:()=>new Promise(setImmediate)};
}

test('only confirmed apply acknowledges the address, keeping the scan result',async()=>{
  const h=harness(),status=h.controller.perform('status');await h.flush();
  h.jobs[0].resolve({state:'ready',candidateCount:1,candidates:['0x1234']});await status;
  const bad=h.controller.perform('apply');await h.flush();
  h.jobs[1].resolve({ok:false,message:'地址无效'});await bad;
  assert.equal(h.errors[0].message,'地址无效');assert.equal(h.states.length,1);
  const good=h.controller.perform('apply');await h.flush();
  h.jobs[2].resolve({ok:true});await good;
  assert.equal(h.states.at(-1).state,'applied');
  assert.deepEqual(h.states.at(-1).candidates,['0x1234']);
  h.controller.close();
});

test('cancel preempts an in-flight command and its late successful response cannot revive a scan',async()=>{
  const h=harness(),start=h.controller.perform('start',{processId:1});await h.flush();
  const cancel=h.controller.perform('cancel');await h.flush();
  assert.deepEqual(h.jobs.map(job=>job.operation),['start','cancel']);
  assert.equal(h.jobs[0].signal.aborted,true);
  h.jobs[1].resolve({state:'cancelled'});await cancel;
  h.jobs[0].resolve({state:'scanning'});await start;
  assert.deepEqual(h.states,[{state:'cancelled'}]);assert.equal(h.ticks.size,0);
  h.controller.close();
});

test('user commands supersede a pending read and active polling resumes after the accepted response',async()=>{
  const h=harness(),status=h.controller.perform('status');await h.flush();
  const start=h.controller.perform('start',{min:1,max:2});await h.flush();
  assert.equal(h.jobs[0].signal.aborted,true);
  h.jobs[1].resolve({state:'scanning'});await start;
  h.jobs[0].resolve({state:'idle'});await status;
  assert.equal(h.states.at(-1).state,'scanning');assert.equal(h.ticks.size,1);
  const tick=[...h.ticks.values()][0];h.ticks.clear();tick();await h.flush();
  assert.equal(h.jobs.at(-1).operation,'status');
  h.jobs.at(-1).resolve({state:'ready'});await h.flush();assert.equal(h.ticks.size,0);
  h.controller.close();
});

test('closing during startup requests backend cancellation and blocks every late paint',async()=>{
  const h=harness(),pending=h.controller.perform('start');await h.flush();
  assert.equal(h.controller.close(),true);assert.equal(h.jobs[0].signal.aborted,true);
  h.jobs[0].resolve({state:'running'});await pending;
  assert.equal(h.states.length,0);assert.equal(h.ticks.size,0);
  await h.controller.perform('status');assert.equal(h.jobs.length,1);
});

test('failed status reads preserve active polling and closing an idle controller does not request a scan cancel',async()=>{
  const h=harness(),start=h.controller.perform('start');await h.flush();h.jobs[0].resolve({state:'running'});await start;
  const tick=[...h.ticks.values()][0];h.ticks.clear();tick();await h.flush();
  h.jobs[1].reject(new Error('temporary status failure'));await h.flush();
  assert.equal(h.errors.length,1);assert.equal(h.ticks.size,1);assert.equal(h.states.at(-1).state,'running');
  h.controller.close();assert.equal(h.ticks.size,0);
  const idle=harness(),status=idle.controller.perform('status');await idle.flush();idle.jobs[0].resolve({state:'idle'});await status;
  assert.equal(idle.controller.close(),false);
});

test('mutation watermarks belong to one page and keepalive cancellation advances beyond an in-flight cancel',async()=>{
  const h=harness(),read=h.controller.perform('status');await h.flush();
  assert.equal(h.jobs[0].values.operationSequence,undefined);h.jobs[0].resolve({state:'idle'});await read;
  const start=h.controller.perform('start');await h.flush();
  assert.deepEqual(h.jobs[1].values,{clientId:'test-page',operationSequence:1});
  const cancel=h.controller.perform('cancel');await h.flush();
  assert.deepEqual(h.jobs[2].values,{clientId:'test-page',operationSequence:2});
  assert.equal(h.controller.close(),true);
  assert.deepEqual(h.controller.cancelParameters,{clientId:'test-page',operationSequence:3,onlyOwned:true});
  h.jobs[1].resolve({state:'scanning'});h.jobs[2].resolve({state:'cancelled'});await Promise.all([start,cancel]);
});

test('backend superseded acknowledgements do not paint a state or become user-visible failures',async()=>{
  const h=harness(),request=h.controller.perform('start');await h.flush();
  h.jobs[0].resolve({accepted:false,superseded:true,code:'UI.REQUEST_REJECTED'});await request;
  assert.equal(h.states.length,0);assert.equal(h.errors.length,0);assert.equal(h.ticks.size,0);h.controller.close();
});
