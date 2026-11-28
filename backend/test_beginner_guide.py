# -*- coding: utf-8 -*-
import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from backend.desktop_app import (
    BEGINNER_GUIDE_FALLBACK, CoachWindow, load_beginner_guide,
)


def test_beginner_guide_covers_first_run_workflow():
    guide = load_beginner_guide()
    assert guide.startswith('# 微风的工具包：新手使用教程')
    for expected in ('选择 ADB', '启用自动寻址', '开始扫描', '扫描随机数',
                     '常见问题'):
        assert expected in guide


def test_beginner_guide_has_readable_packaging_fallback(tmp_path: Path):
    missing = tmp_path / 'docs' / 'missing.md'
    assert load_beginner_guide(missing) == BEGINNER_GUIDE_FALLBACK.strip()


def test_beginner_guide_is_available_without_a_native_window():
    import sys
    from backend.app.runtime.common import load_beginner_guide as runtime_guide
    assert runtime_guide() == load_beginner_guide()
    assert '<h' not in load_beginner_guide()[:40]
