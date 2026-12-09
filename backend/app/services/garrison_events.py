"""Track verified local combat frames and observed deployments for WebUI."""

COMBAT_PHASES = frozenset({4, 5, 6, 104})
PREPARATION_PHASES = frozenset({2, 3, 101, 102, 103})
MAX_RECORDS = 2048
# Allow the staggered opening deployments to settle during the first four seconds.
_OPENING_RECONCILE_FRAMES = 120


def source_frame(branch: dict | None) -> int | None:
    frame = (branch or {}).get('sourceFrame')
    return frame if type(frame) is int and frame >= 0 else None


class CombatFrames:
    def __init__(self) -> None:
        self.scope = None
        self.latest = None
        self.epoch = 0
        self.branch_frames = {}

    def update(self, session: str, value: dict) -> None:
        scope = (session, value['round'], value['phase'], value.get('observedSeatCode'))
        if scope != self.scope:
            self.scope, self.latest = scope, None
            self.branch_frames.clear()
            self.epoch += 1

        # The clock is guarded and read after the entity branches. It can
        # enter the new clock domain while those branches still use the old one.
        clock = source_frame(value.get('battleClock'))
        if clock is not None and self.latest is not None and clock < self.latest:
            self.branch_frames.clear()
            self.epoch += 1
        if clock is not None:
            self.latest = clock
        value['_clockEpoch'] = self.epoch
        if value['phase'] not in COMBAT_PHASES:
            return
        for key in ('battleEnemies', 'chessState'):
            if value.get(key) is None:
                continue
            frame = source_frame(value.get(key))
            # An absent sample leaves its branch watermark intact. A delayed empty
            # roster must not erase a later observation in the same battle.
            if frame is None or frame < self.branch_frames.get(key, 0) or (clock is not None and frame > clock):
                value[key] = None
            else:
                self.branch_frames[key] = frame


class DeploymentHistory:
    def __init__(self) -> None:
        self.session = None
        self.scope = None
        self.prepared = None
        self.prepared_valid = False
        self.prepared_positions = {}
        self.seen = set()
        self.active = {}
        self.last_frame = None
        self.awaiting_segment = False
        self.records = ()
        self.sequence = 0

    def interrupt(self) -> None:
        if self.last_frame is not None:
            self.awaiting_segment = True

    def observe(self, session: str, value: dict) -> tuple[dict, ...]:
        if session != self.session:
            self.__init__()
            self.session = session
        phase = value['phase']
        seat = value.get('selfSeat')
        round_key = value['round'], seat, value.get('observedSeatCode')
        if phase in PREPARATION_PHASES:
            if self.prepared != round_key:
                self.prepared_positions = {}
                self.prepared_valid = False
            self.prepared = round_key
            formation = (value.get('preparationLineup') or {}).get('items', value.get('lineup'))
            if formation is not None:
                self.prepared_valid = True
                self.prepared_positions = {
                    item['id']: (item['position']['x'], item['position']['y'])
                    for item in formation if item.get('position') is not None and item.get('onBoard') is not False
                }
        if phase not in COMBAT_PHASES or seat is None:
            return self.records

        scope = (*round_key, phase)
        first = self.scope != scope
        if first:
            # A later combat phase is a new observation baseline. Reusing the
            # preparation board here would count the initial formation twice.
            if self.scope is not None and self.scope[:3] == round_key:
                self.prepared_valid = False
            self.scope, self.seen, self.active, self.last_frame = scope, set(), {}, None
            self.awaiting_segment = False
        state = value.get('chessState')
        frame = source_frame(state)
        if frame is None or not isinstance(state.get('deployed'), list):
            if self.last_frame is not None:
                self.awaiting_segment = True
            return self.records
        stamp = value.get('_clockEpoch', 0), frame
        if self.last_frame is not None and stamp <= self.last_frame:
            return self.records
        baseline = self.last_frame is None and (
            frame > _OPENING_RECONCILE_FRAMES or self.prepared != round_key or not self.prepared_valid
        )
        previous_stamp, self.last_frame = self.last_frame, stamp
        if previous_stamp is not None and previous_stamp[0] != stamp[0]:
            self.awaiting_segment = True
            self.prepared_valid = False
        if self.awaiting_segment and not state['deployed']:
            # A reset may leave several empty snapshots before entities appear.
            return self.records
        baseline = baseline or self.awaiting_segment
        self.awaiting_segment = False
        prepared = self.prepared_positions if self.prepared == round_key and self.prepared_valid else {}
        self._observe_deployed(state['deployed'], seat, value['round'], stamp, baseline, prepared)
        return self.records

    def _observe_deployed(self, rows: list, seat: int, round_number: int,
                          stamp: tuple[int, int], baseline: bool, prepared: dict) -> None:
        events = []
        active = {}
        for row in rows:
            if row.get('seat') != seat:
                continue
            piece = row['id']
            signature = row['entityUid'], row['x'], row['y']
            active[piece] = signature
            previous = self.active.get(piece)
            matches_opening = (stamp[1] <= _OPENING_RECONCILE_FRAMES and piece not in self.seen
                               and prepared.get(piece) == (row['x'], row['y']))
            if (not baseline or matches_opening) and (previous is None or previous[0] != signature[0]):
                kind = '部署'
                if piece in self.seen:
                    kind = '重新部署'
                elif matches_opening:
                    kind = '开战部署'
                self.sequence += 1
                events.append({
                    'id': self.sequence, 'type': kind, 'round': round_number,
                    'seat': seat, 'instanceId': piece, 'chessId': row['chessId'], 'characterId': row.get('characterId'),
                    'position': {'x': row['x'], 'y': row['y']},
                    'sourceFrame': stamp[1], 'state': '首次确认',
                })
            self.seen.add(piece)
        self.active = active
        if events:
            self.records = (*self.records, *events)[-MAX_RECORDS:]
