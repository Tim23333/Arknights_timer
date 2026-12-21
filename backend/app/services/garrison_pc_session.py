"""Project verified PC scene samples into the existing garrison workspace."""

import json
import re
from collections import Counter
from hashlib import sha256
from math import isfinite
from uuid import uuid4

from core.emulator.enemy_health.enemy_db import load_enemy_db

from .garrison_events import COMBAT_PHASES, PREPARATION_PHASES, CombatFrames, source_frame
from .garrison_forecast import EnemyForecast
from .garrison_operations import LocalOperations
from .garrison_report import BattleReportHistory
from .garrison_scene_contract import CONNECTION_LABELS, PHASE_LABELS, PHASE_ORDER, scene_field_states
from .garrison_scene_projection import apply_formation, attach_preview_details
from .garrison_shop import RefreshCounts, decorate_shop, load_garrison_catalog
from .garrison_shop_history import ShopHistory
from .garrison_source_resolver import SourceResolver
from .garrison_evidence import EvidenceJournal
from .garrison_round_integrity import annotate_report
from ..contracts import garrison_evidence_contract
from .garrison_source_resolver import fingerprint


_DIGEST = re.compile(r'[0-9a-f]{64}')
_PAST_FRAME_FIELDS = frozenset({'battleClock', 'battleEnemies', 'chessState', 'map', 'lineup', 'preparationLineup'})
_SCOPE_FIELDS = ('captureSessionId', 'round', 'phase', 'selfSeat', 'observedSeatCode')
_PUBLIC_SCENE_FIELDS = (
    'stageId', 'modeId', 'stageSeed', 'round', 'phase', 'selfSeat', 'observedSeatCode', 'shop', 'players', 'lineup',
    'battleClock', 'map', 'chessState', 'battleEnemies', 'enemyForecast', 'enemyPreview', 'previewUnits', 'reportEvidence',
)
_SEATS = range(1, 5)
_EVIDENCE_CONTRACT = garrison_evidence_contract()


def _public_report_evidence(value):
    # These two fields contain live addresses. Only their equality/revision
    # evidence belongs on disk; the game-owned pointers must never be replayed.
    result = {key: item for key, item in value.items() if not key.startswith('_') and key != 'syncHelpVersion'}
    if version := value.get('syncHelpVersion'):
        # Preserve the original tuple representation when a scene arrives over MessagePack.
        result['syncHelpIdentity'] = sha256(repr(tuple(version[:2])).encode('ascii')).hexdigest()
        result['syncHelpRevision'] = version[2]
    return result


def _match_keys(sample: dict, owner_token: tuple[int, float]) -> tuple[str, str | None] | None:
    """The roster, seed and OS process epoch keep a desktop restart scoped to one game."""
    stage, mode, seed, own = (sample.get(key) for key in ('stageId', 'modeId', 'stageSeed', 'selfSeat'))
    if (not isinstance(stage, str) or not stage or not isinstance(mode, str) or not mode
            or type(seed) is not int or type(own) is not int or own not in _SEATS):
        return None
    pid, started_at = owner_token
    if type(pid) is not int or pid <= 0 or not isfinite(started_at) or started_at <= 0:
        return None
    roster = sample.get('players')
    if not isinstance(roster, list) or not 1 <= len(roster) <= len(_SEATS):
        return None
    accounts = {}
    for player in roster:
        if not isinstance(player, dict):
            return None
        seat, account = player.get('seat'), player.get('_accountDigest')
        if (type(seat) is not int or seat not in _SEATS or seat in accounts
                or not isinstance(account, str) or not _DIGEST.fullmatch(account) or account in accounts.values()):
            return None
        accounts[seat] = account
    if own not in accounts:
        return None
    identity = ('pc-garrison-v1', pid, float(started_at).hex(), stage, mode, seed, own, sorted(accounts.items()))
    base = sha256(json.dumps(identity, separators=(',', ':')).encode('utf-8')).hexdigest()
    server = sample.get('_serverMatchDigest')
    server_key = None
    if isinstance(server, str) and _DIGEST.fullmatch(server):
        server_key = sha256(f'{base}:{server}'.encode('ascii')).hexdigest()
    return base, server_key


