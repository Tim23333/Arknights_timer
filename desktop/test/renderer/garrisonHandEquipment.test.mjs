import test from 'node:test';
import assert from 'node:assert/strict';
import {garrisonPieceDisplay, handEquipmentText} from '../../src/renderer/features/garrison/preparation.mjs';
import {installGarrisonFixture} from './garrisonCatalogFixture.mjs';

installGarrisonFixture();

const stage = 'act3autochess_m05', mode = 'mode_multi_normal';

test('round-one and round-eight Ironhide cards use the observed operator identity', () => {
  const card = {id:114, chessId:'chess_char_5_22_a', characterId:'char_618_acrbot', squadType:4};
  const display = garrisonPieceDisplay(card, null, stage, mode);
  assert.equal(display.label, '“暴躁铁皮”');
  assert.equal(display.portrait, card.characterId);
  assert.equal(garrisonPieceDisplay({chessId:card.chessId}, null, stage, mode).label, display.label);
});

test('ambiguous templates and unidentified substitute operators keep their own identifiers', () => {
  const template = {name:'模板角色', characterId:'char_template', iconId:'template_icon'};
  const unknown = {chessId:'chess_char_5_22_a', characterId:'char_unknown', squadType:1};
  assert.equal(garrisonPieceDisplay(unknown, template, stage, mode).label, 'char_unknown');
  assert.equal(garrisonPieceDisplay({...unknown, characterId:null}, template, stage, mode).portrait, null);
  assert.equal(garrisonPieceDisplay({chessId:'chess_char_4_02_b'}, null, stage, mode).label, 'chess_char_4_02_b');
  assert.equal(garrisonPieceDisplay({chessId:'chess_char_5_22_a'}, null, 'other', mode).label, 'chess_char_5_22_a');
});

test('hand equipment belongs to each observed card, even with duplicate chess IDs and after swapping slots', () => {
  const cards = [{id: 8, chessId: 'same', equipment: ['item_a', 'item_a']},
    {id: 3, chessId: 'same', equipment: []}];
  const name = id => ({item_a: '装备甲'})[id];
  assert.deepEqual(cards.map(card => handEquipmentText(card, name)), ['装备：装备甲、装备甲', '未装备']);
  const next = [cards[1], {...cards[0], equipment: ['unlisted']}];
  assert.deepEqual(next.map(card => handEquipmentText(card, name)), ['未装备', '装备：unlisted']);
  assert.equal(handEquipmentText(cards[0], name), '装备：装备甲、装备甲');
});

test('old and incomplete card observations distinguish unknown equipment from confirmed empty', () => {
  for (const equipment of [undefined, null, 'a', [null], ['']]) {
    assert.equal(handEquipmentText({equipment}, () => '意外'), '装备未采集');
  }
});
