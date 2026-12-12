"""Local seat operations reconstructed from completed shop and roster observations."""

from collections import Counter, defaultdict
from functools import lru_cache
import logging
from time import monotonic
from uuid import uuid4

from tools.game_data import load_catalog
from .garrison_events import COMBAT_PHASES, PREPARATION_PHASES, DeploymentHistory
from .garrison_shop import local_preparation_inventory, refresh_evidence, refresh_kind
from ..storage.garrison_queries import legacy_operations


@lru_cache(maxsize=1)
def operation_catalog():
    try:
        data = load_catalog('garrison_operations') or {}
        if not isinstance(data, dict) or not isinstance(data.get('modes', {}), dict):
            raise ValueError('invalid mode table')
        for name in ('season', 'training'):
            branch = data.get(name, {})
            if not isinstance(branch, dict) or not all(
                isinstance(branch.get(k, {}), dict) for k in ('recipes', 'templates')
            ):
                raise ValueError('invalid recipe table')
            if any(
                not isinstance(row, dict)
                or row.get('count') not in (2, 3)
                or not isinstance(row.get('material'), str)
                for row in branch.get('recipes', {}).values()
            ):
                raise ValueError('invalid fusion recipe')
        return data
    except (ValueError, OSError, RecursionError) as error:
        logging.getLogger(__name__).warning(
            '卫戍合成目录读取失败',
            exc_info=True,
            extra={
                'evt': 'garrison.operations.catalog',
                'code': 'STORAGE.READ_FAILED' if isinstance(error, OSError) else 'CONTRACT.SCHEMA_INVALID',
            },
        )
        return {}


def memory_roster(value):
    """Only compare explicit board placements and observed hand instances."""
    hand = (value.get('chessState') or {}).get('hand')
    board = (value.get('preparationLineup') or {}).get('items')
    if not isinstance(hand, list) or not isinstance(board, list):
        return None
    result = {}
    for item in hand:
        if item.get('seat', value['selfSeat']) == value['selfSeat']:
            result['operator', item['id']] = {**item, 'kind': 'operator', 'area': 'hand'}
    for item in board:
        pos = item.get('position')
        if item.get('onBoard') is False or not pos or item.get('seat', value['selfSeat']) != value['selfSeat']:
            continue
        key = 'operator', item['id']
        if key in result:
            return None
        result[key] = {
            **item,
            'kind': 'operator',
            'area': 'board',
            'x': pos['x'],
            'y': pos['y'],
            'direction': pos.get('directionCode'),
        }
    return result


def local_subject(item):
    subject = {
        k: item[k]
        for k in ('kind', 'chessId', 'characterId', 'squadType', 'instanceId', 'templateId')
        if item.get(k) is not None
    }
    if item.get('kind') and type(item.get('id')) is int:
        subject['instanceId'] = item['id']
    return subject


def location(item):
    area = item['area']
    if area == 'board':
        return f'({item["x"]}, {item["y"]})'
    if area == 'hand':
        return '手牌区'
    return '位置未确认'


def formation_rebased(old: dict, new: dict, board: dict | None = None) -> bool:
    """A whole unchanged formation can arrive in the previous battle area's coordinates."""
    before = {k: (v['x'], v['y']) for k, v in old.items() if v['kind'] == 'operator' and v['area'] == 'board'}
    after = {k: (v['x'], v['y']) for k, v in new.items() if v['kind'] == 'operator' and v['area'] == 'board'}
    if len(before) < 3 or before.keys() != after.keys():
        return False
    offsets = {(after[k][0] - x, after[k][1] - y) for k, (x, y) in before.items()}
    if len(offsets) != 1 or any(old[k].get('chessId') != new[k].get('chessId') for k in before):
        return False
    dx, dy = offsets.pop()
    if max(abs(dx), abs(dy)) <= 1:
        return False
    xs, ys = zip(*before.values())
    if board and all(type(board.get(k)) is int for k in ('originX', 'originY', 'cols', 'rows')):
        # Moving several pieces inside the same visible board may be genuine.
        ox, oy = board['originX'], board['originY']
        if all(ox <= x < ox + board['cols'] and oy <= y < oy + board['rows']
               for x, y in (*before.values(), *after.values())):
            return False
    return abs(dx) > max(xs) - min(xs) or abs(dy) > max(ys) - min(ys)


