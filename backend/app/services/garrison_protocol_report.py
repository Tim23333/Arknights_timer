"""Associate protocol events with a verified Timeline match and maintain diagnostics."""
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
import re
from time import monotonic

from .garrison_packets import Flow, Segment, StreamOutput, TcpStream
from .garrison_preparation_observation import PreparationObservation
from .garrison_report_evidence import BOSS_HIT_LIMIT, merge_kill
from .garrison_token_settlement import MATCH_LIMIT as TOKEN_MATCH_LIMIT, ROUND_LIMIT as TOKEN_ROUND_LIMIT
from .garrison_wire import Frame, Framer


_BOSS = (6, 104)
_BOSS_REPORT = (*_BOSS, 7, 8)
_SEATS = (1, 2, 3, 4)
_ASSIST_KILL_LIMIT = 4096
_PENDING_ROW_LIMIT = 8192
_PIECE_LIMIT = 4096
_SQUAD_LIMIT = 4 * 128  # Four seats, up to 128 selected squad entries per seat.
_SQUAD_CHESS = re.compile(r'chess_[a-zA-Z0-9_]{1,90}')
_SQUAD_CHAR = re.compile(r'char_[a-zA-Z0-9_]{1,90}')
_ANCHOR_WAIT = 5
_ASSIST_SETTLE_WINDOW = 10.0
_PREPARATION = (2, 3, 102, 103)
_EQUIVALENT_PHASES = ({2, 103}, {3, 102})
OPENING_WAIT_SECONDS = 20.0
_OPENING_PHASES = (0, 1)
_FIRST_ROUND_PHASES = (*_OPENING_PHASES, 2, 3, 102, 103)


def merge_piece_observations(previous, incoming) -> tuple[tuple, int]:
    merged = {}
    dropped = 0
    for batch in (previous, incoming):
        for entry in batch:
            if not isinstance(entry, (list, tuple)) or len(entry) != 3 or any(type(v) is not int for v in entry):
                continue
            seat, instance, template = entry
            if seat not in _SEATS or instance < 0 or not -1 <= template <= 65535:
                continue
            key = seat, instance
            if key in merged:
                if merged[key] != template:
                    merged[key] = -1  # Conflicting observations cannot identify this instance.
            elif len(merged) < _PIECE_LIMIT:
                merged[key] = template
            else:
                dropped += 1
    return tuple((*key, template) for key, template in merged.items()), dropped


def merge_squad_observations(*batches) -> tuple:
    """Keep seat-specific choices. A conflicting choice remains unresolved after resume."""
    names = {}
    for batch in batches:
        if not isinstance(batch, (list, tuple)):
            continue
        for entry in batch:
            if not isinstance(entry, (list, tuple)) or len(entry) != 3:
                continue
            seat, chess, char = entry
            if (type(seat) is not int or seat not in _SEATS or not isinstance(chess, str)
                    or not _SQUAD_CHESS.fullmatch(chess) or
                    (char is not None and (not isinstance(char, str) or not _SQUAD_CHAR.fullmatch(char)))):
                continue
            key = seat, chess
            if key in names:
                if names[key] != char:
                    names[key] = None
            elif len(names) < _SQUAD_LIMIT:
                names[key] = char
    return tuple((*key, char) for key, char in sorted(names.items()))


def opening_signature(rows: Iterable[dict]) -> tuple[tuple[str, int], ...]:
    counts: Counter[str] = Counter()
    for row in rows:
        enemy, count = row.get('enemyId'), row.get('count')
        if isinstance(enemy, str) and enemy and type(count) is int and count > 0:
            counts[enemy] += count
    return tuple(sorted(counts.items()))


@dataclass(frozen=True)
class MatchScope:
    session: str
    mode: str
    stage: str
    round: int
    phase: int
    seat: int | None
    opening_rows: tuple[tuple[str, int], ...] = ()
    scene_address: int | None = None
    stage_seed: int | None = None

    def is_opening(self) -> bool:
        return self.round in (0, 1) and self.phase in _FIRST_ROUND_PHASES and self.seat in _SEATS

    def opening_identity(self) -> tuple:
        return self.session, self.mode, self.stage, self.seat, self.scene_address, self.stage_seed


@dataclass
class _BossStepWindow:
    scope: MatchScope
    seats: frozenset
    server_steps: deque[int] = field(default_factory=lambda: deque(maxlen=128))
    expires: float | None = None

    def reconnected(self):
        # A verified Boss round survives a socket change. TCP-step ordering does not.
        return _BossStepWindow(self.scope, self.seats, expires=self.expires)

    def same_match(self, other: MatchScope) -> bool:
        a, b = self.scope, other
        return ((a.session, a.mode, a.stage, a.seat) == (b.session, b.mode, b.stage, b.seat)
                and all(x is None or y is None or x == y for x, y in
                        ((a.stage_seed, b.stage_seed), (a.scene_address, b.scene_address))))

    def advance(self, number: int, phase: int) -> bool:
        if number == self.scope.round and phase in _BOSS:
            return True
        if ((number == self.scope.round and phase in (7, 8))
                or (number == self.scope.round + 1 and phase in _PREPARATION)):
            if self.expires is None:
                self.expires = monotonic() + _ANCHOR_WAIT
            return True
        return False


