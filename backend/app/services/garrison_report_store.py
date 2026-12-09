"""Store completed or interrupted garrison reports in Timeline's data directory."""
import json
import logging
import re
import zlib
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock

from ..storage_paths import data_root
from ..errors import StorageError
from ..resource_control.budget import BudgetExceeded, StorageCapacityExceeded
from zipfile import BadZipFile
from .garrison_report_evidence import restore_archived_token_rounds
from .garrison_round_integrity import project_settled_assists
from .garrison_shop_history import ShopHistory, valid_shop_rows
from ..storage.garrison_archive import GarrisonArchive, RowChange, ArchiveRevisionChanged, shop_watermark
from ..storage.garrison_budget import ArchiveWorkBudget
from ..storage import garrison_legacy
from ..storage import garrison_queries
from types import SimpleNamespace


_LOG = logging.getLogger(__name__)
_SESSION = re.compile(r'[0-9a-f]{32}')
_MEMORY_MATCH = re.compile(r'[0-9a-f]{64}')
_MAX_BYTES = 8 * 1024 * 1024
_RECENT_LIMIT = 16
# 只保留最近 20 局；同一局因重启产生的多份快照按"一局"计，超出按 FIFO 删最旧。
_MAX_MATCHES = 20
_SEGMENT_ERRORS = (FileNotFoundError, BadZipFile, KeyError, TypeError, ValueError, RuntimeError, EOFError, zlib.error)


class ShopHistoryUnavailable(ValueError):
    pass


class ArchiveVersionChanged(ValueError):
    """A paged reader is holding an earlier archive revision."""


def _read_warning(message, event):
    _LOG.warning(message, exc_info=True, extra={'evt': event, 'code': 'STORAGE.READ_FAILED'})


def _cleanup_warning():
    _LOG.warning('卫戍战报文件清理失败', exc_info=True,
                 extra={'evt': 'garrison.archive.cleanup', 'code': 'STORAGE.WRITE_FAILED'})


def _invalid_number(value: str):
    raise ValueError(f'Invalid JSON number: {value}')


def _decode_report(raw: bytes, session: str) -> dict:
    report = json.loads(raw, parse_constant=_invalid_number)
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
        capture['continuedSessions'] = [
            candidate for candidate in sessions
            if isinstance(candidate, str) and candidate != session and _SESSION.fullmatch(candidate)
        ] if isinstance(sessions, list) else []
    return report


def _summary(report: dict) -> dict:
    rounds = [(int(key), row) for key, row in report['rounds'].items()
              if re.fullmatch(r'[1-9][0-9]?', key) and isinstance(row, dict)]
    number, latest = max(rounds, default=(0, {}), key=lambda pair: pair[0])
    # 人数不固定：以实际出现的座位为准，不能按 4 人写死，否则 2/3 人局永远"数据不完整"。
    players = report.get('players') if isinstance(report.get('players'), dict) else {}
    seat_ids = {'1', '2', '3', '4'}
    seats = {str(seat) for seat, name in players.items()
             if str(seat) in seat_ids and isinstance(name, str) and name.strip()}
    for _, row in rounds:
        for field in ('leaks', 'leak_minimums'):
            values = row.get(field) if isinstance(row.get(field), dict) else {}
            seats.update(str(seat) for seat in values if str(seat) in seat_ids)
    expected = len(seats) or len(players)
    total = coverage = 0
    partial = bound = False
    for _, row in rounds:
        leaks = row.get('leaks') if isinstance(row.get('leaks'), dict) else {}
        minimums = row.get('leak_minimums') if isinstance(row.get('leak_minimums'), dict) else {}
        for seat in seats:
            value = leaks.get(seat)
            if type(value) is int and value >= 0:
                partial |= row.get('leaks_status') != 'reported'
            else:
                value = minimums.get(seat)
                if type(value) is not int or value < 0:
                    continue
                partial = bound = True
            total += value
            coverage += 1
    complete = coverage >= len(rounds) * expected if expected else False
    return {'round': number, 'phase': latest.get('phase'), 'players': [
        name for seat in sorted(seats, key=int) if isinstance(name := players.get(seat), str)
    ], 'leaks': total if coverage else None, 'leakBound': bound,
        'leakPartial': bool(coverage and (partial or number != len(rounds) or not complete))}