def delta_shop(old, new, emit):
    """A purchase needs an unchanged offer list except for the sold slot and its exact payment."""
    if not old or not new or old.get('goodsType') != new.get('goodsType'):
        return None
    if type(old.get('level')) is int and type(new.get('level')) is int and new['level'] > old['level']:
        emit('商店', '商店升级', change=f'{old["level"]} 级 → {new["level"]} 级')
    if old.get('refreshSeq') != new.get('refreshSeq'):
        return None
    if (
        isinstance(old.get('frozen'), bool)
        and isinstance(new.get('frozen'), bool)
        and old['frozen'] != new['frozen']
    ):
        emit('商店', '冻结商店' if new['frozen'] else '解冻商店')
    if old.get('level') != new.get('level') or not all(isinstance(s.get('items'), list) for s in (old, new)):
        return None
    receipt = _removed_slot(old, new)
    if not receipt or not all(type(s.get('coin')) is int for s in (old, new)):
        return None
    price = receipt['price']
    if type(price) is not int or price < 0 or old['coin'] - new['coin'] != price:
        return None
    return receipt


def _offers(shop):
    if not isinstance(shop.get('items'), list):
        return None
    offers = {i['slotId']: (i['chessId'], i['price']) for i in shop['items']}
    return offers if len(offers) == len(shop['items']) else None


def _removed_slot(old, new):
    before, after = _offers(old), _offers(new)
    if before is None or after is None or any(before.get(k) != v for k, v in after.items()):
        return None
    removed = before.keys() - after.keys()
    if len(removed) != 1:
        return None
    slot = next(iter(removed))
    chess, price = before[slot]
    return {'chessId': chess, 'price': price, 'slot': slot, 'seq': old['refreshSeq'], 'goods': old['goodsType']}


