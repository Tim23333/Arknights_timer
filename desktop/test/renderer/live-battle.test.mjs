import assert from 'node:assert/strict';
import {test} from 'node:test';
import {liveBattleView} from '../../src/renderer/features/general/liveBattle.mjs';

const levelId = 'level_rogue5_b-10';
const sessionId = 'pc-battle-7';
const generation = 4;
const policy = {generation};
const configuration = 'level_rogue5_b-10.json:0';
const resVersion = '20261123.01';

function fixture() {
  function current(sourceFrame) {
    return {captureSource:'pc', collectionState:'current', sessionId, policyGeneration:generation, sourceFrame};
  }
  const ally = {id:'local-1', kind:'ally', entityKind:'character',
    charId:'char_002_amiya', grid:{row:1,col:0}, x:0, y:1};
  const enemy = {id:'enemy-2', kind:'enemy', enemyId:'enemy_1024_mortar',
    position:{x:1.5,y:0.5}, x:1.5, y:0.5};
  const board = {available:true, rows:2, cols:2, layer:'base', revision:'terrain-5',
    tiles:[
      {row:1,col:0,tileKey:'tile_road'}, {row:1,col:1,tileKey:'tile_road'},
      {row:0,col:0,tileKey:'tile_road'}, {row:0,col:1,tileKey:'tile_road'},
    ],
    markers:[ally,enemy], unplaced:[],
    sources:{
      map:{state:'static', sourceFrame:16, active:true},
      allyLayout:{state:'current', sourceFrame:18, active:true},
      enemyLayout:{state:'current', sourceFrame:18, active:true},
    },
  };
  const data = {
    captureEngines:{source:'pc'},
    stage:{meta:current(16), stage:{levelId}, squad:[{charId:'char_002_amiya', level:60, phase:2}]},
    stage_map:{meta:current(16), map:{rows:2, cols:2, revision:board.revision}},
    stage_units:{meta:current(18), allyLayout:[ally], enemyLayout:[enemy]},
    stage_global:{meta:current(18), waves:{currentWave:{index:0, ordinal:1, totalConfigured:3}},
      fieldStates:{'stage_global.currentWave':{collectionState:'current', generation, sourceFrame:18}}},
    stage_enemy_preview:{meta:current(16), levelId, resVersion, configuration,
      routes:[{id:'normal:0',points:[{row:0,col:0},{row:0,col:1}]}],
      context:{topicId:'rogue_5', variant:'normal', floor:1, difficulty:3, relics:[], effects:[], modifiers:[]}},
    clock:{meta:current(19), battleTime:12.75},
  };
  return {data, board};
}

test('joins current live parts for one PC battle and leaves input snapshots intact', () => {
  const {data, board} = fixture();
  const input = structuredClone({data, board});
  const view = liveBattleView(data, policy, board);
  assert.ok(view.key);
  assert.equal(view.source, 'pc');
  assert.equal(view.sessionId, sessionId);
  assert.equal(view.levelId, levelId);
  assert.deepEqual(view.squad, data.stage.squad);
  assert.equal(view.board.revision, board.revision);
  assert.deepEqual(view.board.markers, board.markers);
  assert.equal(view.time, 12.75);
  assert.deepEqual(view.wave, data.stage_global.waves.currentWave);
  assert.deepEqual(view.routes, data.stage_enemy_preview.routes);
  assert.deepEqual(view.conditions, {context:data.stage_enemy_preview.context, configuration, resVersion});
  assert.deepEqual({data, board}, input);
});

test('drops live follow when the stage loses current source, session or policy evidence', () => {
  for (const change of [
    {collectionState:'last_known'}, {collectionState:'unavailable'},
    {captureSource:'emulator'}, {sessionId:''}, {policyGeneration:generation - 1},
  ]) {
    const {data, board} = fixture();
    Object.assign(data.stage.meta, change);
    assert.equal(liveBattleView(data, policy, board), null);
  }
  const {data, board} = fixture();
  data.captureEngines.source = 'emulator';
  assert.equal(liveBattleView(data, policy, board), null);
});

