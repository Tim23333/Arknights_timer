"""Authored deployment plans and squads, grouped by immutable resource snapshot."""

from collections.abc import Callable, Iterable
import re
import sqlite3

from .workspace_database import WorkspaceDatabase, advance, decode, document, encode, require_revision, result, state

_SNAPSHOT = re.compile(r'[0-9a-f]{64}')


def _snapshot(value: object) -> str:
    if value is None:
        return ''
    if not isinstance(value, str) or not _SNAPSHOT.fullmatch(value):
        raise ValueError('布置资源版本无效')
    return value


def _key(value: object) -> str:
    if not isinstance(value, str) or not value or '\x00' in value:
        raise ValueError('布置方案标识无效')
    return value


def _read(db: sqlite3.Connection) -> dict:
    all_plans = {(row['plan_key'], row['snapshot']): decode(row['payload']) for row in db.execute(
        'SELECT plan_key, snapshot, payload FROM deployment_plans ORDER BY rowid')}
    heads = {row['plan_key']: row['snapshot'] for row in db.execute(
        'SELECT plan_key, snapshot FROM deployment_heads ORDER BY rowid')}
    squads = {row['snapshot']: decode(row['payload']) for row in db.execute(
        'SELECT snapshot, payload FROM deployment_squads ORDER BY rowid')}
    return {
        'version': 1,
        'squad': squads.pop('', {}),
        'squadsBySnapshot': squads,
        'plans': {key: all_plans[key, snapshot] for key, snapshot in heads.items()},
        'planSnapshots': {key: snapshot for key, snapshot in heads.items() if snapshot},
        'versionedPlans': {f'{snapshot}/{key}': plan for (key, snapshot), plan in all_plans.items() if snapshot},
    }


def _read_target(db: sqlite3.Connection, raw: object) -> dict:
    value = document(raw)
    key = _key(value['key']) if value.get('key') is not None else None
    snapshot = _snapshot(value.get('snapshotId'))
    squad_snapshot = _snapshot(value.get('squadSnapshotId'))
    data = {'version': 1, 'squad': {}, 'plans': {}, 'planSnapshots': {},
            'versionedPlans': {}, 'squadsBySnapshot': {}}
    if key is not None:
        head = db.execute('''SELECT h.snapshot, p.payload FROM deployment_heads h
                             JOIN deployment_plans p USING(plan_key, snapshot)
                             WHERE h.plan_key = ?''', (key,)).fetchone()
        if head:
            data['plans'][key] = decode(head['payload'])
            if head['snapshot']:
                data['planSnapshots'][key] = head['snapshot']
        if snapshot:
            version = head if head and head['snapshot'] == snapshot else db.execute(
                'SELECT payload FROM deployment_plans WHERE plan_key = ? AND snapshot = ?', (key, snapshot)
            ).fetchone()
            if version:
                data['versionedPlans'][f'{snapshot}/{key}'] = decode(version['payload'])
    for scope in {squad_snapshot, ''} if value.get('updateLegacySquad') else {squad_snapshot} - {''}:
        row = db.execute('SELECT payload FROM deployment_squads WHERE snapshot = ?', (scope,)).fetchone()
        if row:
            if scope:
                data['squadsBySnapshot'][scope] = decode(row['payload'])
            else:
                data['squad'] = decode(row['payload'])
    return data


def _history_index(db: sqlite3.Connection, raw: object) -> list[dict]:
    value = document(raw)
    level = _key(value.get('levelPath'))
    snapshot = _snapshot(value.get('snapshotId'))
    return [{'key': row['plan_key'], 'snapshotId': row['snapshot']} for row in db.execute(
        """SELECT plan_key, snapshot FROM deployment_plans
           WHERE plan_key >= ? AND plan_key < ? AND snapshot <> '' AND snapshot <> ?
           ORDER BY rowid DESC LIMIT 1""", (level + ':', level + ';', snapshot))]


def _legacy(data: object) -> tuple[dict, dict, dict]:
    source = document(data)
    if type(source.get('version')) is not int or source['version'] != 1:
        raise ValueError('旧布置工作区格式无效')
    plans, heads, squads = {}, {}, {}
    for composite, plan in document(source.get('versionedPlans', {})).items():
        snapshot, _, key = _key(composite).partition('/')
        plans[_key(key), _snapshot(snapshot)] = encode(document(plan))
    snapshots = document(source.get('planSnapshots', {}))
    for key, plan in document(source.get('plans', {})).items():
        key, snapshot = _key(key), _snapshot(snapshots.get(key))
        payload = encode(document(plan))
        plans.setdefault((key, snapshot), payload)
        heads[key] = snapshot
    if 'squad' in source:
        squads[''] = encode(document(source['squad']))
    for snapshot, squad in document(source.get('squadsBySnapshot', {})).items():
        squads[_snapshot(snapshot)] = encode(document(squad))
    return plans, heads, squads


