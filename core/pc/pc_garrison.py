"""Observe the scoped PC AutoChess DTOs on an existing read-only game connection."""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from time import monotonic, perf_counter
import logging

from . import pc_garrison_data as dto
from tools.garrison_escape_results import retain_complete_escape_lists, split_normal_escape_count
from .pc_battle import InconsistentPcFrame, NoPcBattle, PcBattleReader, UnsupportedPcLayout
from .pc_domains import PcDomainReader, PcMemoryView, PcReadError
from .pc_roguelike import _dictionary
from core.emulator.stage_global_state.memory import ReadFailure


# PC 2.8.01 type slots, verified against both binary fingerprints in PcBattleReader.bind
# and Ark_data/manifest.json's script.json. Unknown builds require fresh verification.
_TYPE_SLOTS = {
    (
        '814b3bc4344cc46df5d1e0b5817acb41510f46d22e611c509688e9829e660c81',
        'b441c2bcee7b8fd309894239156ebff019d36cf76180901f45a8a231e99b0084',
    ): (0x8C73AC8, 0x8C3E710)
}
_OPTIONAL_FAILURE = (PcReadError, ReadFailure, OSError, UnicodeError)
_PHASES = frozenset(range(10)) | frozenset(range(100, 105))
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Scene:
    root: int
    scene: int
    state: int
    game: int
    stage: str
    name: str
    mode: str
    seed: int
    seat: int
    round: int
    phase: int
    observed: int
    force_end: int
    server_match_digest: str | None = None

    @property
    def progress(self) -> tuple[int, int, int, int]:
        return self.phase, self.round, self.force_end, self.observed

    def fields(self) -> dict:
        return dict(
            stageId=self.stage,
            sceneId=self.name,
            modeId=self.mode,
            stageSeed=self.seed,
            selfSeat=self.seat,
            round=self.round,
            phase=self.phase,
            observedSeatCode=self.observed,
            forceEndTime=self.force_end,
        )


@dataclass(frozen=True)
class SelfBattleWitness:
    scene: Scene
    match: tuple
    clock_identity: tuple
    stamp: int
    roster: tuple
    started_seats: frozenset[int]
    settlement_reads: int = 2
    assist_reads: int = 2
    handoff_at: float | None = None
    attempts: int = 0


def _report_roster(players):
    if not players or any(not player.get('_accountDigest') for player in players):
        return ()
    return tuple(sorted((player['seat'], player['_accountDigest']) for player in players))


def _prefer_terminal_result(earlier, tail):
    if not earlier:
        return tail
    if earlier.get('finished') is True and tail.get('finished') is not True:
        return earlier
    merged = retain_complete_escape_lists(earlier, {
        **earlier, **{field: value for field, value in tail.items() if value is not None},
    })
    ids = earlier.get('escapedIds')
    split_complete = split_normal_escape_count(earlier) is not None
    complete = split_complete or (
        isinstance(ids, list) and len(ids) >= (earlier.get('escaped') or 0))
    if earlier.get('finished') and complete and (
            merged.get('escapedIds') != ids
            or split_complete and merged.get('escapedTokenIds') != earlier.get('escapedTokenIds')):
        return earlier
    if isinstance(merged.get('escapedIds'), list):
        details = {}
        for row in (*(earlier.get('escapedEnemies') or ()), *(tail.get('escapedEnemies') or ())):
            key = row['instance']
            details[key] = {**details.get(key, {}), **{k: v for k, v in row.items() if v is not None}}
        if details:
            merged['escapedEnemies'] = [details[i] for i in merged['escapedIds'] if i in details]
    return merged


def _merge_self_evidence(earlier: dict, tail: dict) -> dict:
    merged = {**earlier, **tail}
    if 'selfBattle' in tail:
        merged['selfBattle'] = _prefer_terminal_result(earlier.get('selfBattle'), tail['selfBattle'])
    peers = {row['seat']: row for row in earlier.get('selfBattles', ())}
    for row in tail.get('selfBattles', ()):
        peers[row['seat']] = _prefer_terminal_result(peers.get(row['seat']), row)
    if peers:
        merged['selfBattles'] = list(peers.values())
    return merged


