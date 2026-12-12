"""Offline scanner regressions for cancellation, process identity and float matching."""

import struct
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.app.runtime.manual_addressing import ManualAddressing, _scan_values


def test_compact_candidates_spill_and_reject_without_retaining_partial_batch(tmp_path, monkeypatch):
    from array import array
    from backend.app.runtime import manual_addressing as addressing

    monkeypatch.setattr(addressing, 'data_root', lambda: tmp_path)
    monkeypatch.setattr(addressing, '_RESULT_MEMORY_BYTES', 16)
    monkeypatch.setattr(addressing, '_RESULT_TOTAL_BYTES', 40)
    candidates = addressing._Candidates()
    try:
        candidates.append_batch(array('Q', [0x28, 0x128]))
        candidates.append_batch(array('Q', [0x228, 0x328]))
        assert candidates._file is not None
        assert list(candidates) == [0x28, 0x128, 0x228, 0x328]
        with pytest.raises(addressing._ScanBudgetExceeded):
            candidates.append_batch(array('Q', [0x428, 0x528]))
        assert len(candidates) == 4 and list(candidates.batch(2, 2)) == [0x228, 0x328]
    finally:
        candidates.close()
import backend.app.runtime.manual_addressing as scanner


def finished(service):
    service._future.result(timeout=3)
    return service.status()


def fake_memory(monkeypatch):
    memory = SimpleNamespace(process_handle=1, process_id=99, close_process=Mock())
    monkeypatch.setattr(scanner.pymem, "Pymem", lambda process: memory)
    created = [12.5]
    monkeypatch.setattr(
        scanner.psutil,
        "Process",
        lambda pid: SimpleNamespace(create_time=lambda: created[0]),
    )
    return memory, created


def test_float_scan_keeps_clock_alignment_and_partial_tail():
    values = bytearray(72)
    struct.pack_into("<f", values, 0x28, 12.5)
    struct.pack_into("<f", values, 0x2C, 12.5)
    assert list(_scan_values(bytes(values) + b"x", 0, 12.0, 13.0)) == [0x28]


@pytest.mark.parametrize(
    "minimum,maximum", [(True, 1), (float("nan"), 3), (float("inf"), 3), (3, 2)]
)
def test_invalid_range_does_not_open_process(minimum, maximum):
    service = ManualAddressing(Mock())
    try:
        with pytest.raises(ValueError):
            service.call(
                "start", {"processName": "game.exe", "min": minimum, "max": maximum}
            )
        assert service._future is None
    finally:
        assert service.close()


def test_refine_rejects_a_restarted_process(monkeypatch):
    memory, created = fake_memory(monkeypatch)
    monkeypatch.setattr(ManualAddressing, "_first_scan", lambda *args: [0x1028, 0x2028])
    service = ManualAddressing(Mock())
    try:
        service.call("start", {"processName": "game.exe", "min": 1.0, "max": 2.0})
        assert finished(service)["candidateCount"] == 2
        created[0] += 5
        service.call("refine", {"min": 2.0, "max": 3.0})
        result = finished(service)
        assert result["state"] == "error" and result["code"] == "CAPTURE.READ_FAILED"
        assert "进程已重启" in result["error"]
        assert memory.close_process.call_count == 2
    finally:
        assert service.close()


def test_cancel_retains_worker_until_io_returns_and_rejects_late_result(monkeypatch):
    memory, _ = fake_memory(monkeypatch)
    entered, release = threading.Event(), threading.Event()

    def blocked(*args):
        entered.set()
        release.wait(3)
        return [0x1028]

    monkeypatch.setattr(ManualAddressing, "_first_scan", blocked)
    service = ManualAddressing(Mock())
    try:
        service.call("start", {"processName": "game.exe", "min": 1.0, "max": 2.0})
        assert entered.wait(1)
        assert service.call("cancel", {})["stopping"]
        assert not service.close()
        release.set()
        result = finished(service)
        assert result["candidateCount"] == 0 and result["state"] == "cancelled"
        memory.close_process.assert_called_once()
        assert service.close()
    finally:
        release.set()
        service.close()


def test_apply_uses_provider_result_without_fabricating_success():
    provider = Mock(apply_hook=Mock(return_value={"ok": False, "message": "offline"}))
    service = ManualAddressing(provider)
    try:
        result = service.call("apply", {"processName": "game.exe", "address": "0x1028"})
        assert result == {"ok": False, "message": "offline"}
        provider.apply_hook.assert_called_once_with("game.exe", "0x1028")
        with pytest.raises(ValueError):
            service.call("apply", {"processName": "game.exe", "address": "-1"})
    finally:
        assert service.close()


def test_permission_failure_is_explicit_and_retryable(monkeypatch):
    monkeypatch.setattr(
        scanner.pymem, "Pymem", Mock(side_effect=PermissionError("denied"))
    )
    service = ManualAddressing(Mock())
    try:
        service.call("start", {"processName": "game.exe", "min": 1.0, "max": 2.0})
        result = finished(service)
        assert result["state"] == "error" and result["requiresAdmin"]
        assert result["code"] == "CAPTURE.READ_FAILED"
    finally:
        assert service.close()


