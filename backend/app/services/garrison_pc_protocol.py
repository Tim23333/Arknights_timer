"""Supplement verified PC memory with the existing owned-flow protocol decoder."""
from collections import deque
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import logging
from threading import Event, Lock, Thread
from time import monotonic

from .garrison_host_session import HostSession
from .garrison_forecast import EnemyForecast
from .garrison_protocol_report import MatchScope
from .garrison_report_evidence import merge_protocol_round
from .garrison_shop_history import ShopHistory, _memory_weight


_LOG = logging.getLogger(__name__)
_WORK_CAPACITY = 'UI.CAPACITY_EXCEEDED'


@dataclass(frozen=True)
class ProtocolEvidence:
    scope: MatchScope
    accounts: tuple
    owner: tuple
    preview: list | None
    opening: list | None
    rounds: dict
    observed_at: str
    protocol: dict | None = None
    business: dict | None = None
    version: int = 0
    closed: bool = False
    memory_bytes: int = 0

    def matches(self, sample, owner):
        scope = self.scope
        identity = tuple(sample.get(key) for key in ('stageId', 'modeId', 'stageSeed', 'selfSeat'))
        if owner != self.owner or identity != (scope.stage, scope.mode, scope.stage_seed, scope.seat):
            return False
        players = sample.get('players') or ()
        if any(not isinstance(row, dict) or type(row.get('seat')) is not int
               or not isinstance(row.get('_accountDigest'), str) for row in players):
            return False
        return tuple(sorted((row['seat'], row['_accountDigest']) for row in players)) == self.accounts


def _evidence(state, owner, *, closed=False, business=None):
    state, business = deepcopy((state, business))
    version, scope, accounts, preview, protocol = state
    # Complete shared protocol result. Routing policy never acts as a lossy whitelist.
    rounds = protocol['rounds']
    observed_at = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    return ProtocolEvidence(scope, accounts, owner, None if closed else preview,
                            None if closed else protocol.get('opening'), rounds, observed_at,
                            protocol, business, version, closed,
                            _memory_weight((protocol, business, preview)))


def _combine(left, right):
    rounds = dict(left.rounds)
    for number, row in right.rounds.items():
        rounds[number] = merge_protocol_round(rounds.get(number, {}), row)
    protocol = {**(left.protocol or {}), **(right.protocol or {}), 'rounds': rounds}
    old = (left.business or {}).get('enemyPlan') or {}
    new = (right.business or {}).get('enemyPlan') or {}
    business = right.business
    if old and business is not None:
        rows, coverage = dict(old.get('byRound', {})), dict(old.get('roundStates', {}))
        for number in rows:
            state = coverage.get(number, {})
            verified = state.get('verified') or state.get('state')
            coverage[number] = {**state, 'state': 'last_known',
                                'observedAt': state.get('observedAt') or left.observed_at}
            if verified in ('complete', 'empty'):
                coverage[number]['verified'] = verified
        new_rows, new_states = new.get('byRound', {}), new.get('roundStates', {})
        for number in new_rows.keys() | new_states.keys():
            incoming = new_rows.get(number, [])
            state = new_states.get(number, {})
            verified = state.get('verified') or state.get('state')
            if verified in ('complete', 'empty'):
                rows[number] = incoming
            elif incoming:
                if coverage.get(number, {}).get('verified') in ('complete', 'empty'):
                    continue
                rows[number] = EnemyForecast._merge_rows(rows.get(number, []), incoming)
            else:
                continue
            reobserved = state or number not in coverage or incoming != old.get('byRound', {}).get(number)
            if rows[number] == incoming and reobserved:
                coverage[number] = {
                    **state, 'state': 'last_known' if right.closed else state.get('state', 'partial'),
                    'observedAt': state.get('observedAt') or right.observed_at,
                }
                if verified in ('complete', 'empty'):
                    coverage[number]['verified'] = verified
        business = {**business, 'enemyPlan': {
            'rounds': sorted(set(old.get('rounds', ())) | set(new.get('rounds', ()))),
            'byRound': rows, 'roundStates': coverage,
            'bosses': {**old.get('bosses', {}), **new.get('bosses', {})},
        }}
    return replace(right, rounds=rounds, protocol=protocol, business=business,
                   memory_bytes=_memory_weight((protocol, business, right.preview)))


