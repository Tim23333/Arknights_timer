"""Portable writable data roots, separate from bundled read-only resources."""
from pathlib import Path
import os
import sys


def portable_root() -> Path:
    """The desktop package supplies its outer EXE directory to its frozen sidecar."""
    override = os.environ.get("BREEZE_PORTABLE_ROOT")
    return Path(override).resolve() if override else Path(sys.executable).resolve().parent


def data_root() -> Path:
    """Resolve program-relative data storage regardless of the launch directory.

    Source runs use the repository root. Frozen releases use the EXE directory,
    never PyInstaller's temporary resource extraction directory. No drive letter
    or machine-specific user directory is built into the release defaults.
    """
    if runtime := os.environ.get('BREEZE_DATA_ROOT'):
        return Path(runtime).resolve()
    root = (portable_root() if getattr(sys, 'frozen', False)
            else Path(__file__).resolve().parents[2])
    return root / 'data'
