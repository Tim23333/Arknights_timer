import test from 'node:test';
import assert from 'node:assert/strict';
import {levelFromBattle, levelFromNode, levelFromSimulatorNode, matchDeploymentBattle, matchDeploymentNode, nodePlacementVariant} from
  '../../src/renderer/features/deployment-planner/liveLevel.mjs';
import {boardFromLevel} from '../../src/renderer/features/deployment-planner/model.mjs';
import {spawnGroups} from '../../src/renderer/features/deployment-planner/routes.mjs';
import {matchStage} from '../../src/renderer/features/stage-simulator/stageMatch.mjs';

test('map matching uses the level path and disambiguates configurations by stage ID', () => {
  const levelId = 'level_rogue6_4-9', file = levelId + '.json';
  const stages = [{id:'a',file,levelId,row:0},{id:'b',file,levelId,row:1}];
  const battle = {levelId:'Obt/Roguelike/RO6/' + levelId};
  assert.equal(matchStage(stages,battle),null);
  assert.equal(matchStage(stages,{...battle,stageId:'b'}),stages[1]);
  assert.equal(matchStage(stages,{levelId:'unknown',stageId:'a'}),null);
});

test('battle deployment does not fall back to an alias with a different full terrain path', () => {
  const stage = {id:'ro6_n_4_9',aliases:['ro6_e_4_9'],path:'obt/roguelike/ro6/level_rogue6_4-9'};
  const replacement = {...stage,path:'obt/roguelike/ro6/levelreplacers/level_rogue6_4-9'};
  const battle = {stageId:'ro6_e_4_9',levelId:'Obt/Roguelike/RO6/LevelReplacers/level_rogue6_4-9.json'};
  assert.equal(matchDeploymentBattle([stage],battle),null);
  assert.equal(matchDeploymentBattle([stage,replacement],battle),replacement);
  assert.equal(matchDeploymentBattle([stage,replacement],{...battle,levelId:'level_rogue6_4-9'}),null);
  assert.equal(matchDeploymentBattle([stage],{...battle,levelId:'level_rogue6_4-9'}),stage);
});

test('deployment uses packaged cells before capture and joins routes only to matching live terrain', () => {
  const battle = {stageId:'ro6_n_4_9',levelId:'level_rogue6_4-9',stageName:'安魂节起义'};
  const config = {mapData:{map:[[1],[0]],tiles:[['road',0,0,null,1],['wall',1,1,null,2]]},
    routes:[{}],waves:[{fragments:[{actions:[{actionType:'SPAWN',key:'enemy'},{actionType:'ACTIVATE_PREDEFINED',key:'trap'}]}]}]};
  const packaged = levelFromBattle(battle,config);
  const board = boardFromLevel(packaged);
  assert.deepEqual(board.tiles.map(tile => [tile.row,tile.tileKey]),[[1,'wall'],[0,'road']]);
  assert.equal(levelFromBattle({...battle,board},config).waves[0].fragments[0].actions.length,1);
  board.tiles[0].tileKey = 'updated_tile';
  const current = levelFromBattle({...battle,board},config);
  assert.deepEqual(current.routes,[]);
  assert.equal(boardFromLevel(current).tiles[0].tileKey,'updated_tile');
});