class MemoryShopEvidence:
    """Bounded receipts using only fresh local shop and roster observations."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.scope = self.previous = self.reward = self.pending = None
        self.last_seen = 0.

    def observe(self, scope, value, buy, fusion):
        now = monotonic()
        identity = (*scope, value.get('stageId'), value.get('modeId'))
        if self.scope != identity or now - self.last_seen > 20:
            self.reset()
            self.scope = identity
        states = value.get('fieldStates') or {}
        if 'shop' in states and states['shop'].get('collectionState') != 'current':
            return
        shop = value.get('shop')
        if not shop or any(type(shop.get(k)) is not int for k in ('coin', 'level', 'goodsType', 'refreshSeq')):
            return
        roster = None
        if all(k not in states or states[k].get('collectionState') == 'current'
               for k in ('chessState', 'preparationLineup')):
            roster = memory_roster(value)
        previous, self.previous = self.previous, (shop, roster)
        previous_time = self.last_seen
        self.last_seen = now
        if not previous:
            return
        old, owned = previous
        if old['goodsType'] == 0 and shop['goodsType'] == 1:
            self.reward = (self._reward_entry(old, owned, shop, roster, value, previous_time)
                           if owned is not None and roster is not None else None)
        elif self.reward and shop['goodsType'] != 1:
            if roster is not None:
                self._finish_reward(shop, roster, now, buy, fusion)
            self.reward = None
        elif self.reward and (shop['refreshSeq'] != self.reward[0]['refreshSeq'] + 1
                              or shop['coin'] != self.reward[1]):
            self.reward = None
        self._paid_slot(old, owned, shop, roster, value, now, buy)

    def _paid_slot(self, old, owned, shop, roster, value, now, buy):
        if all(old[k] == shop[k] for k in ('goodsType', 'refreshSeq', 'level')) and old['coin'] > shop['coin']:
            receipt = _removed_slot(old, shop)
            if receipt and type(receipt['price']) is int and old['coin'] - shop['coin'] == receipt['price']:
                chess = receipt['chessId']
                if chess.startswith('chess_item_') and chess in _operation_branch(value).get('templates', {}).values():
                    # The shop settled this item. Its destination and holder are independent observations.
                    buy(receipt)
                    self.pending = None
                elif owned is not None:
                    self.pending = (receipt, owned, shop, now + 4)
        if self.pending:
            receipt, before, paid, until = self.pending
            if (now > until or any(shop[k] != paid[k] for k in ('goodsType', 'refreshSeq', 'level', 'coin'))
                    or _offers(shop) != _offers(paid)):
                self.pending = None
            elif roster is not None:
                gained = [p for key, p in roster.items() if key not in before and p['chessId'] == receipt['chessId']]
                if len(gained) == 1:
                    buy({**receipt, **local_subject(gained[0])})
                    self.pending = None

    @staticmethod
    def _reward_entry(old, owned, shop, roster, value, now):
        if (shop['refreshSeq'] != old['refreshSeq'] + 1 or old['level'] != shop['level'] or not shop.get('items')
                or any(i.get('price') != 0 for i in shop['items']) or shop['coin'] >= old['coin']):
            return None
        branch = _operation_branch(value)
        lost = Counter(p['chessId'] for k, p in owned.items() if (roster.get(k) or {}).get('chessId') != p['chessId'])
        products = []
        for key, piece in roster.items():
            recipe = branch.get('recipes', {}).get(piece['chessId'])
            if ((owned.get(key) or {}).get('chessId') == piece['chessId'] or not recipe or recipe['count'] != 3
                    or lost[recipe['material']] != 2):
                continue
            products.append((key, piece, recipe))
        if len(products) == 1:
            return old, shop['coin'], products[0], now + 30

    def _finish_reward(self, shop, roster, now, buy, fusion):
        old, paid_coin, (key, product, recipe), deadline = self.reward
        if (now > deadline or shop['goodsType'] != 0 or shop['refreshSeq'] != old['refreshSeq'] + 2
                or shop['level'] != old['level'] or shop['coin'] != paid_coin
                or (roster.get(key) or {}).get('chessId') != product['chessId']):
            return
        receipt = _removed_slot(old, shop)
        if (receipt and receipt['chessId'] == recipe['material'] and type(receipt['price']) is int
                and receipt['price'] == old['coin'] - paid_coin):
            buy(receipt)
            fusion(product, recipe)


def _operation_branch(value):
    catalog = operation_catalog()
    group = catalog.get('modes', {}).get(value.get('modeId'))
    if group and str(value.get('stageId')).startswith(catalog.get('activity', '') + '_'):
        return catalog.get(group, {})
    return {}


def _archive_operation_key(row, seat):
    if (not isinstance(row, dict) or type(row.get('seat')) is not int or row['seat'] != seat
            or type(row.get('round')) is not int or row['round'] < 1 or not isinstance(row.get('type'), str)):
        return None
    identifier = row.get('id')
    if isinstance(identifier, str) and identifier:
        return identifier
    # Earlier collectors numbered observed deployments and retained the source frame and grid.
    position = row.get('position')
    if (type(identifier) is int and identifier > 0 and row.get('category') is None
            and row['type'] in ('开战部署', '部署', '重新部署') and isinstance(row.get('chessId'), str)
            and row['chessId'] and type(row.get('sourceFrame')) is int and row['sourceFrame'] >= 0
            and isinstance(position, dict) and type(position.get('x')) is int and type(position.get('y')) is int):
        return row['round'], identifier
    return None


class LocalOperations:
    def __init__(self):
        self.session = None
        self.records = ()
        self.version = 0
        self.restored = None
        self.bought_slots = set()
        self.fused_instances = set()
        self._shop_evidence = MemoryShopEvidence()
        self.entered_scopes = set()
        self.seen_memory_instances = set()
        self.interrupt()

    def interrupt(self, *, transient=False):
        self.scope = self.shop = self.ready = self.roster = self.roster_source = None
        self._pending_refresh = None
        self.revision = None
        self.purchase = self.deferred = None
        if transient:
            self.combat.interrupt()
        else:
            self._shop_evidence.reset()
            self.combat = DeploymentHistory()
            self.combat_sequence = 0
            self.formation = {}
        self.protocol_shop = None
        self.pending_sales = []

    def start(self, session):
        if session != self.session:
            self.__init__()
            self.session = session

    def resume(self, session, archive, stage, seed):
        self.start(session)
        capture = (archive or {}).get('capture') or {}
        seat = capture.get('self')
        if (
            not archive
            or not stage
            or type(seed) is not int
            or type(seat) is not int or seat not in (1, 2, 3, 4)
            or stage != capture.get('stageId')
            or seed != capture.get('stageSeed')
            or self.restored == (stage, seed)
        ):
            return
        ids = {_archive_operation_key(r, seat) for r in self.records}
        saved = archive.get('records')
        if not isinstance(saved, (list, tuple)):
            saved = legacy_operations((archive.get('shopHistory') or {}).get('rows', ()), seat)
        latest_by_id = {}
        for row in saved:
            key = _archive_operation_key(row, seat)
            if key is not None and key not in ids:
                latest_by_id[key] = row
        prior = []
        for row in reversed(latest_by_id.values()):
            if self._accept_archived_receipt(row):
                prior.append(row)
        self.records = (*reversed(prior), *self.records)
        self.restored = stage, seed
        self.version += 1

    def _accept_archived_receipt(self, row):
        chess = row.get('chessId')
        if not isinstance(chess, str) or not chess:
            return True
        if row.get('category') == '商店' and row['type'] == '商店购买':
            fields = ('goodsType', 'refreshSeq', 'slotId')
            if all(type(row.get(field)) is int for field in fields):
                key = (row['round'], row['seat'], *(row[k] for k in fields), chess)
                if key in self.bought_slots:
                    return False
                self.bought_slots.add(key)
        elif (row.get('category') == '合成' and row['type'] in ('卡牌三连合成', '卡牌二连合成', '装备二连合成')
              and row.get('kind') in ('operator', 'equipment') and type(row.get('instanceId')) is int):
            key = (row['round'], row['seat'], row['kind'], row['instanceId'], chess)
            if key in self.fused_instances:
                return False
            self.fused_instances.add(key)
        return True

    def observe(self, session, value, changes=(), inventory=None, *, shop_row=None):
        self.start(session)
        seat, phase, number = value.get('selfSeat'), value['phase'], value['round']
        local = seat == value.get('observedSeatCode') or (
            value.get('observedSeatCode') == -1
            and str(value.get('modeId')).startswith(('mode_single_', 'mode_training_'))
        )
        if type(seat) is not int or seat not in (1, 2, 3, 4) or not local or not number:
            self.interrupt()
            return self.records

        def emit(category, action, item=None, **detail):
            row = {
                'id': uuid4().hex,
                'round': number,
                'phase': phase,
                'seat': seat,
                'category': category,
                'type': action,
                **local_subject(item or {}),
                **detail,
            }
            self.records += (row,)
            self.version += 1
            return row

        scope = number, phase, seat
        first_visit = scope not in self.entered_scopes
        self.entered_scopes.add(scope)
        if self.scope != scope:
            self.roster = self.roster_source = self.ready = self.shop = None
            self.revision = self.purchase = self.deferred = None
            self.protocol_shop = None
            self._pending_refresh = None
            self.pending_sales = []
            self.scope = scope
        if phase in PREPARATION_PHASES:
            self._shop_evidence.observe(scope, value, lambda receipt: self._buy(receipt, emit),
                                        lambda item, recipe: self._fusion(item, recipe, emit))
            if self.purchase and monotonic() > self.purchase['expires']:
                self.purchase = None
            if self.deferred and monotonic() > self.deferred[-1]:
                self.deferred = None
            shop = value.get('shop')
            if (
                self.shop
                and shop
                and shop['goodsType'] == self.shop['goodsType']
                and shop['refreshSeq'] == self.shop['refreshSeq'] + 1
            ):
                kind = refresh_kind(refresh_evidence(self.shop),shop)
                refresh = emit(
                    '商店',
                    {'free': '免费刷新', 'paid': '付费刷新', 'special': '特殊刷新', 'unknown': '商店刷新'}[
                        kind
                    ],
                    change=f'刷新序号 {shop["refreshSeq"]}',
                )
                key = (scope, shop['goodsType'], shop['refreshSeq'])
                self._pending_refresh = (key, refresh['id']) if kind == 'unknown' else None
            if shop_row and self._pending_refresh and shop_row.get('economySource') == 'pc_scene':
                identity, identifier = self._pending_refresh
                labels = {'free': '免费刷新', 'paid': '付费刷新'}
                if identity == (scope, shop_row['goodsType'], shop_row['seq']) and shop_row['kind'] in labels:
                    self.records = tuple({**row, 'type': labels[shop_row['kind']]} if row['id'] == identifier else row
                                         for row in self.records)
                    self.version += 1
                    self._pending_refresh = None
            if (
                not shop
                or not self.shop
                or (shop['refreshSeq'], shop['goodsType']) != (self.shop['refreshSeq'], self.shop['goodsType'])
            ):
                self.purchase = self.deferred = None
            bought = delta_shop(self.shop, shop, emit)
            previous_shop, self.shop = self.shop, shop
            if bought:
                self.purchase = {**bought, 'expires': monotonic() + 4}
                if bought['price'] > 0:
                    self._buy(bought, emit)
            ready = next((p.get('ready') for p in value.get('players') or () if p.get('seat') == seat), None)
            if isinstance(self.ready, bool) and isinstance(ready, bool) and self.ready != ready:
                emit('准备', '准备就绪' if ready else '取消准备')
            self.ready = ready
            self._inventory(value, changes, emit, inventory, first_visit)
            if self.pending_sales:
                before = (previous_shop or {}).get('coin')
                after = (shop or {}).get('coin')
                if (
                    len(self.pending_sales) == 1
                    and type(before) is int
                    and type(after) is int
                    and after > before
                    and previous_shop.get('refreshSeq') == shop.get('refreshSeq')
                ):
                    emit('商店', '出售', self.pending_sales[0])
                self.pending_sales.clear()
            if self.deferred and self.purchase:
                result, recipe, seq, goods, _ = self.deferred
                if self._matches_purchase(recipe['material'], seq, goods):
                    self._buy(self.purchase, emit)
                    self._fusion(result, recipe, emit)
                    self.purchase = self.deferred = None
        if phase not in PREPARATION_PHASES:
            self._shop_evidence.reset()
        if phase in PREPARATION_PHASES or phase in COMBAT_PHASES:
            self._battle(session, value, emit)
        return self.records

    def _matches_purchase(self, chess, seq, goods):
        return self.purchase and (self.purchase['chessId'], self.purchase['seq'], self.purchase['goods']) == (
            chess,
            seq,
            goods,
        )

    def _buy(self, receipt, emit):
        key = (
            self.scope[0],
            self.scope[2],
            receipt['goods'],
            receipt['seq'],
            receipt['slot'],
            receipt['chessId'],
        )
        if key not in self.bought_slots:
            self.bought_slots.add(key)
            emit(
                '商店', '商店购买', receipt, refreshSeq=receipt['seq'], goodsType=receipt['goods'],
                slotId=receipt['slot'], price=receipt['price'],
                change=f'商店第 {receipt["slot"] + 1} 格 · {receipt["price"]} 金币',
            )

    def _fusion(self, item, recipe, emit):
        identity = (self.scope[0], self.scope[2], item['kind'], item['id'], item['chessId'])
        if identity in self.fused_instances:
            return
        self.fused_instances.add(identity)
        count = recipe['count']
        piece = '卡牌' if item['kind'] == 'operator' else '装备'
        copies = {2: '二', 3: '三'}[count]
        emit(
            '合成',
            f'{piece}{copies}连合成',
            item,
            material=recipe['material'],
            count=count,
        )

    def _inventory(self, value, changes, emit, inventory, first_visit):
        branch = _operation_branch(value)
        current = local_preparation_inventory(
            self.session, value, inventory or value.get('preparationInventory')
        )
        if current is None or not isinstance(current.get('pieces'), list):
            roster = memory_roster(value)
            shop = value.get('shop') or {}
            self._diff(roster, 'memory', branch, shop.get('refreshSeq'), shop.get('goodsType'), emit,
                       board=value.get('map'))
            self.revision = self.protocol_shop = None
            return
        entries = [(n, item) for n, item in changes if local_preparation_inventory(self.session, value, item)]
        if not entries:
            entries = [(None, current)]
        if (
            entries
            and self.revision is not None
            and entries[-1][0] is not None
            and (
                entries[-1][0] < self.revision
                or (
                    entries[-1][0] == self.revision
                    and entries[-1][1].get('observedAt') != (self.protocol_shop or {}).get('observedAt')
                )
            )
        ):
            self.revision = self.roster = self.protocol_shop = self.purchase = self.deferred = None
        if self.revision is None and not first_visit:
            entries = entries[-1:]
        for revision, snapshot in entries:
            if revision is not None and self.revision is not None:
                if revision <= self.revision:
                    continue
                if revision != self.revision + 1:
                    self.roster = self.purchase = self.deferred = self.protocol_shop = None
            self.revision = revision
            self._protocol_purchase(snapshot, branch.get('templates', {}), emit)
            roster = {
                (p['kind'], p['id']): {**p, 'chessId': branch.get('templates', {}).get(str(p['templateId']))}
                for p in snapshot['pieces']
            }
            # Use the selected operator identity for customizable chess slots.
            known = memory_roster(value) or {}
            for key, piece in roster.items():
                match = known.get(key, {})
                if match.get('chessId') and (not piece['chessId'] or piece['chessId'] == match['chessId']):
                    piece.update(local_subject(match))
            for receipt in snapshot.get('confirmedOperations', ()):
                key = receipt['kind'], receipt['id']
                prior = (self.roster or {}).get(key) if self.roster_source == 'protocol' else None
                if not prior or key in roster or prior.get('templateId') != receipt['templateId']:
                    continue
                if receipt['action'] == 'destroy':
                    self.pending_sales.append(prior)
                else:
                    emit(
                        '装备' if key[0] == 'equipment' else '手牌',
                        '使用装备' if key[0] == 'equipment' else '使用道具',
                        prior,
                    )
            self._diff(roster, 'protocol', branch, snapshot['refreshSeq'], snapshot['goodsType'], emit)
            if self.purchase and self.purchase.get('provisional'):
                self.purchase = None

    def _protocol_purchase(self, snapshot, templates, emit):
        previous, self.protocol_shop = self.protocol_shop, snapshot
        if not previous or not all(isinstance(s.get('offers'), list) for s in (previous, snapshot)):
            return
        if any(previous[k] != snapshot[k] for k in ('refreshSeq', 'goodsType')):
            return
        before, after = (
            {i['slotId']: (i['templateId'], i['price']) for i in s['offers']} for s in (previous, snapshot)
        )
        removed = before.keys() - after.keys()
        if len(removed) != 1 or any(before.get(k) != v for k, v in after.items()):
            return
        (slot,) = removed
        number, price = before[slot]
        chess = templates.get(str(number))
        if chess:
            self.purchase = {
                'chessId': chess,
                'price': price,
                'slot': slot,
                'seq': snapshot['refreshSeq'],
                'goods': snapshot['goodsType'],
                'expires': monotonic() + 4,
                'provisional': not snapshot.get('purchaseResult'),
            }
            if snapshot.get('purchaseResult'):
                self._buy(self.purchase, emit)

    def _diff(self, new, source, branch, seq, goods, emit, *, board=None):
        old = self.roster if self.roster_source == source else None
        self.roster, self.roster_source = new, source
        if new is None or old == new:
            return
        new_to_session = set()
        if source == 'memory':
            observed = {(self.scope[2], key, item.get('chessId')) for key, item in new.items()}
            new_to_session = observed - self.seen_memory_instances
            self.seen_memory_instances.update(observed)
        if old is None:
            return
        self.deferred = None
        lost = Counter()
        added = defaultdict(list)
        shared = []
        for key in sorted(old.keys() | new.keys()):
            a, b = old.get(key), new.get(key)
            if (
                a
                and b
                and (
                    a['templateId'] == b.get('templateId')
                    if 'templateId' in a
                    else a.get('chessId') == b.get('chessId')
                )
            ):
                shared.append(key)
                continue
            if a and a.get('chessId'):
                lost[a['chessId']] += 1
            if b and b.get('chessId'):
                added[b['chessId']].append(b)
        for chess, pieces in added.items():
            recipe = branch.get('recipes', {}).get(chess)
            if len(pieces) == 1 and recipe:
                (item,) = pieces
                material, count = recipe['material'], recipe['count']
                missing = count - lost[material]
                if missing == 0:
                    self._fusion(item, recipe, emit)
                    continue
                if missing == 1:
                    if self._matches_purchase(material, seq, goods):
                        self._buy(self.purchase, emit)
                        self._fusion(item, recipe, emit)
                        self.purchase = None
                    else:
                        self.deferred = item, recipe, seq, goods, monotonic() + 4
                    continue
            for item in pieces:
                if self._matches_purchase(chess, seq, goods):
                    self._buy(self.purchase, emit)
                    self.purchase = None
                elif item['area'] == 'hand' and (source != 'memory' or (
                    self.scope[2], (item['kind'], item['id']), chess
                ) in new_to_session):
                    emit(
                        '手牌',
                        {'operator': '卡牌入手', 'equipment': '装备入手', 'trap': '陷阱入手'}[item['kind']],
                        item,
                    )
        self._moves(old, new, sorted(shared), emit,
                    rebase=source == 'memory' and formation_rebased(old, new, board))

    @staticmethod
    def _moves(old, new, keys, emit, *, rebase=False):
        moved = {}
        for k in keys:
            a, b = old[k], new[k]
            if not rebase and a['area'] == b['area'] == 'board' and location(a) != location(b):
                moved[k] = location(a), location(b)
        swaps = set()
        incoming, outgoing = defaultdict(list), defaultdict(list)
        for key in keys:
            if key[0] != 'equipment':
                continue
            a, b = old[key], new[key]
            if a['area'] == 'hand' and b['area'] == 'attached':
                incoming[b.get('holder')].append(key)
            if a['area'] == 'attached' and b['area'] == 'hand':
                outgoing[a.get('holder')].append(key)
        replaced = set()
        for holder in incoming.keys() & outgoing.keys():
            if len(incoming[holder]) == len(outgoing[holder]) == 1 and ('operator', holder) in new:
                take, leave = incoming[holder][0], outgoing[holder][0]
                replaced.update((take, leave))
                emit(
                    '装备',
                    '更换装备',
                    new[take],
                    other=local_subject(new['operator', holder]),
                    replaced=local_subject(old[leave]),
                )
        for key in keys:
            if key in replaced:
                continue
            a, b = old[key], new[key]
            start, end = a['area'], b['area']
            if key in moved and key not in swaps:
                before, after = moved[key]
                others = [k for k, v in moved.items() if k != key and v == (after, before)]
                if len(others) == 1:
                    swaps.add(others[0])
                    emit(
                        '棋盘', '棋子换位', b, other=local_subject(new[others[0]]), change=f'{before} ↔ {after}'
                    )
                else:
                    emit('棋盘', '移动棋子', b, change=f'{before} → {after}')
            elif (start, end) in (('hand', 'board'), ('board', 'hand')):
                emit(
                    '棋盘',
                    '上阵' if end == 'board' else '放回手牌区',
                    b,
                    change=f'{location(a)} → {location(b)}',
                )
            elif start == end == 'board' and a.get('direction') != b.get('direction'):
                directions = ('上', '右', '下', '左')
                if all(p.get('direction') in range(4) for p in (a, b)):
                    emit(
                        '棋盘',
                        '调整朝向',
                        b,
                        change=f'{directions[a["direction"]]} → {directions[b["direction"]]}',
                    )
            elif b['kind'] == 'equipment' and (start, end) in (
                ('hand', 'attached'),
                ('attached', 'hand'),
                ('attached', 'attached'),
            ):
                if a.get('holder') == b.get('holder'):
                    continue
                owner = new.get(('operator', b.get('holder'))) or old.get(('operator', a.get('holder')))
                if owner:
                    emit(
                        '装备',
                        '装备穿戴' if start == 'hand' else '卸下装备' if end == 'hand' else '转移装备',
                        b,
                        other=local_subject(owner),
                    )

    def _battle(self, session, value, emit):
        seen = self.combat.observe(session, value)
        if not seen or seen[-1]['id'] <= self.combat_sequence:
            return
        count = seen[-1]['id'] - self.combat_sequence
        self.combat_sequence = seen[-1]['id']
        for row in seen[-count:]:
            if row['type'] == '开战部署':
                number = row['round']
                group = self.formation.get(number)
                item = {**local_subject(row), 'position': row['position']}
                if group:
                    updated = {**group, 'items': [*group['items'], item]}
                    self.records = tuple(updated if r is group else r for r in self.records)
                    self.version += 1
                else:
                    updated = emit('作战', '开战阵容', items=[item])
                self.formation[number] = updated
            else:
                emit(
                    '作战',
                    row['type'],
                    row,
                    change=location({**row['position'], 'area': 'board'}),
                    sourceFrame=row['sourceFrame'],
                )
