import assert from 'node:assert/strict';
import test from 'node:test';
import {createWorkspacePersistence, readBrowserWorkspace, sameWorkspaceValue} from '../../src/renderer/shared/data/workspacePersistence.mjs';

const deferred = () => {
  let resolve;
  const promise = new Promise(done => {resolve = done;});
  return {promise,resolve};
};

function fixture({request,readLegacy,onProblem,recovery,readTarget} = {}) {
  return createWorkspacePersistence({request,readLegacy,onProblem,recovery,readTarget,keyOf:data => data.id,
    targetOf:(document, data) => document?.[data.id],
    applyWrite:(document, data) => ({...document,[data.id]:data.value})});
}

test('migration clears browser storage only when the confirmed durable value includes the original data', async () => {
  let old = '{"a":1}', clears = 0;
  const storage = {getItem:() => old,removeItem:() => {old = null; clears++;}};
  const migrating = deferred();
  const store = fixture({readLegacy:() => readBrowserWorkspace(storage,'draft'),request:op =>
    op === 'read' ? {data:null,revision:0,migrationComplete:false} : migrating.promise});
  const restoration = store.restore();
  assert.equal(clears,0);
  migrating.resolve({data:{a:1},revision:1,migrationComplete:true});
  assert.deepEqual(await restoration,{data:{a:1},legacy:null,revision:1,migrationComplete:true});
  assert.equal(clears,1);

  const different = fixture({readLegacy:() => ({data:{a:1},clear:() => clears++}),request:() =>
    ({data:{a:2},revision:2,migrationComplete:true})});
  assert.deepEqual(await different.restore(),{data:{a:2},legacy:{a:1},revision:2,migrationComplete:true});
  assert.equal(clears,1);
});

function recoveryFixture() {
  let stored;
  return {read:() => stored ? [stored] : [],write:value => {stored = value ? {value} : undefined;},
    replace:(_stored,value) => {stored = value ? {value} : undefined;}};
}

test('shutdown retains a newer queued edit while an older save is unacknowledged', async () => {
  const journal = recoveryFixture(), started = deferred();
  const large = '地图排轴'.repeat(25000);
  let durable = {a:0}, revision = 0;
  const first = fixture({recovery:journal,request:(op,data) => {
    if (op === 'read') return {data:durable,revision,migrationComplete:true};
    durable = {...durable,[data.id]:data.value};revision++;
    started.resolve();
    return new Promise(() => {});
  }});
  first.queue({id:'a',value:large});
  void first.flush();
  await started.promise;
  first.queue({id:'a',value:large + '最新'});
  first.checkpoint();

  const reopened = fixture({recovery:journal,request:(op,data,opts) => {
    if (op === 'read') return {data:durable,revision,migrationComplete:true};
    assert.equal(opts.revision,1);
    durable = {...durable,[data.id]:data.value};
    return {data:null,revision:++revision};
  }});
  assert.deepEqual((await reopened.restore()).data,{a:large + '最新'});
  assert.deepEqual(journal.read(),[]);
});

test('a recovered edit with a changed durable target stays exportable while an independent draft saves', async () => {
  const journal = recoveryFixture();
  const first = fixture({recovery:journal,request:() => ({data:{a:1,b:1},revision:1,migrationComplete:true})});
  await first.restore();
  first.queue({id:'a',value:2});
  first.checkpoint();

  let durable = {a:3,b:1}, revision = 2;
  const reopened = fixture({recovery:journal,request:(op,data) => {
    if (op === 'read') return {data:durable,revision,migrationComplete:true};
    durable = {...durable,[data.id]:data.value};
    return {data:null,revision:++revision};
  }});
  assert.deepEqual((await reopened.restore()).localRecovery,{a:2,b:1});
  reopened.queue({id:'b',value:4});
  assert.equal(await reopened.flush(),false);
  assert.deepEqual(durable,{a:3,b:4});
  assert.equal(journal.read().length,1);
});

test('an edit made without a verified startup baseline cannot overwrite an existing draft', async () => {
  let writes = 0;
  const journal = recoveryFixture();
  const store = fixture({recovery:journal,request:op => {
    if (op !== 'read') writes++;
    return {data:{a:1},revision:1,migrationComplete:true};
  }});
  store.queue({id:'a',value:2},{verified:false});
  assert.equal(await store.flush(),false);
  store.checkpoint();
  assert.equal(writes,0);
  assert.deepEqual((await store.restore()).localRecovery,{a:2});
  assert.equal(journal.read().length,1);
});

test('migration acknowledgement cannot erase a browser draft edited while import is in flight', async () => {
  let old = '{"a":1}';
  const waiting = deferred(), submitted = deferred();
  const store = fixture({readLegacy:() => readBrowserWorkspace({getItem:() => old,
    removeItem:() => {old = null;}},'draft'),request:op => {
    if (op === 'read') return {data:null,revision:0,migrationComplete:false};
    submitted.resolve();
    return waiting.promise;
  }});
  const restoration = store.restore();
  await submitted.promise;
  old = '{"a":2}';
  waiting.resolve({data:{a:1},revision:1,migrationComplete:true});
  await restoration;
  assert.equal(old,'{"a":2}');
});

