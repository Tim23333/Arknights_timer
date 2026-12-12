"""Project an owned game's validated wire messages into desktop garrison snapshots."""
from collections import OrderedDict, deque
from dataclasses import replace
from datetime import datetime, timezone
from time import monotonic
from uuid import uuid4

from .garrison_events import COMBAT_PHASES
from .garrison_forecast import EnemyForecast
from .garrison_host_recovery import PendingBossRounds, PendingSettlements, confirm_pc_scene
from .garrison_operations import LocalOperations, operation_catalog
from .garrison_packets import Flow, Segment
from .garrison_pc_fusion import PcSceneFusion
from .garrison_protocol_report import MatchScope, ProtocolAnalysis
from .garrison_report import BattleReportHistory
from .garrison_scene_contract import CONNECTION_LABELS, PHASE_LABELS, scene_field_states
from .garrison_scene_contract import PHASE_ORDER as _PHASE_ORDER
from .garrison_shop import RefreshCounts, decorate_shop, load_garrison_catalog
from .garrison_shop_history import ShopHistory


def _hidden_boss_finished(view, report, reason):
    """A clean match-socket FIN can corroborate the last scheduled Boss result without a phase-8 scene."""
    if reason != 'tcp_close' or view['phase'] != 7:
        return False
    capture = report['capture']
    schedule = load_garrison_catalog().get('battleRounds', {}).get(view['modeId'], {})
    number = view['round']
    row = report['rounds'].get(number, {})
    return (number == schedule.get('hidden') and number in capture['boss_rounds']
            and row.get('boss_settlement_source') == 'protocol_scene' and bool(row.get('boss_settlement'))
            and capture.get('capture_last_close', {}).get('unresolved_bytes') == 0)


