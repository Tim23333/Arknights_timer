"""Read individual boards from the bundled, read-only deployment resource."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import struct
from threading import BoundedSemaphore, RLock
from weakref import finalize
from zipfile import BadZipFile, ZipFile

from ..errors import DataError, StorageError
from ..resource_control.budget import BudgetExceeded
from ..resource_control.weighted_cache import MiB, deep_size, json_peak, resource_cache
from .resource_archives import ArchiveLimits, preflight
from .resource_paths import bundled_resources_root

DEPLOYMENT_PACK_PATH = Path("simulator/deployment.zip")
ROGUE_LEVEL = re.compile(r'obt/roguelike/ro[1-6]/(?:[a-z0-9_-]+/)*[a-z0-9_-]+')
_ARCHIVE_LIMITS = ArchiveLimits(entries=8192, directory_bytes=MiB, name_bytes=512,
                                expanded_bytes=512 * MiB, member_bytes=8 * MiB)
_ARCHIVE_PEAK = _ARCHIVE_LIMITS.entries * 1024 + 4 * _ARCHIVE_LIMITS.directory_bytes + MiB
_ZIP_FORMAT_ERRORS = (BadZipFile, ValueError, RuntimeError, EOFError, struct.error)


def level_key(value: str) -> str:
    return value.strip().lower().replace("\\", "/").removesuffix(".json")


def validate_operators(raw: bytes) -> None:
    data = json.loads(raw)
    if not isinstance(data, dict) or not all(isinstance(data.get(key), dict) for key in ('units', 'skills')):
        raise ValueError('干员预设目录缺少干员或技能')


def deployment_stages(data: dict) -> dict:
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('stages'), list):
        raise ValueError('部署关卡目录无效')
    result = {}
    for stage in data['stages']:
        if (not isinstance(stage, dict) or not isinstance(stage.get('path'), str)
                or stage['path'] in result or not isinstance(stage.get('id'), str)
                or not isinstance(stage.get('aliases'), list)
                or any(not isinstance(alias, str) for alias in stage['aliases'])):
            raise ValueError('部署关卡标识或别名无效')
        result[stage['path']] = stage
    return result


def _identity(stat: os.stat_result) -> tuple[int, ...]:
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


class _OwnedZip(ZipFile):
    """ZipFile given a caller-owned descriptor does not close it itself."""
    def __init__(self, path: Path, identity: tuple[int, ...] | None) -> None:
        self.fp = None
        self._stream = path.open('rb')
        try:
            if identity is not None:
                live = _identity(os.fstat(self._stream.fileno()))
                # Windows uses different ctime semantics for the two queries.
                fields = slice(0, 4) if os.name == 'nt' else slice(None)
                if live[fields] != identity[fields]:
                    raise OSError('资源文件在打开期间已变化')
            geometry = preflight(self._stream, _ARCHIVE_LIMITS)
            self.weight = 128 * 1024 + 576 * geometry['entries'] + 2 * geometry['directoryBytes']
            super().__init__(self._stream)
        except BaseException:
            self._stream.close()
            raise

    def close(self) -> None:
        try:
            super().close()
        finally:
            stream = getattr(self, '_stream', None)
            if stream is not None:
                stream.close()


class ArchivePack:
    _invalid_archive = '离线部署资源内容无效'
    _unreadable_archive = '离线部署资源不可读'
    _raise_missing = False

    def __init__(self, path: Path, identity: tuple[int, ...] | None = None, *, _reserved: bool = False) -> None:
        self.path = path
        self._parts: dict = {}
        self._part_lock = RLock()
        self._part_waiters = BoundedSemaphore(8)
        self._resources = ExitStack()
        try:
            with resource_cache.slot():
                if not _reserved:
                    reservation = self._resources.enter_context(resource_cache.reserve(_ARCHIVE_PEAK))
                self.archive = _OwnedZip(path, identity)
                self._resources.callback(self.archive.close)
                if not _reserved:
                    reservation.keep(self.archive.weight)
        except BudgetExceeded:
            self._resources.close()
            raise
        except _ZIP_FORMAT_ERRORS as error:
            self._resources.close()
            raise DataError('DATA.RESOURCE_INVALID', self._invalid_archive) from error
        except OSError as error:
            self._resources.close()
            raise StorageError('STORAGE.READ_FAILED', self._unreadable_archive) from error
        if not _reserved:
            finalize(self, self._resources.close)

    def _member(self, member: str):
        try:
            return self.archive.getinfo(member)
        except KeyError as error:
            if self._raise_missing:
                raise
            raise DataError('DATA.RESOURCE_INVALID', self._invalid_archive) from error

    def _extract(self, member):
        try:
            return self.archive.read(member)
        except _ZIP_FORMAT_ERRORS as error:
            raise DataError('DATA.RESOURCE_INVALID', self._invalid_archive) from error
        except OSError as error:
            raise StorageError('STORAGE.READ_FAILED', self._unreadable_archive) from error

    def read(self, member: str) -> bytes:
        entry = self._member(member)
        with resource_cache.reserve(128 * 1024 + 3 * entry.file_size):
            return self._extract(entry)

    def _decoded(self, member: str, load):
        entry = self._member(member)
        with resource_cache.work(json_peak(entry.file_size)):
            return load(self._extract(entry))

    def _part(self, name: str, peak, load):
        if name in self._parts:
            return self._parts[name]
        if not self._part_waiters.acquire(blocking=False):
            raise BudgetExceeded('等待离线资源的请求过多，请稍后重试')
        try:
            with resource_cache.slot(), self._part_lock:
                if name in self._parts:
                    return self._parts[name]
                with ExitStack() as scope:
                    peak = peak() if callable(peak) else peak
                    reservation = scope.enter_context(resource_cache.reserve(peak))
                    value = load()
                    kept = deep_size(value)
                    if kept > peak:
                        raise BudgetExceeded('离线资源实际大小超出装载预留')
                    reservation.keep(kept)
                    self._resources.enter_context(scope.pop_all())
                    self._parts[name] = value
                    return value
        finally:
            self._part_waiters.release()

    def _member_part(self, member: str, load):
        entry = self._member(member)
        return self._part(member, json_peak(entry.file_size), lambda: load(self._extract(entry)))

    def _member_size(self, member: str) -> int:
        return self._member(member).file_size


def open_archive_pack(tag: str, kind: type[ArchivePack], path: Path):
    try:
        path = path.resolve()
        identity = _identity(path.stat())
    except OSError as error:
        raise StorageError('STORAGE.READ_FAILED', kind._unreadable_archive) from error
    return resource_cache.get((tag, path, identity), peak=_ARCHIVE_PEAK,
                              load=lambda: kind(path, identity, _reserved=True),
                              weight=lambda value: value.archive.weight,
                              cleanup=lambda value: value._resources.close)


class DeploymentPack(ArchivePack):
    @property
    def _directory(self) -> tuple[bytes, dict]:
        return self._member_part('stages.json', self._parse_directory)

    @staticmethod
    def _parse_directory(raw: bytes) -> tuple[bytes, dict]:
        try:
            return raw, deployment_stages(json.loads(raw))
        except ValueError as error:
            raise DataError("DATA.RESOURCE_INVALID", "离线部署关卡目录无效") from error

    @property
    def listing(self) -> bytes:
        return self._directory[0]

    @property
    def operators(self) -> bytes:
        return self._member_part('operators.json', self._parse_operators)

    @staticmethod
    def _parse_operators(raw: bytes) -> bytes:
        try:
            validate_operators(raw)
        except ValueError as error:
            raise DataError("DATA.RESOURCE_INVALID", "离线部署干员目录无效") from error
        return raw

    @property
    def stages(self) -> dict:
        return self._directory[1]

    @property
    def aliases(self) -> dict:
        return self._part('aliases', json_peak(self._member_size('stages.json')), self._build_aliases)

    def _build_aliases(self) -> dict:
        names = {}
        identifiers = {}
        for path, item in self.stages.items():
            identifiers.setdefault(level_key(item["id"]), set()).add(path)
            for key in (path.rsplit("/", 1)[-1], *item["aliases"]):
                names.setdefault(level_key(key), set()).add(path)
        return {key: next(iter(paths)) for key, paths in {**names, **identifiers}.items() if len(paths) == 1}

    @property
    def roguelike_paths(self) -> dict:
        return self._part('roguelike_paths', json_peak(self._member_size('stages.json')), self._build_roguelike_paths)

    def _build_roguelike_paths(self) -> dict:
        index = {}
        for path, stage in self.stages.items():
            if not ROGUE_LEVEL.fullmatch(path):
                continue
            ids = tuple(dict.fromkeys((stage['id'], *stage['aliases'])))
            for stage_id in ids:
                index.setdefault((path.rsplit('/', 1)[-1], stage_id), {})[path] = ids
        return index

    def stage(self, key: str) -> dict | None:
        normalized = level_key(key)
        path = normalized if normalized in self.stages else self.aliases.get(normalized)
        if path is None:
            return None
        try:
            body = self._decoded(f'levels/{path}.json', json.loads)
            if not isinstance(body, dict):
                raise ValueError("部署关卡配置必须是对象")
            return {**body, "stage": self.stages[path]}
        except BudgetExceeded:
            raise
        except (TypeError, ValueError) as error:
            raise DataError("DATA.RESOURCE_INVALID", "离线关卡部署配置无效") from error


def _open(path: Path) -> DeploymentPack:
    return open_archive_pack('deployment-pack', DeploymentPack, path)


_open.cache_clear = lambda: resource_cache.clear(lambda key: key[0] == 'deployment-pack')


def deployment_pack(path: Path | None = None) -> DeploymentPack | None:
    path = path if path is not None else bundled_resources_root() / DEPLOYMENT_PACK_PATH
    return _open(path) if path.is_file() else None
