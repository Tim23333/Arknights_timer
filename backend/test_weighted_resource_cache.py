from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import gc
import json
from threading import Barrier, Event
from time import monotonic, sleep
from zipfile import ZipFile

import pytest

from backend.app.errors import DataError
from backend.app.resource_control.budget import BudgetExceeded
from backend.app.resource_control.weighted_cache import MiB, WeightedCache, WeakDict, deep_size
from backend.app.services import deployment_pack, stage_simulator


def test_eviction_retains_an_active_archive_and_its_bytes_until_the_last_reader_exits(tmp_path):
    path = tmp_path / 'member.zip'
    with ZipFile(path, 'w') as output:
        output.writestr('sample', 'unchanged')
    cache = WeightedCache(limit=100, max_entries=1, max_loads=2)

    def load():
        return WeakDict(archive=ZipFile(path))

    live = cache.get('archive', peak=45, load=load, weight=40, cleanup=lambda value: value['archive'].close)
    descriptor = live['archive']
    cache.get('other', peak=20, load=WeakDict, weight=20)
    assert cache.stats()['reserved'] == 60
    assert live['archive'].read('sample') == b'unchanged'
    with pytest.raises(BudgetExceeded):
        cache.get('blocked', peak=70, load=WeakDict, weight=70)
    assert cache.stats()['reserved'] == 40
    del live
    gc.collect()
    assert descriptor.fp is None
    assert cache.stats()['reserved'] == 0


def test_retention_and_load_peaks_are_separate_and_live_keys_survive_idle_eviction():
    cache = WeightedCache(limit=24, peak_limit=128)
    one = cache.get('one', peak=90, load=WeakDict, weight=20)
    two = cache.get('two', peak=100, load=WeakDict, weight=20)
    status = cache.stats()
    assert status['peak'] == 120
    assert status['retained'] == 40
    assert status['cached'] == 0
    assert set(cache.live_keys()) == {'one', 'two'}
    with pytest.raises(BudgetExceeded):
        cache.get('three', peak=89, load=WeakDict, weight=20)
    del one, two
    gc.collect()
    assert cache.live_keys() == ()
    assert cache.stats()['reserved'] == 0


def test_same_key_has_one_loader_and_another_cold_key_cannot_bypass_loading_slots():
    cache = WeightedCache(limit=100, max_entries=4, max_loads=1, max_waiters=1)
    started, release = Event(), Event()
    ready = Barrier(2)
    calls = []

    def load():
        calls.append('load')
        started.set()
        assert release.wait(3)
        return WeakDict(valid=True)

    def same_key():
        ready.wait(3)
        return cache.get('one', peak=25, load=load, weight=20)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(cache.get, 'one', peak=25, load=load, weight=20)
        assert started.wait(3)
        try:
            second = executor.submit(same_key)
            ready.wait(3)
            end = monotonic() + 1
            while cache.stats()['waiting'] == 0 and monotonic() < end:
                sleep(.001)
            assert cache.stats()['waiting'] == 1
            with pytest.raises(BudgetExceeded):
                cache.get('two', peak=25, load=WeakDict, weight=20)
        finally:
            release.set()
        assert first.result(3) is second.result(3)
    assert calls == ['load']


def test_nested_load_uses_the_same_slot_and_failed_admission_releases_the_byte_claim():
    cache = WeightedCache(limit=100, max_entries=4, max_loads=1)
    closed = []

    def load_parent():
        return WeakDict(child=cache.get('child', peak=20, load=WeakDict, weight=10))

    parent = cache.get('parent', peak=40, load=load_parent, weight=20)
    with pytest.raises(BudgetExceeded):
        cache.get('bad', peak=20, load=WeakDict, weight=21, cleanup=lambda _: lambda: closed.append('closed'))
    assert closed == ['closed']
    assert cache.stats()['reserved'] == 30
    assert cache.get('parent', peak=40, load=load_parent, weight=20) is parent
    assert cache.get('bad', peak=20, load=WeakDict, weight=10) == {}


def test_pack_metadata_is_rejected_before_zipfile_materialization(tmp_path, monkeypatch):
    path = tmp_path / 'archive.zip'
    with ZipFile(path, 'w') as archive:
        archive.writestr('first', 'small')
        archive.writestr('second', 'small')
    monkeypatch.setattr(deployment_pack, '_ARCHIVE_LIMITS', replace(deployment_pack._ARCHIVE_LIMITS, entries=1))
    def materialize(_):
        pytest.fail('zipfile constructed its central directory before the bounded scan')
    monkeypatch.setattr(ZipFile, '_RealGetContents', materialize)
    with pytest.raises(DataError, match='资源内容无效'):
        deployment_pack.deployment_pack(path)
    path.unlink()


def test_lazy_pack_tables_are_charged_until_the_pack_owner_is_released(tmp_path, monkeypatch):
    # Charge only this archive, independent of finalizers from unrelated resource loads.
    cache = WeightedCache(256 * MiB, peak_limit=768 * MiB)
    for module in (deployment_pack, stage_simulator):
        monkeypatch.setattr(module, 'resource_cache', cache)
    path = tmp_path / 'input.zip'
    with ZipFile(path, 'w') as archive:
        archive.writestr('manifest.json', json.dumps({'sample': list(range(400))}))
    baseline = cache.stats()['reserved']
    live = stage_simulator.simulator_pack(path)
    descriptor = live.archive
    archive_weight = cache.stats()['reserved'] - baseline
    assert archive_weight > 0
    parsed = live.manifest
    assert parsed['sample'][-1] == 399
    assert cache.stats()['reserved'] >= baseline + archive_weight + deep_size(parsed)
    stage_simulator._open_pack.cache_clear()
    assert descriptor.fp is not None
    assert live.manifest is parsed
    del parsed, live
    gc.collect()
    assert descriptor.fp is None
    assert cache.stats()['reserved'] <= baseline


@pytest.mark.parametrize(('opener', 'member'), [
    (deployment_pack.deployment_pack, 'operators.json'),
    (stage_simulator.simulator_pack, 'manifest.json'),
])
def test_replaced_pack_paths_get_separate_versions_and_the_old_reader_remains_valid(tmp_path, opener, member):
    first, second = (tmp_path / filename for filename in ('pack.zip', 'new.zip'))
    for path, value in ((first, 'first'), (second, 'second')):
        with ZipFile(path, 'w') as output:
            output.writestr(member, value)
    pack = opener(first)
    assert pack.read(member) == b'first'
    active = True
    # Windows may deny a rename even when every live reader is read-only.
    try:
        first.rename(first.with_suffix('.saved'))
    except PermissionError:
        pack.archive.close()
        active = False
        first.rename(first.with_suffix('.saved'))
    second.rename(first)
    other = opener(first)
    try:
        assert other is not pack
        assert other.read(member) == b'second'
        if active:
            assert pack.read(member) == b'first'
    finally:
        pack.archive.close()
        other.archive.close()
        opener.__globals__['_open' if member == 'operators.json' else '_open_pack'].cache_clear()
