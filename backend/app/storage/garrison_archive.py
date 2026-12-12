"""Incremental, atomic garrison checkpoints. No live pointers enter this store."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import logging
import os
import re
from pathlib import Path
from itertools import chain
import sqlite3
import sys
from threading import RLock
import time
from typing import Iterable, Iterator

from ..errors import StorageError, storage_is_full
from ..resource_control.budget import BudgetExceeded, StorageCapacityExceeded, DirectoryQuota
from .recovery import safe_owned_path


REPORT_LIMIT = 8 * 1024 * 1024
MATCH_LIMIT = 128 * 1024 * 1024
DATABASE_LIMIT = 4 * 1024 * 1024 * 1024
PAGE_LIMIT = 4 * 1024 * 1024
RESUME_LIMIT = 16 * 1024 * 1024
EVIDENCE_LIMIT = 8 * 1024 * 1024
_LOG = logging.getLogger(__name__)
_IDENTITY_FIELDS = ('stageId', 'stageSeed', 'self', 'memoryMatchKey', 'serverMatchKey')
_MATCH_DIGEST = re.compile(r'[0-9a-f]{64}')
_V2_COLUMNS = {
    'reports': {'sequence', 'session', 'payload', 'revision', 'shop_revision', 'row_count', 'row_bytes',
                'match_key', 'seat', 'finished', 'saved_ns', 'unavailable', 'coverage'},
    'shop_rows': {'session', 'round', 'seat', 'goods_type', 'refresh_seq', 'ordinal', 'row_revision', 'payload', 'bytes'},
    'legacy_imports': {'source', 'digest', 'session', 'revision', 'retired'},
}


def encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def row_key(row: dict) -> tuple[int, int, int, int]:
    result = tuple(row[key] for key in ('round', 'seat', 'goodsType', 'seq'))
    if any(type(value) is not int for value in result):
        raise ValueError('商店记录身份无效')
    return result


def shop_watermark(report: dict) -> int:
    """Missing legacy metadata is zero; malformed present metadata is rejected."""
    value = (report.get('archive') or {}).get('shopWatermark', 0)
    if type(value) is not int or value < 0:
        raise ValueError('商店检查点水位无效')
    return value


@dataclass(frozen=True, slots=True)
class RowChange:
    key: tuple[int, int, int, int]
    revision: int
    payload: str
    size: int
    merge: bool = False

    @property
    def memory_bytes(self) -> int:
        return sys.getsizeof(self) + sys.getsizeof(self.key) + sys.getsizeof(self.payload) + sys.getsizeof(self.revision) + sum(
            sys.getsizeof(part) for part in self.key)

    @classmethod
    def capture(cls, row: dict, revision: int, *, merge: bool = False) -> RowChange:
        payload = encode(row)
        return cls(row_key(row), revision, payload, len(payload.encode('utf-8')), merge)


class ArchiveCapacityError(BudgetExceeded):
    pass


class ArchiveStorageCapacityError(ArchiveCapacityError, StorageCapacityExceeded):
    pass


class ArchiveRevisionChanged(ValueError):
    pass


_SCHEMA = (
    '''CREATE TABLE reports (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL UNIQUE,
        payload TEXT NOT NULL, revision INTEGER NOT NULL, shop_revision INTEGER NOT NULL DEFAULT 0,
        row_count INTEGER NOT NULL DEFAULT 0, row_bytes INTEGER NOT NULL DEFAULT 0,
        match_key TEXT NOT NULL, seat INTEGER, finished INTEGER NOT NULL,
        saved_ns INTEGER NOT NULL, unavailable INTEGER NOT NULL DEFAULT 0,
        coverage TEXT NOT NULL DEFAULT 'null', evidence_watermark INTEGER NOT NULL DEFAULT 0,
        evidence_bytes INTEGER NOT NULL DEFAULT 0)''',
    '''CREATE TABLE shop_rows (
        session TEXT NOT NULL REFERENCES reports(session) ON DELETE CASCADE,
        round INTEGER NOT NULL, seat INTEGER NOT NULL, goods_type INTEGER NOT NULL,
        refresh_seq INTEGER NOT NULL, ordinal INTEGER NOT NULL, row_revision INTEGER NOT NULL,
        payload TEXT NOT NULL, bytes INTEGER NOT NULL,
        PRIMARY KEY(session,round,seat,goods_type,refresh_seq), UNIQUE(session,ordinal))''',
    'CREATE INDEX shop_round ON shop_rows(session,round,ordinal)',
    '''CREATE TABLE legacy_imports (
        source TEXT PRIMARY KEY, digest TEXT NOT NULL, session TEXT NOT NULL,
        revision INTEGER NOT NULL, retired INTEGER NOT NULL DEFAULT 0)''',
)

_EVIDENCE_SCHEMA = '''CREATE TABLE IF NOT EXISTS settlement_evidence (
    session TEXT NOT NULL REFERENCES reports(session) ON DELETE CASCADE,
    event_id TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL, bytes INTEGER NOT NULL,
    PRIMARY KEY(session,event_id))'''


class GarrisonArchive:
    def __init__(self, path: Path, *, match_limit: int = MATCH_LIMIT,
                 database_limit: int = DATABASE_LIMIT) -> None:
        self.path = Path(path)
        self.match_limit, self.database_limit = match_limit, database_limit
        self._lock = RLock()
        self._metrics = {'rowsWritten': 0, 'rowBytesWritten': 0, 'commits': 0}
        # Migration may overlap source, a previous backup, its replacement and
        # a worst-case DELETE journal. This is transient admission, not a larger
        # runtime database limit; all bytes remain included in storage status.
        self._migration_quota = DirectoryQuota(self.path.parent, 4 * database_limit + 1024 * 1024)

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        code = 'STORAGE.WRITE_FAILED' if write else 'STORAGE.READ_FAILED'
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.is_symlink():
                raise ValueError('归档数据库不能是链接')
            with self._lock, closing(sqlite3.connect(self.path, timeout=5, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA foreign_keys=ON')
                db.execute('PRAGMA synchronous=FULL')
                version = db.execute('PRAGMA user_version').fetchone()[0]
                if version == 0:
                    db.execute('BEGIN IMMEDIATE')
                    with db:
                        if db.execute('PRAGMA user_version').fetchone()[0] == 0:
                            for statement in _SCHEMA:
                                db.execute(statement)
                            db.execute(_EVIDENCE_SCHEMA)
                            db.execute('PRAGMA user_version=3')
                    version = 3
                elif version == 1:
                    code = 'STORAGE.MIGRATION_FAILED'
                    db.execute('BEGIN IMMEDIATE')
                    with db:
                        columns = {row[1] for row in db.execute('PRAGMA table_info(reports)')}
                        if 'coverage' not in columns:
                            db.execute("ALTER TABLE reports ADD COLUMN coverage TEXT NOT NULL DEFAULT 'null'")
                            for row in db.execute('SELECT session,payload FROM reports').fetchall():
                                health = (json.loads(row['payload']).get('archive') or {}).get('storage')
                                db.execute('UPDATE reports SET coverage=? WHERE session=?', (encode(health), row['session']))
                        db.execute('PRAGMA user_version=2')
                    version = 2
                if version == 2:
                    code = 'STORAGE.MIGRATION_FAILED'
                    source_bytes = db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0]
                    with self._migration_quota.reserve(2 * source_bytes + 1024 * 1024):
                        db.execute('BEGIN IMMEDIATE')
                        with db:
                            if db.execute('PRAGMA user_version').fetchone()[0] == 2:
                                self._backup_v2()
                                columns = {row[1] for row in db.execute('PRAGMA table_info(reports)')}
                                for name in ('evidence_watermark', 'evidence_bytes'):
                                    if name not in columns:
                                        db.execute(f'ALTER TABLE reports ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0')
                                db.execute(_EVIDENCE_SCHEMA)
                                db.execute('PRAGMA user_version=3')
                elif version != 3:
                    raise ValueError('卫戍归档版本不兼容')
                code = 'STORAGE.WRITE_FAILED' if write else 'STORAGE.READ_FAILED'
                if write:
                    pages = max(1, self.database_limit // db.execute('PRAGMA page_size').fetchone()[0])
                    db.execute(f'PRAGMA max_page_count={pages}')
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                with db:
                    yield db
        except BudgetExceeded:
            raise
        except (OSError, sqlite3.Error, ValueError) as error:
            if isinstance(error, ValueError) and code != 'STORAGE.MIGRATION_FAILED':
                raise
            if storage_is_full(error):
                code = 'STORAGE.CAPACITY_EXCEEDED'
            message = ('卫戍归档迁移失败，原库已保留' if code == 'STORAGE.MIGRATION_FAILED'
                       else '卫戍归档存储空间不足，检查点尚未确认保存' if code == 'STORAGE.CAPACITY_EXCEEDED'
                       else '卫戍归档写入失败' if write else '卫戍归档读取失败')
            raise StorageError(code, message) from error

    @staticmethod
    def _validate_v2(db):
        if db.execute('PRAGMA user_version').fetchone()[0] != 2 or db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('归档迁移前备份版本或完整性校验失败')
        for table, required in _V2_COLUMNS.items():
            if not required <= {row[1] for row in db.execute(f'PRAGMA table_info({table})')}:
                raise ValueError('归档迁移前备份缺少必要结构')
        if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise ValueError('归档迁移前备份引用校验失败')

    def _backup_v2(self):
        """Publish only a verified complete backup; never copy an active DB file."""
        path = safe_owned_path(self.path.parent, self.path.with_suffix('.pre-evidence-v2.sqlite3').name)
        temporary = safe_owned_path(self.path.parent, self.path.with_suffix('.pre-evidence-v2.pending.sqlite3').name)
        if path.exists():
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as prior:
                self._validate_v2(prior)
        # This fixed reserved migration path bounds crash remnants to one copy.
        # It is never treated as a final backup, even if SQLite can open it.
        def pending_files():
            return tuple(safe_owned_path(self.path.parent, temporary.name + suffix)
                         for suffix in ('', '-journal', '-wal', '-shm'))
        for pending in pending_files():
            pending.unlink(missing_ok=True)
        try:
            # The migration connection holds a RESERVED lock without changes;
            # this reader sees its committed v2 view, including the latest retry.
            with closing(sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True)) as source:
                self._validate_v2(source)
                with closing(sqlite3.connect(temporary)) as backup:
                    backup.execute('PRAGMA synchronous=FULL')
                    source.backup(backup)
                    self._validate_v2(backup)
            with temporary.open('r+b') as persisted:
                os.fsync(persisted.fileno())
            temporary.replace(path)
        finally:
            for pending in pending_files():
                try:
                    pending.unlink(missing_ok=True)
                except OSError:
                    _LOG.warning('归档迁移暂存清理受阻，保留实际占用', exc_info=True,
                                 extra={'evt': 'garrison.archive.backup.cleanup', 'code': 'STORAGE.WRITE_FAILED'})

    def _before_commit(self, _db: sqlite3.Connection) -> None:
        """Failure-injection seam after every checkpoint change, before COMMIT."""

    def metrics(self) -> dict:
        with self._lock:
            return dict(self._metrics)

    def save(self, session: str, report: dict, changes: Iterable[RowChange], *,
             match_key: tuple, seat: int | None, finished: bool, revision: int | None,
             unavailable: bool = False, legacy: tuple[str, str] | None = None,
             sources: tuple[str, ...] = (), retention_limit: int | None = None,
             protected: tuple[str, ...] = (), saved_ns: int | None = None,
             evidence: tuple = (), evidence_watermark: int | None = None) -> bool:
        if evidence_watermark is not None:
            report = {**report, 'evidenceState': {**report.get('evidenceState', {}),
                      'persistenceState': 'failed' if report.get('evidenceState', {}).get('evidenceGaps') else 'committed',
                      'committedWatermark': evidence_watermark}}
        payload = encode(report)
        payload_bytes = len(payload.encode('utf-8'))
        if payload_bytes > REPORT_LIMIT:
            raise ArchiveStorageCapacityError('战报超过大小上限')
        writes = row_bytes_written = 0
        seat = seat if type(seat) is int and 1 <= seat <= 4 else None
        with self.transaction(write=True) as db:
            previous = db.execute('SELECT * FROM reports WHERE session=?', (session,)).fetchone()
            if previous and ((previous['finished'] and not finished)
                             or revision is not None and previous['revision'] >= revision):
                return False
            if previous:
                prior = (json.loads(previous['payload']).get('capture') or {})
                current = report.get('capture') or {}
                for key in _IDENTITY_FIELDS:
                    if prior.get(key) is not None and current.get(key) is not None and prior[key] != current[key]:
                        raise ValueError('归档身份变化，不能混合不同对局或席位的数据')
            watermark = shop_watermark(report)
            if previous:
                watermark = max(watermark, self._saved_watermark(db, session, previous['payload']))
            for source in sources:
                if source != session:
                    header = db.execute('SELECT payload FROM reports WHERE session=?', (source,)).fetchone()
                    if header:
                        watermark = max(watermark, self._saved_watermark(db, source, header['payload']))
            next_revision = revision if revision is not None else (previous['revision'] if previous else -1)
            coverage = encode((report.get('archive') or {}).get('storage'))
            db.execute('''INSERT INTO reports(session,payload,revision,match_key,seat,finished,saved_ns,unavailable,coverage)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(session) DO UPDATE SET payload=excluded.payload,
                revision=excluded.revision,finished=excluded.finished,saved_ns=excluded.saved_ns,
                match_key=excluded.match_key,seat=excluded.seat,unavailable=excluded.unavailable,coverage=excluded.coverage''',
                       (session, payload, next_revision, encode(match_key), seat, int(finished),
                        saved_ns if saved_ns is not None else time.time_ns(), int(unavailable), coverage))
            count = previous['row_count'] if previous else 0
            total = previous['row_bytes'] if previous else 0
            changed = bool(previous and (previous['unavailable'] != int(unavailable) or previous['coverage'] != coverage))
            # Copy proved old sessions with the SAME SQLite connection. Opening
            # a second reader after cache spill would deadlock on our own writer.
            for change in chain(self._source_changes(db, session, report, sources), changes):
                if type(change.revision) is not int or change.revision < 0:
                    raise ValueError('商店记录修订号无效')
                watermark = max(watermark, change.revision)
                if change.size > REPORT_LIMIT:
                    raise ArchiveStorageCapacityError('单条商店记录超过归档预算，检查点尚未提交')
                old = db.execute('''SELECT payload,bytes,row_revision FROM shop_rows
                    WHERE session=? AND round=? AND seat=? AND goods_type=? AND refresh_seq=?''',
                                 (session, *change.key)).fetchone()
                if old and change.merge:
                    from ..services.garrison_shop_history import _merge_refresh
                    merged = _merge_refresh(json.loads(old['payload']), json.loads(change.payload))
                    change = RowChange.capture(merged, old['row_revision'], merge=True)
                if old and (old['payload'] == change.payload
                            or not change.merge and old['row_revision'] > change.revision):
                    continue
                total += change.size - (old['bytes'] if old else 0)
                db.execute('''INSERT INTO shop_rows VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(session,round,seat,goods_type,refresh_seq) DO UPDATE SET
                    row_revision=excluded.row_revision,payload=excluded.payload,bytes=excluded.bytes''',
                           (session, *change.key, count, change.revision, change.payload, change.size))
                count += int(old is None)
                writes += 1
                row_bytes_written += change.size
                changed = True
            # This is the producer's observation floor, independent of the page
            # token. Rejected rows and revision-zero cross-session copies still
            # carry it. Publish it in the SAME report/row checkpoint transaction.
            report = {**report, 'archive': {**report.get('archive', {}), 'shopWatermark': watermark}}
            prior_evidence = json.loads(previous['payload']).get('evidenceState') if previous else None
            current_evidence = report.get('evidenceState')
            if prior_evidence is not None or current_evidence is not None:
                if (prior_evidence is not None and not isinstance(prior_evidence, dict)
                        or current_evidence is not None and not isinstance(current_evidence, dict)):
                    raise ValueError('证据持久化状态格式无效')
                state = {**(prior_evidence or {}), **(current_evidence or {})}
                gaps = [(value or {}).get('evidenceGaps', 0) for value in (prior_evidence, current_evidence)]
                if any(type(value) is not int or value < 0 for value in gaps):
                    raise ValueError('证据历史缺口计数无效')
                state['evidenceGaps'] = max(gaps)
                if state['evidenceGaps']:
                    state['persistenceState'] = 'failed'
                report = {**report, 'evidenceState': state}
            public = {**report, 'shopHistoryRef': {'schema': 2,
                'token': self.token(session, (previous['shop_revision'] if previous else 0) + int(changed)),
                'count': count}}
            if len(encode(public).encode('utf-8')) > REPORT_LIMIT:
                raise ArchiveStorageCapacityError('战报及商店索引超过大小上限')
            db.execute('''UPDATE reports SET payload=?,row_count=?,row_bytes=?,shop_revision=shop_revision+?
                WHERE session=?''', (encode(report), count, total, int(changed), session))
            evidence_bytes = previous['evidence_bytes'] if previous else 0
            evidence_entries = chain(self._source_evidence(db, session, report, sources),
                                     ((entry, False) for entry in evidence))
            for entry, inherited in evidence_entries:
                old = db.execute('SELECT bytes,payload FROM settlement_evidence WHERE session=? AND event_id=?',
                                 (session, entry.event_id)).fetchone()
                if inherited and old is not None and old['payload'] != entry.payload:
                    raise ArchiveRevisionChanged('历史证据身份冲突，保留各来源，不提交混合记录')
                if old is None:
                    evidence_bytes += entry.size
                    if evidence_bytes > EVIDENCE_LIMIT:
                        raise ArchiveStorageCapacityError('本局关键证据超过容量上限，检查点尚未提交')
                    db.execute('INSERT INTO settlement_evidence VALUES(?,?,?,?,?)',
                               (session, entry.event_id, entry.revision, entry.payload, entry.size))
                    row_bytes_written += entry.size
            db.execute('''UPDATE reports SET evidence_bytes=?, evidence_watermark=MAX(evidence_watermark,?)
                          WHERE session=?''', (evidence_bytes, evidence_watermark or 0, session))
            if retention_limit is not None:
                self._prune_db(db, retention_limit, session, protected)
            group_size = db.execute('''SELECT COALESCE(SUM(row_bytes+evidence_bytes+length(CAST(payload AS BLOB))),0)
                FROM reports WHERE match_key=?''', (encode(match_key),)).fetchone()[0]
            if group_size > self.match_limit:
                raise ArchiveStorageCapacityError('本局卫戍归档已达到容量上限')
            if legacy:
                db.execute('INSERT INTO legacy_imports VALUES(?,?,?,?,0)',
                           (*legacy, session, next_revision))
            self._before_commit(db)
        with self._lock:
            self._metrics['rowsWritten'] += writes
            self._metrics['rowBytesWritten'] += row_bytes_written
            self._metrics['commits'] += 1
        return True

    @staticmethod
    def _source_evidence(db: sqlite3.Connection, session: str, report: dict, sources: tuple[str, ...]):
        from ..services.garrison_evidence import EvidenceRecord
        capture = report.get('capture') or {}
        for source in reversed(sources):
            if source == session:
                continue
            # _source_changes already validated every source's current known
            # identity in this same transaction. Evidence additionally needs a
            # strong match binding; legacy seed-only histories are not proof.
            header = db.execute('SELECT payload FROM reports WHERE session=?', (source,)).fetchone()
            if header is None:
                raise ArchiveRevisionChanged('历史证据来源已被回收')
            document = json.loads(header['payload'])
            state = document.get('evidenceState') or {}
            if not isinstance(state, dict) or type(state.get('evidenceGaps', 0)) is not int or state.get('evidenceGaps', 0) < 0:
                raise ArchiveRevisionChanged('历史证据缺口状态无法核验，保留原档')
            if state.get('evidenceGaps', 0):
                # The existing counter belongs to one producer. A foreign gap
                # cannot be silently relabelled as this journal's counter.
                raise ArchiveRevisionChanged('历史证据含其他捕获的缺口，不能无损合并；原档已保留')
            if db.execute('SELECT 1 FROM settlement_evidence WHERE session=? LIMIT 1', (source,)).fetchone() is None:
                continue
            prior = document.get('capture') or {}
            if not any(isinstance(prior.get(key), str) and _MATCH_DIGEST.fullmatch(prior[key])
                       and prior[key] == capture.get(key)
                       for key in ('memoryMatchKey', 'serverMatchKey')):
                raise ArchiveRevisionChanged('历史证据缺少相同战局强标识，保留原档')
            for saved in db.execute('SELECT event_id,revision,payload,bytes FROM settlement_evidence WHERE session=?', (source,)):
                if saved['bytes'] != len(saved['payload'].encode('utf8')):
                    raise ArchiveRevisionChanged('历史证据大小无法核验，保留原档')
                yield EvidenceRecord(saved['event_id'], saved['revision'], saved['payload'], saved['bytes']), True

    @staticmethod
    def _source_changes(db: sqlite3.Connection, session: str, report: dict,
                        sources: tuple[str, ...]) -> Iterator[RowChange]:
        from ..services.garrison_shop_history import _resume_shop_row
        capture = report.get('capture') or {}
        stage, seat = capture.get('stageId'), capture.get('self')
        selected_seat = type(seat) is int and 1 <= seat <= 4
        for source in reversed(sources):
            if source == session:
                continue
            header = db.execute('SELECT unavailable,payload FROM reports WHERE session=?', (source,)).fetchone()
            if header is None or header['unavailable']:
                raise ArchiveRevisionChanged('已核验的历史来源不再可用，不能提交不完整续接')
            prior = json.loads(header['payload']).get('capture') or {}
            if any(prior.get(key) is not None and capture.get(key) is not None and prior[key] != capture[key]
                   for key in _IDENTITY_FIELDS):
                raise ArchiveRevisionChanged('历史来源身份已变化，不能混合不同对局或席位的数据')
            condition, parameters = ('session=? AND seat=?', (source, seat)) if selected_seat else ('session=?', (source,))
            cursor = db.execute(f'SELECT payload FROM shop_rows WHERE {condition} ORDER BY ordinal', parameters)
            for saved in cursor:
                row = _resume_shop_row(json.loads(saved['payload']), stage, source, session)
                yield RowChange.capture(row, 0, merge=True)

    @staticmethod
    def _prune_db(db: sqlite3.Connection, limit: int, just_saved: str | None,
                  protected: tuple[str, ...]) -> int:
        rows = db.execute('SELECT session,match_key,seat,saved_ns FROM reports').fetchall()
        newest, matches = {}, {}
        for row in rows:
            perspective = row['match_key'], row['seat']
            rank = row['saved_ns'], row['session'] == just_saved, row['session']
            if perspective not in newest or rank > newest[perspective]:
                newest[perspective] = rank
            if row['match_key'] not in matches or rank > matches[row['match_key']]:
                matches[row['match_key']] = rank
        retained = set(sorted(matches, key=matches.get, reverse=True)[:limit])
        keep = {rank[2] for (key, _seat), rank in newest.items() if key in retained} | set(protected)
        removed = 0
        for row in rows:
            if row['session'] not in keep:
                removed += db.execute('DELETE FROM reports WHERE session=?', (row['session'],)).rowcount
                db.execute('UPDATE legacy_imports SET retired=1 WHERE session=?', (row['session'],))
        return removed

    def prune(self, limit: int, *, protected: tuple[str, ...] = ()) -> int:
        with self.transaction(write=True) as db:
            return self._prune_db(db, limit, None, protected)

    @staticmethod
    def token(session: str, revision: int) -> str:
        return f'sqlite1-{session}-{revision}'

    def report(self, session: str) -> dict | None:
        with self.transaction() as db:
            row = db.execute('SELECT * FROM reports WHERE session=?', (session,)).fetchone()
            if row is None:
                return None
            report = json.loads(row['payload'])
            if row['evidence_watermark'] or row['evidence_bytes']:
                report['evidenceState'] = {**report.get('evidenceState', {}),
                                          'persistenceState': 'failed' if report.get('evidenceState', {}).get('evidenceGaps') else 'committed',
                                          'committedWatermark': row['evidence_watermark'], 'evidenceBytes': row['evidence_bytes']}
            report['shopHistoryRef'] = {'schema': 2, 'token': self.token(session, row['shop_revision']),
                                        'count': row['row_count']}
            if row['unavailable']:
                report['shopHistoryStatus'] = 'unavailable'
            return report

    def page(self, session: str, offset: int, limit: int, number: int | None,
             token: str | None = None) -> dict | None:
        with self.transaction() as db:
            head = db.execute('SELECT shop_revision,unavailable,coverage FROM reports WHERE session=?', (session,)).fetchone()
            if head is None:
                if token is not None:
                    raise ArchiveRevisionChanged('归档已被回收，请重新打开战报')
                return None
            if token is not None and token != self.token(session, head['shop_revision']):
                raise ArchiveRevisionChanged('归档版本已变化，请重新打开战报')
            if head['unavailable']:
                raise ValueError('商店明细不可读，战报主体仍可查看')
            condition, parameters = ('session=?', (session,)) if number is None else (
                'session=? AND round=?', (session, number))
            total = db.execute(f'SELECT COUNT(*) FROM shop_rows WHERE {condition}', parameters).fetchone()[0]
            cursor = db.execute(f'''SELECT payload,bytes FROM shop_rows WHERE {condition}
                ORDER BY ordinal LIMIT ? OFFSET ?''', (*parameters, limit, offset))
            rows, size = [], 0
            for row in cursor:
                # Keep one legal wide row readable. Other rows wait for the
                # next offset; no row is truncated or skipped by a byte limit.
                if rows and size + row['bytes'] > PAGE_LIMIT:
                    break
                rows.append(json.loads(row['payload']))
                size += row['bytes']
            result = {'schema': 1, 'total': total, 'rows': rows,
                      'token': self.token(session, head['shop_revision'])}
            if len(rows) < limit and offset + len(rows) < total:
                result['nextOffset'] = offset + len(rows)
            if health := json.loads(head['coverage']):
                result['coverage'] = health
            return result

    def check_version(self, session: str, token: str, count: int | None = None) -> None:
        with self.transaction() as db:
            head = db.execute('SELECT shop_revision,row_count FROM reports WHERE session=?', (session,)).fetchone()
            if (head is None or token != self.token(session, head['shop_revision'])
                    or count is not None and count != head['row_count']):
                raise ArchiveRevisionChanged('归档已变化或被回收，请重新打开战报')

    def iter_rows(self, session: str, *, seat: int | None = None,
                  token: str | None = None) -> Iterator[dict]:
        """Bounded pages; reject a concurrent shop revision instead of mixing versions."""
        head = self.report(session)
        if head is None:
            if token is not None:
                raise ArchiveRevisionChanged('归档已被回收，请重新打开战报')
            return
        if token is not None and token != head['shopHistoryRef']['token']:
            raise ArchiveRevisionChanged('归档版本已变化，请重新打开战报')
        token, expected, offset = head['shopHistoryRef']['token'], head['shopHistoryRef']['count'], 0
        while offset < expected:
            page = self.page(session, offset, 128, None, token)
            if (not page or not page['rows'] or page['total'] != expected
                    or offset + len(page['rows']) > expected):
                raise ArchiveRevisionChanged('归档未读完即变化，未返回不完整历史')
            for row in page['rows']:
                if seat is None or row['seat'] == seat:
                    yield row
            offset += len(page['rows'])
        # Even a zero-row archive or the final in-memory page must still
        # belong to the selected revision when its consumer finishes reading.
        self.check_version(session, token, expected)

    def resume_rows(self, session: str, *, byte_limit: int = RESUME_LIMIT) -> tuple[dict, ...]:
        """One last shelf per observed scope, not the complete refresh history."""
        with self.transaction() as db:
            cursor = db.execute('''SELECT s.payload FROM shop_rows s JOIN (
                SELECT round,seat,goods_type,MAX(refresh_seq) AS seq FROM shop_rows
                WHERE session=? GROUP BY round,seat,goods_type) x
                ON s.round=x.round AND s.seat=x.seat AND s.goods_type=x.goods_type AND s.refresh_seq=x.seq
                WHERE s.session=? ORDER BY s.ordinal''', (session, session))
            from ..services.garrison_shop_history import _memory_weight
            rows, size = [], 0
            for saved in cursor:
                row = json.loads(saved['payload'])
                size += _memory_weight(row)
                if size > byte_limit:
                    raise ArchiveCapacityError('恢复的商店工作集超过预算，未恢复部分货架冒充完整状态')
                rows.append(row)
            return tuple(rows)

    def row_revision(self, session: str) -> int:
        with self.transaction() as db:
            return db.execute('SELECT COALESCE(MAX(row_revision),0) FROM shop_rows WHERE session=?',
                              (session,)).fetchone()[0]

    @staticmethod
    def _saved_watermark(db: sqlite3.Connection, session: str, payload: str, *, verify_rows=False) -> int:
        watermark = shop_watermark(json.loads(payload))
        # New checkpoints include every accepted row revision already. Only a
        # legacy/zero floor needs a scan on the write path; recovery explicitly
        # verifies MAX as well, without adding a full-history scan to each save.
        if verify_rows or watermark == 0:
            watermark = max(watermark, db.execute(
                'SELECT COALESCE(MAX(row_revision),0) FROM shop_rows WHERE session=?', (session,)).fetchone()[0])
        return watermark

    def checkpoint_watermark(self, session: str) -> int:
        with self.transaction() as db:
            report = db.execute('SELECT payload FROM reports WHERE session=?', (session,)).fetchone()
            return self._saved_watermark(db, session, report['payload'], verify_rows=True) if report else 0

    def catalog(self) -> list[dict]:
        with self.transaction() as db:
            return [dict(row) for row in db.execute('''SELECT session,sequence,match_key,seat,finished,
                saved_ns FROM reports ORDER BY saved_ns DESC,sequence DESC''')]

    def imported(self, source: str) -> bool:
        with self.transaction() as db:
            return db.execute('SELECT 1 FROM legacy_imports WHERE source=?', (source,)).fetchone() is not None

    def delete(self, sessions: Iterable[str]) -> int:
        removed = 0
        with self.transaction(write=True) as db:
            for session in sessions:
                removed += db.execute('DELETE FROM reports WHERE session=?', (session,)).rowcount
                db.execute('UPDATE legacy_imports SET retired=1 WHERE session=?', (session,))
        return removed
