import test from 'node:test';
import assert from 'node:assert/strict';
import {createEnemyMiniProjection,createEnemyMiniExpiry} from '../../src/renderer/features/general/mini.mjs';

const policy={generation:0,fields:[{id:'enemy.hp',collect:true,display:true},{id:'enemy.name',collect:true,display:true}]};
const columns=[{key:'name',label:'名称'},{key:'hp',label:'血量'},{key:'detail',label:'详情'}];
function snapshot(frame,state='current',hp='10/20'){
  return {payload:{meta:{sessionId:'s',policyGeneration:0,sourceFrame:frame,collectionState:'current'},items:[{id:'e',lifecycle:'active',columns:{name:'敌人',hp},fieldStates:{'enemy.hp':{collectionState:state,sourceFrame:state==='current'?frame:null},'enemy.name':{collectionState:'static',sourceFrame:null}}}]},columns,policy,precision:2,connected:true};
}
const accept=(model,value,status='shared',sender='main')=>model.accept({snapshot:value,status,sender,connected:status==='shared'&&value.connected});
const hp=view=>view.cell(view.rows[0],view.columns.find(column=>column.key==='hp'),0);

test('late mini seeds last valid field text and original frame from matching main projection',()=>{
  const model=createEnemyMiniProjection(),current=snapshot(101,'unavailable','不可用');
  current.projectionMeta=snapshot(100).payload.meta;current.projectionPrecision=2;
  current.retainedRows=snapshot(100).payload.items;
  current.retainedCells={e:{hp:{text:'10/20',freshness:'current',sourceFrame:100},name:{text:'敌人',freshness:'static',sourceFrame:null}}};
  const view=accept(model,current);
  assert.equal(hp(view).text,'10/20');assert.equal(hp(view).freshness,'last_known');assert.equal(hp(view).sourceFrame,100);
  assert.equal(view.columns.some(column=>column.key==='detail'),false);
});
test('accepted snapshots update evidence before rAF coalescing and older main view never overwrites it',()=>{
  const model=createEnemyMiniProjection();accept(model,snapshot(100));accept(model,snapshot(101,'current','9/20'));
  const failed=snapshot(102,'unavailable','不可用');failed.projectionMeta=snapshot(100).payload.meta;failed.projectionPrecision=2;
  failed.retainedCells={e:{hp:{text:'10/20',freshness:'current',sourceFrame:100}}};
  const view=accept(model,failed);assert.equal(hp(view).text,'9/20');assert.equal(hp(view).sourceFrame,101);
  const lost=accept(model,failed,'lost');assert.equal(hp(lost).freshness,'last_known');assert.equal(hp(lost).sourceFrame,101);
});
test('foreign session/generation/precision or stopped source cannot seed another scope',()=>{
  for(const change of ['session','generation','precision','stop','disabled']){
    const model=createEnemyMiniProjection(),current=snapshot(101,'unavailable','不可用');
    current.projectionMeta={...snapshot(100).payload.meta};current.projectionPrecision=2;
    current.retainedCells={e:{hp:{text:'old',freshness:'current',sourceFrame:100}}};
    if(change==='session')current.projectionMeta.sessionId='other';
    if(change==='generation')current.projectionMeta.policyGeneration=1;
    if(change==='precision')current.projectionPrecision=3;
    if(change==='stop')current.payload.meta.reason='source_stopped';
    if(change==='disabled')current.policy={...policy,fields:policy.fields.map(field=>({...field,collect:false}))};
    const view=accept(model,current);assert.ok(!view.rows.length||hp(view).text!=='old',change);
  }
});
test('whole failed batch restores retained topology and stop/session changes clear ownership',()=>{
  const model=createEnemyMiniProjection(),current=snapshot(101);
  current.payload={meta:{...current.payload.meta,collectionState:'unavailable'},items:[]};
  current.projectionMeta=snapshot(100).payload.meta;current.projectionPrecision=2;
  current.retainedRows=[{...snapshot(100).payload.items[0],lifecycle:'departed'}];
  current.retainedCells={e:{hp:{text:'10/20',freshness:'last_known',sourceFrame:99}}};
  let view=accept(model,current);assert.equal(view.rows[0].lifecycle,'departed');assert.equal(hp(view).sourceFrame,99);
  view=accept(model,{...current,payload:{meta:{...current.payload.meta,reason:'source_stopped'},items:[]}});assert.equal(view.rows.length,0);
  view=accept(model,snapshot(0,'unavailable','不可用'),'shared','replacement');assert.equal(hp(view).text,'不可用');
});
test('explicitly expired retained evidence is not revived and a deadline clears seeded history',()=>{
  const current=snapshot(101,'unavailable','不可用');
  current.projectionMeta=snapshot(100).payload.meta;current.projectionPrecision=2;
  current.retainedCells={e:{hp:{text:'old',freshness:'current',sourceFrame:0}}};
  for(const deadline of [0,-1]){
    const model=createEnemyMiniProjection();const view=accept(model,{...current,expiresInMs:deadline});
    assert.equal(hp(view).text,'不可用');
  }
  const model=createEnemyMiniProjection();let view=accept(model,{...current,expiresInMs:10});
  assert.equal(hp(view).sourceFrame,0);view=model.expire();assert.equal(hp(view).text,'不可用');
});
test('transport loss never renews the remaining retention deadline',()=>{
  const pending=new Map();let time=0,expired=0;
  const timers={setTimeout(fn,delay){pending.set(fn,time+delay);return fn;},clearTimeout:fn=>pending.delete(fn)};
  const expiry=createEnemyMiniExpiry({timers,expire:()=>expired++});const accepted={};
  expiry.update(accepted,100);time=90;expiry.update(accepted,100);
  time=101;for(const [fn,deadline] of pending)if(deadline<=time)fn();
  assert.equal(expired,1);expiry.close();assert.equal(pending.size,0);
});