def _scene_progress(mem: PcMemoryView, state: int) -> tuple[int, int, int, int]:
    return mem.unpack(state + 0x10, '<iiqi')


def _scope(mem: PcMemoryView, slot: int) -> Scene | None:
    klass = mem.pointer(slot)
    if not klass:
        return None
    if mem.klass_name(klass) != 'AutoChessService':
        raise PcReadError('garrison_service_type_changed')
    parent = mem.pointer(klass + 0x58)
    grandparent = mem.pointer(parent + 0x58)
    if (mem.klass_name(parent), mem.klass_name(grandparent)) != ('ServiceBase`2', 'ServiceCoreBase`1'):
        raise PcReadError('garrison_service_parent_changed')
    statics = mem.pointer(grandparent + 0xB8)
    service = mem.pointer(statics) if statics else 0
    if not service:
        return None
    if mem.pointer(service) != klass:
        raise PcReadError('garrison_service_instance_replaced')
    mode = mem.pointer(service + 0x28)
    if not mode:
        return None
    mode_type = mem.read_klass_name(mode)
    server = 0
    if mode_type == 'AutoChessTrainingServiceMode':
        root = mem.pointer(mode + 0x38)
    elif mode_type == 'AutoChessServiceMode':
        server = mem.pointer(mode + 0x28)
        if not server:
            return None
        mem.expect(server, 'AutoChessBattleServer')
        root = mem.pointer(server + 0xC8)
    else:
        raise PcReadError('garrison_service_mode_changed')
    if not root:
        return None
    mem.expect(root, 'AutoChessServiceBattleInfo')
    if mem.unpack(root + 0x10, '<B')[0] != 1:
        return None
    stage_ptr, name_ptr, mode_ptr, scene = mem.unpack(root + 0x18, '<QQQQ')
    if not scene:
        return None
    mem.expect(scene, 'AutoChessBattleSceneData')
    game = dto.model(mem, scene, 0x10, 'AutoChessSceneGameData', 'SceneGameData')
    state = dto.model(mem, scene, 0x28, 'AutoChessBattleSceneStateData', 'SceneStateData')
    seed, seat = mem.unpack(game + 0x28, '<ii')
    phase, round_no, force_end, observed = _scene_progress(mem, state)
    stage, name, mode_id = (dto.identifier(mem, p) for p in (stage_ptr, name_ptr, mode_ptr))
    if (
        not 0 <= seat <= 8
        or not -1 <= observed <= 8
        or not 0 <= round_no <= 99
        or phase not in _PHASES
        or stage != dto.identifier(mem, mem.pointer(game + 0x38))
        or mode_id != dto.identifier(mem, mem.pointer(game + 0x10))
    ):
        raise PcReadError('garrison_scope_invalid')
    server_match_digest = _server_match_digest(mem, server) if server else None
    return Scene(root, scene, state, game, stage, name, mode_id, seed, seat, round_no, phase, observed, force_end,
                 server_match_digest)


def _server_match_digest(mem: PcMemoryView, server: int) -> str | None:
    # CommonJoinEntry.id is present in both the active join and the AutoChess server entry.
    # Read only the identifiers. The adjacent address and token are irrelevant here.
    try:
        active, entry = mem.pointer(server + 0x70), mem.pointer(server + 0xA0)
        if active and entry:
            server_id = dto.identifier(mem, entry)
            if active == entry or server_id == dto.identifier(mem, active):
                return sha256(server_id.encode('ascii')).hexdigest()
    except _OPTIONAL_FAILURE:
        pass
    return None