class _ArchiveEntry:
    def __init__(self, row):
        self.stem, self.modified = row['session'], row['saved_ns']

    def stat(self):
        return SimpleNamespace(st_mtime_ns=self.modified)


class GarrisonReportStore:
    """Public archive facade; SQLite is authoritative after verified import."""

    def __init__(self, root: Path | None = None, *, archive=None):
        self.root = Path(root) if root is not None else data_root() / 'garrison' / 'reports'
        database = self.root / 'archive.sqlite3' if root is not None else self.root.parent / 'archive.sqlite3'
        self.archive = archive if archive is not None else GarrisonArchive(database)
        self._disk_lock, self._write_lock = RLock(), RLock()
        self._legacy_errors = {}
        self._writer_lock = RLock()
        self._writer = None
        self.work_budget = ArchiveWorkBudget()
        self.shop_history = ShopHistory(load_rows=self.iter_shop_rows, budget=self.work_budget)

    def _path(self, session):
        if not isinstance(session, str) or not _SESSION.fullmatch(session):
            raise ValueError('无效的战报标识')
        path = self.root / f'{session}.json'
        if path.is_symlink() or not path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError('无效的战报路径')
        return path

    def _import_session(self, session, *, strict=False):
        path = self._path(session)
        if not path.is_file() or self.archive.imported(path.name) or self.archive.report(session) is not None:
            return
        try:
            report, digest = garrison_legacy.read_report(path)
            source_digest = digest
            unavailable = report.get('shopHistoryStatus') == 'unavailable'
            if not unavailable:
                try:
                    source_digest = garrison_legacy.source_digest(self.root, report, digest)
                    for _ in garrison_legacy.changes(self.root, report):
                        pass
                except (BudgetExceeded, StorageError):
                    raise
                except _SEGMENT_ERRORS:
                    unavailable = True
                    report['shopHistoryStatus'] = 'unavailable'
                    _read_warning('旧商店分段不可读，保留对局结算', 'garrison.archive.shop')
            document = {key: value for key, value in report.items() if key not in {'shopHistory', 'shopHistoryRef'}}
            cap = report.get('capture') or {}
            changes = () if unavailable else garrison_legacy.verified_changes(self.root, report, digest, source_digest)
            self.archive.save(session, document, changes, match_key=self._match_key(report, session),
                seat=cap.get('self'), finished=report['archive']['finished'],
                revision=report['archive'].get('revision'), unavailable=unavailable,
                legacy=(path.name, source_digest), saved_ns=path.stat().st_mtime_ns)
            self._legacy_errors.pop(session, None)
        except BudgetExceeded:
            raise
        except (OSError, ValueError, TypeError, RecursionError) as error:
            if strict:
                raise StorageError('STORAGE.READ_FAILED', '旧卫戍战报读取失败') from error
            if session not in self._legacy_errors:
                self._legacy_errors[session] = type(error).__name__
                _read_warning('卫戍战报读取失败', 'garrison.archive.read')

    def _migrate_legacy(self):
        if self.root.is_dir():
            for path in self.root.glob('*.json'):
                if _SESSION.fullmatch(path.stem) and not path.is_symlink():
                    self._import_session(path.stem)

    def with_shop_history(self, report):
        session = report['captureSessionId']
        return {**report, **self.shop_history.checkpoint(session)}

    def archive_writer(self):
        from .garrison_archive_writer import ArchiveWriter
        return ArchiveWriter(self)

    def save(self, report, *, finished, revision=None):
        session = report.get('captureSessionId')
        self._path(session)
        with self._write_lock, self._disk_lock:
            self._import_session(session, strict=True)
            previous = self.archive.report(session)
            if previous and (previous['archive']['finished'] and not finished
                    or revision is not None and previous['archive'].get('revision', -1) >= revision):
                return
            batch, sources = report.get('_shopBatch', ()), report.get('_shopSources', ())
            watermark = shop_watermark(report)
            if '_shopWatermark' in report:
                captured = report['_shopWatermark']
                if type(captured) is not int or captured < 0:
                    raise ValueError('商店检查点水位无效')
                watermark = max(watermark, captured)
            document = {key: value for key, value in report.items()
                        if key not in {'shopHistory', 'shopHistoryRef'} and not key.startswith(('_shop', '_evidence'))}
            history = report.get('shopHistory')
            unavailable = document.get('shopHistoryStatus') == 'unavailable'
            if history is not None:
                rows = valid_shop_rows(history)
                if rows is None:
                    unavailable = True
                    document['shopHistoryStatus'] = 'unavailable'
                else:
                    start = max(watermark, self.archive.checkpoint_watermark(session))
                    batch = tuple(RowChange.capture(row, start + index) for index, row in enumerate(rows, 1))
            archive = {'schema': 1, 'finished': bool(finished),
                       'savedAt': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                       'shopWatermark': watermark}
            if revision is not None:
                archive['revision'] = revision
            elif previous and 'revision' in previous['archive']:
                archive['revision'] = previous['archive']['revision']
            if report.get('_shopHealth'):
                archive['storage'] = report['_shopHealth']
            elif previous and ((previous.get('archive') or {}).get('storage') or {}).get('state') == 'partial':
                # Reopening the application cannot make an actual historical
                # evidence gap disappear. A successful retry only drains dirty rows.
                archive['storage'] = previous['archive']['storage']
            document['archive'] = archive
            document = _decode_report(json.dumps(document, ensure_ascii=False, allow_nan=False).encode('utf-8'), session)
            cap = document.get('capture') or {}
            try:
                committed = self.archive.save(session, document,
                    batch, sources=sources, retention_limit=_MAX_MATCHES,
                    protected=self.shop_history.protected_sources(excluding=session),
                    match_key=self._match_key(document, session), seat=cap.get('self'),
                    finished=finished, revision=revision, unavailable=unavailable,
                    evidence=report.get('_evidenceBatch', ()), evidence_watermark=report.get('_evidenceWatermark'))
            except StorageCapacityExceeded as error:
                raise StorageError('STORAGE.CAPACITY_EXCEEDED', str(error)) from error
            except BudgetExceeded:
                raise
            except ArchiveRevisionChanged as error:
                raise ArchiveVersionChanged(str(error)) from error
            except (OSError, ValueError, TypeError, RecursionError) as error:
                raise StorageError('STORAGE.WRITE_FAILED', '卫戍战报归档失败') from error
            if committed:
                self.shop_history.acknowledge(session, batch, report.get('_shopWatermark'))
                self.shop_history.acknowledge_sources(session, sources)
                if journal := report.get('_evidenceOwner'):
                    journal.acknowledge(report['_evidenceWatermark'])

    def flush_shop(self, session):
        # Report read + row-only publication are one serialized read-modify-write.
        # A concurrent full checkpoint must not be replaced by this older body.
        with self._write_lock:
            with self._disk_lock:
                report = self._read(session, False, True)
            if report is None:
                if self.shop_history.sources(session):
                    # Only the capture owner has the complete merged report after
                    # cross-session recovery. Do not publish a shop-only placeholder.
                    raise StorageError('STORAGE.WRITE_FAILED', '续接战报的完整检查点尚未提交，请稍后重试')
                report = {'captureSessionId': session, 'rounds': {}, 'players': {}}
            self.save(self.with_shop_history(report), finished=(report.get('archive') or {}).get('finished') is True)

    def barrier(self, session, timeout=2.0):
        if (self.shop_history.committed(session) >= self.shop_history.watermark(session)
                and not self.shop_history.sources(session)):
            return True
        writer = self.archive_writer()
        if not writer.barrier(session, self.shop_history.watermark(session), timeout=timeout):
            raise StorageError('STORAGE.WRITE_FAILED', '商店历史尚未可靠保存，请稍后重试')
        return True

    def shop_page(self, session, offset, limit, round_number, token=None):
        self._path(session)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 0 < limit <= 200:
            raise ValueError('商店分页范围无效')
        if token is None:
            self.barrier(session)
        self._import_session(session, strict=True)
        try:
            return self.archive.page(session, offset, limit, round_number, token)
        except BudgetExceeded:
            raise
        except ArchiveRevisionChanged as error:
            raise ArchiveVersionChanged(str(error)) from error
        except ValueError as error:
            raise ShopHistoryUnavailable(str(error)) from error

    def iter_shop_rows(self, session, *, seat=None):
        if not isinstance(session, str) or not _SESSION.fullmatch(session):
            return
        self._import_session(session, strict=True)
        yield from self.archive.iter_rows(session, seat=seat)

    def _read(self, session, include_shop, strict):
        if not isinstance(session, str) or not _SESSION.fullmatch(session):
            if strict:
                raise ValueError('无效的战报标识')
            return None
        try:
            self._import_session(session, strict=strict)
            report = self.archive.report(session)
            if report is None:
                return None
            restore_archived_token_rounds(report)
            if include_shop and report.get('shopHistoryStatus') != 'unavailable':
                try:
                    report['shopHistory'] = {'schema': 1, 'rows': list(self.archive.iter_rows(session))}
                except BudgetExceeded:
                    raise
                except ArchiveRevisionChanged as error:
                    raise ArchiveVersionChanged(str(error)) from error
                except (ValueError, TypeError, RecursionError):
                    report['shopHistoryStatus'] = 'unavailable'
                    _read_warning('商店明细读取失败，保留对局结算', 'garrison.archive.shop')
            return report
        except (BudgetExceeded, ArchiveVersionChanged):
            raise
        except (OSError, ValueError, RecursionError) as error:
            if strict:
                raise StorageError('STORAGE.READ_FAILED', '卫戍战报读取失败') from error
            _read_warning('卫戍战报读取失败', 'garrison.archive.read')
            return None

    def read(self, session, *, include_shop=True, strict=False):
        with self._disk_lock:
            report = self._read(session, include_shop, strict)
        if report is None:
            return None
        report = project_settled_assists(report)
        report.pop('pcEscapeEvidence', None)
        return report

    def _resume_view(self, session):
        report = self._read(session, False, True)
        available = report is not None and report.get('shopHistoryStatus') != 'unavailable'
        if available and not isinstance(report.get('records'), (list, tuple)):
            report['records'] = garrison_queries.resume_operations(
                self.archive.iter_rows(session), (report.get('capture') or {}).get('self'))
        return ({**report, '_shopResumeRows': self.archive.resume_rows(session) if available else (),
                 '_shopSourceSession': session if available else None, '_shopSources': (session,) if available else (),
                 '_shopRowRevision': self.archive.checkpoint_watermark(session)} if report else None)

    def _query_head(self, session, token):
        self._path(session)
        if token is None:
            self.barrier(session)
        report = self.read(session, include_shop=False, strict=True)
        if token is not None and (report is None or token != report['shopHistoryRef']['token']):
            raise ArchiveVersionChanged('归档版本已变化，请重新打开战报')
        return report

    def operations_page(self, session, offset=0, limit=200, round_number=None, token=None):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 0 < limit <= 200:
            raise ValueError('操作记录分页范围无效')
        report = self._query_head(session, token)
        if report is None:
            return None
        try:
            rows = self.archive.iter_rows(session, token=report['shopHistoryRef']['token'])
            result = garrison_queries.operations_page(report, rows, offset, limit, round_number)
            # Explicit operation records do not consume the shop iterator.
            # They still must reject a header removed during this projection.
            self.archive.check_version(session, report['shopHistoryRef']['token'], report['shopHistoryRef']['count'])
            return {**result, 'token': report['shopHistoryRef']['token']}
        except ArchiveRevisionChanged as error:
            raise ArchiveVersionChanged(str(error)) from error

    def shop_identities(self, session, round_number, token=None):
        if type(round_number) is not int or not 1 <= round_number <= 99:
            raise ValueError('Boss 回合范围无效')
        report = self._query_head(session, token)
        if report is None:
            return None
        version = report['shopHistoryRef']['token']
        try:
            rows = garrison_queries.identity_rows(self.archive.iter_rows(session, token=version), round_number)
            self.archive.check_version(session, version, report['shopHistoryRef']['count'])
            return {'schema': 1, 'rows': rows, 'token': version}
        except ArchiveRevisionChanged as error:
            raise ArchiveVersionChanged(str(error)) from error

    def export_chunks(self, session, token=None):
        report = self._query_head(session, token)
        if report is None:
            raise LookupError('卫戍战报不存在')
        try:
            yield from garrison_queries.export_chunks(report, self.archive.iter_rows(
                session, token=report['shopHistoryRef']['token']))
            self.archive.check_version(session, report['shopHistoryRef']['token'], report['shopHistoryRef']['count'])
        except ArchiveRevisionChanged as error:
            raise ArchiveVersionChanged(str(error)) from error

    def _report_files(self):
        self._migrate_legacy()
        return [_ArchiveEntry(row) for row in self.archive.catalog()]

    @staticmethod
    def _match_key(report, session):
        capture = report.get('capture') or {}
        if capture.get('source') == 'host_protocol':
            return ('session', session)
        memory_key = capture.get('memoryMatchKey')
        if isinstance(memory_key, str) and _MEMORY_MATCH.fullmatch(memory_key):
            return ('pc_memory', memory_key, session)
        stage, seed = capture.get('stageId'), capture.get('stageSeed')
        return ('match', stage, seed) if stage and seed is not None else ('session', session)

    def prune(self):
        with self._write_lock, self._disk_lock:
            self._migrate_legacy()
            return self._prune()

    def _prune(self, just_saved=None):
        return self.archive.prune(_MAX_MATCHES, protected=self.shop_history.protected_sources())

    def find_resumable(self, stage_id: str | None, seed: int | None,
                       limit: int = _MAX_MATCHES * 5, *, seat: int | None = None) -> dict | None:
        """恢复模拟器内存采集的检查点，兼容早期未标来源的归档。"""
        if not stage_id or type(seed) is not int:
            return None
        # A writer can finalize or prune a report between reading its header
        # and loading its shop segment. Select and load one committed version.
        with self._disk_lock:
            return self._guest_checkpoint(stage_id, seed, seat, limit)

    def _guest_checkpoint(self, stage_id, seed, seat, limit):
        try:
            files = sorted(self._report_files(),
                           key=lambda p: p.stat().st_mtime_ns, reverse=True)[:limit]
        except OSError:
            _read_warning('卫戍战报目录读取失败', 'garrison.archive.scan')
            return None
        legacy = None
        for path in files:
            report = self.read(path.stem, include_shop=False)
            if report is None:
                continue
            capture = report.get('capture') or {}
            if (capture.get('source') not in (None, 'timeline_memory') or capture.get('target') == 'pc'
                    or capture.get('memoryMatchKey') is not None):
                continue
            if capture.get('stageId') != stage_id:
                continue
            if capture.get('stageSeed') != seed:
                continue
            if seat is not None and capture.get('self') != seat:
                if capture.get('self') is None and legacy is None and not report['archive']['finished']:
                    legacy = path
                continue
            if report['archive']['finished']:
                if seat is not None:
                    return None
                continue
            return self._resume_view(path.stem)
        return self._resume_view(legacy.stem) if legacy is not None else None

    def pc_memory_history(self, match_key: str, number: int, server_match_key: str | None = None) -> dict | None:
        """Resume only the most recent unfinished checkpoint of this PC match."""
        if (not isinstance(match_key, str) or not _MEMORY_MATCH.fullmatch(match_key)
                or type(number) is not int or number < 1):
            return None
        with self._disk_lock:
            files = sorted(self._report_files(), key=lambda path: path.stat().st_mtime_ns, reverse=True)
            candidate = None
            conflicting = False
            for path in files[:_MAX_MATCHES * 5]:
                report = self._read(path.stem, False, False)
                if report is None:
                    continue
                capture = report.get('capture') or {}
                if (capture.get('source') not in {'timeline_memory', 'host_protocol'}
                        or (capture.get('target'), capture.get('memoryMatchKey')) != ('pc', match_key)):
                    continue
                saved_server_key = capture.get('serverMatchKey')
                if server_match_key and saved_server_key == server_match_key:
                    candidate = path.stem, report
                    break
                if server_match_key and saved_server_key and server_match_key != saved_server_key:
                    conflicting = True
                    continue
                if candidate is not None:
                    conflicting = True
                else:
                    candidate = path.stem, report
            if candidate is None:
                return None
            session, report = candidate
            capture = report['capture']
            if conflicting and (not server_match_key or capture.get('serverMatchKey') != server_match_key):
                return None
            last_round = capture.get('round')
            settlement = report.get('settlement')
            if (report['archive']['finished'] or type(last_round) is not int or not 1 <= last_round <= number
                    or isinstance(settlement, dict) and settlement.get('terminal') is True
                    and settlement.get('round', last_round) == last_round):
                return None
            return self._resume_view(session)

    def host_history(self, identity, names, number):
        """Recover only this verified PC match and seat, including old split archives."""
        mode, stage, seed, seat = identity
        if type(seed) is not int or type(number) is not int or not names or seat not in names or not all(names.values()):
            return None
        roster = {str(k): v for k, v in names.items()}
        if len(set(roster.values())) != len(roster):
            return None
        with self._disk_lock:
            matches = self._host_checkpoints(identity, roster, number)
        if not matches:
            return None
        base = matches[0]
        if len(matches) == 1:
            return base
        return self._join_host_checkpoints(matches, stage, seed, seat)

    def _host_checkpoints(self, identity, roster, number):
        files = sorted(self._report_files(), key=lambda path: path.stat().st_mtime_ns, reverse=True)
        candidates, included = [], set()
        for path in files[:_MAX_MATCHES * 5]:
            report = self.read(path.stem, include_shop=False)
            if not report:
                continue
            cap = report.get('capture') or {}
            if (cap.get('source') != 'host_protocol' or cap.get('target') != 'pc'
                    or (cap.get('modeId'), cap.get('stageId'), cap.get('stageSeed'), cap.get('self')) != identity
                    or roster != report['players']):
                continue
            candidates.append((path.stem, report['archive']['finished'], cap.get('round')))
            included.update(cap.get('continuedSessions', ()))
        # A late checkpoint or a restored file can give an absorbed segment a
        # newer filesystem timestamp than the report which already contains it.
        matches = []
        for session, finished, last_round in candidates:
            if session in included:
                continue
            if finished or type(last_round) is not int or not 1 <= last_round <= number:
                break
            full = self._resume_view(session)
            if full is not None:
                matches.append(full)
        return matches

    @staticmethod
    def _join_host_checkpoints(matches, stage, seed, seat):
        base = matches[0]
        rounds, records, absorbed, shelves = {}, {}, set(), {}
        from .garrison_shop_history import _merge_refresh, _resume_shop_row
        for part in reversed(matches):
            for key, row in part['rounds'].items():
                earlier = rounds.get(key, {})
                merged = {**earlier, **row}
                for field in ('leaks', 'leak_minimums', 'assists', 'assists_others', 'protocol_self_leaks', 'seat_connections', 'sourceStates'):
                    if isinstance(earlier.get(field), dict) and isinstance(row.get(field), dict):
                        merged[field] = {**earlier[field], **row[field]}
                rounds[key] = merged
            for row in part.get('records', ()):
                if isinstance(row, dict) and row.get('id') is not None:
                    records[(row.get('round'), row['id'])] = row
            absorbed.add(part['captureSessionId'])
            absorbed.update(part['capture'].get('continuedSessions', ()))
            for row in part.get('_shopResumeRows', ()):
                row = _resume_shop_row(row, stage, part['captureSessionId'], base['captureSessionId'])
                key = row['round'], row['seat'], row['goodsType']
                prior = shelves.get(key)
                if prior is None or row['seq'] > prior['seq']:
                    shelves[key] = row
                elif row['seq'] == prior['seq']:
                    shelves[key] = _merge_refresh(prior, row)
        absorbed.discard(base['captureSessionId'])
        eliminated = {key: number for part in reversed(matches) for key, number in (part.get('eliminated') or {}).items()}
        return {**base, 'rounds': rounds, 'records': list(records.values()), 'eliminated': eliminated,
                '_shopResumeRows': tuple(shelves.values()), '_shopSources': tuple(part['captureSessionId'] for part in matches),
                '_shopRowRevision': max(part.get('_shopRowRevision', 0) for part in matches),
                'capture': {**base['capture'], 'continuedSessions': sorted(absorbed)}}

    def recent(self):
        self._migrate_legacy()
        recent, absorbed = [], set()
        with self._disk_lock:
            for row in self.archive.catalog():
                report = self._read(row['session'], False, True)
                if report is not None:
                    absorbed.update((report.get('capture') or {}).get('continuedSessions', ()))
                    recent.append({'id': row['session'], 'mtime': row['saved_ns'] // 1_000_000,
                                   'finished': report['archive']['finished'], **_summary(report)})
        return [row for row in recent if row['id'] not in absorbed][:_RECENT_LIMIT]
