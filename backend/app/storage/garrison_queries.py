"""Bounded projections for legacy operations, Boss identities and streaming exports."""
from __future__ import annotations

import json
from typing import Iterable, Iterator

from .garrison_archive import REPORT_LIMIT, encode


REFRESH_LABELS = {'free': '免费刷新', 'paid': '付费刷新', 'special': '特殊刷新'}
IDENTITY_LIMIT = 4 * 1024 * 1024


def legacy_operations(rows: Iterable[dict], seat: int | None) -> Iterator[dict]:
    for row in rows:
        if (not isinstance(row, dict)
                or any(type(row.get(key)) is not int for key in ('round', 'seat', 'goodsType', 'seq'))
                or type(seat) is not int or row.get('seat') != seat or row.get('kind') not in REFRESH_LABELS
                or row.get('missing') or row['kind'] == 'special' and type(row.get('freeBefore')) is not int):
            continue
        yield {'id': f'shop/{row["round"]}/{row["seat"]}/{row["goodsType"]}/{row["seq"]}',
               'round': row['round'], 'seat': row['seat'], 'phase': row.get('phase'),
               'category': '商店', 'type': REFRESH_LABELS[row['kind']], 'change': f'刷新序号 {row["seq"]}'}


def resume_operations(rows: Iterable[dict], seat: int | None) -> tuple[dict, ...]:
    output, size = [], 0
    for row in legacy_operations(rows, seat):
        size += len(encode(row).encode('utf-8'))
        if size > REPORT_LIMIT:
            raise ValueError('恢复的操作记录超过战报容量上限')
        output.append(row)
    return tuple(output)


def operations_page(report: dict, rows: Iterable[dict], offset: int, limit: int,
                    number: int | None) -> dict:
    records = report.get('records')
    source = records if isinstance(records, (list, tuple)) else legacy_operations(
        rows, (report.get('capture') or {}).get('self'))
    result, total = [], 0
    for row in source:
        if not isinstance(row, dict) or number is not None and row.get('round') != number:
            continue
        if offset <= total < offset + limit:
            result.append(row)
        total += 1
    return {'schema': 1, 'total': total, 'rows': result}


def identity_rows(rows: Iterable[dict], number: int) -> list[dict]:
    """Deduplicate only identity evidence; this is never a complete shopHistory."""
    groups, size = {}, 0
    for row in rows:
        if not 0 < row['round'] <= number:
            continue
        context = (row['round'], row['seat'], row.get('stageId'), row.get('modeId'))
        if context not in groups:
            groups[context] = {}
            size += 256 + len(encode(context).encode('utf-8'))
        identities = groups[context]
        for branch in (row.get('hand'), row.get('lineup')):
            for item in (branch or {}).get('items', ()):
                if (type(item.get('id')) is not int or item['id'] < 0 or not item.get('chessId')
                        or item.get('seat') is not None and item['seat'] != row['seat']):
                    continue
                evidence = {key: item[key] for key in ('id', 'chessId', 'seat', 'characterId', 'squadType') if key in item}
                key = encode(evidence)
                if key not in identities:
                    size += len(key.encode('utf-8')) + 192
                    identities[key] = evidence
        if size > IDENTITY_LIMIT:
            raise ValueError('Boss 身份汇总超过显示预算，完整商店记录仍可分页或导出')
    return [{'round': key[0], 'seat': key[1], 'stageId': key[2], 'modeId': key[3],
             'hand': {'items': list(items.values())}} for key, items in groups.items()]


def export_chunks(report: dict, rows: Iterable[dict]) -> Iterator[bytes]:
    base = {key: value for key, value in report.items() if key not in {'shopHistory', 'shopHistoryRef'}}
    if report.get('shopHistoryStatus') == 'unavailable':
        yield encode(base).encode('utf-8')
        return
    yield ('{"shopArchiveVersion":1,"report":' + encode(base) + ',"rows":[\n').encode('utf-8')
    first = True
    for row in rows:
        if not first:
            yield b',\n'
        yield encode(row).encode('utf-8')
        first = False
    yield b'\n]}' if not first else b']}'
