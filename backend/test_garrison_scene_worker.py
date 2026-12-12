"""Exercise the real Windows worker using only an empty slot in this test process."""
import ctypes
import os
import subprocess
import sys
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock
import msgpack
import pytest

from backend.app.errors import CaptureError
from backend.app.runtime.garrison_scene_worker import SceneWorker
from core.pc.pc_battle import PcBattleReader
from core.pc.pc_garrison import _TYPE_SLOTS
from core.pc.pc_memory import WindowsProcessMemory


def test_slow_boot_does_not_consume_or_age_the_first_scene(monkeypatch):
    import backend.app.runtime.garrison_scene_worker as module

    worker, child, pipe = SceneWorker(None), Mock(), Mock()
    def launch():
        worker._child, worker._pipe = child, pipe
    clock = Mock(return_value=100.)
    monkeypatch.setattr(module, 'monotonic', clock)
    monkeypatch.setattr(worker, '_start', launch)
    scene = {'round': 1}
    pipe.poll.side_effect = [False, True, True]
    pipe.recv_bytes.side_effect = [b'ready', msgpack.packb({'scene': scene, 'code': None, 'calls': 1, 'metrics': {}})]
    try:
        assert worker.read() is None
        clock.return_value += 3.
        assert worker.read() is None
        pipe.send_bytes.assert_not_called()
        assert worker.read() == scene
        pipe.send_bytes.assert_called_once()
    finally:
        worker.close()


def test_delayed_exit_blocks_new_bindings_and_close_returns(monkeypatch):
    import backend.app.runtime.garrison_scene_worker as module

    worker, child, pipe = SceneWorker(None), Mock(), Mock()
    worker._child, worker._pipe = child, pipe
    exit_allowed, exited = Event(), Event()
    def wait(timeout=None):
        if timeout is not None:
            raise subprocess.TimeoutExpired('worker', timeout)
        assert exit_allowed.wait(2.)
    reap = module._reap
    def observe_reap(process):
        reap(process)
        exited.set()
    child.wait.side_effect = wait
    monkeypatch.setattr(module, '_reap', observe_reap)
    try:
        worker.close()
        pipe.close.assert_called_once()
        assert worker.read() is None
        with pytest.raises(CaptureError, match='CAPTURE.READ_TIMEOUT'):
            SceneWorker(None).read()
        child.kill.assert_called_once()
    finally:
        exit_allowed.set()
        assert exited.wait(2.)
    assert child not in module._retiring


def test_timeout_reaps_the_old_process_before_starting_the_next_read(monkeypatch):
    worker = SceneWorker(None)
    child, pipe = Mock(), Mock()
    worker._child, worker._pipe = child, pipe
    pipe.poll.return_value = False
    with pytest.raises(CaptureError, match='CAPTURE.READ_TIMEOUT'):
        worker.read()
    child.kill.assert_called_once()
    child.wait.assert_called_once()
    pipe.close.assert_called_once()
    assert worker._child is None and worker._pipe is None
    monkeypatch.setattr(worker, '_start', Mock())
    with pytest.raises(CaptureError, match='CAPTURE.READ_TIMEOUT'):
        worker.read()
    worker._start.assert_not_called()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows read-only worker')
def test_child_uses_the_granted_handle_and_recovers_after_an_unresponsive_read(monkeypatch):
    import psutil
    import backend.app.runtime.garrison_scene_worker as module

    slot = ctypes.c_uint64(0)
    battle_rva, scene_rva = next(iter(_TYPE_SLOTS.values()))
    with WindowsProcessMemory.open(os.getpid(), expected_image=sys.executable) as memory:
        reader = PcBattleReader(memory, ctypes.addressof(slot) + battle_rva - scene_rva)
        worker = SceneWorker(reader)
        def await_first_read(previous_calls):
            deadline = monotonic() + 8.
            while worker.calls == previous_calls and monotonic() < deadline:
                assert worker.read() is None
                sleep(.01)
            assert worker.calls > previous_calls
        try:
            await_first_read(0)
            pid = worker._child.pid
            assert worker.calls > 0
            assert worker.read() is None and worker._child.pid == pid
            psutil.Process(pid).suspend()
            monkeypatch.setattr(module, 'SCENE_TIMEOUT', .05)
            with pytest.raises(CaptureError, match='CAPTURE.READ_TIMEOUT'):
                worker.read()
            assert not psutil.pid_exists(pid)
            worker._retry_at = 0.
            await_first_read(worker.calls)
            assert worker._child.pid != pid
        finally:
            worker.close()
