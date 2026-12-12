import ctypes
import json
import os
from pathlib import PureWindowsPath
import struct
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tools import game_data
from core.pc.pc_battle import PcBattleReader, _CountedMemory
from core.pc.pc_domains import PcMemoryView
from core.pc.pc_memory import PcFieldLayout, WindowsProcessMemory, query_process_image


@pytest.fixture
def pc_layout(tmp_path, monkeypatch):
    (tmp_path / 'manifest.json').write_text('{"schema_version": 1}', encoding='utf-8')
    offsets = tmp_path / 'offsets'
    offsets.mkdir()
    profile_path = offsets / 'pc_x64.json'
    profile = {
        'platform': 'pc_x64',
        'schema_version': 1,
        'classes': {'FixtureFields': {'STATE': 8, 'ELAPSED': '0x14'}},
    }
    profile_path.write_text(json.dumps(profile), encoding='utf-8')
    monkeypatch.setenv(game_data.ENV_NAME, str(tmp_path))
    return profile_path


def test_layout_reads_selected_fields_in_one_block(pc_layout):
    layout = PcFieldLayout.from_bundle('FixtureFields', {'ELAPSED': 'f32', 'STATE': 'i32'})
    calls = []

    class Source:
        def read(self, address, size):
            calls.append((address, size))
            return struct.pack('<i8xf', -3, 12.5)

    assert layout.read(Source(), 0x1000) == {'STATE': -3, 'ELAPSED': 12.5}
    assert calls == [(0x1008, 16)]


def test_layout_rejects_short_read_and_does_not_reuse_a_sample(pc_layout):
    layout = PcFieldLayout.from_bundle('FixtureFields', {'STATE': 'i32'})

    class Source:
        def read(self, address, size):
            return self.raw

    source = Source()
    source.raw = struct.pack('<i', 2)
    assert layout.read(source, 0x1000) == {'STATE': 2}
    source.raw = b'\x02'
    with pytest.raises(OSError, match='长度不完整'):
        layout.read(source, 0x1000)


def test_layout_rejects_wrong_platform_and_absent_field(pc_layout):
    with pytest.raises(KeyError, match='MISSING'):
        PcFieldLayout.from_bundle('FixtureFields', {'MISSING': 'i32'})
    profile = json.loads(pc_layout.read_text(encoding='utf-8'))
    profile['platform'] = 'android_arm64'
    pc_layout.write_text(json.dumps(profile), encoding='utf-8')
    with pytest.raises(ValueError, match='Offset platform mismatch'):
        PcFieldLayout.from_bundle('FixtureFields', {'STATE': 'i32'})


