"""Replay two candidate causes of the live Round 5 interruption through PC capture and the disk writer."""
import json
from threading import Event

import pytest

from backend.app.logging_setup import JsonlSink, TimelineLogger
from backend.app.services.garrison_host_capture import HostCapture
from backend.app.services.garrison_host_source import Target
from backend.app.services.garrison_report_store import GarrisonReportStore
from backend.test_garrison_host_runtime import ReplayAdapter, wait_for
from backend.test_garrison_host_session import frame, full, scene


class FaultAdapter(ReplayAdapter):
    def __init__(self):
        super().__init__()
        self.missing_query = Event()
        self.drops = 0

    def discover(self, pc):
        if self.missing_query.is_set():
            self.missing_query.clear()
            return Target('discovery_unavailable', discovery_error='socket_table.AccessDenied')
        return super().discover(pc)

    def lost(self):
        return self.drops


@pytest.mark.parametrize('fault', ['adapter_drop_count_changed', 'ownership_discovery_failed'])
def test_pc_r5_interruption_and_boss_results_share_one_archive(tmp_path, fault):
    adapter = FaultAdapter()
    store = GarrisonReportStore(tmp_path / 'reports')
    sink = JsonlSink(tmp_path / 'reset.jsonl')
    capture = HostCapture(notify=lambda: None, report_store=store, source=adapter.source,
                          diagnostic=TimelineLogger(sink, 'pc-safe-replay').emit)
    seats = (0, 0, 0, 0)
    try:
        capture.configure((True, True))
        adapter.send(frame(300, full(71, 5, 5, names=list('ABCD'), self_seat=1, damage=seats,
                                     accounts=('a1', 'b2', 'c3', 'd4'))))
        original = wait_for(lambda: capture.snapshot().get('captureSessionId'))
        if fault == 'adapter_drop_count_changed':
            adapter.drops += 1
        else:
            adapter.missing_query.set()
        paused = wait_for(lambda: capture.snapshot().get('lastBattle'))
        assert (paused['captureSessionId'], paused['finished'], paused['round']) == (original, False, 5)
        assert paused['betaReport']['capture']['capture_last_close']['reason'] == fault

        def paused_archive():
            report = store.read(original)
            if report and (report['capture'].get('capture_last_close') or {}).get('reason') == fault:
                return report

        paused_file = wait_for(paused_archive)
        wait_for(lambda: capture.status_meta()['protocol_status'] == 'waiting_match')
        adapter.send(frame(302, scene(6, 3, seats)))  # Original TCP stream, no second full roster.
        wait_for(lambda: capture.snapshot().get('round') == 6)
        resumed = capture.snapshot()
        assert resumed['captureSessionId'] == original
        assert resumed['betaReport']['capture']['capture_last_close']['reason'] == fault
        assert resumed['betaReport']['capture']['capture_coverage'] == 'partial'
        adapter.send(frame(302, scene(9, 2, seats)) + frame(302, scene(14, 6, seats)) +
                     frame(302, scene(14, 7, (0, 477161, 0, 0))))
        wait_for(lambda: capture.snapshot().get('phase') == 7)
        # Exercise a hidden Boss in addition to the field test, which ended in Round 14.
        adapter.send(frame(302, scene(15, 6, seats)) + frame(302, scene(15, 8, (25, 30, 0, 10))), flags=17)
        wait_for(lambda: (capture.snapshot().get('lastBattle') or {}).get('finished'))
    finally:
        wait_for(capture.close)
        sink.close()
    assert set(adapter.requests) == {True}
    assert [path.stem for path in store.root.glob('*.json')] == [original]
    final = store.read(original, strict=True)
    assert final['archive']['finished'] and final['archive']['revision'] > paused_file['archive']['revision']
    assert set(final['rounds']) == {'5', '6', '9', '14', '15'}
    assert final['rounds']['14']['boss_settlement'] == dict(zip('1234', (0, 477161, 0, 0)))
    assert final['rounds']['15']['boss_settlement'] == dict(zip('1234', (25, 30, 0, 10)))
    rows = [json.loads(line) for line in sink.path.read_text(encoding='utf-8').splitlines()]
    resets = [row['ctx'] for row in rows if row['evt'] == 'garrison.host.source_reset' and row['ctx']['reason'] == fault]
    assert len(resets) == 1
    event = resets[0]
    assert (event['capture_session_id'], event['round'], event['phase']) == (original, 5, 5)
    if fault == 'adapter_drop_count_changed':
        assert (event['drops_before'], event['drops_after']) == (0, 1) and event['adapter']
    else:
        assert event['discovery_error'] == 'socket_table.AccessDenied'
