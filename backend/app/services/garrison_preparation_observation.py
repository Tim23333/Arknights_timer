"""Keep the current local bench and recent ordered changes for the operation ledger."""
from collections import deque
from datetime import datetime, timedelta, timezone
from time import monotonic


class PreparationObservation:
    def __init__(self) -> None:
        self.identity: tuple | None = None
        self.current: dict | None = None
        self.shop: dict | None = None
        self._payload: dict | None = None
        self.pending = {}
        self.changes = deque(maxlen=32)
        self.revision = 0
        self._serial = 0
        self._latest = (float('-inf'), 0)
        self._invalidated = float('-inf')

    def stamp(self, event: dict, received: float | None) -> dict:
        """Keep original receive time and order through deferred scene verification."""
        if '_prep_order' in event:
            return event
        now = monotonic()
        received = now if received is None else received
        self._serial += 1
        observed = datetime.now(timezone.utc) - timedelta(seconds=max(0., now - received))
        return {**event, '_prep_order': (received, self._serial),
                '_prep_observed_at': observed.isoformat(timespec='milliseconds')}

    def clear(self) -> None:
        self.shop = None
        self._clear_inventory()

    def _clear_inventory(self) -> None:
        self.current = self._payload = None
        self.changes.clear()
        self.pending.clear()
        self.revision += 1

    def invalidate(self) -> None:
        self.clear()
        self._invalidated = monotonic()

    def synchronize(self, scope) -> None:
        identity = None if scope is None else (scope.session, scope.mode, scope.stage, scope.seat,
                                              scope.round, scope.phase, scope.scene_address, scope.stage_seed)
        if identity != self.identity:
            self.clear()
            self.identity = identity
            self._latest = (float('-inf'), 0)

    def note_intent(self, event):
        if not self.current or event['_prep_order'] < self._latest:
            return
        key = event['itemKind'], event['instance']
        piece = next((p for p in self.current.get('pieces', ()) if (p['kind'], p['id']) == key), None)
        if piece is not None:
            self.pending[key] = (event['action'], piece['templateId'], event['_prep_order'])

    def _confirmed(self, item, order):
        pieces = {(p['kind'],p['id']): p for p in item.get('pieces', ())}
        confirmed = []
        for key, (action, template, when) in tuple(self.pending.items()):
            if order < when:
                continue
            del self.pending[key]
            if 'pieces' in item and key not in pieces and order[0] - when[0] <= 4.0:
                confirmed.append({'action': action, 'kind': key[0], 'id': key[1], 'templateId':template})
        return confirmed

    def observe(self, event: dict, scope) -> None:
        if event['kind'] == 'scope':
            own = [item for item in event.get('scene_inventories', ())
                   if isinstance(item, dict) and item.get('seat') == scope.seat]
            item = own[0] if len(own) == 1 else None
            shops = event.get('scene_shops', {})
            unreadable_section = 'scene_report_error' in event and 'scene_shops' not in event
            update_shop = scope.seat in shops or unreadable_section
            shop = shops.get(scope.seat)
        else:
            seat = event.get('seat')
            if type(seat) is int and seat in (1, 2, 3, 4) and seat != scope.seat:
                return
            item = event.get('inventory')
            update_shop = seat == scope.seat
            shop = event.get('shop')
        order = event['_prep_order']
        if order < self._latest or order[0] < self._invalidated:
            return
        self._latest = order
        if update_shop:
            self.shop = (
                {**shop, 'phase': scope.phase, 'observedAt': event['_prep_observed_at']}
                if shop is not None and shop['round'] == scope.round and shop['seat'] == scope.seat
                else None
            )
        if (not isinstance(item, dict) or type(scope.seat) is not int or item.get('seat') != scope.seat
                or item.get('round') != scope.round or type(item.get('refreshSeq')) is not int
                or not isinstance(item.get('hand'), list)):
            self._clear_inventory()
            return
        # The wire decoder has already checked item identities, slot collisions and equipment links.
        confirmed = self._confirmed(item,order)
        if item != self._payload:
            self._payload = item
            self.current = {**item, 'session': scope.session, 'phase': scope.phase,
                            'observedAt': event['_prep_observed_at'], 'source': 'protocol_preparation'}
            self.revision += 1
            self.changes.append((self.revision, {**self.current, 'confirmedOperations':confirmed} if confirmed else self.current))