class ProtocolAnalysis:
    def __init__(self):
        self.session: str | None = None
        self.scope: MatchScope | None = None
        self._last_scope: MatchScope | None = None
        self.flow: Flow | None = None
        self._identity: tuple | None = None
        self._squad_names: tuple = ()
        self._squad_identity_verified = False
        self._identity_conflict = False
        self._previous_identity: tuple | None = None
        self._require_identity = False
        self._last_flow: Flow | None = None
        self._wire_scope: tuple[int, int] | None = None
        self._preparation = PreparationObservation()
        self._boss_steps: _BossStepWindow | None = None
        self._pending_anchor: tuple[float, dict] | None = None
        self._pending_events: deque[dict] = deque(maxlen=256)
        self.loading_scene: int | None = None
        self._pending_solo: tuple[float, int, str | None, list[dict]] | None = None
        self._solo_conflict: int | None = None
        self._pending_rows = 0
        self._streams = {direction: TcpStream() for direction in ('up', 'down')}
        self._framers = {direction: Framer(direction) for direction in self._streams}
        self._counters = Counter()
        self._unknown = Counter()
        self._parse_errors: deque[dict] = deque(maxlen=12)
        self._gaps: deque[dict] = deque(maxlen=12)
        self._hits: dict[int, dict[tuple, dict]] = {}
        self._hit_drops: Counter = Counter()
        self._ranks: dict[int, tuple[tuple, list[dict]]] = {}
        self._milestones: dict[int, dict[int, int]] = {}
        self._self_results: dict[int, tuple] = {}
        self._self_dates: dict[int, float] = {}
        self._assists: dict[int, dict[tuple, dict]] = {}
        self._assist_dates: dict[int, float] = {}
        self._assist_kills: dict[int, dict[tuple[int, bool], int | None]] = {}
        self._scene_results: dict[int, dict] = {}
        self._self_token_count = 0
        self._last_wire_scene: tuple[int, int] | None = None
        self._observed_help_rounds: set[int] = set()
        self._opening: list[dict] = []
        self._midstream: bool | None = None
        self._ever_midstream = False
        self._ever_scoped = False
        self._capture_stats = Counter()
        self._last_close: dict | None = None
        self._report_rounds: dict | None = None
        self._opening_observed_at: float | None = None

    def synchronize(self, scope: MatchScope | None) -> bool:
        replaced = scope is not None and self.session is not None and scope.session != self.session
        if replaced:
            self._replace_session(scope)
        if scope is not None:
            self.session = scope.session
        self._preparation.synchronize(scope)
        if self._boss_steps is not None and (scope is None or not self._boss_steps.same_match(scope)
                                              or not self._boss_steps.advance(scope.round, scope.phase)):
            self._boss_steps = None
        self.scope = scope
        if scope is not None and self._pending_anchor is not None:
            heard, event = self._pending_anchor
            if not self._anchor_fresh(heard, event):
                self._counters['unscoped_messages'] += len(self._pending_events)
                self._drop_anchor()
            elif self._matches_scene(scope, event) and not self._is_next_opening(event):
                pending = tuple(self._pending_events)
                self._drop_anchor()
                self._anchor(event)
                for row in pending:
                    self._event(row)
        if scope is not None:
            self._confirm_solo_opening(scope)
            self._last_scope = scope
            if self._identity == (scope.mode, scope.stage, scope.stage_seed, scope.seat):
                self._squad_identity_verified = True
        return replaced

    def can_handoff(self, scope: MatchScope) -> bool:
        if self.flow is None:
            return False
        if self._pending_anchor is not None:
            heard, event = self._pending_anchor
            if self._anchor_fresh(heard, event) and self._opening_handoff(event, scope):
                return True
        return self._solo_opening_matches_scope(scope)

    @property
    def has_verified_scope(self) -> bool:
        return self.scope is not None and self._wire_scope is not None and not self._identity_conflict

    def _replace_session(self, scope: MatchScope) -> None:
        flow, last_flow, identity = self.flow, self._last_flow, self._identity
        carry = self.can_handoff(scope)
        anchor = (self._pending_anchor, self._pending_events, self._pending_rows)
        pending_solo = self._pending_solo if self._solo_opening_matches_scope(scope) else None
        loading_scene, solo_conflict = self.loading_scene, self._solo_conflict
        transport = self._streams, self._framers, self._midstream, self._ever_midstream
        open_window = self._capture_stats['opened'] > self._capture_stats['closed']
        self.__init__()
        self.select(flow)
        self._last_flow = last_flow
        self._previous_identity = identity
        self._require_identity = last_flow is not None
        self.loading_scene, self._solo_conflict = loading_scene, solo_conflict
        if carry:
            self._pending_anchor, self._pending_events, self._pending_rows = anchor
            self._pending_solo = pending_solo
            self._streams, self._framers, self._midstream, self._ever_midstream = transport
            if open_window:
                self.capture_opened()

    def _solo_opening_matches_scope(self, scope: MatchScope) -> bool:
        if self._pending_solo is None:
            return False
        heard, scene, session, _ = self._pending_solo
        return (monotonic() - heard <= OPENING_WAIT_SECONDS and scope.scene_address == scene
                and (session is None or scope.session == session)
                and scope.mode.startswith('mode_single_') and scope.round in (0, 1)
                and scope.seat in _SEATS and scope.phase in _FIRST_ROUND_PHASES)

    def _confirm_solo_opening(self, scope: MatchScope) -> None:
        if self._pending_solo is None:
            return
        if not self._solo_opening_matches_scope(scope):
            self._pending_solo = None
            return
        if not scope.opening_rows:
            return
        _, _, _, rows = self._pending_solo
        self._pending_solo = None
        if opening_signature(row for row in rows if row['round'] == 1) == scope.opening_rows:
            self._opening = rows
            self._counters['opening_303'] += 1
        else:
            self._counters['scope_mismatches'] += 1

    def select(self, flow: Flow | None) -> None:
        if flow == self.flow:
            return
        self.flow = flow
        self._reset_all()
        if flow is not None:
            if self._ever_scoped and flow != self._last_flow:
                self._require_identity = True
            self._last_flow = flow
            self._counters['connections'] += 1

    def restart(self) -> None:
        self._reset_all()
        self._counters['tcp_errors'] += 1

    def _reset_all(self) -> None:
        self._reset_connection_evidence()
        for direction, framer in self._framers.items():
            self._streams[direction] = TcpStream()
            framer.reset()
        self._midstream = None

    def _reset_connection_evidence(self) -> None:
        self._boss_steps = None
        self._preparation.clear()
        self._wire_scope = None
        self._last_wire_scene = None
        self._assist_dates.clear()
        self._self_dates.clear()
        self._drop_anchor()
        self._pending_solo = None

    def _drop_anchor(self) -> None:
        self._pending_anchor = None
        self._pending_events.clear()
        self._pending_rows = 0

    def capture_loss(self, reason: str, *, dropped: int = 0) -> None:
        self.restart()
        self._gap('capture', 0, reason)
        self._capture_stats['queue_dropped'] += dropped

    def capture_opened(self) -> None:
        self._capture_stats['opened'] += 1

    def capture_closed(self, reason: str, summary: dict) -> None:
        self._capture_stats['closed'] += 1
        unresolved = sum(stream.pending_bytes for stream in self._streams.values())
        unresolved += sum(framer.pending_bytes for framer in self._framers.values())
        self._capture_stats['unresolved_bytes'] += unresolved
        for key in ('captured', 'received', 'kernel_dropped', 'interface_dropped', 'pending_packets', 'queue_dropped'):
            if type(count := summary.get(key)) is int and count >= 0:
                self._capture_stats[key] += count
        if 'kernel_dropped' in summary:
            self._capture_stats['kernel_reports'] += 1
        self._last_close = {'reason': reason, 'exit_code': summary.get('exit_code'),
                            'stats_received': 'kernel_dropped' in summary,
                            'pending_packets': summary.get('pending_packets'), 'queue_dropped': summary.get('queue_dropped'),
                            'unresolved_bytes': unresolved}
        if summary.get('read_error'):
            self._last_close['read_error'] = summary['read_error']

    def _gap(self, direction: str, size: int, reason: str) -> None:
        self._counters['capture_errors' if direction == 'capture' else 'tcp_gaps'] += 1
        self._gaps.append({'direction': direction, 'status': reason, 'missing_bytes': size or None})

    def packet(self, packet: Segment | None, truncated: bool, now: float) -> None:
        if truncated:
            self._counters['truncated_packets'] += 1
            self.capture_loss('truncated_packet')
            return
        direction = self.flow.direction(packet) if self.flow is not None and packet is not None else None
        if direction is None:
            return
        if packet.syn and not packet.flags & 16 and any(stream.next_sequence is not None for stream in self._streams.values()):
            self._reset_all()
        self._counters['packets'] += 1
        if packet.payload and self._midstream is None:
            self._midstream = not packet.syn and self._streams[direction].next_sequence is None
            self._ever_midstream |= self._midstream
        self._consume(direction, self._streams[direction].offer(packet, now))
        if packet.flags & 5:
            self._boss_steps = None
            self._preparation.invalidate()
            self._wire_scope = None
            self._drop_anchor()
            self._pending_solo = None
            self._last_wire_scene = None
            self._assist_dates.clear()
            self._self_dates.clear()

    def replay_opening_packets(self, packets: Iterable[tuple[float, Segment]]) -> None:
        try:
            for received, packet in packets:
                self._opening_observed_at = received
                self.packet(packet, False, received)
        finally:
            self._opening_observed_at = None

    def expire(self, now: float) -> None:
        for direction, stream in self._streams.items():
            self._consume(direction, stream.expire(now))
        if self._pending_solo and now - self._pending_solo[0] > OPENING_WAIT_SECONDS:
            self._pending_solo = None

    def _consume(self, direction: str, output: StreamOutput) -> None:
        if output.gap:
            self._boss_steps = None
            self._preparation.invalidate()
            self._gap(direction, output.gap, 'sequence_gap')
            self._framers[direction].reset()
            self._pending_solo = None
            self._last_wire_scene = None
            self._assist_dates.clear()
            self._self_dates.clear()
            if direction == 'down':
                self._wire_scope = None
                self._drop_anchor()
        if output.duplicate:
            self._counters['retransmissions'] += 1
        for frame in self._framers[direction].feed(output.data) if output.data else ():
            self._frame(direction, frame)

    def _frame(self, direction: str, frame: Frame) -> None:
        if frame.error is not None:
            self._counters['parse_errors'] += 1
            self._parse_errors.append({'direction': direction, 'message_id': frame.message,
                                       'reason': str(frame.error), 'offset': frame.error.offset})
            if direction == 'down' and (frame.message in (300, 302, 306, 354)
                                        or str(frame.error) in ('framing_lost', 'framing_resync')):
                self._preparation.invalidate()
            if direction == 'down' and (frame.message in (300, 302) or str(frame.error) == 'framing_lost'):
                self._boss_steps = None
                self._wire_scope = None
                self._drop_anchor()
                self._pending_solo = None
                self._last_wire_scene = None
                self._assist_dates.clear()
                self._self_dates.clear()
            elif direction == 'up' and (frame.message == 303 or str(frame.error) == 'framing_lost'):
                self._pending_solo = None
                if str(frame.error) == 'framing_lost':
                    self._boss_steps = None
            return
        if frame.event is None:
            key = f'{direction}:{frame.message}'
            self._unknown[key if key in self._unknown or len(self._unknown) < 32 else 'other'] += 1
            return
        if error := frame.event.get('scene_report_error'):
            self._counters['parse_errors'] += 1
            self._parse_errors.append({'direction': direction, 'message_id': frame.message,
                                       'reason': error[0], 'offset': error[1]})
        self._counters['messages'] += 1
        self._event(frame.event)

    def _anchor(self, event: dict) -> None:
        scope = self.scope
        identity = event.get('identity')
        if event['phase'] == 5:
            self._observed_help_rounds.add(event['round'])
        if identity is not None and not identity[0].startswith('mode_single_'):
            self._pending_solo = None
        if self._is_next_opening(event):
            self._boss_steps = None
            self._identity_conflict = True
            self._defer_anchor(event)
            return
        if identity is None and (self._identity_conflict or self._require_identity):
            return
        if scope is None:
            if identity is not None or self.session is not None:
                self._defer_anchor(event)
            return
        if identity is not None:
            mode, stage, seed, seat = identity
            if ((mode, stage, seat) != (scope.mode, scope.stage, scope.seat)
                    or identity == self._previous_identity
                    or (self._identity is not None and identity != self._identity)):
                self._boss_steps = None
                self._wire_scope = None
                self._drop_anchor()
                self._pending_solo = None
                self._identity_conflict = True
                self._counters['scope_mismatches'] += 1
                return
            if scope.stage_seed is not None and seed != scope.stage_seed:
                self._boss_steps = None
                self._defer_anchor(event)
                return
            self._identity = identity
            self._identity_conflict = False
            self._require_identity = False
        if identity is None and scope.seat not in event['seats']:
            self._boss_steps = None
            self._wire_scope = None
            self._drop_anchor()
            self._counters['scope_mismatches'] += 1
            return
        window = self._boss_steps
        if self._is_late_boss_scene(event):
            # This explicitly numbered final scene can trail the first memory
            # sample of the next round. Never rewind the live protocol anchor.
            if window.expires is not None and monotonic() <= window.expires:
                self._record_boss_settlement(event)
            return
        if window and not window.advance(event['round'], event['phase']):
            self._boss_steps = None
        if not self._matches_scene(scope, event):
            if event['round'] in (0, scope.round, scope.round + 1):
                self._defer_anchor(event)
            else:
                self._wire_scope = None
                self._drop_anchor()
                self._counters['scope_mismatches'] += 1
            return
        self._accept_anchor(event)

    def _is_late_boss_scene(self, event: dict) -> bool:
        window, scope = self._boss_steps, self.scope
        return (window is not None and scope is not None and event['round'] == window.scope.round
                and event['phase'] in (7, 8) and scope.round == event['round'] + 1
                and scope.phase in _PREPARATION)

    def _is_next_opening(self, event: dict) -> bool:
        identity = event.get('identity')
        previous = self._last_scope
        if identity and self.scope and self.scope.stage_seed == identity[2] and self._matches_scene(self.scope, event):
            return False
        return bool(identity and previous and event['phase'] in (0, 1)
                    and identity not in (self._identity, self._previous_identity)
                    and previous.phase not in (0, 1))

    def _opening_handoff(self, event: dict, scope: MatchScope) -> bool:
        return (self.flow is not None and self._is_next_opening(event)
                and self._matches_scene(scope, event)
                and (event['identity'][0], event['identity'][1], event['identity'][3])
                == (scope.mode, scope.stage, scope.seat))

    @staticmethod
    def _matches_scene(scope: MatchScope, event: dict) -> bool:
        phase, number = event['phase'], event['round']
        identity = event.get('identity')
        if identity and scope.stage_seed is not None and scope.stage_seed != identity[2]:
            return False
        if identity and phase in _OPENING_PHASES and scope.phase in _FIRST_ROUND_PHASES:
            return scope.round in (0, 1) and number in (0, scope.round)
        return number == scope.round and (phase == scope.phase
                                          or any({phase, scope.phase} <= group for group in _EQUIVALENT_PHASES)
                                          or phase in _BOSS_REPORT and scope.phase in _BOSS_REPORT)

    @staticmethod
    def _anchor_fresh(heard: float, event: dict) -> bool:
        window = OPENING_WAIT_SECONDS if event.get('identity') and event['phase'] in _OPENING_PHASES else _ANCHOR_WAIT
        return monotonic() - heard <= window

    def _defer_anchor(self, event: dict) -> None:
        self._preparation.clear()
        if self._pending_anchor is not None:
            heard, previous = self._pending_anchor
            if self._anchor_fresh(heard, previous):
                # An ordinary scene update must not replace opening identity before memory is ready.
                if ((self.scope is None and previous.get('identity') or self._is_next_opening(previous))
                        and not event.get('identity')):
                    return
                if all(event.get(key) == previous.get(key) for key in ('phase', 'round', 'seats', 'identity')):
                    self._pending_anchor = (heard, event)
                    return
        self._counters['unscoped_messages'] += len(self._pending_events)
        self._drop_anchor()
        observed = monotonic() if self._opening_observed_at is None else self._opening_observed_at
        self._pending_anchor = (observed, event)
        self._wire_scope = None

    def _accept_anchor(self, event: dict) -> None:
        pending = tuple(self._pending_events) if self._pending_anchor and self._pending_anchor[1] == event else ()
        self._drop_anchor()
        self._wire_scope = (event['round'], event['phase'])
        self._ever_scoped = True
        if event.get('identity') and event['phase'] in _OPENING_PHASES:
            self._counters['opening_300'] += 1
        self._record_scene(event)
        for row in pending:
            self._event(row)

    def _record_scene(self, event: dict) -> None:
        number, phase = event['round'], event['phase']
        previous, self._last_wire_scene = self._last_wire_scene, (number, phase)
        if phase in _PREPARATION:
            self._preparation.observe(event, self.scope)
        else:
            self._preparation.clear()
        if event.get('identity') and event['identity'] == self._identity and event.get('scene_squad_names'):
            self._squad_names = merge_squad_observations(self._squad_names, event['scene_squad_names'])
            if self.scope.stage_seed == self._identity[2]:
                self._squad_identity_verified = True
        if phase in _BOSS and self._boss_steps is None:
            self._boss_steps = _BossStepWindow(self.scope, frozenset(event['seats']))
            self._boss_steps.advance(self.scope.round, self.scope.phase)
        if not number:
            return
        if phase in (7, 8):
            self._record_boss_settlement(event)
        if pieces := event.get('scene_pieces'):
            self._record_pieces(number, pieces)
        if phase == 4:
            self._self_dates[number] = monotonic()
        if phase == 5:
            self._assist_dates[number] = monotonic()
            if (escapes := event.get('scene_escapes')) is not None:
                prior = self._scene_results.get(number, {})
                active = event['active_seats']
                totals = dict.fromkeys(active, 0)
                accepted = self._merge_assists(number, escapes, witnessed=True)
                rows = {(row['owner'], row['instance']) for row in escapes if not row['token']}
                for owner, _ in rows:
                    if owner in totals:
                        totals[owner] += 1
                rejected = event['scene_rejected']
                self._counters['report_dropped'] += rejected
                values = {'protocol_phase': 'assist'}
                if active and not rejected and accepted and all(owner in active for owner, _ in rows):
                    if 'protocol_leak_totals' not in prior:
                        values['protocol_leak_totals'] = totals
                        values['protocol_active_seats'] = tuple(sorted(active))
                    elif prior['protocol_leak_totals'] is not None and totals != prior['protocol_leak_totals']:
                        self._counters['report_dropped'] += 1
                        values['protocol_leak_totals'] = None
                self._set_scene_result(number, values)
        costs = event.get('scene_hp_costs')
        cost_round = number - 1 if phase in _PREPARATION else number
        if costs and cost_round > 0 and phase in (*_PREPARATION, 7, 8):
            values = {'protocol_hp_costs': costs, 'protocol_phase': 'settle'}
            if previous == (cost_round, 4) and cost_round not in self._observed_help_rounds:
                values['protocol_help_skipped'] = True
                if phase != 8 and not event.get('scene_escapes') and event.get('scene_rejected') == 0:
                    values['protocol_skip_active_seats'] = tuple(sorted(event['active_seats']))
            self._set_scene_result(cost_round, values)
        if phase in _BOSS and (hp := event.get('scene_boss_hp')) is not None:
            self._set_scene_result(number, {'protocol_boss_hp': hp})

    def _set_scene_result(self, number: int, values: dict) -> None:
        prior = self._scene_results.get(number, {})
        updated = {**prior, **values}
        if prior != updated:
            self._scene_results[number] = updated
            self._report_rounds = None

    def _record_boss_settlement(self, event: dict) -> None:
        window, number = self._boss_steps, event['round']
        totals = event.get('scene_boss_settlement')
        if (not window or number != window.scope.round or not totals
                or event['seats'] != window.seats or totals.keys() != window.seats):
            return
        self._merge_boss_totals(number, totals)

    def _merge_boss_totals(self, number: int, totals: dict) -> None:
        row = self._scene_results.get(number, {})
        key = 'protocol_boss_settlement'
        if key in row and row[key] != totals:
            # Different final totals from the same source leave the result
            # unresolved. A later memory settlement can still establish it.
            totals = None
        self._set_scene_result(number, {key: totals, 'protocol_phase': 'settle'})

    def _record_pieces(self, number: int, pieces: list) -> None:
        prior = self._scene_results.get(number, {}).get('protocol_pieces', ())
        merged, dropped = merge_piece_observations(prior, pieces)
        self._counters['report_dropped'] += dropped
        self._set_scene_result(number, {
            'protocol_piece_mode': self.scope.mode,
            'protocol_pieces': merged,
        })

    def _merge_assists(self, number: int, rows: Iterable[dict], *, witnessed=False) -> bool:
        items = self._assists.setdefault(number, {})
        accepted = True
        for row in rows:
            key = row['owner'], row['instance'], row['token']
            if len(items) >= _ASSIST_KILL_LIMIT and key not in items:
                self._counters['report_dropped'] += 1
                accepted = False
                continue
            if witnessed and row['token']:
                row = {**row, 'escapeObserved': True}
            previous = items.get(key, {})
            merged = merge_kill(previous, row)
            if merged != previous:
                items[key] = merged
                self._report_rounds = None
        return accepted

    def _finish_assist(self, event: dict, scope: MatchScope) -> bool:
        number = event['round']
        rows = (*event['escapes'], *event['kills'])
        if (number == scope.round and number not in self._assist_dates
                and self._wire_scope[0] == number and self._wire_scope[1] in _PREPARATION):
            # Some end messages carry the new prep round. Require matching previous-round identities.
            prior = self._assists.get(number - 1, {})
            totals = self._scene_results.get(number - 1, {}).get('protocol_leak_totals')
            matches_prior = (any((row['owner'], row['instance'], row['token']) in prior for row in rows)
                             or (not rows and totals and not any(totals.values())))
            if scope.phase in _PREPARATION and matches_prior:
                number -= 1
        when = self._assist_dates.get(number)
        if (when is None or number not in (scope.round, scope.round - 1)
                or (self._wire_scope != (number, 5) and monotonic() - when > _ASSIST_SETTLE_WINDOW)):
            return False
        accepted_escapes = self._merge_assists(number, event['escapes'], witnessed=True)
        accepted = self._merge_assists(number, event['kills']) and accepted_escapes
        rejected = event['rejected_rows']
        self._counters['report_dropped'] += rejected
        prior = self._scene_results.get(number, {})
        active = prior.get('protocol_active_seats')
        if accepted and not rejected and not event['rejoin'] and active:
            final = tuple(sorted({(row['owner'], row['instance'], row['killer'])
                                  for row in event['kills'] if not row['token']}))
            previous = prior.get('protocol_help_final')
            if 'protocol_help_final' not in prior:
                self._set_scene_result(number, {'protocol_help_final': final})
            elif previous is not None and previous != final:
                self._counters['report_dropped'] += 1
                items = self._assists[number]
                for owner, instance, _ in set(previous).symmetric_difference(final):
                    key = (owner, instance, False)
                    disputed = {**items[key], 'killerConflict': True}
                    disputed.pop('killer', None)
                    items[key] = disputed
                self._set_scene_result(number, {'protocol_help_final': None, 'protocol_final_conflict': True})
        return True

    def _event(self, event: dict) -> None:
        kind = event['kind']
        if kind in ('preparation_pieces','preparation_intent') or (kind == 'scope' and event['phase'] in _PREPARATION):
            event = self._preparation.stamp(event, self._opening_observed_at)
        if kind == 'scope':
            self._anchor(event)
        if kind in ('scope', 'heartbeat', 'player_update'):
            return
        scope = self.scope
        if kind == 'preparation_intent':
            if (scope and scope.phase in _PREPARATION and self.has_verified_scope
                    and self._wire_scope == (scope.round, scope.phase)):
                self._preparation.note_intent(event)
            return
        if kind == 'opening' and not self._identity_conflict:
            anchor = self._pending_anchor[1] if self._pending_anchor else None
            if not (anchor and anchor.get('identity')) and self._defer_solo_opening(event['rows'], scope):
                return
        if scope is None or self._wire_scope is None:
            if self._pending_anchor is not None:
                self._defer_event(event)
                return
            self._counters['unscoped_messages'] += 1
            return
        number, phase = self._wire_scope
        if kind == 'opening' and phase in (0, 1) and self._identity is not None:
            self._opening = event['rows']
            self._counters['opening_303'] += 1
            return
        if kind == 'help_finish':
            if not self._finish_assist(event, scope):
                self._counters['unscoped_messages'] += 1
            return
        if kind == 'self_finish':
            self._finish_self(event, scope)
            return
        # Scene changes and uplinks arrive independently. A late hit has no round
        # field. Attribute it only to a server step already observed for this Boss.
        window = self._boss_steps
        if (kind in ('boss_uplink', 'boss_rank') and window and window.expires is not None
                and not (phase in _BOSS and scope.phase in _BOSS and number == scope.round)):
            if monotonic() <= window.expires:
                final_rank = kind == 'boss_rank' and number == window.scope.round and phase in _BOSS
                final_hit = kind == 'boss_uplink' and all(step['sequence'] in window.server_steps
                                                          for step in event['steps'])
                if final_rank or final_hit:
                    self._boss(window.scope.round, scope.seat, event)
                    return
            if kind == 'boss_uplink':
                self._counters['unscoped_messages'] += 1
                return
        if number != scope.round:
            self._counters['unscoped_messages'] += 1
            return
        if kind == 'preparation_pieces':
            if event['round'] == number and phase in _PREPARATION:
                if self._matches_scene(scope, {'round': number, 'phase': phase}):
                    self._preparation.observe(event, scope)
                if event['rows']:
                    self._record_pieces(number, event['rows'])
        elif kind == 'help_kill' and phase == 5:
            self._record_assist_kill(number, event)
        elif (phase in _BOSS_REPORT and scope.phase in _BOSS_REPORT
              and (phase in _BOSS or kind in ('boss_rank', 'progress'))):
            self._boss(number, scope.seat, event)

    def _finish_self(self, event: dict, scope: MatchScope) -> None:
        number = event['round']
        when = self._self_dates.get(number)
        if (when is None or scope.seat not in _SEATS or number not in (scope.round, scope.round - 1)
                or (self._wire_scope != (number, 4) and monotonic() - when > _ASSIST_SETTLE_WINDOW)):
            self._counters['unscoped_messages'] += 1
            return
        normal = event['normal']
        if all(instance > 0 for instance in normal) and len(set(normal)) == len(normal):
            self._self_results[number] = (scope.seat, normal)
            self._report_rounds = None
        else:
            self._counters['report_dropped'] += 1
        instances = event.get('tokens')
        if isinstance(instances, (list, tuple)) and instances:
            prior = self._scene_results.get(number, {}).get('protocol_self_tokens')
            if prior is not None and prior[0] != scope.seat:
                return
            known = prior[1] if prior else ()
            room = min(TOKEN_ROUND_LIMIT, TOKEN_MATCH_LIMIT - self._self_token_count + len(known))
            ordered = dict.fromkeys(known)
            for item in instances:
                if len(ordered) >= room:
                    break
                if type(item) is int and item > 0:
                    ordered[item] = None
            verified = tuple(ordered)
            if len(verified) > len(known):
                self._self_token_count += len(verified) - len(known)
                self._set_scene_result(number, {'protocol_self_tokens': (scope.seat, verified)})

    def _record_assist_kill(self, number: int, event: dict) -> None:
        if number not in self._assist_dates:
            self._counters['unscoped_messages'] += 1
            return
        items = self._assist_kills.setdefault(number, {})
        key = event['instance'], event['token']
        if len(items) >= _ASSIST_KILL_LIMIT and key not in items:
            self._counters['report_dropped'] += 1
            return
        player = event['player']
        previous = items.get(key, player)
        items[key] = player if previous == player else None
        self._report_rounds = None

    def _defer_solo_opening(self, rows: list[dict], scope: MatchScope | None) -> bool:
        scene = self.loading_scene
        if type(scene) is not int or not rows or scene == self._solo_conflict:
            return False
        known = scope or self._last_scope
        session = None
        if known is not None and known.scene_address == scene:
            if (known.phase not in _FIRST_ROUND_PHASES or known.round not in (0, 1)
                    or not known.mode.startswith('mode_single_') or self._identity is not None or self._opening):
                return False
            session = known.session
        elif scope is not None:
            return False
        # A missing full-state message is tolerated only with the same verified
        # guest scene, a single consistent plan and matching local round-one rows.
        if self._pending_solo is None or self._pending_solo[1] != scene:
            observed = monotonic() if self._opening_observed_at is None else self._opening_observed_at
            self._pending_solo = (observed, scene, session, rows)
        elif self._pending_solo[3] != rows:
            self._pending_solo = None
            self._solo_conflict = scene
            self._counters['scope_mismatches'] += 1
        return True

    def _defer_event(self, event: dict) -> None:
        size = 1 + sum(len(event.get(key, ())) for key in ('rows', 'normal', 'tokens', 'escapes', 'kills'))
        size += sum(len(shop['offers']) for shop in (*event.get('scene_shops', {}).values(), event.get('shop'))
                    if shop is not None)
        for inventory in (*event.get('scene_inventories', ()), event.get('inventory')):
            if not inventory:
                continue
            size += len(inventory.get('pieces', ()))
            size += sum(1 + len(item.get('equipmentTemplates', ()))
                        for area in ('hand', 'board') for item in inventory.get(area, ()))
        for step in event.get('steps', ()):
            size += 1 + len(step['rows'])
            if event['kind'] == 'boss_rank':
                size += sum(len(rows) for _, rows in step['rows'])
        heard, anchor = self._pending_anchor
        fresh = self._anchor_fresh(heard, anchor) if event['kind'] == 'opening' else monotonic() - heard <= _ANCHOR_WAIT
        if (not fresh
                or len(self._pending_events) == self._pending_events.maxlen
                or self._pending_rows + size > _PENDING_ROW_LIMIT):
            self._counters['report_dropped'] += 1
            return
        self._pending_events.append(event)
        self._pending_rows += size

    def _boss(self, number: int, seat: int | None, event: dict) -> None:
        kind = event['kind']
        if kind == 'boss_uplink':
            hits = self._hits.setdefault(number, {})
            for step in event['steps']:
                if step['sender'] != seat:
                    self._counters['scope_mismatches'] += 1
                    continue
                for ordinal, hit in step['rows']:
                    damage, attacker, source, player = hit
                    key = step['sequence'], ordinal, hit
                    if key in hits:
                        self._counters['replayed_hits'] += 1
                    elif len(hits) >= BOSS_HIT_LIMIT:
                        self._counters['report_dropped'] += 1
                        self._hit_drops[number] += 1
                        self._report_rounds = None
                    else:
                        hits[key] = {'player': player, 'attacker': attacker, 'source': source,
                                     'damage': damage, 'sequence': step['sequence'], 'ordinal': ordinal}
                        self._report_rounds = None
        elif kind == 'boss_rank':
            for step in event['steps']:
                if (self._boss_steps and self._boss_steps.scope.round == number
                        and self._wire_scope[1] in _BOSS):
                    self._boss_steps.server_steps.append(step['sequence'])
                for ordinal, ranks in step['rows']:
                    position = step['sequence'], ordinal
                    if number not in self._ranks or self._ranks[number][0] < position:
                        self._ranks[number] = (position, [{'player': actor, 'identifier': item, 'damage': damage,
                                                           'source': '协议榜单'} for actor, item, damage in ranks])
                        self._report_rounds = None
        elif kind == 'progress' and event['seat'] in _SEATS and event['percent'] is not None:
            seats = self._milestones.setdefault(number, {})
            seats[event['seat']] = max(seats.get(event['seat'], 0), event['percent'])
            self._report_rounds = None

    def snapshot(self, status: str) -> dict:
        data = {k: self._counters[k] for k in ('packets', 'messages', 'tcp_errors', 'tcp_gaps', 'parse_errors',
                 'connections', 'scope_mismatches', 'unscoped_messages', 'truncated_packets', 'retransmissions',
                 'replayed_hits', 'report_dropped', 'capture_errors', 'opening_300', 'opening_303')}
        loss = (self._ever_midstream or any(data[key] for key in
                ('tcp_gaps', 'tcp_errors', 'parse_errors', 'report_dropped', 'unscoped_messages', 'scope_mismatches'))
                or any(self._capture_stats[key] for key in
                       ('kernel_dropped', 'interface_dropped', 'pending_packets', 'unresolved_bytes', 'queue_dropped')))
        coverage = 'partial' if loss else 'observed' if self._ever_scoped else 'unobserved'
        stats = self._capture_stats
        data.update(protocol_status=('capturing' if status == 'connected' and self._wire_scope is not None
                                     and self.scope is not None else status),
                    tcp_midstream=self._ever_midstream if data['packets'] else None,
                    capture_coverage=coverage, capture_windows=stats['opened'], capture_windows_closed=stats['closed'],
                    capture_kernel_stats=('unavailable' if not stats['kernel_reports']
                                          else 'observed' if stats['kernel_reports'] == stats['opened'] else 'partial'),
                    capture_packets=stats.get('captured'), capture_received=stats.get('received'),
                    capture_kernel_dropped=stats.get('kernel_dropped'), capture_interface_dropped=stats.get('interface_dropped'),
                    capture_queue_dropped=stats['queue_dropped'],
                    capture_last_close=self._last_close,
                    unknown_messages=dict(self._unknown),
                    parse_error_details=list(self._parse_errors), tcp_gap_details=list(self._gaps),
                    server=self.flow.remote.port if self.flow else None)
        if self._report_rounds is None:
            self._report_rounds = self._round_snapshot()
        return {'session': self.session, 'capture': data, 'rounds': self._report_rounds, 'opening': self._opening,
                'inventoryChanges': tuple(self._preparation.changes) if status == 'connected' and self.has_verified_scope else (),
                'preparationInventory': self._preparation.current if status == 'connected' and self.has_verified_scope else None,
                'preparationShop': self._preparation.shop if status == 'connected' and self.has_verified_scope else None,
                'squad_names': self._squad_names if self._squad_identity_verified else ()}

    def _round_snapshot(self) -> dict:
        rounds = {number: dict(result) for number, result in self._scene_results.items()}
        for number, hits in self._hits.items():
            if hits:
                totals = Counter()
                rows = list(hits.values())
                for row in rows:
                    totals[row['player']] += row['damage']
                rounds.setdefault(number, {}).update(boss_uplink_rows=rows, boss_uplink=dict(totals),
                                                     boss_uplink_dropped=self._hit_drops[number])
        for number, (_, ranks) in self._ranks.items():
            rounds.setdefault(number, {})['boss_protocol_rank'] = ranks
        for number, milestones in self._milestones.items():
            rounds.setdefault(number, {})['boss_milestones'] = dict(milestones)
        for number, (seat, instances) in self._self_results.items():
            rounds.setdefault(number, {})['protocol_self_finish'] = (seat, instances)
        for number, items in self._assists.items():
            counts = Counter(key[1:] for key in items)
            pending = self._assist_kills.get(number, {})
            rows = []
            for key, row in items.items():
                if 'killer' not in row and key[1:] in pending and not row.get('killerConflict'):
                    killer = pending[key[1:]]
                    row = ({**row, 'killer': killer} if killer is not None and counts[key[1:]] == 1
                           else {**row, 'killerConflict': True})
                rows.append(row)
            rounds.setdefault(number, {})['protocol_assists'] = rows
        return rounds
