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


def pc_assist_rows(rows: dict, source: dict, *, resolver=None, number=1, states=None) -> dict:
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
    final = source.get('protocol_help_final')
    active = source.get('protocol_active_seats', ())
    if final is not None and active and source.get('protocol_leak_totals') is not None:
        outcomes = {(owner, instance): killer for owner, instance, killer in final}
        if len(outcomes) == len(final) and all(owner in active and killer in active for owner, _, killer in final):
            for key, killer in outcomes.items():
                if key in credited:
                    memory = rows.get(key, {})
                    memory_killer = memory.get('killer') if memory.get('killerSource') != 'protocol' else None
                    selected, state = resolver.select(f'killer.{key[0]}.{key[1]}',
                        memory_killer if memory_killer in (1, 2, 3, 4) and not memory.get('killerConflict') else None,
                        killer, number=number)
                    if states is not None:
                        states[f'killer.{key[0]}.{key[1]}'] = state
                    credited[key] = {**credited[key], 'killer': selected, 'killerSource': state['source'], 'killerConflict': False}
    return credited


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
