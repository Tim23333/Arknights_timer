"""Deterministic replays of the final-round operations counter."""
import unittest

from core.emulator.enemy_health.frame_metrics import CaptureRate


class CaptureRateReplayTests(unittest.TestCase):
    def setUp(self):
        self.rate = CaptureRate()
        self.events = []

    def sample(self, end, frame, *, start=None, identity='battle', **changes):
        fields = dict(started=end - 0.1 if start is None else start,
                      finished=end, frame=frame, consistent=True, usable=True, paused=False)
        return self.rate.observe_round(identity, on_report=self.events.append, **{**fields, **changes})

    def test_final_round_replay_and_duplicate_only_window(self):
        self.sample(3, 100, start=0)
        self.sample(3.5, 100)
        self.sample(4, 101, retried=True)
        self.sample(4.5, 101)
        self.sample(5, 105)
        self.sample(5.5, 104)
        report = self.sample(6, 106, consistent=False, retried=True)
        expected = dict(newFrames=2, seconds=3, effectiveHz=0.67, rounds=6, failedRounds=1,
                        duplicateFrames=2, lateFrames=1, retryRounds=2, recoveredRounds=1,
                        latestAcceptedFrame=105, lastNewAt=5)
        self.assertEqual({k: report[k] for k in expected}, expected)
        self.assertEqual(self.sample(9, 105)['effectiveHz'], 0.0)
        self.assertEqual(self.sample(12, 106)['newFrames'], 1)
        self.assertEqual(self.sample(15, 110, usable=False)['effectiveHz'], 0.0)
        self.assertEqual(self.events[-1]['failedRounds'], 1)

    def test_pause_policy_and_unknown_split_and_preserve_watermark(self):
        running = self.sample(3, 25, start=0)
        self.sample(4, 26, start=3, paused=True)
        self.sample(5, 27, start=4, paused=True)
        self.sample(6, 27, start=5)
        pause = self.events[-2]
        self.assertEqual(self.events[-1]['seconds'], 0)
        self.assertNotIn(None, self.events)
        self.assertEqual((pause['mode'], pause['seconds'], pause['effectiveHz']), ('paused', 2, None))
        self.assertEqual(pause['lastNewAt'], 3)
        resume = self.sample(8, 28)
        self.assertNotEqual(resume['segmentId'], running['segmentId'])
        self.assertEqual((resume['effectiveHz'], resume['newFrames'], resume['duplicateFrames']), (0.33, 1, 1))
        policy = self.sample(11, 28, start=8, policy='changed')
        self.assertNotEqual(policy['segmentId'], resume['segmentId'])
        self.assertEqual(policy['newFrames'], 0)
        unknown = self.sample(14, 29, start=11, policy='changed', paused=None)
        self.assertEqual((unknown['mode'], unknown['effectiveHz']), ('unknown', None))

    def test_gap_rebind_and_source_replacement(self):
        old = self.sample(3, 200, start=0)
        self.rate.interrupt(self.events.append)
        self.assertIsNone(self.events[-1])
        # A proven same battle/clock, now observed by a fresh connection.
        same = self.sample(15, 200, start=12)
        self.assertNotEqual(same['segmentId'], old['segmentId'])
        self.assertEqual((same['newFrames'], same['seconds']), (0, 3))
        self.assertIsNone(self.sample(40, 999, start=16))  # watchdog gap inside a stalled read
        fresh = self.sample(43, 3, identity='new battle', start=40)
        self.assertEqual((fresh['newFrames'], fresh['seconds']), (1, 3))
        slept = self.sample(143, 3, start=140, identity='new battle')
        self.assertNotEqual(fresh['segmentId'], slept['segmentId'])
        self.assertEqual((slept['seconds'], slept['newFrames']), (3, 0))

    def test_independent_combat_clock_requires_confirmed_reset(self):
        base = self.sample(3, 100, start=0, mode='combat', clock_frame=101, clock_epoch=1)
        self.sample(4, 90, mode='combat', clock_frame=92, clock_epoch=2)
        recovered = self.sample(6, 101, mode='combat', clock_frame=102, clock_epoch=2)
        self.assertEqual((recovered['newFrames'], recovered['lateFrames']), (1, 1))
        self.assertEqual(base['segmentId'], recovered['segmentId'])
        self.sample(7, 1, mode='combat', clock_frame=2, clock_epoch=3)
        self.sample(8, 2, mode='combat', clock_frame=3, clock_epoch=3)
        new = self.sample(11, 3, mode='combat', clock_frame=4, clock_epoch=3)
        self.assertNotEqual(new['segmentId'], recovered['segmentId'])
        self.assertEqual((new['mode'], new['newFrames'], new['latestAcceptedFrame']), ('combat', 2, 3))

    def test_percentile_and_measured_io_only(self):
        base = dict(_history_epoch=3, _history_identity='battle', policy_generation=0,
                    state=2, frame_consistent=True, paused_snapshot=False, ok=True, character_ok=True)
        for index in range(20):
            end = (index + 1) * 0.15
            total_ms = (index + 1) * 7.5
            report = self.rate.observe({**base, 'fixed_frame': index, 'io_metrics': {
                'io_ms': float(index), 'batches': int(index % 2 == 1)}},
                require_character=True, started=0 if index == 0 else end - total_ms / 1000, finished=end)
        # Per-round nearest rank (19th of 20), including the 150-ms first round.
        self.assertEqual(report['p95LoopMs'], 150.0)
        self.assertEqual((report['ioRounds'], report['meanReadMs']), (10, 10.0))
        self.assertIsNone(self.sample(7, 5, start=4, identity='new')['p95LoopMs'])

    def test_business_validation_and_battle_identity(self):
        def observe(frame, end, **changes):
            snapshot = dict(_history_epoch=2, _history_identity='a', policy_generation=0,
                            fixed_frame=frame, state=2, frame_consistent=True, ok=True,
                            character_ok=True, paused_snapshot=False)
            snapshot.update(changes)
            return self.rate.observe(snapshot, require_character=True, started=end - 3, finished=end)
        self.assertEqual(observe(5, 3, character_ok=False)['failedRounds'], 1)
        self.assertEqual(observe(5, 6, device_frame_attempts=2)['recoveredRounds'], 1)
        self.assertEqual(observe(5, 9, _history_identity=None)['newFrames'], 0)
        self.assertEqual(observe(5, 12, _history_identity='b')['newFrames'], 1)
        self.assertEqual(observe(True, 15, _history_identity='b')['failedRounds'], 1)
        self.assertEqual(observe(6, 18, _history_identity='b', policy_generation=1)['newFrames'], 1)

        waiting = observe(7, 21, state=1, _history_identity='b', policy_generation=1)
        self.assertEqual((waiting['mode'], waiting['effectiveHz']), ('unknown', None))


