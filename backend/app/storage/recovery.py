"""Recover only explicitly owned resource jobs; unknown temporary files stay intact."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import time
import logging
import math
from uuid import uuid4

import psutil
from ..errors import StorageError

_JOB = re.compile(r'[0-9a-f]{32}')


def owner_identity():
    return {'pid': os.getpid(), 'started': psutil.Process().create_time(), 'instance': uuid4().hex}


def valid_owner(owner):
    return (isinstance(owner, dict) and type(owner.get('pid')) is int and owner['pid'] > 0
            and type(owner.get('started')) in (int, float) and math.isfinite(owner['started']) and owner['started'] > 0
            and isinstance(owner.get('instance'), str) and _JOB.fullmatch(owner['instance']) is not None)


def owner_dead(owner):
    try:
        if not valid_owner(owner):
            return False
        return psutil.Process(owner['pid']).create_time() != owner['started']
    except psutil.NoSuchProcess:
        return True
    except (psutil.AccessDenied, OSError):
        return False


def redirected(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return path.is_symlink() or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def safe_owned_path(root: Path, relative: str) -> Path:
    raw = Path(relative)
    if (not relative or raw.anchor or any(part in {'.', '..'} or part.endswith(('.', ' '))
            or ':' in part or '\0' in part for part in raw.parts)):
        raise ValueError('资源任务路径越界或包含链接')
    path = root / raw
    if not path.is_relative_to(root) or redirected(path) or redirected(root):
        raise ValueError('资源任务路径越界或包含链接')
    cursor = path
    while cursor != root:
        if redirected(cursor):
            raise ValueError('资源任务路径包含链接')
        cursor = cursor.parent
    return path


class ResourceRecovery:
    def __init__(self, root, index):
        self.root, self.index = root, index
        self.owner = owner_identity()
        self._active = set()

    @staticmethod
    def _marker(folder, manifest):
        temporary = folder / '.owner.tmp'
        with temporary.open('w', encoding='utf8') as stream:
            json.dump(manifest, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(folder / 'owner.json')

    def update(self, folder, manifest):
        self._marker(folder, manifest)
        self.index.job(manifest['id'], self.owner['instance'], manifest)

    @contextmanager
    def job(self, kind, *, target=None, reserved=0):
        ident = uuid4().hex
        relative = '.jobs/' + ident
        folder = safe_owned_path(self.root, relative)
        folder.mkdir(parents=True)
        manifest = {'schema': 1, 'id': ident, 'owner': self.owner, 'kind': kind,
                    'target': target, 'reserved': reserved, 'created': time.time(), 'relative': relative}
        self._active.add(ident)
        try:
            # Creation of the first marker can itself be interrupted. This
            # process still owns the new folder and must run the same cleanup.
            self._marker(folder, manifest)
            self.index.job(ident, self.owner['instance'], manifest)
            yield folder, manifest
        finally:
            # Never retire the receipt before physical deletion succeeds.
            manifest['state'] = 'finished'
            manifest['reserved'] = 0
            try:
                self._marker(folder, manifest)
                self.index.job(ident, self.owner['instance'], manifest)
            except (OSError, ValueError, StorageError):
                logging.getLogger(__name__).warning('资源任务完成状态记录失败', exc_info=True,
                    extra={'evt': 'resources.job.cleanup', 'code': 'STORAGE.WRITE_FAILED'})
            try:
                shutil.rmtree(folder)
                self.index.finish_job(ident)
            except (OSError, ValueError, StorageError):
                logging.getLogger(__name__).warning('资源任务清理受阻，保留拥有者记录', exc_info=True,
                    extra={'evt': 'resources.job.cleanup', 'code': 'STORAGE.WRITE_FAILED'})
            finally:
                self._active.discard(ident)

    def recover(self):
        recovered, deferred = 0, 0
        for path in (self.root / '.jobs').glob('*'):
            if not _JOB.fullmatch(path.name) or redirected(path):
                continue
            if path.name in self._active:
                deferred += 1
                continue
            marker = safe_owned_path(self.root, '.jobs/' + path.name + '/owner.json')
            if not marker.is_file():
                marker = safe_owned_path(self.root, '.jobs/' + path.name + '/.owner.tmp')
            if not marker.is_file() or marker.stat().st_size > 8192:
                continue
            manifest = json.loads(marker.read_bytes())
            if (not isinstance(manifest, dict) or manifest.get('schema') != 1 or manifest.get('id') != path.name
                    or manifest.get('relative') != '.jobs/' + path.name):
                continue
            if not valid_owner(manifest.get('owner')):
                raise ValueError('资源任务拥有者记录不可读，停止回收')
            if manifest.get('state') != 'finished' and not owner_dead(manifest.get('owner')):
                deferred += 1
                continue
            safe_owned_path(self.root, manifest['relative'])
            # Refuse any redirected child; rmtree never receives an unchecked tree.
            if any(redirected(child) for child in path.rglob('*')):
                raise ValueError('待恢复资源任务含有链接')
            shutil.rmtree(path)
            self.index.finish_job(path.name)
            recovered += 1
        for job in self.index.jobs():
            payload = job['payload']
            if not _JOB.fullmatch(job['id']) or payload.get('relative') != '.jobs/' + job['id']:
                raise ValueError('资源任务索引路径无效')
            folder = safe_owned_path(self.root, payload['relative'])
            if not folder.exists() and (payload.get('state') == 'finished'
                    or payload.get('owner', {}).get('instance') == self.owner['instance'] and job['id'] not in self._active
                    or owner_dead(payload.get('owner'))):
                self.index.finish_job(job['id'])
        for lease in self.index.leases():
            if lease['payload'].get('expires', float('inf')) < time.time() and owner_dead(lease['payload'].get('owner')):
                self.index.release_lease(lease['id'])
        return {'recoveredJobs': recovered, 'liveJobs': deferred}
