"""Observed refresh history. Published snapshots remain immutable."""
from copy import deepcopy
from collections import OrderedDict
import json
import sys
from threading import RLock

from .garrison_shop import RefreshCounts, local_preparation_inventory, refresh_evidence, refresh_kind, same_offers
from ..storage.garrison_archive import RowChange, row_key


def _memory_weight(value, seen=None):
    seen = set() if seen is None else seen
    if id(value) in seen:
        return 0
    seen.add(id(value))
    size = sys.getsizeof(value)
    if isinstance(value, dict):
        return size + sum(_memory_weight(key, seen) + _memory_weight(item, seen) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return size + sum(_memory_weight(item, seen) for item in value)
    return size


def valid_shop_rows(history):
    """An invalid optional extension must never invalidate a settlement."""
    if not isinstance(history, dict) or history.get('schema') != 1:
        return None
    rows = history.get('rows')
    if not isinstance(rows, (list, tuple)):
        return None
    for row in rows:
        if (not isinstance(row, dict)
                or any(type(row.get(k)) is not int for k in ('round', 'seat', 'seq', 'goodsType'))
                or not isinstance(row.get('kind'), str) or not isinstance(row.get('items'), list)
                or any(not isinstance(item, dict) or not isinstance(item.get('chessId'), str)
                       or type(item.get('slotId')) is not int for item in row['items'])
                or len(row['items']) > 32
                or any(branch is not None and (not isinstance(branch, dict)
                       or not isinstance(branch.get('items'), list)
                       or any(not isinstance(piece, dict) or not isinstance(piece.get('chessId'), str)
                              for piece in branch['items'])) for branch in (row.get('hand'), row.get('lineup')))
                or row.get('missing') is not None and (not isinstance(row['missing'], (list, tuple))
                       or len(row['missing']) != 2 or any(type(v) is not int for v in row['missing']))):
            return None
    return rows


def _resume_shop_row(row, stage, previous_session, session):
    """The resumed match has a new capture ID. Keep the original protocol provenance."""
    if 'preparationInventory' not in row:
        return row
    inventory = row['preparationInventory']
    if (isinstance(inventory, dict) and previous_session and inventory.get('session') == previous_session
            and inventory.get('source') == 'protocol_preparation' and row.get('stageId') == stage
            and row.get('phase') in RefreshCounts.PHASES
            and all(inventory.get(key) == row[key] for key in ('round', 'seat', 'phase', 'goodsType'))
            and inventory.get('refreshSeq') == row['seq']):
        return {**row, 'preparationInventory': {
            **inventory, 'session': session, 'sourceSession': inventory.get('sourceSession') or previous_session}}
    return {key: value for key, value in row.items() if key != 'preparationInventory'}


def _merge_refresh(saved: dict, current: dict) -> dict:
    selected, other = (saved, current) if current['kind'] == 'baseline' else (current, saved)
    if (selected.get('phase') not in RefreshCounts.PHASES or selected['phase'] != other.get('phase')
            or selected.get('stageId') != other.get('stageId') or selected.get('modeId') != other.get('modeId')
            or not same_offers(selected['items'], other['items'])):
        return selected
    # Independent observations retain their own frame or timestamp. A confirmed
    # empty hand or lineup is just as authoritative as a non-empty observation.
    extra = {key: other[key] for key in ('preparationInventory', 'hand', 'lineup')
             if key not in selected and key in other}
    if selected.get('coin') is None and other.get('economySource') == 'pc_scene' and type(other.get('coin')) is int:
        extra.update({key: other[key] for key in ('coin', 'price', 'freeAfter', 'economySource', 'economyObservedAt')
                      if key in other})
    return {**selected, **extra} if extra else selected


class ShopHistory:
    """Current shelves plus bounded unacknowledged changes, not a history tuple.

    ``snapshot`` remains an explicit compatibility/export operation. Capture
    consumers use ``last_row``/``resume_state`` and never materialize disk history.
    """
    def __init__(self, *, load_rows=None, pending_limit=16 * 1024 * 1024, session_limit=4, budget=None):
        self.session = None
        self._load_rows = load_rows
        self._pending_limit, self._session_limit = pending_limit, session_limit
        self._budget = budget
        self._states = OrderedDict()
        self._rejected = {}
        self._rejection_overflow = False
        self._continuous = False
        self._last_scope = None
        self._lock = RLock()

    def _state(self, session):
        return self._states.get(session)

    @property
    def rows(self):
        return self.snapshot(self.session) or ()

    @property
    def archive_backed(self):
        return self._load_rows is not None

    def reference(self, session):
        return {'schema': 2, 'pending': bool(self.pending_count(session))}

    def _start(self, session, rows=()):
        if session not in self._states:
            if len(self._states) >= self._session_limit:
                # Committed, inactive shelves can be reconstructed. Never evict dirty evidence.
                obsolete = next((key for key, state in self._states.items()
                                 if not state['dirty'] and not state['sources']), None)
                if obsolete is not None:
                    del self._states[obsolete]
                    self._sync_budget()
            if (len(self._states) >= self._session_limit
                    or self._rejection_overflow and session not in self._rejected):
                if session in self._rejected or len(self._rejected) < self._session_limit:
                    self._rejected[session] = {'reason': 'archive_session_capacity',
                        'changes': self._rejected.get(session, {}).get('changes', 0) + 1}
                else:
                    # Do not forget an uncommitted identity to admit a late frame.
                    # Resume admission only after the owning history is recreated.
                    self._rejection_overflow = True
                return False
            self._states[session] = {'last': {}, 'dirty': OrderedDict(), 'revision': 0,
                                     'sources': (), 'gap': self._rejected.pop(session, None), 'dirty_bytes': 0,
                                     'last_sizes': {}, 'committed': 0, 'paused': False}
        self.session = session
        self._states.move_to_end(session)
        for row in rows:
            self._remember(session, row)
        self.interrupt()
        return True

    def _remember(self, session, row):
        state = self._states[session]
        state['revision'] += 1
        change = RowChange.capture(row, state['revision'])
        key = change.key
        prior = state['dirty'].get(key)
        scope = row['round'], row['seat'], row['goodsType']
        update_last = scope not in state['last'] or state['last'][scope]['seq'] <= row['seq']
        row_weight = _memory_weight(row)
        last_delta = row_weight - state['last_sizes'].get(scope, 0) if update_last else 0
        projected = self.memory_bytes() + change.memory_bytes - (prior.memory_bytes if prior else 0) + last_delta
        versions = (item for group in self._states.values() for other_key, item in group['dirty'].items()
                    if group is not state or other_key != key)
        resident = sum(sum(group['last_sizes'].values()) for group in self._states.values()) + last_delta
        if (projected > self._pending_limit or self._budget
                and not self._budget.replace('history', resident, (*versions, change), self._owned_sessions(session))):
            gap = state['gap'] or {'reason': 'archive_queue_capacity', 'changes': 0,
                                    'firstRevision': change.revision}
            state['gap'] = {**gap, 'changes': gap['changes'] + 1, 'lastRevision': change.revision}
            return False
        state['dirty'][key] = change
        state['dirty_bytes'] += change.memory_bytes - (prior.memory_bytes if prior else 0)
        if update_last:
            state['last'][scope] = row
            state['last_sizes'][scope] = row_weight
        return True

    def changes(self, session):
        with self._lock:
            state = self._state(session)
            return tuple(state['dirty'].values()) if state and not state['paused'] else ()

    def checkpoint(self, session):
        """One immutable batch and the exact observation watermark it covers."""
        with self._lock:
            state = self._state(session)
            return {'_shopBatch': tuple(state['dirty'].values()) if state and not state['paused'] else (),
                    '_shopSources': state['sources'] if state else (),
                    '_shopHealth': self.health(session),
                    '_shopWatermark': state['revision'] if state else 0}

    def pending_count(self, session):
        with self._lock:
            state = self._state(session)
            return len(state['dirty']) if state else 0

    def memory_bytes(self):
        with self._lock:
            # Python shelves and immutable versions; no complete disk history.
            return sum(state['dirty_bytes'] + sum(state['last_sizes'].values())
                       for state in self._states.values())

    def _sync_budget(self):
        if self._budget:
            return self._budget.replace('history', sum(sum(state['last_sizes'].values()) for state in self._states.values()),
                (item for state in self._states.values() for item in state['dirty'].values()), self._owned_sessions())
        return True

    def _owned_sessions(self, current=None):
        return tuple(key for key, state in self._states.items()
                     if key == current or state['last'] or state['dirty'] or state['sources'])

    def acknowledge(self, session, changes, watermark=None):
        with self._lock:
            state = self._state(session)
            if state is None:
                return
            for change in changes:
                current = state['dirty'].get(change.key)
                if current is not None and current.revision == change.revision:
                    del state['dirty'][change.key]
                    state['dirty_bytes'] -= current.memory_bytes
            if watermark is not None and not state['paused']:
                state['committed'] = max(state['committed'], watermark)
            self._sync_budget()

    def committed(self, session):
        with self._lock:
            state = self._state(session)
            return state['committed'] if state else 0

    def mark_gap(self, session, reason):
        with self._lock:
            state = self._state(session)
            if state:
                gap = state['gap'] or {'reason': reason, 'changes': 0, 'firstRevision': state['revision']}
                state['gap'] = {**gap, 'changes': gap['changes'] + 1, 'lastRevision': state['revision']}

    def sources(self, session):
        with self._lock:
            state = self._state(session)
            return state['sources'] if state else ()

    def protected_sources(self, excluding=None):
        with self._lock:
            return tuple({source for session, state in self._states.items() if session != excluding
                          for source in state['sources']})

    def acknowledge_sources(self, session, sources):
        with self._lock:
            state = self._state(session)
            if state:
                state['sources'] = tuple(source for source in state['sources'] if source not in sources)

    def health(self, session):
        with self._lock:
            state = self._state(session)
            gap = state['gap'] if state else self._rejected.get(session)
            if gap is None and state is None and self._rejection_overflow:
                gap = {'reason': 'archive_session_admission_paused'}
            return {'state': 'partial', **gap} if gap else None

    def watermark(self, session):
        with self._lock:
            state = self._state(session)
            return state['revision'] if state else 0

    def last_row(self, session, number, seat):
        with self._lock:
            state = self._state(session)
            rows = state['last'].values() if state else ()
            return next((row for row in reversed(tuple(rows))
                         if row['round'] == number and row['seat'] == seat), None)

    def resume_state(self, session):
        with self._lock:
            state = self._state(session)
            return tuple(state['last'].values()) if state else ()

    def resume(self, session, archive, stage, seed, *, seat=None):
        """Only the same verified match may contribute historical observations."""
        with self._lock:
            capture = (archive or {}).get('capture') or {}
            history = (archive or {}).get('shopHistory')
            rows = ()
            if (stage and type(seed) is int and capture.get('stageId') == stage
                    and capture.get('stageSeed') == seed):
                rows = tuple(row for row in (valid_shop_rows(history) or ())
                             if seat is None or row['seat'] == seat)
            # Store-backed resumes contain only the last shelf per scope. The
            # verified source is copied by the archive writer, never by capture.
            verified = stage and type(seed) is int and capture.get('stageId') == stage and capture.get('stageSeed') == seed
            resume_rows = (archive or {}).get('_shopResumeRows', ()) if verified else ()
            if session != self.session and not self._start(session):
                return
            state = self._states[session]
            if verified:
                source = (archive or {}).get('_shopSourceSession')
                for source in (archive or {}).get('_shopSources', ()) or ((source,) if source else ()):
                    if source != session and source not in state['sources']:
                        state['sources'] += (source,)
            # Validate the full recovery working set before publishing any of
            # its shelves. A failed recovery must not reinterpret an old seq as
            # a fresh baseline and overwrite previously committed evidence.
            prospective = dict(state['last_sizes'])
            for row in resume_rows:
                if seat is None or row['seat'] == seat:
                    scope = row['round'], row['seat'], row['goodsType']
                    current = state['last'].get(scope)
                    if current is None or current['seq'] < row['seq']:
                        prospective[scope] = _memory_weight(row)
            projected = self.memory_bytes() - sum(state['last_sizes'].values()) + sum(prospective.values())
            dirty_size = sum(group['dirty_bytes'] for group in self._states.values())
            if (projected > self._pending_limit or self._budget and not self._budget.replace(
                    'history', projected - dirty_size,
                    (item for group in self._states.values() for item in group['dirty'].values()), self._owned_sessions(session))):
                state['paused'] = True
                self.mark_gap(session, 'archive_resume_capacity')
                self.interrupt()
                return
            if verified:
                restored_revision = (archive or {}).get('_shopRowRevision', 0)
                if restored_revision > state['revision']:
                    state['revision'] = restored_revision
                    # Observations may precede late identity verification. Their
                    # pending versions must sort after the restored writer, too.
                    for key, change in tuple(state['dirty'].items()):
                        state['revision'] += 1
                        state['dirty'][key] = RowChange(key, state['revision'], change.payload, change.size)
            for row in rows:
                row = _resume_shop_row(row, stage, (archive or {}).get('captureSessionId'), session)
                current = state['dirty'].get(row_key(row))
                merged = _merge_refresh(row, json.loads(current.payload)) if current else row
                if current is None or json.loads(current.payload) != merged:
                    self._remember(session, merged)
            for row in resume_rows:
                row = _resume_shop_row(row, stage, (archive or {}).get('captureSessionId'), session)
                if seat is not None and row['seat'] != seat:
                    continue
                scope = row['round'], row['seat'], row['goodsType']
                current = state['last'].get(scope)
                if current and current['seq'] >= row['seq']:
                    if current['seq'] == row['seq']:
                        merged = _merge_refresh(row, current)
                        if merged != current:
                            self._remember(session, merged)
                    continue
                state['last'][scope] = row
                state['last_sizes'][scope] = _memory_weight(row)
            if rows:
                # Legacy late verification sorts the merged identity keys once.
                # Ordinary observations thereafter retain first-seen order.
                state['dirty'] = OrderedDict(sorted(state['dirty'].items()))
            self.interrupt()
            self._sync_budget()

    def interrupt(self):
        with self._lock:
            self._continuous = False
            self._last_scope = None
            self._observed = None
            self._row_before = None

    def _enrich_current(self, scope, previous, shop, inventory, value):
        if value['phase'] != previous.get('phase'):
            return
        extra = {}
        if inventory is not None and 'preparationInventory' not in previous:
            extra['preparationInventory'] = inventory
        for branch, key, field in (('hand', 'chessState', 'hand'), ('lineup', 'preparationLineup', 'items')):
            observation = value.get(key) or {}
            if branch not in previous and isinstance(observation.get(field), list):
                extra[branch] = {'sourceFrame': observation.get('sourceFrame'), 'items': observation[field]}
        if shop.get('economySource') == 'pc_scene' and previous.get('coin') is None:
            before = self._row_before
            extra.update(coin=shop['coin'], price=shop['refreshPrice'], freeAfter=shop['freeRefreshRemaining'],
                         economySource='pc_scene', economyObservedAt=shop['economyObservedAt'])
            if before is not None and previous['kind'] == 'unknown':
                extra.update(freeBefore=before[0], kind=refresh_kind(before, shop))
        if extra and same_offers(previous['items'], shop['items']):
            updated = {**previous, **deepcopy(extra)}
            self._remember(self.session, updated)

    def snapshot(self, session):
        with self._lock:
            state = self._state(session)
            if state is None:
                return None
            dirty = tuple(state['dirty'].values())
            sources = state['sources']
        rows = {}
        if self._load_rows:
            for source in (*reversed(sources), session):
                for row in self._load_rows(source):
                    rows[row_key(row)] = row
        for change in dirty:
            rows[change.key] = json.loads(change.payload)
        return tuple(rows.values())

    def observe(self, session, value):
        with self._lock:
            if session != self.session:
                if not self._start(session):
                    return
            if self._states[session]['paused']:
                self.mark_gap(session, 'archive_resume_capacity')
                return
            shop = value.get('shop')
            seat = value.get('selfSeat')
            observed = value.get('observedSeatCode')
            single = str(value.get('modeId', '')).startswith(('mode_single_', 'mode_training_'))
            if (value.get('phase') not in RefreshCounts.PHASES or not shop or type(seat) is not int
                    or (seat != observed and not (single and observed == -1))):
                self.interrupt()
                return
            scope = (value['round'], seat, shop['goodsType'])
            seq = shop['refreshSeq']
            previous = self._states[session]['last'].get(scope)
            inventory = local_preparation_inventory(session, value, value.get('preparationInventory'))
            if inventory and (inventory.get('goodsType') != scope[2] or inventory.get('refreshSeq') != seq):
                inventory = None
            continuous = self._continuous and self._last_scope == scope
            before = self._observed if continuous else None
            if not continuous:
                self._row_before = None
            self._last_scope, self._continuous = scope, True
            self._observed = refresh_evidence(shop)
            if previous and seq <= previous['seq']:
                if seq < previous['seq']:
                    self.interrupt()
                else:
                    self._enrich_current(scope, previous, shop, inventory, value)
                return self._states[session]['last'].get(scope) if seq == previous['seq'] else None
            kind = 'baseline' if previous is None else 'unknown'
            free_before = before[0] if before else None
            after = shop['freeRefreshRemaining']
            missing = None
            if previous and seq > previous['seq'] + 1:
                missing = [previous['seq'] + 1, seq - 1]
            elif previous:
                kind = refresh_kind(before, shop)
            self._row_before = before if previous and seq == previous['seq'] + 1 else None
            row = {'round': scope[0], 'phase': value['phase'], 'seat': seat, 'seq': seq, 'kind': kind,
                   'goodsType': scope[2], 'specialRefresh': shop.get('specialRefresh'),
                   'freeBefore': free_before, 'freeAfter': after, 'level': shop['level'],
                   'price': shop.get('refreshPrice'), 'coin': shop['coin'], 'missing': missing,
                   'sourceFrame': shop.get('sourceFrame'), 'items': deepcopy(shop['items']),
                   'modeId': value.get('modeId'), 'stageId': value.get('stageId')}
            if shop.get('economySource') == 'pc_scene':
                row.update(economySource='pc_scene', economyObservedAt=shop['economyObservedAt'])
            # These are independent observations. Preserve each branch's own frame.
            chess = value.get('chessState') or {}
            if isinstance(chess.get('hand'), list):
                row['hand'] = {'sourceFrame': chess.get('sourceFrame'), 'items': deepcopy(chess['hand'])}
            if inventory is not None:
                row['preparationInventory'] = deepcopy(inventory)
            lineup = value.get('preparationLineup') or {}
            if isinstance(lineup.get('items'), list):
                row['lineup'] = {'sourceFrame': lineup.get('sourceFrame'), 'items': deepcopy(lineup['items'])}
            self._remember(session, row)
            return row
