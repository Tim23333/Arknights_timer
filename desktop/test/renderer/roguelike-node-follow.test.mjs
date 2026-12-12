import assert from 'node:assert/strict';
import test from 'node:test';
import {nodeFollowTarget, selectRoguelikeFollowSource} from '../../src/renderer/features/roguelike/nodeFollow.mjs';

const generation = 8;
const battle = {
  stageId:'ro4_e_t_2', levelId:'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_t-2_r1',
  stageName:'信号灯', variant:'elite',
};
const node = {zoneId:'zone_3', nodeId:'node-21', depth:5, index:1, floor:3, battle};
const sample = {
  captureEngines:{source:'pc'},
  roguelike:{runId:'run-a', topicId:'rogue_4', difficulty:15, floor:3, selectedNode:node,
    meta:{captureSource:'pc', collectionState:'current', policyGeneration:generation, sessionOrigin:'pc-a'}},
};
const withRun = change => ({...sample, roguelike:{...sample.roguelike, ...change}});

test('node followers use full replacement paths and the confirmed variant', () => {
  const target = nodeFollowTarget(sample,generation);
  assert.deepEqual([target.stageId,target.levelId,target.variant], [battle.stageId,battle.levelId,'elite']);
  assert.equal(target.inputs.variant,'elite');
  assert.equal(target.inputs.floor,3);
  assert.equal(nodeFollowTarget(withRun({meta:{...sample.roguelike.meta,sourceFrame:420}}),generation).key,target.key);
  assert.notEqual(nodeFollowTarget(withRun({selectedNode:{...node,nodeId:'rerolled'}}),generation).key,target.key);
  assert.notEqual(nodeFollowTarget(withRun({runId:'run-b'}),generation).key,target.key);
});

test('only a verified, revealed or confirmed PC target can open a map', () => {
  assert.equal(nodeFollowTarget(sample,generation + 1),null);
  assert.equal(nodeFollowTarget(withRun({selectedNode:null}),generation),null);
  assert.equal(nodeFollowTarget(withRun({selectedNode:{...node,battle:{...battle,levelId:'level_rogue4_t-2'}}}),generation),null);
  assert.equal(nodeFollowTarget(withRun({selectedNode:{...node,battle:{...battle,levelId:battle.levelId.replace('/RO4/','/RO5/')}}}),generation),null);
  assert.equal(nodeFollowTarget(withRun({unavailableSections:['selectedNode']}),generation),null);
  assert.equal(nodeFollowTarget(withRun({unavailableSections:['pendingBattle']}),generation),null);
  assert.equal(nodeFollowTarget(withRun({event:{stepId:'choice-3'}}),generation),null);
  const pending = {...battle,stageId:'ro4_e_t_8',stageName:'玩具的报复',nodeId:'pending-1',zoneId:'zone_3'};
  assert.equal(nodeFollowTarget(withRun({pendingBattle:pending,event:{stepId:'choice-3'}}),generation).stageName,'玩具的报复');
  const confirmed = {...node,nodeId:pending.nodeId,battle:pending,effects:[{id:'capsule-b'}]};
  assert.deepEqual(nodeFollowTarget(withRun({pendingBattle:pending,selectedNode:confirmed}),generation).inputs.effects,['capsule-b']);
});

test('live battle, local node and recap are distinct following sources', () => {
  const active = {stage:{meta:{sessionId:'fight'}}};
  const recap = {stage:{meta:{sessionId:'fight'}}};
  const next = nodeFollowTarget(sample,generation);
  assert.deepEqual(selectRoguelikeFollowSource(active,next,null),{battleData:active,nodeTarget:null,reviewing:false});
  assert.deepEqual(selectRoguelikeFollowSource(active,next,recap),{battleData:null,nodeTarget:next,reviewing:false});
  assert.deepEqual(selectRoguelikeFollowSource(null,null,recap),{battleData:recap,nodeTarget:null,reviewing:true});
});
