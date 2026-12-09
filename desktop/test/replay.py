"""Isolated real HTTP/SSE backend for desktop acceptance. Commands arrive over stdin."""

import json
import os
import ctypes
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


def process_memory():
    if os.name == 'nt':
        words = [('cb', ctypes.c_ulong), ('faults', ctypes.c_ulong)]
        measures = [(name, ctypes.c_size_t) for name in
                    ('peakWorking', 'working', 'peakPaged', 'paged', 'peakNonPaged', 'nonPaged',
                     'pagefile', 'peakPagefile', 'private')]
        class Memory(ctypes.Structure):
            _fields_ = words + measures
        counters = Memory()
        counters.cb = ctypes.sizeof(counters)
        handle = ctypes.c_void_p(-1)
        if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return {'workingSet': counters.working, 'privateBytes': counters.private}
    else:
        statm = Path('/proc/self/statm')
        if statm.exists():
            return {'workingSet': int(statm.read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE')}
    return {}


def run(directory):
    streams = {key: LatestStream() for key in ("clock", "modules", "enemy-fast")}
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
    archive = None
    if '--archive' in sys.argv:
        from backend.app.services.garrison_report_store import GarrisonReportStore
        from backend.test_shop_history import sample as shop_sample

        archive = GarrisonReportStore()
        ident = 'a' * 32
        for sequence in range(1, 61):
            sample_row = shop_sample(sequence, 0)
            sample_row['chessState'] = {'sourceFrame': sequence, 'hand': [
                {'id': 4, 'chessId': 'piece', 'characterId': 'char_test', 'squadType': 1}]}
            archive.shop_history.observe(ident, sample_row)
        report = {'captureSessionId': ident, 'rounds': {'3': {}}, 'players': {'1': '甲'},
                  'capture': {'stageId': 'fixture', 'stageSeed': 5, 'self': 1}}
        archive.save(archive.with_shop_history(report), finished=True, revision=1)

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
                if 'meta' in sample:
                    sample['meta'] = {**sample['meta'], 'sourceFrame': frame}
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
        report_store=archive,
    )
    package_path = None
    if '--resource-package' in sys.argv:
        from zipfile import ZIP_DEFLATED, ZipFile
        from backend.app.services.resource_versions import manifest_bytes

        bundled = server._resources.bundled.manifest
        # Verify and install the actual release descriptors. Identical objects
        # can be resolved from the read-only bundle instead of the upload.
        package_path = directory / 'resource-version.zip'
        with ZipFile(package_path, 'w', compression=ZIP_DEFLATED) as archive_file:
            archive_file.writestr('snapshot.json', manifest_bytes({**bundled, 'revision': bundled['revision'] + 1}))
    url = server.start()
    streams["clock"].publish("clock", dict(sample))
    worker = threading.Thread(target=tick)
    worker.start()
    print(json.dumps({"url": url, **({"packagePath": str(package_path)} if package_path else {})}), flush=True)
    try:
        for line in sys.stdin:
            action = line.strip()
            if action == "start":
                feed.set()
            elif action == "pause":
                feed.clear()
            elif action == "counts":
                print(json.dumps(server.stream_counts()), flush=True)
            elif action == "soak-stats":
                from backend.app.resource_control.weighted_cache import resource_cache
                print(json.dumps({'memory': process_memory(), 'pid': os.getpid(), 'fixedFrame': sample['fixedFrame'],
                                  'streams': server.stream_counts(), 'cache': resource_cache.stats(),
                                  'transport': server._transport.budget.stats(),
                                  'publishers': {key: stream.stats() for key, stream in streams.items()}}), flush=True)
            elif action.startswith("soak-replay "):
                values = json.loads(action.split(" ", 1)[1])
                for topic, value in values.items():
                    if topic == 'clock':
                        sample.update(value)
                        continue
                    if topic == 'captureEngines':
                        metrics_state[topic] = value
                    if topic == 'enemyFastStream':
                        metrics_state[topic] = value
                        continue
                    channel = {'garrison_enemies': 'enemy-fast', 'garrison_clock': 'clock'}.get(topic, 'modules')
                    streams[channel].publish(topic, value)
            elif action.startswith("garrison-replay "):
                topic, value = json.loads(action.split(" ", 1)[1])
                if topic == 'initial':
                    metrics_state.update(value)
                elif topic in ('garrison', 'garrison_enemies', 'garrison_clock'):
                    channel = {'garrison': 'modules', 'garrison_enemies': 'enemy-fast',
                               'garrison_clock': 'clock'}[topic]
                    streams[channel].publish(topic, value)
            elif action.startswith("operations "):
                update = json.loads(action.split(" ", 1)[1])
                operations = update["history"]
                metrics_state.update(captureEngines=update["engines"],
                                     service={"operationsSessionId": operations["sessionId"],
                                              "operationsRevision": operations["revision"]})
                for topic, value in metrics_state.items():
                    streams["modules"].publish(topic, value)
            elif action.startswith("roguelike-replay "):
                streams['modules'].publish('roguelike', json.loads(action.split(" ", 1)[1]))
            elif action.startswith("table-replay "):
                updates = json.loads(action.split(" ", 1)[1])
                metrics_state["enemyFastStream"] = True
                for topic, value in updates.items():
                    if topic in ("captureEngines", "columns"):
                        metrics_state[topic] = value
                    if topic in ("captureEngines", "columns", "enemy_fast", "enemies", "characters"):
                        channel = "enemy-fast" if topic == "enemy_fast" else "modules"
                        streams[channel].publish(topic, value)
            elif action == "close":
                break
    finally:
        stop.set()
        worker.join()
        server.stop()


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="breeze-replay-") as tmp:
        root = Path(tmp)
        os.environ["BREEZE_DATA_ROOT"] = str(root / "data")
        run(root)
