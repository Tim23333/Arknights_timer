"""Offline reconstruction of documented PC 2.8.01 AutoChess service objects."""

import struct
from types import SimpleNamespace

import pytest

from core.pc.pc_battle import InconsistentPcFrame, NoPcBattle, UnsupportedPcLayout
from core.pc.pc_garrison import PcGarrisonReader
from core.pc import pc_garrison_data as forecast_data
from core.pc.test_pc_domains import LayoutMemory


def test_forecast_budget_retains_verified_rounds_and_resumes_at_deferred_branch(monkeypatch):
    def listing(_mem, pointer, *args):
        if pointer == 100:
            return tuple((number, number) for number in range(1, 8))
        if pointer == 7:
            raise forecast_data.PcReadError('unreadable_branch')
        return tuple((number,) for number in range(90))

    monkeypatch.setattr(forecast_data, 'child', lambda *args: 4)
    monkeypatch.setattr(forecast_data, 'list_rows', listing)
    monkeypatch.setattr(forecast_data, '_round_plans', lambda _mem, entries, source, expected=None:
                        [dict(round=expected, enemyId='e', count=1, actionIndex=i, source=source)
                         for i, in entries] if expected is not None else [])
    monkeypatch.setattr(forecast_data, 'model', lambda *_: 0)
    monkeypatch.setattr(forecast_data, 'optional_issue', lambda *_: None)
    mem = SimpleNamespace(pointer=lambda address: 100 if address == 28 else 0)
    first = forecast_data.forecast(mem, 1, 2, 3)
    assert first['_nextRound'] == 6
    assert {row['round'] for row in first['items']} == {1, 2, 3, 4, 5}
    assert first['roundStates'][7]['reason'] == 'scan_pending'
    second = forecast_data.forecast(mem, 1, 2, 3, first['_nextRound'])
    assert '_nextRound' not in second and {row['round'] for row in second['items']} == {6}
    assert second['roundStates'][7]['reason'] == 'branch_unreadable'
    stable = forecast_data.stable_forecast(first, {**first, 'items': first['items'][1:]})
    assert stable['roundStates'][1]['reason'] == 'unstable_sample'
    assert {row['round'] for row in stable['items']} == {2, 3, 4, 5}


