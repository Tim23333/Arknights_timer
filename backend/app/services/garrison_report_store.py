"""Store completed or interrupted garrison reports in Timeline's data directory."""
import json
import logging
import os
import re
import zlib
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock

from ..storage_paths import data_root
from ..errors import StorageError
from zipfile import BadZipFile
from .garrison_shop_history import ShopHistory, valid_shop_rows
from . import garrison_shop_archive as segments


_LOG = logging.getLogger(__name__)
_SESSION = re.compile(r'[0-9a-f]{32}')
_MAX_BYTES = 8 * 1024 * 1024
_RECENT_LIMIT = 16
# 只保留最近 20 局；同一局因重启产生的多份快照按"一局"计，超出按 FIFO 删最旧。
_MAX_MATCHES = 20
_SEGMENT_ERRORS = (OSError, BadZipFile, KeyError, TypeError, ValueError, RuntimeError, EOFError, zlib.error)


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


class GarrisonReportStore:
    def __init__(self, root: Path | None = None):
        self.root = root if root is not None else data_root() / 'garrison' / 'reports'
        self.shop_history = ShopHistory()
        self._last_segments = None
        self._disk_lock = RLock()
        self._write_lock = RLock()

    def with_shop_history(self, report: dict) -> dict:
        rows = self.shop_history.snapshot(report['captureSessionId'])
        return report if rows is None else {**report, 'shopHistory': {'schema': 1, 'rows': rows}}

    def shop_page(self, session: str, offset: int, limit: int, round_number: int | None, token: str | None = None) -> dict | None:
        self._path(session)
        rows = None if token else self.shop_history.snapshot(session)
        if rows is None:
            with self._disk_lock:
                report = self.read(session, include_shop=False, strict=True)
                if report is None:
                    return None
                ref = report.get('shopHistoryRef')
                if token and (not isinstance(ref, dict) or ref.get('token') != token):
                    raise ArchiveVersionChanged('归档版本已变化，请重新打开战报')
                if ref:
                    try:
                        loaded = segments.page(self.root, session, ref, offset, limit, round_number)
                        if valid_shop_rows(loaded) is None:
                            raise ValueError('商店分段内容无效')
                        return loaded
                    except _SEGMENT_ERRORS as error:
                        raise ShopHistoryUnavailable('商店分段不可读') from error
                if report.get('shopHistoryStatus') == 'unavailable':
                    raise ShopHistoryUnavailable('商店明细不可读，战报主体仍可查看')
                rows = valid_shop_rows(report.get('shopHistory')) or ()
        if round_number is not None:
            rows = [row for row in rows if row['round'] == round_number]
        return {'schema': 1, 'total': len(rows), 'rows': rows[offset:offset + limit]}

    def _path(self, session: str) -> Path:
        if not isinstance(session, str) or not _SESSION.fullmatch(session):
            raise ValueError('无效的战报标识')
        path = self.root / f'{session}.json'
        if path.is_symlink() or not path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError('无效的战报路径')
        return path

    def save(self, report: dict, *, finished: bool, revision: int | None = None) -> None:
        # Staging may run alongside readers. Writers must compare revisions and
        # publish in the same serialized transaction, including segment cleanup.
        with self._write_lock:
            self._save(report, finished, revision)

    def _save(self, report, finished, revision):
        session = report.get('captureSessionId')
        temporary = staged = None
        try:
            path = self._path(session)
            previous = self.read(session, include_shop=False, strict=True)
            if previous and previous['archive']['finished'] and not finished:
                return
            previous_revision = previous['archive'].get('revision') if previous else None
            if revision is not None and type(previous_revision) is int and previous_revision >= revision:
                return
            archive = {'schema': 1, 'finished': finished,
                       'savedAt': datetime.now(timezone.utc).isoformat(timespec='seconds')}
            if revision is not None:
                archive['revision'] = revision
            self.root.mkdir(parents=True, exist_ok=True)
            document = {**report, 'archive': archive}
            rows = valid_shop_rows(document.get('shopHistory'))
            if 'shopHistory' in document and rows is None:
                document.pop('shopHistory')
                document['shopHistoryStatus'] = 'unavailable'
            rows = rows or ()
            payload = self._encode(document) if len(rows) <= segments.CHUNK_ROWS else None
            if rows and (payload is None or len(payload) > _MAX_BYTES):
                document.pop('shopHistory')
                if len(self._encode(document)) > _MAX_BYTES:
                    raise ValueError('战报超过大小上限')
                cached = self._last_segments
                if (cached and cached[0] == session and cached[1] is rows
                        and isinstance(rows, tuple) and rows is self.shop_history.snapshot(session)
                        and (self.root / f"{session}.{cached[2]['token']}.shop").is_file()):
                    ref = cached[2]
                else:
                    ref = segments.stage(self.root, session, rows)
                    staged = self.root / f"{session}.{ref['token']}.shop"
                document['shopHistoryRef'] = ref
                payload = self._encode(document)
            if len(payload) > _MAX_BYTES:
                raise ValueError('战报超过大小上限')
            with NamedTemporaryFile(dir=self.root, prefix='.report-', suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(payload)
            with self._disk_lock:
                os.replace(temporary, path)
                temporary = staged = None
                ref = document.get('shopHistoryRef')
                self._last_segments = (session, rows, ref) if ref else None
                self._prune_segments(session, document.get('shopHistoryRef'))
        except (OSError, ValueError, TypeError, RecursionError) as error:
            raise StorageError('STORAGE.WRITE_FAILED', '卫戍战报归档失败') from error
        finally:
            for unpublished in (temporary, staged):
                if unpublished is None:
                    continue
                try:
                    unpublished.unlink(missing_ok=True)
                except OSError:
                    _cleanup_warning()
        self._prune(just_saved=session)

    @staticmethod
    def _encode(document):
        return json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')

    def _prune_segments(self, session, keep=None):
        for segment in self.root.glob(f'{session}.*.shop'):
            token = segment.name.split('.')[1]
            if not _SESSION.fullmatch(token) or token == (keep or {}).get('token'):
                continue
            try:
                segment.unlink(missing_ok=True)
            except OSError:
                # Another reader can still own the previous revision on Windows.
                _cleanup_warning()
                continue

    @staticmethod
    def _match_key(report: dict, session: str) -> tuple:
        """Use the host's verified report ID or the memory collector's match identity."""
        capture = report.get('capture') or {}
        # Host sessions retain their ID across a verified reconnect. Distinct IDs may
        # contain disjoint rounds or different rosters even at the same stage and seed.
        if capture.get('source') == 'host_protocol':
            return ('session', session)
        stage, seed = capture.get('stageId'), capture.get('stageSeed')
        if stage and seed is not None:
            return ('match', stage, seed)
        return ('session', session)

    def _report_files(self) -> list[Path]:
        try:
            return [p for p in self.root.iterdir() if p.suffix == '.json'
                    and _SESSION.fullmatch(p.stem) and not p.is_symlink()]
        except FileNotFoundError:
            return []

    def prune(self) -> int:
        """同一局只留最新快照；总局数超过 ``_MAX_MATCHES`` 时按 FIFO 删最旧。

        返回删除的文件数。任何异常都不影响刚刚完成的保存。
        """
        with self._write_lock:
            return self._prune()

    def _prune(self, just_saved=None):
        try:
            files = self._report_files()
        except OSError:
            _read_warning('卫戍战报目录读取失败', 'garrison.archive.scan')
            return 0
        newest = {}
        match_times = {}
        examined = []
        for path in files:
            try:
                modified = path.stat().st_mtime_ns
            except FileNotFoundError:
                continue
            except OSError:
                _read_warning('卫戍战报文件状态读取失败', 'garrison.archive.stat')
                continue
            report = self.read(path.stem, include_shop=False)
            if report is None:
                continue
            examined.append(path)
            match = self._match_key(report, path.stem)
            seat = (report.get('capture') or {}).get('self')
            perspective = (match, seat if type(seat) is int and 1 <= seat <= 4 else None)
            rank = (modified, path.stem == just_saved, path.stem)
            if perspective not in newest or rank > newest[perspective]:
                newest[perspective] = rank
            if match not in match_times or rank > match_times[match]:
                match_times[match] = rank
        removed = 0
        keep_matches = set(sorted(match_times, key=match_times.get, reverse=True)[:_MAX_MATCHES])
        keep = {rank[2] for (match, _seat), rank in newest.items() if match in keep_matches}
        for path in examined:
            if path.stem in keep:
                continue
            try:
                with self._disk_lock:
                    path.unlink()
                    self._prune_segments(path.stem)
                removed += 1
            except OSError:
                _cleanup_warning()
                continue
        return removed

    def read(self, session: str, *, include_shop: bool = True, strict: bool = False) -> dict | None:
        with self._disk_lock:
            return self._read(session, include_shop, strict)

    def _read(self, session, include_shop, strict):
        if not isinstance(session, str) or not _SESSION.fullmatch(session):
            if strict:
                raise ValueError('无效的战报标识')
            return None
        try:
            with self._path(session).open('rb') as stream:
                raw = stream.read(_MAX_BYTES + 1025)
            if len(raw) > _MAX_BYTES + 1024:
                raise ValueError('战报超过大小上限')
            report = json.loads(raw, parse_constant=_invalid_number)
            if (isinstance(report, dict) and report.get('captureSessionId') == session
                    and isinstance(report.get('archive'), dict) and report['archive'].get('schema') == 1
                    and type(report['archive'].get('finished')) is bool and isinstance(report.get('rounds'), dict)
                    and isinstance(report.get('players'), dict)
                    and (report.get('capture') is None or isinstance(report.get('capture'), dict))
                    and isinstance((report.get('capture') or {}).get('stageId'), (str, type(None)))
                    and type((report.get('capture') or {}).get('stageSeed')) in (int, type(None))):
                if 'shopHistory' in report and valid_shop_rows(report['shopHistory']) is None:
                    report.pop('shopHistory')
                    report['shopHistoryStatus'] = 'unavailable'
                ref = report.get('shopHistoryRef')
                if include_shop and ref:
                    try:
                        loaded = segments.page(self.root, session, ref, 0, 2**63, None)
                        rows = valid_shop_rows(loaded)
                        if rows is None:
                            raise ValueError('商店分段内容无效')
                        report['shopHistory'] = {'schema': 1, 'rows': rows}
                    except _SEGMENT_ERRORS:
                        report['shopHistoryStatus'] = 'unavailable'
                        _read_warning('商店分段读取失败，保留对局结算', 'garrison.archive.shop')
                return report
            raise ValueError('战报格式无效')
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError) as error:
            if strict:
                raise StorageError('STORAGE.READ_FAILED', '卫戍战报读取失败') from error
            _read_warning('卫戍战报读取失败', 'garrison.archive.read')
            return None

    def find_resumable(self, stage_id: str | None, seed: int | None,
                       limit: int = _MAX_MATCHES * 5, *, seat: int | None = None) -> dict | None:
        """找同一局（关卡 + 随机种子）最近的一份归档，用于重启后续接战报。"""
        if not stage_id or type(seed) is not int:
            return None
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
            return self.read(path.stem)
        return self.read(legacy.stem) if legacy is not None else None

    def recent(self) -> list[dict]:
        try:
            files = []
            for path in self._report_files():
                try:
                    modified = path.stat().st_mtime_ns
                except FileNotFoundError:
                    continue
                except OSError:
                    _read_warning('卫戍战报文件状态读取失败', 'garrison.archive.stat')
                    continue
                files.append((modified, path.stem))
            recent = []
            for modified, session in sorted(files, reverse=True)[:_RECENT_LIMIT]:
                report = self.read(session, include_shop=False)
                if report is not None:
                    recent.append({'id': session, 'mtime': modified // 1_000_000,
                                   'finished': report['archive']['finished'], **_summary(report)})
            return recent
        except OSError as error:
            raise StorageError('STORAGE.READ_FAILED', '卫戍战报目录读取失败') from error
