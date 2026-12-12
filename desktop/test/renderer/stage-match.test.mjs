import {test} from 'node:test';
import assert from 'node:assert/strict';
import {hasRoguelikePlayback, hasRoguelikePreview, matchRoguelikeStage, matchStage, roguelikeBaseTarget, stageAssetRoot, stageQuery,
  supportsRoguelikeStage} from '../../src/renderer/features/stage-simulator/stageMatch.mjs';

const selected = {
  id:'ro6_n_3_4', file:'level_rogue6_3-4.json', row:0, levelId:'level_rogue6_3-4',
  levelPath:'obt/roguelike/ro6/level_rogue6_3-4', stageIds:['ro6_n_3_4','ro6_e_3_4'],
};
const target = {
  stageId:'ro6_e_3_4', levelId:'Obt/Roguelike/RO6/level_rogue6_3-4.json', topicId:'rogue_6', variant:'elite',
};

test('node follow requires the exact catalogue path and stage identity', () => {
  assert.equal(matchRoguelikeStage([selected],target),selected);
  assert.equal(matchRoguelikeStage([selected],{...target,levelId:'Roguelike/RO6/level_rogue6_3-4'}),selected);
  assert.equal(matchRoguelikeStage([selected],{...target,levelId:'level_rogue6_3-4'}),null);
  assert.equal(matchRoguelikeStage([selected],{...target,levelId:'obt/roguelike/ro6/levelreplacers/level_rogue6_3-4'}),null);
  assert.equal(matchRoguelikeStage([selected],{...target,topicId:'rogue_4'}),null);
  assert.equal(matchRoguelikeStage([selected],{...target,stageId:'unrelated'}),null);
  assert.equal(matchRoguelikeStage([selected,{...selected,row:1}],target),null);
});

test('battle following never substitutes a different known path with the same basename', () => {
  const different = {...selected,levelPath:'obt/roguelike/ro6/levelreplacers/level_rogue6_3-4',row:1};
  const legacy = {...selected,levelPath:undefined,row:2};
  const battle = {...target,stageId:selected.id,conditions:{configuration:`${different.file}:${different.row}`}};
  assert.equal(matchStage([different],battle),null);
  assert.equal(matchStage([different,legacy,selected],battle),selected);
  assert.equal(matchStage([different,legacy],battle),legacy);
});

test('base playback matches known alternate paths without crossing stage, theme, or variant', () => {
  const replacement = {...target,levelId:'Obt/Roguelike/RO6/LevelReplacers/level_rogue6_3-4_r2'};
  const base = roguelikeBaseTarget(replacement);
  assert.equal(base.variant,'elite');
  assert.equal(matchRoguelikeStage([selected],base),selected);
  assert.equal(matchRoguelikeStage([selected],roguelikeBaseTarget({...replacement,stageId:'ro6_e_2_1'})),null);
  assert.equal(roguelikeBaseTarget({...replacement,topicId:'rogue_5'}),null);
  assert.equal(roguelikeBaseTarget({...replacement,levelId:'Obt/Roguelike/RO6/DLC2/level_rogue6_3-4_dlc1'}),null);
  const dlc = {...target,levelId:'Obt/Roguelike/RO6/DLC1/level_rogue6_3-4_dlc1',stageId:'ro6_e_3_4_dlc1'};
  assert.equal(matchRoguelikeStage([selected],roguelikeBaseTarget(dlc)),selected);
  assert.equal(roguelikeBaseTarget(target),null);
});

test('detail identity and runnable variant are checked separately', () => {
  const config = {id:selected.id,levelId:selected.levelId, mapData:{map:[[0]]}, waves:[{}],NORMAL:{},ELITE:{}};
  const detail = {selection:selected,config,snapshotId:'version-a'};
  assert.equal(supportsRoguelikeStage(detail,target,selected,'version-a'),true);
  assert.equal(supportsRoguelikeStage(detail,target,selected,'version-b'),false);
  assert.equal(supportsRoguelikeStage({...detail,config:{...config,id:'other'}},target,selected,'version-a'),false);
  assert.equal(hasRoguelikePlayback(detail,target),false);
  assert.equal(hasRoguelikePlayback(detail,{...target,variant:'normal'}),true);
  assert.equal(hasRoguelikePlayback({...detail,config:{...config,elite_mods:{}}},target),true);
  const previewOnly = {...detail,config:{...config,previewOnly:true,elite_mods:{}}};
  assert.equal(hasRoguelikePreview(previewOnly,target),true);
  assert.equal(hasRoguelikePlayback(previewOnly,target),false);
  assert.equal(stageQuery('x.json:0','v1'),'/stage?id=x.json%3A0&snapshot=v1');
  assert.equal(stageAssetRoot('v1'),'/api/stage-simulator/asset/snapshot/v1/');
});

test('the standalone choice resolves a duplicate only when resource data proves equivalence', () => {
  const primary = {...selected,canonicalSelector:'level_rogue6_3-4.json:0'};
  const grouped = {...primary,row:1,file:'another-group.json'};
  assert.equal(matchRoguelikeStage([grouped,primary],target),primary);
  assert.equal(matchRoguelikeStage([grouped,{...primary,canonicalSelector:undefined}],target),null);
});
