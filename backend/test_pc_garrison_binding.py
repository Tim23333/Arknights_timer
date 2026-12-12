from contextlib import contextmanager, nullcontext
from threading import Event, Thread
from unittest.mock import Mock
import pytest
from backend.app.errors import CaptureError

from backend.app.runtime.pc_capture import PcCapture


def test_pc_scene_uses_one_private_reader_for_the_verified_owner_before_a_battle(monkeypatch):
    capture = PcCapture()
    reader = Mock()
    reader.parallel_memory.side_effect = lambda: nullcontext(object())
    owner = (1, (50, 9., 2))
    scene = Mock()
    scene.read.return_value = {'round': 4}
    monkeypatch.setattr('backend.app.runtime.pc_capture._make_garrison_scene_worker', lambda fork: scene)
    try:
        capture.configure(True)
        capture.enable_garrison_scene(True)
        capture._reader = reader
        capture._process = owner[1]
        capture._garrison_authorized_owner = owner
        assert capture._clock_binding is None
        assert capture.garrison_owner() == owner
        capture._prepare_garrison(1)
        assert capture.read_garrison_scene((1, (50, 10., 2))) is None
        assert capture.read_garrison_scene((1, (50, 9., 1))) is None
        reader.parallel_memory.assert_not_called()
        assert capture.read_garrison_scene(owner) is None
        capture._prepare_garrison(1)
        assert capture.read_garrison_scene(owner) == {'round': 4}
        capture._prepare_garrison(1)
        assert reader.parallel_memory.call_count == 1
        started, resume = Event(), Event()
        def delayed():
            started.set()
            resume.wait(2)
            return {'round': 5}
        scene.read.side_effect = delayed
        results = []
        worker = Thread(target=lambda: results.append(capture.read_garrison_scene(owner)))
        worker.start()
        assert started.wait(2)
        capture.configure(False)
        assert capture.garrison_owner() is None
        resume.set()
        worker.join(2)
        assert results == [None]
    finally:
        capture.release()
        capture.close()


def test_failed_scene_fork_releases_only_its_reader_and_pending_work_can_be_disabled():
    capture = PcCapture()
    owner = (1, (52, 8., 1))
    reader = Mock()
    closed = []

    @contextmanager
    def lane():
        try:
            yield object()
        finally:
            closed.append(True)

    reader.parallel_memory.side_effect = lane
    reader.fork.side_effect = OSError('dedicated reader unavailable')
    try:
        capture.configure(True)
        capture.enable_garrison_scene(True)
        capture._reader = reader
        capture._process = owner[1]
        capture._garrison_authorized_owner = owner
        capture._clock_binding = (1, capture._process, reader)
        capture.read_garrison_scene(owner)
        capture._prepare_garrison(1)
        assert closed == [True] and capture.is_clock_current(1, capture._process)
        assert capture._reader is reader and capture._garrison_binding is None
        with pytest.raises(CaptureError, match='CAPTURE.READ_FAILED'):
            capture.read_garrison_scene(owner)
        capture.enable_garrison_scene(False)
        capture._prepare_garrison(1)
        assert reader.fork.call_count == 1 and capture.read_garrison_scene(owner) is None
        capture.enable_garrison_scene(True)
        reader.fork.side_effect = None
        capture.read_garrison_scene(owner)
        capture._prepare_garrison(1)
        capture.enable_garrison_scene(False)
        assert closed == [True, True] and capture.is_clock_current(1, capture._process)
    finally:
        capture.release()
        capture.close()