@pytest.mark.parametrize('operation', ['start', 'refine', 'apply', 'authorize'])
def test_late_mutation_cannot_restart_after_newer_cancel(operation, monkeypatch):
    service = ManualAddressing(Mock())
    start, apply, authorize = Mock(), Mock(), Mock()
    monkeypatch.setattr(service, '_start', start)
    monkeypatch.setattr(service, '_apply', apply)
    monkeypatch.setattr(service._access, 'authorize', authorize)
    try:
        assert service.call('cancel', {'clientId': 'manual-page-1', 'operationSequence': 2})['state'] == 'cancelled'
        result = service.call(operation, {'clientId': 'manual-page-1', 'operationSequence': 1})
        assert result == {'accepted': False, 'superseded': True, 'code': 'UI.REQUEST_REJECTED'}
        start.assert_not_called()
        apply.assert_not_called()
        authorize.assert_not_called()
    finally:
        assert service.close()


def test_polling_does_not_advance_mutation_watermark(monkeypatch):
    service = ManualAddressing(Mock())
    start = Mock(return_value={'state': 'scanning'})
    monkeypatch.setattr(service, '_start', start)
    try:
        service.call('cancel', {'clientId': 'manual-page-1', 'operationSequence': 1})
        service.call('status', {'clientId': 'manual-page-1', 'operationSequence': 100})
        assert service.call('start', {'clientId': 'manual-page-1', 'operationSequence': 2})['state'] == 'scanning'
        start.assert_called_once()
        assert service.call('start', {'clientId': 'manual-page-1', 'operationSequence': 2})['superseded']
    finally:
        assert service.close()


@pytest.mark.parametrize('params', [
    {'clientId': 'manual-page-1'}, {'operationSequence': 1},
    {'clientId': '../bad', 'operationSequence': 1},
    {'clientId': 'manual-page-1', 'operationSequence': True},
    {'clientId': 'manual-page-1', 'operationSequence': 1.5},
    {'clientId': 'manual-page-1', 'operationSequence': 0},
    {'clientId': 'manual-page-1', 'operationSequence': 2 ** 53},
])
def test_invalid_mutation_identity_is_rejected_before_operation(params, monkeypatch):
    service = ManualAddressing(Mock())
    start = Mock()
    monkeypatch.setattr(service, '_start', start)
    try:
        with pytest.raises(ValueError, match='请求'):
            service.call('start', params)
        start.assert_not_called()
    finally:
        assert service.close()


def test_client_watermarks_are_bounded_and_expire_without_evicting_live_clients(monkeypatch):
    monkeypatch.setattr(scanner, 'MAX_REQUEST_CLIENTS', 2)
    now = [10.0]
    monkeypatch.setattr(scanner.time, 'monotonic', lambda: now[0])
    service = ManualAddressing(Mock())
    try:
        for client in ('manual-page-1', 'manual-page-2'):
            service.call('cancel', {'clientId': client, 'operationSequence': 3})
        with pytest.raises(ValueError, match='请求客户端'):
            service.call('cancel', {'clientId': 'manual-page-3', 'operationSequence': 1})
        assert len(service._request_watermarks) == 2
        assert service.call('start', {'clientId': 'manual-page-1', 'operationSequence': 2})['superseded']
        now[0] += scanner.REQUEST_CLIENT_TTL + 1
        service.call('cancel', {'clientId': 'manual-page-3', 'operationSequence': 1})
        assert set(service._request_watermarks) == {'manual-page-3'}
    finally:
        assert service.close()


def test_old_page_close_cannot_cancel_new_pages_task_but_explicit_cancel_can(monkeypatch):
    service = ManualAddressing(Mock())
    start = Mock(return_value={'state': 'scanning'})
    monkeypatch.setattr(service, '_start', start)
    cancel_access = Mock()
    monkeypatch.setattr(service._access, 'cancel', cancel_access)
    try:
        service.call('start', {'clientId': 'manual-page-1', 'operationSequence': 1})
        service.call('start', {'clientId': 'manual-page-2', 'operationSequence': 1})
        assert service.call('cancel', {'clientId': 'manual-page-1', 'operationSequence': 3,
                                       'onlyOwned': True})['superseded']
        cancel_access.assert_not_called()
        assert service.call('authorize', {'clientId': 'manual-page-1',
                                          'operationSequence': 2})['superseded']
        assert service.call('cancel', {'clientId': 'manual-page-1',
                                       'operationSequence': 4})['state'] == 'cancelled'
        cancel_access.assert_called_once()
    finally:
        assert service.close()


@pytest.mark.parametrize('value', [None, 1, 'true'])
def test_lifecycle_cancel_ownership_flag_requires_boolean(value):
    service = ManualAddressing(Mock())
    try:
        with pytest.raises(ValueError, match='取消'):
            service.call('cancel', {'clientId': 'manual-page-1',
                                    'operationSequence': 1, 'onlyOwned': value})
    finally:
        assert service.close()
