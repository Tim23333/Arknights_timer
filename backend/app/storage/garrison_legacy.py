"""Read-only adapters for retained version-one JSON and .shop archives."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Iterator
from collections import Counter
from zipfile import ZIP_STORED

from .garrison_archive import REPORT_LIMIT, MATCH_LIMIT, RowChange
from ..services.garrison_shop_history import valid_shop_rows
from ..services import garrison_shop_archive as segments
from ..services.resource_archives import ArchiveLimits, bounded_archive


SESSION = re.compile(r'[0-9a-f]{32}')


def invalid_number(value: str) -> None:
    raise ValueError(f'Invalid JSON number: {value}')


def decode_report(raw: bytes, session: str) -> dict:
    report = json.loads(raw, parse_constant=invalid_number)
    if not (isinstance(report, dict) and report.get('captureSessionId') == session
            and isinstance(report.get('archive'), dict) and report['archive'].get('schema') == 1
            and type(report['archive'].get('finished')) is bool and isinstance(report.get('rounds'), dict)
            and isinstance(report.get('players'), dict)
            and (report.get('capture') is None or isinstance(report.get('capture'), dict))
            and isinstance((report.get('capture') or {}).get('stageId'), (str, type(None)))
            and type((report.get('capture') or {}).get('stageSeed')) in (int, type(None))):
        raise ValueError('战报格式无效')
    if 'shopHistory' in report and valid_shop_rows(report['shopHistory']) is None:
        report.pop('shopHistory')
        report['shopHistoryStatus'] = 'unavailable'
    capture = report.get('capture')
    if capture is not None and 'continuedSessions' in capture:
        sessions = capture['continuedSessions']
        capture['continuedSessions'] = [candidate for candidate in sessions
            if isinstance(candidate, str) and candidate != session and SESSION.fullmatch(candidate)
        ] if isinstance(sessions, list) else []
    return report


def read_report(path: Path) -> tuple[dict, str]:
    if path.is_symlink():
        raise ValueError('旧归档不能是链接')
    with path.open('rb') as source:
        raw = source.read(REPORT_LIMIT + 1025)
    if len(raw) > REPORT_LIMIT + 1024:
        raise ValueError('战报超过大小上限')
    return decode_report(raw, path.stem), sha256(raw).hexdigest()


def source_digest(root: Path, report: dict, report_digest: str) -> str:
    """Receipt covers both source files; verification never rewrites either one."""
    source = root / (report['captureSessionId'] + '.json')
    _current, actual = read_report(source)
    if actual != report_digest:
        raise ValueError('迁移中的旧战报已变化')
    ref = report.get('shopHistoryRef')
    if report.get('shopHistory') or not ref:
        return report_digest
    path = segments._path(root, report['captureSessionId'], ref.get('token'))
    digest, size = sha256(), 0
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            if size > MATCH_LIMIT + 8 * 1024 * 1024:
                raise ValueError('旧商店归档超过迁移预算')
            digest.update(chunk)
    return sha256((report_digest + ':' + digest.hexdigest()).encode('ascii')).hexdigest()


def iter_rows(root: Path, report: dict) -> Iterator[dict]:
    history = report.get('shopHistory')
    if history:
        yield from valid_shop_rows(history) or ()
        return
    ref = report.get('shopHistoryRef')
    if not ref:
        return
    if ref.get('schema') != 1 or type(ref.get('count')) is not int or ref['count'] <= 0:
        raise ValueError('商店分段索引无效')
    limits = ArchiveLimits(entries=16384, directory_bytes=4 * 1024 * 1024,
                          name_bytes=64, expanded_bytes=MATCH_LIMIT, member_bytes=MATCH_LIMIT)
    with bounded_archive(segments._path(root, report['captureSessionId'], ref.get('token')), limits) as bundle:
        member = bundle.getinfo('index.json')
        if member.compress_type != ZIP_STORED or member.file_size > 4 * 1024 * 1024:
            raise ValueError('商店分段索引超过预算或格式无效')
        index = json.loads(bundle.read(member))
        count = (ref['count'] + segments.CHUNK_ROWS - 1) // segments.CHUNK_ROWS
        if not isinstance(index, list) or len(index) != count:
            raise ValueError('商店分段索引数量无效')
        expected = {'index.json', *(f'{i}.jsonl' for i in range(count))}
        if len(bundle.infolist()) != len(expected) or set(bundle.namelist()) != expected:
            raise ValueError('商店分段存在重复或未知成员')
        for i, counts in enumerate(index):
            if (not isinstance(counts, dict) or any(not key.isdecimal() or type(n) is not int or n <= 0
                    for key, n in counts.items())
                    or sum(counts.values()) != min(segments.CHUNK_ROWS, ref['count'] - i * segments.CHUNK_ROWS)):
                raise ValueError('商店分段回合计数无效')
            member = bundle.getinfo(f'{i}.jsonl')
            if member.compress_type != ZIP_STORED:
                raise ValueError('商店分段格式无效')
            actual = Counter()
            with bundle.open(member) as source:
                while line := source.readline(REPORT_LIMIT + 2):
                    if len(line) > REPORT_LIMIT + 1:
                        raise ValueError('旧商店记录超过单行预算')
                    row = json.loads(line)
                    if valid_shop_rows({'schema': 1, 'rows': [row]}) is None:
                        raise ValueError('商店分段内容无效')
                    actual[str(row['round'])] += 1
                    if sum(actual.values()) > segments.CHUNK_ROWS:
                        raise ValueError('商店分段行数超过索引')
                    yield row
            if actual != counts:
                raise ValueError('商店分段与索引不一致')


def changes(root: Path, report: dict) -> Iterator[RowChange]:
    for revision, row in enumerate(iter_rows(root, report), 1):
        yield RowChange.capture(row, revision)


def verified_changes(root: Path, report: dict, report_digest: str, expected: str) -> Iterator[RowChange]:
    yield from changes(root, report)
    if source_digest(root, report, report_digest) != expected:
        raise ValueError('迁移中的旧商店记录已变化，未提交混合版本')
