import test from 'node:test';
import assert from 'node:assert/strict';
import {inventoryChessId, lineupEquipment, operatorEquipment, protocolBoardPresentation, protocolHandPresentation}
  from '../../src/renderer/features/garrison/inventory.mjs';
import {battleForDisplay, combatEnemySample, enemyPatchForBattle, handForScene, retainPreparation, shopForScene} from '../../src/renderer/features/garrison/preparation.mjs';

test('fast enemies can lead the scene clock and cannot cross a scope or replace a later scene sample', () => {
  const scope = {captureSessionId:'match', stageId:'stage', round:3, phase:4, selfSeat:2, observedSeatCode:2, _clockEpoch:7};
  const scene = {...scope, status:'active', meta:{captureMode:'enhanced'}, battleClock:{sourceFrame:11},
    battleEnemies:{sourceFrame:11,items:[{id:'old'}]}};
  const patch = {...scope, latestKnownFrame:21, battleEnemies:{sourceFrame:20,items:[]},
    fieldStates:{battleEnemies:{sourceFrame:20,collectionState:'current'}}};
  assert.equal(enemyPatchForBattle(scene,patch),patch);
  const merged = {...scene,enemyRevision:3,battleEnemies:patch.battleEnemies};
  assert.equal(enemyPatchForBattle(merged,{...patch,enemyRevision:3}),null);
  assert.ok(enemyPatchForBattle(merged,{...patch,enemyRevision:4}));
  for (const change of [{round:4},{phase:5},{selfSeat:3},{observedSeatCode:3},{_clockEpoch:8},
    {captureSessionId:'next'},{stageId:'next'}]) {
    assert.equal(enemyPatchForBattle(scene,{...patch,...change}),null);
  }
  for (const change of [{status:'old'}, {meta:{captureMode:'safe'}}, {battleEnemies:{sourceFrame:22,items:[]}}]) {
    assert.equal(enemyPatchForBattle({...scene,...change},patch),null);
  }
  assert.equal(enemyPatchForBattle(scene,{...patch,latestKnownFrame:10}),null);
  assert.equal(enemyPatchForBattle(scene,{...patch,battleEnemies:null,
    fieldStates:{battleEnemies:{collectionState:'unavailable'}}})?.latestKnownFrame,21);
  const fast = combatEnemySample(null,{...scene,...patch,battleClock:{sourceFrame:21}},true);
  const held = combatEnemySample(fast,scene);
  assert.equal(held.sample.sourceFrame,20);
  assert.equal(held.record.collectionState,'last_known');
  assert.equal(combatEnemySample(held,{...scene,round:4}).sample.sourceFrame,11);
  const newBoard = {...scene,enemyGeneration:2};
  assert.equal(enemyPatchForBattle(newBoard,{...patch,enemyGeneration:1}),null);
  assert.equal(combatEnemySample(held,{...newBoard,battleEnemies:undefined}),undefined);
});

test('interruption presents the archived hand and shelf at the original frame until the next session', () => {
  const hand = [{id: 2, equipment: ['item']}];
  const record = {collectionState: 'current', sourceFrame: 814};
  const last = {captureSessionId: 'match-A', finished: false, round: 4, phase: 3, selfSeat: 1,
    observedSeatCode: 1, chessState: {hand}, shop: {items: [], coin: 0},
    fieldStates: {shop: record, chessState: record, map: {collectionState: 'unavailable'}}};
  const checkpoint = battleForDisplay({status: 'waiting', lastBattle: last});
  assert.equal(checkpoint.status, 'old');
  assert.deepEqual(checkpoint.fieldStates.shop, {collectionState: 'last_known', sourceFrame: 814});
  assert.equal(checkpoint.fieldStates.map.collectionState, 'unavailable');
  assert.equal(shopForScene(checkpoint).coin, 0);
  assert.equal(handForScene(checkpoint), hand);
  assert.equal(last.fieldStates.shop.collectionState, 'current');
  const next = {status: 'active', captureSessionId: 'match-B', lastBattle: last};
  assert.equal(battleForDisplay(next), next);
  const ended = {status: 'waiting', lastBattle: {...last, finished: true}};
  assert.equal(battleForDisplay(ended), ended);
});

