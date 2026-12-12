"""Keep bounded, unnamed Boss settlement evidence until this socket supplies a roster."""
from dataclasses import dataclass, replace
from time import monotonic
from copy import deepcopy
import json
import re


class PendingSettlements:
    """Numbered transactions only, never attribute an unnumbered hit across a gap."""

    def __init__(self, budget=None):
        self.rows = []
        self.bytes = 0
        self.dropped = 0
        self.budget = budget

    def clear(self):
        self.rows.clear()
        self.bytes = 0
        if self.budget:
            self.budget.replace(('settlements', id(self)), 0)

    def offer(self, frame, number):
        event = frame.event
        now = monotonic()
        self.rows = [row for row in self.rows if now - row.observed <= 120 and number - 2 <= row.frame.event['round'] <= number]
        self.bytes = sum(row.memory_bytes for row in self.rows)
        size = len(json.dumps(event, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) * 8 + 1024
        if len(self.rows) >= 1024 or self.bytes + size > 2 * 1024 * 1024:
            self.dropped += 1
            return False
        if number - 2 <= event['round'] <= number:
            row = _PendingSettlement(now, size, replace(frame, event=deepcopy(event)))
            if self.budget and not self.budget.replace(('settlements', id(self)), 0, (*self.rows, row)):
                self.dropped += 1
                return False
            self.rows.append(row)
            self.bytes += size
            return True
        return False

    def drain(self):
        now = monotonic()
        frames = [row.frame for row in self.rows if now - row.observed <= 120]
        self.clear()
        return frames


@dataclass(frozen=True, slots=True)
class _PendingSettlement:
    observed: float
    memory_bytes: int
    frame: object


def confirm_pc_scene(frame, sample):
    """Confirm a downstream SCENE against the independent, process-owned PC snapshot."""
    event = frame.event
    if (event['round'] < 1 or event['phase'] in (0, 1, 8) or
            any(event.get(k) != sample.get(k) for k in ('round', 'phase', 'forceEndTime'))
            or not event.get('forceEndTime') or not sample.get('sceneId')):
        return None
    players = sample.get('players') or []
    roster = {p['seat']: p for p in players}
    if (len(roster) != len(players) or roster.keys() != event['seats']
            or sample.get('selfSeat') not in roster
            or any(any(row[k] != roster[row['seat']].get(k) for k in
                       ('hp', 'gameStateCode', 'connectionCode', 'gameFinished')) for row in event['scene_players'])):
        return None
    accounts = []
    for seat, player in sorted(roster.items()):
        digest = player.get('_accountDigest', '')
        if not re.fullmatch('[0-9a-f]{64}', digest):
            return None
        accounts.append((seat, bytes.fromhex(digest)))
    if len({v for _, v in accounts}) != len(accounts):
        return None
    forecast = sample.get('enemyForecast') or {}
    return replace(frame, event={
        **event, 'identity': (sample['modeId'], sample['stageId'], sample['stageSeed'], sample['selfSeat']),
        'roster_fingerprint': tuple(accounts), 'roster_accounts': tuple(accounts),
        'player_names': {i: p['name'] for i, p in roster.items()},
        'player_bands': {i: p.get('bandId') for i, p in roster.items()},
        'scene_squad_names': [], 'boss': forecast.get('bossId'), 'hidden': forecast.get('hiddenBossId'),
    })


@dataclass(frozen=True)
class _BossRound:
    seats: frozenset[int]
    observed: float
    totals: dict[int, int] | None = None


class PendingBossRounds:
    """At most the current and preceding round, on one uninterrupted TCP stream."""

    MAX_AGE_SECONDS = 180

    def __init__(self):
        self._rounds: dict[int, _BossRound] = {}

    def clear(self):
        self._rounds.clear()

    def observe(self, scene: dict) -> None:
        number, phase, seats = scene['round'], scene['phase'], scene['seats']
        now = monotonic()
        if phase in (0, 1) or any(n > number for n in self._rounds):
            self.clear()
        self._rounds = {n: row for n, row in self._rounds.items()
                        if n >= number - 1 and now - row.observed <= self.MAX_AGE_SECONDS}
        row = self._rounds.get(number)
        if phase in (6, 104) and seats:
            if row is None or row.seats != seats:
                self._rounds[number] = _BossRound(seats, now)
        elif row and phase in (7, 8):
            totals = scene.get('scene_boss_settlement')
            if seats == row.seats and totals and totals.keys() == seats and row.totals in (None, totals):
                self._rounds[number] = replace(row, totals=totals, observed=now)
            else:
                del self._rounds[number]
        elif row and phase in (2, 3, 4, 5, 100, 101, 102, 103):
            self.clear()

    def confirm(self, full: dict) -> list[tuple[int, dict]]:
        number, phase = full['round'], full['phase']
        current = self._rounds.get(number)
        if current and current.totals and phase not in (7, 8):
            self.clear()
        self.observe(full)
        roster, local = full['player_names'].keys(), full['identity'][3]
        confirmed = [(n, row.totals) for n, row in self._rounds.items()
                     if row.totals and row.seats <= roster and local in row.seats]
        self.clear()
        return confirmed
