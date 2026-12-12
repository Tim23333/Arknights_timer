import struct
from dataclasses import replace
from types import SimpleNamespace

import pytest

from core.pc.pc_battle import InconsistentPcFrame, NoPcBattle, PcBattleReader


class BattleMemory:
    def __init__(self):
        pointer = lambda value: struct.pack('<Q', value)
        controller = bytearray(0x290)
        struct.pack_into('<Q', controller, 0x160, 0x7000)
        struct.pack_into('<i', controller, 0x228, 2)
        struct.pack_into('<i', controller, 0x230, 1)
        struct.pack_into('<f', controller, 0x28C, 2.75)
        self.level_id = 'Obt/Main/level_main_05-10'
        self.regions = {
            0x1000: pointer(0x2000), 0x2010: struct.pack('<QQ', 0x8000, 0x8100),
            0x2058: pointer(0x3000), 0x20B8: pointer(0x4000), 0x30B8: pointer(0x5000),
            0x4014: struct.pack('<Iq8xf', 84, round(2.8 * 2**32), 2.8), 0x5000: pointer(0x6000),
            0x6000: pointer(0x2000) + controller[8:], 0x7000: pointer(0x7100),
            0x7018: pointer(0x7400), 0x7110: pointer(0x7200), 0x7200: b'LevelData\0',
            0x7410: struct.pack('<i', len(self.level_id)) + self.level_id.encode('utf-16-le'),
            0x8000: b'BattleController\0', 0x8100: b'Torappu.Battle\0',
        }
        self.unstable = False
        self.clock_reads = 0

    def read(self, address, size):
        if address == 0x4014 and self.unstable:
            self.clock_reads += 1
            return struct.pack('<Iq8xf', 84 + self.clock_reads, round(2.8 * 2**32), 2.8)
        for start, data in self.regions.items():
            if start <= address and address + size <= start + len(data):
                return data[address - start:address - start + size]
        raise AssertionError((hex(address), size))


def test_pc_battle_uses_same_frame_and_drops_previous_stage_when_singleton_clears():
    memory = BattleMemory()
    reader = PcBattleReader(memory, 0x1000)
    sample = reader.read()
    assert sample.identity == (0x6000, 0x7000, memory.level_id)
    assert sample.level_id == memory.level_id
    assert (sample.state, sample.frame, sample.game_time) == (2, 84, pytest.approx(2.8))
    assert (sample.speed_level, sample.real_play_time) == (1, 2.75)

    memory.unstable = True
    with pytest.raises(InconsistentPcFrame):
        reader.read()
    memory.regions[0x5000] = bytes(8)
    with pytest.raises(NoPcBattle):
        reader.read()


def test_optional_pc_fields_follow_collection_policy():
    class Policy:
        def enabled(self, name):
            return name == 'battle.speedLevel'

    sample = PcBattleReader(BattleMemory(), 0x1000).read(Policy())
    assert sample.speed_level == 1
    assert sample.real_play_time is None


def test_pc_roster_fence_checks_active_level_and_frame_without_using_real_time():
    memory = BattleMemory()
    reader = PcBattleReader(memory, 0x1000)
    primary = reader.read()
    fast = reader.read_roster_fence(primary.identity, None)
    assert fast == replace(primary, real_play_time=None)
    memory.unstable = True
    with pytest.raises(InconsistentPcFrame):
        reader.read_roster_fence(primary.identity, None)
    memory.unstable = False
    memory.regions[0x7410] = memory.regions[0x7410].replace(b'M\x00a\x00i\x00n\x00', b'F\x00a\x00k\x00e\x00')
    with pytest.raises(InconsistentPcFrame):
        reader.read_roster_fence(primary.identity, None)


def test_fast_roster_paired_fence_rejects_values_when_game_advances():
    memory = BattleMemory()
    reader = PcBattleReader(memory, 0x1000)
    reference = reader.read()
    fence = lambda: reader.read_roster_fence(reference.identity, None, paired=True)

    def collect(*_args, scope):
        assert scope == 'enemy_fast'
        memory.regions[0x4014] = struct.pack('<Iq8xf', 85, round(2.83 * 2**32), 2.83)
        return {'enemies': {'value': []}}

    reader._domains = SimpleNamespace(sample=collect, accept_frame=lambda *_: pytest.fail('cross-frame acceptance'))
    policy = SimpleNamespace(enabled=lambda _field: False)
    end, domains = reader.read_domains(fence(), policy, 0, scopes=('enemy_fast',), fence=fence)
    assert end.frame == 85 and domains['enemies'] == {'value': None, 'reason': 'frame_inconsistent'}