@pytest.mark.skipif(
    sys.platform != 'win32' or ctypes.sizeof(ctypes.c_void_p) != 8,
    reason='requires 64-bit Windows Python',
)
def test_windows_reads_pc_fields_from_owned_subprocess():
    structure = 'BattleControllerFields'
    offsets = game_data.load_offsets('pc_x64')['classes'][structure]
    state = int(offsets['M_STATE'], 16)
    elapsed = int(offsets['M_REAL_PLAY_TIME'], 16)
    data = bytearray(max(state, elapsed) + 4)
    struct.pack_into('<i', data, state, 2)
    struct.pack_into('<f', data, elapsed, 12.5)
    layout = PcFieldLayout.from_bundle(structure, {'M_STATE': 'i32', 'M_REAL_PLAY_TIME': 'f32'})
    child_code = (
        'import ctypes, os, sys\n'
        'buf = ctypes.create_string_buffer(bytes.fromhex(sys.argv[1]))\n'
        'print(os.getpid(), ctypes.addressof(buf), flush=True)\n'
        'sys.stdin.read()\n'
    )

    with subprocess.Popen(
        [sys.executable, '-c', child_code, data.hex()],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as child:
        try:
            pid, address = map(int, child.stdout.readline().split())
            image = query_process_image(pid)
            with pytest.raises(OSError, match='映像不匹配'):
                with WindowsProcessMemory.open(pid, expected_image=PureWindowsPath('wrong.exe')):
                    pytest.fail('unexpected image accepted')
            with WindowsProcessMemory.open(pid, expected_image=image) as memory:
                assert memory.read(memory.image_base(), 2) == b'MZ'
                assert layout.read(memory, address) == {'M_STATE': 2, 'M_REAL_PLAY_TIME': 12.5}
                with pytest.raises(OSError):
                    memory.read(1, 4)
            with pytest.raises(OSError, match='已关闭'):
                memory.read(address, 4)
        finally:
            child.stdin.close()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows read-only batch module')
def test_rust_batch_matches_python_exact_reads_and_typed_layout(pc_layout, monkeypatch):
    data = ctypes.create_string_buffer(2048)
    address = ctypes.addressof(data)
    addresses = [address + offset for offset in (512, 0, 1024)]
    for index, pointer in enumerate(addresses):
        struct.pack_into('<i', data, pointer - address + 8, -1 - index)
        struct.pack_into('<f', data, pointer - address + 0x14, 1.25 + index)
    layout = PcFieldLayout.from_bundle('FixtureFields', {'STATE': 'i32', 'ELAPSED': 'f32'})
    image = query_process_image(os.getpid())
    monkeypatch.setenv('BREEZE_PC_NATIVE', '0')
    with WindowsProcessMemory.open(os.getpid(), expected_image=image) as memory:
        python = PcMemoryView(_CountedMemory(memory))
        expected = layout.read_many(python, addresses)
        requests = [(address + 0x14, 4), (address + 8, 4), (address + 512, 32)]
        raw = python.batch_read(requests)
    monkeypatch.setenv('BREEZE_PC_NATIVE', '1')
    with WindowsProcessMemory.open(os.getpid(), expected_image=image) as memory:
        if not memory.native_batches:
            pytest.skip('native batch DLL has not been built')
        counted = _CountedMemory(memory)
        native = PcMemoryView(counted)
        assert native.batch_read(requests) == raw
        assert counted.calls == 2
        assert layout.read_many(native, addresses) == expected == [
            {'STATE': -1, 'ELAPSED': 1.25}, {'STATE': -2, 'ELAPSED': 2.25}, {'STATE': -3, 'ELAPSED': 3.25},
        ]
        assert memory.read_native_batch([(address, 8), (1, 4)])[0] == [bytes(data[:8]), None]
        with memory.parallel_reader() as lane:
            assert lane.read(address, 8) == bytes(data[:8])
        with pytest.raises(OSError, match='已关闭'):
            lane.read(address, 8)
        assert memory.read(address, 8) == bytes(data[:8])


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows read-only path module')
def test_rust_pointer_chain_matches_exact_python_walk(monkeypatch):
    from core.pc.pc_pathing import PcPathReader

    data = ctypes.create_string_buffer(512)
    base = ctypes.addressof(data)
    struct.pack_into('<Qi', data, 0, base + 128, 1)
    struct.pack_into('<Qi', data, 16, base + 128, 2)
    struct.pack_into('<QQQ', data, 128 + 0x18, 2, 0, base + 256)
    struct.pack_into('<i', data, 256 + 0x10, -73)
    operations = [('direct', base, 12), ('direct', base + 16, 12),
        ('array_ptr', 0, 0, 8), ('array_ptr', 1, 0, 8),
        ('deref', 2, 0, 0x10, 4), ('deref', 3, 0, 0x10, 4), ('direct', 1, 8)]
    image = query_process_image(os.getpid())
    with WindowsProcessMemory.open(os.getpid(), expected_image=image) as memory:
        # Execute the same plan against the exact-read compatibility backend first.
        reader = PcPathReader(PcMemoryView(SimpleNamespace(read=memory.read)), game_data.load_offsets('pc_x64'))
        expected = reader._execute(operations)
        assert expected[-3:] == [struct.pack('<i', -73), None, None]
    monkeypatch.setenv('BREEZE_PC_NATIVE', '1')
    with WindowsProcessMemory.open(os.getpid(), expected_image=image) as memory:
        if not memory.native_batches:
            pytest.skip('native batch DLL has not been built')
        actual, calls = memory.execute_native_chain(operations)
        assert actual == expected
        assert calls < 6  # The two capacity lookups share a page and address.
        struct.pack_into('<i', data, 256 + 0x10, -62)
        verification, _ = memory.execute_native_chain(operations)
        assert verification[-3] == struct.pack('<i', -62)


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows read-only Buff membership')
def test_native_buff_membership_matches_layout_and_rejects_wrong_owner(monkeypatch):
    monkeypatch.setenv('BREEZE_PC_NATIVE', '1')
    data = ctypes.create_string_buffer(4096)
    base = ctypes.addressof(data)
    entity, owner, double, listing, array, buff = (0x100 * i for i in range(6))
    for index, (offset, name) in enumerate(((owner, b'BuffContainer'),
                                           (double, b'SortedDoubleBufferedBuffList'), (listing, b'List`1'))):
        klass, label = 0x800 + index * 0x100, 0x850 + index * 0x100
        struct.pack_into('<Q', data, offset, base + klass)
        struct.pack_into('<Q', data, klass + 0x10, base + label)
        data[label:label + len(name)] = name
    struct.pack_into('<Q', data, entity + 0x48, base + owner)
    struct.pack_into('<QQ', data, owner + 0x10, base + entity, base + double)
    struct.pack_into('<Q', data, double + 0x10, base + listing)
    struct.pack_into('<QII', data, listing + 0x10, base + array, 1, 17)
    struct.pack_into('<QQ', data, array + 0x18, 1, base + buff)
    image = query_process_image(os.getpid())
    with WindowsProcessMemory.open(os.getpid(), expected_image=image) as memory:
        native = memory.read_native_buff_membership(base + entity, 0x48, 0x18)
        if native is None:
            pytest.skip('native Buff DLL has not been built')
        (actual_owner, header, items), _ = native
        assert (actual_owner, items) == (base + owner, (base + buff,))
        assert struct.unpack('<4QII', header) == (base + owner, base + double, base + listing, base + array, 1, 17)
        struct.pack_into('<Q', data, owner + 0x10, base + buff)
        assert memory.read_native_buff_membership(base + entity, 0x48, 0x18)[0] is False


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows native roster')
def test_native_enemy_roster_matches_guarded_python_for_prop_like_enemy_and_trap(monkeypatch):
    from backend.app.field_policy import PolicyStore

    profile = game_data.load_offsets('pc_x64')
    allocations = {}

    def alloc(size):
        region = ctypes.create_string_buffer(size)
        pointer = ctypes.addressof(region)
        allocations[pointer] = region
        return pointer

    def write(pointer, offset, fmt, *values):
        struct.pack_into(fmt, allocations[pointer], offset, *values)

    def class_pointer(name, parent=0):
        klass, label, namespace = alloc(0xC0), alloc(128), alloc(128)
        write(label, 0, '128s', name.encode('ascii'))
        write(namespace, 0, '128s', b'Torappu.Battle')
        write(klass, 0x10, '<QQ', label, namespace)
        write(klass, 0x58, '<Q', parent)
        return klass

    def set_field(pointer, group, key, fmt, value):
        offset = int(profile['classes'][group][key], 0)
        write(pointer, offset, fmt, value)

    string_class = class_pointer('String')

    def string(text):
        encoded = text.encode('utf-16-le')
        obj = alloc(0x14 + len(encoded))
        write(obj, 0, '<Q8xi', string_class, len(encoded)//2)
        write(obj, 0x14, f'{len(encoded)}s', encoded)
        return obj

    parent, klass = class_pointer('Singleton'), class_pointer('BattleController')
    write(klass, 0x58, '<Q', parent)
    root, singleton, statics, battle, level = alloc(8), alloc(8), alloc(0x100), alloc(0x400), alloc(0x100)
    write(root, 0, '<Q', klass)
    write(klass, 0xB8, '<Q', statics)
    write(parent, 0xB8, '<Q', singleton)
    write(singleton, 0, '<Q', battle)
    write(battle, 0, '<Q', klass)
    write(level, 0, '<Q', class_pointer('LevelData'))
    write(statics, 0x14, '<Iq8xf', 92, 3 * 2**32, 3.)
    level_text = string('Obt/Main/level_main_05-10')
    set_field(level, 'LevelDataFields', 'LEVEL_ID', '<Q', level_text)
    set_field(battle, 'BattleControllerFields', 'LEVEL_DATA', '<Q', level)
    set_field(battle, 'BattleControllerFields', 'M_STATE', '<i', 2)
    set_field(battle, 'BattleControllerFields', 'M_SPEED_LEVEL', '<i', 2)
    manager, container, array, enemy, trap = alloc(0x40), alloc(0x40), alloc(0x40), alloc(0x600), alloc(0x200)
    write(manager, 0, '<Q', class_pointer('UnitManager'))
    write(container, 0, '<Q', class_pointer('UnorderedArray`1'))
    write(container, 0x10, '<Q8xi', array, 2)
    write(array, 0x18, '<QQQ', 2, enemy, trap)
    set_field(battle, 'BattleControllerFields', 'UNIT_MANAGER', '<Q', manager)
    set_field(manager, 'UnitManagerFields', 'ENEMIES', '<Q', container)
    write(enemy, 0, '<Q', class_pointer('PropLikeEnemy', class_pointer('Enemy')))
    write(trap, 0, '<Q', class_pointer('RallyPoint', class_pointer('Trap')))
    write(enemy, 0x18, '<I', 321)
    set_field(enemy, 'EntityFields', 'ID', '<Q', string('enemy_fixture'))
    set_field(enemy, 'EntityFields', 'M_HP', '<q', 72 * 2**32)
    attributes, cached = alloc(0x300), alloc(0x48)
    write(attributes, 0, '<Q', class_pointer('Attributes'))
    write(cached, 0, '<Q', class_pointer('ObscuredFP[]'))
    write(cached, 0x18, '<QQQB', 1, 9, (100 * 2**32) ^ 9, 1)
    set_field(attributes, 'AttributesFields', 'M_CACHED_DATA', '<Q', cached)
    set_field(enemy, 'EntityFields', 'M_ATTRIBUTES', '<Q', attributes)
    offset = int(profile['classes']['EnemyFields']['M_POS_IN_LAST_FRAME'], 0)
    write(enemy, offset, '<ff', 1.5, -2.25)
    policy = PolicyStore().snapshot()
    monkeypatch.setenv('BREEZE_PC_NATIVE', '1')
    image = query_process_image(os.getpid())
    with WindowsProcessMemory.open(os.getpid(), expected_image=image) as memory:
        if not memory.native_batches:
            pytest.skip('native roster DLL has not been built')
        reader = PcBattleReader(memory, root, profile)
        baseline = reader.read(policy)
        _, python = reader.read_domains(baseline, policy, 0, scopes=('enemy_fast',))
        result = reader.read_enemy_native(baseline.identity, policy, -1)
        assert result is not None
        sample, native = result
        assert sample.frame == baseline.frame and sample.speed_level == baseline.speed_level
        assert native['value'] == python['enemies']['value']
        assert native['value'][0][0]['position'] == {'x': 1.5, 'y': -2.25}
        assert reader.read_enemy_native(baseline.identity, policy, sample.frame) is False
        write(enemy, 0, '<Q', class_pointer('Unrelated'))
        assert reader.read_enemy_native(baseline.identity, policy, -1) is None
