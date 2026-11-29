import unittest

from backend.app.services.operations_history import OperationsHistory


class OperationsHistoryReplay(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        self.history = OperationsHistory(lambda: self.now)

    def point(self, at, segment, rate):
        self.now = at
        return dict(measuredAt=at, segmentId=segment, mode='running', seconds=3, effectiveHz=rate)

    def test_reconnect_and_revoked_worker(self):
        write = self.history.bind('general')
        point = self.point(3, 'first', 0)
        write(point)
        write(point)
        self.assertEqual(self.history.revision, 1)
        self.now = 4
        self.history.end('general')
        resumed = self.history.bind('general')
        resumed(self.point(8, 'second', 1))
        write(self.point(9, 'first', 5))
        rows = self.history.snapshot()['series']['general']
        self.assertEqual([row['mode'] for row in rows], ['running', 'gap', 'running'])
        self.assertEqual([row.get('effectiveHz') for row in rows], [0, None, 1])
        rows.clear()
        self.assertEqual(len(self.history.snapshot()['series']['general']), 3)

    def test_same_delivery_batch_and_expired_history(self):
        write = self.history.bind('device')
        write(self.point(3, 'old', 2))
        self.now = 17.01
        write(None)
        write(dict(measuredAt=17., seconds=3, mode='combat', segmentId='new', effectiveHz=0))
        self.assertEqual([p['measuredAt'] for p in self.history.snapshot()['series']['device']], [3,14,17])
        self.now += self.history.RETENTION
        self.assertFalse(any(self.history.snapshot()['series'].values()))

    def test_log_samples_measured_windows_by_source_even_after_history_expires(self):
        records = []
        history = OperationsHistory(lambda: self.now, diagnostic=lambda *a, **ctx: records.append(ctx))
        write = history.bind('device')
        write(dict(self.point(2, 'a', None), seconds=0, mode='combat'))
        for at, count in [(5, 0), (8, 6), (11, 0), (38, 3)]:
            write(dict(self.point(at, 'a', count / 3), mode='combat', newFrames=count))
        protocol = history.bind('protocol')
        protocol(dict(measuredAt=38, mode='listening', segmentId='b', seconds=3, messages=6, messageHz=2))
        self.now = 400
        self.assertFalse(any(history.snapshot()['series'].values()))
        self.assertEqual([(r['source'], r['count'], r['rate']) for r in records],
                         [('device', 0, 0), ('device', 6, 2), ('device', 3, 1), ('protocol', 6, 2)])
        self.assertEqual(records[-1]['seconds'], 3)

    def test_large_unobserved_interval_and_bounded_memory(self):
        write = self.history.bind('general')
        write(self.point(3, 'one', 1))
        write(self.point(35, 'two', 0))
        self.assertEqual(self.history.snapshot()['series']['general'][1]['reason'], 'observation_gap')
        for i in range(1500):
            write(self.point(36 + i / 10, str(i), 1))
        rows = self.history.snapshot()['series']['general']
        self.assertEqual(len(rows), self.history.MAX_POINTS)
        self.assertEqual(rows[-1]['segmentId'], '1499')
