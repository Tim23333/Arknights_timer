from tools.roguelike_catalog import roguelike_catalog


def test_special_item_category_is_explicit_for_each_theme():
    for number, kind in enumerate(('CAPSULE', 'DICE_TYPE', 'TOTEM', 'FRAGMENT', 'COPPER', 'SCRAP'), 1):
        catalog = roguelike_catalog(f'rogue_{number}')
        assert catalog['specialItemType'] == kind
        assert any(item['type'] == kind for item in catalog['items'].values())


def test_catalog_separates_topics_and_preserves_original_choice_text() -> None:
    topics = roguelike_catalog()['topics']
    assert {topic['id'] for topic in topics} >= {'rogue_1', 'rogue_5', 'rogue_6'}
    yan = roguelike_catalog('rogue_5')
    blackflow = roguelike_catalog('rogue_6')
    assert yan['items']['rogue_5_copper_B_01_a']['type'] == 'COPPER'
    assert yan['items']['rogue_5_copper_B_01_a']['itemIconGroupId'] == 'rogue_5_copper_B_01'
    assert 'rogue_5_copper_B_01_a' not in blackflow['items']
    assert blackflow['items']['rogue_6_scrap_G_01']['type'] == 'SCRAP'
    assert blackflow['items']['rogue_6_recruit_ticket_pioneer']['type'] == 'RECRUIT_TICKET'
    assert blackflow['scenes']['scene_ro6_res3_enter']['title'] == '货从口出'
    assert blackflow['choices']['choice_ro6_res3_1'] == {
        'title': '想要一个能节省力气的',
        'description': '消耗<@ro6.lose>4</>源石锭，获得<@ro6.get>1件</>随机加工品',
    }
    assert yan['choices']['choice_ro5_scout_3']['lockedCoverDesc'] == '（当前目标生命值大于等于<@ro5.lose>2</>时可选）'
    assert roguelike_catalog('rogue_999999') is None


def test_all_themes_have_original_node_types_and_battle_levels() -> None:
    for number in range(1, 7):
        topic = roguelike_catalog(f'rogue_{number}')
        assert topic['nodeTypes'][1]['name'] and topic['nodeTypes'][2]['description']
        assert topic['stages'] and all(stage['levelId'].startswith(f'Obt/Roguelike/RO{number}/')
                                       for stage in topic['stages'].values())
    replaced = roguelike_catalog('rogue_4')['stages']['ro4_e_t_2']
    assert replaced['levelId'] == 'Obt/Roguelike/RO4/LevelReplacers/level_rogue4_t-2_r1'
    assert replaced['variant'] == 'elite' and replaced['eliteDesc']
    assert roguelike_catalog('rogue_6')['weather']['rogue_6_weather_1_a']['functionDesc']
