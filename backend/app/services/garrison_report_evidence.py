"""Round-local evidence retained across PC scene transitions and checkpoints."""
from collections import Counter

from tools.garrison_escape_results import split_normal_escape_count
from .garrison_source_resolver import SourceResolver


BOSS_HIT_LIMIT = 4096
BOSS_HIT_FIELDS = frozenset({'boss_uplink_rows', 'boss_uplink', 'boss_uplink_dropped'})
_BOSS_HIT_ID = ('sequence', 'ordinal', 'damage', 'attacker', 'source', 'player')


def _boss_hit_report(rows: list[dict], dropped: int) -> dict:
    totals = Counter()
    for hit in rows:
        totals[hit['player']] += hit['damage']
    return {'boss_uplink_rows': rows, 'boss_uplink': dict(totals), 'boss_uplink_dropped': dropped}


def restored_boss_hits(row: dict) -> dict:
    hits = row.get('boss_uplink_rows')
    if not isinstance(hits, list) or not 0 < len(hits) <= BOSS_HIT_LIMIT:
        return {}
    seen = set()
    for hit in hits:
        if not isinstance(hit, dict) or any(type(hit.get(field)) is not int for field in _BOSS_HIT_ID):
            return {}
        identity = tuple(hit[field] for field in _BOSS_HIT_ID)
        if (hit['player'] not in (1, 2, 3, 4) or hit['source'] not in range(4)
                or hit['damage'] < 0 or hit['attacker'] < -1 or hit['sequence'] < 0
                or not 0 <= hit['ordinal'] < BOSS_HIT_LIMIT or identity in seen):
            return {}
        seen.add(identity)
    dropped = row.get('boss_uplink_dropped')
    return _boss_hit_report(hits, dropped if type(dropped) is int and dropped >= 0 else 0)


def _merge_boss_hits(previous: dict, incoming: dict) -> dict:
    before, after = previous['boss_uplink_rows'], incoming['boss_uplink_rows']
    dropped = max(previous.get('boss_uplink_dropped', 0), incoming.get('boss_uplink_dropped', 0))
    # One decoder publishes a cumulative prefix. Only reconnects need a keyed union.
    if before is after or before == after[:len(before)]:
        return {**{key: incoming[key] for key in BOSS_HIT_FIELDS}, 'boss_uplink_dropped': dropped}
    if after == before[:len(after)]:
        return {**{key: previous[key] for key in BOSS_HIT_FIELDS}, 'boss_uplink_dropped': dropped}
    rows = {}
    for batch in (before, after):
        for hit in batch:
            key = tuple(hit[field] for field in _BOSS_HIT_ID)
            rows.setdefault(key, hit)
    kept = list(rows.values())[:BOSS_HIT_LIMIT]
    return _boss_hit_report(kept, max(dropped, len(rows) - len(kept)))


def merge_kill(previous: dict, incoming: dict) -> dict:
    updated = {**previous, **{k: v for k, v in incoming.items() if v is not None}}
    prior_killer, new_killer = previous.get('killer'), incoming.get('killer')
    known_prior = prior_killer in (1, 2, 3, 4)
    known_new = new_killer in (1, 2, 3, 4)
    if (previous.get('killerConflict') or incoming.get('killerConflict')
            or known_prior and known_new and prior_killer != new_killer):
        updated.pop('killer', None)
        updated['killerConflict'] = True
    elif known_prior and not known_new:
        updated['killer'] = prior_killer
    return updated


def final_assist_credits(source: dict):
    """Validate a numbered final against its active seats and ordinary leak totals."""
    final = source.get('protocol_help_final')
    active = source.get('protocol_active_seats')
    totals = source.get('protocol_leak_totals')
    if final is None or not active or not totals or set(totals) != set(active) or source.get('protocol_final_conflict'):
        return None
    remaining = Counter(totals)
    credits = {}
    for owner, instance, killer in final:
        if (owner not in active or killer not in active or type(instance) is not int or instance <= 0
                or (owner, instance) in credits or remaining[owner] <= 0):
            return None
        credits[owner, instance] = killer
        remaining[owner] -= 1
    return credits


