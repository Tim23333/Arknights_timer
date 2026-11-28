"""Contracts for the headless sidecar's production-only bundle."""
from pathlib import Path

import pytest

from backend import build_exe


def test_timer_bundle_keeps_scanning_but_excludes_retired_ui(tmp_path: Path) -> None:
    for name in ('__init__.py', 'ak_memory_reader.py', 'process_scan.py',
                 'ak_timer_ui.py', 'test_timer_processes.py'):
        (tmp_path / name).write_text('# source\n', encoding='utf-8')

    selected = build_exe.stage_timer_assets(tmp_path)

    assert tuple(path.name for path in selected) == (
        '__init__.py', 'ak_memory_reader.py', 'process_scan.py')


@pytest.mark.parametrize('missing', ['__init__.py', 'ak_memory_reader.py', 'process_scan.py'])
def test_timer_bundle_rejects_incomplete_runtime(tmp_path: Path, missing: str) -> None:
    for name in ('__init__.py', 'ak_memory_reader.py', 'process_scan.py'):
        if name != missing:
            (tmp_path / name).write_text('# source\n', encoding='utf-8')

    with pytest.raises(RuntimeError, match='运行模块不完整'):
        build_exe.stage_timer_assets(tmp_path)


def test_runtime_tool_snapshot_excludes_ui_tests_and_cached_user_data(tmp_path: Path) -> None:
    source, build = tmp_path / 'tool', tmp_path / 'build'
    source.mkdir()
    for name in ('reader.py', 'scan.py', 'ak_deploy_ui.py', 'test_reader.py',
                 'reader.pyc', 'class_scan_cache.pkl'):
        (source / name).write_text('content', encoding='utf-8')
    for name in ('__pycache__', '.pytest_cache'):
        (source / name).mkdir()
        (source / name / 'cached').write_text('content', encoding='utf-8')

    snapshot = build_exe._runtime_tool_snapshot(source, build)

    assert sorted(path.name for path in snapshot.iterdir()) == ['reader.py', 'scan.py']
    assert (source / 'class_scan_cache.pkl').is_file()
    (snapshot / 'obsolete.py').write_text('old', encoding='utf-8')
    second = build_exe._runtime_tool_snapshot(source, build)
    assert snapshot != second and not (second / 'obsolete.py').exists()
