"""Bounded, process-local history of observations made by capture workers."""
from collections import deque
import logging
from math import isfinite
from threading import Lock
from time import perf_counter
from uuid import uuid4


class OperationsHistory:
    SOURCES = ('general', 'device', 'protocol')
    RETENTION = 300
    MAX_POINTS = 512
    LOG_INTERVAL = 30

    def __init__(self, clock=perf_counter, diagnostic=None):
        self._clock = clock
        self._session = uuid4().hex
        self._lock = Lock()
        self._series = {key: deque(maxlen=self.MAX_POINTS) for key in self.SOURCES}
        self._owners = dict.fromkeys(self.SOURCES)
        self._revision = 0
        self._diagnostic = diagnostic
        self._last_logged = {}

    def _log_sample_due(self, source, report):
        if self._diagnostic is None or report.get('seconds', 0) <= 0:
            return False
        count = report.get('messages' if source == 'protocol' else 'newFrames')
        rate = report.get('messageHz' if source == 'protocol' else 'effectiveHz')
        if count is None or rate is None:
            return False
        # Keep evidence of both silence and output without logging every tick.
        key = (source, count == 0)
        at = report['measuredAt']
        if at - self._last_logged.get(key, float('-inf')) < self.LOG_INTERVAL:
            return False
        self._last_logged[key] = at
        return True

    @property
    def session_id(self):
        return self._session

    @property
    def revision(self):
        with self._lock:
            return self._revision

    def _gap(self, points, now, reason):
        if points and points[-1]['mode'] != 'gap':
            points.append(dict(mode='gap', measuredAt=now, segmentId=points[-1]['segmentId'], reason=reason))
            self._revision += 1

    def end(self, source):
        with self._lock:
            self._owners[source] = None
            self._gap(self._series[source], self._clock(), 'source_unavailable')

    def bind(self, source):
        """Revoke any previous worker and return a sink for sealed windows."""
        token = object()
        with self._lock:
            points = self._series[source]
            self._gap(points, self._clock(), 'source_unavailable')
            self._owners[source] = token

        def record(report):
            with self._lock:
                if self._owners[source] is not token:
                    return
                now = self._clock()
                if report is None:
                    self._gap(points, now, 'source_unavailable')
                    return
                at = report['measuredAt']
                if not isfinite(at) or at > now or at < now - self.RETENTION:
                    return
                while points and points[0]['measuredAt'] < now - self.RETENTION:
                    points.popleft()
                if points:
                    last = points[-1]
                    if last['mode'] == 'gap' and at < last['measuredAt']:
                        # A worker can close an old segment and seal the new
                        # window in one callback batch. Source time precedes
                        # delivery time even though the reports are in order.
                        previous_at = points[-2]['measuredAt'] if len(points) > 1 else now - self.RETENTION
                        if at < previous_at:
                            return
                        start = at - max(0, report.get('seconds', 0))
                        last['measuredAt'] = max(previous_at, start)
                    if at < last['measuredAt'] or last == report:
                        return
                    if at - last['measuredAt'] > 6:
                        self._gap(points, last['measuredAt'] + 3, 'observation_gap')
                points.append(report.copy())
                self._revision += 1
                log_sample = self._log_sample_due(source, report)
            # The sink can notify subscribers. Never call it under the history lock.
            if log_sample:
                protocol = source == 'protocol'
                try:
                    self._diagnostic('info', 'operations.window', '采集速率窗口已记录', limit=False,
                                     source=source, mode=report['mode'], segment=report['segmentId'],
                                     measuredAt=at, seconds=report['seconds'],
                                     count=report['messages' if protocol else 'newFrames'],
                                     rate=report['messageHz' if protocol else 'effectiveHz'],
                                     unit='条/秒' if protocol else '帧/秒')
                except Exception:
                    logging.getLogger(__name__).exception('运维窗口日志写入失败',
                        extra={'evt': 'operations.log_failed', 'code': 'STORAGE.WRITE_FAILED'})
        return record

    def snapshot(self):
        with self._lock:
            now = self._clock()
            cutoff = now - self.RETENTION
            return dict(sessionId=self._session, now=now, revision=self._revision,
                        series={key: [p.copy() for p in points if p['measuredAt'] >= cutoff]
                                for key, points in self._series.items()})
