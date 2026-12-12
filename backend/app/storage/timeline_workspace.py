"""The most recently edited timeline workspace."""

from .workspace_database import WorkspaceDatabase, advance, decode, document, encode, require_revision, result, state


def _payload(data: object) -> str:
    value = document(data)
    if (value.get('schema') != 'arknights-stage-strategy' or type(value.get('schemaVersion')) is not int
            or value['schemaVersion'] != 1):
        raise ValueError('排轴工作区格式无效')
    return encode(value)


def handle(database: WorkspaceDatabase, operation: str, data: object, expected_revision: int | None) -> dict:
    if operation not in {'read', 'write', 'migrate'}:
        raise ValueError('未知排轴工作区操作')
    with database.transaction(write=operation != 'read') as db:
        revision, migrated = state(db, 'timeline')
        row = db.execute('SELECT payload FROM timeline_workspace WHERE slot = 1').fetchone()
        saved = decode(row['payload']) if row else None
        migration_applied = False if operation == 'migrate' else None
        if operation == 'write':
            require_revision(expected_revision, revision)
            db.execute('''INSERT INTO timeline_workspace (slot, payload) VALUES (1, ?)
                          ON CONFLICT(slot) DO UPDATE SET payload = excluded.payload''', (_payload(data),))
            saved = document(data)
            revision, migrated = advance(db, 'timeline')
        elif operation == 'migrate' and not migrated:
            if row is None and data is not None:
                db.execute('INSERT INTO timeline_workspace (slot, payload) VALUES (1, ?)', (_payload(data),))
                saved = document(data)
            revision, migrated = advance(db, 'timeline', migrated=True)
            migration_applied = True
        return result(saved, revision, migrated, migration_applied=migration_applied)
