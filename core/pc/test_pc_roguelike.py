from struct import pack

import pytest

from core.pc.pc_roguelike import PcRoguelikeReader


def test_roguelike_sample_rejects_an_exploration_change():
    reader = PcRoguelikeReader(None, 0, 0)
    results = iter(({'runId': 'old'}, {'runId': 'new'}))
    reader._sample = lambda: next(results)
    assert reader.read() == ({}, 'frame_inconsistent')


def test_roguelike_sample_preserves_confirmed_zeros_and_empty_inventory():
    reader = PcRoguelikeReader(None, 0, 0)
    snapshot = {'topicId': 'rogue_6', 'runId': 'current', 'resources': {'gold': 0}, 'items': []}
    reader._sample = lambda: snapshot
    assert reader.read() == (snapshot, '')


def test_confirmed_exploration_seed_does_not_change_the_settings_key():
    reader = PcRoguelikeReader(None, 0, 0, settings_key=b'1' * 32)
    read = {'runId': 'reader-a', 'settingsRunId': 'provisional-a', 'seed': 'RO6-CASE'}
    reader._sample = lambda: dict(read)
    first, reason = reader.read()
    assert reason == ''
    assert first['settingsRunId'] == 'provisional-a'

    read.pop('seed')
    assert reader.read()[0] == first
    read['seed'] = 'conflicting-seed'
    assert reader.read() == ({}, 'frame_inconsistent')

    read.update(runId='reader-b', settingsRunId='provisional-b')
    read.pop('seed')
    assert 'seed' not in reader.read()[0]
    read['seed'] = 'RO6-CASE'
    assert reader.read()[0]['settingsRunId'] == 'provisional-b'
    next_reader = reader.with_memory(None, settings_key=b'1' * 32)
    next_reader._sample = lambda: {**read, 'runId': 'reader-c'}
    assert next_reader.read()[0]['settingsRunId'] == 'provisional-b'


def test_settings_identity_is_scoped_to_account_topic_and_opening_time():
    reader = PcRoguelikeReader(None, 0, 0, settings_key=b'1' * 32)
    first = reader._run_identity('account-a', 'rogue_6', 1795777868, '', 10, 20)
    reopened = reader.with_memory(None, settings_key=b'1' * 32)
    same_run = reopened._run_identity('account-a', 'rogue_6', 1795777868, 'game-uid', 30, 40)
    assert first['settingsRunId'] == same_run['settingsRunId']
    assert same_run['runNumber'] == '1795777868'
    assert 'settingsRunUid' not in first and same_run['settingsRunUid'] != 'game-uid'
    for args in (('account-b', 'rogue_6', 1795777868), ('account-a', 'rogue_5', 1795777868),
                 ('account-a', 'rogue_6', 1795777869)):
        assert reopened._run_identity(*args, '', 30, 40)['settingsRunId'] != first['settingsRunId']
    assert 'settingsRunId' not in reopened._run_identity('', 'rogue_6', 1795777868, 'game-uid', 30, 40)


def test_confirmed_end_and_new_initialization_block_same_second_settings_without_a_uid():
    reader = PcRoguelikeReader(None, 0, 0)
    current = {'runId': 'old-exploration', 'settingsRunId': 'same-opening-time'}
    reader._sample = lambda: dict(current)
    assert 'settingsRunAmbiguous' not in reader.read()[0]

    current.update(_playerState=2, _settled=True)
    assert '_settled' not in reader.read()[0]
    current.update(runId='other-object', _playerState=3, _settled=False)
    assert 'settingsRunAmbiguous' not in reader.read()[0]
    current.update(_playerState=1)
    assert reader.read()[0]['settingsRunAmbiguous'] is True
    current.update(_playerState=3)
    assert reader.read()[0]['settingsRunAmbiguous'] is True
    current.update(settingsRunId='different-opening-time')
    assert 'settingsRunAmbiguous' not in reader.read()[0]


