"""Only mock Win32/IPC boundaries. No real UAC or user-process reads occur."""

import threading
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import backend.app.runtime.host_access as access


@pytest.fixture
def authorization(monkeypatch):
    target = {"pid": 99, "created": 123.0, "name": "game.exe"}
    monkeypatch.setattr(access, "_identity", lambda pid: dict(target))
    monkeypatch.setattr(access, "_same_identity", lambda identity: identity == target)
    closed = Mock()
    monkeypatch.setattr(access, "close_handle", closed)
    monkeypatch.setattr(
        access, "duplicate_handle", lambda handle, **kwargs: handle + 1000
    )
    monkeypatch.setattr(access.pymem, "Pymem", lambda: SimpleNamespace())
    epoch = [1]
    service = access.HostAccess(lambda: epoch[0])
    yield service, target, closed, epoch
    service.close()


def test_explicit_authorization_grants_only_selected_process(
    authorization, monkeypatch
):
    service, target, closed, _ = authorization
    helper = Mock(return_value=(77, target, 1))
    monkeypatch.setattr(access, "request_grant", helper)
    assert helper.call_count == 0
    assert service.authorize("game.exe", 99)["authorization"] in {"pending", "granted"}
    service._future.result(2)
    assert service.status()["authorization"] == "granted"
    assert service.open_process("other.exe", 99) is None
    assert service.open_process("game.exe", 98) is None
    memory = service.open_process("game.exe", 99)
    assert memory.process_handle == 1077 and memory.process_id == 99
    assert service.close()
    closed.assert_called_once_with(77)


def test_cancel_closes_late_grant_without_adoption(authorization, monkeypatch):
    service, target, closed, _ = authorization
    entered, release = threading.Event(), threading.Event()

    def helper(*args):
        entered.set()
        release.wait(2)
        return 77, target, 1

    monkeypatch.setattr(access, "request_grant", helper)
    service.authorize("game.exe", 99)
    assert entered.wait(1)
    service.cancel()
    assert not service.close()
    release.set()
    service._future.result(2)
    assert service.open_process("game.exe", 99) is None
    assert service.status()["authorization"] == "cancelled"
    closed.assert_called_once_with(77)


def test_changed_capture_epoch_rejects_returned_handle(authorization, monkeypatch):
    service, target, closed, epoch = authorization

    def helper(*args):
        epoch[0] += 1
        return 77, target, 1

    monkeypatch.setattr(access, "request_grant", helper)
    service.authorize("game.exe", 99)
    service._future.result(2)
    assert service._grant is None
    closed.assert_called_once_with(77)


def test_restarted_process_revokes_grant_before_use(authorization, monkeypatch):
    service, target, closed, _ = authorization
    monkeypatch.setattr(access, "request_grant", lambda *args: (77, target, 1))
    service.authorize("game.exe", 99)
    service._future.result(2)
    monkeypatch.setattr(access, "_same_identity", lambda identity: False)
    assert service.open_process("game.exe", 99) is None
    assert service.status()["authorization"] == "expired"
    assert service.close()
    closed.assert_called_once_with(77)


def test_unauthenticated_response_never_duplicates_a_handle(monkeypatch):
    connection = Mock()
    connection.poll.return_value = True
    connection.recv_bytes.return_value = (
        b'{"payload":{"handle":77},"signature":"invalid"}'
    )
    server = Mock(address="test-pipe", accept=Mock(return_value=connection))
    monkeypatch.setattr(access, "_PipeServer", lambda: server)
    monkeypatch.setattr(access, "_launch_helper", Mock())
    monkeypatch.setattr(
        access, "_identity", lambda pid: {"pid": pid, "created": 1.0, "name": "test"}
    )
    duplicate = Mock()
    monkeypatch.setattr(access, "duplicate_handle", duplicate)
    with pytest.raises(ValueError, match="身份校验"):
        access.request_grant({"pid": 99}, 1, threading.Event())
    duplicate.assert_not_called()
    connection.close.assert_called_once()
    server.close.assert_called_once()


