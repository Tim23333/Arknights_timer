"""Observed refresh history. Published snapshots remain immutable."""
from copy import deepcopy
from threading import RLock

from .garrison_shop import RefreshCounts, local_preparation_inventory, refresh_evidence, refresh_kind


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


class ShopHistory:
    def __init__(self):
        self.session = None
        self.rows = ()
        self._last = {}
        self._continuous = False
        self._last_scope = None
        self._prior = (None, ())
        self._lock = RLock()

    def _start(self, session, rows=()):
        self._prior = self.session, self.rows
        self.session, self.rows = session, tuple(rows)
        self._last = {(row['round'], row['seat'], row['goodsType']): row for row in rows}
        self.interrupt()

    def resume(self, session, archive, stage, seed, *, seat=None):
        """Only the same verified match may contribute historical observations."""
        with self._lock:
            capture = (archive or {}).get('capture') or {}
            history = (archive or {}).get('shopHistory')
            rows = ()
            if (stage and type(seed) is int and capture.get('stageId') == stage
                    and capture.get('stageSeed') == seed):
                rows = tuple(_resume_shop_row(row, stage, archive.get('captureSessionId'), session)
                             for row in (valid_shop_rows(history) or ()) if seat is None or row['seat'] == seat)
            if session != self.session:
                self._start(session, rows)
            elif rows:
                # A seed may arrive after the first safe sample. Merge only newly verified rows.
                def identity(row):
                    return row['round'], row['seat'], row['goodsType'], row['seq']

                merged = {identity(row): row for row in rows}
                for row in self.rows:
                    key = identity(row)
                    saved = merged.get(key)
                    if saved is None:
                        merged[key] = row
                        continue
                    selected, other = (saved, row) if row['kind'] == 'baseline' else (row, saved)
                    if ('preparationInventory' not in selected and 'preparationInventory' in other
                            and selected.get('phase') is not None and selected['phase'] == other.get('phase')):
                        selected = {**selected, 'preparationInventory': other['preparationInventory']}
                    merged[key] = selected
                self.rows = tuple(merged[key] for key in sorted(merged))
                self._last = {(r['round'], r['seat'], r['goodsType']): r for r in self.rows}
                self.interrupt()

    def interrupt(self):
        with self._lock:
            self._continuous = False
            self._last_scope = None
            self._observed = None

    def snapshot(self, session):
        with self._lock:
            if session == self.session:
                return self.rows
            if session == self._prior[0]:
                return self._prior[1]
            return None

    def observe(self, session, value):
        with self._lock:
            if session != self.session:
                self._start(session)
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
            previous = self._last.get(scope)
            inventory = local_preparation_inventory(session, value, value.get('preparationInventory'))
            if inventory and (inventory.get('goodsType') != scope[2] or inventory.get('refreshSeq') != seq):
                inventory = None
            continuous = self._continuous and self._last_scope == scope
            before = self._observed if continuous else None
            self._last_scope, self._continuous = scope, True
            self._observed = refresh_evidence(shop)
            if previous and seq <= previous['seq']:
                if seq < previous['seq']:
                    self.interrupt()
                elif (inventory is not None and value['phase'] == previous.get('phase')
                      and 'preparationInventory' not in previous):
                    # The streams arrive independently. Keep the first matching protocol
                    # observation with its own timestamp, without modifying archived rows.
                    updated = {**previous, 'preparationInventory': deepcopy(inventory)}
                    self.rows = tuple(updated if item is previous else item for item in self.rows)
                    self._last[scope] = updated
                return
            kind = 'baseline' if previous is None else 'unknown'
            free_before = before[0] if before else None
            after = shop['freeRefreshRemaining']
            missing = None
            if previous and seq > previous['seq'] + 1:
                missing = [previous['seq'] + 1, seq - 1]
            elif previous:
                kind = refresh_kind(before, shop)
            row = {'round': scope[0], 'phase': value['phase'], 'seat': seat, 'seq': seq, 'kind': kind,
                   'goodsType': scope[2], 'specialRefresh': shop.get('specialRefresh'),
                   'freeBefore': free_before, 'freeAfter': after, 'level': shop['level'],
                   'price': shop.get('refreshPrice'), 'coin': shop['coin'], 'missing': missing,
                   'sourceFrame': shop.get('sourceFrame'), 'items': deepcopy(shop['items']),
                   'modeId': value.get('modeId'), 'stageId': value.get('stageId')}
            # These are independent observations. Preserve each branch's own frame.
            chess = value.get('chessState') or {}
            if isinstance(chess.get('hand'), list):
                row['hand'] = {'sourceFrame': chess.get('sourceFrame'), 'items': deepcopy(chess['hand'])}
            if inventory is not None:
                row['preparationInventory'] = deepcopy(inventory)
            lineup = value.get('preparationLineup') or {}
            if isinstance(lineup.get('items'), list):
                row['lineup'] = {'sourceFrame': lineup.get('sourceFrame'), 'items': deepcopy(lineup['items'])}
            self.rows += (row,)
            self._last[scope] = row
