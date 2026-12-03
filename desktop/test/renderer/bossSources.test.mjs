import test from 'node:test';
import assert from 'node:assert/strict';
import {bossBoards,bossGroups,bossIdentities as identify} from '../../src/renderer/features/garrison/analytics/bossSources.mjs';
import {garrisonCatalogKey, installGarrisonFixture} from './garrisonCatalogFixture.mjs';

installGarrisonFixture();
const bossIdentities = (report, round) => identify({...report, capture:{garrisonCatalogKey, ...report.capture}}, round);

test('an archive from a different resource release does not resolve reused numeric chess IDs', () => {
  const report = {capture:{garrisonCatalogKey:'older', stageId:'act3autochess_m05', modeId:'mode_multi_normal'},
    rounds:{14:{protocol_pieces:[[1,50,221]]}}};
  assert.equal(identify(report,14).rank({player:1,identifier:221}),'棋子 #221');
  assert.equal(identify(report,14).attacker({player:1,attacker:50,source:1}),'干员实例 #50');
});

test('rank templates and hit instances resolve independently within the same round, seat and mode',()=>{
  const piece=(id,chessId,characterId)=>({id,chessId,characterId});
  const snapshot=(seat,round,items)=>({round,seat,modeId:'mode_multi_normal',lineup:{items}});
  const report={capture:{stageId:'act3autochess_m05'},shopHistory:{rows:[
    snapshot(4,14,[piece(114,'chess_char_5_22_b','char_618_acrbot'),piece(1312,'chess_char_6_16_a','char_4247_oxi')]),
    snapshot(2,13,[piece(114,'chess_char_3_26_a','char_4245_alga')])]}};
  const ids=bossIdentities(report,14);
  assert.equal(ids.rank({player:1,identifier:221}),'“暴躁铁皮”');
  assert.equal(ids.rank({player:4,identifier:250}),'塔露拉');
  assert.equal(ids.rank({player:1,identifier:250}),'棋子 #250');
  assert.equal(ids.attacker({player:4,attacker:114,source:1}),'“暴躁铁皮” #114');
  assert.equal(ids.attacker({player:2,attacker:114,source:1}),'干员实例 #114');
  assert.equal(ids.attacker({player:4,attacker:114,source:2}),'法术／陷阱 #114');
  assert.equal(ids.attacker({player:4,attacker:221,source:1}),'干员实例 #221');
});

test('equal boards are shown once and instance totals retain individual zero-based action positions',()=>{
  const rank={player:4,identifier:221,damage:42};
  assert.equal(bossBoards({boss_official:[rank],boss_protocol_rank:[{...rank,source:'协议榜单'}]}).length,1);
  assert.equal(bossBoards({boss_official:[rank],boss_protocol_rank:[{...rank,damage:41}]}).length,2);
  const hit={player:4,attacker:1074,source:1,damage:345,sequence:72,ordinal:0};
  const groups=bossGroups([{...hit,ordinal:3},hit,{...hit,player:2}]);
  assert.equal(groups.length,2);
  assert.equal(groups[0].total,690);
  assert.deepEqual(groups[0].hits.map(h=>h.ordinal),[0,3]);
});

test('teammate hits use observed seat and instance through the selected round', () => {
  const report = {capture:{stageId:'act3autochess_m05'}, rounds:{
    13:{protocol_piece_mode:'mode_multi_normal', protocol_pieces:[[3,1188,221],[3,808,221]]},
    14:{protocol_piece_mode:'mode_multi_normal', protocol_pieces:[[2,1188,254],[3,808,-1],[3,981,250]]},
    15:{protocol_piece_mode:'mode_multi_normal', protocol_pieces:[[3,794,221]]},
  }};
  const names = bossIdentities(report,14);
  const label = (player, attacker) => names.attacker({player, attacker, source:1});
  assert.equal(label(3,1188),'“暴躁铁皮” #1188');
  assert.equal(label(2,1188),'奥尔佳 #1188');
  assert.equal(label(1,1188),'干员实例 #1188');
  assert.equal(label(3,808),'干员实例 #808');
  assert.equal(label(3,981),'干员实例 #981');
  assert.equal(label(3,794),'干员实例 #794');
});

test('same-round hand and earlier verified identity follow the exact instance across a later observation', () => {
  const chessId = 'chess_char_4_02_b';
  const piece = (id, seat, characterId) => ({id, seat, chessId, characterId});
  const snapshot = (round, seat, items) => ({round, seat, modeId:'mode_multi_normal', hand:{items}});
  const report = {capture:{stageId:'act3autochess_m05', modeId:'mode_multi_normal'}, shopHistory:{rows:[
    snapshot(13,1,[piece(324,1,'char_180_amgoat')]),
    snapshot(14,2,[piece(899,2,'char_180_amgoat'),piece(555,3,'char_180_amgoat')]),
    snapshot(15,3,[piece(555,3,'char_180_amgoat')]),
  ]}, rounds:{
    12:{protocol_pieces:[[1,324,8]]}, 13:{protocol_pieces:[[1,324,9]]},
    14:{protocol_pieces:[[1,324,9],[3,555,9],[4,324,9]]},
  }};
  const ids = bossIdentities(report,14);
  assert.equal(ids.attacker({player:1,attacker:324,source:1}),'艾雅法拉 #324');
  assert.equal(ids.rank({player:1,identifier:9}),'艾雅法拉');
  assert.equal(ids.rank({player:2,identifier:9}),'艾雅法拉');
  assert.equal(ids.attacker({player:2,attacker:555,source:1}),'干员实例 #555');
  assert.equal(ids.rank({player:3,identifier:9}),'棋子 #9');
  assert.equal(ids.rank({player:4,identifier:9}),'棋子 #9');
});

