import test from 'node:test';
import assert from 'node:assert/strict';
import {inventoryChessId, lineupEquipment, operatorEquipment, protocolBoardPresentation, protocolHandPresentation}
  from '../../src/renderer/features/garrison/inventory.mjs';
import {retainPreparation, shopForScene} from '../../src/renderer/features/garrison/preparation.mjs';
import {installGarrisonFixture} from './garrisonCatalogFixture.mjs';

installGarrisonFixture();

const stage = 'act3autochess_m05', mode = 'mode_multi_normal', seen = '2026-11-27T13:10:22+08:00';
const pack = {definition: (_stage, _mode, chessId) =>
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
  assert.deepEqual(operatorEquipment(piece,hand,stage,mode,pack),{text:worn,synced:true});
  assert.equal(operatorEquipment({...piece,seat:1},hand,stage,mode,pack).text,'装备未采集');
  assert.equal(operatorEquipment({...piece,equipment:[]},hand,stage,mode,pack).text,'未装备');
  const board = protocolBoardPresentation({seat:2, board:[{...item,x:4,y:2,direction:1}]},stage,mode,pack);
  assert.equal(lineupEquipment([piece],board,stage,mode,pack)[0].equipmentText,worn);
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