class _OwnedConnection(ProtocolAnalysis):
    """Use the existing TCP reassembly, framing, diagnostics and match analytics once."""

    def __init__(self, host, flow):
        super().__init__()
        self.host = host
        self.select(flow)
        self.initial_syn = {}
        self.superseded = False
        self.standby = None
        self.pending_boss = PendingBossRounds()
        self.last_boss_window = None
        self.awaiting_gap_scene = False
        self.renew_gap_wait = False
        self.rejoin_frame = None
        self.pending_settlements = PendingSettlements(host._pending_budget)
        self.suspended_continuous = False

    def rebind(self, incoming):
        """Keep verified match evidence and adopt only the new socket's TCP epoch."""
        streams, framers, midstream = incoming._streams, incoming._framers, incoming._midstream
        if self is not incoming:
            self._counters.update(incoming._counters)
        # The current frame can share a packet with the next frame or its prefix.
        # Keep its framing buffer while clearing the previous socket's observations.
        self._reset_connection_evidence()
        self.flow = self._last_flow = incoming.flow
        self.initial_syn = incoming.initial_syn
        self.awaiting_gap_scene = self.renew_gap_wait = False
        self._streams, self._framers, self._midstream = streams, framers, midstream
        self._streams['up'].discard_pending()
        self._framers['up'].reset()
        self._ever_midstream = True
        self._require_identity = True
        if self.last_boss_window is not None:
            self._boss_steps = self.last_boss_window.reconnected()
        self.pending_boss, self.standby = incoming.pending_boss, None
        self.capture_opened()

    def resume_transport(self, *, continuous=False):
        """Discard observations missed while waiting for a fresh downstream scene."""
        # This observation window starts midstream even when every byte of the
        # confirming scene survived. Events before confirmation were withheld.
        self._ever_midstream = True
        self.awaiting_gap_scene = False
        self._preparation.invalidate()
        if continuous:
            # Ownership was suspended, but both reassemblers and every message
            # boundary survived. Keep phase witnesses until the new scene applies.
            self.capture_opened()
            return
        self.pending_settlements.clear()
        self._streams['up'].discard_pending()
        self._framers['up'].reset()
        self._assist_dates.clear()
        self._self_dates.clear()
        self._last_wire_scene = None
        if self._boss_steps is not None:
            self._boss_steps = self._boss_steps.reconnected()
        self.capture_opened()

    def record_suspended_settlement(self, frame):
        if not self._is_late_boss_scene(frame.event):
            return False
        number = frame.event['round']
        before = self._scene_results.get(number)
        super()._frame('down', frame)
        changed = before is not self._scene_results.get(number)
        if changed:
            self._ever_midstream = True
        return changed

    def begin_match(self, scope):
        self.last_boss_window = None
        self.awaiting_gap_scene = self.renew_gap_wait = False
        # An out-of-order uplink from before the identity boundary can contain a
        # well-formed hit. It must never be released into the new Boss round.
        self._streams['up'].discard_pending()
        self._framers['up'].reset()
        if self.session is not None:
            # A second FULL_STATE can begin a different game on the same TCP socket.
            # Its next frame may already be in this very TCP segment.
            flow, streams, framers = self.flow, self._streams, self._framers
            midstream = self._midstream
            ProtocolAnalysis.__init__(self)
            self.select(flow)
            self._streams, self._framers = streams, framers
            self._midstream = self._ever_midstream = bool(midstream)
        self.synchronize(scope)
        self.capture_opened()

    def _consume(self, direction, output):
        if self.superseded:
            return
        if direction == 'up' and self is not self.host._active and self is not self.host._suspended:
            return
        if output.gap:
            self.suspended_continuous = False
            self.pending_settlements.clear()
        if direction == 'down' and output.gap:
            self.rejoin_frame = None
            self.pending_boss.clear()
            self.standby = None
            active = self is self.host._active
            suspended = self is self.host._suspended
            if active:
                self.host.snapshot()
            message = None
            if (active or suspended) and self.has_verified_scope and self.scope.phase != 8:
                message = self._framers[direction].skip_payload_gap(output.gap)
            if message is None:
                super()._consume(direction, replace(output, data=b''))
            else:
                self._gap(direction, output.gap, 'sequence_gap')
                self._gaps[-1]['discarded_message'] = message
                self._preparation.invalidate()
            self.host._disconnect(self, 'sequence_gap')
            if message is not None:
                self.awaiting_gap_scene = True
                self.host._suspended = self
            if suspended:
                self.host._update_last_report(self)
            output = replace(output, gap=0)
        super()._consume(direction, output)

    def _frame(self, direction, frame):
        # A preceding frame in this TCP segment may already have handed off its decoder.
        current = self.host._connections.get(self.flow)
        if current is not self:
            if current is not None:
                current._frame(direction, frame)
            return
        if self.superseded:
            return
        event = frame.event
        if frame.error:
            self.suspended_continuous = False
            self.pending_settlements.clear()
        if (self is self.host._suspended and direction == 'up' and event is not None
                and event.get('kind') in ('self_finish', 'help_finish')):
            if self.suspended_continuous:
                if not self.pending_settlements.offer(frame, self.scope.round):
                    self._counters['report_dropped'] += 1
            else:
                self._counters['unscoped_messages'] += 1
            return
        if direction == 'down' and (frame.error or frame.message in (300, 302)):
            self.rejoin_frame = None
        if (self.awaiting_gap_scene and self is self.host._suspended and direction == 'down'
                and (frame.error or event is None or event.get('scene_report_error')
                     or (frame.message == 302 and 'active_seats' not in event))):
            # The exact boundary following a damaged frame must continue to
            # produce validated messages. A scan inside unknown bytes cannot establish continuity.
            self.host._suspended = None
        if frame.error:
            had_preparation = self._preparation.shop is not None or self._preparation.current is not None
            super()._frame(direction, frame)
            if had_preparation and direction == 'down' and frame.message in (306, 354) and self is self.host._active:
                self.host._version += 1
                self.host._project()
            if direction == 'down' and (frame.message in (300, 302)
                                        or str(frame.error) in ('framing_lost', 'framing_resync')):
                self.pending_boss.clear()
                self.standby = None
                if str(frame.error) != 'framing_resync' or self is self.host._suspended:
                    self.host._disconnect(self, 'wire_scope_lost')
            return
        if event is None or event['kind'] == 'heartbeat':
            if self is self.host._active:
                super()._frame(direction, frame)
            return
        conn = self
        if event['kind'] == 'scope':
            if event.get('identity') is not None:
                conn = self.host._bind(self, frame)
            elif self is self.host._suspended:
                self.host._resume(self, frame)
                if self is self.host._suspended:
                    return
            elif self.standby:
                verified = self.standby.event
                rewound = event['round'] < verified['round'] and (event['round'], event['phase']) != (0, 8)
                if (rewound or not event['seats'] <= verified['player_names'].keys()
                        or verified['identity'][3] not in event['seats']):
                    self.standby = None
                    self.pending_boss.clear()
                    return
                if self.host._advanced(event):
                    # Use this socket's verified roster with its fresh scene. A
                    # delayed handoff must never replay older HP, phase or totals.
                    roster = {key: verified[key] for key in
                              ('identity', 'roster_fingerprint', 'roster_accounts', 'player_names', 'player_bands',
                               'scene_squad_names', 'boss', 'hidden')}
                    frame = replace(frame, event={**event, **roster})
                    conn = self.host._bind(self, frame, takeover=True)
            if conn is not None and conn is self.host._active:
                conn.apply_scope(frame)
            elif conn is self and event.get('identity') is None and self.standby is None:
                self.pending_boss.observe(event)
                if (frame.message == 302 and event.get('forceEndTime', 0) > 0
                        and 'active_seats' in event and not event.get('scene_report_error')):
                    self.rejoin_frame = (monotonic(), frame)
            return
        if conn is not self.host._active:
            return
        super()._frame(direction, frame)
        if self.has_verified_scope:
            self.host._applied(event)

    def apply_scope(self, frame):
        if self.host._scope(self, frame.event):
            super()._frame('down', frame)
            if self.has_verified_scope:
                self.last_boss_window = self._boss_steps
                self.host._applied(frame.event)