test('a disputed instance or a different template cannot carry an earlier operator name', () => {
  const report = {capture:{stageId:'act3autochess_m05',modeId:'mode_multi_normal'},shopHistory:{rows:[
    {round:13,seat:1,lineup:{items:[{id:50,chessId:'chess_char_4_02_b',characterId:'char_180_amgoat'}]}},
    {round:14,seat:2,hand:{items:[{id:50,chessId:'chess_char_4_02_b',characterId:'char_180_amgoat'}]}},
  ]},rounds:{14:{protocol_pieces:[[1,50,153],[2,50,-1]]}}};
  const ids = bossIdentities(report,14);
  for (const player of [1,2]) assert.equal(ids.attacker({player,attacker:50,source:1}),'干员实例 #50');
  assert.equal(ids.rank({player:2,identifier:9}),'棋子 #9');
});

test('opening squad names bind a ranked template and a hit instance to the owning seat only', () => {
  const type = 'chess_char_4_02_b';
  const report = {capture:{stageId:'act3autochess_m05',modeId:'mode_multi_normal',
    protocol_squad_names:[[1,type,'char_180_amgoat'],[2,type,'char_171_bldsk'],
      [3,type,'char_180_amgoat'],[3,type,'char_171_bldsk']]},
    rounds:{15:{protocol_pieces:[[1,324,9],[2,324,9],[3,555,9],[1,3240,8]]}}};
  const ids = bossIdentities(report,15);
  assert.equal(ids.rank({player:1,identifier:9}),'艾雅法拉');
  assert.equal(ids.rank({player:2,identifier:9}),'华法琳');
  assert.equal(ids.rank({player:3,identifier:9}),'棋子 #9');
  assert.equal(ids.attacker({player:1,attacker:324,source:1}),'艾雅法拉 #324');
  assert.equal(ids.attacker({player:2,attacker:324,source:1}),'华法琳 #324');
  assert.equal(ids.attacker({player:3,attacker:555,source:1}),'干员实例 #555');
  assert.equal(ids.attacker({player:1,attacker:3240,source:1}),'干员实例 #3240');
  assert.equal(ids.attacker({player:1,attacker:324,source:2}),'法术／陷阱 #324');
});

test('an actual substitute takes precedence over the opening squad, unknown substitutes stay unnamed', () => {
  const type = 'chess_char_4_02_b';
  const report = {capture:{stageId:'act3autochess_m05',modeId:'mode_multi_normal',
    protocol_squad_names:[[1,type,'char_180_amgoat']]},shopHistory:{rows:[
      {round:15,seat:1,lineup:{items:[
        {id:9,chessId:type,squadType:1,characterId:'char_171_bldsk'},
        {id:10,chessId:type,squadType:1},
      ]}},
    ]}};
  const ids = bossIdentities(report,15);
  assert.equal(ids.attacker({player:1,attacker:9,source:1}),'华法琳 #9');
  assert.equal(ids.attacker({player:1,attacker:10,source:1}),'干员实例 #10');
  assert.equal(ids.rank({player:1,identifier:9}),'棋子 #9');
});

test('a golden hit or rank can use the official normal slot of the same player', () => {
  const report = {capture:{stageId:'act3autochess_m05',modeId:'mode_multi_normal',protocol_squad_names:[
    [1,'chess_char_4_02_a','char_171_bldsk'],[2,'chess_char_4_02_a','char_180_amgoat'],
    [3,'chess_char_5_diy6_a','char_171_bldsk'],
  ]},rounds:{15:{protocol_pieces:[[1,324,9],[3,632,303]]}}};
  const ids = bossIdentities(report,15);
  assert.equal(ids.rank({player:1,identifier:9}),'华法琳');
  assert.equal(ids.rank({player:2,identifier:9}),'艾雅法拉');
  assert.equal(ids.rank({player:3,identifier:303}),'华法琳');
  assert.equal(ids.attacker({player:1,attacker:324,source:1}),'华法琳 #324');
  assert.equal(ids.attacker({player:3,attacker:632,source:1}),'华法琳 #632');
  assert.equal(ids.rank({player:1,identifier:303}),'棋子 #303');
  const mismatch = {...report, capture:{...report.capture, protocol_squad_names:[
    ...report.capture.protocol_squad_names, [1,'chess_char_4_02_b','char_180_amgoat'],
  ]}};
  assert.equal(bossIdentities(mismatch,15).rank({player:1,identifier:9}),'棋子 #9');
});
