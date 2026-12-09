import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createBattleRecap} from '../../src/renderer/features/roguelike/battleRecap.mjs';

const levelId = 'Obt/Roguelike/RO6/level_rogue6_4-9';
const meta = {sessionId:'battle-1',sessionOrigin:'pc-reader',policyGeneration:3,captureSource:'pc',
  collectionState:'current',sourceFrame:41};
const field = {generation:3,collectionState:'current',sourceFrame:41};
const engines = {source:'pc'};
const stage = {meta,stage:{levelId},squad:[{charId:'char_a'}]};
const map = {meta,map:{rows:1,cols:1,tiles:[[{tileKey:'tile_floor'}]]},fieldStates:{'stage_global.map':field}};
const units = {meta,allyLayout:[{id:'ally'}],enemyLayout:[],fieldStates:{
  'stage_global.allyLayout':field,'stage_global.enemyLayout':field}};
const enemy = {meta,levelId,enemies:[{key:'enemy'}]};
const live = {captureEngines:engines,stage,stage_map:map,stage_units:units,stage_enemy_preview:enemy};
const idle = {captureEngines:engines,stage:{meta:{...meta,sessionId:'between',collectionState:'unavailable',
  sourceFrame:null,code:'CAPTURE.NOT_IN_MATCH'}}};

test('only a battle observed in this renderer can leave a recap, with original domain frames', () => {
  const recap = createBattleRecap();
  assert.equal(recap.update(idle,3,true),null);
  assert.equal(recap.update(live,3,true),null);
  const invalid = {...field,collectionState:'unavailable',sourceFrame:null};
  recap.update({...live,stage:{...stage,squad:null},stage_units:{...units,allyLayout:null,
    fieldStates:{...units.fieldStates,'stage_global.allyLayout':invalid}},stage_enemy_preview:{meta:invalid}},3,true);
  const saved = recap.update(idle,3,true);
  assert.equal(saved.stage.squad,stage.squad);
  assert.equal(saved.stage_map,map);
  assert.equal(saved.stage_enemy_preview,enemy);
  assert.equal(saved.stage_units.allyLayout,units.allyLayout);
  assert.equal(saved.stage_units.fieldStates['stage_global.allyLayout'].sourceFrame,41);
  assert.equal(recap.update(idle,3,true),saved);
});

test('a successful empty layout supersedes deployments, and the next battle has its own recap', () => {
  const recap = createBattleRecap();
  recap.update(live,3,true);
  recap.update({...live,stage_units:{...units,allyLayout:[]}},3,true);
  assert.deepEqual(recap.update(idle,3,true).stage_units.allyLayout,[]);
  const next = {...live,stage:{meta:{...meta,sessionId:'battle-2'},stage:{levelId},squad:[]}};
  assert.equal(recap.update(next,3,true),null);
  const saved = recap.update(idle,3,true);
  assert.equal(saved.stage.meta.sessionId,'battle-2');
  assert.equal(saved.stage_map,undefined);
  assert.equal(saved.stage_enemy_preview,undefined);
  assert.equal(saved.stage_units?.allyLayout,undefined);
});

test('the first scoped rollover event suffices, even before the new stage or clock', () => {
  const recap = createBattleRecap();
  recap.update(live,3,true);
  const saved = recap.update({captureEngines:engines,enemy_fast:{meta:{...meta,sessionId:'between'}}},3,true);
  assert.equal(saved.stage,stage);
  assert.equal(recap.update(idle,3,true),saved);
});

test('terminal cleanup cannot overwrite the last in-battle deployments', () => {
  const recap = createBattleRecap();
  recap.update(live,3,true);
  const terminal = {...live,stage_global:{meta,runtime:{state:'END'}},stage_units:{...units,allyLayout:[]}};
  const saved = recap.update(terminal,3,true);
  assert.equal(saved.stage_units.allyLayout,units.allyLayout);
  assert.equal(recap.update({...terminal,stage_global:null},3,true),saved);
});

test('temporary read and connection failures keep the previous presentation until a fresh sample', () => {
  const recap = createBattleRecap();
  recap.update(live,3,true);
  const saved = recap.update({...live,stage:{meta:{...meta,collectionState:'unavailable',code:'CAPTURE.READ_FAILED'}}},3,true);
  assert.equal(saved.stage,stage);
  assert.equal(recap.update({captureEngines:engines},3,false),saved);
  assert.equal(recap.update(live,3,true),null);
});

test('scope changes discard retained data', () => {
  for (const reset of [
    r => r.update(idle,4,true), r => r.update(idle,4,false),
    r => r.update({...idle,captureEngines:{source:'emulator'}},3,true),
    r => r.update({...idle,roguelike:{meta,runId:'another-run'}},3,true),
  ]) {
    const recap = createBattleRecap();
    recap.update({...live,roguelike:{meta,runId:'first-run'}},3,true);
    assert.ok(recap.update(idle,3,true));
    assert.equal(reset(recap),null);
    assert.equal(recap.update(idle,3,true),null);
  }
});
