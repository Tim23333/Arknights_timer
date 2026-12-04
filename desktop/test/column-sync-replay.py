"""Offline workbench and mini acceptance with controlled live samples."""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.app.services.pet_resources import PetResources  # noqa: E402 - standalone fixture bootstrap
from backend.app.models.character import CHARACTER_COLUMN_DEFS  # noqa: E402
from backend.app.models.enemy import ENEMY_COLUMN_DEFS  # noqa: E402
from backend.app.services.resource_paths import plugin_resources_root  # noqa: E402
from backend.app.services.webui_preferences import WebUiPreferences  # noqa: E402
from backend.app.services.webui_server import WebUiServer  # noqa: E402
from backend.app.services.webui_stream import LatestStream  # noqa: E402


def run(directory):
    os.environ["BREEZE_DATA_ROOT"] = str(directory / "data")
    meta = {"sessionId": "columns-offline", "policyGeneration": 0, "sourceFrame": 100,
            "latestKnownFrame": 100, "collectionState": "current"}
    enemy_meta = {**meta, "captureSource": "pc"}
    payload = {"meta": enemy_meta, "items": [
        {"id": str(index), "name": f"合成敌人 {index + 1}", "lifecycle": "active",
         "position": {"x": index + 0.1254, "y": 0},
         "columns": {"name": f"合成敌人 {index + 1}", "hp": "10/20", "pos": f"({index}, 0)"},
         "fieldStates": {"enemy.name": {"collectionState": "static", "sourceFrame": None},
                         "enemy.hp": {"collectionState": "current", "sourceFrame": 100},
                         "enemy.pos": {"collectionState": "current", "sourceFrame": 100}}}
        for index in range(30)]}

    # The local policy hides lifecycle, as it does in the reported session.
    pending = {"id": "pc-spawn-1", "name": "待出场样例", "planned": True,
               "fieldStates": {"enemy.name": {"collectionState": "static"}}}
    spawned = {**payload["items"][1], "id": "pc-enemy-31", "name": pending["name"],
               "columns": {**payload["items"][1]["columns"], "name": pending["name"]}}
    bootstrap_enemies = {**payload, "items": [pending, *payload["items"]]}
    def visible_columns(definitions):
        return [{**column, **({"path": "position"} if column["key"] == "pos" else {})}
                for column in definitions if column["key"] in {"row", "name", "hp", "pos"}]

    columns = {"enemy": visible_columns(ENEMY_COLUMN_DEFS), "character": visible_columns(CHARACTER_COLUMN_DEFS)}
    policy = {"generation": 0, "fields": [
        {"id": f"enemy.{key}", "domain": "enemy", "label": label,
         "collect": True, "display": True, "publish": True, "paths": [f"enemies.items[].{key}"]}
        for key, label in (("name", "名称"), ("hp", "血量"), ("pos", "位置"))]}
    character = {"meta": meta, "items": [{"id": "operator", "name": "合成干员", "kind": "operator",
        "position": {"x": 1, "y": 2, "row": 2, "col": 1},
        "fieldStates": {"character.pos": {"collectionState": "current", "sourceFrame": 100}}}]}
    clock = {"fixedFrame": 100, "gameTime": 100 / 30, "realPlayTime": 25, "connected": True,
             "meta": {**meta, "captureSource": "pc"}}
    engines = {"source": "pc", "general_enabled": True, "garrison_enabled": False,
               "pc_capture": {"state": "current", "message": "已读取 PC 战斗数据"}}
    streams = {key: LatestStream() for key in ("clock", "modules", "enemy-fast")}
    server = WebUiServer(
        lambda: {"clock": clock, "enemies": bootstrap_enemies, "characters": character,
                 "columns": columns, "captureEngines": engines, "enemyFastStream": True,
                 "service": {}, "options": {}, "policyGeneration": 0},
        lambda: policy, lambda *_: policy,
        lambda *_: {"ok": True, "accepted": True}, lambda _: "# 离线列顺序验收",
        asset_dir=ROOT / "desktop/src/renderer", streams=streams,
        pet_root=directory / "pet", background_root=directory / "backgrounds",
        preferences=WebUiPreferences(directory / "columns.json"),
    )
    server._pet = PetResources(root=directory / "pet", plugin_resource_root=plugin_resources_root("breeze"))
    streams["clock"].publish("clock", clock)
    streams["modules"].publish("enemies", bootstrap_enemies)
    streams["modules"].publish("characters", character)
    streams["modules"].publish("captureEngines", engines)
    print(json.dumps({"url": server.start()}), flush=True)
    try:
        for line in sys.stdin:
            command = line.strip()
            if command == "counts":
                print(json.dumps(server.stream_counts()), flush=True)
            elif command == "fast":
                first = payload["items"][0]
                streams["enemy-fast"].publish("enemy_fast", {"meta": {
                    **enemy_meta, "sourceFrame": 108, "latestKnownFrame": 109},
                    "items": [{"id": first["id"], "hp": 108, "position": {"x": 1.25, "y": 2},
                        "fieldStates": {"enemy.hp": {"collectionState": "current", "sourceFrame": 108},
                                        "enemy.pos": {"collectionState": "current", "sourceFrame": 108}}}]})
                print(json.dumps({"fast": 108}), flush=True)
            elif command.startswith("frame "):
                _, raw_frame, state = command.split()
                frame = int(raw_frame)
                sample_meta = {**enemy_meta, "sourceFrame": frame, "latestKnownFrame": frame}
                if state == "failed":
                    enemies = {"items": [], "meta": {**sample_meta, "sourceFrame": None,
                        "collectionState": "unavailable", "reason": "frame_inconsistent"}}
                else:
                    first = payload["items"][0]
                    rows = [{**first, "columns": {**first["columns"], "hp": f"{frame}/200"}},
                            *payload["items"][1:]]
                    if state == "with-plan":
                        rows.insert(0, pending)
                    elif state == "spawned":
                        rows.insert(1, spawned)
                    enemies = {"items": rows, "meta": sample_meta}
                streams["clock"].publish("clock", {**clock, "fixedFrame": frame,
                    "gameTime": frame / 30, "realPlayTime": frame / 4,
                    "meta": {**clock["meta"], **sample_meta}})
                streams["modules"].publish("enemies", enemies)
                streams["modules"].publish("captureEngines", {**engines,
                    "pc_capture": {**engines["pc_capture"], "metrics": {"samples": frame}}})
                print(json.dumps({"frame": frame}), flush=True)
            elif command == "clock-unavailable":
                streams["clock"].publish("clock", {"connected": False, "meta": {
                    **clock["meta"], "sourceFrame": None, "collectionState": "unavailable"}})
            elif command == "close":
                break
    finally:
        server.stop()


if __name__ == "__main__":
    cache = ROOT / ".cache/frontend-unification/column-sync"
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="offline-", dir=cache) as temporary:
        run(Path(temporary))
