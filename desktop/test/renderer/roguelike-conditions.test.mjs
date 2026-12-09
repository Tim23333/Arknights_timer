import assert from 'node:assert/strict';
import test from 'node:test';
import {conditionNodeKey, conditionReadScope, conditionRunVerification, conditionScope, resolveConditions, resolveNodeConditions} from '../../src/renderer/features/roguelike/conditionsModel.mjs';
import {createRunConditionStore} from '../../src/renderer/features/roguelike/conditionsStore.mjs';

const levelId = 'Obt/Roguelike/RO6/level_rogue6_2-5';
const meta = {captureSource:'pc', collectionState:'current', policyGeneration:2};
const data = (runId, sessionId, node = '坐标 (1, 2)') => ({captureEngines:{source:'pc'},
  roguelike:{topicId:'rogue_6', runId, settingsRunId:'stable-id', difficulty:5, floor:2,
    currentNode:{name:node}, items:[{type:'RELIC',itemId:'rogue_6_relic_1',count:1}], meta},
  stage:{meta:{...meta,sessionId},stage:{levelId}},
});
const saved = {run:{difficulty:8,relics:[{id:'rogue_6_relic_1',count:0}]},
  node:{variant:'elite',effects:['rogue_6_weather_1'],floor:4,gold:30}};

function legacyStorage(rows = new Map()) {
  return {get length() {return rows.size;},key:index => [...rows.keys()][index],
    getItem:key => rows.get(key) ?? null,removeItem:key => rows.delete(key)};
}

test('same run restores verified settings while node overrides remain at the original node', async () => {
  const original = conditionScope(data('old-reader','battle-a'),2);
  const request = async (kind, op, value, options) => {
    assert.equal(kind,'roguelike');
    assert.equal(op,'read');
    assert.equal(value,undefined);
    assert.equal(options.scope.generation,2);
    return {revision:6,migrationComplete:true,data:{run:saved.run,nodes:{[original.nodeKey]:saved.node}}};
  };
  const store = createRunConditionStore({storage:legacyStorage,request});
  const second = conditionScope(data('new-reader','battle-b'),2);
  assert.deepEqual((await store.read(second)).settings,saved);
  const otherNode = conditionScope(data('new-reader','battle-c','坐标 (2, 2)'),2);
  assert.deepEqual((await store.read(otherNode)).settings,{run:saved.run,node:{}});
});

test('an unbound run saves in memory without sending a persistent request', async () => {
  const scope = {...conditionScope(data('reader','battle-a'),2),storageId:undefined};
  const store = createRunConditionStore({storage:assert.fail,request:assert.fail});
  const prior = await store.read(scope);
  assert.equal(prior.durable,false);
  await store.write(scope,saved,prior);
  assert.deepEqual((await store.read(scope)).settings,saved);
  assert.deepEqual((await store.read({...scope,runId:'different-run'})).settings,{run:{},node:{}});
});

test('migration transfers only the verified legacy key and cleans after transaction confirmation', async () => {
  const scope = conditionScope(data('reader','battle-a'),2);
  const snapshot = {version:1,run:saved.run,nodes:{[scope.nodeKey]:saved.node}};
  const old = new Map([['breeze.roguelike.conditions.v1.rogue_6.seed-key','{}'],
    [`breeze.roguelike.conditions.v1.rogue_6.${scope.storageId}`,JSON.stringify(snapshot)],['unrelated','{}']]);
  let fail = true;
  const store = createRunConditionStore({storage:() => legacyStorage(old),request:async (_kind,op,value) => {
    if (op === 'read') return {migrationComplete:false,data:null};
    assert.equal(op,'migrate');
    assert.deepEqual(value,snapshot);
    if (fail) throw new Error('磁盘写入失败');
    return {revision:9,migrationComplete:true,migrationApplied:true,data:snapshot};
  }});
  await assert.rejects(store.read(scope),/磁盘写入失败/);
  assert.equal(old.size,3);
  fail = false;
  assert.deepEqual((await store.read(scope)).settings,saved);
  assert.deepEqual([...old.keys()],['breeze.roguelike.conditions.v1.rogue_6.seed-key','unrelated']);
});

test('an earlier migration can be followed by migration of another verified run', async () => {
  const scope = conditionScope(data('reader','battle-a'),2);
  const key = `breeze.roguelike.conditions.v1.rogue_6.${scope.storageId}`;
  const snapshot = {version:1,run:saved.run,nodes:{[scope.nodeKey]:saved.node}};
  const old = new Map([[key,JSON.stringify(snapshot)]]);
  const store = createRunConditionStore({storage:() => legacyStorage(old),request:async (_kind,op,value) => {
    if (op === 'read') return {revision:0,migrationComplete:true,data:null};
    assert.equal(op,'migrate');
    assert.deepEqual(value,snapshot);
    return {revision:9,migrationComplete:true,migrationApplied:true,data:snapshot};
  }});
  assert.deepEqual((await store.read(scope)).settings,saved);
  assert.equal(old.has(key),false);
});

