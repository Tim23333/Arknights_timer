import json
import struct
from pathlib import Path

import pytest

from extract_tables import extract_tables
from tools import game_data
from tools.game_update.metadata import normalize_metadata
from tools.game_update import update
from tools.game_update.update import snapshot_android
from tools.game_update.coroutines import CONTAINERS, LAYOUTS, METHODS, scheduler_coroutines


def bundle(tmp_path, monkeypatch):
    root = tmp_path / 'bundle'
    root.mkdir()
    (root / 'manifest.json').write_text('{"schema_version":1}', encoding='utf-8')
    monkeypatch.setenv(game_data.ENV_NAME, str(root))
    return root


def write_catalog_set(root, marker):
    names = ('garrison', 'garrison_enemy_power', 'garrison_operations', 'garrison_shop_images')
    paths = [root / 'catalogs' / f'{name}.json' for name in names]
    for path in paths:
        update.write_json(path, {'source': marker})
    update.write_json(root / 'manifest.json', {
        'schema_version': 1,
        'files': {path.relative_to(root).as_posix(): {'sha256': game_data.sha256_file(path)}
                  for path in paths},
    })
    return paths


def test_update_publishes_previous_garrison_catalogs_with_their_hashes(tmp_path, monkeypatch):
    repo = tmp_path
    game, output = repo / 'client', repo / 'output'
    catalogs = write_catalog_set(output, 'previous')
    write_catalog_set(repo / 'game_data', 'bundled')

    cli = repo / 'AssetStudio-ArknightsStudio/AssetStudioCLI/bin/Release/net8.0/ArknightsStudioCLI.exe'
    fields = repo / 'fields.cs'
    for path in (cli, fields, repo / 'Ark_data/Il2CppDumper.exe', game / 'GameAssembly.dll',
                 game / 'Arknights_Data/il2cpp_data/Metadata/global-metadata.dat'):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (game / 'Arknights_Data/StreamingAssets/AB/Windows/anon').mkdir(parents=True)

    def extract(sources, destination):
        destination.mkdir()
        (destination / 'hotupdate_meta_table.bin').touch()
        return {}

    def parse(command, log):
        if '--out-dir' in command:
            destination = Path(command[command.index('--out-dir') + 1])
            for name in ('characters', 'skills', 'enemy_database', 'stage_enemy_usage'):
                update.write_json(destination / f'{name}.json', {})
        elif '--out' in command:
            update.write_json(Path(command[command.index('--out') + 1]), {
                key: {'one': {'anims': [1]}} for key in ('characters', 'enemies')
            })

    monkeypatch.setattr(update, 'REPO_ROOT', repo)
    monkeypatch.setattr(update, 'dump_pc', lambda *args: (fields, {}))
    monkeypatch.setattr(update, 'snapshot_android', lambda *args: (fields, {'version': 'test'}))
    monkeypatch.setattr(update, 'build_table_schema', lambda path: {})
    monkeypatch.setattr(update, 'extract_tables', extract)
    monkeypatch.setattr(update, 'run', parse)
    monkeypatch.setattr(update, 'profile', lambda _, platform, source, **kw: {'platform': platform})
    monkeypatch.setattr('tools.deploy_tracker.char_names.build_char_names', lambda path: {})
    monkeypatch.setattr('tools.enemy_health.enemy_db.parse_handbook', lambda path: {})

    work = repo / '.cache/update'
    update.main(['--game', str(game), '--output', str(output), '--work', str(work), '--reuse-extracted'])
    manifest = game_data.manifest(output)
    for path in catalogs:
        assert json.loads(path.read_text(encoding='utf-8')) == {'source': 'previous'}
        assert manifest['files'][path.relative_to(output).as_posix()]['sha256'] == game_data.sha256_file(path)
    assert game_data.validate_bundle(output) == []


def test_garrison_update_seeds_a_fresh_bundle_but_rejects_corrupt_previous_data(tmp_path, monkeypatch):
    previous, stage = tmp_path / 'previous', tmp_path / 'stage'
    (stage / 'catalogs').mkdir(parents=True)
    bundled = write_catalog_set(tmp_path / 'game_data', 'bundled')
    monkeypatch.setattr(update, 'REPO_ROOT', tmp_path)

    update.preserve_garrison_catalogs(previous, stage)
    assert {path.name for path in (stage / 'catalogs').iterdir()} == {path.name for path in bundled}
    paths = write_catalog_set(previous, 'previous')
    paths[0].write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='Invalid garrison catalog hash'):
        update.preserve_garrison_catalogs(previous, stage)


def test_hot_layer_overrides_hash_and_timestamp(tmp_path):
    sources = [tmp_path / 'base', tmp_path / 'hot']
    for directory, table_id, tag in zip(sources, ('character_tableaaaa', 'character_tablebbbb'), (b'old', b'new')):
        directory.mkdir()
        name = table_id.encode()
        (directory / 'table.dat').write_bytes(struct.pack('<I', len(name)) + name + tag)
    output = tmp_path / 'tables'
    rows = extract_tables(sources, output)
    assert [p.name for p in output.iterdir()] == ['character_table.bin']
    assert (output / 'character_table.bin').read_bytes().endswith(b'new')
    assert rows['character_table']['table_id'] == 'character_tablebbbb'


