"""抓包后端 A/B：命令构造与可用性探测（不接触真机）。"""
import unittest

from backend.app.services.garrison_protocol_capture import (
    PACKET_TOOLS, android_abi, bundled_tool_file, packet_tool_args, packet_tool_binary,
    packet_tool_probe,
)
from backend.app.services.garrison_packets import Endpoint


def endpoint(address, port):
    return Endpoint(address, port)


class ProbeTests(unittest.TestCase):
    def test_both_tools_require_root_and_ss(self):
        for tool in PACKET_TOOLS:
            probe = packet_tool_probe(tool)
            self.assertIn('id -u', probe)
            self.assertIn('command -v ss', probe)

    def test_auto_falls_back_to_device_tcpdump(self):
        probe = packet_tool_probe('auto')
        self.assertIn('/data/local/.timeline-garrison/tcpdump', probe)
        self.assertIn('command -v tcpdump', probe)

    def test_builtin_requires_the_bundled_sniffer(self):
        self.assertEqual(packet_tool_binary('builtin'), '/data/local/.timeline-garrison/sniff')
        probe = packet_tool_probe('builtin')
        self.assertIn('/data/local/.timeline-garrison/sniff', probe)
        self.assertNotIn('command -v tcpdump', probe)


class ArgsTests(unittest.TestCase):
    def setUp(self):
        self.local = endpoint('127.0.0.1', 41000)
        self.remote = endpoint('203.0.113.9', 6101)

    def test_tcpdump_filter_is_bidirectional(self):
        args = packet_tool_args('auto', [(self.local, self.remote)])
        joined = ' '.join(args)
        self.assertTrue(args[0].endswith('/tcpdump'))
        self.assertIn('src host 127.0.0.1', joined)
        self.assertIn('dst host 203.0.113.9', joined)
        self.assertIn(') or (', joined)

    def test_builtin_uses_pair_flags(self):
        args = packet_tool_args('builtin', [(self.local, self.remote)])
        self.assertEqual(args[0], '/data/local/.timeline-garrison/sniff')
        self.assertIn('--pair', args)
        self.assertIn('127.0.0.1:41000-203.0.113.9:6101', args)

    def test_opening_only_filter_targets_battle_port(self):
        class Opening:
            address = '127.0.0.1'
        auto = ' '.join(packet_tool_args('auto', [], Opening()))
        self.assertIn('6101', auto)
        builtin = packet_tool_args('builtin', [], Opening())
        self.assertIn('--opening', builtin)
        self.assertIn('6101', builtin)

    def test_explicit_binary_override_is_honoured(self):
        args = packet_tool_args('auto', [], binary='tcpdump')
        self.assertEqual(args[0], 'tcpdump')


class BundleTests(unittest.TestCase):
    """随包分发的抓包二进制：按设备 ABI 选文件，没有产物就返回 None。"""

    def test_abi_mapping(self):
        self.assertEqual(android_abi('arm64-v8a\n'), 'arm64')
        self.assertEqual(android_abi('x86_64'), 'x86_64')
        self.assertIsNone(android_abi('mips'))
        self.assertIsNone(android_abi(''))

    def test_bundled_file_is_found_by_abi(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / 'tcpdump-arm64').write_bytes(b'bin')
            (Path(root) / 'private-sniff-arm64').write_bytes(b'bin')
            self.assertIsNotNone(bundled_tool_file('auto', 'arm64', root))
            self.assertIsNotNone(bundled_tool_file('builtin', 'arm64', root))
            self.assertIsNone(bundled_tool_file('builtin', 'x86_64', root))

    def test_missing_bundle_is_reported(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root:
            missing = Path(root) / 'no-such-bundle'
            self.assertIsNone(bundled_tool_file('auto', 'arm64', missing))


if __name__ == '__main__':
    unittest.main()


def test_package_requires_exact_device_tools_and_excludes_stale_files(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    import pytest
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent))
    import build_exe
    folder = tmp_path / 'tools/garrison_engine/android/bin'
    folder.mkdir(parents=True)
    backend = tmp_path / 'backend'
    names = {'tcpdump-arm64', 'tcpdump-x86_64', 'private-sniff-arm64', 'private-sniff-x86_64'}
    for name in names | {'tcpdump-arm64.old'}:
        (folder / name).write_bytes(b'fixture')
    args = []
    build_exe._bundle_android_tools(args, backend)
    assert {Path(arg.rsplit(os.pathsep, 1)[0]).name for arg in args[1::2]} == names
    (folder / 'private-sniff-arm64').write_bytes(b'')
    with pytest.raises(RuntimeError, match='private-sniff-arm64'):
        build_exe._bundle_android_tools([], backend)
    with pytest.raises(RuntimeError, match='build_tools.py'):
        build_exe._build_android_tools(backend)
