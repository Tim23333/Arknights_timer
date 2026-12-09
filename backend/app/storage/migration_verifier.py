"""Validate a closed migration image without creating or migrating stores."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from tools.game_data import bundle_root, sha256_file

from ..services.resource_paths import bundled_resources_root
from ..services.resource_versions import ResourceSnapshot
from ..storage_paths import store_path
from .registry_generated import STORES

_DIGEST = re.compile(r'[0-9a-f]{64}')
_MANIFEST_LIMIT = 32 * 1024 * 1024
_MEDIA_NAME = re.compile(r'[a-f0-9]{64}\.(?:png|jpg|gif|webp|bmp|wav|mp3|bin)')


def _safe_file(root: Path, file: Path) -> Path:
    if not file.is_relative_to(root) or file.is_symlink() or not file.is_file() or file.resolve() != file:
        raise ValueError(f'迁移副本中包含无效文件：{file.name}')
    return file


def _read(root: Path, file: Path, limit: int) -> bytes:
    path = _safe_file(root, file)
    with path.open('rb') as stream:
        encoded = stream.read(limit + 1)
    if len(encoded) > limit:
        raise ValueError(f'迁移副本中的清单过大：{file.name}')
    return encoded


def _manifest_id(value: object) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError('迁移副本含无效资源版本标识')
    return value


class _MigrationResources:
    """The read-only portion of ResourceVersions used by ResourceSnapshot."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.art = bundled_resources_root().resolve()
        self.game = bundle_root()
        if self.game is not None:
            self.game = self.game.resolve()
        bundled = self.art / 'snapshots' / 'bundled.json'
        self.bundled = (
            ResourceSnapshot(_read(self.art, bundled, _MANIFEST_LIMIT), self, bundled=True)
            if bundled.exists() else None
        )
        self.bundled_checked = False

    def builtin_file(self, relative: str) -> Path | None:
        package, _, name = relative.partition('/')
        root = self.art if package == 'resources' else self.game if package == 'game_data' else None
        if root is None:
            return None
        target = root / name
        return _safe_file(root, target) if target.exists() else None

    def object_path(self, ident: str) -> Path:
        file = self.root / 'objects' / 'sha256' / _manifest_id(ident)
        return _safe_file(self.root, file) if file.exists() or file.is_symlink() else file

    def shared_builtin(self, relative: str, descriptor: dict) -> Path | None:
        base = self.bundled
        if not base:
            return None
        name = relative if base.files.get(relative) == descriptor else base.by_digest.get(descriptor['sha256'])
        return base.file(name) if name and base.files[name] == descriptor else None

    def has(self, ident: str) -> bool:
        if self.bundled and self.bundled.id == ident:
            if not self.bundled_checked:
                self.bundled.verify(lazy_builtin=True)
                self.bundled_checked = True
            return True
        return (self.root / 'snapshots' / f'{ident}.json').is_file()

    def verify_all(self) -> int:
        status = self.root / 'activation.json'
        if status.exists() or status.is_symlink():
            state = json.loads(_read(self.root, status, 8192))
            if not isinstance(state, dict) or set(state) - {'current', 'previous', 'pending'}:
                raise ValueError('迁移副本含无效资源激活配置')
            if any(not self.has(_manifest_id(item)) for item in state.values()):
                raise ValueError('迁移副本缺少已启用或待启用资源版本')
        count = 0
        for path in (self.root / 'snapshots').glob('*.json'):
            ident = _manifest_id(path.stem)
            snapshot = ResourceSnapshot(_read(self.root, path, _MANIFEST_LIMIT), self)
            if snapshot.id != ident:
                raise ValueError('迁移副本的资源清单哈希不匹配')
            snapshot.verify()
            count += 1
        return count


def _database(root: Path, file: Path) -> sqlite3.Connection:
    file = _safe_file(root, file)
    for suffix in ('-wal', '-journal'):
        sidecar = file.with_name(file.name + suffix)
        if sidecar.exists() and _safe_file(root, sidecar).stat().st_size:
            raise ValueError(f'数据库尚有待恢复的记录，请先启动原目录完成恢复：{file.name}')
    return sqlite3.connect(file.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=5)


def _tables(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _check_schema(db: sqlite3.Connection, tables: set[str], store: str, required: set[str]) -> None:
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if (version == 0 and tables) or (version != 0 and (version > STORES[store]['schemaVersion']
                                                     or not required <= tables)):
        raise ValueError('迁移副本的数据库结构与支持的存储版本不兼容')


def _check_media(root: Path, db: sqlite3.Connection, tables: set[str]) -> None:
    if {'objects', 'refs'} <= tables:
        for digest, relative, size in db.execute(
                'SELECT hash,path,size FROM objects WHERE EXISTS (SELECT 1 FROM refs WHERE refs.hash=objects.hash)'):
            folder, _, filename = relative.partition('/')
            if folder not in {'files', 'thumbnails'} or not _MEDIA_NAME.fullmatch(filename) or filename.split('.')[0] != digest:
                raise ValueError('迁移副本的媒体对象引用无效')
            file = _safe_file(root, root / folder / filename)
            if file.stat().st_size != size or sha256_file(file) != digest:
                raise ValueError('迁移副本的媒体对象校验失败')


def _check_database(root: Path, file: Path, resources: _MigrationResources) -> None:
    with closing(_database(root, file)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        if db.execute('PRAGMA quick_check(1)').fetchone() != ('ok',):
            raise ValueError(f'迁移副本的数据库校验失败：{file.name}')
        if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise ValueError(f'迁移副本的数据库引用不完整：{file.name}')
        tables = _tables(db)
        if file == store_path('storage', root=root) / 'workspaces.sqlite3':
            _check_schema(db, tables, 'storage', {'workspace_state', 'deployment_plans', 'deployment_squads',
                                                 'deployment_heads', 'roguelike_conditions', 'timeline_workspace'})
            for table in ('deployment_plans', 'deployment_squads'):
                if table in tables:
                    for (ident,) in db.execute(f"SELECT DISTINCT snapshot FROM {table} WHERE snapshot <> ''"):
                        if not resources.has(_manifest_id(ident)):
                            raise ValueError('迁移副本缺少布置方案引用的资源版本')
        if file == store_path('art', root=root) / 'library.sqlite3':
            _check_media(file.parent, db, tables)
        if file == store_path('garrison', root=root) / 'archive.sqlite3':
            _check_schema(db, tables, 'garrison', {'reports', 'shop_rows', 'legacy_imports'})
            if db.execute('PRAGMA user_version').fetchone()[0] >= 3:
                fields = {row[1] for row in db.execute('PRAGMA table_info(reports)')}
                if 'settlement_evidence' not in tables or not {'evidence_watermark', 'evidence_bytes'} <= fields:
                    raise ValueError('迁移副本缺少卫戍结算证据结构')


def verify_migration_root(root: Path) -> dict[str, int]:
    """Check SQLite and immutable references in a fully copied data root."""
    root = root.resolve(strict=True)
    resources = _MigrationResources(store_path('resource_versions', root=root))
    snapshots = resources.verify_all()
    databases = 0
    for ident in ('art', 'backgrounds', 'garrison', 'pet', 'plugins', 'resource_versions', 'storage'):
        if not STORES[ident]['migrate']:
            raise ValueError('迁移校验目录与正式合同不一致')
        for file in store_path(ident, root=root).rglob('*.sqlite3'):
            _check_database(root, file, resources)
            databases += 1
    return {'databases': databases, 'snapshots': snapshots}