def test_acknowledgement_failure_closes_owned_copy(monkeypatch):
    key = b"a" * 32
    monkeypatch.setattr(access.secrets, "token_bytes", lambda length: key)
    monkeypatch.setattr(access.secrets, "token_hex", lambda length: "nonce")
    target = {"pid": 99, "created": 2.0, "name": "game.exe"}
    payload = {"handle": 77, "target": target}
    response = {
        "payload": payload,
        "signature": access._signature(key, "nonce", payload),
    }
    connection = Mock()
    connection.send_bytes.side_effect = [None, OSError("disconnected")]
    server = Mock(address="pipe", accept=Mock(return_value=connection))
    monkeypatch.setattr(access, "_PipeServer", lambda: server)
    monkeypatch.setattr(access, "_launch_helper", Mock())
    monkeypatch.setattr(access, "_identity", lambda pid: target)
    monkeypatch.setattr(access, "_same_identity", lambda value: True)
    monkeypatch.setattr(access, "_receive", lambda *args: response)
    monkeypatch.setattr(access, "duplicate_handle", lambda *args: 177)
    closed = Mock()
    monkeypatch.setattr(access, "close_handle", closed)
    with pytest.raises(OSError):
        access.request_grant(target, 1, threading.Event())
    closed.assert_called_once_with(177)


@pytest.mark.skipif(os.name != "nt", reason="Windows named-pipe transport")
def test_real_pipe_and_read_only_handle_handoff_without_elevation(monkeypatch):
    """Use this test's own Python process as target and never show a UAC prompt."""
    children = []

    def launch(address, key, parent, target):
        import json

        child = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve().parent / "run.py"),
                "--host-access-helper",
                address,
                key.hex(),
                json.dumps(parent),
                json.dumps(target),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        children.append(child)

    monkeypatch.setattr(access, "_launch_helper", launch)
    target = access._identity(os.getpid())
    handle = None
    try:
        handle, identity, epoch = access.request_grant(target, 8, threading.Event())
        assert identity == target and epoch == 8 and handle
        import ctypes
        query = ctypes.WinDLL('ntdll').NtQueryObject
        query.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                          ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
        buffer, returned = ctypes.create_string_buffer(56), ctypes.c_ulong()
        assert query(handle, 0, buffer, len(buffer), ctypes.byref(returned)) == 0
        import struct
        granted = struct.unpack_from('<I', buffer.raw, 4)[0]
        # Windows includes QUERY_LIMITED_INFORMATION when granting QUERY_INFORMATION.
        assert granted & access.READ_ACCESS == access.READ_ACCESS
        assert granted & ~(access.READ_ACCESS | 0x1000) == 0
        for child in children:
            stdout, stderr = child.communicate(timeout=10)
            assert child.returncode == 0, (stdout, stderr)
    finally:
        if handle is not None:
            access.close_handle(handle)
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


@pytest.mark.skipif(os.name != 'nt', reason='Windows named-pipe transport')
def test_pipe_accept_is_cancellable_without_a_connected_helper():
    from concurrent.futures import ThreadPoolExecutor
    server, cancel = access._PipeServer(), threading.Event()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(server.accept, cancel)
            cancel.set()
            with pytest.raises(TimeoutError):
                future.result(3)
    finally:
        server.close()


