"""Foreign producer evidence is copied as evidence, never as a local ACK floor."""
import json

import pytest

from backend.app.errors import StorageError
from backend.app.services.garrison_evidence import EvidenceJournal
from backend.app.services.garrison_report_store import GarrisonReportStore, ArchiveVersionChanged
from backend.test_garrison_sqlite_archive import SESSION, report

TARGET = 'b' * 32
MATCH = 'c' * 64


def prepare(store, *, strong=True, gaps=0):
    source = report()
    if strong:
        source['capture']['memoryMatchKey'] = MATCH
    journal = EvidenceJournal(SESSION)
    for number in range(1, 6):
        journal.record(number, 'leaks.1', 'memory', 0, 'original', 17 + number)
    journal.gaps = gaps
    store.save({**source, 'evidenceState': journal.state(), **journal.checkpoint()}, finished=False, revision=1)
    saved = store._resume_view(SESSION)
    store.shop_history.resume(TARGET, saved, 'fixture', 5, seat=1)
    target = report(TARGET)
    target['capture']['memoryMatchKey'] = MATCH
    local = EvidenceJournal(TARGET)
    local.record(6, 'leaks.1', 'protocol', 1, 'new', 400)
    return target, local


def rows(store, session):
    with store.archive.transaction() as db:
        return {row['event_id']: (row['revision'], row['payload'], row['bytes']) for row in db.execute(
            'SELECT event_id,revision,payload,bytes FROM settlement_evidence WHERE session=?', (session,))}


def test_verified_cross_session_evidence_survives_source_fifo_with_local_watermark_only(tmp_path):
    store = GarrisonReportStore(tmp_path)
    target, journal = prepare(store)
    source_rows = rows(store, SESSION)
    store.save(store.with_shop_history({**target, 'evidenceState': journal.state(), **journal.checkpoint()}),
               finished=False, revision=1)
    inherited = rows(store, TARGET)
    assert source_rows.items() <= inherited.items() and len(inherited) == 6
    assert journal.committed == 1
    with store.archive.transaction() as db:
        head = db.execute('SELECT evidence_watermark,evidence_bytes FROM reports WHERE session=?', (TARGET,)).fetchone()
        assert head['evidence_watermark'] == 1  # Source revision 5 belongs to a different producer.
        assert head['evidence_bytes'] == sum(row[2] for row in inherited.values())
    store.archive.prune(1)
    assert store.archive.report(SESSION) is None and rows(store, TARGET) == inherited
    reopened = GarrisonReportStore(tmp_path)
    restored = EvidenceJournal(TARGET)
    restored.restore(reopened.read(TARGET, include_shop=False)['evidenceState'])
    assert restored.revision == 1
    restored.record(7, 'leaks.1', 'memory', 0, 'after restart', 500)
    assert restored.revision == 2
    reopened.save({**target, **restored.checkpoint()}, finished=False, revision=2)
    assert reopened.read(TARGET, include_shop=False)['evidenceState']['committedWatermark'] == 2
    assert len(rows(reopened, TARGET)) == 7
    assert {json.loads(value[1])['sourceFrame'] for value in source_rows.values()} == {18, 19, 20, 21, 22}


def test_evidence_copy_and_local_ack_roll_back_together(tmp_path, monkeypatch):
    store = GarrisonReportStore(tmp_path)
    target, journal = prepare(store)
    def fail(_db):
        raise OSError('injected interrupted inherited checkpoint')
    monkeypatch.setattr(store.archive, '_before_commit', fail)
    with pytest.raises(StorageError):
        store.save(store.with_shop_history({**target, **journal.checkpoint()}), finished=False, revision=1)
    assert store.archive.report(TARGET) is None and len(rows(store, SESSION)) == 5
    assert journal.committed == 0 and store.shop_history.sources(TARGET) == (SESSION,)


@pytest.mark.parametrize('strong,gaps', [(False, 0), (True, 2)])
def test_unprovable_or_unrepresented_gap_origins_are_retained_instead_of_silently_absorbed(tmp_path, strong, gaps):
    store = GarrisonReportStore(tmp_path)
    target, journal = prepare(store, strong=strong, gaps=gaps)
    with pytest.raises(ArchiveVersionChanged):
        store.save(store.with_shop_history({**target, **journal.checkpoint()}), finished=False, revision=1)
    assert store.archive.report(TARGET) is None and len(rows(store, SESSION)) == 5
    assert store.shop_history.sources(TARGET) == (SESSION,) and journal.committed == 0


def test_inherited_rows_count_toward_the_same_evidence_capacity(tmp_path, monkeypatch):
    from backend.app.storage import garrison_archive
    store = GarrisonReportStore(tmp_path)
    target, journal = prepare(store)
    monkeypatch.setattr(garrison_archive, 'EVIDENCE_LIMIT', journal.checkpoint()['_evidenceBatch'][0].size)
    with pytest.raises(StorageError) as caught:
        store.save(store.with_shop_history({**target, **journal.checkpoint()}), finished=False, revision=1)
    assert caught.value.code == 'STORAGE.CAPACITY_EXCEEDED'
    assert store.archive.report(TARGET) is None and journal.committed == 0


def test_inherited_events_are_idempotent_without_double_charging_bytes(tmp_path):
    store = GarrisonReportStore(tmp_path)
    target, journal = prepare(store)
    store.save(store.with_shop_history({**target, **journal.checkpoint()}), finished=False, revision=1)
    before = rows(store, TARGET)
    store.shop_history.resume(TARGET, store._resume_view(SESSION), 'fixture', 5, seat=1)
    store.save(store.with_shop_history({**target, **journal.checkpoint()}), finished=False, revision=2)
    assert rows(store, TARGET) == before
    assert store.read(TARGET, include_shop=False)['evidenceState']['evidenceBytes'] == sum(row[2] for row in before.values())


def test_conflicting_inherited_event_identity_rolls_back_instead_of_choosing_one(tmp_path):
    store = GarrisonReportStore(tmp_path)
    target, journal = prepare(store)
    other = 'd' * 32
    document = report(other)
    document['capture']['memoryMatchKey'] = MATCH
    store.save(document, finished=False, revision=1)
    event_id, (revision, payload, _size) = next(iter(rows(store, SESSION).items()))
    changed = json.loads(payload)
    changed['sourceFrame'] = 999
    changed = json.dumps(changed, ensure_ascii=False, separators=(',', ':'))
    with store.archive.transaction(write=True) as db:
        db.execute('INSERT INTO settlement_evidence VALUES(?,?,?,?,?)',
                   (other, event_id, revision, changed, len(changed.encode('utf8'))))
    checkpoint = {**store.with_shop_history({**target, **journal.checkpoint()}), '_shopSources': (SESSION, other)}
    with pytest.raises(ArchiveVersionChanged):
        store.save(checkpoint, finished=False, revision=1)
    assert store.archive.report(TARGET) is None and journal.committed == 0
