"""Retain verified preparation forecasts for the selected match and view."""
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable
import json

from .garrison_report_power import load_power_catalog
from .garrison_shop import load_garrison_catalog
from .garrison_shop_history import _memory_weight


_SAVED_ROW_FIELDS = ('enemyId', 'count', 'actionIndex', 'typeCode', 'source', 'name', 'firstSeenRound')
_CHECKPOINT_LIMIT = 512 * 1024


def _round_number(value: object) -> bool:
    return type(value) is int and 1 <= value <= 99


def _planned(item: dict) -> bool:
    count = item.get('count')
    return type(count) is int and count > 0


class EnemyForecast:
    def __init__(self, enemy_name: Callable[[str], str | None] | None = None) -> None:
        self._enemy_name = enemy_name
        self._session = None
        self._opening: dict[int, list[dict]] = {}
        self._views: dict[tuple[int, int], dict[int, list[dict]]] = {}
        self._calendar: set[int] = set()
        self._boss_rounds: dict[str, int] = {}
        self._boss_enemies: dict[str, dict] = {}
        self._templates: dict[str, dict] = {}
        self._bosses: dict[str, dict] = {}
        self._protocol_rows: dict[int, list[dict]] = {}
        self._protocol_bosses: dict[str, dict] = {}
        self._coverage: dict[tuple[int, int], dict[int, dict]] = {}
        self._wire_coverage: dict[int, dict] = {}
        self._wire_bosses: dict[str, dict] = {}
        self._restored: tuple[dict, ...] = ()
        self._enhanced = False
        self._diagnostic = None
        self._conflicts: dict[int, tuple] = {}
        self._own_plan: dict | None = None
        self._own_board: tuple[int, int] | None = None
        self._own_coverage = None
        self._budget = None
        self._retained_bytes: dict[tuple, int] = {}
        self._capacity_reported = False
        self._checkpoint_capacity_reported = False
        self._wire_revision = None
        self._checkpoint = None
        self._checkpoint_ready = False
        self.revision = 0

    def configure_pc(self, *, checkpoint=None, diagnostic=None, budget=None) -> None:
        self._enhanced = True
        self._diagnostic = diagnostic
        self._budget = budget
        if isinstance(checkpoint, dict) and type(checkpoint.get('version')) is int:
            if checkpoint['version'] == 1 and (saved := self._compact(checkpoint)):
                self._restored = (saved,)
            elif checkpoint['version'] == 2:
                self._restored = tuple(
                    {**saved, 'bossSource': source}
                    for source in ('memory', 'protocol')
                    if isinstance(layer := checkpoint.get(source), dict)
                    and layer.get('seat') == checkpoint.get('seat')
                    and (saved := self._compact(layer, source=source))
                )

    def close(self):
        if self._budget:
            self._budget.replace(('forecast', id(self)), 0)
        self._retained_bytes.clear()

    def bind(self, session):
        """Adopt an identity-verified pregame projector without resetting its pages."""
        self._session = session

    def observe(self, session: str, value: dict, protocol_opening: list[dict] | None = None,
                *, protocol_scene: bool = False, wire=None, observed_at=None) -> dict | None:
        if session != self._session:
            enhanced, restored, diagnostic, budget = self._enhanced, self._restored, self._diagnostic, self._budget
            self.close()
            self.__init__(self._enemy_name)
            self._enhanced, self._restored, self._diagnostic, self._budget = enhanced, restored, diagnostic, budget
            self._session = session
            catalog = load_garrison_catalog()
            stage_id = value.get('stageId')
            activity = catalog.get('activity', '')
            if activity and isinstance(stage_id, str) and stage_id.startswith(activity + '_'):
                self._boss_rounds = catalog.get('battleRounds', {}).get(value.get('modeId'), {})
                self._boss_enemies = catalog.get('bossEnemies', {})
                power = load_power_catalog()
                version = catalog.get('resourceVersion')
                if version and power.get('activityId') == activity and power.get('resourceVersion') == version:
                    self._templates = power.get('templates', {})
            last = max(self._boss_rounds.values(), default=0)
            if _round_number(last):
                self._calendar.update(range(1, last + 1))
        source = {} if protocol_scene else value.pop('enemyForecast', None) or {}
        if self._enhanced:
            return self._observe_pc(value, source, protocol_opening, wire, observed_at)
        round_number = value.get('round')
        if _round_number(round_number):
            self._calendar.add(round_number)
        self._calendar.update(number for number in source.get('rounds', ()) if _round_number(number))
        for role, key in (('boss', 'bossId'), ('hidden', 'hiddenBossId')):
            boss = source.get(key)
            if isinstance(boss, str) and boss:
                number = self._boss_rounds.get(role)
                if self._bosses.get(role, {}).get('id') != boss:
                    self._bosses[role] = self._boss(boss, number)
                if _round_number(number):
                    self._calendar.add(number)

        seat, observed = value.get('selfSeat'), value.get('observedSeatCode')
        items = source.get('items', ())
        opening = value.get('phase') in (0, 1)
        if opening:
            self._update_rows(self._opening, [item for item in items if item.get('source') == 'level_manager'],
                              None, None, round_number)
        if protocol_opening:
            self._update_rows(self._opening, protocol_opening, None, None, round_number)
        rows = {}
        own_view = opening or (type(seat) is int and type(observed) is int and observed in (seat, -1))
        if observed == -1 and str(value.get('modeId', '')).startswith(('mode_single_', 'mode_training_')):
            observed = seat
        protocol_view = type(seat) is int and observed == seat
        if protocol_scene and protocol_view and (plan := value.get('enemyPlan')):
            self._calendar.update(number for number in plan.get('rounds', ()) if _round_number(number))
            for number, entries in plan.get('byRound', {}).items():
                if _round_number(number) and entries:
                    self._calendar.add(number)
                    self._protocol_rows[number] = entries
            self._protocol_bosses.update(plan.get('bosses', {}))
        if type(seat) is int and 0 <= seat <= 8 and type(observed) is int and -1 <= observed <= 8:
            rows = self._views.setdefault((seat, observed), {})
            if own_view:
                for number, plan in self._opening.items():
                    if number not in rows or (plan[0].get('source') == 'protocol_opening' and
                            all(item.get('source') in ('level_manager', 'protocol_opening') for item in rows[number])):
                        self._update_rows(rows, [{**item, 'round': number} for item in plan], None, None)
            if not protocol_scene:
                self._update_rows(rows, items, round_number, value.get('enemyPreview'))
        elif own_view:
            rows = self._opening
        # Protocol snapshots can add verified rounds without replacing the memory plan for this board.
        bosses = {**self._protocol_bosses, **self._bosses}
        if not self._calendar and not bosses:
            return None
        return {'rounds': sorted(self._calendar),
                'byRound': {**(self._protocol_rows if protocol_view else {}), **rows}, 'bosses': bosses}

    def _observe_pc(self, value, source, protocol_opening, wire, observed_at):
        seat, observed, number = (value.get(field) for field in ('selfSeat', 'observedSeatCode', 'round'))
        opening = number == 0 and value.get('phase') in (0, 1)
        solo = str(value.get('modeId', '')).startswith(('mode_single_', 'mode_training_'))
        if observed == -1 and solo:
            observed = seat
        if opening and observed == -1:
            # The level manager is public before a board has been selected.
            # Scene sync has no seat proof here and cannot seed the local view.
            observed = seat
            source = {**source, 'items': [row for row in source.get('items', ())
                                         if row.get('source') == 'level_manager'],
                      'roundStates': {n: s for n, s in source.get('roundStates', {}).items()
                                      if s.get('source') != 'scene_sync'}}
        board = seat, observed
        rows = self._views.setdefault(board, {})
        coverage = self._coverage.setdefault(board, {})
        if self._restored:
            self._restore_layers(seat)
        items = defaultdict(list)
        for row in source.get('items', ()):
            if _round_number(row.get('round')) and row.get('enemyId') and _planned(row):
                row_number = row['round']
                items[row_number].append({k: v for k, v in row.items() if k != 'round'})
        states = source.get('roundStates', {})
        for n in sorted(items.keys() | states.keys()):
            state = states.get(n, {})
            self._record(rows, coverage, n, items[n], state.get('state', 'partial'), 'memory', observed_at,
                         number, state.get('reason'))
        preview = value.get('_memoryPreview')
        if preview and _round_number(number):
            if counted := [{**r, 'source': 'scene_sync'} for r in preview if r.get('enemyId') and _planned(r)]:
                self._record(rows, coverage, number, counted, 'partial', 'memory', observed_at, number)
            details = [r for r in preview if r.get('enemyId') and isinstance(r.get('preview'), dict)]
            if details and rows.get(number):
                # The current battle can decorate a verified batch, while a
                # partial set of live objects cannot replace the round plan.
                matches = Counter(r['enemyId'] for r in rows[number])
                attributes = {r['enemyId']: r['preview'] for r in details}
                updated = [{**r, 'preview': attributes[r['enemyId']]}
                           if matches[r['enemyId']] == 1 and r['enemyId'] in attributes else r for r in rows[number]]
                if updated != rows[number] and self._reserve(rows, number, updated):
                    rows[number] = updated
        revision = (wire.scope.session, wire.version, wire.closed) if wire is not None else None
        wire_changed = revision != self._wire_revision
        self._wire_revision = revision
        if wire is None and wire_changed:
            for n, state in self._wire_coverage.items():
                if n in self._protocol_rows:
                    self._wire_coverage[n] = {**state, 'state': 'last_known'}
        if wire is not None and wire_changed:
            plan = (wire.business or {}).get('enemyPlan') or {}
            wire_rounds = plan.get('byRound', {})
            wire_states = plan.get('roundStates', {})
            for n in sorted(wire_rounds.keys() | wire_states.keys()):
                entries = wire_rounds.get(n, [])
                state = wire_states.get(n, {})
                reading = state.get('verified') or ('partial' if state.get('state') == 'last_known'
                                                    else state.get('state', 'partial'))
                self._record(self._protocol_rows, self._wire_coverage, n, entries, reading,
                             'protocol', state.get('observedAt') or wire.observed_at, None,
                             state.get('reason'), historical=wire.closed or state.get('state') == 'last_known')
            self._calendar.update(n for n in plan.get('rounds', ()) if _round_number(n))
            self._wire_bosses.update(plan.get('bosses', {}))
            self._checkpoint_ready = False
        for role, field in (('boss', 'bossId'), ('hidden', 'hiddenBossId')):
            boss = source.get(field)
            if boss and self._bosses.get(role, {}).get('id') != boss:
                self._bosses[role] = self._boss(boss, self._boss_rounds.get(role))
                self._checkpoint_ready = False
        if protocol_opening and wire_changed:
            opening_rows = defaultdict(list)
            for row in protocol_opening:
                if _round_number(row.get('round')) and _planned(row) and row.get('enemyId'):
                    opening_rows[row['round']].append({k: v for k, v in row.items() if k != 'round'})
            for n, entries in opening_rows.items():
                self._record(self._protocol_rows, self._wire_coverage, n, entries, 'partial', 'protocol',
                             wire.observed_at if wire else None, None)
        self._calendar.update(n for n in source.get('rounds', ()) if _round_number(n))
        if _round_number(number):
            self._calendar.add(number)
        own = observed == seat
        bosses = {**(self._wire_bosses if own else {}), **self._bosses}
        for boss in bosses.values():
            if _round_number(boss.get('round')):
                self._calendar.add(boss['round'])
        if not self._calendar and not bosses:
            return None
        result, round_states = {}, {}
        for n in sorted(self._calendar | coverage.keys() | (self._wire_coverage.keys() if own else set())):
            memory = coverage.get(n, {})
            protocol = self._wire_coverage.get(n, {}) if own else {}
            memory_rows, wire_rows = rows.get(n, []), self._protocol_rows.get(n, []) if own else []
            memory_verified = memory.get('verified') in ('complete', 'empty')
            if memory_verified:
                if protocol.get('verified') in ('complete', 'empty') and not self._same_rows(memory_rows, wire_rows):
                    self._log_conflict(n, memory, protocol)
                result[n], round_states[n] = memory_rows, memory
            elif memory_rows:
                merged = self._merge_rows(memory_rows, wire_rows, add=protocol.get('verified') == 'complete')
                result[n], round_states[n] = merged, memory if merged == memory_rows else {**memory, 'supplemented': True}
            elif protocol.get('state') != 'unavailable' and protocol:
                result[n], round_states[n] = wire_rows, protocol
            else:
                round_states[n] = memory or {'state': 'unavailable'}
        plan = {'rounds': list(round_states), 'byRound': result, 'bosses': bosses, 'roundStates': round_states}
        if own:
            self._own_board = board
            own_plan = {**plan, 'seat': seat}
            if self._own_plan != own_plan:
                # A changing detail frame does not warrant a write by itself.
                structure = lambda p: {n: [(r['enemyId'], r['count'], self._batch_key(r)) for r in rows]
                                       for n, rows in p.get('byRound', {}).items()}
                previous = self._own_plan or {}
                if structure(previous) != structure(plan) or previous.get('bosses') != bosses:
                    self.revision += 1
                self._own_plan = own_plan
                self._checkpoint_ready = False
            if _round_number(number) and self._diagnostic:
                signature = tuple((n, s['state'], s.get('source'), s.get('reason')) for n, s in round_states.items())
                if self._own_coverage != signature:
                    self._own_coverage = signature
                    self._diagnostic('info', 'garrison.pc.forecast_coverage', '卫戍回合预告覆盖状态变化',
                        memory_rounds=sorted(rows), protocol_rounds=sorted(self._protocol_rows),
                        published_rounds=sorted(result),
                        unavailable_rounds=[n for n, s in round_states.items() if s['state'] == 'unavailable'],
                        partial_rounds=[n for n, s in round_states.items() if s['state'] == 'partial'],
                        retained_rounds=[n for n, s in round_states.items() if s['state'] == 'last_known'],
                        reasons={str(n): s['reason'] for n, s in round_states.items() if s.get('reason')})
        return plan

    def _restore_layers(self, seat: int) -> None:
        own_board = seat, seat
        for layer in self._restored:
            if layer['seat'] != seat:
                continue
            for number, entries in layer['byRound'].items():
                state = layer['roundStates'][number]
                protocol = state['source'] == 'protocol'
                rows = self._protocol_rows if protocol else self._views.setdefault(own_board, {})
                states = self._wire_coverage if protocol else self._coverage.setdefault(own_board, {})
                if number not in rows and self._reserve(rows, number, entries):
                    rows[number] = entries
                    states[number] = state
            bosses = self._wire_bosses if layer.get('bossSource') == 'protocol' else self._bosses
            for role, boss in layer['bosses'].items():
                bosses.setdefault(role, boss)
        self._restored = ()

    def _record(self, rows, coverage, number, entries, state, source, at, current, reason=None, *, historical=False):
        if not _round_number(number):
            return
        before = coverage.get(number, {})
        if state == 'unavailable':
            if reason != 'scan_pending' or not before:
                coverage[number] = ({**before, 'state': 'last_known', 'reason': reason} if number in rows
                                    else {'state': 'unavailable', 'reason': reason})
            return
        entries = [r for r in entries if isinstance(r, dict) and r.get('enemyId') and _planned(r)]
        if not entries and state != 'empty':
            return
        previous = rows.get(number, [])
        verified = state if state in ('complete', 'empty') else before.get('verified')
        if before.get('verified') in ('complete', 'empty') and state not in ('complete', 'empty'):
            if historical and before.get('state') != 'last_known':
                coverage[number] = {**before, 'state': 'last_known'}
            return
        updated = [] if state == 'empty' else self._merge_rows(
            previous, entries, replace=state == 'complete')
        named = []
        for row in updated:
            name = row.get('name') or (self._name(row['enemyId']) if source == 'memory' else None)
            first_seen = row.get('firstSeenRound', current)
            named.append({**row, **({'name': name} if name else {}),
                          **({'firstSeenRound': first_seen} if type(first_seen) is int else {})})
        if (historical and named == previous and before.get('state') not in (None, 'last_known')
                and before.get('verified') == verified and before.get('reason') == reason):
            coverage[number] = {**before, 'state': 'last_known'}
        elif (named != previous or before.get('state') != ('last_known' if historical else state)
              or not before or before.get('reason') != reason):
            if not self._reserve(rows, number, named):
                if not before:
                    coverage[number] = {'state': 'unavailable', 'reason': 'capacity'}
                return
            rows[number] = named
            coverage[number] = {'state': 'last_known' if historical else state, 'source': source,
                                'observedAt': at, 'sourceFrame': None, 'verified': verified}
            if reason:
                coverage[number]['reason'] = reason

    def _reserve(self, rows, number, entries):
        key = id(rows), number
        amount = _memory_weight(entries) + 512
        total = sum(self._retained_bytes.values()) - self._retained_bytes.get(key, 0) + amount
        if total > 4 * 1024 * 1024 or self._budget and not self._budget.replace(('forecast', id(self)), total):
            if self._diagnostic and not self._capacity_reported:
                self._diagnostic('warn', 'garrison.pc.forecast_capacity', '卫戍预告超出工作预算，保留已有预告',
                                 code='UI.CAPACITY_EXCEEDED', round=number, requested_bytes=total)
            self._capacity_reported = True
            return False
        self._retained_bytes[key] = amount
        self._checkpoint_ready = False
        return True

    @staticmethod
    def _batch_key(row):
        action = row.get('actionIndex')
        return (row['enemyId'], action, row.get('typeCode')) if type(action) is int and action >= 0 else None

    @classmethod
    def _same_rows(cls, left, right):
        def counts(rows):
            return Counter((row['enemyId'], row.get('actionIndex'), row.get('typeCode'), row['count']) for row in rows)
        return counts(left) == counts(right)

    @classmethod
    def _merge_rows(cls, previous, entries, *, replace=False, add=True):
        if not previous:
            return list(entries)
        stable = {cls._batch_key(row): row for row in previous}
        seen = Counter(map(cls._batch_key, previous))
        incoming = Counter(map(cls._batch_key, entries))
        if replace:
            return [{**stable[key], **row, 'firstSeenRound': stable[key].get('firstSeenRound')}
                    if (key := cls._batch_key(row)) is not None and seen[key] == incoming[key] == 1
                    else row for row in entries]
        updates = {cls._batch_key(row): row for row in entries}
        retained = [{**updates[key], **row}
                    if (key := cls._batch_key(row)) is not None and seen[key] == incoming[key] == 1
                    else row for row in previous]
        if add:
            retained.extend(row for row in entries if (key := cls._batch_key(row)) is not None
                            and not seen[key] and incoming[key] == 1)
        return retained

    def _log_conflict(self, number, memory, protocol):
        conflict = (memory.get('observedAt'), protocol.get('observedAt'))
        if self._diagnostic and self._conflicts.get(number) != conflict:
            self._diagnostic('warn', 'garrison.pc.forecast_conflict', '卫戍回合预告来源不一致',
                             round=number, selected='memory')
            # Keep deduplication out of the public plan.
            self._conflicts[number] = conflict

    def checkpoint(self):
        if not self._checkpoint_ready:
            self._checkpoint = self._build_checkpoint()
            self._checkpoint_ready = True
        return self._checkpoint

    def _build_checkpoint(self) -> dict | None:
        board = self._own_board
        if board is None:
            return None
        seat = board[0]
        memory = self._compact({'seat': seat, 'byRound': self._views.get(board, {}),
                                'roundStates': self._coverage.get(board, {}), 'bosses': self._bosses})
        protocol = self._compact({'seat': seat, 'byRound': self._protocol_rows,
                                  'roundStates': self._wire_coverage, 'bosses': self._wire_bosses})
        if protocol is None:
            return memory
        checkpoint = {'version': 2, 'seat': seat, 'protocol': protocol}
        if memory is not None:
            checkpoint['memory'] = memory
        if self._checkpoint_size(checkpoint) <= _CHECKPOINT_LIMIT:
            return checkpoint
        if self._diagnostic and not self._checkpoint_capacity_reported:
            self._diagnostic('warn', 'garrison.pc.forecast_checkpoint_capacity',
                             '卫戍预告检查点超过预算，优先保存已有内存证据',
                             code='STORAGE.CAPACITY_EXCEEDED', limit_bytes=_CHECKPOINT_LIMIT)
            self._checkpoint_capacity_reported = True
        return memory

    @staticmethod
    def _checkpoint_size(value: dict) -> int:
        return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))

    @staticmethod
    def _compact(plan: dict, *, source: str | None = None) -> dict | None:
        seat = plan.get('seat')
        if type(seat) is not int or not 1 <= seat <= 4:
            return None
        result = {'version': 1, 'seat': seat, 'byRound': {}, 'roundStates': {}, 'bosses': {}}
        rows, states = plan.get('byRound'), plan.get('roundStates')
        if not isinstance(rows, dict) or not isinstance(states, dict) or len(rows) > 99 or len(states) > 99:
            return None
        for raw, entries in rows.items():
            number = int(raw) if isinstance(raw, str) and raw.isascii() and raw.isdigit() and len(raw) <= 2 else raw
            state = states.get(raw)
            if (not _round_number(number) or not isinstance(entries, list) or len(entries) > 4096
                    or not isinstance(state, dict)):
                continue
            origin, verified, at = (state.get(k) for k in ('source', 'verified', 'observedAt'))
            if (origin not in ('memory', 'protocol') or source is not None and source != origin
                    or not entries and verified != 'empty'):
                continue
            compact = []
            for row in entries:
                if (not isinstance(row, dict) or not _planned(row) or not isinstance(row.get('enemyId'), str)
                        or not row['enemyId'] or len(row['enemyId']) > 128):
                    continue
                item = {k: row[k] for k in _SAVED_ROW_FIELDS if k in row and
                        (type(row[k]) is int or isinstance(row[k], str) and len(row[k]) <= 128)}
                detail = row.get('preview')
                if isinstance(detail, dict) and type(detail.get('sourceFrame')) is int:
                    item['preview'] = {key: detail[key] for key in ('sourceFrame', 'hp', 'maxHp', 'attack',
                        'defense', 'resistance') if type(detail.get(key)) in (int, float)}
                compact.append(item)
            if len(compact) != len(entries):
                continue
            result['byRound'][number] = compact
            result['roundStates'][number] = {'state': 'last_known', 'source': origin, 'sourceFrame': None,
                'observedAt': at if isinstance(at, str) and len(at) < 40 else None,
                'verified': verified if verified in ('complete', 'empty') else None}
        bosses = plan.get('bosses')
        if isinstance(bosses, dict):
            result['bosses'] = {role: {k: v for k, v in boss.items()
                if k in ('id', 'round', 'enemyId', 'portraitEnemyId', 'name')
                and (type(v) is int or isinstance(v, str) and len(v) <= 128)}
                for role, boss in bosses.items() if role in ('boss', 'hidden') and isinstance(boss, dict)}
        return result if (result['byRound'] or result['bosses']) and EnemyForecast._checkpoint_size(
            result) <= _CHECKPOINT_LIMIT else None

    def _boss(self, boss_id: str, number: int | None) -> dict:
        boss = {'id': boss_id, 'round': number}
        template = self._boss_enemies.get(boss_id, {})
        enemy = template.get('enemyId')
        if not enemy:
            return boss
        boss['enemyId'] = enemy
        handbook = template.get('handbookEnemyId')
        if handbook:
            boss['portraitEnemyId'] = handbook
        name = self._name(enemy) or (self._name(handbook) if handbook else None)
        if name:
            boss['name'] = name
        return boss

    def _name(self, enemy: str) -> str | None:
        name = self._enemy_name(enemy) if self._enemy_name is not None else None
        return name or self._templates.get(enemy, {}).get('name')

    def _update_rows(self, rows: dict[int, list[dict]], source: Iterable[dict],
                     round_number: int | None, current: list[dict] | None, seen: int | None = None) -> None:
        observed: dict[int, list[dict]] = defaultdict(list)
        for item in source:
            number = item.get('round')
            if not _round_number(number) or not item.get('enemyId'):
                continue
            if not _planned(item):
                continue
            observed[number].append({k: v for k, v in item.items() if k != 'round'})
        observed = {number: items for number, items in observed.items()
                    if not self._keep_saved(rows.get(number, []), items)}
        if _round_number(round_number) and current:
            confirmed = [
                {**item, 'source': 'scene_sync'} if _planned(item)
                else {'enemyId': item['enemyId'], 'preview': item['preview'], 'name': item.get('name')}
                for item in current if item.get('enemyId') and (_planned(item) or isinstance(item.get('preview'), dict))
            ]
            if confirmed:
                self._update_current(observed, rows, round_number, confirmed)

        for number, items in observed.items():
            self._calendar.add(number)
            previous = rows.get(number, [])
            # Preview attributes can be absent during transition. Keep their
            # original frame on the exact same plan row.
            grouped = defaultdict(deque)
            for item in previous:
                grouped[self._key(item)].append(item)
            updated = []
            for item in items:
                matches = grouped[self._key(item)]
                prior = matches.popleft() if matches else {}
                entry = {**prior, **item}
                first = prior.get('firstSeenRound', item.get('firstSeenRound'))
                observed_in = round_number if seen is None else seen
                if first is not None:
                    entry['firstSeenRound'] = first
                elif type(observed_in) is int and observed_in >= 0:
                    entry['firstSeenRound'] = observed_in
                if not entry.get('name'):
                    name = self._name(entry['enemyId'])
                    if name:
                        entry['name'] = name
                updated.append(entry)
            rows[number] = updated

    def _keep_saved(self, previous: list[dict], incoming: list[dict]) -> bool:
        if not previous or any(item.get('source') != 'level_manager' for item in incoming):
            return False
        planned = [item for item in previous if _planned(item)]
        if any(item.get('source') in ('scene_sync', 'protocol_opening') for item in planned):
            return True
        # Reused game objects can leave only part of the old round readable.
        return bool(Counter(map(self._key, planned)) - Counter(map(self._key, incoming)))

    @staticmethod
    def _update_current(observed: dict[int, list[dict]], rows: dict[int, list[dict]],
                        number: int, confirmed: list[dict]) -> None:
        if any(_planned(item) for item in confirmed):
            observed[number] = confirmed
            return
        # A spawned preview object can have stats without a matched plan row.
        # Such evidence may supplement the plan without replacing its batches.
        planned = observed.get(number, rows.get(number, []))
        counts = Counter(row['enemyId'] for row in planned)
        details = {item['enemyId']: item for item in confirmed}
        observed[number] = [
            {**row, 'preview': details[row['enemyId']]['preview']}
            if counts[row['enemyId']] == 1 and row['enemyId'] in details else row
            for row in planned
        ] + [item for item in confirmed if item['enemyId'] not in counts]

    @staticmethod
    def _key(item: dict) -> tuple:
        return tuple(item.get(key) for key in ('enemyId', 'actionIndex', 'typeCode', 'count'))