def test_pc_domain_fences_preserve_the_original_frames_and_reject_crossing_scopes(monkeypatch):
    reader = PcBattleReader(BattleMemory(), 0x1000)
    sample = reader.read()
    frames = iter(replace(sample, frame=frame) for frame in (84, 85, 85, 86, 86))
    monkeypatch.setattr(reader, 'read', lambda policy: next(frames))
    accepted = []

    def collect(clock, *args, scope):
        return {scope: {'value': [clock.frame], 'reason': ''}} if scope in {'enemy', 'character', 'spawn', 'clock'} else {}

    reader._domains = SimpleNamespace(sample=collect, accept_frame=lambda clock, values, _policy:
                                      accepted.append((clock.frame, next(iter(values)))))
    policy = SimpleNamespace(enabled=lambda field: False)
    clock, domains = reader.read_domains(sample, policy, 12)
    assert clock.frame == 86
    assert accepted == [(84, 'enemy'), (85, 'character'), (86, 'clock')]
    assert domains['enemy'] == {'value': [84], 'reason': '', 'sourceFrame': 84}
    assert domains['character']['sourceFrame'] == 85
    assert domains['spawn'] == {'value': None, 'reason': 'frame_inconsistent'}


def test_pc_world_counters_keep_valid_frame_when_the_map_crosses_frames(monkeypatch):
    reader = PcBattleReader(BattleMemory(), 0x1000)
    sample = reader.read()
    frames = iter(replace(sample, frame=frame) for frame in (84, 85, 86))
    monkeypatch.setattr(reader, 'read', lambda _policy: next(frames))

    def collect(_clock, *args, scope):
        if scope == 'world':
            return {'lifePoints': {'value': 3, 'reason': ''}}
        assert scope == 'map'
        return {'map': {'value': {}, 'reason': ''}, 'mapRuntime': {'value': {}, 'reason': ''}}

    reader._domains = SimpleNamespace(sample=collect, accept_frame=lambda *_args: None)
    policy = SimpleNamespace(enabled=lambda _field: False)
    end, domains = reader.read_domains(sample, policy, 0, scopes=('world', 'map'))
    assert end.frame == 86
    assert domains['lifePoints'] == {'value': 3, 'reason': '', 'sourceFrame': 84}
    for topic in ('map', 'mapRuntime'):
        assert domains[topic] == {'value': None, 'reason': 'frame_inconsistent'}


def test_pc_independent_enemy_fields_keep_sources_and_skip_only_crossed_scope(monkeypatch):
    reader = PcBattleReader(BattleMemory(), 0x1000)
    sample = reader.read()
    frames = iter(replace(sample, frame=frame) for frame in (84, 85, 85))
    policy = SimpleNamespace(enabled=lambda _field: False)

    def collect(clock, *args, scope):
        return {scope: {'value': [clock.frame], 'reason': ''}}

    def commit(*_args):
        pytest.fail('independent fields must not update the complete roster')

    reader._domains = SimpleNamespace(sample=collect, accept_frame=commit)
    names = ('enemy_buffs_live', 'enemy_skills_live', 'enemy_paths_live')
    clock, domains = reader.read_domains(sample, policy, 0, scopes=names, fence=lambda: next(frames))
    assert clock.frame == 85
    assert domains[names[0]] == {'value': [84], 'reason': '', 'sourceFrame': 84}
    assert domains[names[1]] == {'value': None, 'reason': 'frame_inconsistent'}
    assert domains[names[2]] == {'value': [85], 'reason': '', 'sourceFrame': 85}


@pytest.mark.parametrize('scope', ['enemy', 'roster'])
def test_pc_enemy_cross_frame_retries_with_short_roster_and_keeps_its_frame(monkeypatch, scope):
    reader = PcBattleReader(BattleMemory(), 0x1000)
    start = reader.read()
    frames = iter(replace(start, frame=frame) for frame in (85, 86, 86, 87, 87))
    monkeypatch.setattr(reader, 'read', lambda _policy: next(frames))
    calls, accepted = [], []

    def collect(clock, *_args, scope):
        calls.append((scope, clock.frame))
        if scope == 'enemy_core':
            return {'enemies': {'value': [({'id': 'foe', 'hp': 9}, {'hp'})], 'core': True}}
        if scope == 'waves':
            return {'waves': {'value': {}}}
        return {'enemies': {'value': [({'id': 'foe', 'hp': -1}, {'hp'})]},
                'enemy_detail': {'value': {'foe': {'buffs': []}}}}

    reader._domains = SimpleNamespace(sample=collect, accept_frame=lambda clock, values, _policy:
                                      accepted.append((clock.frame, tuple(values))))
    policy = SimpleNamespace(enabled=lambda _field: False)
    end, domains = reader.read_domains(start, policy, 0, scopes=(scope, 'waves'))
    assert calls == [(scope, 84), (scope, 85), ('enemy_core', 86), ('waves', 86), ('waves', 87)]
    assert accepted == [(86, ('enemies',)), (87, ('waves',))]
    assert end.frame == 87
    assert domains['enemies']['sourceFrame'] == 86 and domains['enemies']['value'][0][0]['hp'] == 9
    assert domains['enemy_detail'] == {'value': None, 'reason': 'frame_inconsistent'}
