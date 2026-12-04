"""Isolated real HTTP/SSE backend for desktop acceptance. Commands arrive over stdin."""

import json
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.app.services.webui_preferences import WebUiPreferences
from backend.app.services.webui_server import WebUiServer
from backend.app.services.webui_stream import LatestStream
from backend.app.version import VERSION


def run(directory):
    streams = {key: LatestStream() for key in ("clock", "modules")}
    feed = threading.Event()
    stop = threading.Event()
    sample = {"fixedFrame": 120, "gameTime": 4.0, "connected": True}
    policy = {
        "generation": 0,
        "fields": [{"id": "stage_global.fixedFrame", "display": True, "collect": True}],
    }
    health = {"status": "ok", "logFormat": "jsonl", "subsystems": {}, "sessionId": "offline-qa"}
    operations = {"sessionId": "offline-qa", "revision": 0, "now": 0,
                  "series": {"general": [], "device": [], "protocol": []}}
    metrics_state = {}

    def command(name, params):
        if name in {'timer', 'mini'}:
            return {'window': 'addressing' if name == 'timer' else 'enemy-mini'}
        if name == 'manual-addressing':
            if params.get('operation') == 'processes':
                return {'processes':[{'name':'offline-test-process', 'pid':12345, 'recommended':True}]}
            if params.get('operation') == 'status':
                return {'state':'idle', 'processName':'', 'candidateCount':0, 'candidates':[], 'progress':0,
                        'error':'', 'requiresAdmin':False}
            raise ValueError('离线窗口验收禁止执行真实寻址或权限申请')
        if name == "logs-read":
            return {"sessionId": "offline-qa", "items": [], "nextCursor": 0}
        return {"ok": True, "accepted": True}

    def tick():
        while not stop.wait(1 / 60):
            if feed.is_set():
                frame = sample["fixedFrame"] + 1
                sample.update(fixedFrame=frame, gameTime=frame / 30, qaMs=time.time_ns() / 1e6)
                streams["clock"].publish("clock", dict(sample))

    server = WebUiServer(
        lambda: {"clock": dict(sample), "service": {}, "options": {}, "policyGeneration": 0,
                 "version": VERSION, **metrics_state},
        lambda: policy,
        lambda *_: policy,
        command,
        lambda _: "# 离线验收",
        health=lambda: health,
        operations=lambda: operations,
        asset_dir=ROOT / 'desktop' if '--regressions' in sys.argv else None,
        pet_root=directory / "pet",
        preferences=WebUiPreferences(directory / "columns.json"),
        streams=streams,
    )
    url = server.start()
    streams["clock"].publish("clock", dict(sample))
    worker = threading.Thread(target=tick)
    worker.start()
    print(json.dumps({"url": url}), flush=True)
    try:
        for line in sys.stdin:
            action = line.strip()
            if action == "start":
                feed.set()
            elif action == "pause":
                feed.clear()
            elif action == "counts":
                print(json.dumps(server.stream_counts()), flush=True)
            elif action.startswith("operations "):
                update = json.loads(action.split(" ", 1)[1])
                operations = update["history"]
                metrics_state.update(captureEngines=update["engines"],
                                     service={"operationsSessionId": operations["sessionId"],
                                              "operationsRevision": operations["revision"]})
                for topic, value in metrics_state.items():
                    streams["modules"].publish(topic, value)
            elif action == "close":
                break
    finally:
        stop.set()
        worker.join()
        server.stop()


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="breeze-replay-") as tmp:
        run(Path(tmp))
