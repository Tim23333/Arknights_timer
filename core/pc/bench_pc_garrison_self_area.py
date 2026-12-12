"""Offline Windows benchmark. Run python -m core.pc.bench_pc_garrison_self_area."""
import ctypes
import os
import struct
import sys
from statistics import median, quantiles
from time import perf_counter_ns
from types import SimpleNamespace

from pytest import MonkeyPatch

from tools.game_data import load_offsets
from .pc_battle import _CountedMemory
from .pc_domains import PcDomainReader
from .pc_garrison_battle import self_battle_tiles
from .pc_garrison_enemies import live_enemies
from .pc_memory import WindowsProcessMemory
from .pc_native_garrison import _function, capture_self_enemies
from .test_pc_garrison_enemies import BATTLE, MANAGER, scene
from .test_pc_garrison_self_area import build_boards


class FixtureMemory:
    """Relocate fixture references into a buffer owned by the test process."""

    def __init__(self, fixture, reader):
        self.reader = _CountedMemory(reader)
        self.buffer = ctypes.create_string_buffer(max(fixture.ranges) + 0x1000)
        self.base = ctypes.addressof(self.buffer)
        pointers = set(fixture.ranges)
        for start, block in fixture.ranges.items():
            if len(block) == 0x200:
                pointers.update((start + 0x100, start + 0x180))
        for start, block in fixture.ranges.items():
            copied = bytearray(block)
            for offset in range(0, len(block) - 7, 8):
                value, = struct.unpack_from('<Q', block, offset)
                if value in pointers:
                    struct.pack_into('<Q', copied, offset, self.address(value))
            ctypes.memmove(self.address(start), bytes(copied), len(copied))

    def address(self, offset):
        return self.base + offset


def add_metadata(fixture):
    # Unit tests can stub metadata/string resolution. The benchmark exercises
    # the production reader, including its type checks and UTF-16 string reads.
    names = {}
    next_class = max(fixture.ranges) + 0x1000
    for address, name in fixture.classes.items():
        if struct.unpack_from('<Q', fixture.ranges[address])[0]:
            continue
        if name not in names:
            names[name] = next_class
            fixture.klass(next_class, name, 'Torappu.Battle')
            next_class += 0x1000
        fixture.put(address, 0, '<Q', names[name])
    fixture.klass(next_class, 'String', 'System')
    for address, value in fixture.strings.items():
        raw = value.encode('utf-16-le')
        fixture.region(address, 0x14 + len(raw))
        fixture.put(address, 0, '<Q', next_class)
        fixture.put(address, 0x10, '<i', len(raw) // 2)
        fixture.ranges[address][0x14:] = raw


def relocated_scene(reader, count, configure=None):
    with MonkeyPatch.context() as patch:
        fixture, _ = scene.__wrapped__(patch)
        units = build_boards(fixture, count)
        if configure is not None:
            configure(fixture, units)
        add_metadata(fixture)
        slot = max(fixture.ranges) + 0x1000
        singleton, clock, level = slot + 0x1000, slot + 0x2000, slot + 0x3000
        battle_class, = struct.unpack_from('<Q', fixture.ranges[BATTLE])
        for address in (slot, singleton, clock, level):
            fixture.region(address, 0x100)
        fixture.put(slot, 0, '<Q', battle_class)
        fixture.put(singleton, 0, '<Q', BATTLE)
        fixture.put(clock, 0x14, '<I', 42)
        fixture.put(BATTLE, 0x160, '<Q', level)
        memory = FixtureMemory(fixture, reader)
    identity = (memory.address(BATTLE), memory.address(level), 'fixture')
    battle_reader = SimpleNamespace(_memory=memory.reader, _type_slot=memory.address(slot),
                                    _class_binding=tuple(map(memory.address, (battle_class, clock, singleton))))
    return memory, battle_reader, identity


def compare(reader, count):
    memory, battle_reader, identity = relocated_scene(reader, count)
    controller, manager = identity[0], memory.address(MANAGER)
    profile = load_offsets('pc_x64')

    def collect(mode):
        domain = PcDomainReader(memory.reader, profile)
        if mode == 'all':
            return live_enemies(domain, controller)
        board, tiles = self_battle_tiles(domain, controller, manager, 2)
        if mode == 'rust':
            result = capture_self_enemies(battle_reader, domain, identity, 42, tiles)
        else:
            result = live_enemies(domain, controller, tiles=tiles)
        assert (board, tiles) == self_battle_tiles(domain, controller, manager, 2)
        return result

    expected = [r for r in collect('all') if (int(r['id']) - 1000) % 4 == 2]
    assert len(expected) == count // 4 and collect('python') == collect('rust') == expected
    modes = ('all', 'python', 'rust')
    samples = {mode: [] for mode in modes}
    calls = {}
    for trial in range(111):
        first = trial % len(modes)
        for mode in modes[first:] + modes[:first]:
            start = perf_counter_ns()
            memory.reader.calls = 0
            collect(mode)
            elapsed_ms = (perf_counter_ns() - start) / 1e6
            if trial >= 10:
                samples[mode].append(elapsed_ms)
                calls[mode] = memory.reader.calls
    for mode, values in samples.items():
        print(f'{count:3} {mode:6}  {median(values):6.3f}  {quantiles(values, n=100)[94]:6.3f}  {calls[mode]}')


if __name__ == '__main__':
    with WindowsProcessMemory.open(os.getpid(), expected_image=sys.executable) as reader:
        if not (reader.native_batches and _function()):
            raise RuntimeError('Build the updated PC native batch DLL before running this benchmark.')
        print('  N mode    p50_ms  p95_ms  read_calls')
        for count in (4, 24, 96, 192):
            compare(reader, count)
