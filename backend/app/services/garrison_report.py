"""Accumulate verified, round-scoped evidence for the local garrison report."""
from collections import Counter
from math import floor

from .garrison_events import PREPARATION_PHASES
from .garrison_protocol_report import merge_piece_observations, merge_squad_observations
from .garrison_report_power import load_power_catalog, single_precision, wave_power
from .garrison_shop import garrison_catalog_key, load_garrison_catalog


_PHASES = {
    1: 'loading', 2: 'special_prep', 3: 'prep', 4: 'self', 5: 'assist',
    6: 'boss', 7: 'settle', 8: 'end', 9: 'pause', 100: 'battle_wait',
    101: 'boss_wait', 102: 'prep', 103: 'special_prep', 104: 'boss',
}
_SEATS = (1, 2, 3, 4)
_SEAT_IDS = {str(seat): seat for seat in _SEATS}
_ROUND_IDS = {str(number): number for number in range(1, 100)}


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
        self._protocol_capture: dict = {}
        self._last_squad_input: tuple | None = None
        self._memory_costs: dict[int, dict] = {}

    def set_resume(self, report: dict | None) -> None:
        """暂存一份本局已落盘的战报，供下一次会话切换时续接。

        Timeline 重启会丢失内存战报；只要同一局（关卡 + 随机种子一致）已有
        归档，就在建立新会话时把它作为初始历史，而不是从空开始。
        """
        self._resume = report if isinstance(report, dict) else None

    def _resume_into(self, value: dict) -> None:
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
                restored = {**row, **self._rounds.get(number, {})}
                # JSON stringifies seats. Live leak/assist reconciliation keys
                # by integer seat; keep independent observations for other seats.
                for field in ('leaks', 'leak_minimums', 'assists', 'assists_others', 'protocol_self_leaks', 'seat_connections'):
                    previous = row.get(field)
                    if field in row:
                        previous = previous if isinstance(previous, dict) else {}
                        current = self._rounds.get(number, {}).get(field) or {}
                        restored[field] = {_SEAT_IDS[str(seat)]: count for seat, count
                                           in (*previous.items(), *current.items())
                                           if str(seat) in _SEAT_IDS and type(count) is int and count >= 0}
                self._rounds[number] = restored
                self._resumed_rounds[number] = dict(restored)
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
                seed: int | None = None) -> dict | None:
        """Consume private IPC evidence and publish a match-local report view."""
        evidence = value.pop('reportEvidence', None) or {}
        if session != self._session:
            self.__init__()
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
        if getattr(self, '_resume', None):
            self._resume_into({'stageId': value.get('stageId'), 'stageSeed': seed})
        number, phase = value.get('round'), value.get('phase')
        if type(number) is not int or not 1 <= number <= 99:
            number = self._last_round if phase == 8 else None
            settlement = evidence.get('settlement')
            # Preserve terminal evidence only when its independent round agrees.
            same_round = number and isinstance(settlement, dict) and settlement.get('round') == number
            evidence = {'settlement': settlement} if same_round else {}
        if number is None or phase not in _PHASES:
            return None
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
            self._record_cost(number - 1, evidence.get('hpCosts'), plan)
        skip_evidence = (self._protocol_rounds.get(number, {}).get('protocol_skip_active_seats')
                         or round_data.get('skip_witness_seats'))
        self._record_self_battle(number, round_data, evidence.get('selfBattle'))
        local_changed = round_data.get('local_result') != previous.get('local_result')
        if phase == 5:
            self._observed_assist_rounds.add(number)
            context = evidence.get('escapeContext') or {}
            items = context.get('items', evidence.get('escapes'))
            if isinstance(context.get('participants'), list):
                round_data['assist_participants'] = sorted(set(context['participants']) & set(_SEATS))
            if isinstance(items, list):
                self._merge_escapes(number, items)
            if isinstance(items, list) or skip_evidence or local_changed:
                self._reconcile_escapes(number, round_data)
        elif local_changed or (skip_evidence and connections != previous.get('seat_connections', {})):
            self._reconcile_escapes(number, round_data)
        self._record_waves(number, round_data, plan)
        if phase in (6, 104):
            self._observed_boss_rounds.add(number)
        settlement = evidence.get('settlement')
        if phase in (7, 8) and isinstance(settlement, dict) and settlement.get('round') == number:
            self._record_settlement(number, settlement)
        known_boss = number in self._observed_boss_rounds or previous.get('boss_status') == 'settlement' or (
            self._settlement and self._settlement['round'] == number and bool(self._settlement.get('bosses')))
        round_data.update(self._boss_fields(phase, evidence, bool(known_boss), number in self._boss_rounds))
        if round_data.get('boss_settlement'):
            round_data['boss_status'] = 'settlement'
        self._add_boss_percent(round_data)
        self._rounds[number] = round_data
        self._apply_protocol(session, protocol, plan)
        return {
            'captureSessionId': session, 'records': value.get('records', ()),
            'players': dict(self._players),
            'hp': dict(self._hp), 'eliminated': dict(self._eliminated), 'settlement': self._settlement,
            'capture': {**self._protocol_capture, 'match': session, 'round': number, 'self': self._self,
                        'source': 'timeline_memory',
                        'stageId': value.get('stageId'), 'modeId': value.get('modeId'), 'stageSeed': seed,
                        'boss_rounds': list(self._boss_rounds)},
            'rounds': dict(self._rounds),
        }

    def refresh_protocol(self, report: dict, protocol: dict, plan: dict | None) -> dict:
        session = report.get('captureSessionId')
        if session != self._session:
            return report
        self._apply_protocol(session, protocol, plan)
        return {**report, 'capture': {**report['capture'], **self._protocol_capture}, 'rounds': dict(self._rounds)}

    def _apply_protocol(self, session: str, protocol: dict | None, plan: dict | None) -> None:
        if not protocol:
            return
        self._protocol_capture.update(protocol.get('capture', {}))
        if protocol.get('session') != session:
            return
        self._record_squad_names(protocol.get('squad_names'))
        for number, source in protocol.get('rounds', {}).items():
            prior = self._rounds.get(number)
            if source is self._protocol_rounds.get(number) or (prior is None and 'protocol_phase' not in source):
                continue
            row = {**prior} if prior is not None else {'phase': source['protocol_phase']}
            for key in ('boss_uplink_rows', 'boss_uplink', 'boss_uplink_dropped', 'boss_protocol_rank',
                        'boss_milestones', 'protocol_pieces', 'protocol_piece_mode'):
                if key in source:
                    row[key] = source[key]
            saved = self._resumed_rounds.get(number, {})
            if ('protocol_pieces' in source and isinstance(saved.get('protocol_pieces'), (list, tuple))
                    and saved.get('protocol_piece_mode') == source['protocol_piece_mode']):
                row['protocol_pieces'], _ = merge_piece_observations(saved['protocol_pieces'], source['protocol_pieces'])
            if 'boss_hp' not in row and 'protocol_boss_hp' in source:
                row['boss_hp'] = source['protocol_boss_hp']
                self._add_boss_percent(row)
            if 'protocol_boss_settlement' in source:
                self._merge_boss_settlement(row, source['protocol_boss_settlement'])
            local = source.get('protocol_self_finish')
            if local and local[0] == self._self:
                row['protocol_self_leaks'] = {local[0]: len(local[1])}
                if local[0] not in row.get('leaks', {}):
                    self._record_self_battle(number, row, {'seat': local[0], 'finished': True, 'escapedIds': list(local[1])})
            if costs := source.get('protocol_hp_costs'):
                row['hp_costs'] = {**row.get('hp_costs', {}), **{str(seat): value for seat, value in costs.items()},
                                   **self._memory_costs.get(number, {})}
            self._merge_escapes(number, tuple({key: value for key, value in item.items() if key != 'killer'}
                                              for item in source.get('protocol_assists', ())))
            self._protocol_rounds[number] = source
            self._reconcile_escapes(number, row)
            self._record_waves(number, row, plan)
            self._rounds[number] = row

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

    def _record_cost(self, number: int, costs: object, plan: dict | None) -> None:
        if not isinstance(costs, dict) or not costs:
            return
        row = self._rounds.get(number, {})
        self._memory_costs[number] = {**self._memory_costs.get(number, {}), **costs}
        hp_costs = {**row.get('hp_costs', {}), **self._memory_costs[number]}
        updated = {**row, 'phase': 'settle', 'hp_costs': hp_costs}
        skip_evidence = self._protocol_rounds.get(number, {}).get('protocol_skip_active_seats')
        if (skip_evidence or row.get('skip_witness_seats')) and hp_costs != row.get('hp_costs'):
            self._reconcile_escapes(number, updated)
            self._record_waves(number, updated, plan)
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
        if not isinstance(result, dict) or result.get('seat') != self._self or result.get('finished') is not True:
            return
        seat = result['seat']
        instances = result.get('escapedIds')
        if (seat not in _SEATS or not isinstance(instances, list)
                or any(type(item) is not int or item <= 0 for item in instances)
                or len(set(instances)) != len(instances)):
            return
        details = {row['instance']: row for row in result.get('escapedEnemies') or ()}
        self._merge_escapes(number, [{**details.get(instance, {}), 'instance': instance, 'owner': seat,
                                     'token': False} for instance in instances])
        round_data['local_result'] = {**result, 'round': number}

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
            update = {**previous, **{name: value for name, value in item.items() if value is not None}}
            if previous.get('killer') in _SEATS and item.get('killer') not in _SEATS:
                update['killer'] = previous['killer']
            rows[key] = update
        return rows

    def _reconcile_escapes(self, number: int, round_data: dict) -> None:
        source = self._protocol_rounds.get(number, {})
        rows = self._escapes.get(number, {})
        leaks = Counter(owner for owner, _ in rows)
        saved = self._resumed_rounds.get(number, {})
        saved_inferred = saved.get('inferred_no_leak', ())
        totals = {seat: count for seat, count in saved.get('leaks', {}).items() if seat not in saved_inferred}
        wire_totals = source.get('protocol_leak_totals') or {}
        totals.update(wire_totals)
        confirmed = {seat: value for seat, value in totals.items() if type(value) is int and leaks[seat] <= value}
        local = round_data.get('local_result')
        if local is not None:
            seat, count = local['seat'], len(local['escapedIds'])
            protocol_count = round_data.get('protocol_self_leaks', {}).get(seat, count)
            if count >= leaks[seat] and wire_totals.get(seat, count) == protocol_count == count:
                confirmed[seat] = count
            else:
                confirmed.pop(seat, None)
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
        credited = {(row['owner'], row['instance']): row['killer'] for row in source.get('protocol_assists', ())
                    if row.get('token') is False and row.get('killer') in _SEATS}
        assist_rows = {key: {**row, 'killer': credited[key]} if key in credited else row for key, row in rows.items()}
        self._reconcile_assists(number, round_data, source, assist_rows)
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

    def _reconcile_assists(self, number: int, round_data: dict, source: dict, rows: dict) -> None:
        final = source.get('protocol_help_final')
        active = source.get('protocol_active_seats', ())
        observed = {(owner, instance, row['killer']) for (owner, instance), row in rows.items()
                    if row.get('killer') in _SEATS}
        complete = (final is not None and source.get('protocol_leak_totals') is not None
                    and all(seat in round_data.get('leaks', {}) for seat in active)
                    and observed.issubset(final) and all(owner in active and killer in active for owner, _, killer in observed))
        skipped = (source.get('protocol_help_skipped') is True and source.get('protocol_phase') != 'assist'
                   and number not in self._observed_assist_rounds
                   and 'protocol_assists' not in source and not observed and 'assist_participants' not in round_data)
        if not (rows or complete or skipped):
            if self._resumed_rounds.get(number, {}).get('assists_status') and not source.get('protocol_assists'):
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
        round_data.update(assists={**zeros, **assisted}, assists_status=status,
                          assists_others={**zeros, **across_seats}, assists_others_status=status,
                          assist_pairs=[{'killer': killer, 'owner': owner, 'count': count}
                                        for (killer, owner), count in sorted(pairs.items())])
        if skipped:
            round_data['skipped_hp_costs'] = {str(seat): value for seat, value in source['protocol_hp_costs'].items()}
        else:
            round_data.pop('skipped_hp_costs', None)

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
        damage = evidence.get('bossDamage')
        if phase in (7, 8) and isinstance(damage, dict) and damage and (
                known_boss or (scheduled_boss and any(value > 0 for value in damage.values()))):
            result.update(boss_settlement=dict(damage), boss_damage=dict(damage), boss_settlement_source='memory_scene',
                          boss_ended=True, boss_status='settlement')
        return result

    @classmethod
    def _merge_boss_settlement(cls, row: dict, totals: dict | None) -> None:
        source = row.get('boss_settlement_source')
        if row.get('boss_settlement') and source != 'protocol_scene':
            return  # Includes memory settlements saved before provenance was added.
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
