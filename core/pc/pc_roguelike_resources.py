"""Project verified theme-owned values into the shared exploration resource bar."""

from collections.abc import Callable

from .pc_domains import PcMemoryView, PcReadError


class _ResourceBar:
    def __init__(self, issues: dict[str, str], section: Callable) -> None:
        self.values = {}
        self.rows = []
        self._issues = issues
        self._section = section

    def row(self, key: str, label: str, icon: str, *, maximum: str | None = None,
            detail: str | None = None, text: bool = False) -> None:
        row = {'key': key, 'label': label, 'iconId': icon}
        if maximum:
            row['maxKey'] = maximum
        if detail:
            row['detail'] = detail
        if text:
            row['format'] = 'text'
        self.rows.append(row)

    def capture(self, key: str, read: Callable[[], dict]) -> None:
        self.values.update(self._section(f'extraResources.{key}', self._issues, read))


def _owner(memory: PcMemoryView, run: int, slot: int, klass: str) -> int:
    module = memory.pointer(run + 0x40)
    memory.expect(module, 'Module')
    owner = memory.pointer(module + slot)
    memory.expect(owner, klass)
    return owner


def _amount(value: int) -> int:
    if value < 0:
        raise PcReadError('invalid_theme_resource')
    return value


def _int(memory: PcMemoryView, address: int) -> int:
    return _amount(memory.unpack(address, '<i')[0])


def _balance(snapshot: dict, items: dict, item_id: str, kind: str, *, bag: str = 'items') -> int:
    if bag not in snapshot or items.get(item_id, {}).get('type') != kind:
        raise PcReadError('source_unavailable')
    # Only a successfully read inventory can prove that a consumable is absent.
    return next((row['count'] for row in snapshot[bag] if row['itemId'] == item_id), 0)


def _count_bag(snapshot: dict) -> int:
    if 'specialItems' not in snapshot:
        raise PcReadError('source_unavailable')
    return sum(row['count'] for row in snapshot['specialItems'])


def _fragment_weights(memory: PcMemoryView, run: int) -> dict:
    address = _owner(memory, run, 0x38, 'Fragment')
    weight, limit, blocked = map(_amount, memory.unpack(address + 0x10, '<3i'))
    return {'thoughtLoad': weight, 'thoughtLimit': limit, 'thoughtBlocked': blocked}


def _sami_chaos(memory: PcMemoryView, run: int) -> dict:
    address = _owner(memory, run, 0x30, 'Chaos')
    value, level = map(_amount, memory.unpack(address + 0x10, '<2i'))
    return {'collapseValue': value, 'collapseLevel': level}


def project_theme_resources(memory: PcMemoryView, run: int, topic: str, snapshot: dict, items: dict,
                            zone_type: int | None, zone_index: int | None, dictionary: Callable,
                            section: Callable, issues: dict[str, str]) -> dict:
    bar = _ResourceBar(issues, section)
    special = snapshot.get('specialItems', [])
    if topic == 'rogue_1' and special:
        item_id = special[0]['itemId']
        item = items.get(item_id, {})
        if name := item.get('name'):
            bar.row('repertoire', '剧目', item.get('iconId') or item_id, text=True)
            bar.values['repertoire'] = name
    elif topic == 'rogue_2':
        dice = special[0] if special else {}
        item_id = dice.get('itemId', 'rogue_2_dice_1')
        item = items.get(item_id, {})
        bar.row('light', '灯火', 'hud-light')
        bar.row('diceRolls', '骰子', item.get('iconId') or item_id, detail=item.get('name'))
        bar.row('keys', '钥匙', 'rogue_2_key')
        bar.capture('light', lambda: {'light': _int(memory, _owner(memory, run, 0x10, 'San') + 0x10)})
        if 'rolls' in dice:
            bar.values['diceRolls'] = dice['rolls']
        bar.capture('keys', lambda: {'keys': _balance(snapshot, items, 'rogue_2_key', 'KEY_POINT')})
    elif topic == 'rogue_3':
        bar.capture('interference', lambda: {
            'interference': _int(memory, _owner(memory, run, 0x28, 'Vision') + 0x10),
        })
        bar.capture('collapse', lambda: _sami_chaos(memory, run))
        detail = None
        if 'collapseLevel' in bar.values:
            detail = f"坍缩等级 {bar.values['collapseLevel']}　坍缩值 {bar.values['collapseValue']}"
        bar.row('interference', '抗干扰指数', 'hud-interference', detail=detail)
    elif topic == 'rogue_4':
        bar.row('ideas', '构想', 'rogue_4_fragment_I_1')
        bar.capture('ideas', lambda: {
            'ideas': _balance(snapshot, items, 'rogue_4_fragment_I_1', 'FRAGMENT', bag='specialItems'),
        })
        bar.capture('thoughtLoad', lambda: _fragment_weights(memory, run))
        detail = f"阻滞点 {bar.values['thoughtBlocked']}" if 'thoughtBlocked' in bar.values else None
        bar.row('thoughtLoad', '思维负荷', 'hud-thought-load', maximum='thoughtLimit', detail=detail)
    elif topic == 'rogue_5':
        bar.row('passes', '票券', 'rogue_5_divinationkit')
        bar.row('coinBox', '钱盒', 'hud-coin-box', maximum='coinBoxLimit')
        bar.capture('passes', lambda: {'passes': _balance(snapshot, items, 'rogue_5_divinationkit', 'DIVINATION_KIT')})
        bar.capture('coinBox', lambda: {'coinBox': _count_bag(snapshot)})
        if zone_type == 1:
            bar.row('candle', '烛火', 'hud-candle')
            bar.capture('candle', lambda: _sky_candle(memory, run, zone_index, dictionary))
    elif topic == 'rogue_6':
        bar.row('actionPoints', '行动力', 'hud-action-points')
        bar.row('scrapBox', '零件箱', 'hud-scrap-box', maximum='scrapLimit')
        bar.capture('actionPoints', lambda: {
            'actionPoints': _int(memory, _owner(memory, run, 0x68, 'GridMapData') + 0x18),
        })
        bar.capture('scrapLimit', lambda: {
            'scrapLimit': _int(memory, _owner(memory, run, 0x70, 'GridZoneScrapInfo') + 0x20),
        })
        bar.capture('scrapBox', lambda: {'scrapBox': _count_bag(snapshot)})
    return {'extraResources': bar.rows, 'resources': {**snapshot.get('resources', {}), **bar.values}} if bar.rows else {}


def _sky_candle(memory: PcMemoryView, run: int, zone_index: int | None, dictionary: Callable) -> dict:
    sky = _owner(memory, run, 0x60, 'Sky')
    zones = dictionary(memory, memory.pointer(sky + 0x10), '<i4xi4xQ', 24, 128)
    active = dict(zones).get(zone_index, 0)
    memory.expect(active, 'SkyZoneInfo')
    return {'candle': _int(memory, active + 0x18)}
