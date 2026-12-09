import assert from 'node:assert/strict';
import test from 'node:test';
import {battleTopic, currentChoices, currentRoguelike, resolveItemIcon, roguelikeBattlePayload,
  roguelikeResourceRows} from '../../src/renderer/features/roguelike/workspace.mjs';
import {withOperatorPortraits} from '../../src/renderer/features/roguelike/formation.mjs';

test('the resource bar appends themed rows, distinguishing zero, unavailable and conditional values', () => {
  const action = {key:'actionPoints',label:'行动力',iconId:'hud-action-points'};
  const scrap = {key:'scrapBox',label:'零件箱',iconId:'hud-scrap-box',maxKey:'scrapLimit'};
  const live = {topicId:'rogue_6',resources:{life:8,lifeMax:8,shield:0,gold:10,actionPoints:0,scrapBox:9,scrapLimit:10},
    extraResources:[action,scrap]};
  const rows = roguelikeResourceRows(live);
  assert.deepEqual(rows.map(({label,text}) => [label,text]), [
    ['目标生命','8'],['护盾','0'],['希望','—'],['源石锭','10'],['行动力','0'],['零件箱','9/10'],
  ]);
  assert.equal(rows.at(-1).icon,'hud-scrap-box');
  for (const [resources, expected] of [
    [{life:6,lifeMax:0}, '6'],
    [{life:0,lifeMax:8}, '0'],
    [{lifeMax:8}, '—'],
  ]) {
    assert.equal(roguelikeResourceRows({...live,resources}).find(row => row.key === 'life').text, expected);
  }
  assert.deepEqual(roguelikeResourceRows({...live,resources:{scrapBox:0}}).slice(-2).map(row => row.text),['—','0/—']);
  assert.equal(roguelikeResourceRows({...live,extraResources:[]}).some(row => row.key === 'actionPoints'),false);
});

test('held and catalog relic variants prefer their own art and share only their matching base relic art', () => {
  const baseId = 'rogue_6_relic_legacy_22';
  const base = {name:'精选兽肉罐头', type:'RELIC', iconId:'meat-tin'};
  const items = {[baseId]:base};
  const icons = new Set([base.iconId, 'dedicated-art']);
  const hasIcon = key => icons.has(key);
  for (const [suffix, grade] of Object.entries({a:'α', b:'β', c:'γ'})) {
    const id = baseId + '_' + suffix;
    const row = {type:'RELIC', name:base.name + '-' + grade, iconId:id};
    assert.equal(resolveItemIcon({...row, id}, items, hasIcon), base.iconId);
    assert.equal(resolveItemIcon({...row, itemId:id}, items, hasIcon), base.iconId);
    assert.equal(resolveItemIcon({...row, id, itemIconGroupId:'dedicated-art'}, items, hasIcon), 'dedicated-art');
    assert.equal(resolveItemIcon({...row, id, name:'另一件藏品'}, items, hasIcon), undefined);
    assert.equal(resolveItemIcon({...row, id, type:'SCRAP'}, items, hasIcon), undefined);
    assert.equal(resolveItemIcon({...row, id}, {}, hasIcon), undefined);
  }
});

test('a form can use its own registered built-in promotion portrait when its default portrait is missing', () => {
  const base = 'char_002_amiya', medic = 'char_1037_amiya3', guard = 'char_1001_amiya2';
  const catalog = {units:{
    [base]:{portrait:base,profession:'CASTER'},
    [medic]:{portrait:null,profession:'MEDIC'},
    [guard]:{portrait:null,profession:'WARRIOR'},
  }};
  const result = withOperatorPortraits(catalog, [
    {category:'operators',gameId:medic + '_2',path:`images/operators/${medic}_2.png`},
    {category:'operators',gameId:guard + '_2',path:'images/operators/char_002_amiya_2.png'},
  ]);
  assert.deepEqual(result.units[medic], {portrait:medic + '_2',profession:'MEDIC'});
  assert.equal(result.units[base],catalog.units[base]);
  assert.equal(result.units[guard],catalog.units[guard]);
  assert.equal(catalog.units[medic].portrait,null);
});

test('the shared PC battle topic only resolves a verified integrated strategies level', () => {
  const stage = {stage:{levelId:'Obt/Roguelike/ro6/level_rogue6_1-1'},
    meta:{captureSource:'pc',collectionState:'current'}};
  assert.equal(battleTopic('pc', stage), 'rogue_6');
  assert.equal(battleTopic('emulator', stage), null);
  assert.equal(battleTopic('pc', {...stage, meta:{...stage.meta,collectionState:'unavailable'}}), null);
  assert.equal(battleTopic('pc', {...stage, stage:{levelId:'Obt/Main/level_main_01-02'}}), null);
});

test('the PC roguelike summary accepts an aggregate only for its verified battle and policy', () => {
  const meta = {sessionId:'fight', policyGeneration:3, collectionState:'current'};
  const stage = {stage:{levelId:'Obt/Roguelike/RO6/level_rogue6_d-1'}, meta:{...meta,captureSource:'pc'}};
  const aggregate = {meta, runtime:{currentCost:20}};
  assert.equal(roguelikeBattlePayload('stage_global',aggregate,stage,'fight'), aggregate);
  assert.equal(roguelikeBattlePayload('stage_global',aggregate,stage,'old-fight'), undefined);
  assert.equal(roguelikeBattlePayload('stage_global',{...aggregate,meta:{...meta,policyGeneration:2}},stage,'fight'), undefined);
  assert.equal(roguelikeBattlePayload('stage_global',{...aggregate,meta:{...meta,captureSource:'emulator'}},stage,'fight'), undefined);
  assert.equal(roguelikeBattlePayload('stage_global',aggregate,{...stage,stage:{levelId:'Obt/Main/level_main_01-02'}},'fight'), undefined);
  assert.equal(roguelikeBattlePayload('enemies',aggregate,stage,'fight'), undefined);
});

test('event rendering uses game text, current order and confirmed locked state', () => {
  const catalog = {choices:{a:{title:'提请引烛',description:'选择一名干员',lockedCoverDesc:'（当前目标生命值大于等于2时可选）'},
    b:{title:'原始标题',description:'原始说明'}, hidden:{title:'隐藏的选项'}}};
  const event = {stepId:'event/2',options:[{choiceId:'b',description:'消耗4源石锭，获得1件随机加工品',locked:false},
    {choiceId:'hidden',visible:false},{choiceId:'a',locked:true},{choiceId:'unknown'}]};
  assert.deepEqual(currentChoices(event,catalog).map(({title,explanation,locked}) => [title,explanation,locked]), [
    ['原始标题','消耗4源石锭，获得1件随机加工品',false],
    ['提请引烛','（当前目标生命值大于等于2时可选）',true],
  ]);
  assert.deepEqual(currentChoices({options:event.options},catalog), []);
  assert.deepEqual(currentChoices({stepId:'event/3',options:[]},catalog), []);
});

test('an unavailable snapshot or a different source cannot retain the previous exploration', () => {
  const snapshot = {topicId:'rogue_6',runId:'run/1',meta:{captureSource:'pc',collectionState:'current'}};
  assert.equal(currentRoguelike('pc',snapshot),snapshot);
  assert.equal(currentRoguelike('emulator',snapshot),null);
  assert.equal(currentRoguelike('pc',{...snapshot,meta:{...snapshot.meta,collectionState:'unavailable'}}),null);
  assert.equal(currentRoguelike('pc',{...snapshot,runId:null}),null);
});
