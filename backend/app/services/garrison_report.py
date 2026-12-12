"""Accumulate verified, round-scoped evidence for the local garrison report."""
from collections import Counter
from math import floor

from tools.garrison_escape_results import retain_complete_escape_lists, split_normal_escape_count

from .garrison_events import PREPARATION_PHASES
from .garrison_protocol_report import merge_piece_observations, merge_squad_observations
from .garrison_report_evidence import (
    BOSS_HIT_FIELDS, apply_final_assist_credits, final_assist_credits, merge_kill, merge_protocol_round,
    observed_pc_assist_rows, pc_assist_rows, restore_pc_leaks,
    restored_boss_hits, restored_escapes, synchronized_leaks,
)
from .garrison_report_power import load_power_catalog, single_precision, wave_power
from .garrison_round_integrity import project_settled_assists, without_derived_assists
from .garrison_shop import garrison_catalog_key, load_garrison_catalog
from .garrison_source_resolver import SourceResolver
from .garrison_token_settlement import MATCH_LIMIT as TOKEN_MATCH_LIMIT, project_tokens


_PHASES = {
    1: 'loading', 2: 'special_prep', 3: 'prep', 4: 'self', 5: 'assist',
    6: 'boss', 7: 'settle', 8: 'end', 9: 'pause', 100: 'battle_wait',
    101: 'boss_wait', 102: 'prep', 103: 'special_prep', 104: 'boss',
}
_SEATS = (1, 2, 3, 4)
_SEAT_IDS = {str(seat): seat for seat in _SEATS}
_ROUND_IDS = {str(number): number for number in range(1, 100)}


def _seat_counts(values):
    if not isinstance(values, dict):
        return {}
    return {_SEAT_IDS[str(seat)]: count for seat, count in values.items()
            if str(seat) in _SEAT_IDS and type(count) is int and count >= 0}


def _merge_battle_result(prior: dict, result: dict, number: int) -> dict:
    merged = {**prior, **{name: value for name, value in result.items() if value is not None}, 'round': number}
    ids = prior.get('escapedIds')
    merged = retain_complete_escape_lists(prior, merged)
    if ids and set(ids) == set(merged['escapedIds']) and prior.get('escapedEnemies'):
        details = {row['instance']: row for row in prior['escapedEnemies']}
        for row in result.get('escapedEnemies') or ():
            key = row['instance']
            details[key] = {**details.get(key, {}), **{k: v for k, v in row.items() if v is not None}}
        merged['escapedEnemies'] = [details[i] for i in merged['escapedIds'] if i in details]
    return merged


def _confirm_pc_assist_pairs(row: dict, seats: frozenset[int]) -> None:
    """Confirm settled assists when cross-seat kills exhaust every owner's verified leaks."""
    if (not seats or row.get('assist_final_conflict') or row.get('protocol_leak_conflict') or row.get('assist_final_missing_escapes')
            or row.get('phase') != 'settle' or row.get('leaks_status') != 'reported'
            or row.get('assists_others_status') in ('reported', 'skipped')):
        return
    leaks = row.get('leaks', {})
    if not isinstance(leaks, dict) or leaks.keys() != seats:
        return
    pairs = row.get('assist_pairs', ())
    if not isinstance(pairs, (list, tuple)) or not pairs:
        return
    by_owner, by_killer, seen = Counter(), Counter(), set()
    for pair in pairs:
        if not isinstance(pair, dict):
            return
        owner, killer, count = pair.get('owner'), pair.get('killer'), pair.get('count')
        if (type(owner) is not int or type(killer) is not int or owner not in seats or killer not in seats
                or owner == killer or (owner, killer) in seen
                or type(count) is not int or count <= 0):
            return
        seen.add((owner, killer))
        by_owner[owner] += count
        by_killer[killer] += count
    if any(leaks[seat] != by_owner[seat] for seat in seats):
        return
    if any(Counter(_seat_counts(row.get(key))) != by_killer for key in ('assists', 'assists_others')):
        return
    exact = {seat:by_killer[seat] for seat in sorted(seats)}
    row.update(assists=exact, assists_others=dict(exact), assists_status='reported', assists_others_status='reported')


