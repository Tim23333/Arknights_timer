"""Resolve the Electron-owned renderer independently of backend source storage."""
from __future__ import annotations

import os
from pathlib import Path


def renderer_root() -> Path:
    """Electron supplies the installed UI directory to the packaged sidecar."""
    if configured := os.environ.get("BREEZE_UI_ROOT"):
        return Path(configured).resolve()
    repository = Path(__file__).resolve().parents[2]
    return repository / "desktop" / "dist" / "renderer"
