"""SQLite transactions and format version for desktop workspace storage."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator

from ..errors import StorageError
from ..storage_paths import store_path


_SCHEMA_VERSION = 2
_SCHEMA = (
    '''CREATE TABLE workspace_state (
           workspace TEXT PRIMARY KEY,
           revision INTEGER NOT NULL DEFAULT 0,
           migrated INTEGER NOT NULL DEFAULT 0 CHECK (migrated IN (0, 1))
       )''',
    '''CREATE TABLE roguelike_conditions (
           sequence INTEGER PRIMARY KEY AUTOINCREMENT,
           topic TEXT NOT NULL,
           run_key TEXT NOT NULL,
           revision INTEGER NOT NULL,
           run_uid TEXT,
           ambiguous INTEGER NOT NULL DEFAULT 0 CHECK (ambiguous IN (0, 1)),
           payload TEXT NOT NULL,
           UNIQUE (topic, run_key)
       )''',
    '''CREATE TABLE deployment_plans (
           plan_key TEXT NOT NULL,
           snapshot TEXT NOT NULL,
           payload TEXT NOT NULL,
           PRIMARY KEY (plan_key, snapshot)
       )''',
    '''CREATE TABLE deployment_heads (
           plan_key TEXT PRIMARY KEY,
           snapshot TEXT NOT NULL,
           FOREIGN KEY (plan_key, snapshot) REFERENCES deployment_plans (plan_key, snapshot)
       )''',
    '''CREATE TABLE deployment_squads (
           snapshot TEXT PRIMARY KEY,
           payload TEXT NOT NULL
       )''',
    '''CREATE TABLE timeline_workspace (
           slot INTEGER PRIMARY KEY CHECK (slot = 1),
           payload TEXT NOT NULL
       )''',
)
_LEGACY_RECEIPTS = '''CREATE TABLE roguelike_legacy_receipts (
                          sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                          topic TEXT NOT NULL,
                          run_key TEXT NOT NULL,
                          UNIQUE (topic, run_key)
                      )'''


class WorkspaceConflict(ValueError):
    """The expected workspace revision or active run no longer matches."""


class WorkspaceDatabase:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else store_path('storage') / 'workspaces.sqlite3'

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        code = 'STORAGE.WRITE_FAILED' if write else 'STORAGE.READ_FAILED'
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=5, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA foreign_keys = ON')
                self._ensure_schema(db)
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                with db:
                    yield db
        except (OSError, sqlite3.Error) as error:
            message = '工作区保存失败' if write else '工作区读取失败'
            raise StorageError(code, message) from error

    @staticmethod
    def _ensure_schema(db: sqlite3.Connection) -> None:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version in (0, 1):
            db.execute('BEGIN IMMEDIATE')
            with db:
                version = db.execute('PRAGMA user_version').fetchone()[0]
                if version == 0:
                    for statement in _SCHEMA:
                        db.execute(statement)
                if version in (0, 1):
                    db.execute(_LEGACY_RECEIPTS)
                    db.execute(f'PRAGMA user_version = {_SCHEMA_VERSION}')
                    version = _SCHEMA_VERSION
        if version != _SCHEMA_VERSION:
            raise StorageError('STORAGE.READ_FAILED', '工作区数据库版本不兼容')


def state(db: sqlite3.Connection, workspace: str) -> tuple[int, bool]:
    row = db.execute('SELECT revision, migrated FROM workspace_state WHERE workspace = ?', (workspace,)).fetchone()
    return (row['revision'], bool(row['migrated'])) if row else (0, False)


def advance(db: sqlite3.Connection, workspace: str, *, migrated: bool = False) -> tuple[int, bool]:
    db.execute('''INSERT INTO workspace_state (workspace, revision, migrated) VALUES (?, 1, ?)
                  ON CONFLICT(workspace) DO UPDATE SET
                      revision = workspace_state.revision + 1,
                      migrated = MAX(workspace_state.migrated, excluded.migrated)''', (workspace, int(migrated)))
    return state(db, workspace)


def require_revision(expected: int | None, current: int) -> None:
    if expected is not None and expected != current:
        raise WorkspaceConflict('工作区已更新，请重新载入后再保存')


def document(value: Any) -> dict:
    if not isinstance(value, dict):
        raise ValueError('工作区数据需要对象')
    return value


def encode(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def decode(payload: str) -> dict:
    try:
        return document(json.loads(payload))
    except (ValueError, RecursionError) as error:
        raise StorageError('STORAGE.READ_FAILED', '工作区记录格式无效') from error


def result(data: dict | None, revision: int, migrated: bool, *, migration_applied: bool | None = None) -> dict:
    response = {'ok': True, 'data': data, 'revision': revision, 'migrationComplete': migrated}
    if migration_applied is not None:
        response['migrationApplied'] = migration_applied
    return response
