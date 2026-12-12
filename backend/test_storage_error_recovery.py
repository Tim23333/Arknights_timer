"""Recovery strategy stays typed; transient faults never become durable corruption."""
import json

import pytest

from backend.app.errors import StorageError
from backend.app.resource_control.budget import BudgetExceeded, StorageCapacityExceeded
from backend.app.services.garrison_report_store import ArchiveVersionChanged, GarrisonReportStore
from backend.test_garrison_sqlite_archive import SESSION, report, observe, save, _v2_archive


@pytest.mark.parametrize('error_type', [PermissionError, BudgetExceeded, StorageCapacityExceeded])
def test_transient_legacy_shop_failure_has_no_unavailable_receipt_and_can_recover(tmp_path, monkeypatch, error_type):
    from backend.app.services.garrison_shop_history import ShopHistory
    from backend.app.services.garrison_shop_archive import stage
    from backend.app.storage import garrison_legacy
    from backend.test_shop_history import sample
    history = ShopHistory()
    history.observe(SESSION, sample(1, 0))
    rows = list(history.rows)
    legacy = {**report(), 'archive': {'schema': 1, 'finished': False},
              'shopHistoryRef': stage(tmp_path, SESSION, rows)}
    (tmp_path / (SESSION + '.json')).write_text(json.dumps(legacy), encoding='utf8')
    store = GarrisonReportStore(tmp_path)
    def fail(*_):
        raise error_type('injected transient read refusal')
    with monkeypatch.context() as patch:
        patch.setattr(garrison_legacy, 'changes', fail)
        with pytest.raises(StorageError if error_type is PermissionError else error_type):
            store.read(SESSION, strict=True)
    assert store.archive.report(SESSION) is None
    assert not store.archive.imported(SESSION + '.json')
    assert store.read(SESSION, strict=True)['shopHistory']['rows'] == rows


@pytest.mark.parametrize('strict', [False, True])
def test_full_report_read_does_not_relabel_revision_change_as_corrupt_shop(tmp_path, monkeypatch, strict):
    from backend.app.storage.garrison_archive import ArchiveRevisionChanged
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    save(store, 1)
    def change(*_, **__):
        raise ArchiveRevisionChanged('injected changed page')
        yield
    monkeypatch.setattr(store.archive, 'iter_rows', change)
    with pytest.raises(ArchiveVersionChanged):
        store.read(SESSION, strict=strict)
    assert store.archive.report(SESSION).get('shopHistoryStatus') is None


def test_working_set_refusal_is_not_wrapped_as_a_disk_write_error(tmp_path, monkeypatch):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    refused = BudgetExceeded('injected working-set pressure')
    def fail(*_, **__):
        raise refused
    monkeypatch.setattr(store.archive, 'save', fail)
    with pytest.raises(BudgetExceeded) as caught:
        save(store, 1)
    assert caught.value is refused and store.shop_history.pending_count(SESSION) == 1


def test_archive_persistent_capacity_has_storage_capacity_code_and_no_ack(tmp_path):
    from backend.app.storage.garrison_archive import GarrisonArchive
    store = GarrisonReportStore(tmp_path, archive=GarrisonArchive(tmp_path / 'archive.sqlite3', match_limit=1))
    observe(store, 1)
    with pytest.raises(StorageError) as caught:
        save(store, 1)
    assert caught.value.code == 'STORAGE.CAPACITY_EXCEEDED'
    assert store.shop_history.committed(SESSION) == 0
    assert store.shop_history.pending_count(SESSION) == 1


@pytest.mark.parametrize('error_type,code', [(BudgetExceeded, 'UI.CAPACITY_EXCEEDED'),
                                           (StorageCapacityExceeded, 'STORAGE.CAPACITY_EXCEEDED')])
