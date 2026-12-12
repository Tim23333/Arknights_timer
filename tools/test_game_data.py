import json
import struct
from pathlib import Path
from io import BytesIO
from zipfile import ZipFile

import pytest

from extract_tables import extract_tables
from tools import game_data
from tools.game_update.metadata import normalize_metadata
from tools.game_update import update
from tools.game_update import resources
from tools.game_update.garrison import build_garrison_catalogs
from tools.game_update.update import snapshot_android
from tools.game_update.coroutines import CONTAINERS, LAYOUTS, METHODS, scheduler_coroutines


def bundle(tmp_path, monkeypatch):
    root = tmp_path / 'bundle'
    root.mkdir()
    (root / 'manifest.json').write_text('{"schema_version":1}', encoding='utf-8')
    monkeypatch.setenv(game_data.ENV_NAME, str(root))
    return root


def write_catalog_set(root, marker, version='current'):
    names = ('garrison', 'garrison_enemy_power', 'garrison_operations', 'garrison_shop_images')
    paths = [root / 'catalogs' / f'{name}.json' for name in names]
    for path in paths:
        update.write_json(path, {'source': marker})
    update.write_json(root / 'manifest.json', {
        'schema_version': 1,
        'resource_data_version': version,
        'files': {path.relative_to(root).as_posix(): {'sha256': game_data.sha256_file(path)}
                  for path in paths},
    })
    return paths


def test_update_replaces_previous_runtime_with_rebuilt_catalogs(tmp_path, monkeypatch):
    repo = tmp_path
    game, output = repo / 'client', repo / 'output'
    catalogs = write_catalog_set(output, 'previous', 'previous')
    (output / 'retired.bin').touch()
    names = tuple(path.stem for path in write_catalog_set(repo / 'game_data', 'bundled'))
    binding = {'binary_sha256': 'binary', 'metadata_sha256': 'metadata',
               'fields': {'killedEnemies': {'counter': '0x68'}}}
    override = {'runtime': {'stage_global': {'counter_bindings': binding}}}
    relative_override = 'overrides/android_arm64.json'
    update.write_json(repo / 'game_data' / relative_override, override)
    update.write_json(output / relative_override, {'classes': {'old': {}}})

    cli = repo / 'AssetStudio-ArknightsStudio/AssetStudioCLI/bin/Release/net8.0/ArknightsStudioCLI.exe'
    fields = repo / 'fields.cs'
    for path in (cli, fields, repo / 'Ark_data/Il2CppDumper.exe', game / 'GameAssembly.dll',
                 game / 'Arknights_Data/il2cpp_data/Metadata/global-metadata.dat'):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (game / 'Arknights_Data/StreamingAssets/AB/Windows/anon').mkdir(parents=True)

    def extract(sources, destination):
        assert all(path.parent.name.startswith('run-') for path in sources)
        destination.mkdir()
        return {name: {'source': str(sources[0] / f'{name}.dat')}
                for name in update.TABLE_PREFIXES}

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
    monkeypatch.setattr(update, 'official_windows_version',
                        lambda: {'clientVersion': 'test', 'resVersion': 'current'})
    monkeypatch.setattr(update, 'verify_ark_data', lambda *args: {
        'files': {'dump.cs': {'sha256': game_data.sha256_file(fields)}}})
    monkeypatch.setattr(update, 'prepare_windows_resources', lambda *args: {})
    monkeypatch.setattr(update, 'dump_pc', lambda *args: (fields, {}))
    monkeypatch.setattr(update, 'snapshot_android', lambda *args: (fields, {
        'version': 'test', 'apk_sha256': 'apk', 'binary_sha256': 'binary', 'metadata_sha256': 'metadata'}))
    monkeypatch.setattr(update, 'build_table_schema', lambda path: {})
    monkeypatch.setattr(update, 'extract_tables', extract)
    monkeypatch.setattr(update, 'run', parse)
    monkeypatch.setattr(update, 'profile', lambda _, platform, source, **kw: {'platform': platform})
    monkeypatch.setattr('core.emulator.deploy_tracker.char_names.build_char_names', lambda path: {})
    monkeypatch.setattr('core.emulator.enemy_health.enemy_db.parse_handbook', lambda path: {})

    work = repo / '.cache/update'
    seen = []

    def generate(tables, generated, dump, version, at):
        assert tables.parent == generated.parent and dump == fields and version == 'current'
        assert generated != output / 'catalogs'
        seen.append(version)
        return {name: {'source': 'official'} for name in names}, {'starts_at': at - 1, 'ends_at': at + 60}

    monkeypatch.setattr(update, 'build_garrison_catalogs', generate)
    update.main(['--game', str(game), '--output', str(output), '--work', str(work)])
    manifest = game_data.manifest(output)
    assert seen == ['current']
    assert manifest['garrison']['catalogs'] == sorted(path.relative_to(output).as_posix() for path in catalogs)
    for path in catalogs:
        assert json.loads(path.read_text(encoding='utf-8')) == {'source': 'official'}
        assert manifest['files'][path.relative_to(output).as_posix()]['sha256'] == game_data.sha256_file(path)
    assert game_data.validate_bundle(output) == []
    assert json.loads((output / relative_override).read_bytes()) == override
    assert not (output / 'retired.bin').exists()
    assert not list(tmp_path.glob('.output-rollback-*'))
    assert not list(work.glob('run-*'))