def test_device_rebind_replay_uses_only_verified_generation(monkeypatch):
    from io import StringIO
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from backend.app.services import garrison_capture

    capture = garrison_capture.GarrisonCapture(Path('unused'))
    reports = []
    capture.record_operations = reports.append
    monkeypatch.setattr(capture, '_delay', lambda *_: False)
    # Each run terminates with a real device error response. The next process
    # presents the same validated game process, scene, round, and combat clock.
    def replay(frames, timings, generation=0, phases=None):
        source = dict(identity=1, sceneId='scene1', stageId='act3autochess_m01',
                      modeId='mode_multi_normal', phase=4, round=1, observedSeatCode=1)
        rows = [dict(source, phase=phase, battleClock={'sourceFrame': frame},
                     battleEnemies={'sourceFrame': frame, 'items': []} if phase == 4 else None)
                for frame, phase in zip(frames, phases or [4] * len(frames))]
        rows.append({'error': 'binding_invalid'})
        process = SimpleNamespace(stdin=StringIO(), stdout=StringIO('\n'.join(map(json.dumps, rows))+'\n'))
        monkeypatch.setattr(garrison_capture, 'perf_counter', iter(timings).__next__)
        capture._poll_process(generation, process, ('boot', 100), True)

    replay([100, 100], [0, 0.1, 2.9, 3, 3.1])
    replay([100, 105], [10, 10.1, 12.9, 13, 13.1])
    replay([105, 110], [], generation=-1)
    start, old, gap1, restart, new, gap2 = reports
    assert (start['seconds'], restart['seconds']) == (0, 0)
    assert gap1 is None and gap2 is None
    assert (old['newFrames'], old['duplicateFrames'], old['seconds']) == (1, 1, 3)
    assert (new['newFrames'], new['duplicateFrames'], new['seconds']) == (1, 1, 3)
    assert old['segmentId'] != new['segmentId']
    assert capture.operations_report() is None

    reports.clear()
    replay([105, 105, 105, 106], [20, 20.1, 21, 21.1, 22, 22.1, 24.9, 25, 25.1], phases=[4,9,4,4])
    paused = [p for p in reports if p and p['mode'] == 'paused']
    assert paused and all(p['effectiveHz'] is None for p in paused)
    assert paused[-1]['failedRounds'] == 0
    resumed = reports[-2]
    assert (resumed['newFrames'], resumed['duplicateFrames'], resumed['seconds']) == (1, 1, 3)


