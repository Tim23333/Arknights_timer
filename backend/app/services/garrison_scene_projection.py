"""Shared transformations of observed garrison preview and preparation data."""
from collections import Counter

from .garrison_events import PREPARATION_PHASES


def attach_preview_details(plan, evidence):
    """Join confirmed preview objects without assigning stats to ambiguous plan rows."""
    if not evidence or not evidence['items']:
        return plan
    plan_rows = plan or ()
    counts = Counter(row['enemyId'] for row in plan_rows)
    preview_counts = Counter(row['enemyId'] for row in evidence['items'])
    fields = ('hp', 'maxHp', 'attack', 'defense', 'resistance', 'skills')
    by_id = {
        row['enemyId']: {'sourceFrame': evidence['sourceFrame'],
                         **{key: row[key] for key in fields if key in row}}
        for row in evidence['items'] if preview_counts[row['enemyId']] == 1
    }
    result = [
        {**row, 'preview': by_id[row['enemyId']]}
        if counts[row['enemyId']] == 1 and row['enemyId'] in by_id else row
        for row in plan_rows
    ]
    result.extend({'enemyId': enemy_id, 'preview': detail}
                  for enemy_id, detail in by_id.items() if enemy_id not in counts)
    return result or plan


def apply_formation(value: dict) -> None:
    if value['phase'] not in PREPARATION_PHASES:
        return
    formation = (value.get('chessState') or {}).pop('formation', None)
    if not isinstance(formation, list):
        return
    lineup = value.get('lineup')
    if lineup is None:
        value['preparationLineup'] = {'items': formation, 'placedOnly': True}
        return
    placed = {item['id']: item for item in formation}
    rows = []
    for row in lineup:
        piece = placed.pop(row['id'], None)
        if piece and piece['chessId'] == row['chessId']:
            row = {**row, **piece}
        else:
            row = {**row, 'onBoard': False}
        rows.append(row)
    value['preparationLineup'] = {'items': [*rows, *placed.values()], 'placedOnly': False}
