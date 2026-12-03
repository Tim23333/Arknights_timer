import ctypes
import json
from pathlib import PureWindowsPath
import struct
import subprocess
import sys

import pytest

from tools import game_data
from tools.pc_memory import PcFieldLayout, WindowsProcessMemory, query_process_image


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