test('a combat reconnect displays the recorded PC hand even with an empty protocol inventory', () => {
  const held = [{id:3,chessId:'chess_char_test',equipment:['chess_item_test']}];
  const wire = {hand:[]};
  const combat = {selfSeat:2,phase:4};
  assert.equal(handForScene(combat,held,wire),held);
  assert.equal(handForScene({...combat,selfSeat:null},held,wire),undefined);
  assert.equal(handForScene({...combat,phase:3},held,wire),undefined);
  assert.deepEqual(handForScene({...combat,chessState:{hand:[]},fieldStates:{chessState:{collectionState:'current'}}},held,wire),[]);
});

test('combat drops hold their source frame and valid empty samples replace held enemies', () => {
  const scope = {status:'active',captureSessionId:'s',selfSeat:2,observedSeatCode:2,stageId:'a',round:3,phase:4,_clockEpoch:1};
  const data = {...scope,fieldStates:{battleEnemies:{collectionState:'current',sourceFrame:17}},
    battleEnemies:{sourceFrame:17,items:[{id:'enemy'}]}};
  const current = combatEnemySample(undefined,data);
  const gap = {...scope,battleClock:{sourceFrame:28},fieldStates:{battleEnemies:{collectionState:'unavailable'}}};
  const held = combatEnemySample(current,gap);
  assert.equal(held.record.collectionState,'last_known');
  assert.equal(held.sample,current.sample);
  assert.equal(held.record.sourceFrame,17);
  for (const change of [{round:4},{phase:5},{observedSeatCode:3},{captureSessionId:'other'},
    {_clockEpoch:2},{battleClock:{sourceFrame:0}},{fieldStates:{battleEnemies:{collectionState:'not_collected'}}}]) {
    assert.equal(combatEnemySample(held,{...gap,...change}),undefined);
  }
  assert.deepEqual(combatEnemySample(held,{...data,battleEnemies:{sourceFrame:34,items:[]}}).sample.items,[]);
});

test('legacy samples can be displayed without an epoch but cannot be retained on loss', () => {
  const data = {status:'active', captureSessionId:'s', phase:4, selfSeat:2, observedSeatCode:2,
    fieldStates:{battleEnemies:{collectionState:'current',sourceFrame:29}},
    battleEnemies:{sourceFrame:29,items:[{id:'unit'}]}};
  const accepted = combatEnemySample(undefined,data);
  assert.equal(accepted?.sample,data.battleEnemies);
  for (const state of ['unavailable','not_collected','disabled']) {
    assert.equal(combatEnemySample(accepted,{...data,fieldStates:{battleEnemies:{collectionState:state}}}),undefined);
  }
});

test('a preparation shelf survives a transient failure only in its original sampling scope', () => {
  const data = {status:'active',captureSessionId:'a',stageId:'stage',modeId:'mode',phase:3,round:4,
    selfSeat:1,observedSeatCode:1,meta:{captureMode:'enhanced'},shop:{items:[],coin:0},
    fieldStates:{shop:{collectionState:'current'}}};
  const first = retainPreparation(undefined,data);
  const gap = {...data,shop:undefined,fieldStates:{shop:{collectionState:'unavailable'}}};
  assert.equal(retainPreparation(first,gap).commerce.shop,data.shop);
  for (const changed of [{round:5},{phase:2},{stageId:'next-stage'},{observedSeatCode:2},{selfSeat:2},
    {captureSessionId:'b'},{meta:{captureMode:'safe'}},{fieldStates:{shop:{collectionState:'not_collected'}}}]) {
    assert.equal(retainPreparation(first,{...gap,...changed}).commerce.shop,undefined);
  }
  const empty = {items:[],coin:7};
  assert.equal(retainPreparation(first,{...data,shop:empty}).commerce.shop,empty);
});
import {installGarrisonFixture} from './garrisonCatalogFixture.mjs';

installGarrisonFixture();

