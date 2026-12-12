"""Shop capacity and observed refresh counters for garrison snapshots."""
from functools import lru_cache
import json
import logging

from tools.game_data import catalog_path, manifest
from ..errors import ContractError, StorageError
from .garrison_events import PREPARATION_PHASES

_LOG = logging.getLogger(__name__)


def same_offers(first, second):
    """Compare shelf contents by slot, including each observed price and freeze state."""
    def slots(items):
        return {item['slotId']: (item.get('chessId'), item.get('price'), item.get('isFrozen')) for item in items}
    return slots(first) == slots(second)


@lru_cache(maxsize=1)
def garrison_catalog_key():
    data = manifest().get('garrison')
    if data:
        return '/'.join(data[key] for key in ('resource_data_version', 'activity', 'season'))
    return None


def local_preparation_inventory(session: str, value: dict, inventory: dict | None) -> dict | None:
    """An independent protocol observation belongs only to the local preparation view."""
    seat = value.get('selfSeat')
    observed = value.get('observedSeatCode')
    single = str(value.get('modeId', '')).startswith(('mode_single_', 'mode_training_'))
    if (not isinstance(inventory, dict) or inventory.get('source') != 'protocol_preparation'
            or not session or inventory.get('session') != session
            or type(seat) is not int or inventory.get('seat') != seat
            or (seat != observed and not (single and observed == -1))
            or value.get('phase') not in PREPARATION_PHASES or inventory.get('phase') != value['phase']
            or inventory.get('round') != value.get('round')):
        return None
    return inventory


@lru_cache(maxsize=1)
def load_garrison_catalog():
    try:
        path = catalog_path('garrison')
        if path is None:
            return {}
        catalog = json.loads(path.read_text(encoding='utf-8'))
    except OSError as error:
        raise StorageError('STORAGE.READ_FAILED', '卫戍数据目录读取失败') from error
    except (ValueError, RecursionError) as error:
        raise ContractError('CONTRACT.SCHEMA_INVALID', '卫戍数据目录格式无效') from error
    if (not isinstance(catalog, dict) or not isinstance(catalog.get('activity', ''), str)
            or any(not isinstance(catalog.get(key, {}), dict)
                   for key in ('shopSlots', 'battleRounds', 'bossEnemies', 'strategyNames'))):
        raise ContractError('CONTRACT.SCHEMA_INVALID', '卫戍数据目录格式无效')
    if (any(not isinstance(mode, dict) for mode in catalog.get('shopSlots', {}).values())
            or any(not isinstance(rounds, dict) or any(type(n) is not int for n in rounds.values())
                   for rounds in catalog.get('battleRounds', {}).values())):
        raise ContractError('CONTRACT.SCHEMA_INVALID', '卫戍商店或回合目录格式无效')
    return catalog


def decorate_shop(value, catalog):
    shop = value.get('shop')
    if shop is None or shop.get('goodsType') != 0:
        return
    activity = catalog.get('activity')
    if not activity or not value.get('stageId', '').startswith(activity + '_'):
        return
    mode = catalog.get('shopSlots', {}).get(value['modeId'], {})
    capacity = mode.get(str(shop['level']))
    if type(capacity) is int and 0 < capacity <= 16 and all(
            0 <= item['slotId'] < capacity for item in shop['items']):
        shop['slotCount'] = capacity


def refresh_evidence(shop):
    return shop.get('freeRefreshRemaining'), shop.get('coin'), shop.get('refreshPrice'), shop.get('specialRefresh')


def refresh_kind(before, shop):
    """Classify one consecutive refresh of the same shop from observed resource changes."""
    if shop.get('specialRefresh'):
        return 'special'
    if not before or shop['goodsType'] != 0 or before[3] is not False:
        return 'unknown'
    remaining, coins, price, _ = before
    after = shop.get('freeRefreshRemaining')
    if type(remaining) is int and type(after) is int:
        if remaining - after == 1:
            return 'free'
        if (remaining == after and type(price) is int and price > 0
                and type(coins) is int and type(shop.get('coin')) is int and coins - shop['coin'] == price):
            return 'paid'
    return 'unknown'