def _retain_new(database: WorkspaceDatabase, plan_keys: Iterable[tuple[str, str]], squad_keys: Iterable[str],
                retain_resource: Callable[[str], None] | None) -> None:
    plans = [(key, snapshot) for key, snapshot in plan_keys if snapshot]
    squads = [snapshot for snapshot in squad_keys if snapshot]
    if not plans and not squads:
        return
    with database.transaction() as db:
        unbound = {snapshot for key, snapshot in plans if db.execute(
            'SELECT 1 FROM deployment_plans WHERE plan_key = ? AND snapshot = ?', (key, snapshot)).fetchone() is None}
        unbound.update(snapshot for snapshot in squads if db.execute(
            'SELECT 1 FROM deployment_squads WHERE snapshot = ?', (snapshot,)).fetchone() is None)
    if retain_resource is None:
        if unbound:
            raise ValueError('布置所需的资源版本无法归档')
        return
    # Resource copying can be expensive. Complete it before taking the SQLite write lock.
    for snapshot in sorted(unbound):
        retain_resource(snapshot)


def _write(database: WorkspaceDatabase, data: object, expected_revision: int | None,
           retain_resource: Callable[[str], None] | None) -> dict:
    value = document(data)
    plan_key = _key(value['key']) if value.get('key') is not None else None
    snapshot = _snapshot(value.get('snapshotId')) if plan_key else ''
    plan = encode(document(value.get('plan'))) if plan_key else None
    squad_snapshot = _snapshot(value.get('squadSnapshotId'))
    squad = encode(document(value.get('squad')))
    update_legacy = value.get('updateLegacySquad')
    if type(update_legacy) is not bool:
        raise ValueError('编队保存范围无效')
    _retain_new(database, [(plan_key, snapshot)] if plan_key else (), (squad_snapshot,), retain_resource)
    with database.transaction(write=True) as db:
        revision, _ = state(db, 'deployment')
        require_revision(expected_revision, revision)
        if plan_key:
            db.execute('''INSERT INTO deployment_plans (plan_key, snapshot, payload) VALUES (?, ?, ?)
                          ON CONFLICT(plan_key, snapshot) DO UPDATE SET payload = excluded.payload''',
                       (plan_key, snapshot, plan))
            db.execute('''INSERT INTO deployment_heads (plan_key, snapshot) VALUES (?, ?)
                          ON CONFLICT(plan_key) DO UPDATE SET snapshot = excluded.snapshot''', (plan_key, snapshot))
        scopes = {squad_snapshot} if squad_snapshot or update_legacy else set()
        if update_legacy:
            scopes.add('')
        db.executemany('''INSERT INTO deployment_squads (snapshot, payload) VALUES (?, ?)
                          ON CONFLICT(snapshot) DO UPDATE SET payload = excluded.payload''',
                       [(scope, squad) for scope in sorted(scopes)])
        revision, migrated = advance(db, 'deployment')
        return result(None, revision, migrated)


def _migrate(database: WorkspaceDatabase, data: object, retain_resource: Callable[[str], None] | None) -> dict:
    with database.transaction() as db:
        revision, migrated = state(db, 'deployment')
        if migrated:
            return result(_read(db), revision, migrated, migration_applied=False)
    plans, heads, squads = _legacy(data) if data is not None else ({}, {}, {})
    _retain_new(database, plans, squads, retain_resource)
    with database.transaction(write=True) as db:
        revision, migrated = state(db, 'deployment')
        migration_applied = not migrated
        if migration_applied:
            db.executemany('INSERT OR IGNORE INTO deployment_plans VALUES (?, ?, ?)',
                           [(key, snapshot, plan) for (key, snapshot), plan in plans.items()])
            db.executemany('INSERT OR IGNORE INTO deployment_heads VALUES (?, ?)', heads.items())
            db.executemany('INSERT OR IGNORE INTO deployment_squads VALUES (?, ?)', squads.items())
            revision, migrated = advance(db, 'deployment', migrated=True)
        return result(_read(db), revision, migrated, migration_applied=migration_applied)


def handle(database: WorkspaceDatabase, operation: str, data: object, expected_revision: int | None,
           retain_resource: Callable[[str], None] | None) -> dict:
    if operation == 'read':
        with database.transaction() as db:
            return result(_read(db), *state(db, 'deployment'))
    if operation == 'write':
        return _write(database, data, expected_revision, retain_resource)
    if operation in {'read-target', 'history-index'}:
        with database.transaction() as db:
            load = _read_target if operation == 'read-target' else _history_index
            return result(load(db, data), *state(db, 'deployment'))
    if operation == 'migrate':
        return _migrate(database, data, retain_resource)
    raise ValueError('未知布置工作区操作')
