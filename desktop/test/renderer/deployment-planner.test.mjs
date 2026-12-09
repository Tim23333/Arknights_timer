import {test} from 'node:test';
import assert from 'node:assert/strict';
import {canDeploy, cellKey, emptyPlan, place, sanitizePlan, summonIds, withdraw}
  from '../../src/renderer/features/deployment-planner/model.mjs';
import {applicableRules, fixedSetup, variantList}
  from '../../src/renderer/features/deployment-planner/levelRules.mjs';
import {heatmap, routeWindow} from '../../src/renderer/features/deployment-planner/routes.mjs';

const ranged = {row:0,col:0,buildableType:'RANGED'};
const melee = {row:0,col:1,buildableType:1};
const skills = [['a',0,'token_air'],['b',1,'token_ground']];
const context = {
  catalog:{units:{caster:{position:'RANGED',skills,tokens:['token_air','token_ground']},
    token_air:{position:'RANGED'},token_ground:{position:'MELEE'}}},
  squad:{caster:{phase:2,skill:'b',level:7}},
  tiles:new Map([ranged,melee].map(tile => [cellKey(tile),tile])),
  fixed:new Set(),excluded:new Set(),cards:new Map(),
};

test('placement permissions apply to imports, token ownership, and each cell', () => {
  const parent = {unit:'caster'};
  const token = {unit:'token_ground',owner:'caster'};
  assert.equal(canDeploy(context,emptyPlan(),parent,melee),false);
  assert.equal(canDeploy(context,emptyPlan(),token,melee),false);
  assert.equal(canDeploy(context,emptyPlan(),{unit:'constructor'},{...melee,buildableType:'ALL'}),false);
  const withParent = place(context,emptyPlan(),parent,ranged,0);
  assert.deepEqual(summonIds(context.catalog.units.caster,context.squad.caster),['token_ground']);
  const plan = place(context,withParent,token,melee,2);
  assert.equal(plan.placements.length,2);
  assert.deepEqual(sanitizePlan(context,{...plan,placements:[...plan.placements].reverse()}),plan);
  assert.equal(withdraw(plan,plan.placements[0]).placements.length,0);
});

test('challenge runes toggle fixed units and optional random placement uses explicit cells', () => {
  const normal = {fixed:[{unit:'device',alias:'device-a',row:0,col:0,facing:0}], cards:[]};
  const level = {normal,hard:null,
    runes:[{difficultyMask:'FOUR_STAR',key:'level_predefines_enable',blackboard:[{key:'device-a',value:0}]}],
    optionalRunes:{random:[{key:'level_predefine_tokens_random_spawn_on_tile',
      blackboard:[{key:'tile',valueStr:'tile_stone'},{key:'token_key',valueStr:'device-b'}]}]}};
  const optional = new Set(['random']);
  const tiles = [{...melee,tileKey:'tile_stone'}];
  assert.deepEqual(variantList(level),['normal','hard']);
  assert.deepEqual(fixedSetup(level,'hard',applicableRules(level,'hard',optional),{},tiles).fixed,[]);
  assert.deepEqual(fixedSetup(level,'hard',applicableRules(level,'hard',optional),{0:'0:1'},tiles).fixed,
    [{row:0,col:1,direction:0,unit:'device-b'}]);
});

test('route time includes the last spawn and heatmap covers the middle of a smoothed segment', () => {
  const groups = [{route:'normal:0',time:5,count:3,interval:3,first:1,last:3}];
  assert.deepEqual(routeWindow(groups,{mode:'time',from:10,to:12}),groups);
  const overlay = heatmap([{id:'normal:0',segments:[[{row:0,col:0},{row:0,col:3}]]}],groups);
  assert.equal(overlay.get('0:1').text,'3');
});
