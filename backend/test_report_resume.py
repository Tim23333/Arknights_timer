"""战报中途落盘与重启续接：重启不该把本局已采集回合清空。"""
import json
import unittest
from threading import Event, RLock, Thread
from backend.app.services.garrison_archive_writer import ArchiveWriter
from pathlib import Path

from backend.app.services.garrison_report import BattleReportHistory
from backend.app.services.garrison_report_store import GarrisonReportStore


def report(session='s1', stage='act3autochess_m01', seed=7, rounds=None):
    return {
        'captureSessionId': session,
        'players': {'1': '甲'},
        'hp': {'1': 22},
        'eliminated': {},
        'settlement': None,
        'capture': {'match': session, 'round': 5, 'stageId': stage, 'stageSeed': seed},
        'rounds': rounds if rounds is not None else {'5': {'phase': 'settle'}},
        'archive': {'schema': 1, 'finished': False},
    }


class StoreResumeTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = GarrisonReportStore(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_find_resumable_matches_stage_and_seed(self):
        self.store.save(report('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', seed=7), finished=False)
        self.store.save(report('bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', seed=9), finished=False)
        found = self.store.find_resumable('act3autochess_m01', 7)
        self.assertIsNotNone(found)
        self.assertEqual(found['capture']['stageSeed'], 7)

    def test_other_stage_is_not_resumed(self):
        self.store.save(report('cccccccccccccccccccccccccccccccc'), finished=False)
        self.assertIsNone(self.store.find_resumable('act3autochess_m02', 7))

    def test_malformed_continuations_do_not_hide_readable_reports(self):
        sessions = ['a' * 32, 'b' * 32]
        for session, links in zip(sessions, (None, [None, {}, 'invalid', sessions[1]])):
            value = report(session)
            value['capture'].update(source='host_protocol', continuedSessions=links)
            self.store.save(value, finished=False)
            actual = self.store.read(session)
            self.assertEqual(actual['capture']['continuedSessions'], [])
            self.assertEqual(actual['rounds'], value['rounds'])
        self.assertEqual({row['id'] for row in self.store.recent()}, set(sessions))

    def test_guest_resume_ignores_newer_host_checkpoints_and_settlements(self):
        import os
        guest = report('a' * 32)
        guest['capture'].update(source='timeline_memory', self=1)
        host = report('b' * 32)
        host['capture'].update(source='host_protocol', target='pc', self=1)
        self.store.save(guest, finished=False)
        with self.store.archive.transaction(write=True) as db:
            db.execute('UPDATE reports SET saved_ns=? WHERE session=?', (1000 * 10**9, guest['captureSessionId']))
        for finished in (False, True):
            with self.subTest(finished=finished):
                self.store.save(host, finished=finished)
                for seat in (None, 1):
                    found = self.store.find_resumable(guest['capture']['stageId'], 7, seat=seat)
                    self.assertEqual(found and found['captureSessionId'], guest['captureSessionId'])

    def test_late_host_segment_cannot_reopen_or_replace_its_joined_report(self):
        import os
        earlier, middle, current = 'a' * 32, 'c' * 32, 'b' * 32
        identity = ('coop', 'act3autochess_m01', 7, 1)
        for finished in (False, True):
            with self.subTest(finished=finished):
                joined, checkpoint, old = report(current), report(middle), report(earlier)
                for entry in (joined, checkpoint, old):
                    entry['capture'].update(source='host_protocol', target='pc', modeId='coop', self=1)
                checkpoint['capture'].update(round=7, continuedSessions=[earlier])
                joined['capture'].update(round=10, continuedSessions=[middle])
                self.store.save(joined, finished=finished)
                self.store.save(checkpoint, finished=False)
                self.store.save(old, finished=False)
                for session, modified in ((middle, 999), (current, 1000), (earlier, 1001)):
                    with self.store.archive.transaction(write=True) as db:
                        db.execute('UPDATE reports SET saved_ns=? WHERE session=?', (modified * 10**9, session))
                restored = self.store.host_history(identity, {1: '甲'}, 10)
                self.assertEqual(restored and restored['captureSessionId'], None if finished else current)
                self.assertIsNone(self.store.host_history(identity, {1: '甲'}, 5))

    def test_unknown_host_checkpoint_round_cannot_restore_or_crash_the_route(self):
        entry = report('c' * 32)
        entry['capture'].update(source='host_protocol', target='pc', modeId='coop', self=1, round=None)
        self.store.save(entry, finished=False)
        self.assertIsNone(self.store.host_history(('coop', entry['capture']['stageId'], 7, 1), {1: '甲'}, 5))

    def test_resume_loads_one_revision_when_a_checkpoint_is_finalized_during_lookup(self):
        from unittest.mock import patch
        for source in ('timeline_memory', 'host_protocol'):
            with self.subTest(source=source):
                entry = report(('a' if source == 'timeline_memory' else 'b') * 32)
                cap = entry['capture']
                cap.update(source=source, self=1, modeId='coop')
                if source == 'host_protocol':
                    cap['target'] = 'pc'
                self.store.save(entry, finished=False)
                header, attempted = Event(), Event()
                read = self.store.read

                def finalize():
                    if not header.wait(3):
                        return
                    if self.store._disk_lock.acquire(blocking=False):
                        try:
                            self.store.save(entry, finished=True)
                        finally:
                            self.store._disk_lock.release()
                            attempted.set()
                    else:
                        attempted.set()
                        self.store.save(entry, finished=True)

                def read_and_signal(session, **kwargs):
                    value = read(session, **kwargs)
                    if session == entry['captureSessionId'] and kwargs.get('include_shop') is False and not header.is_set():
                        header.set()
                        self.assertTrue(attempted.wait(3))
                    return value

                worker = Thread(target=finalize)
                worker.start()
                try:
                    with patch.object(self.store, 'read', read_and_signal):
                        if source == 'host_protocol':
                            found = self.store.host_history(('coop', cap['stageId'], 7, 1), {1: '甲'}, 5)
                        else:
                            found = self.store.find_resumable(cap['stageId'], 7, seat=1)
                    self.assertFalse(found['archive']['finished'])
                finally:
                    header.set()
                    worker.join(3)
                self.assertTrue(read(entry['captureSessionId'])['archive']['finished'])

    def test_coop_seats_keep_separate_reports_but_count_as_one_match(self):
        from unittest.mock import patch
        stage = 'act3autochess_m01'
        with patch('backend.app.services.garrison_report_store._MAX_MATCHES', 1):
            for char, seat in [('a', 1), ('b', 2), ('c', 1)]:
                entry = report(char * 32)
                entry['capture']['self'] = seat
                self.store.save(entry, finished=False)
            self.assertEqual({row['session'] for row in self.store.archive.catalog()}, {'b' * 32, 'c' * 32})
            for seat, char in [(1, 'c'), (2, 'b')]:
                self.assertEqual(self.store.find_resumable(stage, 7, seat=seat)['captureSessionId'], char * 32)
            self.assertIsNone(self.store.find_resumable(stage, 7, seat=3))
            self.store.save(report('d' * 32, seed=8), finished=False)
            self.assertEqual([row['session'] for row in self.store.archive.catalog()], ['d' * 32])

    def test_corrupt_archive_is_distinct_from_a_missing_report(self):
        from backend.app.errors import StorageError
        session = '4' * 32
        path = self.root / f'{session}.json'
        self.assertIsNone(self.store.read(session, strict=True))
        path.write_text('broken json', encoding='utf-8')
        with self.assertRaises(StorageError) as caught:
            self.store.read(session, strict=True)
        self.assertEqual(caught.exception.code, 'STORAGE.READ_FAILED')
        self.assertIsInstance(caught.exception.__cause__, ValueError)
        with self.assertLogs('backend.app.services.garrison_report_store') as logs:
            self.assertIsNone(self.store.read(session))
        self.assertEqual(logs.records[0].code, 'STORAGE.READ_FAILED')
        self.assertIsNotNone(logs.records[0].exc_info)

    def test_archive_worker_records_write_failure_once(self):
        from unittest.mock import patch
        writer = ArchiveWriter(self.store)
        with patch.object(self.store.archive, '_before_commit', side_effect=OSError('full')):
            with self.assertLogs('backend.app.services') as logs:
                writer.submit(report('8' * 32), False, 1)
                writer.flush()
        self.assertEqual([record.code for record in logs.records], ['STORAGE.WRITE_FAILED'])
        self.assertIsNotNone(logs.records[0].exc_info)

    def test_missing_seed_does_not_resume_by_stage(self):
        self.store.save(report('dddddddddddddddddddddddddddddddd', seed=None), finished=False)
        self.assertIsNone(self.store.find_resumable('act3autochess_m01', 7))


class CaptureResumeTests(unittest.TestCase):
    def test_unknown_seat_then_disk_lookup_restores_own_history_behind_other_seats_final(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from backend.app.services.garrison_capture import GarrisonCapture
        with TemporaryDirectory() as root:
            store = GarrisonReportStore(Path(root))
            own = report('a' * 32)
            own['capture']['self'] = 2
            row = {'id': 'mine', 'round': 4, 'seat': 2, 'type': '准备就绪', 'category': '准备'}
            own['records'] = [row]
            store.save(own, finished=False)
            other = report('b' * 32)
            other['capture']['self'] = 1
            other['archive']['finished'] = True
            capture = GarrisonCapture(Path('unused'), report_store=store)
            capture._session = 'live'
            capture._archive_writer = Mock()
            capture._archive_writer.latest_match.side_effect = lambda *args, seat=None: other if seat is None else None
            capture._prepare_report_resume(0, 'live', 'act3autochess_m01', 7)
            self.assertEqual(capture._operations.records, ())
            capture._prepare_report_resume(0, 'live', 'act3autochess_m01', 7, 2)
            self.assertEqual(capture._operations.records, (row,))

    def test_cold_lookup_releases_lock_and_stale_generation_is_rejected(self):
        from backend.app.services.garrison_capture import GarrisonCapture
        from unittest.mock import Mock
        capture = GarrisonCapture.__new__(GarrisonCapture)
        capture._lock, capture._closed = RLock(), False
        capture._generation, capture._session = 1, 'first'
        capture._report_resume_key = None
        capture.report_store, capture._report, capture._archive_writer = Mock(), Mock(), Mock()
        capture._archive_writer.latest_match.return_value = None
        reading, release = Event(), Event()

        def load(stage, seed):
            reading.set()
            release.wait(3)
            return report(seed=seed)

        capture.report_store.find_resumable.side_effect = load
        worker = Thread(target=capture._prepare_report_resume, args=(1, 'first', 'test', 7))
        worker.start()
        try:
            self.assertTrue(reading.wait(2))
            self.assertTrue(capture._lock.acquire(timeout=1))
            try:
                capture._generation, capture._session = 2, 'second'
            finally:
                capture._lock.release()
        finally:
            release.set()
            worker.join()
        capture._report.set_resume.assert_not_called()


class ArchiveWriterTests(unittest.TestCase):
    def test_slow_fallback_save_leaves_capture_snapshot_accessible(self):
        from unittest.mock import Mock, patch
        from backend.app.services.garrison_capture import GarrisonCapture
        entered, release = Event(), Event()
        store = Mock()
        store.with_shop_history.side_effect = lambda value: value
        store.save.side_effect = lambda *args, **kwargs: (entered.set(), release.wait(3))
        capture = GarrisonCapture(Path('unused'), report_store=store)
        capture._target = ('old', 'serial')
        capture._snapshot = {'status': 'old', 'captureSessionId': 'old-session', 'betaReport': report()}
        def configure():
            with patch('backend.app.services.garrison_archive_writer.Thread.start', side_effect=RuntimeError('no thread')):
                capture.configure(None)
        runner = Thread(target=configure)
        runner.start()
        try:
            self.assertTrue(entered.wait(2))
            acquired = capture._lock.acquire(timeout=.5)
            if acquired:
                capture._lock.release()
            self.assertTrue(acquired)
            self.assertEqual(capture.snapshot()['status'], 'disabled')
        finally:
            release.set()
            runner.join(3)

    def test_fallback_drain_keeps_active_final_and_latest_per_seat(self):
        from unittest.mock import Mock, patch
        store = Mock()
        store.with_shop_history.side_effect = lambda value: value
        entered, release = Event(), Event()
        writes = []
        def save(value, *, finished, revision):
            writes.append((value['captureSessionId'], finished, revision))
            if revision == 4:
                entered.set()
                release.wait(3)
        store.save.side_effect = save
        writer = ArchiveWriter(store)
        def submit(char, seat, finished, revision):
            value = report(char * 32)
            value['capture']['self'] = seat
            writer.submit(value, finished, revision)
        def fallback():
            with patch('backend.app.services.garrison_archive_writer.Thread.start', side_effect=RuntimeError('no thread')):
                submit('a', 1, True, 4)
        caller = Thread(target=fallback)
        caller.start()
        try:
            self.assertTrue(entered.wait(2))
            submit('a', 1, False, 5)
            submit('b', 2, False, 6)
            self.assertTrue(writer.latest_match('act3autochess_m01', 7, seat=1)['archive']['finished'])
            self.assertEqual(writer.latest_match('act3autochess_m01', 7, seat=2)['captureSessionId'], 'b' * 32)
        finally:
            release.set()
            caller.join(3)
            writer.flush()
        self.assertEqual(writes, [('a' * 32, True, 4), ('b' * 32, False, 6)])

    def test_thread_start_failure_saves_final_and_leaves_writer_reusable(self):
        from unittest.mock import Mock, patch
        store = Mock()
        store.with_shop_history.side_effect = lambda value: value
        writer = ArchiveWriter(store)
        with patch.object(Thread, 'start', side_effect=RuntimeError('thread unavailable')), \
             self.assertLogs('backend.app.services.garrison_archive_writer', 'WARNING') as log:
            writer.submit(report(), True, 2)
        writer.flush()
        self.assertEqual(log.records[0].code, 'STORAGE.ARCHIVE_SYNC_FALLBACK')
        self.assertEqual(store.save.call_args.kwargs, {'finished': True, 'revision': 2})
        writer.submit(report('a' * 32), False, 1)
        writer.flush()
        self.assertEqual(store.save.call_count, 2)

    def test_slow_io_isolated_and_latest_revision_survives_shutdown(self):
        started, release = Event(), Event()
        received = []

        class Store:
            @staticmethod
            def with_shop_history(value):
                return value

            @staticmethod
            def save(value, *, finished, revision):
                if revision == 1:
                    started.set()
                    release.wait(5)
                received.append((value['capture']['round'], finished, revision))

        writer = ArchiveWriter(Store())
        value = report()
        try:
            writer.submit(value, False, 1)
            self.assertTrue(started.wait(2))
            value['capture']['round'] = 6
            writer.submit(value, False, 2)
            value['capture']['round'] = 7
            writer.submit(value, True, 3)
            writer.submit(value, False, 2)
            latest = writer.latest_match('act3autochess_m01', 7)
            self.assertTrue(latest['archive']['finished'])
            self.assertIsNone(writer.latest_match('act3autochess_m01', 9))
        finally:
            release.set()
            writer.flush()
        self.assertEqual(received, [(5, False, 1), (7, True, 3)])


class HistoryResumeTests(unittest.TestCase):
    def test_partial_reconnect_does_not_replace_a_confirmed_assist_settlement(self):
        history = BattleReportHistory()
        totals = {'1': 6, '2': 0, '3': 0, '4': 0}
        pair = {'owner': 2, 'killer': 1, 'count': 6}
        history.set_resume(report(rounds={'8': {
            'phase': 'settle', 'leaks': {'1': 0, '2': 6, '3': 0, '4': 0},
            'assists': totals, 'assists_status': 'reported', 'assists_others': totals,
            'assists_others_status': 'reported', 'assist_pairs': [pair]}}))
        value = {'round': 8, 'phase': 5, 'stageId': 'act3autochess_m01', 'selfSeat': 3}
        item = {'owner': 2, 'killer': 1, 'instance': 8, 'token': False}
        def observe(items):
            return history.observe('new', dict(value), seed=7, protocol={'session': 'new',
                'rounds': {8: {'protocol_phase': 'assist', 'protocol_assists': items}}})['rounds'][8]
        row = observe([item])
        self.assertEqual(row['assists_status'], 'reported')
        self.assertEqual(row['assist_pairs'], [pair])
        self.assertEqual(row['assists_others'], {int(seat): n for seat, n in totals.items()})
        # An incompatible assignment cannot inherit the certainty of the saved settlement.
        row = observe([{**item, 'killer': 4}])
        self.assertEqual(row['assists_status'], 'observed')
        # Two different killers for the identical ordinary enemy invalidate its attribution.
        self.assertEqual(row['assist_pairs'], [])

    def test_confirmed_assists_also_survive_a_late_archive_lookup(self):
        history = BattleReportHistory()
        value = {'round': 8, 'phase': 5, 'stageId': 'act3autochess_m01', 'selfSeat': 3}
        protocol = {'session': 'new', 'rounds': {8: {'protocol_phase': 'assist',
                    'protocol_assists': [dict(owner=2, killer=1, token=False, instance=8)]}}}
        first = history.observe('new', dict(value), protocol=protocol)
        self.assertEqual(first['rounds'][8]['assists_status'], 'observed')
        pair = {'killer': 1, 'owner': 2, 'count': 6}
        history.set_resume(report(rounds={'8': {'assists_status': 'reported', 'assists': {'1': 6},
                                  'assists_others_status': 'reported', 'assists_others': {'1': 6},
                                  'assist_pairs': [pair], 'leaks': {'2': 6}}}))
        row = history.observe('new', dict(value), protocol=protocol, seed=7)['rounds'][8]
        self.assertEqual(row['assists_status'], 'reported')
        self.assertEqual(row['assists'], {1: 6})
        self.assertEqual(row['assist_pairs'], [pair])

    def test_compatible_partial_replay_preserves_observations_without_promoting_them(self):
        pairs = [{'killer': 2, 'owner': 1, 'count': 5}, {'killer': 3, 'owner': 1, 'count': 1}]
        history = BattleReportHistory()
        history.set_resume(report(rounds={'3': {
            'assists': {'2': 5, '3': 1}, 'assists_status': 'observed', 'assists_others': {'2': 5, '3': 1},
            'assists_others_status': 'observed', 'assist_pairs': pairs, 'leaks': {'1': 7, '4': 1}}}))
        value = {'round': 3, 'phase': 5, 'stageId': 'act3autochess_m01', 'selfSeat': 1}
        item = {'owner': 1, 'killer': 2, 'instance': 10, 'token': False}
        row = history.observe('new', value, seed=7, protocol={'session': 'new',
            'rounds': {3: {'protocol_phase': 'assist', 'protocol_assists': [item]}}})['rounds'][3]
        self.assertEqual(row['assists_status'], 'observed')
        self.assertEqual(row['assists_others'], {2: 5, 3: 1})
        self.assertEqual(row['assist_pairs'], pairs)

    def test_resume_copies_rounds_into_a_fresh_session(self):
        history = BattleReportHistory()
        stored = report(rounds={'3': {'phase': 'battle'}, '4': {'phase': 'battle'}})
        history.set_resume(stored)
        history._resume_into({'stageId': 'act3autochess_m01', 'stageSeed': 7})
        self.assertEqual(sorted(history._rounds), [3, 4], '续接后回合键必须是 int，与运行期一致')
        self.assertEqual(history._players, {1: '甲'})
        self.assertEqual(history._hp, {1: 22})

    def test_resume_is_dropped_for_a_different_match(self):
        history = BattleReportHistory()
        history.set_resume(report())
        history._resume_into({'stageId': 'act3autochess_m01', 'stageSeed': 99})
        self.assertEqual(history._rounds, {})

    def test_seed_arriving_late_merges_older_rounds_preserving_live_round(self):
        history = BattleReportHistory()
        history._rounds = {4: {'phase': 'settle', 'marker': 'live'}}
        history._hp = {1: 15}
        history.set_resume(report(rounds={'3': {'phase': 'self'}, '4': {'phase': 'prep'}}))
        history._resume_into({'stageId': 'act3autochess_m01', 'stageSeed': 7})
        self.assertEqual(history._rounds[3]['phase'], 'self')
        self.assertEqual(history._rounds[4]['marker'], 'live')
        self.assertEqual(history._hp[1], 15)

    def test_live_and_saved_rounds_merge_with_canonical_seat_ids(self):
        history = BattleReportHistory()
        history._rounds = {4: {'phase': 'settle', 'leaks': {1: 2}}}
        stored = report(rounds={'4': {'phase': 'self', 'boss_hp': 50, 'leaks': {'1': 0, '2': 0}}})
        history.set_resume(stored)
        history._resume_into({'stageId': 'act3autochess_m01', 'stageSeed': 7})
        row = history._rounds[4]
        self.assertEqual(row, {'phase': 'settle', 'boss_hp': 50, 'leaks': {1: 2, 2: 0}})
        history._escapes[4] = {(1, i): {'enemyId': 'x'} for i in (10, 11)}
        history._record_waves(4, row, None)
        self.assertEqual(row['wave_power']['confirmed_players'], [1, 2])

    def test_resume_is_consumed_once(self):
        history = BattleReportHistory()
        history.set_resume(report())
        history._resume_into({'stageId': 'act3autochess_m01', 'stageSeed': 7})
        history._rounds.clear()
        history._resume_into({'stageId': 'act3autochess_m01', 'stageSeed': 7})
        self.assertEqual(history._rounds, {})

    def test_refresh_after_restart_preserves_verified_counts_and_breakdown(self):
        history = BattleReportHistory()
        wave = {'player': 2, 'action': 3, 'leaked': 1, 'enemies': [{'id': 'x', 'leaked': 1}]}
        stored = report(rounds={'4': {'phase': 'assist', 'leaks': {'2': 1},
                                      'assists': {'1': 1}, 'assists_status': 'reported',
                                      'wave_power': {'rows': [wave], 'confirmed_players': [2]}}})
        history.set_resume(stored)
        result = history.observe('new', {'round': 4, 'phase': 5, 'stageId': 'act3autochess_m01',
                                         'reportEvidence': {'escapes': []},
                                         'enemyPlan': {'byRound': {4: [{'actionIndex': 1, 'enemyId': 'y', 'count': 2}]}}},
                                 seed=7)
        row = result['rounds'][4]
        self.assertEqual(row['leaks'], {2: 1})
        self.assertEqual(row['assists'], {1: 1})
        self.assertEqual(row['wave_power']['rows'][-1], wave)
        self.assertEqual(row['wave_power']['confirmed_players'], [2])


class SeatEvidenceTests(unittest.TestCase):
    def observe(self, history, number, players, *, phase=3, protocol=None, evidence=None):
        return history.observe('s', {'round': number, 'phase': phase, 'players': players,
                               'selfSeat': 4, 'reportEvidence': evidence or {},
                               'stageId': 'act3autochess_m01'}, seed=7, protocol=protocol)

    def settle(self, seats, costs, players=None):
        history = BattleReportHistory()
        self.observe(history, 9, players or [])
        self.observe(history, 10, [], phase=4, evidence={
            'selfBattle': {'seat': 4, 'finished': True, 'escapedIds': []}})
        protocol = {'session': 's', 'rounds': {10: {'protocol_phase': 'settle',
                    'protocol_help_skipped': True, 'protocol_skip_active_seats': seats,
                    'protocol_hp_costs': costs}}}
        result = self.observe(history, 11, [], protocol=protocol)
        return history, result['rounds'][10], protocol

    def test_partial_roster_only_confirms_individually_covered_seats(self):
        for seats in ((2, 4), (2, 3, 4), (1, 2, 3, 4)):
            with self.subTest(seats=seats):
                _, row, _ = self.settle(seats, {2: 0, 3: 0, 4: 0})
                expected = {seat: 0 for seat in seats if seat != 1}
                self.assertEqual(row['leaks'], expected)
        _, row, _ = self.settle((), {1: 0, 2: 0, 3: 0, 4: 0})
        self.assertEqual(row['leaks'], {4: 0})

    def test_offline_quit_dead_and_nonzero_cost_are_not_inferred(self):
        players = [{'seat': 1, 'connectionCode': 3}, {'seat': 2, 'connectionCode': 2},
                   {'seat': 3, 'gameFinished': True, 'hp': 0}]
        _, row, _ = self.settle((1, 2, 3, 4), dict.fromkeys(range(1, 5), 0), players)
        self.assertEqual(row['leaks'], {4: 0})
        _, row, _ = self.settle((2, 3, 4), {2: 1, 3: 0, 4: 0})
        self.assertNotIn(2, row['leaks'])

    def test_late_escape_revokes_inference_even_after_resume(self):
        history, row, protocol = self.settle((2, 3, 4), {2: 0, 3: 0, 4: 0})
        original = self.observe(history, 11, [], protocol=protocol)
        resumed = BattleReportHistory()
        resumed.set_resume(json.loads(json.dumps(original)))
        conflicting = {'session': 's', 'rounds': {10: {**protocol['rounds'][10],
                       'protocol_assists': [{'owner': 2, 'instance': 7, 'token': False, 'killer': 3}]}}}
        for collector in (history, resumed):
            result = self.observe(collector, 11, [], protocol=conflicting)['rounds'][10]
            self.assertEqual(result['leaks'], {4: 0})
            self.assertEqual(result['leak_minimums'][2], 1)
            self.assertNotIn('inferred_no_leak', result)

    def test_quitting_with_zero_hp_is_distinct_from_a_confirmed_death(self):
        history = BattleReportHistory()
        self.observe(history, 10, [{'seat': 1, 'hp': 0, 'gameFinished': True, 'connectionCode': 3},
                                   {'seat': 2, 'hp': 0, 'gameFinished': True, 'connectionCode': 1}])
        result = self.observe(history, 11, [{'seat': 1, 'hp': 0, 'gameFinished': True}])
        self.assertEqual(result['eliminated'], {2: 10})
        self.assertEqual(result['rounds'][10]['seat_connections'][1], 3)

    def test_round_scoped_connection_snapshots_survive_missing_samples_and_resume(self):
        history = BattleReportHistory()
        for n, code in [(9, 1), (10, 2), (11, 1), (12, 3)]:
            result = self.observe(history, n, [{'seat': 1, 'connectionCode': code}])
        self.observe(history, 12, [])
        resumed = BattleReportHistory()
        resumed.set_resume(json.loads(json.dumps(result)))
        rows = self.observe(resumed, 13, [])['rounds']
        self.assertEqual([rows[n]['seat_connections'][1] for n in range(9, 13)], [1, 2, 1, 3])
        self.assertNotIn('seat_connections', rows[13])


class PruneTests(unittest.TestCase):
    """归档只保留最近 20 局，同一局的多份重启快照算一局。"""

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = GarrisonReportStore(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def files(self):
        return sorted(row['session'] for row in self.store.archive.catalog())

    def test_caps_at_twenty_matches_and_drops_oldest(self):
        for index in range(25):
            session = f'{index:032x}'
            self.store.save(report(session, seed=1000 + index), finished=False)
        kept = self.files()
        self.assertEqual(len(kept), 20)
        for index in range(5):
            self.assertNotIn(f'{index:032x}', kept, 'oldest matches must be removed first')
        self.assertIn(f'{24:032x}', kept)

    def test_restart_snapshots_of_one_match_count_as_one(self):
        first = 'a' * 32
        second = 'b' * 32
        self.store.save(report(first, seed=7), finished=False)
        self.store.save(report(second, seed=7), finished=False)
        self.assertEqual(self.files(), [second], 'older snapshot of the same match should go')

    def test_independent_host_reports_with_same_seed_keep_their_rounds_and_age_out(self):
        from unittest.mock import patch
        with patch('backend.app.services.garrison_report_store._MAX_MATCHES', 2):
            for char, number in [('a', 14), ('b', 15)]:
                entry = report(char * 32, rounds={str(number): {'phase': 'settle'}})
                entry['capture'].update(source='host_protocol', self=2)
                self.store.save(entry, finished=number == 15)
            self.assertEqual(self.files(), ['a' * 32, 'b' * 32])
            self.assertIn('14', self.store.read('a' * 32)['rounds'])
            self.assertIn('15', self.store.read('b' * 32)['rounds'])
            self.store.save(report('c' * 32, seed=8), finished=False)
            self.assertEqual(self.files(), ['b' * 32, 'c' * 32])

    def test_host_and_memory_archives_do_not_prune_one_another(self):
        for char, source in [('a', 'host_protocol'), ('b', 'timeline_memory'), ('c', 'host_protocol')]:
            entry = report(char * 32)
            entry['capture'].update(source=source, self=1)
            self.store.save(entry, finished=False)
        self.assertEqual(self.files(), [char * 32 for char in 'abc'])

    def test_legacy_reports_without_seed_age_out_by_session(self):
        for index in range(21):
            session = f'{index + 100:032x}'
            self.store.save(report(session, stage=None, seed=None), finished=False)
        kept = self.files()
        self.assertEqual(len(kept), 20)
        self.assertNotIn(f'{100:032x}', kept)

    def test_prune_never_deletes_the_newest_snapshot(self):
        session = 'c' * 32
        self.store.save(report(session, seed=7), finished=False)
        self.store.prune()
        self.assertEqual(self.files(), [session])

    def test_prune_uses_retention_index_without_loading_shop_payloads(self):
        from unittest.mock import patch
        first, second = 'a' * 32, 'b' * 32
        self.store.save(report(first, seed=1), finished=False)
        self.store.save(report(second, seed=2), finished=False)
        with (patch.object(self.store, 'read', side_effect=AssertionError('full report read')),
              patch.object(self.store.archive, 'iter_rows', side_effect=AssertionError('shop history read'))):
            self.store.prune()
        self.assertEqual(self.files(), [first, second])


if __name__ == '__main__':
    unittest.main()
