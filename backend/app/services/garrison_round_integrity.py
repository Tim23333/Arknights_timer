"""Round closure, field completeness and persistence are separate facts."""

_SEATS = frozenset(range(1, 5))
_ZERO_PROOF = 'verified_zero_leaks'
_ROUND_NUMBERS = frozenset(map(str, range(1, 100)))


def _value(mapping, key):
    return mapping.get(key, mapping.get(str(key))) if isinstance(mapping, dict) else None


def _zero(value):
    return type(value) is int and value == 0


def _verified_zero(row, number, seat, reported_source):
    if not _zero(_value(row.get('leaks'), seat)):
        return False
    state = _value(row.get('sourceStates'), f'leaks.{seat}')
    if state is not None and (not isinstance(state, dict) or state.get('collectionState') != 'current'
                              or state.get('source') not in ('memory', 'protocol')
                              or state.get('comparisonState') == 'different'):
        return False
    local = row.get('local_result')
    battles = [_value(row.get('peer_results'), seat)]
    if isinstance(local, dict) and local.get('seat') == seat:
        battles.append(local)
    finished = False
    for result in battles:
        if result is None:
            continue
        if (not isinstance(result, dict) or result.get('seat') != seat or result.get('round') != number
                or result.get('finished') is not True or result.get('escapedIds') != []
                or not _zero(result.get('escaped', 0))):
            return False
        if 'total' in result and 'killed' in result and result['total'] != result['killed']:
            return False
        finished = True
    return finished or state is not None or reported_source


def _zero_assist_row(row, number, active, escapes, reported_source):
    if (not active or row.get('phase') not in ('settle', 'end') or row.get('leaks_status') != 'reported'
            or row.get('boss_status') or row.get('assist_final_conflict') or row.get('sync_leaks_conflict')
            or row.get('protocol_leak_conflict')
            or row.get('inferred_no_leak') or row.get('assist_pairs') or row.get('unattributed_assists')
            or row.get('assists_others_status') in ('reported', 'skipped') or row.get('assists_status') in ('reported', 'skipped')):
        return row
    if any(not isinstance(row.get(field, {}), dict) for field in ('sourceStates', 'peer_results', 'local_result')):
        return row
    if escapes is not None and (not isinstance(escapes, (list, tuple)) or
                                any(not isinstance(item, dict) or item.get('token') is not True for item in escapes)):
        return row
    for field in ('leaks', 'assists', 'assists_others', 'leak_minimums', 'protocol_self_leaks', 'sync_leak_totals',
                  'hp_costs'):
        values = row.get(field, {})
        if not isinstance(values, dict) or any(not _zero(count) for count in values.values()):
            return row
    if 'protocol_active_seats' in row or 'protocol_leak_totals' in row:
        wire = row.get('protocol_active_seats')
        totals = row.get('protocol_leak_totals')
        if (not isinstance(wire, (tuple, list)) or len(wire) != len(active)
                or not all(type(seat) is int and seat in active for seat in wire) or set(wire) != active
                or not isinstance(totals, dict) or len(totals) != len(active)
                or not all(_zero(_value(totals, seat)) for seat in active)):
            return row
    if not all(_verified_zero(row, number, seat, reported_source) for seat in active):
        return row
    keys = [seat if seat in row['leaks'] else str(seat) for seat in sorted(active)]
    counts = dict.fromkeys(keys, 0)
    return {**row, 'assists': counts, 'assists_others': dict(counts), 'assists_status': 'reported',
            'assists_others_status': 'reported', 'assist_confirmation': _ZERO_PROOF}


def without_derived_assists(row):
    if row.get('assist_confirmation') != _ZERO_PROOF:
        return row
    clean = {key:value for key, value in row.items() if key != 'assist_confirmation'}
    for field in ('assists', 'assists_others'):
        values = clean.get(field)
        if (isinstance(values, dict) and all(_zero(count) for count in values.values())
                and clean.get(field + '_status') == 'reported'):
            clean.pop(field)
            clean.pop(field + '_status')
    return clean