def test_garrison_catalogs_regenerate_from_the_published_resources():
    root = Path(__file__).resolve().parents[1] / 'game_data'
    manifest = game_data.manifest(root)
    info = manifest['garrison']
    catalogs, source = build_garrison_catalogs(root / 'tables', root / 'catalogs',
        root / 'reference/pc_x64/dump.cs', manifest['resource_data_version'], info['starts_at'])
    assert all(info[key] == value for key, value in source.items())
    for name, data in catalogs.items():
        assert data == json.loads((root / 'catalogs' / f'{name}.json').read_bytes())
    operations = catalogs['garrison_operations']
    for branch in set(operations['modes'].values()):
        chess = operations[branch]
        assert {recipe['material'] for recipe in chess['recipes'].values()} <= set(chess['templates'].values())


def test_windows_sources_use_only_bundles_in_the_current_manifest(tmp_path, monkeypatch):
    game, work = tmp_path / 'game', tmp_path / 'work'
    base = game / 'Arknights_Data/StreamingAssets/AB/Windows'
    hot = game / 'Arknights_Data/PersistentData/Bundles'
    for folder in (base, hot):
        (folder / 'anon').mkdir(parents=True)
    with BytesIO() as stream:
        with ZipFile(stream, 'w') as archive:
            archive.writestr('new.bin', b'updated')
        packaged = stream.getvalue()
    inherited = {'name': 'anon/base.bin', 'hash': 'same', 'abSize': 4}
    changed = {'name': 'anon/new.bin', 'hash': 'new', 'abSize': 7, 'totalSize': len(packaged)}
    removed = {'name': 'anon/removed.bin', 'hash': 'old', 'abSize': 3}
    update.write_json(base / 'hot_update_list.json', {
        'manifestVersion': 'V080', 'versionId': 'base', 'abInfos': [inherited, removed]})
    update.write_json(hot / 'hot_update_list.json', {
        'manifestVersion': 'V080', 'versionId': 'latest', 'abInfos': [inherited, changed]})
    (base / 'anon/base.bin').write_bytes(b'base')
    (base / 'anon/removed.bin').write_bytes(b'old')
    manifest_bytes = (hot / 'hot_update_list.json').read_bytes()
    monkeypatch.setattr(resources, 'download', lambda url: {
        'hot_update_list.json': manifest_bytes, 'anon_new.dat': packaged}[url.rsplit('/', 1)[-1]])

    version = {'resVersion': 'latest'}
    result = resources.prepare_windows_resources(game, work, version)
    assert result['counts']['base_anon'] == result['counts']['hot_anon'] == 1
    assert sorted(p.name for p in (work / 'inputs').rglob('*.bin')) == ['base.bin', 'new.bin']
    assert (work / 'inputs/hot/anon/new.bin').read_bytes() == b'updated'
    with pytest.raises(ValueError, match='expected newer'):
        resources.prepare_windows_resources(game, tmp_path / 'other', {'resVersion': 'newer'})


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


def test_profile_excludes_inherited_values_for_extracted_enums(tmp_path, monkeypatch):
    dump = tmp_path / 'dump.cs'
    dump.touch()
    enums = {'AbnormalCombo': {'NIGHTMARE': 3, 'E_NUM': 4}}
    raw = coroutine_fixture()
    raw['Torappu.Battle', 'BattleController'] = {'s_randomImp': 48, 's_randomTrivial': 56}
    raw['Torappu.Battle', 'BattleLogger'] = {'m_controller': 24, 'm_logs': 32, 'm_squad': 40}
    monkeypatch.setattr(update, 'build_offsets', lambda _: ({}, enums, [], []))
    monkeypatch.setattr(update, 'parse_dump', lambda _: (raw, enums))

    result = update.profile(dump, 'android_arm64', {}, defaults={
        'AbnormalCombo': {'E_NUM': '0x3'}, 'ListInternal': {'ITEMS': '0x10'}})

    assert result['enums'] == enums
    assert result['classes'] == {'ListInternal': {'ITEMS': '0x10'}}
    assert result['validation']['inherited_layouts'] == ['ListInternal']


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
