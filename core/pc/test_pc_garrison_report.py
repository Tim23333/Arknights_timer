"""Independent PC 2.8.01 layout fixtures for phase-specific garrison report evidence."""
from struct import calcsize

import pytest

from core.pc.pc_domains import PcMemoryView, PcReadError
from core.pc.pc_garrison_data import FieldView
from core.pc.pc_garrison_report import read_report, read_self_battle_tail
from core.pc.test_pc_domains import LayoutMemory


class ReportFixture(LayoutMemory):
    def __init__(self):
        super().__init__()
        self.view = PcMemoryView(self)
        self.view.read_klass_name = self.classes.get
        self.view.read_ustring = lambda address: self.strings.get(address, '')
        self.center = self.obj('AutoChessDataCenter')
        self.scene = self.obj('AutoChessBattleSceneData')

    def obj(self, name):
        addr = 0x10000 + 0x1000 * len(self.ranges)
        self.region(addr, 0x200, name)
        return addr

    def branch(self, parent, offset, name):
        obj = self.obj(name)
        self.put(parent, offset, '<Q', obj)
        return obj

    def items(self, parent, offset, fmt, rows, klass='List`1'):
        head = self.branch(parent, offset, klass)
        array = self.branch(head, 0x10, 'Array')
        self.put(head, 0x18, '<i', len(rows))
        self.put(array, 0x18, '<i', len(rows))
        for i, row in enumerate(rows):
            self.put(array, 0x20 + i * calcsize(fmt), fmt, *row)
        return head

    def sample(self, phase, **options):
        return read_report(self.view, 0, self.center, self.scene, phase=phase, round_no=8, self_seat=2, **options)

    def dictionary(self, parent, offset, fmt, rows):
        head = self.branch(parent, offset, 'Dictionary`2')
        array = self.branch(head, 0x18, 'Entries')
        self.put(head, 0x20, '<4i', len(rows), 0, 0, 0)
        self.put(array, 0x18, '<i', len(rows))
        for index, row in enumerate(rows):
            self.put(array, 0x20 + index * calcsize(fmt), fmt, index, *row)


def test_preparation_uses_the_previous_round_costs_and_rejects_duplicate_seats():
    f = ReportFixture()
    f.dictionary(f.center, 0x40, '<i4xii', [(2, 0), (4, 3)])
    assert f.sample(101) == {'hpCosts': {2: 0, 4: 3}}
    f.dictionary(f.center, 0x40, '<i4xii', [(2, 0), (2, 1)])
    assert f.sample(101) == {}


def test_preparation_can_report_synchronized_costs_without_battle_manager():
    f = ReportFixture()
    state = f.obj('SceneStateData')
    f.dictionary(state, 0x28, '<i4xii', [(1, 0), (3, 6)])
    assert read_report(f.view, 0, 0, f.scene, phase=3, round_no=2, self_seat=2, state=state) == {
        'hpCosts': {1: 0, 3: 6},
    }


def test_peer_status_requires_a_running_scheduler_then_an_observed_finish():
    f = ReportFixture()
    status = f.branch(f.center, 0xF0, 'AutoChessBattleStatusDataModel')
    peer = f.obj('SelfBattleRoundStatus')
    unattended = f.obj('SelfBattleRoundStatus')
    f.dictionary(status, 0x20, '<i4xi4xQ', [(1, peer), (3, unattended)])
    f.branch(peer, 0x38, 'Scheduler')
    f.put(peer, 0x10, '<iB3xii', 3, 0, 1, 1)
    assert [row['seat'] for row in f.sample(4)['selfBattles']] == [1]
    f.put(peer, 0x14, '<B', 1)
    f.put(unattended, 0x14, '<B', 1)
    assert 'selfBattles' not in f.sample(5)
    row, = f.sample(5, started_seats=frozenset({1}))['selfBattles']
    assert (row['seat'], row['finished'], row['escaped']) == (1, True, 1)