const stage = 'act3autochess_m05', mode = 'mode_multi_normal', seen = '2026-11-27T13:10:22+08:00';
const pack = {image: key => key === 'trap_icon' ? '/fixture/gear.webp' : '',
  definition: (_stage, _mode, chessId) =>
    chessId === 'chess_item_3_03_e_a' ? {name:'测试装备', iconId:'trap_icon'} : null};
const card = (id, kind, templateId, slot, extra) => ({id, kind, templateId, slot, ...extra});
const view = (hand, squads) => protocolHandPresentation({seat:2,hand,observedAt:seen,unplacedCount:1},stage,mode,pack,squads);

test('template identifiers use their item category and exact season/mode tables', () => {
  assert.equal(inventoryChessId(stage,mode,'equipment',310),'chess_item_3_03_e_a');
  assert.equal(inventoryChessId(stage,mode,'operator',310),null);
  assert.equal(inventoryChessId(stage,'mode_training_2','equipment',274),'chess_item_3_04_e_a');
  assert.equal(inventoryChessId(stage,mode,'operator',220),'chess_char_5_22_a');
  assert.equal(inventoryChessId('other',mode,'equipment',310),null);
  assert.equal(inventoryChessId(stage,'other','operator',220),null);
});

test('the same seat resolves a golden operator, independent items and attached equipment are distinct', () => {
  const squads=[[1,'chess_char_4_02_a','char_180_amgoat'],[2,'chess_char_4_02_a','char_171_bldsk']];
  const state=view([card(22,'operator',9,0,{equipmentTemplates:[310,8000]}),
    card(8,'equipment',310,1), card(9,'trap',8000,2)],squads);
  assert.equal(state.observedAt,seen);
  assert.equal(state.unplacedCount,1);
  assert.deepEqual(state.items.map(i=>i.label), ['华法琳','测试装备','陷阱 #8000']);
  assert.equal(state.items[0].portrait,'char_171_bldsk');
  assert.equal(state.items[0].equipmentText,'装备：测试装备、装备 #8000');
  assert.deepEqual(state.items[0].equipmentItems, [{name:'测试装备',src:'/fixture/gear.webp'}, {name:'装备 #8000',src:''}]);
  assert.equal(state.items[1].portrait,'trap_icon');
  for (const item of state.items.slice(1)) assert.equal(Object.hasOwn(item,'equipmentText'),false);
  const actual=view([card(22,'operator',9,0,{characterId:'char_180_amgoat',equipmentTemplates:[]})],squads).items[0];
  assert.equal(actual.label,'艾雅法拉');
  assert.equal(actual.equipmentText,'未装备');
  assert.equal(view([card(25,'operator',220,0)]).items[0].label,'“暴躁铁皮”');
  assert.equal(view([card(25,'operator',220,0)]).items[0].equipmentText,'装备未采集');
});

test('unknown observations, empty hands and unplaced items remain distinguishable', () => {
  assert.equal(protocolHandPresentation(null,stage,mode,pack),null);
  assert.equal(view(undefined),null);
  assert.equal(view([card(8,'equipment',310,2),card(9,'trap',8000,2)]),null);
  assert.deepEqual(view([]), {items:[],observedAt:seen,unplacedCount:1});
  assert.deepEqual(protocolHandPresentation({seat:2,hand:[]},stage,mode,pack),
    {items:[],observedAt:null,unplacedCount:null});
  assert.equal(view([card(9,'equipment',8000,1)]).items[0].label,'装备 #8000');
});

test('duplicate deployed operators keep their own equipment, independent of tile order', () => {
  const board = [{id:4, kind:'operator', templateId:220, x:1, y:2, direction:0, equipmentTemplates:[310]},
    {id:5, kind:'operator', templateId:220, x:2, y:2, direction:1, equipmentTemplates:[]}];
  const source = protocolBoardPresentation({seat:2, board},stage,mode,pack);
  const row = id => ({id, chessId:'chess_char_5_22_a'});
  const result = lineupEquipment([row(5), row(4), row(6), {...row(4),chessId:'other'}],source,stage,mode,pack);
  assert.deepEqual(result.map(item => item.equipmentText), ['未装备','装备：测试装备','装备未采集','装备未采集']);
  assert.deepEqual(result.map(item => item.equipmentFromPreparation), [true,true,false,false]);
  assert.equal(lineupEquipment([{...row(4),equipment:[]}],source,stage,mode,pack)[0].equipmentText, '未装备');
  assert.equal(lineupEquipment([{...row(4),seat:3}],source,stage,mode,pack)[0].equipmentText, '装备未采集');
  assert.equal(lineupEquipment(undefined,source,stage,mode,pack)[0].name,'“暴躁铁皮”');
  assert.equal(protocolBoardPresentation({seat:2, board:[...board,board[0]]},stage,mode,pack),null);
  assert.equal(protocolBoardPresentation({seat:2},stage,mode,pack),null);
});