def observed_pc_assist_rows(rows: dict, source: dict, *, resolver=None, number=1, states=None) -> dict:
    resolver = resolver or SourceResolver()
    credited = dict(rows)
    for item in source.get('protocol_assists', ()):
        key = item['owner'], item['instance']
        if item.get('token') is False:
            prior = credited.get(key, {})
            memory = rows.get(key, {})
            memory_killer = memory.get('killer') if memory.get('killerSource') != 'protocol' else None
            killer, state = resolver.select(f'killer.{key[0]}.{key[1]}',
                memory_killer if memory_killer in (1, 2, 3, 4) and not memory.get('killerConflict') else None,
                item.get('killer') if item.get('killer') in (1, 2, 3, 4) and not item.get('killerConflict') else None, number=number)
            if states is not None:
                states[f'killer.{key[0]}.{key[1]}'] = state
            credited[key] = {**item, **prior, 'escapeSource': prior.get('escapeSource', 'memory' if key in rows else 'protocol')}
            if state['source']:
                credited[key].update(killer=killer, killerSource=state['source'], killerConflict=False)
            elif item.get('killerConflict') or memory.get('killerConflict'):
                credited[key].pop('killer', None)
                credited[key].pop('killerSource', None)
                credited[key]['killerConflict'] = True
    return credited


def apply_final_assist_credits(rows, credits, *, memory=None, resolver=None, number=1, states=None):
    """The final proves each named kill. Only prior identities corroborate complete per-seat totals."""
    witnessed = all(key in rows for key in credits)
    for (owner, instance), killer in credits.items():
        key = owner, instance
        row = {**rows.get(key, {}), 'owner': owner, 'instance': instance, 'token': False}
        if memory is not None:
            native = memory.get(key, {})
            candidate = native.get('killer') if native.get('killerSource') != 'protocol' else None
            killer, state = resolver.select(f'killer.{owner}.{instance}',
                candidate if candidate in (1, 2, 3, 4) and not native.get('killerConflict') else None,
                killer, number=number)
            if states is not None:
                states[f'killer.{owner}.{instance}'] = state
            row['killerSource'] = state['source']
        rows[key] = {**row, 'killer': killer, 'killerConflict': False}
    return witnessed


def pc_assist_rows(rows: dict, source: dict, *, known_identities_only=False) -> dict:
    resolver = SourceResolver()
    result = observed_pc_assist_rows(rows, source, resolver=resolver)
    credits = final_assist_credits(source)
    if credits is not None:
        if known_identities_only:
            credits = {key: count for key, count in credits.items() if key in result}
        apply_final_assist_credits(result, credits, memory=rows, resolver=resolver)
    return result


def synchronized_leaks(baseline: tuple | None, evidence: dict, players: list, live: object) -> dict | None:
    revision = evidence.get('syncHelpVersion')
    if (baseline is None or revision is None or revision[:2] != baseline[:2]
            or revision[2] <= baseline[2] or not isinstance(live, list)):
        return None
    synchronized = evidence.get('syncHelpInstances')
    if not synchronized or any(type(p.get('gameFinished')) is not bool or type(p.get('hp')) is not int
                               for p in players):
        return None
    active = {p['seat'] for p in players if not p['gameFinished'] or p['hp'] > 0}
    identities = {(r['owner'], r['instance'], r['token']) for r in live}
    synced = {tuple(identity) for identity in synchronized}
    if (len(live) != len(identities) or len(synced) != len(synchronized) or synced != identities
            or any(owner not in active for owner, _, _ in synced)):
        return None
    counts = Counter(owner for owner, _, token in synced if not token)
    return {seat: counts[seat] for seat in sorted(active)}


def merge_protocol_round(previous: dict, incoming: dict) -> dict:
    """Retain keyed evidence across a verified same-match decoder reconnect."""
    if not previous:
        return incoming
    merged = {**previous, **incoming}
    if 'boss_uplink_rows' in previous and 'boss_uplink_rows' in incoming:
        merged.update(_merge_boss_hits(previous, incoming))
    for field in ('protocol_help_final', 'protocol_leak_totals'):
        if field in previous and field in incoming and previous[field] != incoming[field]:
            merged[field] = None
            if field == 'protocol_help_final':
                merged['protocol_final_conflict'] = True
    if 'protocol_assists' in previous and 'protocol_assists' in incoming:
        rows = {(r['owner'], r['instance'], r['token']): r for r in previous['protocol_assists']}
        for row in incoming['protocol_assists']:
            key = row['owner'], row['instance'], row['token']
            prior = rows.get(key, {})
            rows[key] = merge_kill(prior, row)
        merged['protocol_assists'] = tuple(rows.values())
    old_final, new_final = previous.get('protocol_help_final'), incoming.get('protocol_help_final')
    if old_final is not None and new_final is not None and old_final != new_final:
        disputed = {(owner, instance) for owner, instance, _ in set(old_final).symmetric_difference(new_final)}
        merged['protocol_assists'] = tuple(
            merge_kill(row, {'killerConflict': True})
            if not row.get('token') and (row['owner'], row['instance']) in disputed else row
            for row in merged.get('protocol_assists', ()))
    return merged


