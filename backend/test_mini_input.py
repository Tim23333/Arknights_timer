"""Locked mini-table event scope and queued ownership, without global input hooks."""

import io
import json
import os
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication, QObject

from backend.app.runtime.mini_input import (
    MiniInputBridge,
    WHEEL,
    RIGHT_DOWN,
    RIGHT_UP,
    validate_config,
)
import backend.app.runtime.mini_input as mini
from backend.app.services.desktop_host import DesktopHost


def configuration(generation=1):
    return {
        "hwnd": "0x1234",
        "parentPid": os.getpid(),
        "locked": True,
        "tableRect": {"x": 10, "y": 20, "width": 30, "height": 40},
        "scaleFactor": 2.0,
        "generation": generation,
    }


@pytest.fixture
def bridge(monkeypatch):
    app = QCoreApplication.instance() or QCoreApplication([])
    owner = MiniInputBridge(os.getpid())
    monkeypatch.setattr(owner, "_start_if_requested", owner._stop.clear)
    monkeypatch.setattr(mini, "_native_window", lambda *args: (100, 200))
    monkeypatch.setattr(mini, '_window_pid', lambda hwnd: os.getpid())
    owner.configure(configuration())
    yield owner, app
    owner.close()


def test_only_table_wheel_and_right_events_are_consumed(bridge, monkeypatch):
    owner, app = bridge
    received = []
    owner.input_received.connect(received.append)
    check = Mock(return_value=(100, 200))
    monkeypatch.setattr(mini, "_native_window", check)
    assert not owner.handle_input(0x0200, 130, 250)  # mouse move
    check.assert_not_called()
    assert not owner.handle_input(WHEEL, 100, 200, 120)
    assert owner.handle_input(WHEEL, 130, 250, -120)
    assert owner.handle_input(RIGHT_DOWN, 130, 250)
    assert owner.handle_input(RIGHT_UP, 130, 250)
    app.processEvents()
    assert [event["kind"] for event in received] == ["wheel", "right"]
    assert received[0] == {
        "kind": "wheel",
        "x": 15.0,
        "y": 25.0,
        "delta": -120,
        "hwnd": "0x1234",
        "generation": 1,
    }


def test_outside_right_drag_keeps_its_release_and_owned_release_stays_paired(bridge):
    owner, app = bridge
    received = []
    owner.input_received.connect(received.append)
    assert not owner.handle_input(0x0201, 100, 200)  # left down outside
    assert not owner.handle_input(0x0200, 130, 250)  # move across the table
    assert not owner.handle_input(0x0202, 130, 250)  # left up over table
    assert not owner.handle_input(RIGHT_DOWN, 100, 200)
    assert not owner.handle_input(RIGHT_UP, 130, 250)
    assert owner.handle_input(RIGHT_DOWN, 130, 250)
    assert owner.handle_input(RIGHT_UP, 100, 200)  # paired, without a detail popup
    app.processEvents()
    assert received == []


def test_destroyed_foreign_or_occluded_window_cannot_consume_input(bridge, monkeypatch):
    owner, app = bridge
    received = []
    owner.input_received.connect(received.append)
    monkeypatch.setattr(mini, "_native_window", lambda *args: None)
    assert not owner.handle_input(WHEEL, 130, 250, 120)
    app.processEvents()
    assert received == []


def test_destroyed_hwnd_rejects_configuration_and_late_delivery(bridge, monkeypatch):
    owner, app = bridge
    received = []
    owner.input_received.connect(received.append)
    owner.handle_input(WHEEL, 130, 250, 120)
    monkeypatch.setattr(mini, '_window_pid', lambda hwnd: 0)
    with pytest.raises(ValueError):
        owner.configure(configuration(2))
    app.processEvents()
    assert received == []


def test_window_closed_before_unlock_delivery_still_releases_its_hook(bridge, monkeypatch):
    owner, app = bridge
    monkeypatch.setattr(mini, '_window_pid', lambda hwnd: 0)
    closing = {**configuration(2), 'locked': False}
    owner.configure(closing)
    assert owner._stop.is_set() and not owner._config['locked']
    assert not owner.handle_input(WHEEL, 130, 250, 120)


def test_late_close_for_another_window_cannot_unlock_the_current_window(bridge):
    owner, app = bridge
    with pytest.raises(ValueError):
        owner.configure({**configuration(2), 'locked': False, 'hwnd': '0x7777'})
    assert owner._config['locked'] and owner._generation == 1


def test_queued_event_from_old_window_configuration_is_discarded(bridge):
    owner, app = bridge
    received = []
    owner.input_received.connect(received.append)
    owner.handle_input(WHEEL, 130, 250, 120)
    owner.configure(configuration(2))
    app.processEvents()
    assert received == []


def test_unlock_and_shutdown_stop_consuming_events_and_retain_active_thread(bridge):
    owner, app = bridge
    config = configuration(2)
    config["locked"] = False
    owner.configure(config)
    assert not owner.handle_input(WHEEL, 130, 250, 120)
    owner._thread = Mock(is_alive=Mock(return_value=True))
    assert not owner.close()
    owner._thread.is_alive.return_value = False
    assert owner.close()
    assert not owner.handle_input(RIGHT_UP, 130, 250)


@pytest.mark.parametrize(
    "override",
    [
        {"parentPid": 0},
        {"generation": 0},
        {"locked": 1},
        {"hwnd": -1},
        {"scaleFactor": float("nan")},
        {"tableRect": {"x": 0, "y": 0, "width": -1, "height": 1}},
    ],
)
def test_invalid_or_stale_configuration_is_rejected(override):
    with pytest.raises(ValueError):
        validate_config({**configuration(), **override}, os.getpid(), 0)


def test_private_output_uses_event_envelope_and_keeps_diagnostics_separate(monkeypatch):
    app = QCoreApplication.instance() or QCoreApplication([])
    monkeypatch.setenv("BREEZE_DESKTOP_PARENT_PID", str(os.getpid()))
    runtime = QObject()
    runtime._closing = False
    output = io.StringIO()
    host = DesktopHost(runtime, event_stream=output)
    payload = {"kind": "wheel", "generation": 5}
    host._write_input(payload)
    assert json.loads(output.getvalue()) == {"event": "mini-input", "payload": payload}
    assert host.stop_input()
    runtime._closing = True
    host._write_input(payload)
    assert len(output.getvalue().splitlines()) == 1
