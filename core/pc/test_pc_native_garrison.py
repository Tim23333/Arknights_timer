"""Exercise the native ABI with synthetic boards in this test process."""

import os
import sys
from types import SimpleNamespace

import pytest

from .bench_pc_garrison_self_area import relocated_scene
from tools.game_data import load_offsets
from .pc_battle import InconsistentPcFrame
from .pc_domains import PcDomainReader, PcReadError
from .pc_garrison_battle import battle_fields, self_battle_tiles
from .pc_garrison_enemies import live_enemies
from .pc_memory import WindowsProcessMemory
from .pc_native_garrison import _function, capture_self_enemies
from .test_pc_garrison_enemies import MANAGER, UNORDERED


@pytest.fixture
def connection():
    if _function() is None:
        pytest.skip('Build the updated PC native batch DLL to test the Windows ABI.')
    with WindowsProcessMemory.open(os.getpid(), expected_image=sys.executable) as memory:
        assert memory.native_batches
        yield memory


def sample(connection, configure, seat=2):
    memory, reader, identity = relocated_scene(connection, 16, configure)
    domain = PcDomainReader(memory.reader, load_offsets('pc_x64'))
    _, tiles = self_battle_tiles(domain, identity[0], memory.address(MANAGER), seat)
    return capture_self_enemies(reader, domain, identity, 42, tiles)


@pytest.mark.parametrize('seat', range(4))
def test_native_matches_python_fields_and_seat_ownership(connection, seat):
    def configure(fixture, units):
        fixture.klass(0x35000, 'Character', 'Torappu.Battle')
        fixture.klass(0x36000, 'Token', 'Torappu.Battle', parent=0x35000)
        fixture.put(units[0], 0, '<Q', 0x36000)
        fixture.put(units[1], 0x158, '<i', 3)
        fixture.put(units[2], 0x25, '<B', 0)
        previous, local = units[3 + seat * 4], units[12 + seat]
        fixture.put(previous, 0x450, '<ff', float('nan'), 4)
        attributes = int.from_bytes(fixture.ranges[local][0xB0:0xB8], 'little')
        cache = int.from_bytes(fixture.ranges[attributes][0x68:0x70], 'little')
        fixture.put(attributes, 0x78, '<Q', 1 << 1)
        fixture.put(cache, 0x20 + 3 * 0x28 + 16, '<B', 0)

    memory, reader, identity = relocated_scene(connection, 16, configure)
    domain = PcDomainReader(memory.reader, load_offsets('pc_x64'))
    _, tiles = self_battle_tiles(domain, identity[0], memory.address(MANAGER), seat)
    rows = capture_self_enemies(reader, domain, identity, 42, tiles)
    assert rows == live_enemies(domain, identity[0], tiles=tiles)
    assert {row['id'] for row in rows if 'attack' not in row} == {str(1012 + seat)}
    assert {row['id'] for row in rows if 'resistance' not in row} == {str(1012 + seat)}


def test_native_never_requires_other_seats_body(connection):
    def configure(fixture, units):
        for index, unit in enumerate(units):
            if index % 4 != 2:
                # Null ID means a sample which tried to decode that body could not be published.
                fixture.put(unit, 0x148, '<Q', 0)

    assert [row['id'] for row in sample(connection, configure)] == ['1002', '1006', '1010', '1014']
    with pytest.raises(PcReadError, match='garrison_identifier_invalid'):
        sample(connection, configure, 1)


@pytest.mark.parametrize(('reason', 'value'), [('garrison_enemy_area_unavailable', 0),
                                               ('garrison_enemy_identity_invalid', 1002)])
def test_native_rejects_an_unverified_active_unit_on_any_seat(connection, reason, value):
    def configure(fixture, units):
        if not value:
            fixture.put(units[0], 0x398, '<Q', 0)
        else:
            fixture.put(units[0], 0x18, '<I', value)

    with pytest.raises(PcReadError, match=reason):
        sample(connection, configure)


def test_native_allows_a_finished_detached_enemy(connection):
    def configure(fixture, units):
        fixture.put(units[0], 0x398, '<Q', 0)
        fixture.put(units[0], 0x158, '<i', 2)

    assert len(sample(connection, configure)) == 4


def test_native_rejects_a_corrupt_roster_array_without_wrapping(connection):
    def configure(fixture, _):
        fixture.put(UNORDERED, 0x10, '<Q', 2**64 - 1)

    with pytest.raises(PcReadError, match='read_failed'):
        sample(connection, configure)


def test_native_rejects_wrong_clock_frame_and_instance(connection):
    memory, reader, identity = relocated_scene(connection, 16)
    domain = PcDomainReader(memory.reader, load_offsets('pc_x64'))
    _, tiles = self_battle_tiles(domain, identity[0], memory.address(MANAGER), 2)
    with pytest.raises(InconsistentPcFrame):
        capture_self_enemies(reader, domain, identity, 41, tiles)
    controller, level, key = identity
    with pytest.raises(InconsistentPcFrame):
        capture_self_enemies(reader, domain, (controller, level + 8, key), 42, tiles)


def test_battle_fields_publishes_the_native_sample(connection, monkeypatch):
    from . import pc_garrison_enemies

    def fallback(*args, **kwargs):
        pytest.fail('The enhanced self-battle used the Python fallback with a current DLL.')

    monkeypatch.setattr(pc_garrison_enemies, 'live_enemies', fallback)
    memory, reader, identity = relocated_scene(connection, 16)
    domain = PcDomainReader(memory.reader, load_offsets('pc_x64'))
    clock = SimpleNamespace(identity=identity, frame=42)
    reader.read = lambda: clock
    scope = SimpleNamespace(seat=2, observed=3, phase=4)
    result = battle_fields(reader, domain, clock, memory.address(MANAGER), 0, scope)
    assert result['battleEnemies']['sourceFrame'] == 42
    assert result['battleEnemies']['seat'] == 2
    assert [row['id'] for row in result['battleEnemies']['items']] == ['1002', '1006', '1010', '1014']