def restored_escapes(entries: object) -> list[dict]:
    """Accept only ordinary enemy identities and known optional metadata from a local checkpoint."""
    if not isinstance(entries, list):
        return []
    accepted = []
    seen = set()
    for row in entries:
        if not isinstance(row, dict):
            return []
        owner, instance = row.get('owner'), row.get('instance')
        if (type(owner) is not int or not 1 <= owner <= 4 or type(instance) is not int or instance <= 0
                or row.get('token') is not False or (owner, instance) in seen):
            return []
        item = {'owner': owner, 'instance': instance, 'token': False}
        for field in ('killerSource', 'escapeSource'):
            if row.get(field) in ('memory', 'protocol'):
                item[field] = row[field]
        killer = row.get('killer')
        if row.get('killerConflict') is True:
            item['killerConflict'] = True
        elif type(killer) is int and -1 <= killer <= 4:
            item['killer'] = killer
        if type(row.get('actionIndex')) is int:
            item['actionIndex'] = row['actionIndex']
        if type(row.get('effectInstanceId')) is int:
            item['effectInstanceId'] = row['effectInstanceId']
        if type(row.get('isSpecial')) is bool:
            item['isSpecial'] = row['isSpecial']
        if isinstance(row.get('enemyId'), str) and len(row['enemyId']) <= 160:
            item['enemyId'] = row['enemyId']
        accepted.append(item)
        seen.add((owner, instance))
    return accepted


def restore_pc_leaks(row: dict, escapes: dict) -> None:
    """Recover only archived totals suppressed by a provably shorter battle list."""
    if not escapes or row.get('sync_leaks_conflict'):
        return
    witnessed = Counter(owner for owner, _ in escapes)
    totals = row.get('sync_leak_totals', {})
    known = row.get('leaks', {})
    protocol = row.get('protocol_self_leaks', {})
    battles = dict(row.get('peer_results', {}))
    if local := row.get('local_result'):
        battles[local.get('seat')] = local
    recovered = {}
    for seat, count in totals.items():
        battle = battles.get(seat, {})
        instances = battle.get('escapedIds')
        if (seat not in known and 0 < count == witnessed[seat] == protocol.get(seat, count)
                and isinstance(instances, list) and len(instances) == battle.get('escaped') < count):
            recovered[seat] = count
    if recovered:
        row.update(leaks={**known, **recovered}, leaks_status='reported')


def restore_archived_token_rounds(report: dict) -> None:
    """Read old PC archives with the normal/Token distinction, retaining the raw evidence."""
    capture = report.get('capture') or {}
    seat = capture.get('self')
    if capture.get('transport') != 'pc_memory' or type(seat) is not int or not 1 <= seat <= 4:
        return
    key = str(seat)
    ledger = report.get('pcEscapeEvidence')
    if not isinstance(ledger, dict):
        return
    for number, row in report['rounds'].items():
        entries = ledger.get(number, [])
        if not isinstance(row, dict) or not isinstance(entries, list):
            continue
        escapes = restored_escapes(entries)
        if len(escapes) == len(entries) and all(item['owner'] != seat for item in escapes):
            _restore_archived_token_zero(row, number, seat, key)


def _restore_archived_token_zero(row: dict, number: str, seat: int, key: str) -> None:
    result = row.get('local_result')
    protocol = row.get('protocol_self_leaks')
    known = row.get('leaks', {})
    if (not isinstance(result, dict) or result.get('seat') != seat or str(result.get('round')) != number
            or split_normal_escape_count(result) != 0 or not isinstance(protocol, dict)
            or type(protocol.get(key)) is not int or protocol[key] != 0
            or not isinstance(known, dict) or key in known or row.get('leaks_status') not in (None, 'reported')):
        return
    for field in ('leak_minimums', 'sync_leak_totals'):
        values = row.get(field, {})
        if not isinstance(values, dict) or values.get(key, 0) != 0:
            return
    wave = row.get('wave_power', {})
    if not isinstance(wave, dict):
        return
    confirmed = wave.get('confirmed_players', [])
    rows = wave.get('rows', [])
    if (not isinstance(confirmed, list) or not isinstance(rows, list)
            or any(not isinstance(item, dict) or item.get('player') == seat for item in rows)):
        return
    row.update(leaks={**known, key: 0}, leaks_status='reported',
               wave_power={**wave, 'confirmed_players': [*confirmed, seat] if seat not in confirmed else confirmed})