test('the follow key survives a new frame and changes for a new battle on the same level', () => {
  const {data, board} = fixture();
  const {key} = liveBattleView(data, policy, board);
  data.stage.meta.sourceFrame += 1;
  assert.equal(liveBattleView(data, policy, board).key, key);
  data.stage.meta.sessionId = 'pc-battle-8';
  const next = liveBattleView(data, policy, board);
  assert.notEqual(next.key, key);
  assert.equal(next.levelId, levelId);
  assert.equal(next.sessionId, 'pc-battle-8');
  assert.equal(next.board?.available ?? false, false);
  assert.equal(next.conditions ?? null, null);
  assert.equal(next.time ?? null, null);
  assert.equal(next.wave ?? null, null);
  assert.deepEqual(next.routes, []);
});

test('never joins a board from another session or generation, or a retained map', () => {
  for (const change of [{sessionId:'earlier'}, {policyGeneration:generation - 1},
    {collectionState:'last_known'}]) {
    const {data, board} = fixture();
    Object.assign(data.stage_map.meta, change);
    const view = liveBattleView(data, policy, board);
    assert.equal(view?.board?.available ?? false, false);
  }
  const {data, board} = fixture();
  board.sources.map.state = 'last_known';
  assert.equal(liveBattleView(data, policy, board)?.board?.available ?? false, false);
});

test('does not show units retained or sampled under another session or policy', () => {
  for (const change of [{sessionId:'earlier'}, {policyGeneration:generation - 1},
    {collectionState:'last_known'}]) {
    const {data, board} = fixture();
    Object.assign(data.stage_units.meta, change);
    const view = liveBattleView(data, policy, board);
    assert.equal(view.levelId, levelId);
    assert.equal(view.board?.markers?.length ?? 0, 0);
  }
  const {data, board} = fixture();
  board.sources.allyLayout.state = 'last_known';
  assert.ok(!liveBattleView(data, policy, board).board?.markers?.some(marker => marker.kind === 'ally'));
});

test('only follows a current matching clock, preserving a known time of zero', () => {
  for (const change of [{sessionId:'earlier'}, {policyGeneration:generation - 1},
    {collectionState:'last_known'}, {collectionState:'unavailable'}]) {
    const {data, board} = fixture();
    Object.assign(data.clock.meta, change);
    assert.equal(liveBattleView(data, policy, board).time ?? null, null);
  }
  const {data, board} = fixture();
  data.clock.battleTime = 0;
  assert.equal(liveBattleView(data, policy, board).time, 0);
  data.clock.fieldStates = {'battle.gameTime':{collectionState:'current',sourceFrame:18}};
  assert.equal(liveBattleView(data, policy, board).time, null);
  data.clock.fieldStates['battle.gameTime'].sourceFrame = 19;
  assert.equal(liveBattleView(data, {...policy,fields:[{id:'battle.gameTime',collect:false}]}, board).time, null);
});

test('drops a wave when its own field evidence is stale', () => {
  for (const change of [{collectionState:'last_known'}, {generation:generation - 1}, {sourceFrame:null}]) {
    const {data, board} = fixture();
    Object.assign(data.stage_global.fieldStates['stage_global.currentWave'], change);
    const view = liveBattleView(data, policy, board);
    assert.equal(view.wave, null);
    assert.equal(view.time, 12.75);
  }
});

test('only follows conditions from the same current versioned stage configuration', () => {
  for (const meta of [{sessionId:'earlier'}, {policyGeneration:generation - 1},
    {collectionState:'last_known'}, {collectionState:'unavailable'}]) {
    const {data, board} = fixture();
    Object.assign(data.stage_enemy_preview.meta, meta);
    const view = liveBattleView(data, policy, board);
    assert.equal(view.conditions ?? null, null);
    assert.deepEqual(view.routes, []);
  }
  for (const change of [{levelId:'level_rogue5_b-9'}, {resVersion:''}, {configuration:''}, {context:null}]) {
    const {data, board} = fixture();
    Object.assign(data.stage_enemy_preview, change);
    assert.equal(liveBattleView(data, policy, board).conditions ?? null, null);
  }
});

test('keeps a known empty live squad distinct from a squad with no evidence', () => {
  const {data, board} = fixture();
  data.stage.squad = [];
  assert.deepEqual(liveBattleView(data, policy, board).squad, []);
  delete data.stage.squad;
  assert.equal(liveBattleView(data, policy, board).squad ?? null, null);
});