def test_self_battle_tail_requires_the_same_game_battle_start():
    f = ReportFixture()
    status = f.branch(f.center, 0xF0, 'AutoChessBattleStatusDataModel')
    witnessed = f.obj('SelfBattleRoundStatus')
    other = f.obj('SelfBattleRoundStatus')
    f.put(status, 0x28, '<Q', 413)
    f.dictionary(status, 0x20, '<i4xi4xQ', [(1, witnessed), (3, other)])
    for obj in (witnessed, other):
        f.put(obj, 0x10, '<iB3xii', 3, 1, 3, 0)
        f.items(obj, 0x20, '<i', [])
        f.items(obj, 0x28, '<i', [])

    row, = read_self_battle_tail(f.view, f.center, 2, frozenset({1}), 413)['selfBattles']
    assert row == {'seat': 1, 'finished': True, 'total': 3, 'killed': 3, 'escaped': 0,
                   'escapedIds': [], 'escapedTokenIds': [], 'escapedEnemies': []}
    f.put(status, 0x28, '<Q', 414)
    assert read_self_battle_tail(f.view, f.center, 2, frozenset({1}), 413) == {}


@pytest.mark.parametrize('failed_member', [None, 'actionIndex', 'enemyDetails'])
def test_finish_and_escape_detail_require_the_observed_start_of_this_round(monkeypatch, failed_member):
    f = ReportFixture()
    issues = {}
    f.view = FieldView(f, issues, 'reportEvidence')
    f.view.read_klass_name = f.classes.get
    f.view.read_ustring = f.strings.__getitem__
    status = f.branch(f.center, 0xF0, 'AutoChessBattleStatusDataModel')
    home = f.obj('SelfBattleRoundStatus')
    f.put(status, 0x28, '<Q', 413)
    f.dictionary(status, 0x20, '<i4xi4xQ', [(2, home)])
    f.put(home, 0x10, '<iB3xii', 10, 1, 8, 2)
    f.items(home, 0x20, '<i', [(21,), (22,)])
    f.items(home, 0x28, '<i', [])
    data = f.branch(f.center, 0x78, 'SelfBattleData')
    unit = f.obj('SelfEnemyInfo')
    name = f.branch(unit, 0x18, 'String')
    f.strings[name] = 'enemy_alpha'
    f.put(unit, 0x10, '<i', 21)
    f.put(unit, 0x18, '<QB3xii', name, 0, 13, 7)
    other = f.obj('SelfEnemyInfo')
    f.put(other, 0x10, '<i', 22)
    f.put(other, 0x18, '<QB3xii', name, 0, 14, 9)
    holder = f.obj('Holder')
    listing = f.items(holder, 0x10, '<Q', [(unit,), (other,)])
    f.items(data, 0x10, '<i4xQ', [(2, listing)], 'ListDict`2')
    assert 'selfBattle' not in f.sample(4)
    unpack = f.view.unpack
    def read(address, fmt):
        if (address, fmt) == {'actionIndex': (other + 0x28, '<i'),
                              'enemyDetails': (other + 0x18, '<QB3xi')}.get(failed_member):
            raise PcReadError('invalid_garrison_report')
        return unpack(address, fmt)
    monkeypatch.setattr(f.view, 'unpack', read)
    seen = f.sample(5, self_started=True)['selfBattle']
    assert seen['escapedIds'] == [21, 22] and seen['escapedTokenIds'] == []
    expected = [dict(instance=21, actionIndex=7, enemyId='enemy_alpha', isSpecial=False, effectInstanceId=13)]
    second = dict(instance=22, actionIndex=None if failed_member == 'actionIndex' else 9)
    if failed_member != 'enemyDetails':
        second.update(enemyId='enemy_alpha', isSpecial=False, effectInstanceId=14)
    assert seen['escapedEnemies'] == [*expected, second]
    tail = read_self_battle_tail(f.view, f.center, 2, frozenset({2}), 413)
    assert tail['selfBattle']['escapedEnemies'] == [*expected, second]
    failures = {key for key in issues if key.startswith('reportEvidence_selfBattle_escapedEnemies')}
    assert failures == ({f'reportEvidence_selfBattle_escapedEnemies_{failed_member}'} if failed_member else set())


