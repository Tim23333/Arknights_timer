"""Project Token evidence separately from the ordinary settlement."""
from collections import Counter
import logging
from math import isfinite

from .garrison_report_evidence import merge_kill
from .garrison_report_power import wave_power

_LOG = logging.getLogger(__name__)
_SEATS = range(1, 5)
ROUND_LIMIT = 256
MATCH_LIMIT = 1024


def _identity(row: dict) -> tuple[int, int] | None:
    owner, instance = row.get('owner'), row.get('instance')
    if type(owner) is int and owner in _SEATS and type(instance) is int and 0 < instance <= 0x7fffffff:
        return owner, instance
    return None


def _rows(value):
    return value if isinstance(value, (list, tuple)) else ()


def _from_finish(seat, instances, ordinary):
    if len(_rows(instances)) > ROUND_LIMIT:
        return
    normal = {item for item in _rows(ordinary) if type(item) is int}
    for instance in _rows(instances):
        if type(instance) is int and instance not in normal:
            yield {'owner': seat, 'instance': instance, 'escapeObserved': True}


def _memory_finishes(results):
    for result in results:
        if isinstance(result, dict) and result.get('finished') is True:
            yield from _from_finish(result.get('seat'), result.get('escapedTokenIds'), result.get('escapedIds') or ())


def _observation(item: dict, frame: int | None) -> dict:
    result = {field: True for field in ('escapeObserved', 'carryObserved') if item.get(field) is True}
    killer, enemy = item.get('killer'), item.get('enemyId')
    if item.get('killerConflict') is True:
        result['killerConflict'] = True
    elif type(killer) is int and killer in _SEATS:
        result['killer'] = killer
    if isinstance(enemy, str) and 0 < len(enemy) <= 96:
        result['enemyId'] = enemy
    if type(frame) is int and frame >= 0:
        result['sourceFrame'] = frame
    return result


def _unpack(previous: dict, limit: int) -> dict:
    entries = {}
    for item in _rows(previous.get('evidence'))[:limit]:
        if not isinstance(item, dict) or not (key := _identity(item)) or key in entries:
            continue
        entry = {'owner': key[0], 'instance': key[1]}
        for source in ('memory', 'protocol'):
            if isinstance(value := item.get(source), dict):
                entry[source] = _observation(value, value.get('sourceFrame') if source == 'memory' else None)
        if item.get('excluded') is True:
            entry['excluded'] = True
        if type(price := item.get('power')) in (int, float) and 0 <= price <= 1e20 and isfinite(price):
            entry['power'] = price
        entries[key] = entry
    return entries


def _put(entries, observations, source, limit, *, frame=None):
    dropped = False
    for item in observations:
        key = _identity(item)
        if key is None:
            continue
        if key not in entries and len(entries) >= limit:
            dropped = True
            continue
        observed = _observation(item, frame)
        if not observed.keys() - {'sourceFrame'}:
            continue
        entry = entries.setdefault(key, {'owner': key[0], 'instance': key[1]})
        before = entry.get(source, {})
        updated = merge_kill(before, observed)
        if before.get('killer') == updated.get('killer') and 'sourceFrame' in before:
            updated['sourceFrame'] = before['sourceFrame']
        entry[source] = updated
    return dropped


def _price(entry, memory, wire, catalog):
    templates = catalog.get('templates', {})
    tokens = catalog.get('tokens', {})
    if not isinstance(tokens, dict):
        return None
    enemy = None
    instance = entry['instance']
    # The client's self-finish builder packs the Token identifier above the
    # escape ordinal and the one-based owner. Never derive it for another seat.
    if (instance & 0xff) == entry['owner']:
        mapped = tokens.get(str(instance >> 16))
        if isinstance(mapped, str) and mapped in templates:
            enemy = mapped
    if enemy is None:
        enemy = next((identity for value in (memory, wire)
                      if (identity := value.get('enemyId')) in templates and identity in tokens.values()), None)
    return wave_power(templates.get(enemy, {}), catalog.get('weights', {}), 1)


