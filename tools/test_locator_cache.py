"""Offline regression tests for simulator address-cache persistence."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.storage_paths import data_root
from tools import locator_cache
from core.emulator.ak_live_rng import rng_service
from core.emulator.enemy_health import enemy_reader


def _enemy_reader(path, *, device='device-a'):
    memory = SimpleNamespace(pid=42, process_instance=('test-boot', 120),
                             package='com.example.game', adb_serial=device)
    reader = enemy_reader.EnemyReader(cache_file=path, mc=memory, log=lambda _message: None)
    reader._load_handbook_codes = lambda: None
    reader._load_spawn_plan = lambda: None
    reader._prefill = lambda: None
    reader._read_live_enemy_list = lambda _address: [0x7000]
    return reader


def _scan_enemy(reader):
    reader.list_addr = 0x1000
    reader.items_addr = 0x2000
    reader.bc_addr = 0x3000
    reader.enemy_addrs = [0x6000]
    return True


def test_locator_cache_defaults_use_program_data_root():
    assert Path(enemy_reader.CACHE_FILE) == data_root() / 'cache' / 'enemy_cache.json'
    assert Path(rng_service.CACHE_FILE) == data_root() / 'cache' / 'ak_rng_cache.json'


def test_enemy_cache_hit_still_validates_live_chain_and_refreshes_enemies(tmp_path):
    path = tmp_path / 'custom' / 'enemy.json'
    writer = _enemy_reader(path)
    writer._bootstrap_via_battle_controller = lambda: _scan_enemy(writer)
    assert writer.bootstrap(force=True)
    assert json.loads(path.read_text(encoding='utf-8'))['payload']['enemies'] == [0x6000]

    reader = _enemy_reader(path)
    validations = []
    reader._validate_chain = lambda: validations.append(reader.list_addr) or True
    reader._bootstrap_via_battle_controller = lambda: pytest.fail('cached chain must skip the scan')
    assert reader.bootstrap()
    assert validations == [0x1000]
    assert reader.enemy_addrs == [0x7000]


def test_enemy_cache_rejects_changed_device_and_invalid_payload(tmp_path):
    path = tmp_path / 'enemy.json'
    writer = _enemy_reader(path)
    writer._bootstrap_via_battle_controller = lambda: _scan_enemy(writer)
    assert writer.bootstrap()

    def expect_rescan(reader):
        reader._validate_chain = lambda: pytest.fail('unverified data must not reach live validation')
        reader._bootstrap_via_battle_controller = lambda: _scan_enemy(reader)
        assert reader.bootstrap()

    expect_rescan(_enemy_reader(path, device='device-b'))
    invalid = json.loads(path.read_text(encoding='utf-8'))
    invalid['payload']['list'] = True
    path.write_text(json.dumps(invalid), encoding='utf-8')
    expect_rescan(_enemy_reader(path, device='device-b'))


def test_enemy_bootstrap_ignores_unwritable_cache(tmp_path):
    occupied = tmp_path / 'occupied'
    occupied.mkdir()
    reader = _enemy_reader(occupied)
    reader._bootstrap_via_battle_controller = lambda: _scan_enemy(reader)
    assert reader.bootstrap()


def test_rejected_enemy_locator_hint_is_not_used_by_fresh_scan(tmp_path):
    path = tmp_path / 'enemy.json'
    writer = _enemy_reader(path)
    writer._bootstrap_via_battle_controller = lambda: _scan_enemy(writer)
    assert writer.bootstrap(force=True)

    reader = _enemy_reader(path)
    reader._validate_chain = lambda: False

    def expect_rescan():
        assert reader.list_addr == reader.bc_addr == 0
        return _scan_enemy(reader)

    reader._bootstrap_via_battle_controller = expect_rescan
    assert reader.bootstrap()


def _rng_service(package='com.example.game', device='device-a'):
    memory = SimpleNamespace(pid=42, process_instance=('test-boot', 120),
                             package=package, adb_serial=device)
    return rng_service.RngService(package=package, adb_serial=device,
                                  reader=SimpleNamespace(mc=memory))


def _engine():
    return {'id': 1, 'kind': 'knuth', 'cls': 'Torappu.LegacyRandom', 'obj': 0x5000,
            'array': 0x6000, 'cursor_addr': 0x5010, 'random_obj': 0x5000, 'wrapper': '',
            'label': '关键随机', 'paired': True, 'role': 'imp', 'via': 'static-chain',
            'watch_addr': 0x7000}


def test_rng_cache_reuse_requires_identity_and_live_engine_validation(tmp_path, monkeypatch):
    path = tmp_path / 'custom' / 'rng.json'
    monkeypatch.setattr(rng_service, 'CACHE_FILE', path)
    service = _rng_service()
    service._save_cache([_engine()])

    validations = []
    monkeypatch.setattr(rng_service.memscan, 'validate_engine',
                        lambda reader, engine: validations.append((reader, engine['id'])) or True)
    assert json.loads(path.read_text(encoding='utf-8'))['payload']['engines'] == [_engine()]
    assert service._try_cache() == [{**_engine(), 'via': 'cache'}]
    assert validations == [(service.reader, 1)]
    assert _rng_service(device='device-b')._try_cache() == []
    service.reader.mc.process_instance = ('test-boot', 121)
    assert service._try_cache() == []
    assert validations == [(service.reader, 1)]


def test_rng_oversized_or_legacy_cache_is_a_miss(tmp_path, monkeypatch):
    path = tmp_path / 'rng.json'
    monkeypatch.setattr(rng_service, 'CACHE_FILE', path)
    monkeypatch.setattr(rng_service.memscan, 'validate_engine',
                        lambda *_args: pytest.fail('malformed data must not trigger a read'))
    service = _rng_service()
    for payload in (b'\x80\x04N.', b' ' * (1024 * 1024 + 1)):
        path.write_bytes(payload)
        assert service._try_cache() == []


def test_interrupted_cache_publish_preserves_previous_record(tmp_path, monkeypatch):
    path = tmp_path / 'locator.json'
    locator_cache.write_cache(path, 'enemy', 'scope', {'value': 1})

    def fail_replace(*_args):
        raise PermissionError('test failure after staging')

    monkeypatch.setattr(Path, 'replace', fail_replace)
    with pytest.raises(PermissionError):
        locator_cache.write_cache(path, 'enemy', 'scope', {'value': 2})
    assert locator_cache.read_cache(path, 'enemy', 'scope') == {'value': 1}
    assert list(tmp_path.iterdir()) == [path]
