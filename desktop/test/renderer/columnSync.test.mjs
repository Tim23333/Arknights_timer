import test from 'node:test';
import assert from 'node:assert/strict';
import {createColumnPreferences} from '../../src/renderer/shared/components/columnPreferences.mjs';
import {createColumnOrder} from '../../src/renderer/shared/components/columnOrder.mjs';

const columns=[{key:'name'},{key:'hp'},{key:'position'}];
const keys=state=>state.arrange(columns).map(column=>column.key);
const flush=()=>new Promise(resolve=>setImmediate(resolve));
async function until(check){for(let i=0;i<30;i++){if(check())return;await flush();}assert.ok(check());}
function harness(){
  const ports=new Set(),posts=[];let document={version:1,columnOrders:{}},fail=false,reads=0,afterPost=null;
  function channel(){const port={onmessage:null,postMessage(data){posts.push(data);for(const peer of ports)if(peer!==port)peer.onmessage?.({data:structuredClone(data)});afterPost?.(data);},close(){ports.delete(port);}};ports.add(port);return port;}
  async function request(body){if(!body){reads++;return structuredClone(document);}if(fail)throw Error('disk denied');
    if(body.order===null)delete document.columnOrders[body.table];else document.columnOrders[body.table]=[...body.order];return structuredClone(document);}
  return {ports,posts,channel,request,get reads(){return reads;},set fail(value){fail=value;},set afterPost(value){afterPost=value;},get document(){return document;}};
}
function store(h,id,request=h.request){return createColumnPreferences(request,()=>{}, {channel:h.channel(),id,target:null});}

