"""Per-exploration conditions with a 30-run first-save FIFO."""

from collections.abc import Callable
import json
import re
import sqlite3

from .workspace_database import (
    WorkspaceConflict, WorkspaceDatabase, advance, decode, document, encode, require_revision, result, state,
)

_TOPIC = re.compile(r'rogue_[1-6]')
_ID = re.compile(r'[a-zA-Z0-9_-]{1,96}')
_COORDINATE = re.compile(r'-?[0-9]+')
_LIMIT = 30


def _identifier(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _node_key(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError('节点标识格式无效')
    try:
        parts = json.loads(value)
    except (ValueError, RecursionError) as error:
        raise ValueError('节点标识格式无效') from error
    if not isinstance(parts, list) or len(parts) != 4:
        raise ValueError('节点标识格式无效')
    level, second, third, fourth = parts
    legacy = type(second) is int and 1 <= second <= 10 and all(
        isinstance(coord, str) and _COORDINATE.fullmatch(coord) for coord in (third, fourth))
    exact = all(_identifier(part) for part in (second, third, fourth))
    if (not isinstance(level, str) or not level or not (legacy or exact)
            or json.dumps(parts, ensure_ascii=False, separators=(',', ':')) != value):
        raise ValueError('节点标识格式无效')
    return value


def _checked(values: dict, key: str, predicate: Callable[[object], bool], selected: dict) -> None:
    if key not in values:
        return
    value = values[key]
    if not predicate(value):
        raise ValueError('肉鸽条件字段格式无效')
    selected[key] = value


def _bounded_number(value: object, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _relics(value: object) -> bool:
    return isinstance(value, list) and len(value) <= 256 and all(
        isinstance(row, dict) and row.keys() == {'id', 'count'} and _identifier(row['id'])
        and _bounded_number(row['count'], 0, 999) for row in value
    )


def _run(value: object) -> dict:
    values, selected = document(value), {}
    _checked(values, 'difficulty', lambda x: _bounded_number(x, 0, 18), selected)
    _checked(values, 'follow', lambda x: type(x) is bool, selected)
    _checked(values, 'difficultyMode', lambda x: x in ('normal', 'deepseek'), selected)
    _checked(values, 'relics', _relics, selected)
    if not selected.get('relics'):
        selected.pop('relics', None)
    return selected


def _effects(value: object) -> bool:
    return isinstance(value, list) and len(value) <= 64 and all(_identifier(item) for item in value)


def _node(value: object) -> dict:
    values, selected = document(value), {}
    _checked(values, 'floor', lambda x: _bounded_number(x, 1, 10), selected)
    _checked(values, 'gold', lambda x: _bounded_number(x, 0, 100), selected)
    _checked(values, 'variant', lambda x: x in ('normal', 'elite'), selected)
    _checked(values, 'effects', _effects, selected)
    return selected


def _legacy(data: object) -> tuple[dict, str | None, bool]:
    source = document(data)
    if type(source.get('version')) is not int or source['version'] != 1:
        raise ValueError('旧肉鸽条件格式无效')
    uid = source.get('runUid')
    if uid is not None and not _identifier(uid):
        raise ValueError('旧肉鸽条件身份无效')
    nodes = {_node_key(key): _node(value) for key, value in document(source.get('nodes', {})).items()}
    payload = {'run': _run(source.get('run', {})), 'nodes': {key: value for key, value in nodes.items() if value}}
    return payload, uid, source.get('ambiguous') is True


def _row(db: sqlite3.Connection, identity: tuple[str, str]) -> sqlite3.Row | None:
    return db.execute('''SELECT revision, run_uid, ambiguous, payload FROM roguelike_conditions
                         WHERE topic = ? AND run_key = ?''', identity).fetchone()


def _view(row: sqlite3.Row | None, ambiguous: bool = False) -> dict | None:
    if ambiguous or (row and row['ambiguous']):
        return {'version': 1, 'ambiguous': True}
    if row is None:
        return None
    saved = {'version': 1, **decode(row['payload'])}
    if row['run_uid'] is not None:
        saved['runUid'] = row['run_uid']
    return saved


def _put(db: sqlite3.Connection, identity: tuple[str, str], payload: dict,
         uid: str | None, revision: int) -> None:
    db.execute('''INSERT INTO roguelike_conditions (topic, run_key, revision, payload, run_uid) VALUES (?, ?, ?, ?, ?)
                  ON CONFLICT(topic, run_key) DO UPDATE SET revision = excluded.revision,
                      payload = excluded.payload, run_uid = excluded.run_uid''', (*identity, revision, encode(payload), uid))
    db.execute('''DELETE FROM roguelike_conditions WHERE sequence IN (
                      SELECT sequence FROM roguelike_conditions ORDER BY sequence DESC LIMIT -1 OFFSET ?
                  )''', (_LIMIT,))


def _verify(db: sqlite3.Connection, row: sqlite3.Row, identity: tuple[str, str],
            observed_uid: str | None, ambiguous: bool) -> sqlite3.Row:
    if row['ambiguous']:
        return row
    uid = row['run_uid']
    ambiguous = ambiguous or bool(uid and observed_uid and uid != observed_uid)
    if ambiguous or (uid is None and observed_uid):
        revision, _ = advance(db, 'roguelike')
        db.execute('''UPDATE roguelike_conditions SET revision = ?, ambiguous = ?, run_uid = ?
                      WHERE topic = ? AND run_key = ?''', (revision, int(ambiguous), uid or observed_uid, *identity))
        return _row(db, identity)
    return row


def _record_legacy_receipt(db: sqlite3.Connection, identity: tuple[str, str]) -> None:
    db.execute('INSERT OR IGNORE INTO roguelike_legacy_receipts (topic, run_key) VALUES (?, ?)', identity)
    db.execute('''DELETE FROM roguelike_legacy_receipts WHERE sequence IN (
                      SELECT sequence FROM roguelike_legacy_receipts ORDER BY sequence DESC LIMIT -1 OFFSET ?
                  )''', (_LIMIT,))


def _apply_write(db: sqlite3.Connection, row: sqlite3.Row | None, identity: tuple[str, str],
                 uid: str | None, data: object) -> sqlite3.Row | None:
    value = document(data)
    run, node = _run(value.get('run', {})), _node(value.get('node', {}))
    key = _node_key(value['nodeKey']) if value.get('nodeKey') is not None else None
    nodes = decode(row['payload'])['nodes'] if row else {}
    if key:
        if node:
            nodes[key] = node
        else:
            nodes.pop(key, None)
    if run or nodes:
        revision, _ = advance(db, 'roguelike')
        _put(db, identity, {'run': run, 'nodes': nodes}, (row['run_uid'] if row else None) or uid, revision)
        return _row(db, identity)
    if row:
        advance(db, 'roguelike')
        db.execute('DELETE FROM roguelike_conditions WHERE topic = ? AND run_key = ?', identity)
    _record_legacy_receipt(db, identity)
    return None


def _apply_migration(db: sqlite3.Connection, row: sqlite3.Row | None, identity: tuple[str, str],
                     uid: str | None, data: object, migrated: bool) -> tuple[bool, bool, bool]:
    if data is None:
        if not migrated:
            advance(db, 'roguelike', migrated=True)
        return True, not migrated, False
    if row or db.execute('SELECT 1 FROM roguelike_legacy_receipts WHERE topic = ? AND run_key = ?', identity).fetchone():
        return migrated, False, False
    payload, legacy_uid, ambiguous = _legacy(data)
    if ambiguous or (uid and legacy_uid and uid != legacy_uid):
        return migrated, False, True
    revision, _ = advance(db, 'roguelike', migrated=True)
    if payload['run'] or payload['nodes']:
        _put(db, identity, payload, uid or legacy_uid, revision)
    _record_legacy_receipt(db, identity)
    return True, True, False


def handle(database: WorkspaceDatabase, operation: str, data: object, expected_revision: int | None,
           run_scope: dict | None, revalidate_run: Callable[[], dict] | None = None) -> dict:
    if operation not in {'read', 'write', 'migrate', 'verify'}:
        raise ValueError('未知肉鸽条件操作')
    scope = document(run_scope)
    topic, run_key, uid = scope.get('topic'), scope.get('storageId'), scope.get('runUid')
    if (not isinstance(topic, str) or not _TOPIC.fullmatch(topic) or not _identifier(run_key)
            or (uid is not None and not _identifier(uid))):
        raise ValueError('本局肉鸽身份无效')
    identity, observed_ambiguous = (topic, run_key), scope.get('ambiguous') is True
    with database.transaction(write=(operation != 'read' or uid is not None or observed_ambiguous)) as db:
        row = _row(db, identity)
        previous_revision = row['revision'] if row else 0
        if row and (uid or observed_ambiguous):
            row = _verify(db, row, identity, uid, observed_ambiguous)
        ambiguous = observed_ambiguous or bool(row and row['ambiguous'])
        _, migrated = state(db, 'roguelike')
        migration_applied = False if operation == 'migrate' else None
        if operation == 'write' and not ambiguous:
            require_revision(expected_revision, previous_revision)
            row = _apply_write(db, row, identity, uid, data)
        elif operation == 'migrate' and not ambiguous:
            migrated, migration_applied, ambiguous = _apply_migration(db, row, identity, uid, data, migrated)
            row = _row(db, identity)
        response = result(_view(row, ambiguous), row['revision'] if row else 0, migrated,
                          migration_applied=migration_applied)
        if revalidate_run is not None and revalidate_run() != scope:
            raise WorkspaceConflict('当前肉鸽探索已变化，请重新打开条件设置')
    if operation == 'write' and ambiguous:
        raise WorkspaceConflict('当前肉鸽标识有歧义，仅能在本次连接内保留设置')
    return response
