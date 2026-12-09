import test from 'node:test';
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {bossIdentities} from '../../src/renderer/features/garrison/analytics/bossSources.mjs';
import {garrisonCatalogKey,installGarrisonFixture} from './garrisonCatalogFixture.mjs';

installGarrisonFixture();

test('Python identity projection preserves Boss resolution including conflicts, substitutes and foreign modes',()=>{
  const piece=(id,characterId,extra={})=>({id,chessId:'chess_char_4_02_b',characterId,...extra});
  const rows=[
    {round:13,seat:1,hand:{items:[piece(324,'char_180_amgoat')]}},
    {round:14,seat:1,hand:{items:[piece(324,'char_180_amgoat'),piece(888,'char_180_amgoat')]}},
    {round:14,seat:1,lineup:{items:[piece(888,'char_171_bldsk'),piece(9,'char_171_bldsk',{squadType:1})]}},
    {round:14,seat:2,lineup:{items:[piece(324,'char_171_bldsk'),piece(999,'char_180_amgoat',{seat:3})]}},
    {round:14,seat:3,modeId:'mode_single_normal',lineup:{items:[piece(324,'char_180_amgoat')]}},
    {round:15,seat:4,lineup:{items:[piece(324,'char_180_amgoat')]}},
  ].map(row=>({stageId:'act3autochess_m05',modeId:'mode_multi_normal',...row}));
  rows.push(...Array.from({length:100},()=>rows[1]));
  const evidence=JSON.parse(execFileSync(process.env.PYTHON ?? 'python', ['-B','-c',
    'import json,sys; from backend.app.storage.garrison_queries import identity_rows; print(json.dumps(identity_rows(json.load(sys.stdin),14)))'],
  {input:JSON.stringify(rows),encoding:'utf8'}));
  assert.ok(evidence.length < rows.length);
  const base={capture:{stageId:'act3autochess_m05',modeId:'mode_multi_normal',garrisonCatalogKey},
    rounds:{14:{protocol_pieces:[[1,324,9],[1,888,9],[2,324,9],[4,324,9]],protocol_piece_mode:'mode_multi_normal'}}};
  const original=bossIdentities({...base,shopHistory:{rows}},14);
  const projected=bossIdentities({...base,shopIdentityEvidence:evidence},14);
  for (const player of [1,2,3,4]) {
    for (const identifier of [9,221,250]) {
      assert.equal(projected.rank({player,identifier}),original.rank({player,identifier}));
    }
    for (const attacker of [9,324,888,999]) for (const source of [0,1,2,3]) {
      assert.equal(projected.attacker({player,attacker,source}),original.attacker({player,attacker,source}));
    }
  }
});
