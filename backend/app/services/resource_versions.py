"""Immutable resource snapshots. Capture profiles remain owned by game_data."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import cached_property
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import struct
from tempfile import NamedTemporaryFile
import threading
from typing import BinaryIO
from uuid import uuid4
from weakref import WeakValueDictionary, WeakSet, finalize
import shutil
import time
from zipfile import BadZipFile
import zlib

from tools.game_data import merge_overrides, sha256_file

from ..errors import DataError, StorageError, storage_is_full
from ..version import VERSION, windows_version_tuple
from ..resource_control.budget import BudgetExceeded, StorageCapacityExceeded, DirectoryQuota, directory_bytes
from ..resource_control.weighted_cache import resource_cache, WeakDict, deep_size, json_peak
from ..storage.resource_index import ResourceIndex, workspace_roots
from ..storage.recovery import ResourceRecovery, redirected, safe_owned_path
from .resource_archives import bounded_archive


_LOG = logging.getLogger(__name__)
RESOURCE_FORMAT_ERRORS = (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError,
                          RecursionError, EOFError, BadZipFile, NotImplementedError, zlib.error, struct.error)


class ResourceVersionIncompatible(ValueError):
    """The package requires a different manifest or toolkit version."""


class InvalidSnapshotId(ValueError):
    """The requested ID cannot identify a snapshot."""


class ResourceVersionInUse(ValueError):
    """A valid removal conflicts with a protected version reference."""


class _StorageCapacity(StorageCapacityExceeded):
    pass


def _resource_problem(event, message, error, *, write=False):
    code = 'DATA.RESOURCE_INVALID'
    if storage_is_full(error):
        code = 'STORAGE.CAPACITY_EXCEEDED'
    elif isinstance(error, ResourceVersionIncompatible):
        code = 'DATA.RESOURCE_INCOMPATIBLE'
    elif isinstance(error, OSError):
        code = 'STORAGE.WRITE_FAILED' if write else 'STORAGE.READ_FAILED'
    elif isinstance(error, StorageError):
        code = error.code
    elif isinstance(error, BudgetExceeded):
        code = error.code
    _LOG.warning(message, extra={'code': code, 'evt': event, 'exception_type': type(error).__name__})
    return code


_HASH = re.compile(r'[0-9a-f]{64}')
_KEY = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,239}')
_PATH_PART = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.+-]{0,239}')
_MAX_MANIFEST = 8 * 1024 * 1024
_MAX_OBJECT = 512 * 1024 * 1024
_MAX_IMAGE = 12 * 1024 * 1024
_MAX_GAME_TABLE = 64 * 1024 * 1024
MAX_PACKAGE = 2 * 1024 * 1024 * 1024
_PACKS = {'map-visuals', 'levels', 'game-data', 'game-images', 'simulation'}
_ART_KINDS = {'deployment', 'effects', 'enemies', 'items', 'map', 'operators', 'roguelike'}
MANAGED_ARCHIVES = {'resources/simulator/deployment.zip', 'resources/simulator/tomimi.zip'}
_REQUIRED_IF_BUNDLED = MANAGED_ARCHIVES | {
    'resources/catalog.json', 'resources/metadata/map/visuals.json',
    'game_data/tables/roguelike_topic_table.bin', 'game_data/schemas/table_fields.json',
    'game_data/catalogs/enemy_database.json', 'game_data/catalogs/enemy_handbook.json',
    'game_data/catalogs/characters.json', 'game_data/catalogs/garrison_shop_images.json',
    'game_data/catalogs/garrison_operations.json',
}


def managed_path(name: str) -> bool:
    parts = name.split('/')
    if any(not _PATH_PART.fullmatch(part) or part.endswith('.') for part in parts):
        return False
    if parts[:1] == ['game_data']:
        return len(parts) == 3 and (
            (parts[1] == 'tables' and parts[2].endswith('.bin'))
            or (parts[1] in {'catalogs', 'overrides'} and parts[2].endswith('.json')
                and parts[2] not in {'android_arm64.json', 'pc_x64.json'})
            or parts[1:] == ['schemas', 'table_fields.json'])
    if parts[:1] != ['resources']:
        return False
    if parts[1:] in (['catalog.json'], ['sources.json'], ['metadata', 'map', 'visuals.json'],
                      ['simulator', 'deployment.zip'], ['simulator', 'tomimi.zip']):
        return True
    return len(parts) >= 4 and parts[1] == 'images' and parts[2] in _ART_KINDS and (
        PurePosixPath(name).suffix in {'.png', '.webp', '.jpg', '.jpeg', '.gif'})


def manifest_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
            + '\n').encode('utf-8')


def _object_id(value: object) -> bool:
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def _read_limited(path: Path, limit: int = _MAX_MANIFEST) -> bytes:
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('资源清单超过大小限制')
    return raw


def _atomic_write(path: Path, data: bytes, *, temporary_dir=None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=temporary_dir or path.parent, prefix='.resource-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


class ResourceSnapshot:
    def __init__(self, raw: bytes, store: ResourceVersions, *, bundled: bool = False,
                 staging: Path | None = None, track: bool = True):
        if len(raw) > _MAX_MANIFEST:
            raise ValueError('资源快照清单超过大小限制')
        value = json.loads(raw)
        if not isinstance(value, dict) or type(value.get('version')) is not int:
            raise ValueError('资源快照格式无效')
        if value['version'] != 1:
            raise ResourceVersionIncompatible('资源快照格式不兼容')
        game, revision, packs = value.get('game'), value.get('revision'), value.get('packs')
        if (not isinstance(game, dict) or any(not isinstance(game.get(key), str) or not _KEY.fullmatch(game[key])
                for key in ('region', 'clientVersion', 'resVersion'))
                or type(revision) is not int or revision < 1 or not isinstance(packs, dict) or not packs
                or not packs.keys() <= _PACKS):
            raise ValueError('资源快照缺少版本或包定义')
        minimum = value.get('minimumToolkit')
        if minimum is not None:
            if not isinstance(minimum, str) or not _KEY.fullmatch(minimum):
                raise ValueError('资源快照工具包版本无效')
            if windows_version_tuple(minimum) > windows_version_tuple(VERSION):
                raise ResourceVersionIncompatible('此资源快照需要更新版本的工具包')
        self.store, self.raw, self.manifest = store, raw, value
        self.id, self.bundled = sha256(raw).hexdigest(), bundled
        self._staging = staging
        self.files: dict[str, dict] = {}
        self.objects: dict[str, int] = {}
        self._verified: dict[Path, tuple] = {}
        self._validated = False
        folded = set()
        for name, pack in packs.items():
            if not isinstance(pack, dict) or not isinstance(pack.get('files'), dict):
                raise ValueError(f'资源包格式无效：{name}')
            for path, descriptor in pack['files'].items():
                limit = (_MAX_IMAGE if path.startswith('resources/images/') else
                         _MAX_GAME_TABLE if path.startswith('game_data/') else
                         _MAX_MANIFEST if path.endswith('.json') else _MAX_OBJECT)
                valid = (managed_path(path) and path.casefold() not in folded and isinstance(descriptor, dict)
                         and _object_id(descriptor.get('sha256')) and type(descriptor.get('bytes')) is int
                         and 0 < descriptor['bytes'] <= limit)
                if not valid:
                    raise ValueError('资源文件描述无效或重复')
                folded.add(path.casefold())
                self.files[path] = descriptor
                digest, size = descriptor['sha256'], descriptor['bytes']
                if self.objects.setdefault(digest, size) != size:
                    raise ValueError('同一资源哈希记录了不同大小')
        if sum(self.objects.values()) > MAX_PACKAGE:
            raise ValueError('资源快照超过大小限制')
        tracker = getattr(store, '_track_snapshot', None)
        if tracker is not None and track:
            tracker(self)

    def file(self, relative: str) -> Path | None:
        descriptor = self.files.get(relative)
        if descriptor is None:
            return None
        digest = descriptor['sha256']
        if self.bundled:
            path = self.store.builtin_file(relative)
        else:
            staged = self._staging / digest if self._staging is not None else None
            candidate = self.store.object_path(digest)
            if staged is not None and staged.is_file():
                candidate = staged
            if not candidate.is_file():
                shared = self.store.shared_builtin(relative, descriptor)
                if shared is not None:
                    return shared
            path = candidate
        if path is None or not path.is_file():
            raise ValueError(f'资源清单引用的文件缺失：{relative}')
        self._verify_file(path, descriptor)
        return path

    def _verify_file(self, path: Path, descriptor: dict) -> None:
        digest, size = descriptor['sha256'], descriptor['bytes']
        stat = path.stat()
        identity = (digest, size, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)
        if self._verified.get(path) != identity:
            if not _matches(path, size, digest):
                raise ValueError(f'资源文件校验失败：{path.name}')
            self._verified[path] = identity

    @cached_property
    def by_digest(self) -> dict[str, str]:
        return {entry['sha256']: path for path, entry in self.files.items()}

    @property
    def catalog(self) -> dict | None:
        path = self.file('resources/catalog.json')
        if path is None:
            return None
        return resource_cache.get(('snapshot-image-catalog', str(self.store.root), self.id),
            peak=json_peak(path.stat().st_size), load=lambda: self._image_catalog(path), weight=deep_size)

    def _image_catalog(self, path):
        raw = json.loads(_read_limited(path))
        if not isinstance(raw, dict) or raw.get('version') != 1 or not isinstance(raw.get('entries'), list):
            raise ValueError('资源快照的图片清单无效')
        entries = []
        for item in raw['entries']:
            if not isinstance(item, dict) or not isinstance(item.get('path'), str):
                raise ValueError('资源快照的图片条目无效')
            path = 'resources/' + item['path']
            if not managed_path(path):
                continue
            actual = self.files.get(path)
            if actual is None or any(actual[key] != item.get(key) for key in ('sha256', 'bytes')):
                raise ValueError('资源快照的图片清单与文件不匹配')
            entries.append(item)
        if (any(not isinstance(row.get('id'), str) for row in entries)
                or len({row['id'] for row in entries}) != len(entries)):
            raise ValueError('资源快照的图片标识无效或重复')
        return WeakDict({'version': 1, 'entries': entries})

    @property
    def map_visuals(self):
        from .map_visuals import load_visuals
        path = self.file('resources/metadata/map/visuals.json')
        if path is None:
            return None
        return resource_cache.get(('snapshot-map-visuals', str(self.store.root), self.id),
            peak=json_peak(path.stat().st_size), load=lambda: WeakDict(load_visuals(self)), weight=deep_size)

    def game_file(self, relative: str) -> Path | None:
        return self.file('game_data/' + relative)

    def game_catalog(self, name: str) -> dict | None:
        relative = f'catalogs/{name}.json'
        path = self.game_file(relative)
        if path is None:
            return None
        return _catalog(path, self.game_file(f'overrides/{name}.json'), self.id)

    def verify(self, *, lazy_builtin: bool = False) -> None:
        base = self.store.bundled if not self.bundled else None
        required = base.files.keys() & _REQUIRED_IF_BUNDLED if base else set()
        if not required <= self.files.keys():
            raise ValueError('资源快照缺少必需目录或资源包')
        for relative, entry in self.files.items():
            if lazy_builtin and relative not in _REQUIRED_IF_BUNDLED:
                continue
            file = self.file(relative)
            if file is None:
                raise ValueError(f'资源文件缺失或校验失败：{relative}')
            self._verify_file(file, entry)
        self.catalog  # Resolve the image index before enabling any part of the snapshot.
        self.map_visuals
        self._verify_game_data()
        for relative in MANAGED_ARCHIVES:
            path = self.file(relative)
            if path is not None:
                _verify_archive(path, relative.endswith('/tomimi.zip'))

    def _verify_game_data(self) -> None:
        for name, item_type in (('enemy_database', list), ('enemy_handbook', dict), ('characters', dict)):
            data = self.game_catalog(name)
            if data is not None and (not isinstance(data, dict)
                                     or any(not isinstance(item, item_type) for item in data.values())):
                raise ValueError(f'游戏资料目录格式无效：{name}')
        for name, field in (('garrison_shop_images', 'shopCatalog'), ('garrison_operations', 'modes')):
            data = self.game_catalog(name)
            if data is not None and (not isinstance(data, dict) or not isinstance(data.get(field), dict)):
                raise ValueError(f'卫戍资料目录格式无效：{name}')
        if self.game_file('tables/roguelike_topic_table.bin'):
            from tools.roguelike_catalog import roguelike_catalog
            try:
                if not roguelike_catalog(resolve=self.game_file)['topics']:
                    raise ValueError('集成战略主题目录为空')
            except (IndexError, struct.error, AttributeError, KeyError, TypeError) as error:
                raise ValueError('集成战略主题表或结构无效') from error


def _verify_archive(path: Path, simulation: bool) -> None:
    # Metadata is bounded before ZipFile; retain its allowance until every
    # directory-derived set/list and the validation records are gone.
    with resource_cache.work(128 * 1024 * 1024), bounded_archive(path) as archive, ExitStack() as scratch:
        if any(info.flag_bits & 1 for info in archive.infolist()):
            raise ValueError('离线资源包包含加密条目')
        entry = archive.getinfo('manifest.json' if simulation else 'stages.json')
        if entry.file_size > _MAX_MANIFEST:
            raise ValueError('离线包目录超过大小限制')
        parsed = scratch.enter_context(resource_cache.work(json_peak(entry.file_size)))
        data = json.loads(archive.read(entry))
        parsed.resize(deep_size(data))
        if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('stages'), list):
            raise ValueError('离线包目录无效')
        stages = data['stages']
        if any(not isinstance(row, dict) or not isinstance(row.get('id'), str) for row in stages):
            raise ValueError('离线关卡目录条目格式无效')
        members = set(archive.namelist())
        if simulation:
            if not isinstance(data.get('models'), dict) or not isinstance(data.get('remapped'), dict):
                raise ValueError('离线播放模型清单无效')
            files = [f"stages/{row['file']}" for row in stages]
            files.extend(f'tables/{name}.json' for name in
                         ('enemy_database', 'enemy_skills', 'traps', 'traps_skills', 'term_desc'))
            for model in data['models'].values():
                if not isinstance(model, dict) or not isinstance(model.get('path'), str):
                    raise ValueError('离线播放模型引用无效')
                name = model['path']
                if model['type'] == 'spine':
                    stem = 'assets/' + name
                    skeleton = next((stem + suffix for suffix in ('.skel', '.json', '') if stem + suffix in members), None)
                    if not skeleton:
                        raise ValueError('离线播放包缺少骨骼数据')
                    files.extend((stem + '.atlas', skeleton))
                else:
                    files.append('assets/' + data['remapped'].get(name, name))
            files.extend('assets/' + target for target in data['remapped'].values())
        else:
            from .deployment_pack import deployment_stages, validate_operators
            files = ['operators.json', *(f"levels/{name}.json" for name in deployment_stages(data))]
        if len(members) != len(archive.infolist()) or any(name not in members for name in files):
            raise ValueError('离线包目录引用缺失或文件名称重复')
        if any(archive.getinfo(name).is_dir() or archive.getinfo(name).file_size > 8 * 1024 * 1024 for name in files):
            raise ValueError('离线包包含不受支持的条目')
        if not simulation:
            with resource_cache.work(json_peak(archive.getinfo('operators.json').file_size)):
                validate_operators(archive.read('operators.json'))


def _matches(path: Path, size: int, digest: str) -> bool:
    return path.is_file() and path.stat().st_size == size and sha256_file(path) == digest


def _release_snapshot_lease(index, ident):
    try:
        index.release_lease(ident)
    except (OSError, ValueError, StorageError):
        _LOG.warning('资源读取凭证清理失败，保留保护记录', extra={
            'evt': 'resources.lease.cleanup', 'code': 'STORAGE.WRITE_FAILED'})


def _catalog(path: Path, override: Path | None, _snapshot_id: str) -> dict:
    def load():
        contents = json.loads(_read_limited(path, _MAX_GAME_TABLE))
        result = merge_overrides(contents, json.loads(_read_limited(override, _MAX_GAME_TABLE))) if override else contents
        if not isinstance(result, dict):
            raise ValueError('游戏资料目录格式无效')
        return WeakDict(result)
    return resource_cache.get(('snapshot-game-catalog', str(path), str(override), _snapshot_id),
        peak=json_peak(path.stat().st_size + (override.stat().st_size if override else 0)), load=load, weight=deep_size)


class ResourceVersions:
    def __init__(self, resources: Path, game_data: Path | None, root: Path, *,
                 quota_limit=8 * 1024**3, free_margin=1024**3):
        if redirected(root):
            raise ValueError('资源版本目录不能是链接')
        self.resources, self.game_data, self.root = resources.resolve(), game_data, root.resolve()
        if self.game_data is not None:
            self.game_data = self.game_data.resolve()
        self._lock = threading.RLock()
        self._loaded = WeakValueDictionary()
        self._readers = WeakSet()
        self._reader_leases = WeakValueDictionary()
        self._active_pins = set()
        self._guards = 0
        self._gc_running = False
        self._import_lock = threading.Lock()
        self._uploads = {}
        self._quota = DirectoryQuota(self.root, quota_limit, free_margin=free_margin)
        self._index = ResourceIndex(self.root / 'resource_index.sqlite3')
        self._recovery = ResourceRecovery(self.root, self._index)
        self.state_path = self.root / 'activation.json'
        self.problem = None
        self.problem_code = None
        self._bundled_failure = None
        self._status_problem_code = None
        try:
            self._recovery.recover()
            self._restore_quarantine()
        except (OSError, StorageError, *RESOURCE_FORMAT_ERRORS) as error:
            self.problem = '资源暂存恢复受阻，保留原文件并停止本次清理'
            self.problem_code = _resource_problem('resources.recovery', self.problem, error, write=True)
        self.bundled = self._load_bundled()
        self.current = self._activate()

    def _track_snapshot(self, snapshot):
        with self._lock:
            if self._gc_running:
                raise BudgetExceeded('资源正在维护，请稍后重试')
            if snapshot._staging is not None:
                return  # The import job/guard owns staged data until publication.
            self._readers.add(snapshot)
            ident = uuid4().hex
            try:
                self._index.lease(ident, self._recovery.owner['instance'], snapshot.id,
                    {'owner': self._recovery.owner, 'expires': time.time() + 30, 'kind': 'reader'})
            except (OSError, StorageError) as error:
                # The OS data-root owner and live weak registry still protect
                # current readers. An index write fault must not hide readable
                # game data; every sweep still requires a complete index read.
                self.problem = '资源索引暂不可写，现有资源仍可读取'
                self.problem_code = _resource_problem('resources.lease', self.problem, error, write=True)
            self._reader_leases[ident] = snapshot
            finalize(snapshot, _release_snapshot_lease, self._index, ident)

    @contextmanager
    def workspace_guard(self):
        # The token excludes sweeping but does not hold a mutex while callers
        # verify/copy resources and commit their independent SQLite transaction.
        with self._lock:
            if self._gc_running:
                raise BudgetExceeded('资源正在维护，请稍后保存工作区')
            self._guards += 1
        try:
            yield
        finally:
            with self._lock:
                self._guards -= 1

    @contextmanager
    def _pin(self, ident):
        token = uuid4().hex
        self._active_pins.add(token)
        try:
            self._index.lease(token, self._recovery.owner['instance'], ident,
                {'owner': self._recovery.owner, 'expires': time.time() + 30, 'kind': 'activation'})
            self._index.pin(token, ident)
            yield
        finally:
            _release_snapshot_lease(self._index, token)
            self._active_pins.discard(token)

    @contextmanager
    def upload(self, length):
        if type(length) is not int or not 0 < length <= MAX_PACKAGE:
            raise ValueError('资源包为空或超过大小限制')
        if not self._import_lock.acquire(blocking=False):
            raise BudgetExceeded('正在安装资源，请稍后重试')
        hold = None
        try:
            try:
                hold = self._reserve_capacity(length + 65536)
            except _StorageCapacity:
                self.maintain()
                hold = self._reserve_capacity(length + 65536)
            with self._recovery.job('upload', reserved=length + 65536) as (folder, job):
                target = folder / 'upload.zip'
                self._uploads[target] = hold, job
                try:
                    yield target
                finally:
                    self._uploads.pop(target, None)
        finally:
            if hold is not None:
                hold.__exit__(None, None, None)
            self._import_lock.release()

    def _reserve_capacity(self, size):
        try:
            return self._quota.reserve(size)
        except BudgetExceeded as error:
            raise _StorageCapacity(str(error)) from error

    def _restore_quarantine(self):
        # Recovery is conservative: restore interrupted quarantines first, then
        # a future mark/sweep recomputes all roots. No stale candidate is proof.
        for item in self._index.candidates():
            expected = ('snapshots/' + item['id'] + '.json' if item['kind'] == 'snapshot'
                        else 'objects/sha256/' + item['id'])
            if (not _object_id(item['id']) or item['relative'] != expected
                    or not re.fullmatch(r'trash/[0-9a-f]{32}', item['quarantine'])):
                raise ValueError('资源回收清单路径无效')
            source = safe_owned_path(self.root, item['quarantine'])
            target = safe_owned_path(self.root, item['relative'])
            if source.exists() and not source.is_file() or target.exists() and not target.is_file():
                raise ValueError('资源回收记录不是普通文件，保留原内容')
            if not (item['quarantine'].startswith('trash/') and item['kind'] in {'snapshot', 'object'}):
                raise ValueError('资源回收清单无效')
            if source.exists():
                if target.exists():
                    raise ValueError('资源回收恢复目标冲突，停止维护')
                target.parent.mkdir(parents=True, exist_ok=True)
                source.replace(target)
                self._index.abandon_candidate(item['kind'], item['id'])
            elif target.exists():
                self._index.abandon_candidate(item['kind'], item['id'])
            else:
                self._index.finish_candidate(item['kind'], item['id'])

    def _scan_manifests(self, *, removing=None, reconcile=True, index=None):
        index = index if index is not None else self._index
        known, installed, pending = index.snapshots(), set(), set()
        for path in (self.root / 'snapshots').glob('*.json'):
            if not _object_id(path.stem):
                continue
            if len(installed) >= 4096:
                raise BudgetExceeded('资源版本目录超过元数据预算，请先管理已安装版本')
            safe_owned_path(self.root, path.relative_to(self.root).as_posix())
            if not path.is_file():
                raise ValueError('资源快照清单不是普通文件')
            if path.stat().st_size > _MAX_MANIFEST:
                if path.stem == removing:
                    installed.add(path.stem)
                    pending.add(path.stem)
                    continue
                raise ValueError('资源快照清单超过大小限制')
            with resource_cache.work(json_peak(path.stat().st_size)):
                try:
                    snapshot = ResourceSnapshot(_read_limited(path), self, track=False)
                    if snapshot.id != path.stem:
                        raise ValueError('资源快照清单损坏，停止回收')
                except RESOURCE_FORMAT_ERRORS:
                    if path.stem != removing:
                        raise
                    # Explicit removal may discard an unreadable manifest, but
                    # all activation/workspace/reader roots are still checked.
                    installed.add(path.stem)
                    pending.add(path.stem)
                    continue
                if snapshot.id not in known:
                    # The origin of pre-index installations cannot be inferred.
                    if reconcile:
                        with self._reserve_capacity(self._index_allowance(snapshot)):
                            index.register(snapshot.id, snapshot.objects, origin='legacy', pin='legacy/' + snapshot.id)
                    else:
                        pending.add(snapshot.id)
                elif not index.matches(snapshot.id, snapshot.objects):
                    # Rebuild missing mirror edges from the authoritative,
                    # hash-verified manifest before considering any object dead.
                    if reconcile:
                        with self._reserve_capacity(self._index_allowance(snapshot)):
                            index.register(snapshot.id, snapshot.objects)
                    else:
                        pending.add(snapshot.id)
            installed.add(path.stem)
        return installed, pending

    def _roots(self, *, removing=None, cleanup=True, index=None):
        index = index if index is not None else self._index
        roots, reasons = set(), {}
        def add(ident, reason):
            if not _object_id(ident):
                raise ValueError('资源引用标识无效，停止回收')
            roots.add(ident)
            reasons.setdefault(ident, set()).add(reason)
        for role, ident in self._state().items():
            add(ident, role)
        for snapshot in (getattr(self, 'current', None), self.bundled):
            if snapshot is not None:
                add(snapshot.id, 'active' if snapshot is getattr(self, 'current', None) else 'bundled')
        for ident in workspace_roots(self.root.parent / 'storage/workspaces.sqlite3'):
            add(ident, 'workspace')
        for pin in index.pins():
            if pin['snapshot'] == removing and pin['kind'] in {'user', 'legacy'}:
                continue
            add(pin['snapshot'], pin['kind'])
        for lease in index.leases():
            payload = lease['payload']
            if (payload.get('owner', {}).get('instance') == self._recovery.owner['instance']
                    and (payload.get('kind') == 'reader' and lease['id'] not in self._reader_leases
                         or payload.get('kind') == 'activation' and lease['id'] not in self._active_pins)):
                if cleanup:
                    index.release_lease(lease['id'])
                continue
            add(lease['snapshot'], lease['payload'].get('kind', 'reader'))
        for job in index.jobs():
            if job['payload'].get('target'):
                add(job['payload']['target'], 'job')
        for reader in self._readers:
            add(reader.id, 'reader')
        for key in resource_cache.live_keys():
            if (isinstance(key, tuple) and len(key) > 1 and key[0] in {'deployment-pack', 'simulator-pack'}
                    and isinstance(key[1], Path) and key[1].parent == self.root / 'objects/sha256'):
                for ident in index.snapshots_for_object(key[1].name):
                    add(ident, 'archive_reader')
        return roots, {ident: sorted(items) for ident, items in reasons.items()}

    def _before_sweep(self):
        """Failure-injection seam; acquiring any new reference is barred here."""

    def _sweep(self, *, removing=None):
        # Drop only idle metadata references before deciding which external
        # snapshot readers remain alive. Live cache values retain their leases.
        def idle_resource(key):
            return isinstance(key, tuple) and (key[:2] == ('resource-snapshot', id(self))
                or len(key) > 1 and key[0] in {'deployment-pack', 'simulator-pack'}
                and isinstance(key[1], Path) and key[1].is_relative_to(self.root))
        resource_cache.clear(idle_resource)
        with self._lock:
            if self._guards or self._gc_running:
                raise BudgetExceeded('资源仍在保存或安装，请稍后维护')
            self._gc_running = True
        try:
            self._recovery.recover()
            self._restore_quarantine()
            self._quota.stats()  # Refuse redirected trees before touching any files.
            installed, unverified = self._scan_manifests(removing=removing)
            roots, reasons = self._roots(removing=removing)
            if removing is not None and removing in roots:
                raise ResourceVersionInUse('资源版本仍被引用：' + '、'.join(reasons[removing]))
            if removing is not None and removing not in installed:
                raise FileNotFoundError('该资源快照尚未安装')
            # A missing referenced manifest is not evidence that its objects
            # are garbage. Fail the entire pass before creating candidates.
            available = installed | ({self.bundled.id} if self.bundled else set())
            if not roots <= available:
                raise ValueError('引用的资源快照缺失，停止回收')
            candidates = self._index.plan(self.root, roots, kind='snapshot')
            self._before_sweep()
            if self._roots(removing=removing)[0] != roots:
                raise BudgetExceeded('资源引用发生变化，请重新维护')
            removed = freed = failed = 0
            deleted_snapshots = set()
            def collect(items):
                nonlocal removed, freed, failed
                for item in items:
                    source = safe_owned_path(self.root, item['relative'])
                    target = safe_owned_path(self.root, item['quarantine'])
                    try:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        if source.exists():
                            source.replace(target)
                        if target.exists():
                            size = target.stat().st_size
                            target.unlink()
                            freed += size
                        self._index.finish_candidate(item['kind'], item['id'])
                        if item['kind'] == 'snapshot':
                            deleted_snapshots.add(item['id'])
                        removed += 1
                    except OSError as error:
                        if target.exists() and not source.exists():
                            try:
                                target.replace(source)
                            except OSError:
                                pass  # Persistent candidate restores this on the next recovery.
                        failed += 1
                        _resource_problem('resources.gc.failed', '资源回收受阻，将保留计费并重试', error, write=True)
            collect(candidates)
            # Mark objects only AFTER every attempted manifest deletion has
            # settled. Busy or unprocessed manifests remain reference roots,
            # including one whose quarantine could not yet be restored.
            remaining = installed - deleted_snapshots
            object_candidates = ()
            if len(candidates) < 4096 and not unverified.intersection(remaining):
                object_candidates = self._index.plan(self.root, roots | remaining,
                    limit=4096 - len(candidates), kind='object')
                collect(object_candidates)
            return {'removed': removed, 'freed': freed, 'failed': failed,
                    'limited': len(candidates) + len(object_candidates) == 4096}
        finally:
            with self._lock:
                self._gc_running = False

    def maintain(self):
        return self._sweep()

    def remove(self, ident):
        if not _object_id(ident):
            raise InvalidSnapshotId('资源快照标识无效')
        return self._sweep(removing=ident)

    def storage_status(self):
        with self._lock:
            index = ResourceIndex(self._index.path, readonly=True)
            installed, pending = self._scan_manifests(reconcile=False, index=index)
            roots, reasons = self._roots(cleanup=False, index=index)
            for ident in pending:
                roots.add(ident)
                reasons.setdefault(ident, []).append('needs_reconciliation')
            categories = {}
            for name in ('objects', 'snapshots', '.jobs', 'trash'):
                categories[name] = directory_bytes(self.root / name)
            versions = [{'id': ident, 'references': reasons.get(ident, []), 'protected': ident in roots}
                        for ident in sorted(installed)]
            quota = self._quota.stats()
            categories['other'] = max(0, quota['used'] - sum(categories.values()))
            return {**quota, 'categories': categories, 'versions': versions,
                    # A stale graph cannot prove a byte count reclaimable.
                    # Inspection remains read-only; maintenance repairs it.
                    'reclaimable': 0 if pending else index.reclaimable(self.root, roots),
                    'reconciliationRequired': bool(pending),
                    'activeGuards': self._guards, 'cache': resource_cache.stats()}

    def _load_bundled(self) -> ResourceSnapshot | None:
        path = self.resources / 'snapshots/bundled.json'
        if not path.is_file():
            return None  # Older releases continue using their direct resource layout.
        try:
            if path.stat().st_size > _MAX_MANIFEST:
                raise ValueError('资源快照清单超过大小限制')
            snapshot = resource_cache.get(('resource-snapshot', id(self), 'bundled'),
                peak=json_peak(path.stat().st_size) + 4096,
                load=lambda: ResourceSnapshot(_read_limited(path), self, bundled=True), weight=self._snapshot_weight)
            snapshot.verify(lazy_builtin=True)
            return snapshot
        except BudgetExceeded:
            raise
        except (OSError, StorageError, *RESOURCE_FORMAT_ERRORS) as error:
            self.problem = '内置资源快照清单不可读'
            self.problem_code = _resource_problem('resources.bundled', self.problem, error)
            self._bundled_failure = self.problem_code, self.problem
            return None

    def builtin_file(self, relative: str) -> Path | None:
        folder, _, path = relative.partition('/')
        root = self.resources if folder == 'resources' else self.game_data
        if root is None:
            return None
        target = (root / path).resolve()
        return target if target.is_relative_to(root) and target.is_file() else None

    def shared_builtin(self, relative: str, descriptor: dict) -> Path | None:
        if self.bundled is None:
            return None
        path = relative if self.bundled.files.get(relative) == descriptor else self.bundled.by_digest.get(descriptor['sha256'])
        return self.bundled.file(path) if path and self.bundled.files[path] == descriptor else None

    def object_path(self, ident: str) -> Path:
        if not _object_id(ident):
            raise InvalidSnapshotId('资源对象标识无效')
        return safe_owned_path(self.root, 'objects/sha256/' + ident)

    def _state(self) -> dict:
        safe_owned_path(self.root, 'activation.json')
        if not self.state_path.exists():
            return {}
        value = json.loads(_read_limited(self.state_path, 8192))
        if not isinstance(value, dict) or any(key not in {'current', 'pending', 'previous'} or not _object_id(ident)
                                              for key, ident in value.items()):
            raise ValueError('资源激活状态无效')
        return value

    def _activate(self) -> ResourceSnapshot | None:
        try:
            state = self._state()
            for key in ('pending', 'current', 'previous'):
                if key not in state:
                    continue
                try:
                    candidate = self.get(state[key])
                except BudgetExceeded:
                    raise
                except (OSError, StorageError, *RESOURCE_FORMAT_ERRORS) as error:
                    self.problem = '资源快照校验失败，已尝试恢复可用版本'
                    self.problem_code = _resource_problem('resources.activation', self.problem, error)
                    continue
                if 'pending' in state or key != 'current':
                    previous = state.get('current') if key == 'pending' else state.get('previous')
                    if not self._record_current(candidate, previous) and key == 'pending':
                        continue
                return candidate
            if state and self.bundled:
                self._record_current(self.bundled, None)
        except BudgetExceeded:
            raise
        except (OSError, ValueError, RecursionError) as error:
            self.problem = '资源激活状态不可读，已恢复内置资源'
            self.problem_code = _resource_problem('resources.activation', self.problem, error)
        return self.bundled

    def _record_current(self, snapshot: ResourceSnapshot, previous: str | None) -> bool:
        state = {'current': snapshot.id}
        if previous and previous != snapshot.id:
            state['previous'] = previous
        try:
            with (self.workspace_guard(), self._pin(snapshot.id), self._quota.reserve(65536),
                  self._recovery.job('activation', target=snapshot.id) as (folder, _job)):
                _atomic_write(self.state_path, manifest_bytes(state), temporary_dir=folder)
            return True
        except (OSError, StorageError, BudgetExceeded) as error:
            self.problem = '无法保存资源激活状态，已尝试恢复可用版本'
            self.problem_code = _resource_problem('resources.activation', self.problem, error, write=True)
            return False

    def get(self, ident: str | None = None) -> ResourceSnapshot | None:
        if ident is None:
            if self.current is None and self._bundled_failure is not None:
                code, message = self._bundled_failure
                if code.startswith('STORAGE.'):
                    raise StorageError(code, message)
                raise DataError(code, message)
            return self.current
        if not _object_id(ident):
            raise InvalidSnapshotId('资源快照标识无效')
        if self.bundled and ident == self.bundled.id:
            return self.bundled
        with self._lock:
            if self._gc_running:
                raise BudgetExceeded('资源正在维护，请稍后重试')
            snapshot = self._loaded.get(ident)
            if snapshot is None:
                path = self.root / 'snapshots' / f'{ident}.json'
                if not path.is_file():
                    raise FileNotFoundError('该资源快照尚未安装')
                if path.is_symlink() or path.stat().st_size > _MAX_MANIFEST:
                    raise ValueError('资源快照路径或大小无效')
                snapshot = resource_cache.get(('resource-snapshot', id(self), ident),
                    peak=json_peak(path.stat().st_size) + 4096,
                    load=lambda: ResourceSnapshot(_read_limited(path), self),
                    weight=self._snapshot_weight)
                if snapshot.id != ident:
                    raise ValueError('快照清单哈希不匹配')
                self._loaded[ident] = snapshot
            if not snapshot._validated:
                snapshot.verify()
                snapshot._validated = True
            return snapshot

    @staticmethod
    def _snapshot_weight(value):
        return deep_size(value.manifest) + len(value.raw) + len(value.files) * 800 + 4096

    @staticmethod
    def _index_allowance(snapshot):
        # Two SQLite indexes, page splits and rollback journal may overlap.
        return 65536 + len(snapshot.objects) * 32768

    def stage(self, ident: str) -> None:
        with self.workspace_guard(), self._lock, self._pin(ident):
            target = self.get(ident)
            target.verify()
            self.retain(ident)
            state = {'current': self.current.id} if self.current else {}
            try:
                previous = self._state().get('previous')
            except (OSError, ValueError, RecursionError) as error:
                _resource_problem('resources.activation.staged', '资源激活状态不可读', error)
                previous = None
            if previous:
                state['previous'] = previous
            if state.get('current') != ident:
                if self.current:
                    self.retain(self.current.id)
                state['pending'] = ident
            with self._quota.reserve(65536), self._recovery.job('stage', target=ident) as (folder, _job):
                _atomic_write(self.state_path, manifest_bytes(state), temporary_dir=folder)
            _LOG.info('资源激活设置已保存', extra={'evt': 'resources.activation.staged', 'snapshot_id': ident})

    @staticmethod
    def _store_object(source: BinaryIO, target: Path, digest: str, size: int, *, temporary_dir=None) -> None:
        if _matches(target, size, digest):
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=temporary_dir or target.parent, prefix='.object-', delete=False) as dst:
            temporary = Path(dst.name)
            try:
                checksum, length = sha256(), 0
                for chunk in iter(lambda: source.read(1024 * 1024), b''):
                    length += len(chunk)
                    if length > size:
                        raise ValueError('资源包条目超出清单大小')
                    checksum.update(chunk)
                    dst.write(chunk)
                if length != size or checksum.hexdigest() != digest:
                    raise ValueError('资源包 SHA-256 校验失败')
                dst.flush()
                os.fsync(dst.fileno())
                dst.close()
                temporary.replace(target)
            finally:
                dst.close()
                temporary.unlink(missing_ok=True)

    def _retain(self, snapshot: ResourceSnapshot, *, temporary_dir=None) -> None:
        with ThreadPoolExecutor(max_workers=6, thread_name_prefix='snapshot-objects') as pool:
            # Each digest has one producer. The manifest is published only
            # after every independently verified object is ready.
            list(pool.map(lambda entry: self._retain_file(snapshot, *entry, temporary_dir=temporary_dir), snapshot.by_digest.items()))
        destination = safe_owned_path(self.root, 'snapshots/' + snapshot.id + '.json')
        _atomic_write(destination, snapshot.raw, temporary_dir=temporary_dir)

    def _retain_file(self, snapshot: ResourceSnapshot, digest: str, relative: str, *, temporary_dir=None) -> None:
        target = self.object_path(digest)
        source = snapshot.file(relative)
        if source is None:
            raise ValueError(f'快照无法保留缺失资源：{relative}')
        if source.parent == snapshot._staging:
            target.parent.mkdir(parents=True, exist_ok=True)
            source.replace(target)
        elif source != target:
            with source.open('rb') as stream:
                self._store_object(stream, target, digest, snapshot.objects[digest], temporary_dir=temporary_dir)

    def _retained(self, snapshot: ResourceSnapshot) -> bool:
        index = self.root / 'snapshots' / f'{snapshot.id}.json'
        try:
            if _read_limited(index) != snapshot.raw:
                return False
            for digest, relative in snapshot.by_digest.items():
                snapshot._verify_file(self.object_path(digest), snapshot.files[relative])
        except (FileNotFoundError, ValueError):
            return False
        return True

    def retain(self, ident: str) -> None:
        with self.workspace_guard(), self._lock:
            snapshot = self.get(ident)
            if snapshot is None:
                raise ValueError('需要指定资源快照')
            copy = not self._retained(snapshot)
            index = not self._index.matches(snapshot.id, snapshot.objects)
            if copy or index:
                missing = sum(size for digest, size in snapshot.objects.items()
                              if copy and not _matches(self.object_path(digest), size, digest))
                metadata = self._index_allowance(snapshot) if index else 65536
                with (self._quota.reserve(missing + len(snapshot.raw) + metadata),
                      self._recovery.job('retain', target=ident) as (folder, _job)):
                    if copy:
                        self._retain(snapshot, temporary_dir=folder)
                    self._index.register(snapshot.id, snapshot.objects)

    def install(self, archive: Path) -> ResourceSnapshot:
        if archive.stat().st_size > MAX_PACKAGE:
            raise ValueError('资源包超过大小限制')
        inherited = self._uploads.get(archive)
        if inherited is not None:
            hold, job = inherited
            hold.__exit__(None, None, None)  # Actual upload bytes now count on disk.
            job['reserved'], job['state'] = 0, 'uploaded'
            self._recovery.update(archive.parent, job)
        acquired = inherited is None and self._import_lock.acquire(blocking=False)
        if inherited is None and not acquired:
            raise BudgetExceeded('正在安装资源，请稍后重试')
        try:
            try:
                return self._install(archive)
            except _StorageCapacity:
                # The failed attempt has left its guard/job before maintenance.
                # Only proven system garbage is reclaimed; user versions stay pinned.
                self.maintain()
                return self._install(archive)
        finally:
            if acquired:
                self._import_lock.release()

    def _install(self, archive):
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.workspace_guard(), self._lock, bounded_archive(archive) as package,
              self._recovery.job('install') as (staging, job), ExitStack() as task_cache):
            snapshot_key = ('resource-snapshot', id(self), job['id'])
            # Admission work must not turn a completed install into a permanent
            # reader. External snapshots remain alive in the weak/live indexes;
            # only this task's idle strong reference ends with its scope.
            task_cache.callback(resource_cache.clear, lambda key: key == snapshot_key)
            names = package.namelist()
            if ('snapshot.json' not in names or len(names) != len(set(names))
                    or any(info.flag_bits & 1 for info in package.infolist())
                    or package.getinfo('snapshot.json').file_size > _MAX_MANIFEST):
                raise ValueError('资源包目录无效')
            snapshot = resource_cache.get(snapshot_key,
                peak=json_peak(package.getinfo('snapshot.json').file_size) + 4096,
                load=lambda: ResourceSnapshot(package.read('snapshot.json'), self, staging=staging),
                weight=self._snapshot_weight)
            if not (self.root / 'snapshots' / (snapshot.id + '.json')).is_file():
                count = sum(1 for path in (self.root / 'snapshots').glob('*.json') if _object_id(path.stem))
                if count >= 4096:
                    raise BudgetExceeded('已安装资源版本达到目录预算，请先显式移除未引用版本')
            job['target'] = snapshot.id
            self._recovery.update(staging, job)
            expected = {f'objects/sha256/{digest}': digest for digest in snapshot.objects}
            if any(name != 'snapshot.json' and name not in expected for name in names):
                raise ValueError('资源包包含清单之外的文件')
            missing = sum(size for digest, size in snapshot.objects.items()
                          if not _matches(self.object_path(digest), size, digest))
            metadata = self._index_allowance(snapshot) if not self._index.matches(snapshot.id, snapshot.objects) else 65536
            with self._reserve_capacity(missing + len(snapshot.raw) + metadata):
                job['reserved'] = missing + len(snapshot.raw) + metadata
                self._recovery.update(staging, job)
                for member in names:
                    if member in expected:
                        digest = expected[member]
                        size = snapshot.objects[digest]
                        if package.getinfo(member).file_size != size:
                            raise ValueError('资源包条目与清单大小不匹配')
                        if not _matches(self.object_path(digest), size, digest):
                            with package.open(member) as stream:
                                self._store_object(stream, staging / digest, digest, size)
                snapshot.verify()
                self._retain(snapshot, temporary_dir=staging)
                self._index.register(snapshot.id, snapshot.objects, origin='user', pin='user/' + snapshot.id)
            snapshot._staging = None
            snapshot._validated = True
            self._track_snapshot(snapshot)
            self._loaded[snapshot.id] = snapshot
            _LOG.info('离线资源包安装完成', extra={'evt': 'resources.installed', 'snapshot_id': snapshot.id})
            return snapshot

    def status(self) -> dict:
        with self._lock:
            problem, code = self.problem, self.problem_code
            try:
                state = self._state()
                self._status_problem_code = None
            except (OSError, ValueError, RecursionError) as error:
                state = {}
                problem = '当前资源激活状态不可读'
                code = 'STORAGE.READ_FAILED' if isinstance(error, OSError) else 'DATA.RESOURCE_INVALID'
                if self._status_problem_code != code:
                    self._status_problem_code = _resource_problem('resources.status', problem, error)
            snapshots = {item.stem for item in (self.root / 'snapshots').glob('*.json') if _object_id(item.stem)}
            if self.bundled:
                snapshots.add(self.bundled.id)
            active = self.current
            return {'active': active.id if active else None, 'bundled': self.bundled.id if self.bundled else None,
                    'pending': state.get('pending'), 'previous': state.get('previous'),
                    'installed': sorted(snapshots), 'manifest': active.manifest if active else None,
                    'problem': problem, 'problemCode': code}