test('focused nodes bind to the full replacement path and resource version', () => {
  const prefix = 'obt/roguelike/ro4/';
  const base = {id:'ro4_t_2',aliases:['ro4_e_t_2'],path:prefix + 'level_rogue4_t-2'};
  const replacement = {...base,path:prefix + 'levelreplacers/level_rogue4_t-2_r1'};
  const target = {stageId:'ro4_e_t_2', levelId:replacement.path.toUpperCase().replaceAll('/','\\') + '.json',
    variant:'elite'};
  assert.equal(matchDeploymentNode([base,replacement],target),replacement);
  assert.equal(matchDeploymentNode([base],target),null);
  assert.equal(matchDeploymentNode([replacement],{...target,levelId:'level_rogue4_t-2_r1'}),null);

  const action = (key,routeIndex,extra = {}) => ({key,routeIndex,count:1,...extra});
  const rune = (difficultyMask,key,params) => ({difficultyMask,key,
    blackboard:Object.entries(params).map(([key,valueStr]) => ({key,valueStr}))});
  const record = {stage:replacement,snapshotId:'pack',hard:null,routes:[{},{}],extraRoutes:[{}],runes:[
    rune('FOUR_STAR','level_enemy_replace',{key:'enemy',value:'elite-enemy'}),
    rune('NORMAL','level_hidden_group_enable',{key:'ordinary'}),
    rune('FOUR_STAR','level_hidden_group_enable',{key:'emergency'}),
    rune('ALL','level_hidden_group_enable',{key:'blocked'}),
    rune('FOUR_STAR','level_hidden_group_disable',{key:'blocked'}),
  ],waves:[{fragments:[{actions:[action('enemy',0),action('normal-only',1,{hiddenGroup:'ordinary'}),
    action('elite-only',1,{hiddenGroup:'emergency'}),action('blocked',0,{hiddenGroup:'blocked'}),
    action('relic-candidate',0,{hiddenGroup:'relic'}),action('random',1,{randomSpawnGroupKey:'one'})]}]}],
    branches:{event:[{actions:[action('event-enemy',0)]}]}};
  assert.equal(levelFromNode(target,{...record,stage:base},'pack'),null);
  assert.equal(levelFromNode(target,record,'another-pack'),null);
  const exact = levelFromNode(target,record,'pack');
  assert.equal(nodePlacementVariant(exact,target.variant),'hard');
  assert.equal(exact.routes,record.routes);
  assert.equal(exact.extraRoutes,record.extraRoutes);
  const actions = level => spawnGroups(level).map(({key,route,candidate}) => [key,route,candidate]);
  assert.deepEqual(actions(exact),[
    ['elite-enemy','normal:0',false],['elite-only','normal:1',false],['relic-candidate','normal:0',true],
    ['random','normal:1',true],['event-enemy','extra:0',true],
  ]);
  assert.deepEqual(actions(levelFromNode({...target,variant:'normal'},record,'pack')),[
    ['enemy','normal:0',false],['normal-only','normal:1',false],['blocked','normal:0',false],
    ['relic-candidate','normal:0',true],['random','normal:1',true],['event-enemy','extra:0',true],
  ]);
  assert.equal(record.waves[0].fragments[0].actions[0].key,'enemy');
});

test('simulator-only nodes use their matching wave variant and keep a board when it is unavailable', () => {
  const target = {levelId:'obt/roguelike/ro2/level_rogue2_2-4',variant:'elite'};
  const config = {mapData:{map:[[0]],tiles:[['road',0,0,null,1]]},routes:[{}],
    NORMAL:{groupKey:'peace'},ELITE:{groupKey:'raid'},elite_mods:[],
    elite_runes:{enemy_replace:{base:'elite'}},waves:[{fragments:[{actions:[
      {actionType:'SPAWN',key:'base',routeIndex:0,count:1},
      {actionType:'SPAWN',key:'ordinary',routeIndex:0,count:1,hiddenGroup:'peace'},
      {actionType:'SPAWN',key:'emergency',routeIndex:0,count:1,hiddenGroup:'raid'},
    ]}]}]};
  const level = levelFromSimulatorNode(target,{snapshotId:'pack',config});
  assert.deepEqual(spawnGroups(level).map(row => row.key),['elite','emergency']);
  const unknown = levelFromSimulatorNode(target,{snapshotId:'pack',config:{...config,ELITE:undefined}});
  assert.equal(unknown.snapshotId,'pack');
  assert.deepEqual(unknown.map,level.map);
  assert.deepEqual(spawnGroups(unknown),[]);
});
