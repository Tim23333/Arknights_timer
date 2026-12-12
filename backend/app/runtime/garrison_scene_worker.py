"""Run the synchronous PC scene transaction in a disposable, read-only worker."""
import json
import logging
import os
from multiprocessing.connection import Pipe
from pathlib import Path
import subprocess
import sys
from threading import Lock, Thread
from time import monotonic

import msgpack

from ..errors import BY_CODE, CaptureError, TimelineError, code_for_reason
from .host_access import close_handle, duplicate_handle
from core.pc.pc_battle import InconsistentPcFrame, NoPcBattle, PcBattleReader, UnsupportedPcLayout
from core.pc.pc_domains import PcReadError, pc_read_reason
from core.pc.pc_garrison import PcGarrisonReader
from core.pc.pc_memory import WindowsProcessMemory
from core.pc.pc_unity import PcUnityReader
from core.emulator.stage_global_state.memory import ReadFailure


SCENE_TIMEOUT = 1.5
_STARTUP_TIMEOUT = 8.
_MAX_MESSAGE = 16 * 1024 * 1024
_retiring_lock = Lock()
_retiring = set()


def _reap(child):
    child.wait()
    with _retiring_lock:
        _retiring.discard(child)


class _SceneDiagnostics(logging.Handler):
    """Carry the existing reader's transition diagnostics into the main session log."""

    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append((record.levelno, record.getMessage(), getattr(record, 'evt', 'garrison.pc.scene')))


