import pytest

from core.pc.pc_domains import PcReadError
from core.pc.pc_garrison_data import record_issue
from core.pc.pc_garrison_enemies import live_enemies, preview_units
from core.pc.test_pc_domains import LayoutMemory


BATTLE, UNIT_MANAGER, UNORDERED, ARRAY = 0x10000, 0x11000, 0x12000, 0x13000
MANAGER, AREA, PREVIEW = 0x14000, 0x15000, 0x16000
REGULAR, SPECIAL = 0x17000, 0x19000
ENEMY, SECOND, ATTR, VALUES = 0x20000, 0x21000, 0x23000, 0x24000
SKILLS, SKILL, DATA = 0x25000, 0x26000, 0x27000


def refs(mem, address, rows):
    mem.region(address, 0x20, 'List`1')
    mem.region(address + 0x1000, 0x100)
    mem.put(address, 0x10, '<Qii', address + 0x1000, len(rows), 1)
    mem.put(address + 0x1000, 0x18, '<Q', len(rows))
    for index, (unit, uid) in enumerate(rows):
        mem.put(address + 0x1000, 0x20 + index * 16, '<QI4x', unit, uid)


@pytest.fixture
def scene(monkeypatch):
    mem = LayoutMemory()
    for p, size, kind in ((BATTLE, 0x300, 'BattleController'), (UNIT_MANAGER, 0x28, 'UnitManager'),
                          (UNORDERED, 0x30, 'UnorderedArray`1'), (ARRAY, 0x30, 'Unit[]'),
                          (MANAGER, 0x100, 'AutoChessGameManager'), (AREA, 0x30, 'AutoChessMapAreaManager'),
                          (PREVIEW, 0x50, 'AutoChessEnemyPreviewManager'), (ATTR, 0x100, 'Attributes'),
                          (VALUES, 0x20 + 4 * 0x28, 'ObscuredFP[]'), (SKILLS, 0x28, 'EnemySkill[]'),
                          (SKILL, 0x90, 'EnemySkillWithCooldownVariable'), (DATA, 0x20, 'ESkillData')):
        mem.region(p, size, kind)
    mem.put(BATTLE, 0x2C0, '<Q', UNIT_MANAGER)
    mem.put(UNIT_MANAGER, 0x20, '<Q', UNORDERED)
    mem.put(UNORDERED, 0x10, '<Q8xi', ARRAY, 2)
    mem.put(ARRAY, 0x18, '<QQQ', 2, ENEMY, SECOND)
    mem.put(MANAGER, 0x70, '<Q', AREA)
    mem.put(MANAGER, 0x88, '<Q', PREVIEW)
    mem.put(PREVIEW, 0x38, '<QQ', REGULAR, SPECIAL)
    refs(mem, REGULAR, [(ENEMY, 71)])
    refs(mem, SPECIAL, [(ENEMY, 71), (SECOND, 999)])
    for i, name in enumerate(('Enemy', 'Attributes', 'ObscuredFP[]', 'EnemySkill', 'EnemySkillWithCooldownVariable')):
        mem.klass(0x30000 + i * 0x1000, name, 'Torappu.Battle', parent=0x33000 if i == 4 else 0)
    for unit, uid in ((ENEMY, 71), (SECOND, 72)):
        mem.region(unit, 0x500, 'Enemy')
        mem.put(unit, 0, '<Q', 0x30000)
        mem.put(unit, 0x18, '<I8xBB', uid, 1, 1)
        mem.put(unit, 0x40, '<q', int(12.5 * 2**32))
        mem.put(unit, 0xB0, '<Q', ATTR)
        mem.put(unit, 0x148, '<Q', 0x40000)
        mem.put(unit, 0x450, '<ff', 2.5, 1.25)
        mem.put(unit, 0x490, '<Q', SKILLS)
    mem.put(SECOND, 0x158, '<i', 1)
    mem.put(ATTR, 0, '<Q', 0x31000)
    mem.put(ATTR, 0x68, '<Q', VALUES)
    mem.put(VALUES, 0, '<Q', 0x32000)
    mem.put(VALUES, 0x18, '<Q', 4)
    for i, value in enumerate((300, 40, 0, 25)):
        mem.put(VALUES, 0x20 + 0x28 * i, '<QQB', 7, (value << 32) ^ 7, 1)
    mem.put(SKILLS, 0x18, '<QQ', 1, SKILL)
    mem.put(SKILL, 0, '<Q', 0x34000)
    mem.put(SKILL, 0x80, '<QQ', DATA, ENEMY)
    mem.put(DATA, 0x10, '<Q', 0x41000)
    mem.strings.update({0x40000: 'enemy_100', 0x41000: 'SpEffect/Attack'})
    return mem, mem.reader(monkeypatch)


