"""Keep bounded, unnamed Boss settlement evidence until this socket supplies a roster."""
from dataclasses import dataclass, replace
from time import monotonic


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