def _manager(mem: PcMemoryView, clock, scope: Scene) -> tuple[int, int]:
    controller = clock.identity[0]
    singleton = dto.child(mem, controller, 0x2E8, 'SingletonHost')
    services = _dictionary(mem, mem.pointer(singleton + 0x10), '<iiQQ', 24, 256)
    managers = [p for _, _, p in services if mem.read_klass_name(p) == 'AutoChessGameManager']
    if len(managers) != 1:
        if not managers:
            raise dto.ScenePending('scene_pending')
        raise PcReadError('garrison_manager_ambiguous')
    manager = managers[0]
    center = dto.child(mem, manager, 0x40, 'AutoChessDataCenter')
    seat, round_no = mem.unpack(center + 0x38, '<ii')
    seed = mem.unpack(center + 0x98, '<i')[0]
    stage = dto.identifier(mem, mem.pointer(center + 0xA0))
    mode = dto.identifier(mem, mem.pointer(center + 0x50))
    terminal = scope.phase == 8 and scope.round == 0 and 1 <= round_no <= 99
    if (stage, mode, seed, seat) != (scope.stage, scope.mode, scope.seed, scope.seat) or (
        round_no != scope.round and not terminal
    ):
        raise PcReadError('garrison_manager_scope_changed')
    if mode.startswith('mode_multi_') and mem.unpack(manager + 0x20, '<i')[0] != scope.phase:
        raise PcReadError('garrison_manager_phase_changed')
    return manager, center


def _battle_scope(scope, clock, manager, center):
    # A comparison token only. Never export or later dereference a captured address.
    return sha256(repr((scope, clock.identity, manager, center)).encode('utf-8')).hexdigest()


