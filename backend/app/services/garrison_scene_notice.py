"""Debounce PC scene diagnostics independently of the garrison protocol lifecycle."""
import math
from time import monotonic

from ..errors import BY_CODE
from .error_notice import frame_jitter_only

DETAIL_FAILURE = 'CAPTURE.DETAIL_READ_FAILED'


class SceneNotice:
    def __init__(self, notifier, logger, timer, clock=monotonic):
        self.notifier, self.logger, self.timer, self.clock = notifier, logger, timer, clock
        self.owner = self.pending = self.published = None
        self.detail_scope = None
        self.detail_faults = set()
        self.since = 0.

    def observe(self, view):
        meta = view.get('meta') or {}
        last = view.get('lastBattle') or {}
        session = view.get('captureSessionId')
        if session is None and last.get('finished') is not True:
            session = last.get('captureSessionId')
        owner = None
        if meta.get('captureMode') == 'enhanced':
            owner = session
            if owner is None and meta.get('transport') == 'pc_memory':
                owner = ('pc_memory', meta.get('target'))
        if self.owner != owner:
            self.pending = self.published = None
            self.notifier.reset()
            self.owner = owner
        status, code = meta.get('sceneStatus'), meta.get('sceneCode')
        if not owner or (status != 'current' and code not in BY_CODE):
            self.timer.stop()
            self.pending = None
            return
        issues = meta.get('sceneIssues') or {}
        scope = owner, view.get('round'), view.get('phase')
        if scope != self.detail_scope:
            self.detail_scope = scope
            self.detail_faults.clear()
        # A short-lived leaf failure can recover before the presentation debounce.
        # Keep the first occurrence even if a sibling fails in the same interval.
        for field, failure in issues.items():
            if (self.logger is not None and code == DETAIL_FAILURE
                    and failure in BY_CODE and not frame_jitter_only(failure)
                    and (field, failure) not in self.detail_faults):
                self.detail_faults.add((field, failure))
                if field.startswith('reportEvidence_'):
                    event, message = 'garrison.pc.report_field', '卫戍战报字段读取失败'
                elif field.startswith('battleEnemies_'):
                    event, message = 'garrison.pc.enemy_field', '卫戍战时敌人字段读取失败'
                else:
                    event, message = 'garrison.pc.detail_field', '卫戍详情字段读取失败'
                self.logger.emit(BY_CODE[failure].severity, event, message,
                                 code=failure, limit=False, field=field, sessionId=session,
                                 round=view.get('round'), phase=view.get('phase'))
        transitioning = meta.get('reason') == 'scene_transition'
        key = status, code, tuple(sorted(issues.items())), transitioning
        if key == self.published or (status == 'current' and self.published is None):
            self.timer.stop()
            self.pending = None
            return
        now = self.clock()
        # Membership can vary on consecutive frames while the same fault persists.
        if self.pending is None or key[:2] != self.pending[:2]:
            self.since = now
        self.pending = key
        remaining = 1. - (now - self.since)
        if remaining > 0:
            self.timer.start(max(1, math.ceil(remaining * 1000)))
            return
        self.timer.stop()
        self.published = key
        if code:
            # Partial scene details are diagnostic-only. Whole-scene failures keep their alerts.
            if code != DETAIL_FAILURE and not transitioning and not frame_jitter_only(code, issues):
                self.notifier.notify(code)
        else:
            self.notifier.resolve()
        if self.logger is not None:
            self.logger.emit(BY_CODE[code].severity if code else 'info', 'garrison.pc.scene',
                             '卫戍增强采集：' + (BY_CODE[code].label if code else '已恢复'),
                             code=code, sceneStatus=status, sceneIssues=issues,
                             sessionId=session, round=view.get('round'), phase=view.get('phase'))