@pytest.mark.parametrize(('topic', 'kind', 'uid'), [
    ('rogue_1', 'CAPSULE', ''), ('rogue_2', 'DICE_TYPE', ''), ('rogue_3', 'TOTEM', ''),
    ('rogue_4', 'FRAGMENT', ''), ('rogue_5', 'COPPER', ''),
    ('rogue_6', 'SCRAP', 'raw-run-id'), ('rogue_6', 'SCRAP', ''),
])
def test_reads_versioned_exploration_graph(monkeypatch, topic, kind, uid):
    from core.pc import pc_roguelike

    memory = bytearray(0x48000)
    cursor = 0x10000
    classes = {}

    def write(address, fmt, *values):
        data = pack(fmt, *values)
        memory[address:address + len(data)] = data

    def allocate(size=0x100):
        nonlocal cursor
        address = cursor
        cursor += size
        return address

    def klass(name, binding=None):
        key = binding or name
        if key not in classes:
            address, text = allocate(0x180), allocate()
            raw = name.encode('ascii') + b'\0'
            write(text, f'<{len(raw)}s', raw)
            write(address + 0x10, '<Q', text)
            classes[key] = address
        return classes[key]

    def obj(name, fmt='', *fields):
        address = allocate(0x140)
        write(address, '<Q', klass(name))
        if fmt:
            write(address + 0x10, fmt, *fields)
        return address

    def string(value):
        raw = value.encode('utf-16-le')
        return obj('String', f'<i{len(raw)}s', len(value), raw)

    def array(fmt, rows):
        address = allocate()
        write(address + 0x18, '<Q', len(rows))
        raw = b''.join(pack(fmt, *row) for row in rows)
        write(address + 0x20, f'<{len(raw)}s', raw)
        return address

    def dictionary(fmt, rows):
        return obj('Dictionary`2', '<8xQ4i', array(fmt, rows), len(rows), -1, 0, 1)

    selection_topic = string(topic)
    relic_id, ticket_id, past_ticket_id, invalid_ticket_id = 'relic', 'ticket', 'past-ticket', 'invalid-ticket'
    completed = obj('RecruitChar')
    stashed_id = string('stashed-ticket-instance')
    stashed = obj('List`1', '<Q2i', array('<Q', [(stashed_id,)]), 1, 1)
    inventory = obj('Inventory', '<3Q', dictionary('<i4xQQ', [
        (0, string('relic-instance'), obj('Relic', '<QQi', 0, string(relic_id), 2)),
    ]), dictionary('<i4xQQ', [
        (0, string('ticket-instance'), obj('Recruit', '<QQi', string('ticket-instance'), string(ticket_id), 1)),
        (0, stashed_id, obj('Recruit', '<QQi12xQ', stashed_id, string(ticket_id), 2, completed)),
        (0, string('past-instance'), obj('Recruit', '<QQi12xQ', string('past-instance'), string(past_ticket_id), 2, completed)),
        (0, string('invalid-instance'), obj('Recruit', '<QQi12xQ', string('invalid-instance'), string(invalid_ticket_id), 2, completed + 8)),
    ]), stashed)
    zone = obj('PlayerRoguelikeV2Zone', '<Q', string('zone_1'))
    dungeon = obj('PlayerRoguelikeV2Dungeon', '<Q', dictionary('<i4xi4xQ', [(0, 1, zone)]))
    location = obj('NodePosition', '<i4xQ', 1, obj('RoguelikeNodePosition', '<2i', 5, 7))
    scene = obj('SceneContent', '<2Q', string('scene'), dictionary('<i4xQB7x', [
        (0, string('choice-on'), 1), (0, string('choice-off'), 0),
    ]))
    event = obj('PlayerRoguelikePendingEvent', '<Qi4xQ', string('step'), 13, obj('Content', '<Q', scene))
    pending = obj('List`1', '<Q2i', array('<Q', [(event,)]), 1, 1)
    properties = obj('Properties', '<12x7i', 1, 3, 2, 0, 12, 5, 8)
    player = obj('PlayerStatus', '<i4x3Q', 2, properties, location, pending)
    game = obj('Game', '<QQ3i4xQi4xQq', string(uid) if uid else 0, selection_topic, 2, 15, 12, 0, 0, 0, 1000)
    def operator(inst_id, char_id, level, phase, recruit_type):
        address = obj('Char', '<i4xQi4xi', inst_id, string(char_id), level, phase)
        write(address + 0x60, '<i', 0)
        write(address + 0x98, '<i', recruit_type)
        return address

    write(klass('Char') + 0x58, '<Q', klass('PlayerCharacter'))
    troop = obj('Troop', '<Q', dictionary('<i4xQQ', [
        (0, string('7'), operator(7, 'char_002_amiya', 50, 2, 0)),
        (0, string('2'), operator(2, 'char_010_chen', 60, 2, 4)),
    ]))
    item_id = topic + '_example'
    item = string(item_id)
    buff, module = obj('Buff'), obj('Module')
    expected_item = {'itemId': item_id, 'type': kind, 'count': 1}
    expected_resources = {}
    resource_items = {}
    held_resources = []
    if kind == 'CAPSULE':
        write(buff + 0x18, '<Q', obj('Capsule', '<Q', item))
        expected_resources = {'repertoire': '测试剧目'}
    elif kind == 'DICE_TYPE':
        write(module + 0x10, '<Q', obj('San', '<i', 37))
        write(module + 0x18, '<Q', obj('Dice', '<Qi', item, 0))
        expected_item['rolls'] = 0
        resource_items['rogue_2_key'] = {'type': 'KEY_POINT'}
        expected_resources = {'light': 37, 'diceRolls': 0, 'keys': 0}
    elif kind == 'TOTEM':
        write(module + 0x28, '<Q', obj('Vision', '<i', 0))
        write(module + 0x30, '<Q', obj('Chaos', '<2i', 31, 2))
        pieces = [(obj('InventoryTotem', '<QQB', item, string(str(index)), used),)
                  for index, used in enumerate((0, 1, 0))]
        write(module + 0x20, '<Q', obj('Totem', '<Q', obj('List`1', '<Qii', array('<Q', pieces), 3, 1)))
        expected_item['count'] = 2
        expected_resources = {'interference': 0, 'collapseValue': 31, 'collapseLevel': 2}
    else:
        keys = [string(str(i)) for i in range(3)]
        if kind == 'FRAGMENT':
            resource_items['rogue_4_fragment_I_1'] = {'type': 'FRAGMENT'}
            keys.append(string('idea'))
            records = [obj('InventoryFragment', '<QQB', item, key, i == 2) for i, key in enumerate(keys)]
            records[-1] = obj('InventoryFragment', '<QQB', string('rogue_4_fragment_I_1'), keys[-1], False)
            slot, bag, offset = 0x38, obj('Fragment', '<3i', 25, 20, 30), 0x20
            expected_item['count'] = 2
            expected_resources = {'ideas': 1, 'thoughtLoad': 25, 'thoughtLimit': 20, 'thoughtBlocked': 30}
        elif kind == 'COPPER':
            records = [obj('InventoryCopper', '<QB3xi', item, i == 1, 9) for i in range(3)]
            slot, bag, offset = 0x50, obj('Copper'), 0x10
            expected_item['count'] = 3
            resource_items['rogue_5_divinationkit'] = {'type': 'DIVINATION_KIT'}
            held_resources.append({'itemId': 'rogue_5_divinationkit', 'type': 'DIVINATION_KIT', 'count': 3})
            write(inventory + 0x40, '<Q', dictionary('<i4xQi4x', [(0, string('rogue_5_divinationkit'), 3)]))
            write(zone + 0x28, '<i', 1)
            sky_zones = dictionary('<i4xi4xQ', [(0, 1, obj('SkyZoneInfo', '<Qi', zone, 4))])
            write(module + 0x60, '<Q', obj('Sky', '<Q', sky_zones))
            expected_resources = {'passes': 3, 'coinBox': 3, 'candle': 4}
        else:
            records = [obj('ScrapInventoryInfo', '<QQii', key, item, 88, 2) for key in keys]
            slot, bag, offset = 0x70, obj('GridZoneScrapInfo'), 0x18
            expected_item['count'] = 3
            write(bag + 0x20, '<i', 10)
            write(module + 0x68, '<Q', obj('GridMapData', '<Qi', 0, 6))
            expected_resources = {'actionPoints': 6, 'scrapBox': 3, 'scrapLimit': 10}
        write(bag + offset, '<Q', dictionary('<i4xQQ', [(0, k, v) for k, v in zip(keys, records)]))
        write(module + slot, '<Q', bag)
    run = obj('CurrentData', '<7Q', player, dungeon, inventory, game, troop, buff, module)
    model = obj('PlayerDataModel')
    write(model + 0x128, '<Q', obj('PlayerRoguelikeV2', '<Q', run))
    player_data = obj('PlayerData', '<16xQ', model)

    def singleton(name, parent, instance):
        slot, statics = allocate(), allocate()
        write(slot, '<Q', klass(name))
        parent_class = klass(parent, binding=(parent, name))
        write(klass(name) + 0x58, '<Q', parent_class)
        write(parent_class + 0xB8, '<Q', statics)
        write(statics, '<Q', instance)
        return slot

    stage_id, level_id = 'ro_test', 'Obt/Roguelike/RO6/LevelReplacers/level_test_r1'
    stage_name = '作战节点'
    zone_id = string('zone_1')
    detail = obj('DetailInfo', '<40x3Q', string('所选节点'), string('节点说明'), string('node-icon'))
    current_node = obj('RoguelikeDungeonNode', '<4i', 30, 5, 7, 32)
    selected_node = obj('RoguelikeDungeonNode', '<4i', 31, 5, 8, 1)
    for node in (current_node, selected_node):
        write(node + 0x78, '<Q', selection_topic)
    write(selected_node + 0x70, '<Q', string(stage_id))

    def list_items(items):
        return obj('List`1', '<Q2i', array('<Q', [(item,) for item in items]), len(items), 1)

    layer = obj('RoguelikeDungeonLayer', '<Q', list_items([current_node, selected_node]))
    zone_vm = obj('RoguelikeDungeonZone', '<Qi4xQ', zone_id, 1, list_items([0] * 5 + [layer]))
    map_vm = obj('RoguelikeDungeonZoneViewModel', '<Q2i8xQ', zone_vm, 5, 7, selection_topic)
    focus = obj('RoguelikeFocusViewModel', '<Q2i5Q', selected_node, 0, 1, detail, selection_topic, zone_id, 0, 0)
    component = obj('RoguelikeDungeonController')
    write(component + 0x78, '<Q', obj('RoguelikeDungeonZoneViewProperty', '<16xQ', map_vm))
    write(component + 0x80, '<Q', obj('RoguelikeFocusViewProperty', '<16xQ', focus))
    write(component + 0xE0, '<Q', selection_topic)
    page = obj('UIPage')
    write(page + 0xD0, '<Q', obj('ListDict`2', '<Q2i', array('<8xQ', [(component,)]), 1, 1))
    ui = obj('UIPageController')
    write(ui + 0x68, '<Q', obj('List`1', '<Q2i', array('<8xQ16x', [(page,)]), 1, 1))
    roster = array('<Q', [
        (obj('RoguelikeSquadViewModel', '<3i', 7, 2, 3),),
        (obj('RoguelikeSquadViewModel', '<3i', 2, 1, 3),),
    ])
    squad = obj('List`1', '<Q2i', roster, 2, 1)
    current = obj('DataInGame', '<QQ', string('1000'), squad)
    squad_cache = obj('RoguelikeLocalCache', '<Q', obj('Data`1', '<8xQB', obj('Data', '<Q', current), 0))
    sdk_slot, sdk_statics = allocate(), allocate()
    sdk_class = klass('U8SDKInterface')
    sdk = obj('SDKInterfaceWIN')
    write(klass('SDKInterfaceWIN') + 0x58, '<Q', sdk_class)
    write(sdk_slot, '<Q', sdk_class)
    write(sdk_class + 0xB8, '<Q', sdk_statics)
    write(sdk_statics, '<Q', sdk)
    write(sdk + 0x68, '<Q', string('account-a'))

    class ReadOnlyMemory:
        def read(self, address, size):
            return bytes(memory[address:address + size])

    catalog = {'items': {relic_id: {'type': 'RELIC'}, ticket_id: {'type': 'RECRUIT_TICKET'},
                         past_ticket_id: {'type': 'UPGRADE_TICKET'}, invalid_ticket_id: {'type': 'CUSTOM_TICKET'},
                         item_id: {'type': kind, 'name': '测试剧目'}, **resource_items},
               'specialItemType': kind,
               'zones': {'zone_1': {'name': '区域'}}, 'scenes': {'scene': {}},
               'choices': {'choice-on': {}, 'choice-off': {}},
               'stages': {stage_id: {'name': stage_name, 'levelId': level_id, 'variant': 'normal'}},
               'nodeTypes': {1: {'name': '作战'}, 32: {'name': '不期而遇'}}}
    monkeypatch.setattr(pc_roguelike, 'roguelike_catalog', lambda _topic: catalog)
    reader = PcRoguelikeReader(ReadOnlyMemory(), singleton('PlayerData', 'Singleton`1', player_data),
                               singleton('UIPageController', 'SingletonMonoBehaviour`1', ui),
                               singleton('RoguelikeLocalCache', 'Singleton`1', squad_cache),
                               sdk_slot, settings_key=b'1' * 32)
    snapshot, reason = reader.read()
    assert reason == ''
    assert snapshot['runId'] and snapshot['runId'] != 'raw-run-id'
    reconnected = reader.with_memory(ReadOnlyMemory(), settings_key=b'1' * 32)
    assert reconnected.read()[0]['settingsRunId'] == snapshot['settingsRunId']
    assert snapshot['runNumber'] == '1000'
    write(sdk + 0x68, '<Q', string('account-b'))
    assert reader.read()[0]['settingsRunId'] != snapshot['settingsRunId']
    write(sdk + 0x68, '<Q', string('account-a'))
    assert '_runObject' not in snapshot
    assert snapshot['difficulty'] == 15 and snapshot['floor'] == 1
    assert snapshot['areaName'] == '区域'
    assert snapshot['currentNode'] == {'name': '不期而遇', 'typeLabel': '不期而遇', 'x': 5, 'y': 7,
                                       'zoneId': 'zone_1', 'floor': 1, 'areaName': '区域', 'nodeId': '30'}
    assert snapshot['selectedNode'] is None and 'pendingBattle' not in snapshot
    write(player + 0x10, '<i', 3)
    choosing, reason = reader.read()
    assert reason == ''
    battle = {'stageId': stage_id, 'levelId': level_id, 'stageName': stage_name, 'variant': 'normal'}
    assert choosing['selectedNode'] == {'name': stage_name, 'depth': 5, 'index': 8, 'renderType': 1,
                                        'description': '节点说明', 'iconId': 'node-icon', 'typeLabel': '作战',
                                        'zoneId': 'zone_1', 'floor': 1, 'areaName': '区域', 'nodeId': '31',
                                        'battle': battle}
    # Before entering the first node the player has a zone, but no position.
    # Its UI cursor is (-1, -1); a revealed focus at (0, 0) still owns a battle.
    saved = [(address, bytes(memory[address:address + size])) for address, size in (
        (location + 0x18, 8), (map_vm + 0x18, 8),
        (zone_vm + 0x20, 8), (selected_node + 0x14, 8),
    )]
    try:
        write(location + 0x18, '<Q', 0)
        write(map_vm + 0x18, '<2i', -1, -1)
        write(zone_vm + 0x20, '<Q', list_items([layer]))
        write(selected_node + 0x14, '<2i', 0, 0)
        first_node, reason = reader.read()
        assert reason == ''
        assert 'currentNode' not in first_node
        assert first_node['selectedNode'] == {**choosing['selectedNode'], 'depth': 0, 'index': 0}
        assert 'pendingBattle' not in first_node
        assert not any(key.startswith('_zone') for key in first_node)

        for address, fmt, invalid, original in (
            (zone_vm + 0x18, '<i', 2, 1),
            (zone_vm + 0x10, '<Q', string('zone_2'), zone_id),
            (map_vm + 0x28, '<Q', string('other-topic'), selection_topic),
        ):
            write(address, fmt, invalid)
            rejected, reason = reader.read()
            assert reason == '' and 'selectedNode' not in rejected
            write(address, fmt, original)

        write(map_vm + 0x18, '<2i', 0, 0)
        assert 'selectedNode' not in reader.read()[0]
        write(map_vm + 0x18, '<2i', -1, -1)
        foreign_node = obj('RoguelikeDungeonNode', '<4i', 99, 0, 0, 1)
        write(foreign_node + 0x78, '<Q', selection_topic)
        write(focus + 0x10, '<Q', foreign_node)
        assert 'selectedNode' not in reader.read()[0]
        write(focus + 0x10, '<Q', selected_node)
        assert reader.read()[0]['selectedNode']['battle'] == battle

        from core.pc.pc_domains import PcMemoryView, PcReadError
        from core.pc.pc_roguelike_nodes import current_map_node

        class ChangingZoneMemory(ReadOnlyMemory):
            def read(self, address, size):
                raw = super().read(address, size)
                if address == zone_vm + 0x10 and size == 12:
                    write(zone_vm + 0x18, '<i', 2)
                return raw

        with pytest.raises(PcReadError, match='roguelike_zone_changed'):
            current_map_node(PcMemoryView(ChangingZoneMemory()), component, topic, {}, 1, 'zone_1')
        write(zone_vm + 0x18, '<i', 1)
        assert reader.read()[0]['selectedNode']['battle'] == battle
    finally:
        for address, raw in saved:
            memory[address:address + len(raw)] = raw
    if topic == 'rogue_3':
        catalog['gameConst'] = {'unlockRouteItemId': 'vision', 'unlockRouteItemCount': 3}
        catalog['items']['vision'] = {'type': 'VISION', 'name': '抗干扰指数', 'iconId': 'vision-icon'}
        write(selected_node + 0x32, '<B', 1)
        write(dungeon + 0x18, '<i', -1)
        assert reader.read()[0]['selectedNode']['entry']['costs'] == [
            {'label': '抗干扰指数', 'amount': 2, 'iconId': 'vision-icon'},
        ]
        write(selected_node + 0x32, '<B', 0)
    if topic == 'rogue_6':
        grid = obj('RL06DungeonGridZoneNodePlugin')
        write(selected_node + 0xA8, '<Q', grid)
        write(grid + 0x3C, '<iQ', 1, string('路线被阻断'))
        write(grid + 0x50, '<i', 0)
        write(grid + 0x5C, '<2B2xQ', 1, 1, string('weather-test'))
        write(grid + 0x88, '<Q', selected_node)
        catalog['weather'] = {'weather-test': {'name': '天气', 'functionDesc': '已生效'}}
        selected = reader.read()[0]['selectedNode']
        assert selected['entry'] == {'costs': [{'label': '行动力', 'amount': 0}],
                                     'blockedReason': '路线被阻断', 'mode': '步行'}
        assert selected['effects'] == [{'id': 'weather-test', 'name': '天气', 'description': '已生效'}]
        write(grid + 0x5C, '<B', 0)
        assert not {'battle', 'effects', 'entry'} & reader.read()[0]['selectedNode'].keys()
        write(selected_node + 0xA8, '<Q', 0)
    write(focus + 0x18, '<i', 2)
    hidden = reader.read()[0]['selectedNode']
    assert hidden['name'] == '坐标 (5, 8)' and hidden['renderType'] == 256
    assert not {'battle', 'description', 'iconId', 'effects'} & hidden.keys()
    write(focus + 0x18, '<i', 0)
    write(focus + 0x30, '<Q', string('zone_2'))
    assert 'selectedNode' not in reader.read()[0]
    write(focus + 0x30, '<Q', zone_id)
    write(focus + 0x10, '<Q', 0)
    assert reader.read()[0]['selectedNode'] is None
    write(focus + 0x10, '<Q', selected_node)
    write(player + 0x10, '<i', 2)
    original_event = bytes(memory[event + 0x18:event + 0x28])
    battle_content = obj('BattleContent', '<i', 0)
    write(event + 0x18, '<i4xQ', 11, obj('Content', '<16xQ', battle_content))
    write(focus + 0x38, '<Q', string(stage_id))
    assert 'pendingBattle' not in reader.read()[0]
    write(focus + 0x10, '<Q2i', current_node, 0, 32)
    assert reader.read()[0]['pendingBattle'] == {**battle, 'zoneId': 'zone_1', 'nodeId': '30'}
    write(battle_content + 0x10, '<i', 1)
    expired = reader.read()[0]
    assert expired['selectedNode'] is None and 'pendingBattle' not in expired
    memory[event + 0x18:event + 0x28] = original_event
    assert 'seed' not in snapshot
    assert snapshot['resources'] == {'life': 1, 'lifeMax': 3, 'shield': 2, 'gold': 0, 'hope': 3, **expected_resources}
    assert snapshot['items'] == [{'itemId': relic_id, 'type': 'RELIC', 'count': 2}, *held_resources]
    expected_special = ([{'itemId': 'rogue_4_fragment_I_1', 'type': 'FRAGMENT', 'count': 1}]
                        if kind == 'FRAGMENT' else [])
    assert snapshot['specialItems'] == [expected_item, *expected_special]
    if kind == 'COPPER':
        write(zone + 0x28, '<i', 0)
        assert 'candle' not in reader.read()[0]['resources']
        write(zone + 0x28, '<i', 1)
    if kind == 'SCRAP':
        assert snapshot['scrapTotalValue'] == 264
        steps, = pc_roguelike.PcMemoryView(ReadOnlyMemory()).unpack(module + 0x68, '<Q')
        write(steps + 0x18, '<i', 0)
        assert reader.read()[0]['resources']['actionPoints'] == 0
        write(module + 0x68, '<Q', 0)
        missing = reader.read()[0]
        assert [row['key'] for row in missing['extraResources']] == ['actionPoints', 'scrapBox']
        assert 'actionPoints' not in missing['resources'] and missing['resources']['scrapBox'] == 3
        write(module + 0x68, '<Q', steps)
    catalog['items'][item_id]['type'] = 'FEATURE'
    partial, reason = reader.read()
    assert reason == '' and 'specialItems' in partial['unavailableSections']
    assert partial['sectionIssues']['specialItems'] == 'CAPTURE.SOURCE_UNAVAILABLE'
    assert 'specialItems' not in partial and partial['items'] == snapshot['items']
    catalog['items'][item_id]['type'] = kind
    assert 'sectionIssues' not in reader.read()[0]
    assert snapshot['tickets'] == [{'itemId': ticket_id, 'type': 'RECRUIT_TICKET',
                                    'held': 2, 'obtained': 0, 'spent': 0},
                                   {'itemId': past_ticket_id, 'type': 'UPGRADE_TICKET',
                                    'held': 0, 'obtained': 1, 'spent': 1}]
    assert snapshot['event']['options'] == [
        {'choiceId': 'choice-on', 'locked': False}, {'choiceId': 'choice-off', 'locked': True},
    ]
    assert snapshot['formationCapacity'] == 12
    assert [row['id'] for row in snapshot['operators']] == [2, 7]
    assert snapshot['operators'][0] == {
        'id': 2, 'characterId': 'char_010_chen', 'phase': 2, 'level': 60,
        'recruitType': 4, 'defaultSkillIndex': 0,
    }
    assert snapshot['formation'] == [
        {'id': 7, 'skillIndex': 2, 'skillCount': 3},
        {'id': 2, 'skillIndex': 1, 'skillCount': 3},
    ]
    assert reader.read()[0]['runId'] == snapshot['runId']
    assert reader.battle_conditions(pc_roguelike.PcMemoryView(ReadOnlyMemory()), topic) == {
        'difficulty': 15, 'floor': 1,
    }

    write(squad + 0x18, '<i', 0)
    assert reader.read()[0]['formation'] == []
    write(current + 0x10, '<Q', string('earlier-run'))
    snapshot, reason = reader.read()
    assert reason == '' and 'formation' not in snapshot
    assert snapshot['unavailableSections'] == ['formation']
    assert snapshot['sectionIssues'] == {'formation': 'CAPTURE.SOURCE_UNAVAILABLE'}
    assert len(snapshot['operators']) == 2 and snapshot['formationCapacity'] == 12
    replacement = obj('Game', '<QQ3i4xQi4xQq', string(uid) if uid else 0, selection_topic, 2, 15, 12, 0, 0, 0, 1000)
    write(run + 0x28, '<Q', replacement)
    latest, reason = reader.read()
    assert reason == ''
    assert (latest['runId'] == snapshot['runId']) is bool(uid)
    assert latest['settingsRunId'] == snapshot['settingsRunId']

    content = obj('Content')
    brief = obj('EndingBrief')
    write(content + 0x88, '<Q', obj('EndingResult', '<Q', brief))
    write(event + 0x18, '<i4xQ', 15, content)
    write(brief + 0x28, '<Q24xqq16xQ', selection_topic, 999, 1050, string('RUN-SEED-2'))
    assert 'seed' not in reader.read()[0]
    write(brief + 0x48, '<q', 1000)
    write(brief + 0x68, '<Q', obj('NotAString'))
    without_seed, reason = reader.read()
    assert reason == '' and 'seed' not in without_seed
    assert 'event' in without_seed['unavailableSections']
    assert reader._settled_run == (latest['settingsRunId'], latest['runId'])
    write(brief + 0x68, '<Q', string('RUN-SEED-2'))
    settled, reason = reader.read()
    assert reason == '' and settled['seed'] == 'RUN-SEED-2'
    assert settled['settingsRunId'] == latest['settingsRunId']
    assert '_settled' not in settled