def test_invalid_extraction_preserves_previous_output(tmp_path):
    output = tmp_path / 'tables'
    output.mkdir()
    old = output / 'character_table.bin'
    old.write_bytes(b'previous data')
    with pytest.raises(ValueError, match='preserved'):
        extract_tables([tmp_path / 'missing'], output)
    assert old.read_bytes() == b'previous data'


def test_incomplete_bundle_never_falls_back_to_old_table(tmp_path, monkeypatch):
    bundle(tmp_path, monkeypatch)
    old = tmp_path / 'legacy'
    old.mkdir()
    (old / 'character_tableaaaa.bin').write_bytes(b'old')
    with pytest.raises(FileNotFoundError):
        game_data.table_path('character_table', old)


def test_catalog_overrides_and_fingerprint(tmp_path, monkeypatch):
    root = bundle(tmp_path, monkeypatch)
    (root / 'catalogs').mkdir()
    (root / 'overrides').mkdir()
    (root / 'catalogs/char_names.json').write_text('{"a":"original","b":"kept"}')
    before = game_data.fingerprint()
    (root / 'overrides/char_names.json').write_text('{"a":"edited"}')
    assert game_data.load_catalog('char_names') == {'a': 'edited', 'b': 'kept'}
    assert game_data.fingerprint() != before


def test_offset_platform_cannot_be_changed_by_override(tmp_path, monkeypatch):
    root = bundle(tmp_path, monkeypatch)
    (root / 'offsets').mkdir()
    (root / 'overrides').mkdir()
    (root / 'offsets/android_arm64.json').write_text('{"platform":"android_arm64"}')
    (root / 'overrides/android_arm64.json').write_text('{"platform":"pc_x64"}')
    with pytest.raises(ValueError, match='cannot change platform'):
        game_data.load_offsets('android_arm64')


def test_emulator_snapshot_rejects_phone_before_any_adb_call(tmp_path):
    with pytest.raises(ValueError, match='local emulator'):
        snapshot_android(tmp_path, 'physical-device-serial')


def test_extended_metadata_removes_only_extra_record_field(tmp_path):
    header = [0] * 68
    header[:2] = [0xFAB11BAF, 29]
    header[2], header[6], header[7] = 272, 272, 4
    header[40], header[41] = 276, 92
    header[42], header[43] = 368, 8
    record = bytearray(range(92))
    struct.pack_into('<2I', record, 0, 0, 0)
    struct.pack_into('<I', record, 88, 0x02000001)
    source = tmp_path / 'source.dat'
    source.write_bytes(struct.pack('<68I', *header) + b'A\0\0\0' + record + b'after123')
    output = tmp_path / 'normalized.dat'
    info = normalize_metadata(source, output)
    result = output.read_bytes()
    assert info['normalized']
    assert result[276:364] == record[:64] + record[68:]
    assert struct.unpack_from('<I', result, 42 * 4)[0] == 364
    assert result[364:] == b'after123'
    assert source.read_bytes()[276:368] == record


def coroutine_fixture():
    return {('', f'{CONTAINERS[role]}.<{method}>d__{119 + index * 2}'):
            dict(LAYOUTS[role]) for index, (role, method) in enumerate(METHODS.items())}


def test_scheduler_suffixes_are_version_data_but_layout_remains_verified():
    classes = coroutine_fixture()
    assert scheduler_coroutines(classes) == {
        'root': '<_DoSchedule>d__119', 'wave': '<_DealWave>d__121',
        'fragment': '<_DealFragment>d__123',
        'pre_delay': '<WaitForPredelay>d__125', 'post_delay': '<WaitForPostDelay>d__127',
        'actions': '<ExecuteActionQueue>d__129',
    }


@pytest.mark.parametrize('role', tuple(METHODS))
def test_scheduler_layout_change_is_rejected_even_with_matching_method_name(role):
    classes = coroutine_fixture()
    key = next(key for key in classes if f'<{METHODS[role]}>' in key[1])
    owner_field = 'wave' if role in ('pre_delay', 'post_delay') else '<>4__this'
    classes[key][owner_field] += 8
    with pytest.raises(ValueError, match='Unsupported scheduler'):
        scheduler_coroutines(classes)


def test_missing_or_ambiguous_scheduler_iterator_is_rejected():
    classes = coroutine_fixture()
    root = next(key for key in classes if '<_DoSchedule>' in key[1])
    classes[('', 'Scheduler.<_DoSchedule>d__999')] = classes[root]
    with pytest.raises(ValueError, match='found 2'):
        scheduler_coroutines(classes)
    del classes[root]
    del classes[('', 'Scheduler.<_DoSchedule>d__999')]
    with pytest.raises(ValueError, match='found 0'):
        scheduler_coroutines(classes)
