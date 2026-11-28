"""Retain verified preparation forecasts for the selected match and view."""
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable

from .garrison_report_power import load_power_catalog
from .garrison_shop import load_garrison_catalog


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

    def observe(self, session: str, value: dict, protocol_opening: list[dict] | None = None) -> dict | None:
        if session != self._session:
            self.__init__(self._enemy_name)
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
        source = value.pop('enemyForecast', None) or {}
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
        if type(seat) is int and 0 <= seat <= 8 and type(observed) is int and -1 <= observed <= 8:
            rows = self._views.setdefault((seat, observed), {})
            if own_view:
                for number, plan in self._opening.items():
                    if number not in rows or (plan[0].get('source') == 'protocol_opening' and
                            all(item.get('source') in ('level_manager', 'protocol_opening') for item in rows[number])):
                        self._update_rows(rows, [{**item, 'round': number} for item in plan], None, None)
            self._update_rows(rows, items, round_number, value.get('enemyPreview'))
        elif own_view:
            rows = self._opening
        if not self._calendar and not self._bosses:
            return None
        return {'rounds': sorted(self._calendar), 'byRound': dict(rows),
                'bosses': dict(self._bosses)}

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