test('successful explicit move/reset rereads other windows and refreshes existing in-memory order',async()=>{
  const h=harness(),a=store(h,'a'),b=store(h,'b');await a.load();await b.load();let changes=0;
  const main=createColumnOrder('enemy-table',a),mini=createColumnOrder('enemy-table',b,{changed:()=>changes++});
  main.move(columns,'hp','name');await main.settled;await until(()=>keys(mini)[0]==='hp');
  assert.deepEqual(keys(mini),['hp','name','position']);assert.equal(changes,1);
  main.reset();await main.settled;await until(()=>keys(mini)[0]==='name');assert.equal(changes,2);
  assert.equal(h.posts.length,2);assert.ok(h.reads>=4);
  main.destroy();mini.destroy();a.close();b.close();assert.equal(h.ports.size,0);
});
test('rapid move/move/reset ACKs never replace a newer local draft and preserve request order',async()=>{
  const h=harness(),waiting=[],writes=[];
  const a=store(h,'a',async body=>{if(!body)return h.request();writes.push(body.order);await new Promise(resolve=>waiting.push(resolve));return h.request(body);});
  await a.load();const state=createColumnOrder('enemy-table',a);
  state.move(columns,'hp','name');state.move(columns,'position','hp');state.reset();
  assert.deepEqual(keys(state),['name','hp','position']);
  for(let i=0;i<3;i++){await until(()=>waiting.length>0);waiting.shift()();await flush();assert.deepEqual(keys(state),['name','hp','position']);}
  await state.settled;assert.deepEqual(writes,[['hp','name','position'],['position','hp','name'],null]);
  assert.equal(state.persisted,true);state.destroy();a.close();
});
test('failed writes keep the local draft/error and never notify or alter another window',async()=>{
  const h=harness(),a=store(h,'a'),b=store(h,'b');await a.load();await b.load();
  const first=createColumnOrder('enemy-table',a),second=createColumnOrder('enemy-table',b);
  const reads=h.reads;h.fail=true;first.move(columns,'hp','name');assert.equal(await first.settled,false);await flush();
  assert.deepEqual(keys(first),['hp','name','position']);assert.match(first.error,/disk denied/);
  assert.deepEqual(keys(second),['name','hp','position']);assert.equal(h.posts.length,0);assert.equal(h.reads,reads);
  first.destroy();second.destroy();a.close();b.close();
});
test('a remote reread cannot overwrite a local gesture queued while its GET was in flight',async()=>{
  const h=harness();let gate=null,captured=null,block=false;
  const a=store(h,'a'),b=store(h,'b',async body=>{
    if(!body&&block){captured=await h.request();await new Promise(resolve=>gate=resolve);block=false;return captured;}
    return h.request(body);
  });
  await a.load();await b.load();const left=createColumnOrder('enemy-table',a),right=createColumnOrder('enemy-table',b);
  block=true;left.move(columns,'hp','name');await left.settled;await until(()=>gate!==null);
  right.move(columns,'position','name');await right.settled;gate();
  await until(()=>keys(left)[0]==='position');assert.deepEqual(keys(right),['position','name','hp']);
  left.destroy();right.destroy();a.close();b.close();
});
test('destroy unsubscribes popup controllers, close releases the shared channel, and failed drafts remain protected',async()=>{
  const h=harness(),a=store(h,'a'),b=store(h,'b');await a.load();await b.load();let changed=0;
  const popup=createColumnOrder('enemy-table',b,{changed:()=>changed++});popup.destroy();
  await a.set('enemy-table',['hp','name']);await flush();await flush();assert.equal(changed,0);
  const state=createColumnOrder('enemy-table',b);h.fail=true;state.move(columns,'position','hp');await state.settled;h.fail=false;
  await a.set('enemy-table',['name','position','hp']);await flush();await flush();
  assert.deepEqual(keys(state),['position','hp','name']);assert.equal(state.persisted,false);
  state.destroy();a.close();b.close();assert.equal(h.ports.size,0);
});
test('one broken view listener cannot turn a committed preference write into a failure or block its peers',async()=>{
  const h=harness(),events=[];
  const a=createColumnPreferences(h.request,(event)=>events.push(event),{channel:h.channel(),id:'a',target:null});
  await a.load();let updates=0;
  const broken=()=>{throw Error('detached view failed');},healthy=()=>updates++;
  const off=a.subscribe('enemy-table',broken),other=a.subscribe('enemy-table',healthy);
  await a.set('enemy-table',['hp','name']);assert.equal(updates,1);assert.equal(h.posts.length,1);
  assert.deepEqual(events,['ui.action_failed']);off();other();a.close();
});
test('remote invalidation waits for a local write queued before its await continuation',async()=>{
  const h=harness();let release=null;
  const a=store(h,'a'),b=store(h,'b',async body=>{if(body)await new Promise(resolve=>release=resolve);return h.request(body);});
  await a.load();await b.load();const state=createColumnOrder('enemy-table',b);const reads=h.reads;
  h.afterPost=data=>{if(data.sender==='a'){h.afterPost=null;state.move(columns,'position','name');}};
  await a.set('enemy-table',['hp','name','position']);await until(()=>release!==null);
  assert.equal(h.reads,reads,'no stale GET starts ahead of the newly queued write');
  release();await state.settled;await until(()=>a.get('enemy-table')?.[0]==='position');
  assert.deepEqual(keys(state),['position','name','hp']);state.destroy();a.close();b.close();
});
test('a late window listens during its initial GET and never installs an older response over a confirmed edit',async()=>{
  const h=harness(),a=store(h,'a');await a.load();let first=true,release=null;
  const b=createColumnPreferences(async body=>{
    const value=await h.request(body);
    if(!body&&first){first=false;await new Promise(resolve=>release=resolve);}
    return value;
  },()=>{},{id:'b',target:null,channelFactory:()=>h.channel()});
  const loading=b.load();await until(()=>release!==null);
  await a.set('enemy-table',['hp','name','position']);await flush();release();await loading;
  const mini=createColumnOrder('enemy-table',b);assert.deepEqual(keys(mini),['hp','name','position']);
  mini.destroy();a.close();b.close();
});
