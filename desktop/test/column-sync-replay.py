"""Static offline main/mini column-sync acceptance; no game or capture worker."""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.app.services.pet_resources import PetResources  # noqa: E402 - standalone fixture bootstrap
from backend.app.services.resource_paths import plugin_resources_root  # noqa: E402
from backend.app.services.webui_preferences import WebUiPreferences  # noqa: E402
from backend.app.services.webui_server import WebUiServer  # noqa: E402
from backend.app.services.webui_stream import LatestStream  # noqa: E402


def run(directory):
    os.environ["BREEZE_DATA_ROOT"] = str(directory / "data")
    meta = {"sessionId": "columns-offline", "policyGeneration": 0, "sourceFrame": 100,
            "latestKnownFrame": 100, "collectionState": "current"}
    payload = {"meta": meta, "items": [
        {"id": str(index), "name": f"合成敌人 {index + 1}", "lifecycle": "active",
         "columns": {"name": f"合成敌人 {index + 1}", "hp": "10/20", "pos": f"({index}, 0)"},
         "fieldStates": {"enemy.name": {"collectionState": "static", "sourceFrame": None},
                         "enemy.hp": {"collectionState": "current", "sourceFrame": 100},
                         "enemy.pos": {"collectionState": "current", "sourceFrame": 100}}}
        for index in range(30)]}
    columns = [{"key": key, "label": label, "width": width, "default": True}
               for key, label, width in (("row", "序号", 40), ("name", "名称", 190),
                                         ("hp", "血量", 185), ("pos", "位置", 160))]
    policy = {"generation": 0, "fields": [
        {"id": f"enemy.{key}", "domain": "enemy", "label": label,
         "collect": True, "display": True, "publish": True, "paths": [f"enemies.items[].{key}"]}
        for key, label in (("name", "名称"), ("hp", "血量"), ("pos", "位置"))]}
    clock = {"fixedFrame": 100, "gameTime": 100 / 30, "connected": True, "meta": meta}
    streams = {key: LatestStream() for key in ("clock", "modules")}
    server = WebUiServer(
        lambda: {"clock": clock, "enemies": payload, "columns": {"enemy": columns},
                 "service": {}, "options": {}, "policyGeneration": 0},
        lambda: policy, lambda *_: policy,
        lambda *_: {"ok": True, "accepted": True}, lambda _: "# 离线列顺序验收",
        asset_dir=ROOT / "desktop/src/renderer", streams=streams,
        pet_root=directory / "pet", background_root=directory / "backgrounds",
        preferences=WebUiPreferences(directory / "columns.json"),
    )
    server._pet = PetResources(root=directory / "pet", plugin_resource_root=plugin_resources_root("breeze"))
    streams["clock"].publish("clock", clock)
    streams["modules"].publish("enemies", payload)
    print(json.dumps({"url": server.start()}), flush=True)
    try:
        for line in sys.stdin:
            if line.strip() == "counts":
                print(json.dumps(server.stream_counts()), flush=True)
            elif line.strip() == "close":
                break
    finally:
        server.stop()


if __name__ == "__main__":
    cache = ROOT / ".cache/frontend-unification/column-sync"
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="offline-", dir=cache) as temporary:
        run(Path(temporary))
