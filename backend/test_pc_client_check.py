from threading import Event
from time import monotonic, sleep, time
from unittest.mock import Mock

import pytest

from backend.app.services.pc_client_check import PcClientCheck


def wait_for_state(check, state):
    deadline = monotonic() + 2
    while monotonic() < deadline:
        sample = check.snapshot()
        if sample['state'] == state:
            return sample
        sleep(.005)
    raise AssertionError(f'Expected {state}, received {check.snapshot()}')


def test_retries_after_failure_without_blocking_snapshot_reads():
    first, second, release = Event(), Event(), Event()

    def failure():
        first.set()
        raise RuntimeError('OS probe failed')

    def success():
        second.set()
        assert release.wait(2)
        return 'waiting_match'

    attempts = iter([failure, success])
    check = PcClientCheck(lambda: next(attempts, lambda: 'waiting_match')(), interval=.03)
    try:
        assert check.snapshot() == {'state': 'disabled', 'checked_at_ms': 0, 'revision': 0}
        check.set_enabled(True)
        assert first.wait(1)
        wait_for_state(check, 'discovery_unavailable')
        assert second.wait(1)
        release.set()
        connected = wait_for_state(check, 'connected')
        assert 0 <= time() * 1000 - connected['checked_at_ms'] < 2000
        assert check.protocol_state() == 'waiting_match'
    finally:
        release.set()
        check.set_enabled(False)


def test_toggle_during_check_discards_previous_result_and_starts_one_fresh_check():
    checking_old, checking_new = Event(), Event()
    release_old, release_new = Event(), Event()

    def result(started, release, state):
        started.set()
        assert release.wait(2)
        return state

    replies = iter([(checking_old, release_old, 'waiting_match'),
                   (checking_new, release_new, 'waiting_connection')])
    probe = Mock(side_effect=lambda: result(*next(replies)))
    check = PcClientCheck(probe)
    try:
        check.set_enabled(True)
        assert checking_old.wait(1)
        check.set_enabled(False)
        assert check.snapshot() == {'state': 'disabled', 'checked_at_ms': 0, 'revision': 0}
        check.set_enabled(True)
        release_old.set()
        assert checking_new.wait(1)
        check.set_enabled(True)
        assert check.snapshot() == {'state': 'checking', 'checked_at_ms': 0, 'revision': 0}
        release_new.set()
        wait_for_state(check, 'waiting_connection')
        assert probe.call_count == 2
    finally:
        release_old.set()
        release_new.set()
        check.set_enabled(False)


def test_slow_or_stalled_probe_cannot_extend_the_previous_green_sample(monkeypatch):
    from backend.app.services import pc_client_check

    clock = Mock(return_value=100.)
    monkeypatch.setattr(pc_client_check, 'monotonic', clock)
    check = PcClientCheck(lambda: 'waiting_match', interval=60)
    try:
        check.set_enabled(True)
        wait_for_state(check, 'connected')
        clock.return_value = 108.
        assert check.snapshot()['state'] == 'checking'
        assert check.protocol_state() == 'waiting_device'
    finally:
        check.set_enabled(False)


def test_click_wakes_poll_and_discards_in_flight_result_before_new_sample():
    started_old, release_old = Event(), Event()
    started_new, release_new = Event(), Event()
    attempts = []

    def detect():
        attempts.append(None)
        if len(attempts) == 1:
            started_old.set()
            assert release_old.wait(2)
            return 'waiting_match'
        started_new.set()
        assert release_new.wait(2)
        return 'waiting_connection'

    check = PcClientCheck(detect, interval=60)
    try:
        with pytest.raises(ValueError):
            check.request_check()
        check.set_enabled(True)
        assert started_old.wait(1)
        revision = check.request_check()
        release_old.set()
        assert started_new.wait(1)
        assert check.request_check() == revision
        assert check.snapshot() == {'state': 'checking', 'checked_at_ms': 0, 'revision': revision}
        release_new.set()
        assert wait_for_state(check, 'waiting_connection')['revision'] == revision
        assert len(attempts) == 2
        # Interrupt the 60-second idle interval for a subsequent click.
        later = check.request_check()
        assert later > revision
        assert wait_for_state(check, 'waiting_connection')['revision'] == later
        assert len(attempts) == 3
    finally:
        release_old.set()
        release_new.set()
        check.set_enabled(False)