class SceneMemory(LayoutMemory):
    def __init__(self):
        super().__init__()
        self.next = 0x20000
        self.types = {}
        self.root_slot = self.obj(None)
        service = self.obj('AutoChessService')
        core = self.type('ServiceCoreBase`1')
        base = self.type('ServiceBase`2')
        self.put(self.type('AutoChessService'), 0x58, '<Q', base)
        self.put(base, 0x58, '<Q', core)
        storage = self.obj(None)
        self.put(core, 0xB8, '<Q', storage)
        self.put(storage, 0, '<Q', service)
        self.put(self.root_slot, 0, '<Q', self.type('AutoChessService'))
        mode = self.link(service, 0x28, 'AutoChessServiceMode')
        self.server = server = self.link(mode, 0x28, 'AutoChessBattleServer')
        root = self.link(server, 0xC8, 'AutoChessServiceBattleInfo')
        self.put(root, 0x10, '<B', 1)
        stage = self.string('act3autochess_m04')
        mode_id = self.string('mode_multi_normal')
        self.put(root, 0x18, '<QQQ', stage, self.string('scene_1'), mode_id)
        self.scene = self.link(root, 0x30, 'AutoChessBattleSceneData')
        self.game = game = self.wrapper(0x10, 'AutoChessSceneGameData', 'SceneGameData')
        self.put(game, 0x10, '<Q', mode_id)
        self.put(game, 0x28, '<ii', -61, 2)
        self.put(game, 0x38, '<Q', stage)
        self.state = self.wrapper(0x28, 'AutoChessBattleSceneStateData', 'SceneStateData')
        self.put(self.state, 0x10, '<ii8xi', 3, 9, 2)
        prep = self.wrapper(0x38, 'AutoChessBattleScenePrepareStateData', 'PrepareStateData')
        self.shop = self.link(prep, 0x10, 'ShopData')
        goods = self.obj('ChessGoods')
        self.put(goods, 0x10, '<QiiB', self.string('chess_test'), 1, 3, 0)
        self.put(self.shop, 0x10, '<iiiiiiB', 4, 0, 3, 2, 0, 0, 0)
        self.put(self.shop, 0x30, '<Qi', self.vector('<Q', [(goods,)]), 7)

    def type(self, name):
        if name not in self.types:
            klass = self.obj(None)
            self.klass(klass, name, 'System' if name == 'String' else 'Torappu')
            self.types[name] = klass
        return self.types[name]

    def obj(self, name):
        addr = self.next
        self.next += 0x300
        self.region(addr, 0x200)
        if name:
            self.put(addr, 0, '<Q', self.type(name))
        return addr

    def link(self, parent, offset, name):
        addr = self.obj(name)
        self.put(parent, offset, '<Q', addr)
        return addr

    def wrapper(self, offset, wrapper, model):
        return self.link(self.link(self.scene, offset, wrapper), 0x18, model)

    def string(self, value):
        addr = self.obj('String')
        raw = value.encode('utf-16-le')
        self.put(addr, 0x10, '<i', len(raw) // 2)
        self.put(addr, 0x14, f'<{len(raw)}s', raw)
        return addr

    def vector(self, fmt, rows, klass='List`1'):
        addr = self.obj(klass)
        arr = self.obj(None)
        self.put(addr, 0x10, '<Qii', arr, len(rows), 1)
        self.put(arr, 0x18, '<Q', len(rows))
        for i, row in enumerate(rows):
            self.put(arr, 0x20 + i * struct.calcsize(fmt), fmt, *row)
        return addr

    def dictionary(self, fmt, rows):
        addr = self.obj('Dictionary`2')
        arr = self.obj(None)
        self.put(addr, 0x18, '<Q4i', arr, len(rows), 0, 0, 0)
        self.put(arr, 0x18, '<I', len(rows))
        for index, row in enumerate(rows):
            self.put(arr, 0x20 + index * struct.calcsize(fmt), fmt, *row)
        return addr

    def capture(self):
        def no_clock():
            raise NoPcBattle('waiting')

        return PcGarrisonReader(SimpleNamespace(_memory=self, read=no_clock), self.root_slot)


def test_same_scene_zero_money_and_paid_price_survive_without_battle_clock():
    memory = SceneMemory()
    result = memory.capture().read()
    assert [
        result[k]
        for k in ('stageId', 'sceneId', 'modeId', 'stageSeed', 'selfSeat', 'observedSeatCode', 'round', 'phase')
    ] == ['act3autochess_m04', 'scene_1', 'mode_multi_normal', -61, 2, 2, 9, 3]
    shop = result['shop']
    assert (shop['coin'], shop['refreshPrice'], shop['freeRefreshRemaining'], shop['refreshSeq']) == (0, 2, 0, 7)
    assert shop['items'] == [{'chessId': 'chess_test', 'slotId': 1, 'price': 3, 'isFrozen': False}]
    assert 'battleClock' not in result


def test_active_join_id_agrees_before_emitting_a_private_digest():
    from hashlib import sha256

    memory = SceneMemory()
    memory.put(memory.server, 0xA0, '<Q', memory.string('match-123'))
    memory.put(memory.server, 0x70, '<Q', memory.string('match-456'))
    assert '_serverMatchDigest' not in memory.capture().read()
    memory.put(memory.server, 0x70, '<Q', memory.string('match-123'))
    assert memory.capture().read()['_serverMatchDigest'] == sha256(b'match-123').hexdigest()


def test_partial_domain_is_omitted_instead_of_guessing_empty_or_zero():
    memory = SceneMemory()
    memory.put(memory.shop, 0x30, '<Q', 0)
    result = memory.capture().read()
    assert 'shop' not in result and result['round'] == 9
    assert 'sceneIssues' not in result


def test_equipment_uses_seat_inventory_and_operator_instance_not_template():
    memory = SceneMemory()
    runtime = memory.wrapper(0x30, 'AutoChessBattleScenePlayerRunTimeData', 'ScenePlayerRunTimeData')
    player = memory.obj('RunTimeScenePlayerData')
    memory.put(runtime, 0x10, '<Q', memory.vector('<i4xQ', [(2, player)], 'ListDict`2'))
    memory.put(memory.link(player, 0x20, 'RunTimeScenePlayerStatus'), 0x10, '<i', 2)
    board = memory.link(player, 0x28, 'PlayerBattleData')
    memory.put(board, 0x28, '<Q', memory.vector('<Q', []))
    gear = memory.obj('EquipChess')
    memory.put(gear, 0x10, '<i4xQ', 55, memory.string('chess_equip_a'))
    memory.put(board, 0x18, '<Q', memory.vector('<Q', [(gear,)]))
    cards = []
    for instance, slots in [(10, [(55,)]), (11, []), (12, [(99,)])]:
        piece = memory.obj('CharChess')
        memory.put(piece, 0x10, '<i4xQQ', instance, memory.vector('<i', slots), memory.string('chess_char_a'))
        cards.append((piece,))
    memory.put(board, 0x10, '<Q', memory.vector('<Q', cards))
    sample = memory.capture().read()
    assert [r.get('equipment') for r in sample['lineup']] == [['chess_equip_a'], [], None]


def test_shop_mixed_freeze_is_not_reported_as_all_unfrozen_and_checks_array_shape():
    from core.pc.pc_domains import PcMemoryView

    memory = SceneMemory()
    group = []
    for slot, frozen in ((3, True), (1, False)):
        item = memory.obj('ChessGoods')
        memory.put(item, 0x10, '<QiiB', memory.string('chess_' + str(slot)), slot, 3, frozen)
        group.append((item,))
    goods = memory.vector('<Q', group)
    memory.put(memory.shop, 0x30, '<Q', goods)
    capture = memory.capture()
    snapshot = capture.read()['shop']
    assert snapshot['frozen'] is None
    assert [(item['slotId'], item['isFrozen']) for item in snapshot['items']] == [(1, False), (3, True)]
    backing = PcMemoryView(memory).pointer(goods + 0x10)
    memory.put(backing, 0x10, '<Q', 1)
    broken = capture.read()
    assert 'shop' not in broken and broken['sceneIssues'] == {'shop': 'CAPTURE.READ_FAILED'}
    memory.put(backing, 0x10, '<Q', 0)
    recovered = capture.read()
    assert 'sceneIssues' not in recovered and recovered['shop'] == snapshot


def test_observer_and_round_rechecked_even_without_a_clock(monkeypatch):
    from core.pc import pc_garrison_data, pc_garrison_report

    memory = SceneMemory()
    original = memory.read

    def switched(address, size):
        value = original(address, size)
        if address <= memory.shop + 0x14 < address + size:
            memory.put(memory.state, 0x20, '<i', 1)
        return value

    def obsolete(*_args, **_kwargs):
        pytest.fail('Obsolete scene must not enumerate forecast or report evidence')

    monkeypatch.setattr(memory, 'read', switched)
    monkeypatch.setattr(pc_garrison_data, 'forecast', obsolete)
    monkeypatch.setattr(pc_garrison_report, 'read_report', obsolete)
    with pytest.raises(InconsistentPcFrame):
        memory.capture().read()


def test_uninitialized_service_and_unknown_build():
    memory = SceneMemory()
    memory.put(memory.root_slot, 0, '<Q', 0)
    assert memory.capture().read() is None
    with pytest.raises(UnsupportedPcLayout):
        PcGarrisonReader.from_battle(SimpleNamespace(_profile={'source_info': {'binary_sha256': 'unknown'}}))


def test_map_crop_preserves_bottom_left_and_original_tile_fields():
    from core.pc.pc_garrison_battle import map_view

    tiles = [[{'tileKey': f'{x},{y}'} for x in range(4)] for y in range(3)]
    data = {'tiles': tiles, 'rows': 3, 'cols': 4}
    got = map_view(data, {(1, 1), (2, 2)})
    assert (got['originX'], got['originY'], got['rows'], got['cols'], got['scope']) == (1, 1, 2, 2, 'current')
    assert {(row['row'], row['col'], row['tileKey']) for row in got['tiles']} == {
        (0, 0, '1,1'),
        (0, 1, '2,1'),
        (1, 0, '1,2'),
        (1, 1, '2,2'),
    }
    assert map_view(data, set())['scope'] == 'whole'
    from core.pc.pc_domains import PcReadError

    with pytest.raises(PcReadError):
        map_view(data, {(-1, 0)})


def test_chess_instance_in_battle_grid_requires_matching_registered_entity_uid():
    from core.pc.pc_garrison_battle import chess_state
    from core.pc.pc_domains import PcMemoryView, PcReadError

    memory = SceneMemory()
    center = memory.obj('AutoChessDataCenter')
    board = memory.link(center, 0xE8, 'AutoChessBattleDataModel')
    pieces = memory.link(board, 0x18, 'ChessMapInfo')
    unit = memory.obj('Character')
    memory.put(unit, 0x18, '<I', 37)
    memory.put(unit, 0x24, '<BB', 1, 1)
    # The real Character is larger than the fixture's default memory region.
    memory.region(unit + 0x278, 1)
    pawn = memory.obj('ChessInst')
    memory.put(pawn, 0x10, '<i4xQiiiii', 9, memory.string('chess_test'), 0, 3, 2, 0, 1)
    memory.put(pawn, 0x50, '<QI', unit, 37)
    memory.put(pieces, 0x18, '<Q', memory.vector('<i4xQ', [(3 * 65536 + 2, pawn)], 'ListDict`2'))
    mem = PcMemoryView(memory)
    domain = SimpleNamespace(
        memory=mem, _unit_roster=lambda *_: ([(unit, 37)], lambda: None), _offset=lambda *_: 0x158
    )
    result = chess_state(domain, 1, center, 1, 1, 4, {(2, 3)}, set(), 12)
    assert result['deployed'][0]['entityUid'] == 37 and result['sourceFrame'] == 12
    domain._unit_roster = lambda *_: ([(unit, 47)], lambda: None)
    with pytest.raises(PcReadError, match='entity_replaced'):
        chess_state(domain, 1, center, 1, 1, 4, {(2, 3)}, set(), 12)
    prep = chess_state(domain, 1, center, 1, 2, 3, {(2, 3)}, {(2, 3)}, 12)
    assert 'formation' not in prep and prep['hand'][0]['id'] == 9


def test_preview_forecast_and_roster_survive_missing_boss_reference(monkeypatch):
    now = [1.]
    monkeypatch.setattr('core.pc.pc_garrison.monotonic', lambda: now[0])
    memory = SceneMemory()
    runtime = memory.wrapper(0x30, 'AutoChessBattleScenePlayerRunTimeData', 'ScenePlayerRunTimeData')
    player = memory.obj('RunTimeScenePlayerData')
    memory.put(runtime, 0x10, '<Q', memory.vector('<i4xQ', [(2, player)], 'ListDict`2'))
    status = memory.link(player, 0x20, 'RunTimeScenePlayerStatus')
    memory.put(status, 0x10, '<iiB', 2, 23, 0)
    board = memory.link(player, 0x28, 'PlayerBattleData')
    pawn = memory.obj('CharChess')
    memory.put(pawn, 0x10, '<i12xQ', 12, memory.string('chess_char_test'))
    place = memory.obj('ChessPositionInfo')
    memory.put(place, 0x10, '<iiii', 12, 65538, 0, 3)
    memory.put(board, 0x10, '<Q', memory.vector('<Q', [(pawn,)]))
    memory.put(board, 0x28, '<Q', memory.vector('<Q', [(place,)]))
    static = memory.wrapper(0x18, 'AutoChessScenePlayerStaticData', 'ScenePlayerStaticData')
    entry = memory.obj('StaticScenePlayerData')
    memory.put(entry, 0x10, '<i', 2)
    memory.put(entry, 0x20, '<Q', memory.string('band_6'))
    memory.put(memory.link(entry, 0x38, 'PlayerCard'), 0x10, '<Q', memory.string('样本'))
    memory.put(static, 0x10, '<Q', memory.vector('<i4xQ', [(2, entry)], 'ListDict`2'))
    preview = memory.wrapper(0x20, 'AutoChessBattleSceneRoundEnemyData', 'SceneRoundEnemyData')
    units = []
    for number, enemies in [(9, 4), (14, 3), (15, 0)]:
        unit = memory.obj('RoundEnemy')
        memory.put(unit, 0x10, '<i4xQiii', 1, memory.string(f'enemy_{number}'), 6, enemies, number)
        units.append((unit,))
    memory.put(preview, 0x10, '<Q', memory.vector('<Q', units))
    memory.put(memory.game, 0x18, '<QQ', memory.string('boss_normal'), 0xEEEEEEEE)
    reader = memory.capture()
    result = reader.read()
    assert result['players'] == [
        {
            'seat': 2,
            'name': '样本',
            'bandId': 'band_6',
            'hp': 23,
            'gameStateCode': 0,
            'connectionCode': 0,
            'gameFinished': False,
        }
    ]
    assert result['lineup'][0]['position'] == {'x': 2, 'y': 1, 'code': 65538, 'directionCode': 3}
    assert result['enemyPreview'][0]['enemyId'] == 'enemy_9'
    forecast = result['enemyForecast']
    assert result['sceneIssues'] == {'enemyForecast': 'CAPTURE.READ_FAILED'}
    assert reader.read()['sceneIssues'] == result['sceneIssues']
    memory.put(memory.game,0x20,'<Q',memory.string('hidden_boss'))
    now[0] += 2.1
    recovered = reader.read()
    assert 'sceneIssues' not in recovered and recovered['enemyForecast']['hiddenBossId'] == 'hidden_boss'
    assert forecast['rounds'] == [9, 14] and [item['count'] for item in forecast['items']] == [4, 3]
    assert forecast['bossId'] == 'boss_normal' and 'hiddenBossId' not in forecast


@pytest.mark.parametrize(
    'phase,scene_round,center_round,accepted',
    [(8, 0, 16, True), (7, 0, 16, False), (8, 0, 100, False), (3, 9, 9, True)],
)
def test_data_center_is_bound_to_the_correct_match_and_terminal_round(phase, scene_round, center_round, accepted):
    from core.pc.pc_domains import PcMemoryView, PcReadError
    from core.pc.pc_garrison import _manager, _scope

    memory = SceneMemory()
    controller = memory.obj('BattleController')
    memory.region(controller, 0x300)
    singleton = memory.link(controller, 0x2E8, 'SingletonHost')
    manager = memory.obj('AutoChessGameManager')
    memory.put(singleton, 0x10, '<Q', memory.dictionary('<iiQQ', [(123, -1, 123, manager)]))
    center = memory.link(manager, 0x40, 'AutoChessDataCenter')
    memory.put(manager, 0x20, '<i', phase)
    memory.put(center, 0x38, '<ii', 2, center_round)
    memory.put(center, 0x50, '<Q', memory.string('mode_multi_normal'))
    memory.put(center, 0x98, '<i4xQ', -61, memory.string('act3autochess_m04'))
    memory.put(memory.state, 0x10, '<ii', phase, scene_round)
    mem = PcMemoryView(memory)
    clock = SimpleNamespace(identity=(controller, 1, 'm04'))
    scope = _scope(mem, memory.root_slot)
    if accepted:
        assert _manager(mem, clock, scope) == (manager, center)
        memory.put(center, 0x98, '<i', 33)
    with pytest.raises(PcReadError, match='scope_changed'):
        _manager(mem, clock, scope)


def test_dynamic_shop_uses_matching_seat_and_squad_identity():
    from core.pc.pc_domains import PcMemoryView
    from core.pc.pc_garrison_battle import shop_identities

    memory = SceneMemory()
    center = memory.obj('AutoChessDataCenter')
    model = memory.link(center, 0xD0, 'AutoChessSquadModel')
    entries = []
    for seat, char_id in [(1, 'char_002_amiya'), (2, 'char_003_kalts')]:
        squad = memory.obj('ChessSquad')
        memory.put(squad, 0x64, '<i', 1)
        inst = memory.link(squad, 0x38, 'AdvancedCharacterInst')
        memory.put(inst, 0x10, '<Q', memory.string(char_id))
        group = memory.vector('<QQ', [(memory.string('chess_char_role'), squad)], 'ListDict`2')
        entries.append((seat, seat, group))
    memory.put(model, 0x18, '<Q', memory.dictionary('<i4xi4xQ', entries))
    assert shop_identities(PcMemoryView(memory), center, 2, [{'chessId': 'chess_char_role'}]) == {
        'chess_char_role': {'squadType': 1, 'characterId': 'char_003_kalts'}
    }


def test_cropped_runtime_map_reuses_only_base_tiles_in_the_same_clock_generation():
    from tools.game_data import load_offsets

    memory = SceneMemory()
    controller = memory.obj('BattleController')
    memory.region(controller, 0x300)
    registry = memory.link(controller, 0x2E8, 'SingletonHost')
    manager = memory.obj('AutoChessGameManager')
    memory.put(registry, 0x10, '<Q', memory.dictionary('<iiQQ', [(12, -1, 12, manager)]))
    center = memory.link(manager, 0x40, 'AutoChessDataCenter')
    memory.put(manager, 0x20, '<i', 3)
    memory.put(center, 0x38, '<ii', 2, 9)
    memory.put(center, 0x50, '<Q', memory.string('mode_multi_normal'))
    memory.put(center, 0x98, '<i4xQ', -61, memory.string('act3autochess_m04'))
    stage_map = memory.link(controller, 0x28, 'Map')
    data = memory.link(stage_map, 0x58, 'MapData')
    cells = memory.link(data, 0x10, 'Int16[,]')
    definitions = memory.link(data, 0x18, 'TileData[]')
    bounds = memory.obj(None)
    memory.put(bounds, 0, '<Qi4xQi4x', 2, 0, 2, 0)
    memory.put(cells, 0x10, '<QQ4h', bounds, 4, 0, 1, 0, 0)
    tiles = [memory.obj('TileData') for _ in range(2)]
    memory.put(definitions, 0x18, '<QQQ', 2, *tiles)
    for tile, name in zip(tiles, ('floor', 'goal')):
        memory.put(tile, 0x10, '<Q', memory.string(name))
    area = memory.link(manager, 0x70, 'AutoChessMapAreaManager')
    grid = memory.link(area, 0x10, 'HashSet`1')
    slots = memory.obj(None)
    memory.put(grid, 0x18, '<Qii', slots, 1, 1)
    memory.put(slots, 0x18, '<Q4i', 1, 15, -1, 1, 1)
    clock = SimpleNamespace(identity=(controller, 1, 'm04'), frame=30, game_time=1.0)
    reader = PcGarrisonReader(
        SimpleNamespace(_memory=memory, _profile=load_offsets('pc_x64'), read=lambda: clock), memory.root_slot
    )
    reads = []
    original = memory.read

    def recording(address, size):
        if address == cells + 0x20:
            reads.append(address)
        return original(address, size)

    memory.read = recording
    first = reader.read()
    assert first['map']['scope'] == 'current'
    assert (first['map']['originX'], first['map']['originY'], first['map']['tiles'][0]['tileKey']) == (
        1,
        1,
        'goal',
    )
    assert first['battleClock'] == {'sourceFrame': 30, 'seconds': 1.0}
    assert reader.read_clock(first['_clockScope']) == {'sourceFrame': 30, 'seconds': 1.0}
    assert reader.read_clock('other-battle') is None
    memory.put(memory.state, 0x20, '<i', 1)
    assert reader.read_clock(first['_clockScope']) is None
    memory.put(memory.state, 0x20, '<i', 2)
    assert 'previewUnits' not in first and first['shop']['coin'] == 0
    assert len(reads) == 1
    # Same base grid and clock. The observer's warzone can still change its bounds.
    memory.put(slots, 0x20, '<4i', 0, -1, 0, 0)
    assert reader.read()['map']['tiles'][0]['tileKey'] == 'floor'
    assert len(reads) == 1
    clock.frame = 1
    assert reader.read()['battleClock']['sourceFrame'] == 1
    assert len(reads) == 2

def test_verified_report_survives_forecast_crossing_into_assist(monkeypatch):
    from core.pc import pc_garrison_data as dto
    from core.pc import pc_garrison_report
    memory = SceneMemory()
    memory.put(memory.state, 0x10, '<i', 4)
    reader = memory.capture()
    monkeypatch.setattr(dto, 'players', lambda *_: [{'seat': 2, '_accountDigest': 'aa' * 32}])
    def report(*args, phase, **kwargs):
        if phase == 4:
            return {'selfBattle': {'seat': 2, 'finished': True, 'escapedIds': [92]}}
        return {}
    monkeypatch.setattr(pc_garrison_report, 'read_report', report)
    def changed_after_report(*args):
        memory.put(memory.state, 0x10, '<i', 5)
        return {}
    monkeypatch.setattr(dto, 'forecast', changed_after_report)
    with pytest.raises(InconsistentPcFrame):
        reader.read()
    following = reader.read()
    assert following['phase'] == 5 and 'reportEvidence' not in following
    previous, = following['_reportTransitions']
    assert previous['phase'] == 4 and previous['round'] == 9
    assert previous['reportEvidence']['selfBattle']['escapedIds'] == [92]
    assert '_reportTransitions' not in reader.read()


@pytest.mark.parametrize('next_phase,next_round', [(5, 9), (7, 9), (3, 10)])
def test_self_battle_tail_can_keep_a_peer_finish_at_the_handoff(monkeypatch, next_phase, next_round):
    from backend.app.services.garrison_pc_session import PcMemorySession
    from core.pc import pc_garrison as garrison
    from core.pc import pc_garrison_data as dto
    from core.pc import pc_garrison_report

    memory = SceneMemory()
    server_match = memory.string('match-verified')
    memory.put(memory.server, 0x70, '<Q', server_match)
    memory.put(memory.server, 0xA0, '<Q', server_match)
    memory.put(memory.state, 0x10, '<i', 4)
    reader = memory.capture()
    clock = SimpleNamespace(identity=(1, 2, 'test'), frame=100, game_time=3.)
    reader.reader.read = lambda: clock
    monkeypatch.setattr(garrison, '_manager', lambda *_: (10, 20))
    monkeypatch.setattr(reader, '_battle_fields', lambda *_: {})
    monkeypatch.setattr(dto, 'players', lambda *_: [{'seat': 2, '_accountDigest': 'aa' * 32},
                                                {'seat': 3, '_accountDigest': 'bb' * 32}])
    monkeypatch.setattr(dto, 'forecast', lambda *_: {})
    running = [{'seat': 3, 'finished': False, 'escapedIds': []}]
    final = [{'seat': 3, 'finished': True, 'escaped': 0, 'escapedIds': []}]

    def report(*args, phase, **kwargs):
        return {'selfBattles': running, '_selfBattleStamp': 123} if phase == 4 else {}

    def tail(view, center, own, started, stamp):
        assert (center, own, started, stamp) == (20, 2, frozenset({3}), 123)
        return {'selfBattles': final}

    monkeypatch.setattr(pc_garrison_report, 'read_report', report)
    monkeypatch.setattr(pc_garrison_report, 'read_self_battle_tail', tail)
    before = reader.read()
    assert before['reportEvidence']['selfBattles'] == running
    session, owner = PcMemorySession(), (1, 2.)
    initial = session.update(before, '2026-12-06T12:00:00+00:00', owner)
    assert 3 not in initial['betaReport']['rounds'][9].get('leaks', {})
    memory.put(memory.state, 0x10, '<ii', next_phase, next_round)
    after = reader.read()
    if next_phase in (5, 7):
        assert after['reportEvidence']['selfBattles'] == final
    else:
        prior, = after['_reportTransitions']
        assert (prior['round'], prior['phase']) == (9, 4)
        assert prior['_serverMatchDigest'] == after['_serverMatchDigest']
        assert prior['reportEvidence']['selfBattles'] == final
    assert reader.read().get('_reportTransitions') is None
    updated = session.update(after, '2026-12-06T12:00:01+00:00', owner)
    assert updated['betaReport']['rounds'][9]['phase'] == ('assist' if next_phase == 5 else 'settle')
    assert updated['betaReport']['rounds'][9]['leaks'] == {3: 0}
    if next_round != 9:
        assert 'leaks' not in updated['betaReport']['rounds'][next_round]