class HostSession:
    """One writer. Only a FULL_STATE from an owned flow can establish a match."""

    def __init__(self, *, shop_history=None, message_rate=None, resume_report=None, evidence_only=False,
                 on_protocol_close=None, pending_budget=None):
        self._pending_budget = pending_budget
        self._resume_report = resume_report
        self._message_rate = message_rate
        self._evidence_only = evidence_only
        self._on_protocol_close = on_protocol_close
        self._connections = OrderedDict()
        self._retired = deque(maxlen=32)
        self._closed = deque(maxlen=4)
        self._shops = shop_history if shop_history is not None else ShopHistory()
        self._refresh_counts = RefreshCounts()
        self._version = 0
        self._active = None
        self._suspended = None
        self._last = None
        self._last_sample = None
        self._identity = None
        self._view = None
        self._dirty = False
        self._pc_scene = PcSceneFusion()
        self._pc_scene_epoch = 0
        self._had_pc_scene = False

    @property
    def suspended_transport(self) -> tuple[Flow, int | None, int, tuple[tuple[str, int, bytes], ...]] | None:
        """Owned flow, sequence anchors and already buffered intervals for source revalidation."""
        conn = self._suspended
        if conn is None:
            return None
        down = conn._streams['down'].next_sequence
        if down is None:
            return None
        pending = tuple((direction, start, data) for direction, stream in conn._streams.items()
                        for start, data in stream.pending_segments())
        return conn.flow, conn._streams['up'].next_sequence, down, pending

    def reset(self, reason='source_reset', *, preserve_transport=False):
        """Suspend a verified TCP stream only when its source can recheck ownership."""
        candidate = self._active or self._suspended
        was_active = candidate is not None and candidate is self._active
        self._disconnect(self._active, reason)
        self._connections.clear()
        self._suspended = None
        if not preserve_transport and candidate is not None:
            candidate.pending_settlements.clear()
        if (preserve_transport and candidate is not None and candidate.has_verified_scope
                and candidate.scope.phase != 8):
            self._suspended = self._connections[candidate.flow] = candidate
            candidate.renew_gap_wait = True
            # A real byte/framing gap is handled by _consume/_frame and can never
            # acquire continuity simply because ownership later recovers.
            candidate.suspended_continuous = (was_active or candidate.suspended_continuous) and reason not in (
                'sequence_gap', 'wire_scope_lost', 'tcp_reset', 'connection_restarted')

    def _resume(self, conn, frame):
        # The original stream retains an unbroken chain of frame boundaries.
        # A proven payload-only hole can skip its declared frame, never a header.
        event, scope = frame.event, conn.scope
        number, phase = event['round'], event['phase']
        terminal = (number, phase) == (0, 8)
        if not event['seats'] <= self._names.keys() or scope.seat not in event['seats']:
            conn.pending_settlements.clear()
            self._suspended = None
            return
        if number > 0 and number == scope.round - 1 and phase in (7, 8):
            # A numbered result can update the archive without presenting last
            # round's players, shop or HP as a current scene after a capture pause.
            if conn.record_suspended_settlement(frame):
                self._update_last_report(conn)
            return
        self._suspended = None
        if ((not terminal and number < scope.round)
                or (phase in (0, 1) and scope.phase not in (0, 1))):
            conn.pending_settlements.clear()
            return
        if number == scope.round:
            previous, current = _PHASE_ORDER.get(scope.phase), _PHASE_ORDER.get(phase)
            if previous is not None and current is not None and current < previous:
                conn.pending_settlements.clear()
                return
        continuous = conn.suspended_continuous
        conn.resume_transport(continuous=continuous)
        self._active, self._last = conn, None
        self._last_sample = None
        if continuous:
            for pending in conn.pending_settlements.drain():
                ProtocolAnalysis._frame(conn, 'up', pending)
        else:
            conn.pending_settlements.clear()
        conn.suspended_continuous = False

    def _update_last_report(self, conn):
        sample = self._last_sample
        if sample and sample.get('betaReport') and sample['captureSessionId'] == conn.session:
            report = self._history.refresh_protocol(sample['betaReport'], conn.snapshot('disconnected'),
                                                    sample.get('enemyPlan'))
            self._last_sample = {**sample, 'betaReport': report}
            self._closed.append(self._last_sample)
            self._version += 1

    def _disconnect(self, connection, reason):
        if connection is not None and connection is self._suspended:
            connection.pending_settlements.clear()
            self._suspended = None
        if self._active is None or self._active is not connection:
            return
        if self._message_rate is not None:
            self._message_rate.disconnect()
        final = self.snapshot()
        connection.capture_closed(reason, {})
        if final is not None:
            report = final.get('betaReport')
            rows = None if self._shops.archive_backed else self._shops.snapshot(final['captureSessionId'])
            if report is not None:
                report = self._history.refresh_protocol(report, connection.snapshot('disconnected'), final.get('enemyPlan'))
                settlement = report.get('settlement') or {}
                if (final['phase'] in (7, 8) and settlement.get('round') == final['round']
                        and settlement.get('terminal') is True and settlement.get('bossesSource') == 'synchronized'):
                    final = {**final, 'finished': True}
                elif _hidden_boss_finished(final, report, reason):
                    settlement = report.get('settlement') or {}
                    if settlement.get('round') != final['round']:
                        settlement = {}
                    report = {**report, 'settlement': {**settlement, 'round': final['round'], 'terminal': True,
                                                      'source': 'hidden_boss_settlement_tcp_fin'}}
                    final = {**final, 'finished': True}
                if rows is not None:
                    report['shopHistory'] = {'schema': 1, 'rows': rows}
                elif self._shops.archive_backed:
                    report['shopHistoryRef'] = self._shops.reference(final['captureSessionId'])
                final = {**final, 'betaReport': report}
            self._closed.append(final)
            self._last_sample = final
        if (self._on_protocol_close is not None and connection.scope is not None
                and connection._ever_scoped and not connection._identity_conflict):
            completed = self._protocol_evidence(connection, 'disconnected')
            if completed is not None:
                self._on_protocol_close(completed)
        self._shops.interrupt()
        self._operations.interrupt(transient=True)
        self._last = connection
        self._invalidate_pc_scope()
        self._active = self._view = None
        self._dirty = False
        self._version += 1

    def _promote_standby(self):
        if self._active is None:
            for conn in reversed(self._connections.values()):
                if conn.standby is not None and not conn.superseded:
                    frame, conn.standby = conn.standby, None
                    active = self._bind(conn, frame, takeover=True)
                    if active is not None:
                        active.apply_scope(frame)
                        return

    def take_closed(self) -> tuple:
        """Drain final samples, including a final frame and FIN in the same packet."""
        closed = tuple(self._closed)
        self._closed.clear()
        return closed

    def drop(self, flow: Flow) -> bool:
        """Forget one vanished socket, closing its report if it owned the match."""
        conn = self._connections.pop(flow, None)
        if conn is None:
            return False
        was_active = conn is self._active
        self._disconnect(conn, 'socket_closed')
        if was_active:
            self._promote_standby()
        return was_active

    def offer(self, flow: Flow, segment: Segment, now: float) -> bool:
        """True if the desktop view changed. ACKs and unrelated sockets stay silent."""
        direction = flow.direction(segment)
        if direction is None:
            return False
        version = self._version
        conn = self._connections.get(flow)
        if conn and segment.syn:
            prior = conn.initial_syn.get(direction)
            if prior == segment.sequence:
                # TCP Fast Open may repeat payload along with the same handshake.
                segment = replace(segment, sequence=(prior + 1) & 0xffffffff, flags=segment.flags & ~2)
            elif prior is not None or not segment.flags & 16 or conn.has_verified_scope:
                self._disconnect(conn, 'connection_restarted')
                del self._connections[flow]
                conn = None
        if conn is None:
            if not segment.payload and not segment.syn:
                return version != self._version
            if len(self._connections) >= 8:
                oldest = next(key for key, value in self._connections.items()
                              if value is not self._active and value is not self._suspended)
                del self._connections[oldest]
            conn = self._connections[flow] = _OwnedConnection(self, flow)
        if segment.syn:
            conn.initial_syn[direction] = segment.sequence
        if conn.renew_gap_wait:
            # Both directions may have queued segments from before ownership
            # verification paused. Give the released batch one reorder interval.
            for stream in conn._streams.values():
                stream.resume_gap_wait(now)
            conn.renew_gap_wait = False
        if segment.flags & 5:
            end = segment.sequence + segment.syn + len(segment.payload)
            if conn._streams[direction].sequence_offset(end) < 0:
                # This close belongs before data already accepted in this TCP epoch.
                segment = replace(segment, flags=segment.flags & ~5)
        self._connections.move_to_end(flow)
        # The arriving segment can fill a pending hole even after a long quiet
        # interval. Offer it before deciding that the missing bytes are lost.
        conn.packet(segment, False, now)
        if segment.flags & 5:
            self._disconnect(self._connections.pop(flow), 'tcp_reset' if segment.flags & 4 else 'tcp_close')
            self._promote_standby()
        else:
            self._connections[flow].expire(now)
        if self._message_rate is not None and self._active is not None and not self._active.has_verified_scope:
            self._message_rate.disconnect()
        return version != self._version

    def _advanced(self, event):
        if self._active is None:
            return True
        scope = self._active.scope
        if event['round'] != scope.round:
            return event['round'] > scope.round or (event['round'], event['phase']) == (0, 8)
        prior, current = _PHASE_ORDER.get(scope.phase), _PHASE_ORDER.get(event['phase'])
        return prior is not None and current is not None and current > prior

    def _same_roster(self, event, *, continuous) -> bool | None:
        """Return None when an incomplete roster neither proves nor contradicts a match."""
        if any(seat in self._accounts and digest != self._accounts[seat]
               for seat, digest in event['roster_accounts']):
            return False
        fingerprint = event.get('roster_fingerprint')
        if fingerprint and self._fingerprint:
            if fingerprint == self._fingerprint:
                return True
            return None
        if self._fingerprint and not continuous:
            return None
        names = event['player_names']
        if any(name and self._names.get(seat) and name != self._names[seat] for seat, name in names.items()):
            return False
        if names.keys() == self._names.keys() and (continuous or (
                names == self._names and all(names.values()) and len(set(names.values())) == len(names))):
            return True
        return None

    def _handoff(self, previous, incoming):
        self._disconnect(self._active, 'connection_handoff')
        old_flow = previous.flow
        if old_flow != incoming.flow and self._connections.get(old_flow) is previous:
            retired = _OwnedConnection(self, old_flow)
            retired.superseded = True
            self._connections[old_flow] = retired
        previous.rebind(incoming)
        self._connections[incoming.flow] = previous
        self._active = previous
        return previous

    def _bind(self, conn, frame, *, takeover=False):
        event = frame.event
        conn.standby = None
        continuous = conn is self._active or conn is self._suspended
        if conn is self._suspended:
            self._suspended = None
        identity = event['identity']
        if identity in self._retired or not event['seats'].issubset(event['player_names']):
            conn.pending_boss.clear()
            self._disconnect(conn, 'identity_mismatch')
            return None
        previous = self._active or self._last
        same = (previous is not None and identity == self._identity
                and self._same_roster(event, continuous=continuous))
        if same is None:
            self._disconnect(conn, 'roster_unverified')
            return None
        if (same and (previous.scope.phase == 8 or (self._last_sample or {}).get('finished'))
                and not self._terminal_scene(event)):
            return None
        if same and conn is not self._active:
            old_phase = _PHASE_ORDER.get(previous.scope.phase)
            phase = _PHASE_ORDER.get(event['phase'])
            stale_phase = (event['round'] == self._last_round and old_phase is not None
                           and phase is not None and phase < old_phase)
            if ((event['round'] < self._last_round or stale_phase)
                    and (event['round'], event['phase']) != (0, 8)):
                conn.standby = frame
                return None
            if self._active is not None and not takeover and not self._advanced(event):
                conn.standby = frame
                return None
            if continuous:
                conn.resume_transport()
                self._active = conn
            else:
                conn = self._handoff(previous, conn)
        elif not same:
            if previous and previous is not conn and self._active and identity == self._identity:
                conn.pending_boss.clear()
                return None
            if self._identity and identity != self._identity:
                self._retired.append(self._identity)
            self._disconnect(self._active, 'match_changed')
            mode, stage, seed, seat = identity
            saved = None
            if self._resume_report and previous is None and event['round'] > 0:
                saved = self._resume_report(identity, event['player_names'], event['round'])
            session = saved['captureSessionId'] if saved else uuid4().hex
            conn.begin_match(MatchScope(session, mode, stage, event['round'], event['phase'], seat, stage_seed=seed))
            self._active, self._identity = conn, identity
            self._history, self._operations, self._forecast = BattleReportHistory(), LocalOperations(), EnemyForecast()
            self._continued_sessions = (saved['capture'].get('continuedSessions', []) if saved else [])
            if saved:
                self._history.set_resume(saved)
                self._operations.resume(session, saved, stage, seed)
                self._shops.resume(session, saved, stage, seed, seat=seat)
            self._view, self._last_round = None, 0
            self._had_pc_scene = False
        self._last = self._suspended = None
        self._last_sample = None
        self._fingerprint = event.get('roster_fingerprint') or (self._fingerprint if same else None)
        self._accounts = {**(self._accounts if same else {}), **dict(event['roster_accounts'])}
        self._names = {seat: name or (self._names.get(seat, '') if same else '')
                       for seat, name in event['player_names'].items()}
        self._bands = event['player_bands']
        self._bosses = {'bossId': event['boss'], 'hiddenBossId': event['hidden']}
        for number, totals in conn.pending_boss.confirm(event):
            conn._merge_boss_totals(number, totals)
        return conn

    def _terminal_scene(self, event):
        return event['phase'] == 8 and event['round'] in (0, self._last_round)

    def _scope(self, conn, event):
        identity = event.get('identity')
        if conn is not self._active:
            return False
        scope = conn.scope
        number, phase = event['round'], event['phase']
        if scope.phase == 8 and not self._terminal_scene(event) and conn.has_verified_scope:
            return False
        if not event['seats'].issubset(self._names) or (identity is None and scope.seat not in event['seats']):
            self._disconnect(conn, 'seat_mismatch')
            return False
        if number < scope.round and not (number == 0 and phase == 8):
            # A numbered Boss result sometimes follows the next preparation.
            if number == scope.round - 1 and phase in (7, 8):
                return True
            self._disconnect(conn, 'round_regressed')
            return False
        if (number, phase) != (scope.round, scope.phase):
            self._invalidate_pc_scope()
            conn.synchronize(MatchScope(scope.session, scope.mode, scope.stage, number, phase,
                                        scope.seat, stage_seed=scope.stage_seed))
        if number:
            self._last_round = number
        catalog = load_garrison_catalog()
        strategies = catalog.get('strategyNames', {}) if scope.stage.startswith(catalog.get('activity', '') + '_') else {}
        self._players = {seat: {'seat': seat, 'name': name, 'bandId': self._bands.get(seat),
                                'strategyName': strategies.get(self._bands.get(seat))}
                         for seat, name in self._names.items()}
        self._update_players(event['scene_players'])
        self._preview = event.get('scene_preview')
        return True

    def _update_players(self, updates) -> bool:
        changed = False
        for row in updates:
            state = row['gameStateCode']
            prior = self._players[row['seat']]
            player = {**prior, **row, 'ready': state == 3 if state in (2, 3) else None,
                      'connection': CONNECTION_LABELS.get(row['connectionCode'])}
            if player != prior:
                self._players[row['seat']] = player
                changed = True
        return changed

    def _applied(self, event):
        kind = event['kind']
        if self._message_rate is not None:
            self._message_rate.observe(self._active.scope.phase, complete=not event.get('scene_report_error'))
        if kind == 'preparation_pieces' and event['seat'] != self._active.scope.seat:
            return
        if kind in ('boss_uplink', 'boss_rank') and not any(step['rows'] for step in event['steps']):
            return
        if kind == 'player_update':
            if not event['players'] or any(row['seat'] not in self._players for row in event['players']):
                return
            if not self._update_players(event['players']):
                return
        self._version += 1
        self._dirty = True
        # Capture every phase and inventory revision, even between desktop polls.
        if kind in ('scope', 'preparation_pieces', 'opening', 'player_update'):
            self._project()

    def last_business(self):
        return self._last_sample or self.snapshot()

    def verified_evidence(self):
        conn = self._active
        if conn is None or not conn.has_verified_scope:
            return None
        return self._protocol_evidence(conn, 'connected')

    def _protocol_evidence(self, conn, status):
        if not self._accounts or self._accounts.keys() != self._names.keys():
            return None
        accounts = tuple(sorted((seat, digest.hex()) for seat, digest in self._accounts.items()))
        return self._version, conn.scope, accounts, self._preview, conn.snapshot(status)

    def _project(self):
        conn = self._active
        scope = conn.scope
        protocol = conn.snapshot('connected')
        inv = protocol.get('preparationInventory')
        shop = protocol.get('preparationShop')
        value = {
            'status': 'active', 'captureSessionId': scope.session, 'selfSeat': scope.seat,
            'observedSeatCode': scope.seat, 'round': self._last_round if scope.phase == 8 else scope.round,
            'phase': scope.phase,
            'phaseLabel': PHASE_LABELS[scope.phase], 'stageId': scope.stage, 'modeId': scope.mode,
            'stageSeed': scope.stage_seed, 'players': list(self._players.values()),
            'enemyForecast': {**self._bosses, 'items': self._preview or ()},
        }
        if self._preview is not None:
            value['enemyPreview'] = [row for row in self._preview if row['round'] == scope.round]
        if inv is not None or shop is not None:
            _project_preparation(value, inv, shop, protocol['squad_names'])
        self._refresh_counts.observe(scope.session, value, sequence_only=True)
        if self._pc_scene.sample is not None and not self.pc_scene_current:
            self._pc_scene.clear()
        domains = self._pc_scene.project(value)
        shop_row = self._shops.observe(scope.session, value)
        if value.get('phase') in COMBAT_PHASES:
            # A reconnect can start in combat, before the renderer has ever seen preparation.
            previous = self._shops.last_row(scope.session, scope.round, scope.seat)
            if previous is not None:
                value['lastPreparation'] = previous
        value['enemyPlan'] = self._forecast.observe(scope.session, value, protocol.get('opening'))
        value['records'] = self._operations.observe(scope.session, value, protocol.get('inventoryChanges', ()),
                                                     inv if value.get('preparationInventory') is not None else None,
                                                     shop_row=shop_row if 'shop' in domains else None)
        value['recordsVersion'] = self._operations.version
        report = self._history.observe(scope.session, value, protocol=protocol, seed=scope.stage_seed)
        if report:
            report['capture']['source'] = 'host_protocol'
            if self._continued_sessions:
                report['capture']['continuedSessions'] = self._continued_sessions
            if self._had_pc_scene:
                report['capture']['pcSceneObserved'] = True
        if self._pc_scene.sample is not None:
            value['players'] = [{k: item for k, item in p.items() if k != 'gameFinished'} for p in value['players']]
        value['betaReport'] = report
        value['fieldStates'] = scene_field_states(value, has_frame_evidence=bool(domains))
        for key in domains:
            value['fieldStates'][key].update(source='pc_scene', observedAt=self._pc_scene.observed_at)
        value['meta'] = {'collectionState': 'current', 'reason': None, 'code': None, 'sourceFrame': None,
                         'observedAt': datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
                         'source': 'host_protocol'}
        self._view = value
        self._dirty = False

    @property
    def pc_scene_current(self) -> bool:
        return self._pc_scene.sample is not None and monotonic() < self._pc_scene.deadline

    @property
    def pc_scene_scope(self):
        """Identify the verified match without projecting a report on every incoming packet."""
        conn = self._active
        if conn is not None and conn.has_verified_scope:
            return self._pc_scene_epoch, conn.scope
        return None

    def _invalidate_pc_scope(self) -> None:
        self._pc_scene_epoch += 1
        self._pc_scene.clear()
        self._pc_scene.frames.scope = None

    def apply_pc_scene(self, sample: dict | None) -> bool:
        """Take one completed local observation, or withdraw its current fields."""
        conn = self._active
        if conn is None and sample is not None:
            candidates = []
            now = monotonic()
            for candidate in self._connections.values():
                pending = candidate.rejoin_frame
                if candidate.superseded or not pending or now - pending[0] > 8:
                    continue
                verified = confirm_pc_scene(pending[1], sample)
                if verified:
                    candidates.append((candidate, verified))
            if len(candidates) == 1:
                candidate, verified = candidates[0]
                candidate.rejoin_frame = None
                conn = self._bind(candidate, verified)
                if conn:
                    conn._ever_midstream = True
                    conn.apply_scope(verified)
        if self._evidence_only:
            return conn is not None and conn.has_verified_scope
        scope = conn.scope if conn is not None and conn.has_verified_scope else None
        observed = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
        if not self._pc_scene.receive(scope, sample, observed):
            return False
        self._had_pc_scene |= self.pc_scene_current
        self._version += 1
        if scope is not None:
            self._project()
        return True

    def snapshot(self) -> dict | None:
        if self._pc_scene.sample is not None and not self.pc_scene_current:
            self.apply_pc_scene(None)
        if self._dirty:
            self._project()
        return self._view