def assess_round(row, seats):
    fields = ('boss_settlement',) if row.get('boss_status') or row.get('boss_uplink_rows') else (
        'leaks', 'assists_others', 'hp_costs')
    missing = {field: [seat for seat in sorted(seats) if _value(row.get(field), seat) is None]
               for field in fields}
    missing = {field: group for field, group in missing.items() if group}
    ended = row.get('phase') in ('settle', 'end') or row.get('boss_ended') is True
    return {'ended': ended, 'integrityState': 'partial' if missing else 'complete',
            'missing': missing, 'recoveryState': 'awaiting_evidence' if ended and missing else 'observing' if not ended else 'complete'}


def project_settled_assists(report, seats=None):
    """Project only round-local conclusions. Historical JSON may use string seat and round keys."""
    capture, rounds = report.get('capture'), report.get('rounds')
    if (not isinstance(capture, dict) or not isinstance(rounds, dict) or len(rounds) > 99
            or not isinstance(capture.get('boss_rounds', ()), (list, tuple))):
        return report
    enhanced = capture.get('transport') == 'pc_memory' or capture.get('captureMode') == 'enhanced'
    reported_source = not enhanced and capture.get('source') in ('host_protocol', 'timeline_memory')
    if not (enhanced or reported_source):
        return report
    known = {seat for seat in _SEATS if _value(report.get('players'), seat) is not None}
    if seats is None:
        # In historical files only a full roster proves there is no unrecorded fourth owner.
        if known != _SEATS:
            return report
        seats = _SEATS
    else:
        seats = known.union(seats)
    ledger = report.get('pcEscapeEvidence', {})
    quit_before, changes = set(), {}
    ordered = [(int(key), key) for key, row in rounds.items()
               if type(key) in (str, int) and str(key) in _ROUND_NUMBERS and isinstance(row, dict)]
    if len(set(number for number, _ in ordered)) != len(ordered):
        return report
    ordered.sort(key=lambda item: item[0])
    for number, key in ordered:
        original = rounds[key]
        row = without_derived_assists(original)
        # A quit/death first observed in N may follow self-battle or assists in N.
        # An offline seat (code 2) can reconnect; it remains an owner of enemies.
        connections = row.get('seat_connections', {})
        quit_before.difference_update(seat for seat in seats if _value(connections, seat) in (1, 2))
        active = {seat for seat in seats if seat not in quit_before and not (
            type(death := _value(report.get('eliminated'), seat)) is int and 0 < death < number)}
        participants = row.get('assist_participants')
        if isinstance(participants, (list, tuple)):
            active.update(seat for seat in seats if seat in participants)
        retired = seats - active
        for seat in retired:
            local = row.get('local_result')
            result = local if isinstance(local, dict) and local.get('seat') == seat else _value(row.get('peer_results'), seat)
            if isinstance(result, dict) and result.get('round') == number and result.get('seat') == seat:
                active.add(seat)
        boss = number in capture.get('boss_rounds', ()) or row.get('boss_status') or row.get('boss_uplink_rows')
        if not boss and isinstance(ledger, dict):
            row = _zero_assist_row(row, number, active, _value(ledger, number), reported_source)
        if (not boss and active != seats) or row is not original:
            integrity = assess_round(row, seats if boss else active)
            if row != original or integrity != row.get('integrity'):
                changes[key] = {**row, 'integrity': integrity}
        quit_before.update(seat for seat in seats if _value(connections, seat) == 3)
    return {**report, 'rounds': {**rounds, **changes}} if changes else report


def annotate_report(report, seats, persistence):
    annotated = {**report, 'rounds': {number: {**row, 'integrity': assess_round(row, seats)}
                                      for number, row in report['rounds'].items()},
                 'evidenceState': persistence}
    return project_settled_assists(annotated, seats)