def test_combat_and_preview_keep_distinct_contracts(scene):
    _, domain = scene
    shared = dict(enemyId='enemy_100', hp=12.5, maxHp=300, attack=40, defense=0, resistance=25)
    assert live_enemies(domain, BATTLE) == [dict(shared, id='71', position={'x': 2.5, 'y': 1.25})]
    assert preview_units(domain, MANAGER) == [dict(shared, instanceUid=71, skills=['SpEffect/Attack'])]


@pytest.mark.parametrize('peer', ['Character', 'Token'])
def test_self_battle_mixed_side_roster_retains_verified_enemy_and_rechecks_peer(scene, peer):
    mem, domain = scene
    mem.klass(0x35000, 'Character', 'Torappu.Battle')
    mem.klass(0x36000, 'Token', 'Torappu.Battle', parent=0x35000)
    mem.put(SECOND, 0, '<Q', 0x35000 if peer == 'Character' else 0x36000)
    assert [row['id'] for row in live_enemies(domain, BATTLE)] == ['71']
    members, verify = domain._unit_roster(BATTLE, 'enemy')
    assert members == [(ENEMY, 71)]
    mem.put(SECOND, 0x18, '<I', 73)
    with pytest.raises(PcReadError, match='unit_identity_changed'):
        verify()


def test_unverified_peer_is_retried_and_never_turns_into_a_valid_empty_sample(scene):
    mem, domain = scene
    mem.put(SECOND, 0, '<Q', 0x35000)
    with pytest.raises(PcReadError, match='unit_kind_unverified'):
        live_enemies(domain, BATTLE)
    mem.klass(0x35000, 'Character', 'Torappu.Battle')
    assert [row['id'] for row in live_enemies(domain, BATTLE)] == ['71']


def test_dirty_and_uninitialized_stats_are_absent_and_nonfinite_position_is_null(scene):
    mem, domain = scene
    mem.put(ATTR, 0x78, '<Q', 1 << 3)
    mem.put(VALUES, 0x20 + 0x28 + 16, '<B', 0)
    mem.put(ENEMY, 0x450, '<ff', float('nan'), 0)
    live, = live_enemies(domain, BATTLE)
    assert live['position'] is None and live['defense'] == 0
    assert 'resistance' not in live and 'attack' not in live
    assert 'resistance' not in preview_units(domain, MANAGER)[0]


def test_unverified_attribute_array_omits_stats_without_losing_the_unit(scene):
    mem, domain = scene
    mem.put(VALUES, 0x10, '<Q', 0xA0000)
    assert live_enemies(domain, BATTLE) == [dict(id='71', enemyId='enemy_100', hp=12.5,
                                                position=dict(x=2.5, y=1.25))]


def test_nonborn_units_empty_and_skill_availability(scene):
    mem, domain = scene
    mem.put(SKILL, 0x88, '<Q', SECOND)
    assert 'skills' not in preview_units(domain, MANAGER)[0]
    mem.put(SKILLS, 0x18, '<Q', 0)
    assert preview_units(domain, MANAGER)[0]['skills'] == []
    mem.put(ENEMY, 0x490, '<Q', 0)
    assert 'skills' not in preview_units(domain, MANAGER)[0]
    mem.put(ENEMY, 0x25, '<B', 0)
    assert live_enemies(domain, BATTLE) == [] and preview_units(domain, MANAGER) == []


@pytest.mark.parametrize('preview', [False, True])
def test_mid_read_identity_change_rejects_domain(monkeypatch, scene, preview):
    mem, domain = scene
    original = domain._decode_attributes

    def change_after(*args):
        values = original(*args)
        if preview:
            mem.put(SPECIAL + 0x1000, 0x28, '<I', 42)
        else:
            mem.put(ARRAY, 0x20, '<Q', SECOND)
        return values

    monkeypatch.setattr(domain, '_decode_attributes', change_after)
    with pytest.raises(PcReadError):
        preview_units(domain, MANAGER) if preview else live_enemies(domain, BATTLE)


def test_duplicate_live_identity_and_missing_preview_collection(scene):
    mem, domain = scene
    mem.put(SECOND, 0x158, '<i', 0)
    mem.put(SECOND, 0x18, '<I', 71)
    with pytest.raises(PcReadError) as rejected:
        live_enemies(domain, BATTLE)
    issues = {}
    record_issue(issues, 'battleEnemies', rejected.value)
    assert issues == {'battleEnemies': 'CAPTURE.READ_FAILED', 'battleEnemies_instanceUid': 'CAPTURE.READ_FAILED'}
    mem.put(PREVIEW, 0x38, '<QQ', 0, 0)
    with pytest.raises(PcReadError):
        preview_units(domain, MANAGER)