test('a held operator keeps the same equipment when deployed; older hand samples never imply empty slots', () => {
  const item = card(31,'operator',220,2,{equipmentTemplates:[310,310]});
  const hand = view([item]).items[0];
  const piece = {id:31,seat:2,chessId:hand.chessId};
  const worn = '装备：测试装备、测试装备';
  const icons = [{name:'测试装备',src:'/fixture/gear.webp'}, {name:'测试装备',src:'/fixture/gear.webp'}];
  assert.deepEqual(operatorEquipment(piece,hand,stage,mode,pack),{text:worn,items:icons,synced:true});
  assert.deepEqual(operatorEquipment({...piece,equipment:['chess_item_3_03_e_a','chess_item_3_03_e_a']},
    hand,stage,mode,pack),{text:worn,items:icons,synced:false});
  assert.equal(operatorEquipment({...piece,seat:1},hand,stage,mode,pack).text,'装备未采集');
  assert.equal(operatorEquipment({...piece,equipment:[]},hand,stage,mode,pack).text,'未装备');
  const board = protocolBoardPresentation({seat:2, board:[{...item,x:4,y:2,direction:1}]},stage,mode,pack);
  assert.equal(lineupEquipment([piece],board,stage,mode,pack)[0].equipmentText,worn);
  assert.deepEqual(lineupEquipment([piece],board,stage,mode,pack)[0].equipmentItems,icons);
  assert.equal(operatorEquipment(piece,undefined,stage,mode,pack).text,'装备未采集');
});

test('equipment survives the transition to combat only in its local round and match', () => {
  const inventory = {source:'protocol_preparation',session:'match',seat:2,round:8,phase:2,hand:[],board:[]};
  const preparing = {status:'active',captureSessionId:'match',modeId:mode,stageId:stage,
    phase:2,round:8,selfSeat:2,observedSeatCode:2,preparationInventory:inventory};
  const cached = retainPreparation(undefined,preparing);
  const combat = {...preparing,phase:4,preparationInventory:undefined};
  assert.deepEqual(retainPreparation(cached,combat).inventory,inventory);
  for (const change of [{selfSeat:1},{round:9},{captureSessionId:'next'},{observedSeatCode:3},{status:'idle'}]) {
    assert.equal(retainPreparation(cached,{...combat,...change}).inventory,undefined);
  }
  assert.equal(retainPreparation(cached,{...preparing,preparationInventory:null}).inventory,undefined);
});

test('the shop displays only the shelf supplied for the local scene, including a confirmed empty shelf', () => {
  const data = {status:'active', captureSessionId:'match', selfSeat:2, round:8, phase:3,
    fieldStates:{shop:{collectionState:'current'}}};
  const shelf = {seat:2, round:8, phase:3, items:[{slotId:0}]};
  assert.equal(shopForScene({...data, shop:shelf}), shelf);
  assert.equal(shopForScene({...data, status:'old', fieldStates:{shop:{collectionState:'last_known'}}, shop:shelf}), shelf);
  const empty = {items:[]}; // Memory snapshots carry their scope in the enclosing scene.
  assert.equal(shopForScene({...data, shop:empty}), empty);
  for (const change of [{round:9}, {phase:4}, {selfSeat:1}, {selfSeat:null}, {status:'waiting'},
    {fieldStates:{shop:{collectionState:'unavailable'}}}, {shop:{...shelf,seat:null}}, {shop:null}, {shop:{level:2}}]) {
    assert.equal(shopForScene({...data, shop:shelf, ...change}), undefined);
  }
});
