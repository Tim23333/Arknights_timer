"""Round closure, field completeness and persistence are separate facts."""


def assess_round(row, seats):
    fields = ('boss_settlement',) if row.get('boss_status') or row.get('boss_uplink_rows') else (
        'leaks', 'assists_others', 'hp_costs')
    missing = {field: [seat for seat in sorted(seats)
                       if seat not in row.get(field, {}) and str(seat) not in row.get(field, {})]
               for field in fields}
    missing = {field: group for field, group in missing.items() if group}
    ended = row.get('phase') in ('settle', 'end') or row.get('boss_ended') is True
    return {'ended': ended, 'integrityState': 'partial' if missing else 'complete',
            'missing': missing, 'recoveryState': 'awaiting_evidence' if ended and missing else 'observing' if not ended else 'complete'}


def annotate_report(report, seats, persistence):
    return {**report, 'rounds': {number: {**row, 'integrity': assess_round(row, seats)}
                                for number, row in report['rounds'].items()},
            'evidenceState': persistence}
