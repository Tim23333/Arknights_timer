"""Release input integrity for optional bundled Android artifacts."""
import hashlib
import os
from pathlib import Path
import subprocess

import pytest

from tools.garrison_engine.android import build_tools


@pytest.mark.parametrize('kind', ['private-sniff', 'private-memsrv', 'memsrv'])
def test_failed_compiler_output_never_becomes_the_next_build_cache(tmp_path, monkeypatch, kind):
    from backend import build_exe
    tools_dir, backend = tmp_path / 'tools', tmp_path / 'backend'
    android = tools_dir / 'garrison_engine/android'
    android.mkdir(parents=True)
    shared = tmp_path / 'core/emulator/enemy_health/memsrv.c'
    shared.parent.mkdir(parents=True)
    for source in (shared, android / 'private_memsrv.c', android / 'private_sniff.c'):
        source.write_text('fixture')
    if kind == 'private-sniff':
        folder = android / 'bin'
        monkeypatch.setattr(build_tools, 'ANDROID', android)
        monkeypatch.setattr(build_tools, 'BIN', folder)
        monkeypatch.setattr(build_tools, '_zig', lambda: ['fixture'])
        run = build_tools.build_sniffer
        output = folder / 'private-sniff-arm64'
    elif kind == 'private-memsrv':
        output = backend / 'build/garrison_engine/private-memsrv-arm64'
        run = lambda: build_exe._build_garrison_memsrv(backend, tools_dir)
    else:
        output = shared.parent / 'bin/memsrv'
        run = lambda: build_exe._ensure_memsrv(tools_dir)
    output.parent.mkdir(parents=True)
    output.write_bytes(b'previous verified build')
    os.utime(output, (1, 1))
    fail = True
    def compiler(args, **options):
        path = Path(args[args.index('-o') + 1])
        path.write_bytes(b'partial' if fail else b'complete')
        if fail and options.get('check'):
            raise subprocess.CalledProcessError(1, args)
        return subprocess.CompletedProcess(args, int(fail))
    monkeypatch.setattr(subprocess, 'run', compiler)
    with pytest.raises((RuntimeError, subprocess.CalledProcessError)):
        run()
    assert output.read_bytes() == b'previous verified build'
    fail = False
    run()
    assert output.read_bytes() == b'complete'


def test_absent_optional_artifacts_can_skip_without_a_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(build_tools, 'PREBUILT', tmp_path / 'prebuilt')
    monkeypatch.setattr(build_tools, 'BIN', tmp_path / 'output')
    assert build_tools.collect_tcpdump() == []


def test_prebuilt_and_existing_output_must_match_pinned_digest(tmp_path, monkeypatch):
    prebuilt, output = tmp_path / 'prebuilt', tmp_path / 'output'
    prebuilt.mkdir()
    output.mkdir()
    monkeypatch.setattr(build_tools, 'PREBUILT', prebuilt)
    monkeypatch.setattr(build_tools, 'BIN', output)
    name = build_tools.TCPDUMP_NAMES[0]
    source, target = prebuilt / name, output / name
    content = b'pinned fixture'
    (prebuilt / 'SHA256SUMS').write_text(f'{hashlib.sha256(content).hexdigest()}  {name}\n')
    source.write_bytes(content)
    target.write_bytes(b'stale')
    stamp = source.stat().st_mtime + 5
    os.utime(target, (stamp, stamp))
    with monkeypatch.context() as scoped:
        def fail_before_publish(*args):
            raise OSError('staging failed')
        scoped.setattr(build_tools.shutil, 'copymode', fail_before_publish)
        with pytest.raises(OSError, match='staging failed'):
            build_tools.collect_tcpdump()
    assert list(output.iterdir()) == [target]
    assert target.read_bytes() == b'stale'
    assert build_tools.collect_tcpdump() == [target]
    assert target.read_bytes() == content
    source.write_bytes(b'corrupt')
    with pytest.raises(RuntimeError, match='预置产物'):
        build_tools.collect_tcpdump()
    source.unlink()
    assert build_tools.collect_tcpdump() == [target]
    target.write_bytes(b'corrupt')
    with pytest.raises(RuntimeError, match='待打包产物'):
        build_tools.collect_tcpdump()