def test_resource_problem_preserves_capacity_recovery_strategy(error_type, code):
    from backend.app.services.resource_versions import _resource_problem
    for write in (False, True):
        assert _resource_problem('fixture.capacity', 'fixture', error_type('injected'), write=write) == code


@pytest.mark.parametrize('persistent,code', [(False, 'UI.CAPACITY_EXCEEDED'), (True, 'STORAGE.CAPACITY_EXCEEDED')])
def test_evidence_queue_and_persistent_limits_report_different_codes(persistent, code, caplog):
    from backend.app.services.garrison_evidence import EvidenceJournal, MATCH_LIMIT
    from backend.app.storage.garrison_budget import ArchiveWorkBudget
    journal = EvidenceJournal(SESSION, budget=ArchiveWorkBudget(limit=1) if not persistent else None)
    if persistent:
        journal._total = MATCH_LIMIT
    assert journal.record(1, 'leaks.1', 'protocol', 0) is False
    assert journal.committed == 0 and journal.gaps == 1
    assert any(getattr(row, 'code', None) == code for row in caplog.records)


def test_v2_backup_failure_is_a_migration_failure_instead_of_ordinary_read(tmp_path):
    path = tmp_path / 'archive.sqlite3'
    archive = _v2_archive(path)
    path.with_suffix('.pre-evidence-v2.sqlite3').write_bytes(b'broken backup')
    with pytest.raises(StorageError) as caught:
        with archive.transaction():
            pass
    assert caught.value.code == 'STORAGE.MIGRATION_FAILED'


def test_history_barrier_preserves_persistent_capacity_instead_of_generic_write(tmp_path):
    from backend.app.storage.garrison_archive import GarrisonArchive
    store = GarrisonReportStore(tmp_path, archive=GarrisonArchive(tmp_path / 'archive.sqlite3', match_limit=1))
    observe(store, 1)
    with pytest.raises(StorageError) as caught:
        store.shop_page(SESSION, 0, 5, None)
    assert caught.value.code == 'STORAGE.CAPACITY_EXCEEDED'
    assert store.shop_history.committed(SESSION) == 0


def test_history_barrier_preserves_working_set_refusal(tmp_path, monkeypatch):
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    def pressure(*_):
        raise BudgetExceeded('injected memory work-set pressure')
    monkeypatch.setattr(store, 'flush_shop', pressure)
    with pytest.raises(BudgetExceeded):
        store.shop_page(SESSION, 0, 5, None)


def test_barrier_admission_limit_is_working_set_capacity(tmp_path):
    from threading import Event
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    writer = store.archive_writer()
    writer._barriers = {(str(index), 1): (Event(), []) for index in range(64)}
    try:
        with pytest.raises(BudgetExceeded):
            store.barrier(SESSION)
    finally:
        writer._barriers.clear()


def test_native_disk_full_survives_barrier_without_retaining_its_traceback(tmp_path, monkeypatch):
    import errno
    store = GarrisonReportStore(tmp_path)
    observe(store, 1)
    def no_disk(_db):
        raise OSError(errno.ENOSPC, 'injected full volume')
    monkeypatch.setattr(store.archive, '_before_commit', no_disk)
    with pytest.raises(StorageError) as caught:
        store.shop_page(SESSION, 0, 5, None)
    assert caught.value.code == 'STORAGE.CAPACITY_EXCEEDED'
    assert caught.value.__cause__ is None
    assert store.shop_history.committed(SESSION) == 0


def test_resource_index_native_sqlite_full_is_storage_capacity(tmp_path):
    import sqlite3
    from backend.app.storage.resource_index import ResourceIndex
    index = ResourceIndex(tmp_path / 'resource_index.sqlite3')
    error = sqlite3.OperationalError('injected full page count')
    error.sqlite_errorcode = sqlite3.SQLITE_FULL
    with pytest.raises(StorageError) as caught:
        with index.transaction(write=True):
            raise error
    assert caught.value.code == 'STORAGE.CAPACITY_EXCEEDED'