def test_ticket_statistics_backfill_verified_completions_and_reset_for_a_new_run():
    reader = PcRoguelikeReader(None, 0, 0)
    kind = 'RECRUIT_TICKET'

    def observe(run_id, records):
        reader._sample = lambda: {'runId': run_id, 'tickets': [], '_ticketRecords': records}
        snapshot, reason = reader.read()
        assert reason == ''
        assert '_ticketRecords' not in snapshot
        return snapshot['tickets']

    active = ('pioneer', kind, True, False)
    finished = ('pioneer', kind, False, True)
    assert observe('run-1', {'already-held': active}) == []
    row, = observe('run-1', {'already-held': finished, 'new': active})
    assert row == {'itemId': 'pioneer', 'type': kind, 'held': 0, 'obtained': 2, 'spent': 1}
    assert observe('run-1', {'already-held': finished, 'new': active}) == [row]
    assert observe('run-2', {'same-index': active}) == []
    reader._tickets.interrupt()
    resumed, = observe('run-2', {'same-index': finished, 'during-gap': active})
    assert resumed == {'itemId': 'pioneer', 'type': kind, 'held': 0, 'obtained': 1, 'spent': 1}
    assert observe('run-2', {'same-index': ('another-ticket', kind, False, True)}) == [resumed]
    assert observe('run-3', {'same-index': finished}) == [resumed]