class SceneWorker:
    """One private pipe, one child, one in-flight transaction per binding."""

    def __init__(self, battle):
        self._battle = battle
        self._lock = Lock()
        self._child = self._pipe = None
        self._closed = False
        self._reading = False
        self._retry_at = 0.
        self._startup_deadline = None
        self.separate_enemies = False
        self.calls = 0
        self.sample_metrics = {}

    def _start(self):
        with _retiring_lock:
            if _retiring:
                raise CaptureError('CAPTURE.READ_TIMEOUT')
        import _winapi
        entry = [] if getattr(sys, 'frozen', False) else [str(Path(__file__).resolve().parents[2] / 'run.py')]
        pipe, remote = Pipe()
        try:
            child = subprocess.Popen(
                [sys.executable, *entry, '--garrison-scene-worker'], stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self._child, self._pipe = child, pipe
            with child.stdin as bootstrap:
                # Duplicate only grants from the current verified binding. Neither pipe endpoint is public.
                source = self._battle._memory.source
                with source._active_handle() as handle:
                    game = duplicate_handle(handle, target_process=child._handle)
                parent = _winapi.GetCurrentProcess()
                watch = _winapi.DuplicateHandle(parent, parent, child._handle, 0x00100000, False, 0)
                unity = self._battle._unity
                bootstrap.write(json.dumps({
                    'pipe': duplicate_handle(remote.fileno(), target_process=child._handle),
                    'watch': watch, 'game': game, 'image': str(source._image_path),
                    'type': self._battle._type_slot, 'stage': self._battle._stage_type_slot,
                    'handbook': self._battle._handbook_type_slot, 'key': self._battle._enemy_id_key.hex(),
                    'unity': [unity.assembly, unity.player] if unity else None,
                }).encode('ascii'))
        except BaseException:
            pipe.close()
            self._stop_locked()
            raise
        finally:
            remote.close()

    def _stop_locked(self):
        if self._child is not None:
            child = self._child
            child.kill()
            try:
                child.wait(timeout=.1)
            except subprocess.TimeoutExpired:
                # Keep the OS process handle until exit. Even a replacement binding must wait.
                with _retiring_lock:
                    _retiring.add(child)
                Thread(target=_reap, args=(child,), name='pc-scene-reap', daemon=True).start()
            self._child = None
            self._startup_deadline = None
        if self._pipe is not None and not self._reading:
            self._pipe.close()
            self._pipe = None

    def close(self):
        with self._lock:
            self._closed = True
            self._stop_locked()

    def read(self):
        with self._lock:
            if self._closed:
                return None
            if monotonic() < self._retry_at:
                raise CaptureError('CAPTURE.READ_TIMEOUT')
            if self._child is None:
                self._start()
                self._startup_deadline = monotonic() + _STARTUP_TIMEOUT
                # Launching frozen Python can take longer than the freshness budget for a sample.
                # No scene transaction begins until a later poll sees the worker ready.
                return None
            pipe = self._pipe
            startup_deadline = self._startup_deadline
            self._reading = True
        try:
            if startup_deadline is not None:
                if not pipe.poll(0.):
                    if monotonic() < startup_deadline:
                        return None
                    raise TimeoutError
                if pipe.recv_bytes(5) != b'ready':
                    raise ValueError('卫戍场景进程启动响应无效')
                self._startup_deadline = None
            pipe.send_bytes(b'1' if self.separate_enemies else b'0')
            if not pipe.poll(SCENE_TIMEOUT):
                raise TimeoutError
            # Windows AF_PIPE sends one overlapped message, including the entire payload.
            response = msgpack.unpackb(pipe.recv_bytes(_MAX_MESSAGE), raw=False, strict_map_key=False)
        except (EOFError, OSError, ValueError) as error:
            with self._lock:
                self._stop_locked()
                self._retry_at = monotonic() + .5
            if isinstance(error, TimeoutError):
                raise CaptureError('CAPTURE.READ_TIMEOUT') from error
            raise CaptureError('CAPTURE.READ_FAILED') from error
        finally:
            with self._lock:
                self._reading = False
                if self._child is None and self._pipe is not None:
                    self._pipe.close()
                    self._pipe = None
        for level, message, event in response.get('logs', ()):
            logging.getLogger('core.pc.pc_garrison').log(level, message, extra={'evt': event})
        if response['code']:
            raise TimelineError(response['code'])
        self.calls += response['calls']
        self.sample_metrics = response['metrics']
        return response['scene']


def _exit_with_parent(watch):
    import _winapi

    _winapi.WaitForSingleObject(watch, _winapi.INFINITE)
    os._exit(0)


def _sample(reader, separate_enemies):
    memory = reader.reader._memory
    before = memory.calls
    scene, code = None, None
    try:
        reader.enemy_lane_requested = True
        reader.separate_enemies = separate_enemies
        scene = reader.read()
    except NoPcBattle:
        pass
    except UnsupportedPcLayout:
        code = 'DATA.OFFSETS_MISMATCH'
    except InconsistentPcFrame:
        code = 'CAPTURE.FRAME_INCONSISTENT'
    except (PcReadError, ReadFailure) as error:
        reason = code_for_reason(pc_read_reason(error)) or 'CAPTURE.READ_FAILED'
        if BY_CODE[reason].severity != 'info':
            code = reason
    except TimelineError as error:
        code = error.code
    except (OSError, ValueError):
        code = 'CAPTURE.READ_FAILED'
    return {'scene': scene, 'code': code, 'metrics': reader.sample_metrics, 'calls': memory.calls - before}


def worker_main():
    from multiprocessing.connection import PipeConnection

    config = json.loads(sys.stdin.buffer.read(8193))
    Thread(target=_exit_with_parent, args=(config['watch'],), daemon=True).start()
    diagnostics = _SceneDiagnostics()
    source_log = logging.getLogger('core.pc.pc_garrison')
    source_log.addHandler(diagnostics)
    source_log.setLevel(logging.INFO)
    source_log.propagate = False
    with PipeConnection(config['pipe']) as pipe:
        try:
            with WindowsProcessMemory.borrow(config['game'], expected_image=config['image']) as memory:
                unity = PcUnityReader(*config['unity']) if config['unity'] else None
                battle = PcBattleReader(memory, config['type'], stage_type_slot=config['stage'],
                                        handbook_type_slot=config['handbook'], unity=unity,
                                        enemy_id_key=bytes.fromhex(config['key']))
                reader = PcGarrisonReader.from_battle(battle)
                pipe.send_bytes(b'ready')
                while True:
                    command = pipe.recv_bytes(1)
                    if command not in (b'0', b'1'):
                        return
                    response = _sample(reader, command == b'1')
                    if diagnostics.records:
                        response['logs'], diagnostics.records = diagnostics.records, []
                    payload = msgpack.packb(response, use_bin_type=True)
                    if len(payload) > _MAX_MESSAGE:
                        payload = msgpack.packb({'code': 'CAPTURE.READ_FAILED'}, use_bin_type=True)
                    pipe.send_bytes(payload)
        except (EOFError, BrokenPipeError):
            pass
        finally:
            close_handle(config['game'])
