"""Electron's data owner must work with a QtCore-only event loop."""

import os
from pathlib import Path
import subprocess
import sys
import time


def test_core_application_owns_runtime_without_native_widgets(tmp_path):
    program = r"""
import json
import sys
import time
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QCoreApplication, QSettings
sys.path.insert(0, str(Path.cwd() / 'backend'))
from app.runtime.controller import BackendRuntime
from app.custom_options import CustomOptions
assert 'PySide6.QtWidgets' not in sys.modules
app = QCoreApplication([])
root = Path(sys.argv[1])
options = CustomOptions(root / 'options.json')
options.load()
options.set('capture_engines', 'general_default', False)
options.set('capture_engines', 'garrison_default', False)
options.set('capture_engines', 'protocol_default', False)
options.set('websocket_api', 'enabled', False)
with patch('core.emulator.enemy_health.memcore.find_mumu_adb', return_value=None), \
     patch('core.emulator.enemy_health.memcore.load_adb_config', return_value={}):
    runtime = BackendRuntime(options=options, settings=QSettings(str(root / 'prefs.ini'), QSettings.IniFormat), start_services=False)
assert runtime.parent() is None
assert not any(type(value).__module__.startswith('PySide6.QtWidgets') for value in vars(runtime).values())
assert runtime.status['enemy'] == '未开始扫描'
runtime.set_rng_predict_count(35)
assert runtime._rng_predict_count == 35
runtime._on_toast_enabled_toggled(False)
assert options.get('toast')['enabled'] is False
runtime._on_field_policy_changed(runtime._field_policy.snapshot())
runtime._on_game_time_reset_main()
runtime.close()
deadline = time.monotonic() + 3
while not runtime._shutdown_finalized and time.monotonic() < deadline:
    app.processEvents()
    time.sleep(.01)
assert runtime._shutdown_finalized
print(json.dumps({'closed': True}))
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=30,
        env={
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            "BREEZE_DATA_ROOT": str(tmp_path / "data"),
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"closed": true' in result.stdout