def _project_preparation(value, inv, shop, squad):
    """Keep instance and template identities distinct. Match variable slots by seat."""
    catalog = operation_catalog()
    group = catalog.get('modes', {}).get(value['modeId'])
    templates = catalog.get(group, {}).get('templates', {}) if value['stageId'].startswith(
        catalog.get('activity', '') + '_') else {}
    slots = {chess: char for seat, chess, char in squad if seat == value['selfSeat']}
    if inv is not None:
        value['preparationInventory'] = {k: v for k, v in inv.items() if k not in ('pieces', 'offers', 'purchaseResult')}
    if inv is not None and 'board' in inv:
        lineup = []
        for piece in inv['board']:
            chess = templates.get(str(piece['templateId']))
            lineup.append({**piece, 'chessId': chess, 'characterId': slots.get(chess), 'onBoard': True,
                           'position': {'x': piece['x'], 'y': piece['y'], 'directionCode': piece['direction']}})
        value['lineup'] = lineup
    if shop is not None:
        freeze_states = {offer['frozen'] for offer in shop['offers']}
        value['shop'] = {'level': shop['shopLevel'], 'goodsType': shop['goodsType'], 'refreshSeq': shop['refreshSeq'],
                         'round': shop['round'], 'phase': shop['phase'], 'seat': shop['seat'], 'observedAt': shop['observedAt'],
                         'specialRefresh': shop['specialRefresh'], 'freeRefreshRemaining': None, 'coin': None,
                         'frozen': bool(next(iter(freeze_states))) if len(freeze_states) == 1 else None,
                         'items': [{**offer, 'isFrozen': bool(offer['frozen']),
                                    'chessId': templates.get(str(offer['templateId']), '')}
                                   for offer in shop['offers']],
                         'characterIdentities': {chess: {'characterId': char} for chess, char in slots.items()}}
        decorate_shop(value, load_garrison_catalog())
