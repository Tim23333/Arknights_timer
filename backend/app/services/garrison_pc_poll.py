"""Schedule bounded PC scene reads independently of capture publication."""
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from core.pc.pc_battle import InconsistentPcFrame, NoPcBattle, UnsupportedPcLayout
from core.pc.pc_domains import PcReadError, pc_read_reason
from core.emulator.stage_global_state.memory import ReadFailure
from ..errors import BY_CODE, TimelineError, code_for_reason


_LOG = logging.getLogger(__name__)
_INTERVAL = .2
_MAX_AGE = 1.5


class PcScenePoll:
    """HostCapture owns all calls under its lock; only the read runs on another thread."""

    def __init__(self, read_scene, *, executor=None):
        self._read = read_scene
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix='pc-garrison')
        self._job = None
        self._generation = 0
        self.invalidate()

    def invalidate(self):
        self._generation += 1
        self._scope = None
        self._next_read = self._expires = 0.
        self.status = 'waiting'
        self.code = None
        self.issues = {}
        self.last_success_at = None

    def _state(self, status, code=None, issues=None):
        issues = issues or {}
        changed = (status, code, issues) != (self.status, self.code, self.issues)
        self.status, self.code, self.issues = status, code, issues
        return changed

    def request_read(self) -> None:
        self._next_read = 0.

    def _withdraw(self, session, reason, code=None):
        self._expires = 0.
        changed = self._state(reason, code)
        return session.apply_pc_scene(None) or changed

    def _receive(self, session, future, deadline, now):
        if now >= deadline:
            return self._withdraw(session, 'unavailable', 'CAPTURE.READ_TIMEOUT')
        try:
            sample = future.result()
        except NoPcBattle:
            return self._withdraw(session, 'waiting')
        except UnsupportedPcLayout:
            return self._withdraw(session, 'unavailable', 'DATA.OFFSETS_MISMATCH')
        except InconsistentPcFrame:
            return self._withdraw(session, 'unavailable', 'CAPTURE.FRAME_INCONSISTENT')
        except TimelineError as exc:
            return self._withdraw(session, 'unavailable', exc.code)
        except (PcReadError, ReadFailure) as exc:
            code = code_for_reason(pc_read_reason(exc)) or 'CAPTURE.READ_FAILED'
            if BY_CODE[code].severity == 'info':
                return self._withdraw(session, 'waiting')
            return self._withdraw(session, 'unavailable', code)
        except (OSError, ValueError):
            return self._withdraw(session, 'unavailable', 'CAPTURE.READ_FAILED')
        except Exception:
            if self.code != 'CAPTURE.READ_FAILED':
                _LOG.exception('PC 卫戍场景读取失败', extra={
                    'evt': 'garrison.pc.scene_failed', 'code': 'CAPTURE.READ_FAILED'})
            return self._withdraw(session, 'unavailable', 'CAPTURE.READ_FAILED')
        if sample is None:
            return self._withdraw(session, 'waiting')
        if not isinstance(sample, dict):
            return self._withdraw(session, 'unavailable', 'CONTRACT.SCHEMA_INVALID')
        issues = sample.get('sceneIssues', {})
        if (not isinstance(issues, dict) or len(issues) > 64
                or any(not isinstance(k, str) or not k.isidentifier() or len(k) > 64
                       or not isinstance(v, str) or v not in BY_CODE for k, v in issues.items())):
            return self._withdraw(session, 'unavailable', 'CONTRACT.SCHEMA_INVALID')
        changed = session.apply_pc_scene(sample)
        if not session.pc_scene_current:
            return self._withdraw(session, 'scope_mismatch') or changed
        self.last_success_at = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
        self._expires = deadline
        if issues:
            return self._state('partial', 'CAPTURE.DETAIL_READ_FAILED', dict(issues)) or changed
        return self._state('current') or changed

    def tick(self, session, owner, now):
        match = session.pc_scene_scope if owner is not None else None
        # Reject late reads when the process binding or caller's stable scope changes.
        scope = (owner, match) if owner is not None else None
        changed = False
        if self._scope != scope:
            # A verified PC can connect or leave while both scene samples
            # are None. The host must still publish the new waiting reason.
            self._withdraw(session, 'waiting')
            changed = True
            self.invalidate()
            self._scope = scope
        if self._job:
            generation, deadline, future = self._job
            if future.done():
                self._job = None
                if scope and generation == self._generation:
                    changed |= self._receive(session, future, deadline, now)
            elif generation == self._generation and now >= deadline:
                self._generation += 1
                changed |= self._withdraw(session, 'unavailable', 'CAPTURE.READ_TIMEOUT')
        if self._expires and now >= self._expires:
            changed |= self._withdraw(session, 'unavailable', 'CAPTURE.SOURCE_UNAVAILABLE')
        if scope and not self._job and now >= self._next_read:
            self._next_read = now + _INTERVAL
            try:
                future = self._executor.submit(self._read, owner)
            except RuntimeError:
                changed |= self._withdraw(session, 'unavailable', 'CAPTURE.SOURCE_UNAVAILABLE')
            else:
                self._job = self._generation, now + _MAX_AGE, future
        return changed

    def close(self):
        self._executor.shutdown(wait=False, cancel_futures=True)
        return self._job is None or self._job[2].done()
