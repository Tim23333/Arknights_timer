"""Reference/task metadata. activation.json remains the only activation authority."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import sqlite3
from threading import RLock
import time

from ..errors import StorageError, storage_is_full
from .recovery import safe_owned_path

HASH = re.compile(r'[0-9a-f]{64}')
_SCHEMA = (
    'CREATE TABLE snapshots(id TEXT PRIMARY KEY,origin TEXT NOT NULL,created_ns INTEGER NOT NULL)',
    'CREATE TABLE objects(id TEXT PRIMARY KEY,bytes INTEGER NOT NULL)',
    '''CREATE TABLE snapshot_objects(snapshot TEXT REFERENCES snapshots(id) ON DELETE CASCADE,
       object TEXT NOT NULL,PRIMARY KEY(snapshot,object))''',
    'CREATE TABLE pins(owner TEXT NOT NULL,snapshot TEXT NOT NULL,kind TEXT NOT NULL,PRIMARY KEY(owner,snapshot))',
    '''CREATE TABLE jobs(id TEXT PRIMARY KEY,owner TEXT NOT NULL,payload TEXT NOT NULL)''',
    '''CREATE TABLE leases(id TEXT PRIMARY KEY,owner TEXT NOT NULL,snapshot TEXT NOT NULL,payload TEXT NOT NULL)''',
    '''CREATE TABLE gc_candidates(kind TEXT NOT NULL,id TEXT NOT NULL,relative TEXT NOT NULL,
       quarantine TEXT NOT NULL,bytes INTEGER NOT NULL,PRIMARY KEY(kind,id))''',
)


class ResourceIndex:
    def __init__(self, path: Path, *, readonly=False):
        self.path = path
        self._readonly = readonly
        self._lock = RLock()

    @contextmanager
    def transaction(self, *, write=False, create=True):
        try:
            if self._readonly and write:
                raise ValueError('资源状态检查不能修改索引')
            create = create and not self._readonly
            safe_owned_path(self.path.parent, self.path.name)
            if create:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.is_symlink():
                raise ValueError('资源索引不能是链接')
            mode = 'ro' if self._readonly else 'rw'
            target = self.path if create else self.path.resolve().as_uri() + '?mode=' + mode
            with self._lock, closing(sqlite3.connect(target, uri=not create, timeout=5, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA foreign_keys=ON')
                db.execute('PRAGMA synchronous=FULL')
                version = db.execute('PRAGMA user_version').fetchone()[0]
                if version == 0:
                    if self._readonly:
                        raise ValueError('资源索引尚未初始化，请先维护资源')
                    db.execute('BEGIN IMMEDIATE')
                    with db:
                        if db.execute('PRAGMA user_version').fetchone()[0] == 0:
                            for sql in _SCHEMA:
                                db.execute(sql)
                            db.execute('PRAGMA user_version=1')
                elif version != 1:
                    raise ValueError('资源索引版本不兼容')
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                with db:
                    yield db
        except (OSError, sqlite3.Error) as error:
            code = 'STORAGE.CAPACITY_EXCEEDED' if storage_is_full(error) else 'STORAGE.WRITE_FAILED' if write else 'STORAGE.READ_FAILED'
            raise StorageError(code, '资源版本索引不可用') from error

    def register(self, ident, objects, *, origin='system', pin=None):
        with self.transaction(write=True) as db:
            matched = self._matches(db, ident, objects)
            db.execute('INSERT OR IGNORE INTO snapshots VALUES(?,?,?)', (ident, origin, time.time_ns()))
            if not matched:
                db.execute('DELETE FROM snapshot_objects WHERE snapshot=?', (ident,))
                for digest, size in objects.items():
                    db.execute('''INSERT INTO objects VALUES(?,?) ON CONFLICT(id) DO UPDATE SET bytes=excluded.bytes''', (digest, size))
                    db.execute('INSERT OR IGNORE INTO snapshot_objects VALUES(?,?)', (ident, digest))
            if pin:
                db.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)', (pin, ident, origin))

    def matches(self, ident, objects):
        with self.transaction() as db:
            return self._matches(db, ident, objects)

    @staticmethod
    def _matches(db, ident, objects):
        if db.execute('SELECT 1 FROM snapshots WHERE id=?', (ident,)).fetchone() is None:
            return False
        count = 0
        for row in db.execute('''SELECT s.object,o.bytes FROM snapshot_objects s LEFT JOIN objects o
                               ON s.object=o.id WHERE s.snapshot=?''', (ident,)):
            count += 1
            if objects.get(row[0]) != row[1]:
                return False
        return count == len(objects)

    def snapshots(self):
        with self.transaction() as db:
            return {row['id']: dict(row) for row in db.execute('SELECT * FROM snapshots')}

    def pins(self):
        with self.transaction() as db:
            return [dict(row) for row in db.execute('SELECT * FROM pins')]

    def snapshots_for_object(self, digest):
        with self.transaction() as db:
            return tuple(row[0] for row in db.execute('SELECT snapshot FROM snapshot_objects WHERE object=?', (digest,)))

    def pin(self, owner, ident, kind='temporary'):
        with self.transaction(write=True) as db:
            db.execute('INSERT OR REPLACE INTO pins VALUES(?,?,?)', (owner, ident, kind))

    def unpin(self, owner):
        with self.transaction(write=True) as db:
            db.execute('DELETE FROM pins WHERE owner=?', (owner,))

    def job(self, ident, owner, payload):
        with self.transaction(write=True) as db:
            db.execute('INSERT OR REPLACE INTO jobs VALUES(?,?,?)', (ident, owner, json.dumps(payload)))

    def jobs(self):
        with self.transaction() as db:
            return [dict(row, payload=json.loads(row['payload'])) for row in db.execute('SELECT * FROM jobs')]

    def finish_job(self, ident):
        with self.transaction(write=True) as db:
            db.execute('DELETE FROM jobs WHERE id=?', (ident,))

    def lease(self, ident, owner, snapshot, payload):
        with self.transaction(write=True) as db:
            db.execute('INSERT OR REPLACE INTO leases VALUES(?,?,?,?)', (ident, owner, snapshot, json.dumps(payload)))

    def leases(self):
        with self.transaction() as db:
            return [dict(row, payload=json.loads(row['payload'])) for row in db.execute('SELECT * FROM leases')]

    def release_lease(self, ident):
        if not self.path.is_file():
            return
        with self.transaction(write=True, create=False) as db:
            db.execute('DELETE FROM leases WHERE id=?', (ident,))
            db.execute('DELETE FROM pins WHERE owner=?', (ident,))

    def candidate(self, kind, ident, relative, quarantine, size):
        with self.transaction(write=True) as db:
            db.execute('INSERT OR REPLACE INTO gc_candidates VALUES(?,?,?,?,?)', (kind, ident, relative, quarantine, size))

    def candidates(self):
        with self.transaction() as db:
            result = []
            for row in db.execute('SELECT * FROM gc_candidates'):
                item = dict(row)
                kind, ident = item['kind'], item['id']
                if kind not in {'snapshot', 'object'} or not isinstance(ident, str) or not HASH.fullmatch(ident):
                    raise ValueError('资源回收候选身份无效，停止维护')
                expected = ('snapshots/' + ident + '.json' if kind == 'snapshot' else 'objects/sha256/' + ident)
                if (item['relative'] != expected or not isinstance(item['quarantine'], str)
                        or not re.fullmatch(r'trash/[0-9a-f]{32}', item['quarantine'])
                        or type(item['bytes']) is not int or item['bytes'] < 0):
                    raise ValueError('资源回收候选记录无效，停止维护')
                result.append(item)
            return result

    def finish_candidate(self, kind, ident):
        with self.transaction(write=True) as db:
            db.execute('DELETE FROM gc_candidates WHERE kind=? AND id=?', (kind, ident))
            if kind == 'snapshot':
                db.execute('DELETE FROM pins WHERE snapshot=?', (ident,))
                db.execute('DELETE FROM snapshots WHERE id=?', (ident,))
            elif kind == 'object':
                db.execute('DELETE FROM objects WHERE id=?', (ident,))

    def abandon_candidate(self, kind, ident):
        with self.transaction(write=True) as db:
            db.execute('DELETE FROM gc_candidates WHERE kind=? AND id=?', (kind, ident))

    def plan(self, root, roots, *, limit=4096, kind=None):
        from uuid import uuid4
        if kind not in (None, 'snapshot', 'object'):
            raise ValueError('资源回收阶段无效')
        with self.transaction(write=True) as db:
            db.execute('CREATE TEMP TABLE live_roots(id TEXT PRIMARY KEY)')
            db.executemany('INSERT INTO live_roots VALUES(?)', ((ident,) for ident in roots))
            count = 0
            for path in (root / 'snapshots').glob('*.json') if kind != 'object' else ():
                if HASH.fullmatch(path.stem) and path.stem not in roots and count < limit:
                    db.execute('INSERT OR REPLACE INTO gc_candidates VALUES(?,?,?,?,?)',
                        ('snapshot', path.stem, path.relative_to(root).as_posix(), 'trash/' + uuid4().hex, path.stat().st_size))
                    count += 1
            for path in (root / 'objects/sha256').glob('*') if kind != 'snapshot' else ():
                if count >= limit:
                    break
                if not HASH.fullmatch(path.name) or not path.is_file():
                    continue
                used = db.execute('''SELECT 1 FROM snapshot_objects s JOIN live_roots r ON s.snapshot=r.id
                                     WHERE s.object=? LIMIT 1''', (path.name,)).fetchone()
                if used is None:
                    db.execute('INSERT OR REPLACE INTO gc_candidates VALUES(?,?,?,?,?)',
                        ('object', path.name, path.relative_to(root).as_posix(), 'trash/' + uuid4().hex, path.stat().st_size))
                    count += 1
        return [item for item in self.candidates() if kind is None or item['kind'] == kind]

    def reclaimable(self, root, roots):
        total = 0
        with self.transaction() as db:
            db.execute('CREATE TEMP TABLE live_roots(id TEXT PRIMARY KEY)')
            db.executemany('INSERT INTO live_roots VALUES(?)', ((ident,) for ident in roots))
            for path in (root / 'snapshots').glob('*.json'):
                if HASH.fullmatch(path.stem) and path.stem not in roots:
                    total += path.stat().st_size
            for path in (root / 'objects/sha256').glob('*'):
                if HASH.fullmatch(path.name) and path.is_file() and db.execute('''SELECT 1 FROM snapshot_objects s
                    JOIN live_roots r ON s.snapshot=r.id WHERE s.object=? LIMIT 1''', (path.name,)).fetchone() is None:
                    total += path.stat().st_size
        for candidate in self.candidates():
            path = root / candidate['quarantine']
            if path.is_file():
                total += path.stat().st_size
        return total


def workspace_roots(path: Path) -> set[str]:
    """Read every historical row; never create or migrate the workspace DB."""
    path = safe_owned_path(path.parent, path.name)
    if not path.exists():
        return set()
    try:
        if path.is_symlink():
            raise ValueError('工作区数据库不能是链接')
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
            db.execute('PRAGMA query_only=ON')
            if db.execute('PRAGMA user_version').fetchone()[0] not in (1, 2):
                raise ValueError('工作区引用版本不可读，停止资源回收')
            if db.execute('PRAGMA quick_check(1)').fetchone() != ('ok',):
                raise ValueError('工作区数据库校验失败，停止资源回收')
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {'deployment_plans', 'deployment_squads'} <= tables:
                raise ValueError('工作区引用结构不可读，停止资源回收')
            values = {row[0] for table in ('deployment_plans', 'deployment_squads')
                      for row in db.execute(f"SELECT DISTINCT snapshot FROM {table} WHERE snapshot<>''")}
            if any(not isinstance(value, str) or not HASH.fullmatch(value) for value in values):
                raise ValueError('工作区资源引用无效，停止资源回收')
            return values
    except (OSError, sqlite3.Error) as error:
        raise StorageError('STORAGE.READ_FAILED', '工作区资源引用不可读，停止资源回收') from error