def test_settlement_uses_status_seat_even_when_the_outer_player_index_is_zero():
    f = ReportFixture()
    wrap = f.branch(f.scene, 0x30, 'AutoChessBattleScenePlayerRunTimeData')
    runtime = f.branch(wrap, 0x18, 'ScenePlayerRunTimeData')
    player = f.obj('RunTimeScenePlayerData')
    status = f.branch(player, 0x20, 'RunTimeScenePlayerStatus')
    f.put(status, 0x10, '<i', 2)
    f.put(status, 0x2C, '<i', 777)
    f.items(runtime, 0x10, '<i4xQ', [(2, player)], 'ListDict`2')
    assert f.sample(7)['bossDamage'] == {2: 777}
    f.put(status, 0x10, '<i', 3)
    assert 'bossDamage' not in f.sample(7)


def test_boss_board_preserves_per_chess_rows_and_zero_damage():
    f = ReportFixture()
    boss = f.branch(f.center, 0x88, 'BossBattleData')
    f.put(boss, 0x10, '<i', 408)
    stats = f.branch(f.center, 0xF0, 'AutoChessBattleStatusDataModel')
    item = f.obj('AutoChessBossDamageDataItemModel')
    f.put(item, 0x10, '<iii', 2, 21, 0)
    f.items(stats, 0x48, '<Q', [(item,)])
    assert f.sample(6) == {'bossHp': 408, 'bossBoard': [{'player': 2, 'identifier': 21, 'damage': 0}]}
    f.put(item, 0x10, '<i', 15)
    assert f.sample(6) == {'bossHp': 408}


def test_assist_preserves_empty_escape_list_and_real_participants():
    f = ReportFixture()
    help_data = f.branch(f.center, 0x80, 'HelpBattleData')
    f.items(help_data, 0x10, '<i', [(2,), (4,)])
    f.items(help_data, 0x18, '<Q', [])
    result = f.sample(5)
    assert result['escapeContext'] == {'participants': [2, 4], 'items': []}
    assert result['escapes'] == []
    assert 'bossBoard' not in result


def test_assist_identifies_failed_leaf_without_discarding_participants():
    f = ReportFixture()
    issues = {}
    f.view = FieldView(f, issues, 'reportEvidence')
    f.view.read_klass_name = f.classes.get
    help_data = f.branch(f.center, 0x80, 'HelpBattleData')
    f.items(help_data, 0x10, '<i', [(2,)])
    enemy = f.obj('EscapedEnemyInfo')
    f.put(enemy, 0x10, '<i', 12)
    f.put(enemy, 0x28, '<iB3xi', 2, 0, 99)
    f.items(help_data, 0x18, '<Q', [(enemy,)])
    assert f.sample(5) == {'escapeContext': {'participants': [2]}}
    assert issues == {'reportEvidence_escapes_killedByPlayer': 'CAPTURE.READ_FAILED'}


