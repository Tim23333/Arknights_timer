"""
启动微风的工具包后台服务，由 Electron 提供唯一前端。
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(_ROOT.parent))

if __name__ == "__main__":
    # Spawn children import this entry point without starting another runtime.
    if sys.argv[1:2] == ["--install-maintenance"]:
        from app.install_maintenance import main as maintain_installation

        sys.exit(maintain_installation(sys.argv[2:]))
    elif sys.argv[1:] == ["--garrison-scene-worker"]:
        from app.runtime.garrison_scene_worker import worker_main

        worker_main()
    elif "--host-access-helper" in sys.argv:
        from app.runtime.host_access import helper_main

        helper_main(sys.argv[sys.argv.index("--host-access-helper") + 1 :])
    else:
        from desktop_app import main

        main()