@pytest.mark.skipif(os.name != 'nt', reason='Windows named-pipe transport')
def test_pc_session_reuses_one_helper_for_new_process_identity(monkeypatch):
    import ctypes
    import json
    import struct
    from backend.app.runtime import pc_authorization as pc

    children = []
    launches = []
    root = Path(__file__).resolve().parent.parent
    target_command = [sys._base_executable, '-B', '-c', 'import time; time.sleep(30)']
    first = subprocess.Popen(target_command)
    children.append(first)
    image = pc.query_process_image(first.pid)
    monkeypatch.setattr(pc, '_PC_IMAGE', image.name)

    def launch(address, key, parent, target):
        args = [address, key.hex(), json.dumps(parent), json.dumps(target)]
        helper_source = ('from backend.app.runtime import pc_authorization as pc; import sys; '
                         'pc._PC_IMAGE = sys.argv[1]; pc_target = sys.argv[2:]; '
                         'from backend.app.runtime.host_access import helper_main; helper_main(pc_target)')
        child = subprocess.Popen([sys.executable, '-B', '-c', helper_source, image.name, *args], cwd=root,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        children.append(child)
        launches.append(child)

    monkeypatch.setattr(pc, '_launch_helper', launch)
    service = pc.PcReadAuthorization()

    def assert_read_only(handle):
        assert handle
        try:
            query = ctypes.WinDLL('ntdll').NtQueryObject
            query.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                              ctypes.POINTER(ctypes.c_ulong)]
            buffer, returned = ctypes.create_string_buffer(56), ctypes.c_ulong()
            assert query(handle, 0, buffer, len(buffer), ctypes.byref(returned)) == 0
            rights = struct.unpack_from('<I', buffer.raw, 4)[0]
            assert rights & access.READ_ACCESS == access.READ_ACCESS
            assert rights & ~(access.READ_ACCESS | 0x1000) == 0
        finally:
            pc.close_handle(handle)

    try:
        initial = access._identity(first.pid)
        service.authorize(initial, image)
        service._future.result(8)
        assert service.status() == 'granted'
        assert_read_only(service.open_process(initial, image))
        assert_read_only(service.open_process(initial, image))
        first.terminate()
        first.wait(5)
        assert service.open_process(initial, image) is None
        second = subprocess.Popen(target_command)
        children.append(second)
        replacement = access._identity(second.pid)
        assert replacement != initial
        assert service.open_process(replacement, image.parent / 'moved' / image.name) is None
        assert_read_only(service.open_process(replacement, image))
        assert len(launches) == 1
        assert service.close()
        stdout, stderr = launches[0].communicate(timeout=8)
        assert launches[0].returncode == 0, (stdout, stderr)
    finally:
        service.close()
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


@pytest.mark.skipif(os.name != 'nt', reason='Windows PC capture source')
def test_pc_rescan_and_source_switch_reuse_authorization(monkeypatch):
    from contextlib import contextmanager, nullcontext
    from pathlib import PureWindowsPath
    from backend.app.field_policy import PolicyStore
    from backend.app.runtime import pc_capture as pc

    image = PureWindowsPath('C:/game/Arknights.exe')
    entry = SimpleNamespace(pid=91, info={'name': image.name})
    process = SimpleNamespace(create_time=lambda: 123., name=lambda: image.name)
    monkeypatch.setattr(pc.psutil, 'process_iter', lambda *_: [entry])
    monkeypatch.setattr(pc.psutil, 'Process', lambda *_: process)
    monkeypatch.setattr(pc, 'query_process_image', lambda *_: image)
    monkeypatch.setattr(pc, 'perf_counter', lambda: 10.)
    deny = OSError('access denied')
    deny.winerror = 5
    monkeypatch.setattr(pc.WindowsProcessMemory, 'open', Mock(side_effect=deny))
    handle_closed = Mock()
    monkeypatch.setattr(pc, 'close_handle', handle_closed)

    @contextmanager
    def read_only_handle(handle, *, expected_image):
        assert handle == 131 and expected_image == image
        yield object()

    monkeypatch.setattr(pc.WindowsProcessMemory, 'borrow', read_only_handle)
    reader = Mock()
    reader.parallel_memory.side_effect = lambda: nullcontext(object())
    sample = SimpleNamespace(identity=(1, 2, 'level'), frame=100)
    reader.read.return_value = sample
    reader.read_domains.return_value = sample, {}
    policy = PolicyStore().snapshot()
    monkeypatch.setattr(pc.PcBattleReader, 'bind', Mock(return_value=reader))
    capture = pc.PcCapture()
    capture.close()
    permission = Mock(status=Mock(return_value='idle'), matches=Mock(return_value=True),
                      open_process=Mock(return_value=None))
    capture._access = permission

    capture.configure(True)
    assert capture.poll(policy, 1)[1].state == 'authorizing'
    permission.authorize.assert_called_once()
    permission.open_process.return_value = 131
    permission.status.return_value = 'granted'

    capture.configure(True)
    revision, reading = capture.poll(policy, 1)
    assert reading.state == 'current'
    assert capture.is_clock_current(revision, reading.process)
    capture.configure(False)
    capture.suspend_worker()
    assert not capture.is_clock_current(revision, reading.process)
    handle_closed.assert_called_once_with(131)
    permission.close.assert_not_called()
    capture.configure(True)
    assert capture.poll(policy, 1)[1].state == 'current'
    permission.authorize.assert_called_once()
    capture.release()
    capture.close()
    assert handle_closed.call_count == 2
    permission.close.assert_called_once()