class RefreshCounts:
    """按回合维护基准的刷新计数。

    旧实现只在"连续观察到同一商店"时比较前后快照，一旦进入战斗/协防阶段就会
    清空基准，下一次战备的首个采样只当基准，期间发生的刷新全部丢失（现场曾出现
    refreshSeq=40、免费次数已耗尽却显示 0/0）。现在基准按回合保留、跨阶段不丢，
    用 refreshSeq 增量减去免费次数下降来归类。
    """

    PHASES = (2, 3, 102)          # 特殊战备 / 战备 / 兼容旧编码
    _COUNTERS = ('paid', 'free', 'unclassified', 'paid_total', 'free_total', 'unclassified_total')

    def __init__(self):
        self.session = None
        self.round = None
        self.baseline = None
        self._sequence_regressed = False
        self.paid = self.free = self.unclassified = 0
        self.paid_total = self.free_total = self.unclassified_total = 0

    def break_observation(self):
        """阶段切换不再丢弃本回合基准；只在换局/换回合时重置。"""
        return

    def checkpoint(self) -> dict | None:
        if self.round is None or self.baseline is None:
            return None
        return {name: getattr(self, name) for name in self._COUNTERS} | {
            'round': self.round, 'seq': self.baseline['seq'],
        }

    def restore(self, session: str, checkpoint: object) -> None:
        if not isinstance(checkpoint, dict) or any(
            type(checkpoint.get(name)) is not int or checkpoint[name] < 0 for name in (*self._COUNTERS, 'round', 'seq')
        ):
            return
        self.session, self.round = session, checkpoint['round']
        for name in self._COUNTERS:
            setattr(self, name, checkpoint[name])
        self.lose_economy_evidence(checkpoint['seq'])

    def lose_economy_evidence(self, sequence: int | None = None) -> None:
        if sequence is None and self.baseline is not None:
            sequence = self.baseline['seq']
        if sequence is not None:
            # A sequence jump still proves refreshes, but we do not know the costs of a gap.
            self.baseline = {'seq': sequence, 'free': None, 'special': False}

    def _snapshot(self, shop):
        return {'seq': shop['refreshSeq'], 'free': shop['freeRefreshRemaining'],
                'special': bool(shop.get('specialRefresh'))}

    def observe(self, session, value, *, sequence_only=False):
        if self.session != session:
            self.__init__()
            self.session = session
        shop = value.get('shop')
        phases = PREPARATION_PHASES if sequence_only else self.PHASES
        if shop is None or value['phase'] not in phases or (not sequence_only and shop.get('goodsType') != 0):
            return
        if self.round is not None and value['round'] < self.round:
            return
        if self.round != value['round']:
            # 换回合：本回合计数器归零，总计继续累加。
            self.round = value['round']
            self._sequence_regressed = False
            self.paid = self.free = self.unclassified = 0
            self.baseline = self._snapshot(shop)
        else:
            after = self._snapshot(shop)
            if self.baseline is not None:
                self._count_change(self.baseline, after, shop)
            if self.baseline is None or after['seq'] >= self.baseline['seq']:
                self.baseline = after
        if sequence_only:
            shop.update(observedRefreshCount=self.paid + self.free + self.unclassified,
                        observedRefreshTotal=self.paid_total + self.free_total + self.unclassified_total,
                        refreshCountsBasis='protocol_sequence')
        else:
            self._publish(shop)

    def _publish(self, shop):
        shop.update(paidRefreshCount=self.paid, freeRefreshUsedCount=self.free,
                    unclassifiedRefreshCount=self.unclassified,
                    paidRefreshTotal=self.paid_total, freeRefreshUsedTotal=self.free_total,
                    unclassifiedRefreshTotal=self.unclassified_total,
                    refreshCountsBasis='observed')

    def _count_change(self, before, after, shop):
        sequence = after['seq'] - before['seq']
        if sequence < 0:
            # 重连可能持续回放旧快照；每段回退只记录一次。
            if not self._sequence_regressed:
                _LOG.warning('商店刷新序列回退：seq %d→%d | 免费 %s→%s | 回合内 付费%d 免费%d',
                             before['seq'], after['seq'], before['free'], after['free'],
                             self.paid, self.free, extra={'evt': 'garrison.shop.sequence_regressed'})
            self._sequence_regressed = True
            return
        self._sequence_regressed = False
        if sequence == 0:
            return
        if before['special'] or after['special'] or before['free'] is None or after['free'] is None:
            verdict = '类型未确认'
            self.unclassified += sequence
            self.unclassified_total += sequence
        else:
            used_free = before['free'] - after['free']
            used_free = min(max(used_free, 0), sequence)
            paid = sequence - used_free
            self.free += used_free
            self.paid += paid
            self.free_total += used_free
            self.paid_total += paid
            verdict = f'免费{used_free} 付费{paid}'
        # 计数是观察式推导，出问题时必须能回放当时的原始量。
        _LOG.info('商店刷新判定：%s | seq %+d | 免费 %s→%s | 金币 %s | 价格 %s | 回合内 付费%d 免费%d 未归类%d | 总计 付费%d 免费%d',
                  verdict, sequence, before['free'], after['free'], shop.get('coin'),
                  shop.get('refreshPrice'), self.paid, self.free, self.unclassified,
                  self.paid_total, self.free_total)
