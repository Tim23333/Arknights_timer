import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {createEnemyMiniPublisher,createEnemyMiniReceiver} from '../../src/renderer/shared/api/enemyMiniRelay.mjs';

function harness(){
  let time=0,snapshots=0;const ports=new Set(),ticks=new Set();
  const timers={setInterval:fn=>(ticks.add(fn),fn),clearInterval:fn=>ticks.delete(fn)};
  function channel(){const port={onmessage:null,postMessage(data){if(!ports.has(port))return;if(data.type==='snapshot')snapshots++;for(const peer of [...ports])if(peer!==port)peer.onmessage?.({data:structuredClone(data)});},close(){ports.delete(port);}};ports.add(port);return port;}
  return {channel,timers,now:()=>time,ports,ticks,get snapshots(){return snapshots;},advance(ms){time+=ms;for(const fn of [...ticks])fn();}};
}
const sample=frame=>({payload:{meta:{sessionId:'s',policyGeneration:0,sourceFrame:frame,collectionState:'current'},items:[{id:'e',hp:0}]},columns:[{key:'hp'}],policy:{generation:0,fields:[]},precision:2,connected:true});

test('mini relay has no network or capture transport',async()=>{
  const text=await readFile(new URL('../../src/renderer/shared/api/enemyMiniRelay.mjs',import.meta.url),'utf8');
  assert.doesNotMatch(text,/fetch\(|EventSource|WebSocket|\/api\/stream\//);
});
test('no receiver means no snapshot construction/cloning; late receiver gets accepted evidence',()=>{
  const h=harness();let reads=0,current=sample(0);const seen=[];
  const publisher=createEnemyMiniPublisher({channel:h.channel(),id:'main',timers:h.timers,now:h.now,readSnapshot:()=>{reads++;return current;}});
  assert.equal(publisher.publish(),false);h.advance(1000);assert.equal(reads,0);assert.equal(h.snapshots,0);
  const receiver=createEnemyMiniReceiver({channel:h.channel(),id:'mini',timers:h.timers,now:h.now,onChange:value=>seen.push(value)});
  assert.equal(reads,1);assert.equal(seen.at(-1).snapshot.payload.meta.sourceFrame,0);
  current=sample(101);assert.equal(publisher.publish(),true);
  assert.equal(seen.at(-1).snapshot.payload.meta.sourceFrame,101);
  const before=h.snapshots;h.advance(1000);h.advance(1000);assert.equal(h.snapshots,before,'presence must not clone paused payloads');
  receiver.close();assert.equal(publisher.publish(),false);publisher.close();
  assert.equal(h.ports.size,0);assert.equal(h.ticks.size,0);
});
test('source loss marks exact original frame last known and replacement source resumes',()=>{
  const h=harness(),seen=[];const publisher=createEnemyMiniPublisher({channel:h.channel(),id:'a',timers:h.timers,now:h.now,readSnapshot:()=>sample(10)});
  const receiver=createEnemyMiniReceiver({channel:h.channel(),id:'mini',timers:h.timers,now:h.now,onChange:value=>seen.push(value)});
  publisher.publish({...sample(11),connected:false});assert.equal(seen.at(-1).connected,false);
  publisher.close();assert.equal(seen.at(-1).status,'lost');assert.equal(seen.at(-1).snapshot.payload.meta.sourceFrame,11);
  const next=createEnemyMiniPublisher({channel:h.channel(),id:'b',timers:h.timers,now:h.now,readSnapshot:()=>sample(0)});
  h.advance(1000);assert.equal(seen.at(-1).sender,'b');assert.equal(seen.at(-1).snapshot.payload.meta.sourceFrame,0);
  next.close();receiver.close();assert.equal(h.ticks.size,0);
});
test('receiver lease expires after crash and multiple sources never alternate',()=>{
  const h=harness(),seen=[];const a=createEnemyMiniPublisher({channel:h.channel(),id:'a',timers:h.timers,now:h.now,readSnapshot:()=>sample(100)});
  const port=h.channel();const receiver=createEnemyMiniReceiver({channel:port,id:'mini',timers:h.timers,now:h.now,onChange:value=>seen.push(value)});
  const b=createEnemyMiniPublisher({channel:h.channel(),id:'b',timers:h.timers,now:h.now,readSnapshot:()=>sample(1)});
  b.publish();assert.equal(seen.at(-1).sender,'a');
  port.close();h.advance(6000);assert.equal(a.publish(),false);assert.equal(b.publish(),false);
  a.close();b.close();receiver.close();assert.equal(h.ticks.size,0);
});
test('killed publisher times out without advancing sampled values and malformed messages are ignored',()=>{
  const h=harness(),seen=[];const port=h.channel();
  const publisher=createEnemyMiniPublisher({channel:port,id:'main',timers:h.timers,now:h.now,readSnapshot:()=>sample(19)});
  const receiver=createEnemyMiniReceiver({channel:h.channel(),id:'mini',timers:h.timers,now:h.now,onChange:value=>seen.push(value)});
  const rogue=h.channel();rogue.postMessage({type:'snapshot',sender:'bad',snapshot:{payload:[]}});
  assert.equal(seen.at(-1).sender,'main');
  port.close();h.advance(6000);assert.equal(seen.at(-1).status,'lost');assert.equal(seen.at(-1).snapshot.payload.meta.sourceFrame,19);
  receiver.close();publisher.close();rogue.close();
});
test('competing preexisting publishers keep the chosen owner lease and route detail only to it',()=>{
  const h=harness(),seen=[],details=[];
  const a=createEnemyMiniPublisher({channel:h.channel(),id:'a',timers:h.timers,now:h.now,readSnapshot:()=>sample(10),onDetail:id=>details.push(['a',id])});
  const b=createEnemyMiniPublisher({channel:h.channel(),id:'b',timers:h.timers,now:h.now,readSnapshot:()=>sample(1),onDetail:id=>details.push(['b',id])});
  const receiver=createEnemyMiniReceiver({channel:h.channel(),id:'mini',timers:h.timers,now:h.now,onChange:value=>seen.push(value)});
  assert.equal(seen.at(-1).sender,'a');assert.equal(a.publish(sample(20)),true);assert.equal(seen.at(-1).snapshot.payload.meta.sourceFrame,20);
  assert.equal(receiver.requestDetail('e'),true);assert.deepEqual(details,[['a','e']]);
  receiver.close();assert.equal(receiver.requestDetail('e'),false);a.close();b.close();
});