class BattleReportHistory:
    def __init__(self) -> None:
        self._session: str | None = None
        self._players: dict[int, str] = {}
        self._rounds: dict[int, dict] = {}
        self._resumed_rounds: dict[int, dict] = {}
        self._boss_rounds: tuple[int, ...] = ()
        self._observed_boss_rounds: set[int] = set()
        self._observed_assist_rounds: set[int] = set()
        self._escapes: dict[int, dict[tuple[int, int], dict]] = {}
        self._wave_inputs: dict[int, tuple] = {}
        self._hp: dict[int, int] = {}
        self._eliminated: dict[int, int] = {}
        self._settlement: dict | None = None
        self._power: dict = {}
        self._self: int | None = None
        self._last_round: int | None = None
        self._protocol_rounds: dict = {}
        self._last_protocol_rows: dict = {}
        self._protocol_capture: dict = {}
        self._last_squad_input: tuple | None = None
        self._memory_costs: dict[int, dict] = {}
        self._sync_help_baseline: tuple | None = None
        self._pc_memory = False
        self.resolver = SourceResolver()
        self._memory_battles = {}
        self._token_round_counts: dict[int, int] = {}
        self._token_memory_input: tuple | None = None

    def archive_report(self, report: dict) -> dict:
        if report.get('captureSessionId') != self._session or not self._escapes:
            return report
        # Rows are replaced by _merge_escapes; the queued writer owns a stable
        # list of references. The high-frequency desktop snapshots stay small.
        evidence = {}
        for number, rows in self._escapes.items():
            source = self._protocol_rounds.get(number, {})
            evidence[number] = list(pc_assist_rows(rows, source, known_identities_only=True).values())
        return {**report, 'pcEscapeEvidence': evidence}

    def set_resume(self, report: dict | None) -> None:
        """暂存一份本局已落盘的战报，供下一次会话切换时续接。

        Timeline 重启会丢失内存战报；只要同一局（关卡 + 随机种子一致）已有
        归档，就在建立新会话时把它作为初始历史，而不是从空开始。
        """
        self._resume = report if isinstance(report, dict) else None

    def _resume_into(self, value: dict, pc_seats: frozenset[int] = frozenset()) -> None:
        resume, self._resume = getattr(self, '_resume', None), None
        if not resume:
            return
        capture = resume.get('capture') or {}
        seed = value.get('stageSeed')
        same_stage = bool(value.get('stageId')) and capture.get('stageId') == value['stageId']
        same_seed = type(seed) is int and capture.get('stageSeed') == seed
        if not (same_stage and same_seed):
            return
        if capture.get('garrisonCatalogKey') != self._protocol_capture.get('garrisonCatalogKey'):
            self._protocol_capture.pop('garrisonCatalogKey', None)
        self._record_squad_names(merge_squad_observations(capture.get('protocol_squad_names'),
                                                          capture.get('protocol_squad_conflicts')))
        # JSON 的键是字符串，运行期所有容器都用 int 座位/回合号；不规整会导致
        # 同一回合并存两份、_eliminated 查表永远 miss，序列化时还会产生重复键。
        rounds = resume.get('rounds')
        if isinstance(rounds, dict):
            for key, row in rounds.items():
                number = _ROUND_IDS.get(str(key))
                if number is None or not isinstance(row, dict):
                    continue
                current = self._rounds.get(number, {})
                archived = dict(without_derived_assists(row))
                if capture.get('transport') == 'pc_memory':
                    archive_hits = restored_boss_hits(archived)
                    for field in BOSS_HIT_FIELDS:
                        archived.pop(field, None)
                    if archive_hits:
                        archived.update(archive_hits)
                        self._protocol_rounds[number] = archive_hits
                restored = {**archived, **current}
                # JSON stringifies seats. Live leak/assist reconciliation keys
                # by integer seat; keep independent observations for other seats.
                for field in ('leaks', 'leak_minimums', 'assists', 'assists_others', 'protocol_self_leaks', 'seat_connections',
                              'sync_leak_totals', 'boss_settlement', 'boss_damage', 'boss_percent', 'boss_totals'):
                    if field in archived:
                        archived[field] = _seat_counts(archived[field])
                        restored[field] = {**archived[field], **_seat_counts(current.get(field))}
                if isinstance(row.get('boss_settlement_sources'), dict):
                    restored['boss_settlement_sources'] = {int(seat): source for seat, source in row['boss_settlement_sources'].items()
                                                          if str(seat) in _SEAT_IDS and source in ('memory', 'protocol')}
                if isinstance(row.get('peer_results'), dict):
                    peers = {_SEAT_IDS[key]: result for seat, result in row['peer_results'].items()
                             if (key := str(seat)) in _SEAT_IDS and isinstance(result, dict)}
                    restored['peer_results'] = {**peers, **current.get('peer_results', {})}
                if capture.get('transport') == 'pc_memory':
                    ledger = resume.get('pcEscapeEvidence')
                    if isinstance(ledger, dict):
                        escapes = self._merge_escapes(number, restored_escapes(ledger.get(str(number), ledger.get(number))))
                        restore_pc_leaks(archived, escapes)
                        restore_pc_leaks(restored, escapes)
                    _confirm_pc_assist_pairs(archived, pc_seats)
                    _confirm_pc_assist_pairs(restored, pc_seats)
                if 'tokenStats' in restored:
                    self._project_tokens(number, restored, restoring=True)
                    archived.pop('tokenStats', None)
                self._rounds[number] = restored
                self._resumed_rounds[number] = archived
                if archived.get('assists_status') in ('reported', 'observed') and current.get('assists_status') == 'observed':
                    self._reconcile_escapes(number, restored)
            if self._last_round is None:
                self._last_round = max(self._rounds, default=None)
        for name in ('players', 'hp', 'eliminated'):
            data = resume.get(name)
            if isinstance(data, dict):
                current = getattr(self, '_' + name)
                for key, entry in data.items():
                    seat = _SEAT_IDS.get(str(key))
                    valid = isinstance(entry, str) if name == 'players' else type(entry) is int and entry >= 0
                    if seat is not None and valid:
                        current.setdefault(seat, entry)
        settlement = resume.get('settlement')
        if self._settlement is None and isinstance(settlement, dict) and type(settlement.get('round')) is int:
            self._settlement = dict(settlement)

    def observe(self, session: str, value: dict, *, protocol: dict | None = None,
                seed: int | None = None, pc_seats: frozenset[int] = frozenset()) -> dict | None:
        """Consume private IPC evidence and publish a match-local report view."""
        evidence = value.pop('reportEvidence', None) or {}
        if session != self._session:
            resolver = self.resolver
            self.__init__()
            self.resolver = resolver
            self._session = session
            catalog = load_garrison_catalog()
            if value.get('stageId', '').startswith(catalog.get('activity', '') + '_'):
                if key := garrison_catalog_key():
                    self._protocol_capture['garrisonCatalogKey'] = key
                schedule = catalog.get('battleRounds', {}).get(value.get('modeId'), {})
                self._boss_rounds = tuple(sorted(schedule.values()))
                power = load_power_catalog()
                if (power.get('activityId') == catalog.get('activity')
                        and power.get('resourceVersion') == catalog.get('resourceVersion')
                        and value.get('modeId') in catalog.get('battleRounds', {})):
                    self._power = power
        self._pc_memory = bool(pc_seats)
        if getattr(self, '_resume', None):
            self._resume_into({'stageId': value.get('stageId'), 'stageSeed': seed}, pc_seats)
        number, phase = value.get('round'), value.get('phase')
        if type(number) is not int or not 1 <= number <= 99:
            number = self._last_round if phase == 8 else None
            settlement = evidence.get('settlement')
            # Preserve terminal evidence only when its independent round agrees.
            same_round = number and isinstance(settlement, dict) and settlement.get('round') == number
            evidence = {'settlement': settlement} if same_round else {}
        if number is None or phase not in _PHASES:
            return None
        if (pc_seats and self._settlement and self._settlement.get('terminal') is True
                and self._settlement['round'] < number):
            # A later verified round in this match supersedes a queued end marker.
            # Keep the settlement details attached to their original round.
            self._settlement = {**self._settlement, 'terminal': False}
        if pc_seats and self._last_round is not None and number > self._last_round:
            prior = self._rounds.get(self._last_round, {})
            if prior.get('phase') in ('self', 'assist'):
                # The same verified match advanced even if its short settlement
                # snapshot was missed. This establishes closure, never HP costs.
                closed = {**prior, 'phase': 'settle'}
                _confirm_pc_assist_pairs(closed, pc_seats)
                self._rounds[self._last_round] = closed
        self._last_round = number
        self._update_players(value, number)
        previous = self._rounds.get(number, {})
        round_data = {**previous, 'phase': _PHASES[phase]}
        connections = dict(previous.get('seat_connections', {}))
        for player in value.get('players') or ():
            seat, code = player.get('seat'), player.get('connectionCode')
            if seat in _SEATS and type(code) is int and code in (1, 2, 3) and connections.get(seat) != 3:
                connections[seat] = code
        if connections:
            round_data['seat_connections'] = connections
        plan = value.get('enemyPlan')
        if phase in PREPARATION_PHASES and number > 1:
            self._record_cost(number - 1, evidence.get('hpCosts'), plan, pc_seats)
        skip_evidence = (self._protocol_rounds.get(number, {}).get('protocol_skip_active_seats')
                         or round_data.get('skip_witness_seats'))
        own = evidence.get('selfBattle')
        self._record_self_battle(number, round_data, own)
        peers = evidence.get('selfBattles')
        battle_results = []
        if isinstance(peers, list):
            roster = {player['seat'] for player in value.get('players') or () if type(player.get('seat')) is int}
            self._record_peer_battles(number, round_data, peers, roster)
            battle_results.extend(peer for peer in peers if isinstance(peer, dict)
                                  and type(peer.get('seat')) is int and peer['seat'] in roster and peer['seat'] != self._self)
        results_changed = any(round_data.get(field) != previous.get(field) for field in ('local_result', 'peer_results'))
        items = None
        if phase == 5:
            self._observed_assist_rounds.add(number)
            context = evidence.get('escapeContext') or {}
            items = context.get('items', evidence.get('escapes'))
            if pc_seats and self._sync_help_baseline and self._sync_help_baseline[0] == number:
                synced = synchronized_leaks(self._sync_help_baseline[1], evidence, value['players'], items)
                if synced is not None and not round_data.get('sync_leaks_conflict'):
                    prior = round_data.get('sync_leak_totals')
                    if prior is None or prior == synced:
                        round_data['sync_leak_totals'] = synced
                    else:
                        round_data.pop('sync_leak_totals')
                        round_data['sync_leaks_conflict'] = True
            if isinstance(context.get('participants'), list):
                round_data['assist_participants'] = sorted(set(context['participants']) & set(_SEATS))
            if isinstance(items, list):
                self._merge_escapes(number, items)
            if isinstance(items, list) or skip_evidence or results_changed:
                self._reconcile_escapes(number, round_data)
        elif results_changed or (skip_evidence and connections != previous.get('seat_connections', {})):
            self._reconcile_escapes(number, round_data)
        if pc_seats and phase == 4 and evidence.get('syncHelpVersion') is not None:
            self._sync_help_baseline = number, evidence['syncHelpVersion']
        self._record_waves(number, round_data, plan)
        # The ordinary list and the Token list are independent reads. A failure
        # of either list cannot suppress the other list's confirmed instances.
        if isinstance(own, dict) and own.get('seat') == self._self:
            battle_results.append(own)
        self._observe_tokens(number, round_data, items, battle_results)
        if phase in (6, 104):
            self._observed_boss_rounds.add(number)
        settlement = evidence.get('settlement')
        if phase in (7, 8) and isinstance(settlement, dict) and settlement.get('round') == number:
            self._record_settlement(number, settlement)
        known_boss = number in self._observed_boss_rounds or previous.get('boss_status') == 'settlement' or (
            self._settlement and self._settlement['round'] == number and bool(self._settlement.get('bosses')))
        boss = self._boss_fields(phase, evidence, bool(known_boss), number in self._boss_rounds)
        if boss.get('boss_settlement') and previous.get('boss_settlement_source') == 'memory_scene':
            damage = {**previous['boss_settlement'], **boss['boss_settlement']}
            origins = {**previous.get('boss_settlement_sources', {}),
                       **dict.fromkeys(boss['boss_settlement'], 'memory')}
            boss.update(boss_settlement=damage, boss_damage=dict(damage), boss_settlement_sources=origins)
        round_data.update(boss)
        if round_data.get('boss_settlement'):
            round_data['boss_status'] = 'settlement'
        self._add_boss_percent(round_data)
        self._rounds[number] = round_data
        if pc_seats and phase == 7:
            _confirm_pc_assist_pairs(round_data, pc_seats)
        self._apply_protocol(session, protocol, plan, pc_seats)
        report = {
            'captureSessionId': session, 'records': value.get('records', ()),
            'players': dict(self._players),
            'hp': dict(self._hp), 'eliminated': dict(self._eliminated), 'settlement': self._settlement,
            'capture': {**self._protocol_capture, 'match': session, 'round': number, 'self': self._self,
                        'source': 'timeline_memory',
                        'stageId': value.get('stageId'), 'modeId': value.get('modeId'), 'stageSeed': seed,
                        'boss_rounds': list(self._boss_rounds)},
            'rounds': dict(self._rounds),
        }
        return report if pc_seats else project_settled_assists(report)

    def refresh_protocol(self, report: dict, protocol: dict, plan: dict | None, *,
                         pc_seats: frozenset[int] = frozenset()) -> dict:
        session = report.get('captureSessionId')
        if session != self._session:
            return report
        self._apply_protocol(session, protocol, plan, pc_seats)
        updated = {**report, 'capture': {**report['capture'], **self._protocol_capture}, 'rounds': dict(self._rounds)}
        return updated if pc_seats else project_settled_assists(updated)

    def _apply_protocol(self, session: str, protocol: dict | None, plan: dict | None,
                        pc_seats: frozenset[int] = frozenset()) -> None:
        if not protocol:
            return
        if protocol.get('session') != session:
            return
        self._protocol_capture.update(protocol.get('capture', {}))
        self._record_squad_names(protocol.get('squad_names'))
        for number, source in protocol.get('rounds', {}).items():
            prior = self._rounds.get(number)
            pc_boss_hits = bool(pc_seats and source.get('boss_uplink_rows'))
            phase = source.get('protocol_phase', 'boss' if pc_boss_hits else None)
            if source is self._protocol_rounds.get(number) or (prior is None and phase is None):
                continue
            if self._last_protocol_rows.get(number) == source:
                continue
            self._last_protocol_rows[number] = source
            if pc_seats:
                source = merge_protocol_round(self._protocol_rounds.get(number, {}), source)
            else:
                # A restarted decoder can publish only the latest settlement fields.
                # Retain round-scoped assist identities and witnesses across that gap.
                previous = self._protocol_rounds.get(number, {})
                evidence = {key: previous[key] for key in (
                    'protocol_assists', 'protocol_help_final', 'protocol_final_conflict',
                    'protocol_leak_totals', 'protocol_active_seats', 'protocol_help_skipped',
                    'protocol_skip_active_seats', 'protocol_phase', 'protocol_hp_costs',
                    'protocol_self_finish', 'protocol_self_tokens') if key in previous}
                source = merge_protocol_round(evidence, source)
            if pc_boss_hits:
                self._observed_boss_rounds.add(number)
            row = {**prior} if prior is not None else {'phase': phase}
            if source.get('protocol_final_conflict'):
                row['assist_final_conflict'] = True
            if 'protocol_leak_totals' in source:
                if source['protocol_leak_totals'] is None:
                    row['protocol_leak_conflict'] = True
                else:
                    row['protocol_leak_totals'] = source['protocol_leak_totals']
            if 'protocol_active_seats' in source:
                row['protocol_active_seats'] = source['protocol_active_seats']
            for key in ('boss_uplink_rows', 'boss_uplink', 'boss_uplink_dropped', 'boss_protocol_rank',
                        'boss_milestones', 'protocol_pieces', 'protocol_piece_mode'):
                if key in source:
                    row[key] = source[key]
            saved = self._resumed_rounds.get(number, {})
            if ('protocol_pieces' in source and isinstance(saved.get('protocol_pieces'), (list, tuple))
                    and saved.get('protocol_piece_mode') == source['protocol_piece_mode']):
                row['protocol_pieces'], _ = merge_piece_observations(saved['protocol_pieces'], source['protocol_pieces'])
            if 'protocol_boss_hp' in source:
                if pc_seats:
                    memory_hp = row.get('boss_hp') if row.get('boss_hp_source') != 'protocol' else None
                    hp, state = self.resolver.select('boss_hp', memory_hp, source['protocol_boss_hp'], number=number)
                    row.update(boss_hp=hp, boss_hp_source=state['source'])
                elif 'boss_hp' not in row:
                    row['boss_hp'] = source['protocol_boss_hp']
                self._add_boss_percent(row)
            if 'protocol_boss_settlement' in source:
                self._merge_boss_settlement(row, source['protocol_boss_settlement'],
                                            resolver=self.resolver, number=number)
            local = source.get('protocol_self_finish')
            if local and local[0] == self._self:
                row['protocol_self_leaks'] = {local[0]: len(local[1])}
                if not pc_seats and local[0] not in row.get('leaks', {}):
                    self._record_self_battle(number, row, {'seat': local[0], 'finished': True, 'escapedIds': list(local[1])})
            if costs := source.get('protocol_hp_costs'):
                protocol_costs = {str(seat): value for seat, value in costs.items()}
                if pc_seats:
                    states = dict(row.get('sourceStates', {}))
                    row['hp_costs'] = self.resolver.seats('hp_costs', self._memory_costs.get(number), protocol_costs,
                                                         number=number, states=states)
                    row['sourceStates'] = states
                else:
                    row['hp_costs'] = {**row.get('hp_costs', {}), **protocol_costs, **self._memory_costs.get(number, {})}
                    if phase == 'settle' and row.get('phase') in ('self', 'assist'):
                        row['phase'] = 'settle'
            if not pc_seats:
                self._merge_escapes(number, tuple({key: value for key, value in item.items() if key != 'killer'}
                                                  for item in source.get('protocol_assists', ())))
            self._protocol_rounds[number] = source
            self._reconcile_escapes(number, row)
            self._record_waves(number, row, plan)
            self._project_tokens(number, row, protocol=source)
            _confirm_pc_assist_pairs(row, pc_seats)
            self._rounds[number] = row

    def _project_tokens(self, number, row, *, memory=(), finishes=(), protocol=None, restoring=False):
        if protocol:
            finish = protocol.get('protocol_self_tokens')
            if finish is not None and (not isinstance(finish, (tuple, list)) or len(finish) != 2
                                       or finish[0] != self._self):
                protocol = {key: item for key, item in protocol.items() if key != 'protocol_self_tokens'}
        remaining = TOKEN_MATCH_LIMIT - sum(count for n, count in self._token_round_counts.items() if n != number)
        count = project_tokens(row, number, self._power, memory=memory, finishes=finishes, protocol=protocol,
                               ordinary=self._escapes.get(number, {}), restoring=restoring, remaining=remaining,
                               frame=self.resolver.source_frame if self._pc_memory and memory else None,
                               match=self._session)
        if count:
            self._token_round_counts[number] = count

    def _observe_tokens(self, number, row, items, results):
        memory = tuple(item for item in items if item.get('token') is True) if isinstance(items, list) else ()
        finishes = tuple(result for result in results
                         if result.get('finished') is True and result.get('escapedTokenIds'))
        if not (memory or finishes or 'tokenStats' in row):
            return
        inputs = number, memory, finishes, len(self._escapes.get(number, {}))
        if inputs == self._token_memory_input:
            return
        self._token_memory_input = inputs
        # Only a carry sampled with the current assist scene can use its clock.
        self._project_tokens(number, row, memory=memory, finishes=finishes)

    def _record_squad_names(self, rows: tuple | None) -> None:
        if not rows or rows is self._last_squad_input:
            return
        self._last_squad_input = rows
        capture = self._protocol_capture
        merged = merge_squad_observations(capture.get('protocol_squad_names'),
                                          capture.get('protocol_squad_conflicts'), rows)
        capture['protocol_squad_names'] = tuple(entry for entry in merged if entry[2] is not None)
        conflicts = tuple(entry for entry in merged if entry[2] is None)
        if conflicts:
            capture['protocol_squad_conflicts'] = conflicts

    def _update_players(self, value: dict, number: int) -> None:
        if value.get('selfSeat') in _SEATS:
            self._self = value['selfSeat']
        for player in value.get('players') or ():
            seat, name = player.get('seat'), player.get('name')
            if seat in _SEATS and isinstance(name, str) and name:
                self._players[seat] = name
            hp = player.get('hp')
            if seat in _SEATS and type(hp) is int and hp >= 0:
                self._hp[seat] = hp
                if (hp == 0 and player.get('gameFinished') is True and seat not in self._eliminated
                        and player.get('connectionCode') != 3
                        and not any(n <= number and row.get('seat_connections', {}).get(seat) == 3
                                    for n, row in self._rounds.items())):
                    self._eliminated.setdefault(seat, number)

    def _record_cost(self, number: int, costs: object, plan: dict | None,
                     pc_seats: frozenset[int] = frozenset()) -> None:
        if not isinstance(costs, dict) or not costs:
            return
        if pc_seats:
            costs = {str(seat): value for seat, value in _seat_counts(costs).items()}
            if not costs:
                return
        row = self._rounds.get(number, {})
        self._memory_costs[number] = {**self._memory_costs.get(number, {}), **costs}
        hp_costs = {**row.get('hp_costs', {}), **self._memory_costs[number]}
        updated = {**row, 'phase': 'settle', 'hp_costs': hp_costs}
        skip_evidence = self._protocol_rounds.get(number, {}).get('protocol_skip_active_seats')
        if (skip_evidence or row.get('skip_witness_seats')) and hp_costs != row.get('hp_costs'):
            self._reconcile_escapes(number, updated)
            self._record_waves(number, updated, plan)
        _confirm_pc_assist_pairs(updated, pc_seats)
        self._rounds[number] = updated

    def _record_settlement(self, number: int, evidence: dict) -> None:
        if self._settlement and self._settlement['round'] > number:
            return
        prior = self._settlement if self._settlement and self._settlement['round'] == number else {}
        fields = {key: value for key, value in evidence.items() if value is not None}
        if prior.get('bossesSource') == 'synchronized' and evidence.get('bossesSource') != 'synchronized':
            # The synchronized settlement already established the authoritative roster.
            for key in ('bosses', 'bossesComplete', 'bossesSource', 'endingStatus'):
                fields.pop(key, None)
        elif evidence.get('bossesComplete') is not True:
            bosses = {row['hidden']: row for row in prior.get('bosses') or ()}
            bosses.update({row['hidden']: row for row in evidence.get('bosses') or ()})
            fields['bosses'] = list(bosses.values())
        terminal = True if prior.get('terminal') is True else evidence.get('terminal', prior.get('terminal'))
        self._settlement = {**prior, **fields, 'round': number, 'terminal': terminal}

    def _record_self_battle(self, number: int, round_data: dict, result: object) -> None:
        if isinstance(result, dict) and result.get('seat') == self._self and self._record_battle_escapes(number, result):
            round_data['local_result'] = _merge_battle_result(round_data.get('local_result', {}), result, number)

    def _record_peer_battles(self, number: int, round_data: dict, results: list, roster: set[int]) -> None:
        peers = dict(round_data.get('peer_results', {}))
        for result in results:
            if not isinstance(result, dict):
                continue
            seat = result.get('seat')
            if type(seat) is int and seat != self._self and seat in roster and self._record_battle_escapes(number, result):
                peers[seat] = _merge_battle_result(peers.get(seat, {}), result, number)
        if peers:
            round_data['peer_results'] = peers

    def _record_battle_escapes(self, number: int, result: dict) -> bool:
        if result.get('finished') is not True or type(result.get('seat')) is not int:
            return False
        seat = result['seat']
        instances = result.get('escapedIds')
        if (seat not in _SEATS or not isinstance(instances, list)
                or any(type(item) is not int or item <= 0 for item in instances)
                or len(set(instances)) != len(instances)):
            return False
        details = {row['instance']: row for row in result.get('escapedEnemies') or ()}
        if self._pc_memory:
            self._memory_battles.setdefault(number, set()).add(seat)
        self._merge_escapes(number, [{**details.get(instance, {}), 'instance': instance, 'owner': seat,
                                     'token': False} for instance in instances])
        return True

    def _record_waves(self, number: int, round_data: dict, plan: dict | None) -> None:
        # Common plans and verified seat observations retain separate groups.
        plan_rows = (plan or {}).get('byRound', {}).get(number, ())
        escapes = self._escapes.get(number, {})
        leaks = round_data.get('leaks', {})
        inputs = plan_rows, tuple(escapes.values()), leaks
        if inputs == self._wave_inputs.get(number):
            return
        self._wave_inputs[number] = inputs
        groups = {}
        for row in plan_rows:
            action, enemy, count = row.get('actionIndex'), row.get('enemyId'), row.get('count')
            if type(action) is int and isinstance(enemy, str) and type(count) is int and count > 0:
                items = groups.setdefault((None, action), {})
                planned = items.setdefault(enemy, {'id': enemy, 'name': row.get('name') or enemy, 'planned': 0})
                planned['planned'] += count
        for (seat, _), row in escapes.items():
            enemy = row.get('enemyId')
            action = row.get('actionIndex')
            key = (seat, action if type(action) is int else -2)
            items = groups.setdefault(key, {})
            observed = items.setdefault(enemy, {'id': enemy, 'name': enemy, 'leaked': 0})
            observed['leaked'] += 1
        confirmed = [seat for seat, count in leaks.items() if count == sum(owner == seat for owner, _ in escapes)]
        rows = []
        templates = self._power.get('templates', {})
        weights = self._power.get('weights', {})
        for (seat, action), items in sorted(groups.items(), key=lambda item: (item[0][0] or 0, item[0][1])):
            enemies = list(items.values())
            field = 'planned' if seat is None else 'leaked'
            count = sum(item[field] for item in enemies)
            powers = []
            unpriced = 0
            for item in enemies:
                template = templates.get(item['id'], {})
                item['name'] = template.get('name') or item['name']
                item['unit_power'] = wave_power(template, weights, 1)
                if field == 'leaked':
                    power = wave_power(template, weights, item['leaked'])
                    if power is None:
                        unpriced += item['leaked']
                    else:
                        powers.append(power)
            rows.append({'player': seat, 'action': action, 'enemies': enemies, field: count,
                         'power': sum(powers) if powers else None, 'unpriced': unpriced})
        # A resumed report may contain a full per-seat breakdown whose instance
        # IDs were only available in the previous process. Keep that breakdown
        # until this process can independently account for the same seat.
        saved = self._resumed_rounds.get(number, {})
        saved_wave = saved.get('wave_power') or {}
        if (isinstance(saved_wave, dict) and isinstance(saved_wave.get('confirmed_players'), list)
                and isinstance(saved_wave.get('rows'), list)):
            retain = {seat for seat in saved_wave.get('confirmed_players', ())
                      if type(seat) is int and seat in leaks and seat not in confirmed
                      and saved.get('leaks', {}).get(seat) == leaks[seat]}
            rows = [row for row in rows if row['player'] not in retain]
            rows.extend(row for row in saved_wave['rows'] if isinstance(row, dict)
                        and type(row.get('action')) is int and type(row.get('player')) is int and row['player'] in retain)
            confirmed.extend(retain)
            rows.sort(key=lambda row: (row['player'] or 0, row['action']))
        if not (rows or confirmed):
            round_data.pop('wave_power', None)
            return
        round_data['wave_power'] = {'rows': rows, 'confirmed_players': sorted(confirmed), 'boss_groups': False,
                                    'resource_version': self._power.get('resourceVersion')}

    def _available_for_zero(self, number: int, seat: int, row: dict) -> bool:
        if self._eliminated.get(seat, 100) <= number:
            return False
        # A disconnect is reversible. A confirmed quit is terminal for this match.
        latest = 0
        for prior_number, prior in self._rounds.items():
            if prior_number >= number:
                continue
            code = prior.get('seat_connections', {}).get(seat)
            if code == 3:
                return False
            if code in (1, 2) and prior_number > latest:
                latest = prior_number
        prior_code = self._rounds[latest]['seat_connections'][seat] if latest else None
        return row.get('seat_connections', {}).get(seat, prior_code) not in (2, 3)

    def _merge_escapes(self, number: int, items: list | tuple) -> dict:
        if not items:
            return self._escapes.get(number, {})
        rows = self._escapes.setdefault(number, {})
        for item in items:
            if (item.get('token') is not False or item.get('owner') not in _SEATS
                    or type(item.get('instance')) is not int or item['instance'] <= 0):
                continue
            key = item['owner'], item['instance']
            previous = rows.get(key, {})
            if self._pc_memory:
                if previous.get('killerSource') == 'protocol' and item.get('killer') in _SEATS and item.get('killerSource') != 'protocol':
                    previous = {k: v for k, v in previous.items() if k not in ('killer', 'killerSource', 'killerConflict')}
                if previous.get('escapeSource') == 'protocol' and item.get('escapeSource') != 'protocol':
                    previous = {**previous, 'escapeSource': 'memory'}
                rows[key] = merge_kill(previous, item)
            else:
                rows[key] = merge_kill(previous, item)
        return rows

    def _reconcile_escapes(self, number: int, round_data: dict) -> None:
        source = self._protocol_rounds.get(number, {})
        rows = self._escapes.get(number, {})
        leaks = Counter(owner for (owner, _), row in rows.items() if row.get('escapeSource') != 'protocol')
        saved = self._resumed_rounds.get(number, {})
        saved_inferred = saved.get('inferred_no_leak', ())
        disputed = saved.get('sync_leak_totals', {}) if round_data.get('sync_leaks_conflict') else {}
        saved_states = saved.get('sourceStates', {})
        totals = {seat: count for seat, count in saved.get('leaks', {}).items()
                  if seat not in saved_inferred and seat not in disputed
                  and (not self._pc_memory or saved_states.get(f'leaks.{seat}', {}).get('source') == 'memory')}
        totals.update(round_data.get('sync_leak_totals', {}))
        wire_totals = source.get('protocol_leak_totals') or {}
        if not self._pc_memory:
            totals.update(wire_totals)
        confirmed = {seat: value for seat, value in totals.items() if type(value) is int and leaks[seat] <= value}
        battles = dict(round_data.get('peer_results', {}))
        if (local := round_data.get('local_result')) is not None:
            battles[local['seat']] = local
        for seat, result in battles.items():
            if (self._pc_memory and seat not in self._memory_battles.get(number, ())
                    and saved_states.get(f'leaks.{seat}', {}).get('source') != 'memory'):
                continue
            instances = result.get('escapedIds')
            if not isinstance(instances, list):
                continue
            count = len(instances)
            escaped = result.get('escaped')
            if type(escaped) is int and escaped > count and split_normal_escape_count(result) is None:
                # A list cleared at the assist handoff cannot establish zero leaks.
                assist_count = sum(owner == seat and row.get('killer') in _SEATS and row['killer'] != owner
                                   for (owner, _), row in rows.items())
                if (result.get('round') != number or result.get('escapedTokenIds') != []
                        or not escaped == leaks[seat] == assist_count):
                    continue
                count = escaped
            protocol_self = round_data.get('protocol_self_leaks', {})
            if (self._pc_memory and seat in confirmed and count < leaks[seat]
                    and protocol_self.get(seat, confirmed[seat]) == confirmed[seat]):
                # The shorter battle list cannot invalidate a total that already
                # covers independently verified escape identities for this round.
                continue
            protocol_count = protocol_self.get(seat, count)
            if count >= leaks[seat] and (self._pc_memory or wire_totals.get(seat, count) == protocol_count == count):
                confirmed[seat] = count
            else:
                confirmed.pop(seat, None)
        if self._pc_memory:
            wire_counts = {seat: count for seat, count in saved.get('leaks', {}).items()
                           if saved_states.get(f'leaks.{seat}', {}).get('source') == 'protocol'}
            wire_counts.update(wire_totals)
            local = source.get('protocol_self_finish')
            if local:
                wire_counts[local[0]] = len(local[1])
            states = dict(round_data.get('sourceStates', {}))
            confirmed = self.resolver.seats('leaks', confirmed, wire_counts, number=number, states=states)
            for seat, count in saved.get('leaks', {}).items():
                if seat not in confirmed:
                    confirmed[seat] = count
                    states[f'leaks.{seat}'] = {**saved_states.get(f'leaks.{seat}', {}),
                        'collectionState': 'last_known', 'sourceFrame': saved_states.get(f'leaks.{seat}', {}).get('sourceFrame'),
                        'comparisonState': 'pending'}
                elif (seat in wire_counts and seat not in wire_totals and not (local and local[0] == seat)
                      and states[f'leaks.{seat}'].get('source') == 'protocol'):
                    states[f'leaks.{seat}'] = {**saved_states.get(f'leaks.{seat}', states[f'leaks.{seat}']),
                                             'collectionState': 'last_known'}
            round_data['sourceStates'] = states
        if confirmed:
            round_data.update(leaks=confirmed, leaks_status='reported')
        else:
            round_data.pop('leaks', None)
            round_data.pop('leaks_status', None)
        if rows:
            minimums = dict(saved.get('leak_minimums', {}))
            for seat, count in leaks.items():
                minimums[seat] = max(count, minimums.get(seat, 0))
            round_data['leak_minimums'] = minimums
        final_witnessed = True
        if self._pc_memory:
            assist_rows = observed_pc_assist_rows(rows, source, resolver=self.resolver, number=number,
                                                  states=round_data.setdefault('sourceStates', {}))
        else:
            assist_rows = dict(rows)
            for item in source.get('protocol_assists', ()):
                key = item['owner'], item['instance']
                if item.get('token') is False and key in rows:
                    assist_rows[key] = merge_kill(rows[key], item)
        if (source.get('protocol_help_final') is not None and source.get('protocol_active_seats') and wire_totals
                and not round_data.get('assist_final_conflict')):
            credits = final_assist_credits(source)
            if credits is None:
                round_data['assist_final_conflict'] = True
            else:
                final_witnessed = apply_final_assist_credits(assist_rows, credits, memory=rows if self._pc_memory else None,
                    resolver=self.resolver, number=number, states=round_data.get('sourceStates') if self._pc_memory else None)
                if final_witnessed:
                    round_data.pop('assist_final_missing_escapes', None)
                else:
                    round_data['assist_final_missing_escapes'] = True
        self._reconcile_assists(number, round_data, source, assist_rows, final_witnessed=final_witnessed)
        # Zero HP loss alone also occurs when teammates rescue escaped enemies.
        # A clean self -> settlement transition and a verified local zero distinguish
        # a skipped assist from that case. Settlement coverage is seat-specific.
        if 'protocol_skip_active_seats' in source:
            round_data['skip_witness_seats'] = list(source['protocol_skip_active_seats'])
        round_data.pop('inferred_no_leak', None)
        if (round_data.get('assists_others_status') == 'skipped' and number not in self._observed_assist_rounds
                and source.get('protocol_phase') != 'assist' and confirmed.get(self._self) == 0
                and not (rows or any(confirmed.values()) or any(round_data.get('leak_minimums', {}).values())
                         or any(round_data.get('protocol_self_leaks', {}).values()))):
            wire_costs = round_data.get('skipped_hp_costs', {})
            costs = round_data.get('hp_costs', {})
            inferred = [seat for seat in round_data.get('skip_witness_seats', ())
                        if seat in _SEATS and seat not in confirmed
                        and wire_costs.get(str(seat), wire_costs.get(seat)) == 0
                        and costs.get(str(seat), costs.get(seat)) == 0
                        and self._available_for_zero(number, seat, round_data)]
            if inferred:
                round_data['inferred_no_leak'] = sorted(inferred)
                confirmed.update(dict.fromkeys(inferred, 0))
                round_data.update(leaks=confirmed, leaks_status='reported')
        seats = source.get('protocol_active_seats', ())
        if len(seats) > 1 and all(seat in confirmed for seat in seats):
            round_data['all_players_leaked'] = all(confirmed[seat] > 0 for seat in seats)
        elif seats or 'all_players_leaked' not in saved:
            round_data.pop('all_players_leaked', None)

    def _reconcile_assists(self, number: int, round_data: dict, source: dict, rows: dict, *, final_witnessed=True) -> None:
        final = source.get('protocol_help_final')
        active = source.get('protocol_active_seats', ())
        observed = {(owner, instance, row['killer']) for (owner, instance), row in rows.items()
                    if row.get('killer') in _SEATS}
        disputed = round_data.get('assist_final_conflict') or any(r.get('killerConflict') for r in rows.values())
        agrees = final_witnessed and final is not None and observed == set(final) and not disputed
        complete = (agrees and bool(active) and not round_data.get('protocol_leak_conflict') and source.get('protocol_leak_totals') is not None
                    and all(seat in round_data.get('leaks', {}) for seat in active)
                    and all(owner in active and killer in active for owner, _, killer in observed))
        saved = self._resumed_rounds.get(number, {})
        saved_positive = any(_seat_counts(saved.get('assists')).values()) or any(_seat_counts(saved.get('assists_others')).values())
        skipped = (source.get('protocol_help_skipped') is True and not disputed and not round_data.get('protocol_leak_conflict')
                   and source.get('protocol_phase') != 'assist'
                   and number not in self._observed_assist_rounds
                   and 'protocol_assists' not in source and not rows and not saved_positive and 'assist_participants' not in round_data)
        if not (rows or complete or skipped):
            if (not round_data.get('assist_final_conflict') and self._resumed_rounds.get(number, {}).get('assists_status')
                    and not source.get('protocol_assists')):
                return
            for key in ('assists', 'assists_status', 'assists_others', 'assists_others_status', 'assist_pairs', 'skipped_hp_costs'):
                round_data.pop(key, None)
            return
        status = 'reported' if complete else 'skipped' if skipped else 'observed'
        seats = active if complete else map(int, source.get('protocol_hp_costs', ())) if skipped else ()
        zeros = dict.fromkeys(seats, 0)
        assisted = Counter(row['killer'] for row in rows.values() if row.get('killer') in _SEATS)
        pairs = Counter((row['killer'], owner) for (owner, _), row in rows.items()
                        if row.get('killer') in _SEATS and row['killer'] != owner)
        across_seats = Counter()
        for (killer, _), count in pairs.items():
            across_seats[killer] += count
        if (status == 'observed' and not round_data.get('assist_final_conflict')
                and not any(row.get('killerConflict') for row in rows.values())
                and self._saved_assists_cover(saved, round_data, pairs, assisted, across_seats)):
            # Archived totals have no per-enemy identities. A compatible partial
            # replay cannot replace or be added to them, even before settlement.
            for key in ('assists', 'assists_status', 'assists_others', 'assists_others_status', 'assist_pairs'):
                round_data[key] = saved[key]
            round_data.pop('skipped_hp_costs', None)
            return
        disputed_owners = {owner for (owner, _), row in rows.items() if row.get('killerConflict')}
        saved_status = saved.get('assists_status')
        if (status == 'observed' and (not disputed or disputed_owners)
                and saved_status in ('reported', 'observed')
                and saved.get('assists_others_status') == saved_status):
            # A checkpoint contains aggregates without instance IDs. Replays can
            # overlap arbitrarily. Where they disagree, retain unrelated owners'
            # counts and avoid combining two assignments for the same enemies.
            old_pairs = {}
            for pair in saved.get('assist_pairs') or ():
                if not isinstance(pair, dict):
                    continue
                killer, owner, count = pair.get('killer'), pair.get('owner'), pair.get('count')
                if killer in _SEATS and owner in _SEATS and killer != owner and type(count) is int and count > 0:
                    old_pairs[killer, owner] = max(count, old_pairs.get((killer, owner), 0))
            live_owners = {row['owner'] for row in rows.values() if row.get('killer') in _SEATS}
            if saved_status == 'reported':
                disputed_owners.update(owner for owner in live_owners if any(
                    pairs[killer, owner] > old_pairs.get((killer, owner), 0) for killer in _SEATS))
            self_kills = assisted - across_seats
            saved_all = Counter() if disputed_owners else Counter(_seat_counts(saved.get('assists')))
            saved_cross = Counter() if disputed_owners else Counter(_seat_counts(saved.get('assists_others')))
            self_kills |= saved_all - saved_cross
            for (killer, owner), count in old_pairs.items():
                if owner not in disputed_owners:
                    pairs[killer, owner] = max(count, pairs[killer, owner])
            across_seats.clear()
            for (killer, _), count in pairs.items():
                across_seats[killer] += count
            across_seats |= saved_cross
            assisted = (across_seats + self_kills) | saved_all
        round_data.update(assists={**zeros, **assisted}, assists_status=status,
                          assists_others={**zeros, **across_seats}, assists_others_status=status,
                          assist_pairs=[{'killer': killer, 'owner': owner, 'count': count}
                                        for (killer, owner), count in sorted(pairs.items())])
        if skipped:
            round_data['skipped_hp_costs'] = {str(seat): value for seat, value in source['protocol_hp_costs'].items()}
        else:
            round_data.pop('skipped_hp_costs', None)

    @staticmethod
    def _saved_assists_cover(saved, current, pairs, assisted, across_seats):
        if (saved.get('assists_status') not in ('reported', 'observed')
                or saved.get('assists_others_status') != saved['assists_status']
                or not isinstance(saved.get('assist_pairs'), list) or not isinstance(saved.get('assists'), dict)
                or not isinstance(saved.get('assists_others'), dict)):
            return False
        if saved['assists_status'] == 'reported' and (not saved.get('leaks') or saved['leaks'] != current.get('leaks')):
            return False
        saved_pairs = {(row['killer'], row['owner']): row['count'] for row in saved['assist_pairs']
                       if isinstance(row, dict) and row.get('killer') in _SEATS and row.get('owner') in _SEATS
                       and type(row.get('count')) is int and row['count'] >= 0}
        if any(count > saved_pairs.get(pair, 0) for pair, count in pairs.items()):
            return False
        # Self-owned kills are included in assists but never in assist_pairs.
        return all(killer in saved['assists'] and killer in saved['assists_others']
                   and count - across_seats[killer] <= saved['assists'][killer] - saved['assists_others'][killer]
                   for killer, count in assisted.items())

    @staticmethod
    def _boss_fields(phase: int, evidence: dict, known_boss: bool, scheduled_boss: bool) -> dict:
        result = {}
        hp = evidence.get('bossHp')
        if phase in (6, 104) and type(hp) is int and hp > 0:
            result['boss_hp'] = hp
        board = evidence.get('bossBoard')
        if phase in (6, 104) and isinstance(board, list) and board:
            result.update(boss_official=[{**row, 'source': '客户端榜单'} for row in board],
                          boss_status='observed')
        damage = _seat_counts(evidence.get('bossDamage'))
        if phase in (7, 8) and isinstance(damage, dict) and damage and (
                known_boss or (scheduled_boss and any(value > 0 for value in damage.values()))):
            result.update(boss_settlement=dict(damage), boss_damage=dict(damage), boss_settlement_source='memory_scene',
                          boss_ended=True, boss_status='settlement')
        return result

    @classmethod
    def _merge_boss_settlement(cls, row: dict, totals: dict | None, *, resolver=None, number=1) -> None:
        source = row.get('boss_settlement_source')
        if row.get('boss_settlement') and source != 'protocol_scene':
            states = dict(row.get('sourceStates', {}))
            # Keep provenance per seat: a prior protocol supplement must not
            # become a memory candidate during the next partial scene read.
            origins = row.get('boss_settlement_sources', {})
            memory = {seat: value for seat, value in row['boss_settlement'].items()
                      if origins.get(seat, 'memory') == 'memory'}
            selected = (resolver or SourceResolver()).seats('boss_settlement', memory, totals,
                                                           number=number, states=states)
            row.update(boss_settlement=selected, boss_damage=dict(selected), sourceStates=states,
                       boss_settlement_sources={seat: states[f'boss_settlement.{seat}']['source'] for seat in selected})
            cls._add_boss_percent(row)
            return
        if totals:
            row.update(boss_settlement=dict(totals), boss_damage=dict(totals), boss_settlement_source='protocol_scene',
                       boss_ended=True, boss_status='settlement')
            cls._add_boss_percent(row)
        elif source == 'protocol_scene':
            for field in ('boss_settlement', 'boss_damage', 'boss_settlement_source', 'boss_ended', 'boss_status',
                          'boss_percent', 'boss_percent_source'):
                row.pop(field, None)
            if row.get('boss_official'):
                row['boss_status'] = 'observed'

    @staticmethod
    def _add_boss_percent(round_data: dict) -> None:
        hp = round_data.get('boss_hp')
        if type(hp) is not int or hp <= 0:
            return
        damage = round_data.get('boss_settlement')
        if not damage:
            return
        round_data['boss_percent'] = {
            seat: floor(single_precision(single_precision(single_precision(value) / single_precision(hp)) * 100))
            for seat, value in damage.items()
        }
        round_data['boss_percent_source'] = 'settlement_damage_over_boss_hp'