test('pending saves coalesce per target and preserve edit order across targets', async () => {
  const first = deferred(), sent = deferred(), calls = [];
  const store = fixture({request:(op,data,opts) => {
    if (op === 'read') return {data:{},revision:0,migrationComplete:true};
    calls.push([data.id,data.value,opts.revision]);
    if (calls.length === 1) {sent.resolve();return first.promise;}
    return {data:null,revision:calls.length};
  }});
  store.queue({id:'a',value:1});
  const flushing = store.flush();
  await sent.promise;
  store.queue({id:'b',value:2});
  store.queue({id:'c',value:3});
  store.queue({id:'b',value:4});
  first.resolve({data:null,revision:1});
  assert.equal(await flushing,true);
  assert.deepEqual(calls,[['a',1,0],['c',3,1],['b',4,2]]);
});

test('revision conflicts rebase unrelated changes and keep a mismatched target out of the database', async () => {
  let durable = {a:1,b:1}, revision = 0;
  const stale = Object.assign(new Error('conflict'),{status:409});
  const failures = [];
  const store = fixture({onProblem:(error,phase) => failures.push([error,phase]),request:(op,data,options) => {
    if (op === 'read') return {data:durable,revision,migrationComplete:true};
    if (options.revision !== revision) throw stale;
    durable = {...durable,[data.id]:data.value};
    return {data:null,revision:++revision};
  }});
  await store.restore();
  durable = {...durable,b:2};revision++;
  store.queue({id:'a',value:3});
  assert.equal(await store.flush(),true);
  assert.deepEqual(durable,{a:3,b:2});
  durable = {...durable,a:4};revision++;
  store.queue({id:'a',value:5});
  assert.equal(await store.flush(),false);
  assert.deepEqual(durable,{a:4,b:2});
  assert.deepEqual(failures,[[stale,'write']]);
});

test('an identical current value is treated as a committed save after revising without a reply', async () => {
  const stale = Object.assign(new Error('conflict'),{status:409});
  let reads = 0, writes = 0;
  const store = fixture({request:op => {
    if (op === 'read') return {data:{a:reads ? {y:2,x:1} : {}},revision:reads++,migrationComplete:true};
    writes++;
    throw stale;
  }});
  await store.restore();
  store.queue({id:'a',value:{x:1,y:2}});
  assert.equal(await store.flush(),true);
  assert.equal(writes,1);
  assert.equal(sameWorkspaceValue(['a','b'],['b','a']),false);
});

test('a failed legacy import leaves the browser source intact and allows new durable edits', async () => {
  let cleared = false;
  const calls = [], issues = [];
  const unavailable = new Error('old resource unavailable');
  const store = fixture({readLegacy:() => ({data:{a:1},clear() {cleared = true;}}),
    onProblem:(...issue) => issues.push(issue),request:(op,data,options) => {
      calls.push([op,data,options]);
      if (op === 'read') return {data:{},revision:0,migrationComplete:false};
      if (op === 'migrate') throw unavailable;
      return {data:null,revision:1};
    }});
  assert.deepEqual((await store.restore()).legacy,{a:1});
  store.queue({id:'b',value:2});
  assert.equal(await store.flush(),true);
  assert.equal(cleared,false);
  assert.deepEqual(issues,[[unavailable,'migration']]);
  assert.deepEqual(calls.map(([op]) => op),['read','migrate','write']);
  assert.equal(calls.at(-1)[2].revision,0);
});

test('scoped drafts rebase with an indexed target and preserve external edits to an older observation', async () => {
  let durable = {a:1,b:1}, revision = 1;
  const reads = [];
  const conflict = Object.assign(new Error('stale'),{status:409});
  const readTarget = ({id}) => {
    reads.push(id);
    return {data:id ? {[id]:durable[id]} : {},revision,migrationComplete:true};
  };
  const store = fixture({readTarget,request:(op,data,options) => {
    assert.equal(op,'write');
    if (options.revision !== revision) throw conflict;
    durable = {...durable,[data.id]:data.value};
    return {data:null,revision:++revision};
  }});
  await store.restore();
  assert.deepEqual(reads,[undefined]);
  durable = {...durable,b:2};revision++;
  store.queue({id:'a',value:3},{observed:{revision:1,value:1}});
  assert.equal(await store.flush(),true);
  durable = {...durable,a:4};revision++;
  store.queue({id:'a',value:5},{observed:{revision:3,value:3}});
  assert.equal(await store.flush(),false);
  assert.deepEqual(durable,{a:4,b:2});
  assert.deepEqual(store.project({a:4}),{a:5});
  assert.deepEqual(reads,[undefined,'a','a']);
});
