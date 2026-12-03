import struct

import pytest

from tools.pc_battle import InconsistentPcFrame, NoPcBattle, PcBattleReader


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