def project_tokens(row: dict, number: int, catalog: dict, *, memory=(), finishes=(),
                   protocol=None, ordinary=(), frame=None, remaining=MATCH_LIMIT, restoring=False, match=None) -> int:
    """Publish only additive evidence; return the round's budgeted instance count."""
    previous = row.get('tokenStats')
    if not isinstance(previous, dict):
        row.pop('tokenStats', None)
        previous = {}
    protocol = protocol or {}
    wire_rows = _rows(protocol.get('protocol_assists'))
    finish = _rows(protocol.get('protocol_self_tokens'))
    ordinary_finish = _rows(protocol.get('protocol_self_finish'))
    finished_seat, finished_ids = ordinary_finish if len(ordinary_finish) == 2 else (None, ())
    from_wire = ()
    if len(finish) == 2:
        known = finished_ids if finished_seat == finish[0] else ()
        from_wire = tuple(_from_finish(*finish, known))
    wire = tuple({**item, 'carryObserved': item.get('escapeObserved') is True}
                 for item in wire_rows if isinstance(item, dict) and item.get('token') is True)
    carried = tuple({**item, 'escapeObserved': True, 'carryObserved': True}
                    for item in memory if isinstance(item, dict) and item.get('token') is True)
    history = tuple(_memory_finishes(finishes))
    if not (previous or wire or from_wire or carried or history):
        return 0
    limit = min(ROUND_LIMIT, remaining)
    entries = _unpack(previous, limit)
    prior = {key: dict(item) for key, item in entries.items()}
    dropped = len(_rows(previous.get('evidence'))) > limit
    dropped |= _put(entries, history, 'memory', limit)
    dropped |= _put(entries, carried, 'memory', limit, frame=frame)
    dropped |= _put(entries, (*from_wire, *wire), 'protocol', limit)
    if entries:
        normal = {_identity(item) for item in wire_rows if isinstance(item, dict) and item.get('token') is False}
        if type(finished_seat) is int and finished_seat in _SEATS:
            normal.update((finished_seat, instance) for instance in _rows(finished_ids) if type(instance) is int)
        for key, entry in entries.items():
            if key in ordinary or key in normal:
                entry['excluded'] = True
    if dropped and previous.get('limited') is not True:
        _LOG.warning('卫戍 Token 证据已达预算，普通结算继续',
                     extra={'evt': 'garrison.token.budget', 'match': match, 'round': number, 'limit': limit})
    limited = dropped or previous.get('limited') is True
    if not (entries or limited):
        row.pop('tokenStats', None)
        return 0
    resource = previous.get('resourceVersion', catalog.get('resourceVersion'))
    if not isinstance(resource, str) or not 0 < len(resource) <= 96:
        resource = None
    if resource is None or resource != catalog.get('resourceVersion'):
        catalog = {}
    if not restoring and entries == prior and resource == previous.get('resourceVersion') and limited == previous.get('limited'):
        return len(entries)

    leaks, assists, pairs, power, unpriced = Counter(), Counter(), Counter(), Counter(), Counter()
    for key, entry in sorted(entries.items()):
        if entry.get('excluded'):
            continue
        mem, wire = entry.get('memory', {}), entry.get('protocol', {})
        owner, instance = key
        if not (mem.get('escapeObserved') or wire.get('escapeObserved')):
            continue
        leaks[owner] += 1
        if (price := _price(entry, mem, wire, catalog)) is not None:
            entry['power'] = price
        elif resource is None:
            entry.pop('power', None)
        if 'power' in entry:
            power[owner] += entry['power']
        else:
            unpriced[owner] += 1
        if not (mem.get('carryObserved') or wire.get('carryObserved')):
            continue
        for source, value in (('memory', mem), ('protocol', wire)):
            if value.get('killerConflict') and not prior.get(key, {}).get(source, {}).get('killerConflict'):
                _LOG.warning('卫戍 Token 同源协防证据冲突',
                             extra={'evt': 'garrison.token.assist_conflict', 'match': match, 'round': number,
                                    'owner': owner, 'instance': instance, 'source': source})
        first, second = mem.get('killer'), wire.get('killer')
        if (first is not None and second is not None and first != second
                and (prior.get(key, {}).get('memory', {}).get('killer'),
                     prior.get(key, {}).get('protocol', {}).get('killer')) != (first, second)):
            _LOG.error('卫戍 Token 协防来源冲突，采用合格内存值', extra={
                'evt': 'garrison.token.assist_discrepancy', 'match': match, 'round': number, 'owner': owner, 'instance': instance,
                'memory_value': first, 'protocol_value': second, 'source_frame': mem.get('sourceFrame')})
        killer = first if first is not None else second
        if killer is not None and killer != owner:
            assists[killer] += 1
            pairs[killer, owner] += 1
    if unpriced and dict(unpriced) != previous.get('unpriced', {}):
        _LOG.info('卫戍 Token 缺少可核实战力，保留已有数值', extra={
            'evt': 'garrison.token.power_unavailable', 'match': match, 'round': number, 'seats': dict(unpriced),
            'instances': [key for key, item in entries.items() if key[0] in unpriced and 'power' not in item
                          and not item.get('excluded') and any(item.get(s, {}).get('escapeObserved') for s in ('memory', 'protocol'))],
            'resource_version': resource})
    row['tokenStats'] = {'leaks': dict(leaks), 'assists': dict(assists), 'power': dict(power), 'unpriced': dict(unpriced),
                         'pairs': [{'killer': killer, 'owner': owner, 'count': count}
                                   for (killer, owner), count in sorted(pairs.items())],
                         'evidence': [entries[key] for key in sorted(entries)], 'resourceVersion': resource,
                         'limited': limited}
    return len(entries)