class PcGarrisonReader:
    @classmethod
    def from_battle(cls, reader: PcBattleReader) -> PcGarrisonReader:
        profile = reader._profile.get('source_info', {})
        signature = profile.get('binary_sha256'), profile.get('metadata_sha256')
        if signature not in _TYPE_SLOTS:
            raise UnsupportedPcLayout('当前 PC 客户端缺少卫戍采集布局')
        battle_rva, service_rva = _TYPE_SLOTS[signature]
        return cls(reader, reader._type_slot - battle_rva + service_rva)

    def __init__(self, reader: PcBattleReader, service_slot: int):
        self.reader = reader
        self.slot = service_slot
        self._self_started = None
        self._self_started_seats = frozenset()
        self._self_battle_witness = None
        self._pending_reports = {}
        self._forecast_scope = None
        self._forecast_due = 0.0
        self._forecast_issue = None
        self._forecast_cursor = 0
        self._forecast_manager = 0
        self._map_sample = None
        self._battle_domain = None
        self.sample_metrics = {}
        self.enemy_lane_requested = False
        self.separate_enemies = False

    def _measure(self, name, collect):
        memory = self.reader._memory
        started, before = perf_counter(), getattr(memory, 'calls', 0)
        try:
            return collect()
        finally:
            elapsed, calls = self.sample_metrics.get(name, (0., 0))
            self.sample_metrics[name] = elapsed + perf_counter() - started, calls + getattr(memory, 'calls', 0) - before

    def _stable(self, issues, name, fn, *args):
        try:
            first = fn(dto.FieldView(self.reader._memory, issues, name), *args)
            second = fn(dto.FieldView(self.reader._memory, issues, name), *args)
            if first == second:
                return first
            issues[name] = 'CAPTURE.FRAME_INCONSISTENT'
            if name == 'enemyForecast':
                return dto.stable_forecast(first, second)
            if name == 'reportEvidence':
                from .pc_garrison_report import stable_report_field

                stable = {}
                for field in sorted(first.keys() | second.keys()):
                    if field in first and field in second and first[field] == second[field]:
                        stable[field] = first[field]
                    else:
                        issues.setdefault(f'reportEvidence_{field}', 'CAPTURE.FRAME_INCONSISTENT')
                        unchanged = stable_report_field(field, first.get(field), second.get(field))
                        if unchanged is not None:
                            stable[field] = unchanged
                return stable
        except _OPTIONAL_FAILURE as error:
            dto.record_issue(issues, name, error)
        return None

    def _same_manager(self, clock, manager: int, center: int, scope: Scene) -> bool:
        try:
            end = self.reader.read()
            return (
                end.identity == clock.identity
                and end.frame >= clock.frame
                and _manager(PcMemoryView(self.reader._memory), end, scope) == (manager, center)
            )
        except (NoPcBattle, InconsistentPcFrame, *_OPTIONAL_FAILURE):
            return False

    def _read_report(self, scope, clock, manager, center, started_seats, issues):
        from .pc_garrison_report import read_report

        def collect(manager_ptr, center_ptr):
            def report(view):
                return read_report(view, manager_ptr, center_ptr, scope.scene, phase=scope.phase,
                                   round_no=scope.round, self_seat=scope.seat,
                                   started_seats=started_seats, state=scope.state)
            return self._measure('reportEvidence', lambda: self._stable(issues, 'reportEvidence', report))

        evidence = collect(manager, center)
        if clock and evidence and not self._same_manager(clock, manager, center, scope):
            evidence = collect(0, 0)
        return evidence

    def _read_previous_self(self, scope, generation, clock, manager, center, roster, issues) -> dict:
        from .pc_garrison_report import read_self_battle_tail

        witness = self._self_battle_witness
        if witness is None or scope.phase == 4:
            return {}
        now = monotonic()
        if witness.handoff_at is None:
            witness = replace(witness, handoff_at=now)
        if now - witness.handoff_at > 1.0 or witness.attempts >= 4:
            self._self_battle_witness = None
            issues['selfBattleTail'] = 'CAPTURE.DETAIL_READ_FAILED'
            _LOG.warning('卫戍内存尾读窗口结束 round=%s attempts=%s reason=handoff_exhausted',
                         witness.scene.round, witness.attempts, extra={'evt': 'garrison.pc.tail'})
            return {}
        assisting = scope.phase == 5 and scope.round == witness.scene.round and generation == witness.match
        settling = scope.phase == 7 and scope.round == witness.scene.round and generation == witness.match
        closes_self = (assisting or settling or
                       scope.phase in dto.PREPARATION and scope.round == witness.scene.round + 1)
        if not closes_self or generation != witness.match:
            self._self_battle_witness = None
            issues['selfBattleTail'] = 'CAPTURE.FRAME_INCONSISTENT'
            _LOG.info('卫戍内存尾读停止 round=%s reason=match_or_phase_changed', witness.scene.round,
                      extra={'evt': 'garrison.pc.tail'})
            return {}
        self._self_battle_witness = replace(witness, attempts=witness.attempts + 1)
        if not clock or not roster:
            issues['selfBattleTail'] = 'CAPTURE.DETAIL_READ_FAILED'
            if not witness.attempts:
                _LOG.info('卫戍内存尾读等待恢复 round=%s reason=%s', witness.scene.round,
                          'clock_missing' if not clock else 'roster_missing', extra={'evt': 'garrison.pc.tail'})
            return {}
        if clock.identity != witness.clock_identity or _report_roster(roster) != witness.roster:
            self._self_battle_witness = None
            issues['selfBattleTail'] = 'CAPTURE.FRAME_INCONSISTENT'
            return {}
        def read_tail(view):
            return read_self_battle_tail(view, center, scope.seat, witness.started_seats, witness.stamp)

        tail = self._measure('reportEvidence', lambda: self._stable(issues, 'reportEvidence', read_tail))
        if not tail or not self._same_manager(clock, manager, center, scope):
            return {}
        try:
            if _scope(PcMemoryView(self.reader._memory), self.slot) != scope:
                return {}
        except _OPTIONAL_FAILURE:
            return {}
        finished = {row.get('seat') for row in (tail.get('selfBattle') or {}, *tail.get('selfBattles', ()))
                    if row.get('finished') is True}
        if witness.started_seats <= finished:
            self._self_battle_witness = None
        if assisting or settling:
            return tail
        key = generation, witness.scene.round, 4
        pending = self._pending_reports.get(key)
        if pending:
            self._pending_reports[key] = {**pending, 'reportEvidence': _merge_self_evidence(pending['reportEvidence'], tail)}
        else:
            previous_scene = witness.scene.fields()
            if witness.scene.server_match_digest:
                previous_scene['_serverMatchDigest'] = witness.scene.server_match_digest
            self._pending_reports[key] = {**previous_scene, 'players': roster, 'reportEvidence': tail}
        return {}

    def read(self) -> dict | None:
        self.sample_metrics.clear()
        mem = PcMemoryView(self.reader._memory)
        try:
            scope = _scope(mem, self.slot)
        except dto.ScenePending:
            scope = None
        if scope is None:
            self._self_started = None
            self._self_started_seats = frozenset()
            witness = self._self_battle_witness
            if witness is not None:
                now = monotonic()
                if witness.handoff_at is None:
                    self._self_battle_witness = replace(witness, handoff_at=now)
                elif now - witness.handoff_at > 1.0:
                    self._self_battle_witness = None
            self._forecast_scope = None
            self._forecast_issue = None
            self._map_sample = None
            return None
        result = scope.fields()
        if scope.server_match_digest:
            result['_serverMatchDigest'] = scope.server_match_digest
        issues = {}
        roster = self._stable(issues, 'players', dto.players, scope.scene)
        if roster is not None:
            result['players'] = roster
        if scope.phase in dto.PREPARATION:
            for key, fn, args in (
                ('shop', dto.shop, ()),
                ('enemyPreview', dto.preview_plan, (scope.round,)),
                ('lineup', dto.lineup, (scope.seat,)),
            ):
                item = self._stable(issues, key, fn, scope.scene, *args)
                if item is not None:
                    result[key] = item
        match = (scope.root, scope.scene, scope.stage, scope.mode, scope.seed, scope.round, scope.seat,
                 scope.server_match_digest)
        started_seats = self._self_started_seats if match == self._self_started else frozenset()
        try:
            clock = self.reader.read()
            manager, center = _manager(mem, clock, scope)
        except (NoPcBattle, InconsistentPcFrame, *_OPTIONAL_FAILURE) as error:
            clock, manager, center = None, 0, 0
            self._map_sample = None
            if isinstance(error, InconsistentPcFrame):
                issues['battleClock'] = 'CAPTURE.FRAME_INCONSISTENT'
            elif not isinstance(error, NoPcBattle):
                dto.record_issue(issues, 'battleClock', error)
        handoff = scope.phase in (4, 5, 7)
        evidence = None
        report_record = None
        generation = scope.root, scope.scene, scope.stage, scope.mode, scope.seed, scope.seat, scope.server_match_digest
        terminal = scope.phase == 8 and scope.round == 0
        for key in tuple(self._pending_reports):
            if key[0] != generation or (not terminal and not 0 <= scope.round - key[1] <= 1):
                del self._pending_reports[key]
        tail = self._read_previous_self(scope, generation, clock, manager, center, roster, issues)
        if handoff:
            # Finish the evidence transaction before map, chess and forecast reads.
            # An overlapping phase change later must not destroy this verified sample.
            evidence = self._read_report(scope, clock, manager, center, started_seats, issues)
            if tail:
                evidence = _merge_self_evidence(evidence or {}, tail)
            if evidence and roster:
                if _scope(mem, self.slot) != scope:
                    raise InconsistentPcFrame('卫戍战报采样期间场景切换')
                report_record = {**result, 'reportEvidence': evidence}
                if scope.phase == 4:
                    started = {row['seat'] for row in (evidence.get('selfBattle') or {}, *evidence.get('selfBattles', ()))
                               if row.get('finished') is False}
                    self._self_started = match
                    self._self_started_seats = started_seats | started
                    stamp = evidence.get('_selfBattleStamp')
                    accounts = _report_roster(roster)
                    if clock and stamp and accounts and self._self_started_seats:
                        self._self_battle_witness = SelfBattleWitness(
                            scope, generation, clock.identity, stamp, accounts, self._self_started_seats)

        if clock:
            try:
                result.update(self._measure('battle_fields', lambda: self._battle_fields(clock, manager, center, scope, issues)))
            except (NoPcBattle, InconsistentPcFrame):
                issues['battleClock'] = 'CAPTURE.FRAME_INCONSISTENT'
            except _OPTIONAL_FAILURE as error:
                dto.record_issue(issues, 'battleClock', error)
        if center and result.get('shop', {}).get('goodsType') == 0:
            from .pc_garrison_battle import shop_identities

            shop = result['shop']
            identities = self._stable(issues, 'shopIdentities', shop_identities, center, scope.seat, shop['items'])
            try:
                if identities:
                    if self._same_manager(clock, manager, center, scope) and shop == dto.shop(
                        PcMemoryView(self.reader._memory), scope.scene
                    ):
                        shop['characterIdentities'] = identities
                    else:
                        issues['shopIdentities'] = 'CAPTURE.FRAME_INCONSISTENT'
            except _OPTIONAL_FAILURE as error:
                dto.record_issue(issues, 'shopIdentities', error)
        # Stop a superseded sample before enumerating the forecast and report.
        # This is only an early rejection; the full scope is still checked at the end.
        try:
            progress = _scene_progress(mem, scope.state)
        except _OPTIONAL_FAILURE:
            progress = None
        if progress != scope.progress:
            if report_record and progress is not None and progress[:2] != scope.progress[:2]:
                self._pending_reports[generation, scope.round, scope.phase] = report_record
            raise InconsistentPcFrame('卫戍场景在采样期间切换')
        forecast_due = self._forecast_scope != scope or monotonic() >= self._forecast_due
        next_forecast_round = 0
        if forecast_due:
            start_round = self._forecast_cursor if self._forecast_scope == scope and self._forecast_manager == manager else 0
            forecast = self._measure('enemyForecast', lambda:
                self._stable(issues, 'enemyForecast', dto.forecast, scope.scene, scope.game, manager, start_round))
            if forecast and clock and not self._same_manager(clock, manager, center, scope):
                forecast = self._measure('enemyForecast', lambda:
                    self._stable(issues, 'enemyForecast', dto.forecast, scope.scene, scope.game, 0))
            if forecast:
                next_forecast_round = forecast.pop('_nextRound', 0)
                result['enemyForecast'] = forecast
        if not handoff:
            evidence = self._read_report(scope, clock, manager, center, started_seats, issues)
        if evidence:
            result['reportEvidence'] = evidence
        try:
            last_scope = _scope(PcMemoryView(self.reader._memory), self.slot)
        except dto.ScenePending:
            last_scope = None
        if scope != last_scope:
            if report_record and last_scope is not None and last_scope.progress[:2] != scope.progress[:2]:
                self._pending_reports[generation, scope.round, scope.phase] = report_record
            self._map_sample = None
            raise InconsistentPcFrame('卫戍场景在采样期间切换')
        if self._pending_reports and roster and all(p.get('_accountDigest') for p in roster):
            result['_reportTransitions'] = list(self._pending_reports.values())
            self._pending_reports.clear()
        if forecast_due:
            self._forecast_scope = scope
            self._forecast_cursor = next_forecast_round
            self._forecast_manager = manager
            self._forecast_due = monotonic() + (0.2 if scope.phase in (0, 1) else 2.0)
            self._forecast_issue = issues.get('enemyForecast')
        elif self._forecast_issue:
            # Preserve the outstanding diagnostic, never promote a skipped probe to a recovery.
            issues['enemyForecast'] = self._forecast_issue
        if scope.phase in (4, 5):
            evidence = evidence or {}
            started = {row['seat'] for row in (evidence.get('selfBattle') or {}, *evidence.get('selfBattles', ()))
                       if row.get('finished') is False}
            self._self_started = match
            self._self_started_seats = started_seats | started
        else:
            self._self_started = None
            self._self_started_seats = frozenset()
        if issues:
            result['sceneIssues'] = issues
        return result

    def _battle_fields(self, clock, manager: int, center: int, scope: Scene, issues) -> dict:
        from .pc_garrison_battle import battle_fields

        if self._battle_domain is None or self._battle_domain[0] != clock.identity:
            self._battle_domain = clock.identity, PcDomainReader(self.reader._memory, self.reader._profile)
        domain = self._battle_domain[1]
        domain.memory._strings.clear()
        domain._map_cache = None
        # Only immutable base tiles span polls. New views validate all dynamic pointers and strings.
        key = scope.scene, scope.stage, scope.seed, clock.identity, manager, center
        cached, self._map_sample = self._map_sample, None
        if cached and cached[0] == key and cached[1] <= clock.frame:
            domain._map_cache = cached[2]
        values = battle_fields(self.reader, domain, clock, manager, center, scope, issues,
                               measure=self._measure, include_enemies=not self.separate_enemies)
        end = self.reader.read()
        if (
            end.frame < clock.frame
            or end.identity != clock.identity
            or _manager(PcMemoryView(self.reader._memory), end, scope) != (manager, center)
        ):
            raise InconsistentPcFrame('卫戍战区在采样期间切换')
        if 'map' in values:
            self._map_sample = key, end.frame, domain._map_cache
        guard = _battle_scope(scope, clock, manager, center)
        values['_clockScope'] = guard
        if self.enemy_lane_requested and scope.phase in dto.COMBAT:
            values['_enemyScope'] = guard
        values['battleClock'] = {'sourceFrame': end.frame, 'seconds': end.game_time}
        return values

    def read_clock(self, guard: str) -> dict | None:
        mem = PcMemoryView(self.reader._memory)
        scope = _scope(mem, self.slot)
        if scope is None:
            return None
        before = self.reader.read()
        manager, center = _manager(mem, before, scope)
        if _battle_scope(scope, before, manager, center) != guard:
            return None
        sample = self.reader.read()
        verify = PcMemoryView(self.reader._memory)
        if (sample.identity != before.identity or sample.frame < before.frame
                or _scope(verify, self.slot) != scope
                or _manager(verify, sample, scope) != (manager, center)):
            raise InconsistentPcFrame('卫戍时钟采样期间战区切换')
        return {'sourceFrame': sample.frame, 'seconds': sample.game_time}

    def read_enemies(self, target: tuple) -> dict | None:
        from .pc_garrison_battle import read_battle_enemies

        mem = PcMemoryView(self.reader._memory)
        scope = _scope(mem, self.slot)
        if scope is None or scope.phase not in dto.COMBAT:
            return None
        clock = self.reader.read()
        manager, center = _manager(mem, clock, scope)
        guard, roster = target
        if (_battle_scope(scope, clock, manager, center) != guard or
                dto.player_identity(mem, scope.scene) != roster):
            return None
        if self._battle_domain is None or self._battle_domain[0] != clock.identity:
            self._battle_domain = clock.identity, PcDomainReader(self.reader._memory, self.reader._profile)
        domain = self._battle_domain[1]
        domain.memory._strings.clear()
        issues = {}
        enemies = read_battle_enemies(self.reader, domain, clock, manager, scope, issues)
        end = self.reader.read()
        if (end.identity != clock.identity or end.frame < clock.frame or
                (enemies is not None and end.frame < enemies['sourceFrame']) or
                _scope(PcMemoryView(self.reader._memory), self.slot) != scope or
                _manager(PcMemoryView(self.reader._memory), end, scope) != (manager, center) or
                dto.player_identity(PcMemoryView(self.reader._memory), scope.scene) != roster):
            raise InconsistentPcFrame('卫戍敌人采样期间战区切换')
        return {'latestKnownFrame': end.frame, 'battleEnemies': enemies, 'issues': issues}