def test_worker_replacement_requires_process_battle_clock_and_entity_witness():
    original = dict(_history_epoch=4, _history_identity='boot/pid/bc/level', _history_witnesses=['agent-A'],
                    state=2, paused_snapshot=False, ok=True, frame_consistent=True,
                    fixed_frame=200, policy_generation=3)
    rate = CaptureRate()
    first = rate.observe(original, require_character=False, started=0, finished=3)
    rate.interrupt()
    saved = rate.checkpoint
    for changes, count in [
        ({}, 0),
        ({'fixed_frame': 201}, 1),
        ({'_history_epoch': 5}, 1),
        ({'_history_identity': 'new process'}, 1),
        ({'_history_witnesses': ['different entity']}, 1),
        ({'_history_witnesses': []}, 1),
        ({'fixed_frame': 5}, 1)
    ]:
        next_worker = CaptureRate()
        next_worker.restore(saved)
        report = next_worker.observe({**original, **changes}, require_character=False, started=10, finished=13)
        assert report['segmentId'] != first['segmentId']
        assert (report['newFrames'], report['seconds']) == (count, 3)
        assert report['lastNewAt'] == (13 if count else 3)


def test_outer_poll_replay_counts_retry_and_qt_invalidation_once(monkeypatch):
    from types import SimpleNamespace
    from backend.app.runtime import enemy_poll

    worker = enemy_poll.EnemyPollWorker(SimpleNamespace(bc_addr=0), interval=0)
    attempts = iter([
        (100, True, 3), (100, True, .5), (101, False, .25), (101, True, .25),
        (101, True, .5), (105, True, .5), (104, True, .5),
        *[(106, False, .125)] * 4,
    ])
    now = [0.]
    published, reports = [], []
    def collect():
        frame, valid, elapsed = next(attempts)
        now[0] += elapsed
        return dict(fixed_frame=frame, paused_snapshot=False, state=2, ok=True,
                    frame_consistent=valid, _history_epoch=0, _history_identity='same battle')

    worker.record_operations = reports.append
    monkeypatch.setattr(enemy_poll, 'time', SimpleNamespace(perf_counter=lambda: now[0]))
    monkeypatch.setattr(worker, '_collect_complete_snapshot', collect)
    monkeypatch.setattr(worker, 'isInterruptionRequested', lambda: len(published) == 7)
    monkeypatch.setattr(worker, '_publish_snapshot', published.append)
    worker.run()

    final = published[-1]
    assert final['pathing_invalidated'] and final['frame_retries'] == 3
    # The sink observes the completed window even when the UI has been coalescing.
    assert final['capture_metrics'] is reports[-2]
    r = final['capture_metrics']
    assert (r['newFrames'], r['rounds'], r['seconds'], r['effectiveHz']) == (2, 6, 3, .67)
    assert (r['retryRounds'], r['recoveredRounds'], r['failedRounds']) == (2, 1, 1)
    assert reports[-1] is None
