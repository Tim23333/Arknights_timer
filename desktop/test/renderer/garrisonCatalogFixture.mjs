import {installGarrisonCatalog} from '../../src/renderer/features/garrison/squadIdentity.mjs';

export const garrisonCatalogKey = 'fixture/act3autochess/test';

export function installGarrisonFixture() {
  installGarrisonCatalog({
    key: garrisonCatalogKey,
    activity: 'act3autochess',
    modes: {mode_multi_normal:'season', mode_training_2:'training'},
    operators: {char_180_amgoat:'艾雅法拉', char_171_bldsk:'华法琳', char_618_acrbot:'“暴躁铁皮”',
      char_4247_oxi:'塔露拉', char_4245_alga:'阿兰娜'},
    operations: {
      season: {
        templates: {8:'chess_char_4_02_a', 9:'chess_char_4_02_b', 153:'chess_char_3_26_a',
          220:'chess_char_5_22_a', 221:'chess_char_5_22_b', 250:'chess_char_6_16_a', 254:'chess_char_6_18_a',
          302:'chess_char_5_diy6_a', 303:'chess_char_5_diy6_b', 310:'chess_item_3_03_e_a'},
        recipes: {chess_char_4_02_b:{material:'chess_char_4_02_a', count:3},
          chess_char_5_diy6_b:{material:'chess_char_5_diy6_a', count:3}},
      },
      training: {templates:{274:'chess_item_3_04_e_a'}, recipes:{}},
    },
    items: {
      season: {chess_char_5_22_a:{name:'“暴躁铁皮”', characterId:'char_618_acrbot'},
        chess_char_5_22_b:{name:'“暴躁铁皮”', characterId:'char_618_acrbot'},
        chess_char_6_18_a:{name:'奥尔佳', characterId:'char_olga'},
        chess_item_3_03_e_a:{name:'测试装备', iconId:'trap_icon'}},
      training: {chess_item_3_04_e_a:{name:'教学装备', iconId:'trap_training'}},
    },
  });
}