test('a refused migration never erases legacy conditions', async () => {
  const scope = conditionScope(data('reader','battle-a'),2);
  const key = `breeze.roguelike.conditions.v1.rogue_6.${scope.storageId}`;
  const old = new Map([[key,JSON.stringify({version:1,run:{difficulty:8},nodes:{}})]]);
  const store = createRunConditionStore({storage:() => legacyStorage(old),request:async (_kind,op) => {
    return {revision:0,migrationComplete:true,data:null,migrationApplied:op === 'migrate' ? false : undefined};
  }});
  assert.equal((await store.read(scope)).durable,true);
  assert.equal(old.has(key),true);
});

test('a server-verified collision uses temporary settings and written revisions are forwarded', async () => {
  const scope = conditionScope(data('reader','battle-a'),2);
  let ambiguous = false;
  const store = createRunConditionStore({storage:legacyStorage,request:async (_kind,op,value,options) => {
    if (op === 'read') return {revision:5,migrationComplete:true,data:ambiguous ? {ambiguous} : null};
    assert.equal(op,'write');
    assert.equal(options.revision,5);
    assert.equal(value.nodeKey,scope.nodeKey);
    return {revision:6,migrationComplete:true,data:{run:saved.run,nodes:{[scope.nodeKey]:saved.node}}};
  }});
  const prior = await store.read(scope);
  assert.deepEqual((await store.write(scope,saved,prior)).settings,saved);
  ambiguous = true;
  const collision = await store.read(scope);
  assert.equal(collision.durable,false);
  assert.deepEqual((await store.write(scope,saved,collision)).settings,saved);
});

test('a confirmed same-second collision can be forwarded before a new battle begins', async () => {
  const scene = data('reader','battle-a');
  const collision = {...scene,stage:null,roguelike:{...scene.roguelike,settingsRunAmbiguous:true}};
  assert.equal(conditionScope(collision,2),null);
  assert.equal(conditionRunVerification(collision,1),null);
  const store = createRunConditionStore({storage:assert.fail,request:async(_kind,op,_value,options) => {
    assert.equal(op,'verify');
    assert.deepEqual(options.scope,{generation:2,topic:'rogue_6',storageId:'stable-id',runId:'reader',sessionId:undefined});
  }});
  await store.verify(conditionRunVerification(collision,2));
});

test('conditions overlay the verified ingredients by ID and leave source objects untouched', () => {
  const scope = conditionScope(data('reader','battle-a'),2);
  const result = resolveConditions(scope,saved);
  assert.equal(result.difficulty,8);
  assert.equal(result.floor,4);
  assert.equal(result.variant,'elite');
  assert.deepEqual(result.relics,[]);
  assert.deepEqual(result.effects,['rogue_6_weather_1']);
  assert.deepEqual(scope.inputs.relics,[{id:'rogue_6_relic_1',count:1}]);
  assert.equal(conditionScope(data('reader','battle-a'),1),null);
});

test('following live suspends saved conditions without removing the manual draft', () => {
  const scope = conditionScope(data('reader','battle-a'),2);
  const follow = {...saved,run:{...saved.run,follow:true}};
  assert.equal(resolveConditions(scope,follow),scope.inputs);
  assert.equal(follow.run.difficulty,8);
  assert.equal(resolveConditions(scope,{...follow,run:{...follow.run,follow:false}}).difficulty,8);
});

test('out-of-battle following reads run conditions without migrating or using old coordinates', async () => {
  const scene = data('reader','battle-a');
  const scope = conditionScope(scene,2);
  const reading = conditionReadScope({...scene,stage:null},2);
  assert.equal(reading.storageId,'stable-id');
  assert.equal(conditionRunVerification(scene,2),null);
  const target = {...scope,topicId:scope.topic,zoneId:'zone-2',nodeId:'node-a',stageId:'ro6_n_5',
    variant:'normal',inputs:{...scope.inputs,variant:'normal'}};
  const exact = conditionNodeKey(target,target.stageId,levelId);
  const store = createRunConditionStore({storage:assert.fail,request:async (_kind,op) => {
    assert.equal(op,'read');
    return {migrationComplete:false,data:{run:saved.run,nodes:{[scope.nodeKey]:saved.node,[exact]:saved.node}}};
  }});
  const record = await store.readPreview(reading);
  assert.deepEqual(record.run,saved.run);
  assert.equal(resolveNodeConditions(target,record).floor,4);
  assert.equal(resolveNodeConditions({...target,nodeId:'node-b'},record).floor,2);
  assert.equal(resolveNodeConditions({...target,zoneId:'zone-3'},record).floor,2);
  assert.equal(resolveNodeConditions({...target,levelId:`${levelId}_replacement`},record).floor,2);
  assert.equal(resolveNodeConditions({...target,levelId:levelId.toUpperCase()},record).floor,4);
  assert.equal(resolveNodeConditions(target,record).variant,'normal');
});