class PcMemorySession:
    """Own one active match and its last verified snapshot; the transport serializes callers."""

    def __init__(self, *, resume_report=None, shop_history: ShopHistory | None = None, work_budget=None, diagnostic=None) -> None:
        self._work_budget = work_budget
        self._diagnostic = diagnostic
        self._resume_report = resume_report
        self._shops = shop_history if shop_history is not None else ShopHistory()
        self._names = None
        self._view: dict | None = None
        self._last: dict | None = None
        self._closed: list[dict] = []
        self._key: str | None = None
        self._server_key: str | None = None
        self._session = ''
        self._number = 0
        self._ordered_phase: int | None = None
        self._terminal = False
        self._retained_shop_state: tuple[dict, ...] = ()
        self._previous_history: BattleReportHistory | None = None
        self._previous_journal = None
        self._previous_forecast = None
        self._opening_forecast = None

    def close(self):
        if hasattr(self, '_forecast'):
            self._forecast.close()
        if self._opening_forecast:
            self._opening_forecast[1].close()
            self._opening_forecast = None

    def archive_report(self, report: dict) -> dict:
        if report.get('captureSessionId') == self._session:
            result = {**self._report.archive_report(report), **self._journal.checkpoint()}
            if forecast := self._forecast.checkpoint():
                result['forecastCheckpoint'] = forecast
            return result
        if self._previous_history:
            saved = self._previous_history.archive_report(report)
            self._previous_history = None
            journal, self._previous_journal = self._previous_journal, None
            if self._previous_forecast:
                saved['forecastCheckpoint'] = self._previous_forecast
                self._previous_forecast = None
            return {**saved, **journal.checkpoint()} if journal else saved
        return report

    def snapshot(self) -> dict | None:
        return self._view

    def forecast_revision(self):
        return (self._session, self._forecast.revision) if self._session else None

    def persistence_view(self):
        if not self._last or not self._last.get('betaReport'):
            return None
        report = self._last['betaReport']
        state = self._journal.state()
        if report.get('evidenceState') == state:
            return None
        view = {**self._last, 'betaReport': {**report, 'evidenceState': state}}
        self._last = view
        if self._view is not None:
            self._view = view
        return view

    def refresh_closed_protocol(self, sample, owner, wire) -> dict | None:
        """Merge a closed connection's report without advancing any scene fields."""
        identity = _match_keys(sample, owner)
        if (self._last is None or identity is None or identity[0] != self._key
                or identity[1] is not None and identity[1] != self._server_key
                or not wire.matches(sample, owner)):
            return None
        report = self._last.get('betaReport')
        if not report:
            return None
        evidence = self._protocol_report(wire, self._number)
        seats = frozenset(row['seat'] for row in sample['players'])
        updated = self._report.refresh_protocol(report, evidence, self._last.get('enemyPlan'), pc_seats=seats)
        updated = annotate_report(updated, seats, self._journal.state())
        if updated == report:
            return self._last
        view = {**self._last, 'betaReport': updated}
        if self._view is not None:
            self._view = view
        self._last = view
        return view

    def _protocol_report(self, wire, number):
        self._retain_protocol(wire, number)
        return {**(wire.protocol or {}), 'session': self._session, 'capture': (wire.protocol or {}).get('capture', {}),
                'rounds': {n: row for n, row in wire.rounds.items() if n <= number}}

    def _retain_protocol(self, wire, number):
        for round_id, row in wire.rounds.items():
            if round_id > number:
                continue
            for field, value in row.items():
                # Token self-finish data is archived in the bounded report
                # supplement, so it cannot exhaust ordinary journal capacity.
                if _EVIDENCE_CONTRACT['x-protocol-round-routes'].get(field) != 'evidence':
                    continue
                key = round_id, field
                prior = self._protocol_versions.get(key)
                if prior == value:
                    continue
                if field == 'boss_uplink_rows' and isinstance(value, (list, tuple)):
                    # Each new prefix is a delta, not another serialized copy of
                    # every hit already journalled for this Boss round.
                    start = len(prior) if prior is not None and value[:len(prior)] == prior else 0
                    delta = value[start:]
                    accepted = not delta or self._journal.record(
                        round_id, f'{field}.{fingerprint(delta)}', 'protocol', delta, wire.observed_at)
                else:
                    accepted = self._journal.record(round_id, field, 'protocol', value, wire.observed_at)
                if accepted:
                    self._protocol_versions[key] = value

    def _supplement_scene(self, value, wire):
        if wire is None or wire.closed or not wire.business or (wire.scope.round, wire.scope.phase) != (value['round'], value['phase']):
            return {}
        states = {}
        business = wire.business
        for field, route in _EVIDENCE_CONTRACT['x-scene-routes'].items():
            incoming = business.get(field)
            if incoming is None or field == 'enemyPreview':
                continue
            if value.get(field) is None:
                value[field] = incoming
                states[field] = {'collectionState': 'current', 'source': 'protocol',
                                 'sourceFrame': None, 'observedAt': wire.observed_at}
            elif route == 'per-seat':
                protocol = {row['seat']: row for row in incoming}
                value[field] = [{**protocol.get(row['seat'], {}), **row} for row in value[field]]
            elif route == 'per-refresh':
                native = value[field]
                if all(native.get(key) is not None and native[key] == incoming.get(key)
                       for key in ('refreshSeq', 'goodsType')):
                    value[field] = {**incoming, **{k: v for k, v in native.items() if v is not None}}
        return states

    def retain_enemy_projection(self, view: dict) -> None:
        """Keep the merged branch for transitions and the next scoped last-known snapshot."""
        self._last = self._view = view

    def drain_closed(self) -> tuple[dict, ...]:
        closed = tuple(self._closed)
        self._closed.clear()
        return closed

    def interrupt(self) -> dict | None:
        if self._view is not None:
            self._operations.interrupt(transient=True)
            self._retained_shop_state = self._shops.resume_state(self._session)
            self._shops.interrupt()
            self._counts.lose_economy_evidence()
        view, self._view = self._view, None
        return view

    def _start(self, key: str, server_key: str | None, sample: dict, number: int) -> None:
        self._previous_history = None
        self._previous_journal = None
        self._previous_forecast = None
        if hasattr(self, '_journal'):
            self._journal.retire()
            self._resolver.close()
        if self._last is not None and not self._terminal:
            self._closed.append(self._last)
            self._previous_history = self._report
            self._previous_journal = self._journal
            self._previous_forecast = self._forecast.checkpoint()
        if hasattr(self, '_forecast'):
            self._forecast.close()
        self._session = uuid4().hex
        self._key, self._server_key = key, server_key
        self._view = self._last = None
        self._terminal = False
        self._number = 0
        self._ordered_phase = None
        self._retained_shop_state = ()
        self._forecast = EnemyForecast(self._enemy_name)
        opening, self._opening_forecast = self._opening_forecast, None
        if opening:
            if opening[0] == (key, server_key):
                self._forecast = opening[1]
                self._forecast.bind(self._session)
            else:
                opening[1].close()
        self._protocol_preview = None
        self._frames = CombatFrames()
        self._counts = RefreshCounts()
        self._operations = LocalOperations()
        self._report = BattleReportHistory()
        self._protocol_versions = {}
        self._catalog = load_garrison_catalog()
        stage, seed, seat = (sample[field] for field in ('stageId', 'stageSeed', 'selfSeat'))
        saved = self._resume_report(key, number, server_key) if self._resume_report and number > 0 else None
        capture = (saved or {}).get('capture') or {}
        saved_round = capture.get('round')
        saved_server = capture.get('serverMatchKey')
        restored = False
        if (saved and capture.get('memoryMatchKey') == key and capture.get('stageId') == stage
                and capture.get('stageSeed') == seed and capture.get('self') == seat
                and type(saved_round) is int and 1 <= saved_round <= number
                and (not server_key or not saved_server or server_key == saved_server)
                and not (saved.get('archive') or {}).get('finished')):
            self._session = saved['captureSessionId']
            self._server_key = server_key or saved_server
            self._number = saved_round
            saved_phase = capture.get('pcScenePhase')
            self._ordered_phase = saved_phase if type(saved_phase) is int else None
            self._report.set_resume(saved)
            restored = True
            self._counts.restore(self._session, capture.get('shopRefreshCounts'))
            self._operations.resume(self._session, saved, stage, seed)
            self._shops.resume(self._session, saved, stage, seed, seat=seat)
        self._journal = EvidenceJournal(self._session, budget=self._work_budget)
        self._resolver = SourceResolver(match=self._session, journal=self._journal, diagnostic=self._diagnostic)
        self._report.resolver = self._resolver
        if restored:
            self._journal.restore(saved.get('evidenceState', {}))
            self._resolver.restore_origins(saved)
        self._forecast.configure_pc(checkpoint=saved.get('forecastCheckpoint') if restored else None,
                                    diagnostic=self._diagnostic, budget=getattr(self._work_budget, 'parent', None))

    def update(self, snapshot: dict, observed_at: str, owner_token: tuple[int, float], *, wire=None) -> dict | None:
        identity = _match_keys(snapshot, owner_token)
        number, phase, observed = (snapshot.get(key) for key in ('round', 'phase', 'observedSeatCode'))
        if (identity is None or type(number) is not int or not 0 <= number <= 99 or type(phase) is not int
                or phase not in PHASE_LABELS or type(observed) is not int or not -1 <= observed <= 8):
            return None
        key, server_key = identity
        if wire is not None and not wire.matches(snapshot, owner_token):
            wire = None
        new_match = key != self._key or bool(server_key and self._server_key and server_key != self._server_key)
        if phase == 8 and not number:
            settlement = (snapshot.get('reportEvidence') or {}).get('settlement') or {}
            witnessed_round = settlement.get('round')
            number = witnessed_round if type(witnessed_round) is int and 1 <= witnessed_round <= 99 else 0
            if not number and not new_match:
                number = self._number
        if not number:
            if new_match and phase in (0, 1) and (snapshot.get('enemyForecast') or wire):
                pregame = {field: snapshot[field] for field in (
                    'stageId', 'modeId', 'selfSeat', 'observedSeatCode', 'phase', 'round', 'enemyForecast')
                    if field in snapshot}
                if self._opening_forecast and self._opening_forecast[0] != identity:
                    self._opening_forecast[1].close()
                    self._opening_forecast = None
                if self._opening_forecast is None:
                    forecast = EnemyForecast(self._enemy_name)
                    forecast.configure_pc(budget=getattr(self._work_budget, 'parent', None))
                    self._opening_forecast = identity, forecast
                self._opening_forecast[1].observe(key, pregame, wire.opening if wire else None,
                                                   wire=wire, observed_at=observed_at)
            return None
        if new_match:
            self._start(key, server_key, snapshot, number)
        order = PHASE_ORDER.get(phase)
        previous_order = PHASE_ORDER.get(self._ordered_phase)
        stale_phase = number == self._number and order is not None and previous_order is not None and order < previous_order
        if number < self._number or stale_phase or (self._terminal and phase not in (7, 8)):
            return None
        self._resolver.observed_at = observed_at
        self._resolver.source_frame = source_frame(snapshot.get('battleClock'))
        if snapshot.get('reportEvidence'):
            # Preserve enabled ordinary AND Token evidence before the report
            # builder consumes its private input. No game pointers are stored.
            self._journal.record(number, 'reportEvidence', 'memory',
                                 _public_report_evidence(snapshot['reportEvidence']), observed_at, self._resolver.source_frame)
        transitions = snapshot.get('_reportTransitions', ())
        if not isinstance(transitions, (list, tuple)):
            transitions = ()
        verified = []
        for prior in transitions:
            if not isinstance(prior, dict) or _match_keys(prior, owner_token) != identity:
                continue
            prior_round, prior_phase = prior.get('round'), prior.get('phase')
            if (type(prior_round) is not int or not 1 <= prior_round <= number
                    or type(prior_phase) is not int or prior_phase not in (4, 5, 7) or prior_round < self._number
                    or not isinstance(prior.get('reportEvidence'), dict)
                    or prior_round == self._number and previous_order is not None
                    and PHASE_ORDER[prior_phase] < previous_order
                    or prior_round == number and order is not None and PHASE_ORDER[prior_phase] > order):
                continue
            verified.append(prior)
        # A self-battle tail can be queued after assist evidence. Apply the
        # verified transactions in game order without publishing an older scene.
        for prior in sorted(verified, key=lambda row: (row['round'], row['phase'])):
            seats = frozenset(p['seat'] for p in prior['players'])
            self._journal.record(prior['round'], 'reportEvidence', 'memory',
                                 _public_report_evidence(prior['reportEvidence']), observed_at, None)
            self._report.observe(self._session, dict(prior), seed=prior['stageSeed'], pc_seats=seats)
        if order is not None:
            self._ordered_phase = phase
        elif number != self._number:
            self._ordered_phase = None
        if server_key:
            self._server_key = server_key
        if self._view is None and self._retained_shop_state:
            stage, seed, seat = (snapshot[field] for field in ('stageId', 'stageSeed', 'selfSeat'))
            if self._shops.session != self._session:
                self._shops.resume(self._session, {
                    'captureSessionId': self._session, 'capture': {'stageId': stage, 'stageSeed': seed},
                    '_shopResumeRows': self._retained_shop_state,
                    '_shopSourceSession': self._session,
                }, stage, seed, seat=seat)
            self._retained_shop_state = ()

        value = {field: snapshot[field] for field in _PUBLIC_SCENE_FIELDS if field in snapshot}
        value.update(status='active', captureSessionId=self._session, round=number, phaseLabel=PHASE_LABELS[phase])
        self._project_fields(value, observed_at)
        memory_preview = value.get('enemyPreview')
        supplementary_states = self._supplement_scene(value, wire)
        preview_at = None
        preview_held = False
        local_view = observed == value['selfSeat'] or (
            observed == -1 and value['modeId'].startswith(('mode_single_', 'mode_training_')))
        if self._protocol_preview is not None and self._protocol_preview[:2] != (number, phase):
            self._protocol_preview = None
        if (wire is not None and wire.preview and (wire.scope.round, wire.scope.phase) == (number, phase)
                and local_view and self._apply_protocol_preview(value, wire.preview)):
            preview_at = wire.observed_at
            self._protocol_preview = number, phase, wire.preview, preview_at
        elif local_view and self._protocol_preview is not None:
            _, _, prior_preview, preview_at = self._protocol_preview
            preview_held = self._apply_protocol_preview(value, prior_preview)
        value['enemyPlan'] = self._forecast.observe(self._session, {**value, '_memoryPreview': memory_preview},
                                                    wire.opening if wire else None, wire=wire, observed_at=observed_at)
        value.pop('enemyForecast', None)
        shelf = self._shops.observe(self._session, value)
        if phase in COMBAT_PHASES:
            saved = self._shops.last_row(self._session, number, value['selfSeat'])
            if saved is not None:
                value['lastPreparation'] = saved
        current_protocol = (wire.protocol or {}) if wire and not wire.closed and (wire.scope.round, wire.scope.phase) == (number, phase) else {}
        value['records'] = self._operations.observe(self._session, value, current_protocol.get('inventoryChanges', ()),
            current_protocol.get('preparationInventory') if value.get('preparationInventory') is not None else None, shop_row=shelf)
        value['recordsVersion'] = self._operations.version
        evidence = self._protocol_report(wire, number) if wire else None
        seats = frozenset(player['seat'] for player in value['players'])
        report = self._report.observe(self._session, value, protocol=evidence, seed=snapshot['stageSeed'], pc_seats=seats)
        if report is not None:
            report['capture'].update(memoryMatchKey=key, target='pc', captureMode='enhanced', transport='pc_memory')
            if self._ordered_phase is not None:
                report['capture']['pcScenePhase'] = self._ordered_phase
            if self._server_key:
                report['capture']['serverMatchKey'] = self._server_key
            if counters := self._counts.checkpoint():
                report['capture']['shopRefreshCounts'] = counters
            value['betaReport'] = annotate_report(report, seats, self._journal.state())
        value['players'] = [{k: v for k, v in player.items() if k != 'gameFinished'} for player in value['players']]
        self._field_states(value, observed_at)
        value['fieldStates'].update(supplementary_states)
        if preview_at:
            value['fieldStates']['enemyPreview'].update(source='protocol', observedAt=preview_at)
            if preview_held:
                value['fieldStates']['enemyPreview']['collectionState'] = 'last_known'

        finished = self._terminal or phase == 8 or (report is not None and (report.get('settlement') or {}).get('terminal') is True)
        if finished:
            value['finished'] = True
            if report is not None and (not self._terminal or report != (self._last or {}).get('betaReport')):
                self._closed.append(value)
        self._number = number
        self._terminal = finished
        self._view = self._last = value
        return value

    def update_protocol(self, wire, owner):
        """Independently verified protocol output can advance without a memory sample."""
        if wire is None or wire.owner != owner or not wire.business:
            return None
        scope = wire.scope
        business = wire.business
        number = business.get('round')
        accounts = dict(wire.accounts)
        sample = {**business, 'players': [{**player, '_accountDigest': accounts.get(player['seat'])}
                                          for player in business.get('players', ())]}
        identity = _match_keys(sample, owner)
        if (identity is None or not wire.matches(sample, owner) or business.get('captureSessionId') != scope.session
                or business.get('phase') != scope.phase or type(number) is not int or not 1 <= number <= 99
                or scope.round != number and not (scope.phase == 8 and scope.round == 0)):
            return None
        if identity[0] != self._key or identity[1] and self._server_key and identity[1] != self._server_key:
            self._start(*identity, sample, number)
        if number < self._number:
            return None
        self._resolver.observed_at, self._resolver.source_frame = wire.observed_at, None
        value = {**business, 'captureSessionId': self._session}
        value['enemyPlan'] = self._forecast.observe(self._session, value, wire.opening, protocol_scene=True, wire=wire)
        seats = frozenset(accounts)
        report = self._report.observe(self._session, value, protocol=self._protocol_report(wire, number),
                                      seed=scope.stage_seed, pc_seats=seats)
        if report:
            report['capture'].update(memoryMatchKey=self._key, target='pc', captureMode='enhanced',
                                     source='host_protocol', transport='host_protocol', wireSession=scope.session)
            value['betaReport'] = annotate_report(report, seats, self._journal.state())
        states = {key: {**state, 'source': 'protocol', 'observedAt': wire.observed_at}
                  for key, state in business.get('fieldStates', {}).items()}
        previous = self._last or {}
        same_scope = all(value.get(key) == previous.get(key) for key in _SCOPE_FIELDS)
        if same_scope:
            for key, state in previous.get('fieldStates', {}).items():
                if key not in value and previous.get(key) is not None:
                    value[key] = previous[key]
                    states[key] = {**state, 'collectionState': 'last_known'}
        value.update(fieldStates=states, meta={**business['meta'], 'source': 'host_protocol',
                     'target': 'pc', 'captureMode': 'enhanced', 'transport': 'host_protocol'})
        if wire.closed:
            value['status'] = 'old'
            value['meta'] = {**value['meta'], 'collectionState': 'last_known'}
            value['fieldStates'] = {key: {**state, 'collectionState': 'last_known'}
                                    if state.get('collectionState') == 'current' else state for key, state in states.items()}
        self._number = number
        self._terminal = self._terminal or value.get('finished') is True or scope.phase == 8
        self._view = self._last = value
        return value

    def refresh_forecast(self, sample, owner, wire):
        """Update the plan when verified protocol evidence changes or is withdrawn."""
        if self._view is None or self._view.get('meta', {}).get('transport') != 'pc_memory':
            return None
        identity = _match_keys(sample, owner)
        if (identity is None or identity[0] != self._key or identity[1] and identity[1] != self._server_key
                or wire is not None and not wire.matches(sample, owner)):
            return None
        plan = self._forecast.observe(self._session, self._view, wire.opening if wire else None,
                                      protocol_scene=True, wire=wire)
        if plan == self._view.get('enemyPlan'):
            return None
        self._view = self._last = {**self._view, 'enemyPlan': plan}
        return self._view

    def _apply_protocol_preview(self, value, preview):
        def key(row):
            return tuple(row.get(field) for field in ('enemyId', 'actionIndex', 'typeCode', 'count'))

        native = value.get('enemyPreview')
        synchronized = [{k: v for k, v in row.items() if k != 'round'}
                        for row in preview if row['round'] == value['round']]
        if not synchronized:
            return False
        if native is not None:
            # Decorative names/details are not comparable plan metrics.
            normalize = lambda rows: sorted((key(row) for row in rows), key=str)
            resolver = getattr(self, '_resolver', None) or SourceResolver()
            resolver.select('enemyPreview', normalize(native), normalize(synchronized), number=value['round'])
            return False
        native = ()
        native_keys, packet_keys = Counter(map(key, native)), Counter(map(key, synchronized))
        details = {key(row): row['preview'] for row in native
                   if 'preview' in row and native_keys[key(row)] == packet_keys[key(row)] == 1}
        value['enemyPreview'] = self.name_enemy_rows([
            {**row, 'preview':details[key(row)]} if key(row) in details else row for row in synchronized
        ])
        return True

    def _project_fields(self, value: dict, observed_at: str) -> None:
        phase, own, observed = (value[field] for field in ('phase', 'selfSeat', 'observedSeatCode'))
        local = own == observed or (observed == -1 and value['modeId'].startswith(('mode_single_', 'mode_training_')))
        if not local or phase not in PREPARATION_PHASES:
            value.pop('shop', None)
        if shop := value.get('shop'):
            value['shop'] = {**shop, 'seat': own, 'phase': phase, 'round': value['round'],
                             'economySource': 'pc_scene', 'economyObservedAt': observed_at}
            decorate_shop(value, self._catalog)
            self._counts.observe(self._session, value)
        if chess := value.get('chessState'):
            value['chessState'] = dict(chess)
            if local and phase in PREPARATION_PHASES and isinstance(chess.get('hand'), list):
                gear = {(row['id'], row['chessId']): row['equipment'] for row in value.get('lineup') or ()
                        if 'equipment' in row}
                value['chessState']['hand'] = [
                    {**row, 'equipment': gear[row['id'], row['chessId']]}
                    if row.get('seat') == own and (row['id'], row['chessId']) in gear else row
                    for row in chess['hand']
                ]
            apply_formation(value)
        detail = value.pop('previewUnits', None)
        if phase in PREPARATION_PHASES and source_frame(detail) is not None:
            value['enemyPreview'] = attach_preview_details(value.get('enemyPreview'), detail)
        enemies = value.get('battleEnemies')
        if phase == 4 and enemies is not None and enemies.get('seat') != own:
            value.pop('battleEnemies')
        self._frames.update(self._session, value)
        for key in ('battleEnemies', 'enemyForecast'):
            if (branch := value.get(key)) is not None:
                # Boss IDs can precede all ordinary batches. Preserve that
                # evidence without declaring any round empty.
                if key == 'enemyForecast' and 'items' not in branch:
                    continue
                value[key] = {**branch, 'items': self.name_enemy_rows(branch['items'])}
        if value.get('enemyPreview') is not None:
            value['enemyPreview'] = self.name_enemy_rows(value['enemyPreview'])
        strategy_names = self._catalog.get('strategyNames', {}) if value['stageId'].startswith(
            self._catalog.get('activity', '') + '_'
        ) else {}
        players = []
        for player in value['players']:
            public = {key: item for key, item in player.items() if not key.startswith('_')}
            code = player.get('gameStateCode')
            public.update(isSelf=player['seat'] == own, ready=(code == 3 if code in (2, 3) else None),
                          connection=CONNECTION_LABELS.get(player.get('connectionCode')))
            if name := strategy_names.get(player.get('bandId')):
                public['strategyName'] = name
            players.append(public)
        value['players'] = players

    def _enemy_name(self, enemy_id: str) -> str | None:
        if self._names is None:
            self._names = load_enemy_db()
        return self._names.get(enemy_id, {}).get('name')

    def name_enemy_rows(self, rows) -> list[dict]:
        result = []
        for row in rows:
            enemy_id = row['enemyId']
            name = row.get('name')
            if not name or name == enemy_id:
                name = self._enemy_name(enemy_id)
            result.append({**row, 'name': name} if name else row)
        return result

    def _field_states(self, value: dict, observed_at: str) -> None:
        previous = self._last or {}
        same_scope = all(value.get(key) == previous.get(key) for key in _SCOPE_FIELDS)
        same_clock = value['_clockEpoch'] == previous.get('_clockEpoch')
        states = scene_field_states(value, has_frame_evidence=True)
        for key, state in states.items():
            if state['collectionState'] == 'current':
                state.update(source='pc_scene', observedAt=observed_at)
            elif same_scope and previous.get(key) is not None and (same_clock or key not in _PAST_FRAME_FIELDS):
                value[key] = previous[key]
                states[key] = {**previous['fieldStates'][key], 'collectionState': 'last_known'}
        clock = states['battleClock']
        value.update(fieldStates=states, meta={
            'collectionState': 'current', 'observedAt': observed_at,
            'sourceFrame': clock['sourceFrame'] if clock['collectionState'] == 'current' else None,
            'reason': None, 'code': None, 'source': 'pc_scene', 'captureMode': 'enhanced', 'target': 'pc',
            'transport': 'pc_memory',
        })