class PcProtocolLane:
    """Own the optional packet reader without modifying memory transport state."""

    def __init__(self, source, *, budget=None, diagnostic=None):
        self._budget, self._diagnostic = budget, diagnostic
        self._shared_budget = getattr(budget, 'parent', None)
        self._history_budget = _HistoryBudget(self._shared_budget)
        self._new_source = source
        self._lock = Lock()
        self._stop = Event()
        self._evidence = None
        self._closed = deque(maxlen=4)
        self._merged = None
        self._capacity_reported: set[str] = set()
        self._anchor = None
        self._thread = Thread(target=self._run, name='pc-garrison-protocol-evidence', daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        self._thread.join(1.)
        if not self._thread.is_alive():
            self._release_cache()

    def _release_cache(self):
        with self._lock:
            self._closed.clear()
            self._evidence = None
            self._drop_merge()
            if self._shared_budget:
                self._shared_budget.replace(('protocol-cache', id(self)), 0)

    def snapshot(self, sample=None, owner=None):
        with self._lock:
            live = self._evidence
            if sample is None:
                return live or (self._closed[-1] if self._closed else None)
            if live is not None and not live.matches(sample, owner):
                live = None
            closed = next((entry for entry in reversed(self._closed) if entry.matches(sample, owner)), None)
            if live is not None and closed is not None and live.scope.session == closed.scope.session:
                if self._merged is None:
                    combined = _combine(closed, live)
                    selected = (combined if self._reserve('protocol-merge', combined.memory_bytes) else live)
                    self._merged = closed, live, selected
                if self._merged[0] is closed and self._merged[1] is live:
                    return self._merged[2]
            return live or closed

    def _drop_merge(self):
        if self._merged is not None:
            self._merged = None
            if self._shared_budget:
                self._shared_budget.replace(('protocol-merge', id(self)), 0)

    def closed_snapshot(self, sample, owner):
        with self._lock:
            live = self._evidence
            session = live.scope.session if live is not None and live.matches(sample, owner) else None
            return next((entry for entry in reversed(self._closed)
                         if (session is None or entry.scope.session == session) and entry.matches(sample, owner)), None)

    def offer_scene(self, sample, owner):
        with self._lock:
            self._anchor = (owner, sample, monotonic() + 1.5) if sample is not None else None

    def _publish(self, evidence):
        with self._lock:
            self._drop_merge()
            if not self._reserve_cache((*self._closed, evidence)):
                evidence = None
                self._reserve_cache(self._closed)
            self._evidence = evidence

    def _reserve_cache(self, entries):
        values = {id(row): row for row in entries if row is not None}
        return self._reserve('protocol-cache', sum(row.memory_bytes for row in values.values()))

    def _reserve(self, bucket: str, amount: int) -> bool:
        accepted = self._shared_budget is None or self._shared_budget.replace((bucket, id(self)), amount)
        if not accepted and bucket not in self._capacity_reported:
            self._capacity_reported.add(bucket)
            _LOG.warning('卫戍协议结果超过共享工作预算，使用可用证据', extra={
                'evt': 'garrison.pc.protocol_capacity', 'code': _WORK_CAPACITY,
                'budgetBucket': bucket, 'requestedBytes': amount})
        return accepted

    def _retain_closed(self, evidence):
        plan = (evidence.business or {}).get('enemyPlan') or {}
        if not evidence.rounds and not plan.get('byRound') and not plan.get('bosses'):
            return
        with self._lock:
            self._drop_merge()
            for entry in tuple(self._closed):
                if (entry.owner, entry.scope.session, entry.accounts) == (evidence.owner, evidence.scope.session,
                                                                         evidence.accounts):
                    self._closed.remove(entry)
                    evidence = _combine(entry, evidence)
                    break
            self._closed.append(evidence)
            while not self._reserve_cache((*self._closed, self._evidence)) and self._closed:
                self._closed.popleft()

    def _run(self):
        try:
            self._capture(self._new_source(True))
        except Exception:
            if not self._stop.is_set():
                _LOG.exception('卫戍协议补充采集失败', extra={
                    'evt':'garrison.pc.protocol_evidence', 'code':'CAPTURE.SOURCE_UNAVAILABLE'})
        finally:
            self._publish(None)
            self._history_budget.close()
            if self._stop.is_set():
                self._release_cache()

    def _capture(self, source):
        decoded_owner = None

        def retain(state):
            if decoded_owner is not None:
                self._retain_closed(_evidence(state, decoded_owner, closed=True, business=analysis.last_business()))

        analysis = HostSession(evidence_only=True, on_protocol_close=retain, pending_budget=self._budget,
                               shop_history=ShopHistory(budget=self._history_budget))
        next_publish = 0.
        revision = None

        def receive(flow, segment, now):
            nonlocal analysis, decoded_owner
            # During a validated backlog release the source can briefly omit
            # its owner. Reuse the owner of that decoder, never the next PID.
            owner = source.verified_owner
            if owner is not None and owner != decoded_owner:
                if decoded_owner is not None:
                    analysis.reset('process_changed')
                    analysis = HostSession(evidence_only=True, on_protocol_close=retain, pending_budget=self._budget,
                                           shop_history=ShopHistory(budget=self._history_budget))
                decoded_owner = owner
            if decoded_owner is not None:
                analysis.offer(flow, segment, now)

        def tick(now):
            nonlocal next_publish, revision
            if now < next_publish:
                return
            next_publish = now + .2
            owner = source.verified_owner
            if owner is None or owner != decoded_owner:
                revision = None
                self._publish(None)
                return
            if analysis.pc_scene_scope is None:
                with self._lock:
                    anchor = self._anchor
                if anchor is not None and owner == anchor[0] and now < anchor[2]:
                    analysis.apply_pc_scene(anchor[1])
            state = analysis.verified_evidence()
            if state is None:
                revision = None
                self._publish(None)
                return
            version = state[0]
            if revision == (owner, version):
                return
            revision = owner, version
            self._publish(_evidence(state, owner, business=analysis.snapshot()))

        def loss(event):
            nonlocal revision
            revision = None
            self._publish(None)
            analysis.reset(event.reason, preserve_transport=event.preserve_transport)
            detail = asdict(event)
            if self._diagnostic:
                self._diagnostic('warn', 'garrison.pc.protocol_source_loss', '卫戍协议来源挂起', **detail)
            else:
                _LOG.warning('卫戍协议来源挂起 %s', detail, extra={'evt': 'garrison.pc.protocol_source_loss'})
            return analysis.suspended_transport

        def status(value):
            if value in ('npcap_missing', 'npcap_permission', 'capture_unavailable', 'discovery_unavailable'):
                _LOG.info('卫戍协议补充采集暂不可用', extra={'evt':'garrison.pc.protocol_evidence', 'source_status':value})

        source.run(self._stop, receive, status, lambda: self._publish(None),
                   on_tick=tick, on_flow_closed=lambda flow: analysis.drop(flow), on_source_loss=loss)


class _HistoryBudget:
    """The full protocol business provider shares the existing work allowance."""
    def __init__(self, parent):
        self.parent = parent

    def replace(self, _owner, amount, versions=(), sessions=()):
        return self.parent is None or self.parent.replace(('protocol-history', id(self)), amount, versions)

    def close(self):
        if self.parent:
            self.parent.replace(('protocol-history', id(self)), 0)
