"""Join read-only PC observations to the independently established protocol match."""
from copy import deepcopy
from time import monotonic

from .garrison_events import COMBAT_PHASES, PREPARATION_PHASES, CombatFrames, source_frame
from .garrison_scene_projection import apply_formation, attach_preview_details
from .garrison_shop import RefreshCounts, decorate_shop, load_garrison_catalog, same_offers


def _scope_matches(scope, sample: dict) -> bool:
    text = (('stageId', scope.stage), ('modeId', scope.mode))
    numbers = (('round', scope.round), ('phase', scope.phase), ('stageSeed', scope.stage_seed),
               ('selfSeat', scope.seat))
    observed = sample.get('observedSeatCode')
    return (('captureSessionId' not in sample or sample['captureSessionId'] == scope.session)
            and all(isinstance(sample.get(k), str) and sample[k] == v for k, v in text)
            and all(type(sample.get(k)) is int and type(v) is int and sample[k] == v for k, v in numbers)
            and type(observed) is int and -1 <= observed <= 8)


def _same_shelf(native: dict, wire: dict) -> bool:
    if any(native.get(k) != wire.get(k) for k in ('refreshSeq', 'goodsType')):
        return False
    return same_offers(native['items'], wire['items'])


def _lineup(native: list, wire: list) -> list:
    """Keep wire-only identity and equipment on the same piece and placement."""
    placed = {(item['id'], item.get('chessId')): item for item in wire if item.get('chessId')}
    rows = []
    for item in native:
        peer = placed.get((item['id'], item.get('chessId')))
        if peer:
            position = item.get('position') or {}
            other = peer.get('position') or {}
            if position and all(position.get(k) == other.get(k) for k in ('x', 'y', 'directionCode')):
                item = {**peer, **item}
            else:
                item = {**{k: peer[k] for k in ('templateId', 'characterId') if peer.get(k) is not None}, **item}
        rows.append(item)
    return rows