@pytest.mark.parametrize('name,special,expected_issue', [
    ('', 1, None),
    ('invalid enemy id!', 1, 'reportEvidence_escapes_enemyId'),
    ('enemy_ok', 2, 'reportEvidence_escapes_isSpecial'),
])
def test_optional_escape_fields_keep_independent_evidence(name, special, expected_issue):
    f = ReportFixture()
    issues = {}
    f.view = FieldView(f, issues, 'reportEvidence')
    f.view.read_klass_name = f.classes.get
    f.view.read_ustring = f.strings.__getitem__
    help_data = f.branch(f.center, 0x80, 'HelpBattleData')
    f.items(help_data, 0x10, '<i', [(2,)])
    enemy = f.obj('EscapedEnemyInfo')
    addr = f.branch(enemy, 0x18, 'String')
    f.strings[addr] = name
    f.put(enemy, 0x10, '<i', 12)
    f.put(enemy, 0x18, '<QB3xi', addr, special, 77)
    f.put(enemy, 0x28, '<iB3xi', 2, 1, -1)
    f.items(help_data, 0x18, '<Q', [(enemy,)])
    row, = f.sample(5)['escapes']
    assert (row['instance'], row['owner'], row['token'], row['effectInstanceId']) == (12, 2, True, 77)
    assert row['enemyId'] == ('enemy_ok' if name == 'enemy_ok' else None)
    assert row.get('isSpecial') == (True if special == 1 else None)
    assert issues == ({expected_issue: 'CAPTURE.READ_FAILED'} if expected_issue else {})


def test_settlement_requires_a_synchronized_terminal_record():
    f = ReportFixture()
    wrap = f.branch(f.scene, 0x60, 'AutoChessBattleSceneSettleData')
    data = f.branch(wrap, 0x18, 'SettleData')
    f.put(data, 0x10, '<B3xi', 1, 1)
    row = f.obj('BossSettleRecord')
    name = f.branch(row, 0x10, 'String')
    f.strings[name] = 'boss_a'
    f.put(row, 0x18, '<BB', 1, 1)
    f.items(data, 0x18, '<Q', [(row,)])
    end = f.sample(8)['settlement']
    assert end['terminal'] and end['endingStatus'] == 3
    assert end['bosses'] == [{'bossId': 'boss_a', 'enemyId': None, 'defeated': True, 'hidden': True}]
    f.put(data, 0x10, '<B', 0)
    assert f.sample(8)['settlement']['terminal'] is False


def test_unnumbered_settlement_keeps_the_round_of_the_verified_derived_model():
    f = ReportFixture()
    data = f.branch(f.center, 0x110, 'AutoChessSettleDataModel')
    f.put(f.center, 0x3C, '<i', 12)
    f.put(data, 0x28, '<i', 4)
    result = read_report(f.view, 0, f.center, f.scene, phase=8, round_no=0, self_seat=2)
    assert result['settlement']['round'] == 12
    assert result['settlement']['terminal'] is None

def test_stable_help_rows_keep_identities_without_attributing_an_unstable_kill():
    from core.pc.pc_garrison_report import stable_report_field
    before = [{'owner': 1, 'instance': 42, 'token': False, 'killer': -1}, {'owner': 2, 'instance': 43, 'token': False, 'killer': 3}]
    after = [before[1], {**before[0], 'killer': 4}]
    rows = stable_report_field('escapes', before, after)
    assert rows == [{k: v for k, v in before[0].items() if k != 'killer'}, before[1]]
    assert stable_report_field('escapes', before, after[:1]) is None


def test_synchronized_help_module_revision_and_ids_have_separate_provenance_from_live_kills():
    f = ReportFixture()
    synced = f.branch(f.scene, 0x50, 'AutoChessBattleSceneHelpBattleData')
    f.put(synced, 0x10, '<i', 4)
    assert f.sample(4)['syncHelpVersion'] == (f.scene, synced, 4)
    active = f.branch(f.center, 0x80, 'HelpBattleData')
    anchor = f.branch(synced, 0x18, 'HelpBattleData')
    unit = f.obj('EscapedEnemyInfo')
    f.put(unit, 0x10, '<i', 42)
    f.put(unit, 0x28, '<iB3xi', 3, 0, 2)
    f.items(anchor, 0x18, '<Q', [(unit,)])
    f.items(active, 0x10, '<i', [(1,), (2,)])
    f.items(active, 0x18, '<Q', [])
    assert f.sample(5)['syncHelpInstances'] == [(3, 42, False)]
    assert f.sample(5)['escapes'] == []
