"""python -m core.emulator.enemy_health 入口"""

import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))

from core.emulator.enemy_health.main import main

main()