class PcSceneFusion:
    """The transport owner serializes every offer and withdrawal with wire revisions."""

    MAX_AGE_SECONDS = 3.

    def __init__(self) -> None:
        self.sample = None
        self.deadline = 0.
        self.frames = CombatFrames()
        self.counts = RefreshCounts()
        self.observed_at = None

    def clear(self) -> bool:
        changed = self.sample is not None
        self.sample = None
        self.deadline = 0.
        if self.counts.baseline is not None:
            # Preserve the sequence watermark. A gap can count as observed but cannot prove its cost.
            self.counts.baseline = {**self.counts.baseline, 'free': None}
        self.observed_at = None
        return changed

    def receive(self, scope, sample: dict | None, observed_at: str) -> bool:
        if scope is None or not isinstance(sample, dict) or not _scope_matches(scope, sample):
            return self.clear() if self.sample is not None else False
        self.deadline = monotonic() + self.MAX_AGE_SECONDS
        if self.sample == sample:
            return False
        self.sample = deepcopy(sample)
        self.observed_at = observed_at
        return True

    def project(self, value: dict) -> set[str]:
        sample = self.sample
        if sample is None:
            scope = (value['captureSessionId'], value['round'], value['phase'], value.get('observedSeatCode'))
            if scope == self.frames.scope:
                value['_clockEpoch'] = self.frames.epoch
            return set()
        observed = value['observedSeatCode'] = sample['observedSeatCode']
        local = observed == value['selfSeat'] or (
            observed == -1 and value['modeId'].startswith(('mode_single_', 'mode_training_')))
        domains = set()
        if sample.get('sceneId'):
            value['sceneId'] = sample['sceneId']
        if not local:
            # Protocol PREP describes our own seat even when the PC view follows another seat.
            for key in ('shop', 'lineup', 'preparationInventory', 'enemyPreview'):
                value.pop(key, None)
            value['enemyForecast'] = {**value['enemyForecast'], 'items': ()}
        players = sample.get('players')
        if players:
            # FULL_STATE owns the roster. The client can independently confirm a seat has finished.
            finished = {p['seat']: p['gameFinished'] for p in players if type(p.get('seat')) is int
                        and type(p.get('gameFinished')) is bool}
            if finished:
                value['players'] = [{**p, 'gameFinished': finished[p['seat']]} if p['seat'] in finished else p
                                    for p in value['players']]
        for key in ('battleClock', 'map', 'battleEnemies', 'reportEvidence', 'enemyPreview', 'enemyForecast'):
            if sample.get(key) is not None:
                value[key] = sample[key]
                if key not in ('reportEvidence', 'enemyForecast'):
                    domains.add(key)
        if local:
            if self._project_shop(value):
                domains.add('shop')
            if isinstance(sample.get('lineup'), list):
                value['lineup'] = _lineup(sample['lineup'], value.get('lineup') or [])
                domains.add('lineup')
            for key in ('preparationLineup', 'chessState'):
                if sample.get(key) is not None:
                    value[key] = dict(sample[key]) if key == 'chessState' else sample[key]
                    domains.add(key)
            chess = value.get('chessState') or {}
            if value['phase'] in PREPARATION_PHASES and isinstance(chess.get('hand'), list):
                # Attach only equipment read from this PC observation and our own seat.
                gear = {(r['id'], r['chessId']): r['equipment'] for r in sample.get('lineup') or []
                        if 'equipment' in r}
                chess['hand'] = [
                    {**r, 'equipment': gear[r['id'], r['chessId']]}
                    if r.get('seat') == value['selfSeat'] and (r.get('id'), r.get('chessId')) in gear else r
                    for r in chess['hand']
                ]
            apply_formation(value)
            if value.get('preparationLineup') is not None:
                domains.add('preparationLineup')
        self.frames.update(value['captureSessionId'], value)
        detail = sample.get('previewUnits')
        if value['phase'] in PREPARATION_PHASES and detail and source_frame(detail) is not None:
            value['enemyPreview'] = attach_preview_details(value.get('enemyPreview'), detail)
            if value['enemyPreview'] is not None:
                domains.add('enemyPreview')
        if value['phase'] in COMBAT_PHASES:
            for key in ('chessState', 'battleEnemies'):
                if value.get(key) is None:
                    domains.discard(key)
        return domains

    def _project_shop(self, value: dict) -> bool:
        shop = self.sample.get('shop')
        wire = value.get('shop')
        if not isinstance(shop, dict) or value['phase'] not in PREPARATION_PHASES:
            return False
        required = ('level', 'refreshSeq', 'goodsType', 'coin', 'refreshPrice', 'freeRefreshRemaining')
        if (any(type(shop.get(k)) is not int for k in required)
                or type(shop.get('specialRefresh')) is not bool or not isinstance(shop.get('items'), list)):
            return False
        matching_wire = wire and _same_shelf(shop, wire)
        if wire and not matching_wire and shop['refreshSeq'] <= wire['refreshSeq']:
            return False
        fused = {**(wire if matching_wire else {}), **shop, 'seat': value['selfSeat'], 'phase': value['phase'],
                 'round': value['round'], 'economySource': 'pc_scene', 'economyObservedAt': self.observed_at}
        if matching_wire:
            # Slot/template IDs and the selected variable operators are wire observations.
            fused['items'] = wire['items']
            fused['characterIdentities'] = {
                **wire.get('characterIdentities', {}), **(shop.get('characterIdentities') or {}),
            }
        elif wire:
            # A later local revision can be displayed on its own. Its board/hand may have
            # changed with a purchase, so the older wire preparation must not be attached.
            value.pop('preparationInventory', None)
            value.pop('lineup', None)
        value['shop'] = fused
        decorate_shop(value, load_garrison_catalog())
        self.counts.observe(value['captureSessionId'], value)
        return True
