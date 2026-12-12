"""Build and validate the current replaceable game_data bundle.

python -m tools.game_update.update --game "E:\\...\\Arknights"
The Android target is explicitly restricted to a local emulator serial.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from uuid import uuid4
import zipfile

from extract_tables import TABLE_PREFIXES, extract_tables
from tools.game_data import REPO_ROOT, sha256_file, validate_bundle
from tools.game_update.metadata import normalize_metadata
from tools.game_update.android_fields import decode_metadata, extract_fields
from tools.game_update.coroutines import scheduler_coroutines
from tools.game_update.garrison import build_garrison_catalogs
from tools.game_update.resources import official_windows_version, prepare_windows_resources
from tools.game_update.table_schema import build_table_schema
from core.emulator.enemy_health.update_from_unpack import build_offsets, parse_dump


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def replace_bundle(stage: Path, output: Path) -> None:
    """Switch directories after the candidate passes validation."""
    previous = output.with_name(f'.{output.name}-rollback-{uuid4().hex}')
    if output.exists():
        output.replace(previous)
    try:
        stage.replace(output)
    except Exception:
        if previous.exists():
            previous.replace(output)
        raise
    if previous.exists():
        if (previous.resolve().parent != output.parent or previous.is_symlink()
                or getattr(previous, 'is_junction', lambda: False)()):
            raise ValueError(f'Unexpected rollback directory: {previous}')
        shutil.rmtree(previous)


def run(command, log: Path, *, env=None):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w', encoding='utf-8') as stream:
        result = subprocess.run([str(item) for item in command], cwd=REPO_ROOT,
                                stdout=stream, stderr=subprocess.STDOUT, env=env,
                                creationflags=0x08000000 if os.name == 'nt' else 0)
    if result.returncode:
        tail = log.read_text(encoding='utf-8', errors='replace').splitlines()[-12:]
        raise RuntimeError(f'Command failed ({result.returncode}): {log.name}\n' + '\n'.join(tail))


def dump_pc(game: Path, work: Path, *, full=False) -> tuple[Path, dict]:
    tool_dir = work / 'toolchain'
    tool_dir.mkdir(parents=True, exist_ok=True)
    tool = tool_dir / 'Il2CppDumper.exe'
    shutil.copy2(REPO_ROOT / 'Ark_data' / 'Il2CppDumper.exe', tool)
    config = json.loads((REPO_ROOT / 'Ark_data' / 'config.json').read_text(encoding='utf-8'))
    config.update(RequireAnyKey=False, GenerateDummyDll=full, GenerateStruct=full,
                  ForceIl2CppVersion=False)
    write_json(tool_dir / 'config.json', config)
    source = game / 'Arknights_Data/il2cpp_data/Metadata/global-metadata.dat'
    metadata = normalize_metadata(source, work / 'metadata_standard.dat')
    output = work / 'pc_dump'
    output.mkdir()
    log = work / 'il2cpp.log'
    env = os.environ.copy()
    env['PATH'] = str(game) + os.pathsep + env.get('PATH', '')
    run([tool, game / 'GameAssembly.dll', metadata['path'], output], log, env=env)
    text = log.read_text(encoding='utf-8', errors='replace')
    if 'Done!' not in text or 'Some errors in dumping' in text or 'An error occurred' in text:
        raise RuntimeError(f'IL2CPP extraction incomplete; see {log}')
    if full and not all((output / name).exists() for name in ('il2cpp.h', 'script.json', 'stringliteral.json', 'DummyDll')):
        raise RuntimeError(f'Incomplete full IL2CPP output; see {log}')
    return output / 'dump.cs', metadata


def verify_ark_data(game: Path, client_version: str) -> dict:
    root = REPO_ROOT / 'Ark_data'
    data = json.loads((root / 'manifest.json').read_bytes())
    if data['client_version'] != client_version:
        raise ValueError('Refresh Ark_data for the current PC client first')
    for name in ('GameAssembly.dll', 'Arknights_Data/il2cpp_data/Metadata/global-metadata.dat',
                 'Arknights_Data/globalgamemanagers'):
        if sha256_file(game / name) != data['source_sha256'][name]:
            raise ValueError(f'Installed PC client differs from Ark_data: {name}')
    if sha256_file(root / 'dump.cs') != data['files']['dump.cs']['sha256']:
        raise ValueError('Ark_data dump hash differs from manifest')
    return data


def snapshot_android(work: Path, serial: str) -> tuple[Path, dict]:
    # Never fall back to adb's default target (which may be a connected phone).
    if not (serial.startswith('127.0.0.1:') or serial.startswith('emulator-')):
        raise ValueError('Android extraction requires an explicit local emulator serial')
    from core.emulator.enemy_health.memcore import MemCore, find_mumu_adb
    adb = find_mumu_adb()
    if not adb:
        raise FileNotFoundError('MuMu ADB not found')
    if ':' in serial:
        subprocess.run([adb, 'connect', serial], capture_output=True, check=True)
    def command(*args):
        result = subprocess.run([adb, '-s', serial, *args], capture_output=True, check=True)
        return result.stdout.decode('utf-8', errors='replace').strip()
    version_text = command('shell', 'dumpsys', 'package', 'com.hypergryph.arknights')
    import re
    version = re.search(r'versionName=(\S+)', version_text).group(1)
    version_code = int(re.search(r'versionCode=(\d+)', version_text).group(1))
    remote = command('shell', 'pm', 'path', 'com.hypergryph.arknights').splitlines()[0]
    if not remote.startswith('package:'):
        raise ValueError('Invalid emulator APK path')
    root = work / 'mumu_android'
    root.mkdir(parents=True, exist_ok=True)
    apk = root / 'base.apk'
    apk_state = {'serial': serial, 'version': version, 'version_code': version_code,
                 'package_path': remote.removeprefix('package:')}
    state_file = root / 'apk_source.json'
    saved = json.loads(state_file.read_text(encoding='utf-8')) if state_file.is_file() else None
    if not apk.is_file() or saved != apk_state:
        print(f'Pull emulator APK {version} from {serial}', flush=True)
        run([adb, '-s', serial, 'pull', apk_state['package_path'], apk], root / 'pull.log')
        write_json(state_file, apk_state)
    with zipfile.ZipFile(apk) as archive:
        for name in ('lib/arm64-v8a/libil2cpp.so',
                     'assets/bin/Data/Managed/Metadata/global-metadata.dat'):
            with archive.open(name) as source, (root / Path(name).name).open('wb') as target:
                shutil.copyfileobj(source, target, length=4 * 1024 * 1024)
    transform = decode_metadata(root / 'global-metadata.dat', root / 'metadata_decoded.dat')
    apk_sha256 = sha256_file(apk)
    mc = MemCore(adb_path=adb, adb_serial=serial)
    try:
        mc.connect()
        if mc.package != 'com.hypergryph.arknights' or not mc.process_apk_matches(apk_sha256):
            raise ValueError('Running Android process does not match the source APK')
        maps = mc.shell(f'cat /proc/{mc.pid}/maps')
        biases = [int(row.split()[0].split('-')[0], 16)
                  for row in maps.splitlines()
                  if row.split()[-1].endswith('/libil2cpp.so')
                  and int(row.split()[2], 16) == 0]
        errors = []
        for bias in reversed(biases):
            try:
                proof = extract_fields(root / 'libil2cpp.so', Path(transform['path']),
                                       root / 'fields.cs', read_memory=mc.read, load_bias=bias)
                _, _, missing, fatal = build_offsets(root / 'fields.cs')
                if fatal:
                    raise ValueError(f'Missing critical fields: {fatal}')
                break
            except Exception as exc:
                errors.append(str(exc))
        else:
            raise RuntimeError(f'No validated live emulator field table: {errors}')
    finally:
        mc.close()
    info = {**apk_state, 'platform': 'android_arm64', 'metadata_transform': transform,
            'field_extraction': proof, 'missing_optional_fields': missing,
            'apk_sha256': apk_sha256,
            'binary_sha256': sha256_file(root / 'libil2cpp.so'),
            'metadata_sha256': sha256_file(root / 'global-metadata.dat')}
    return root / 'fields.cs', info


def _pc_preview_fields(raw: dict) -> dict:
    """Build flattened field offsets from verified member and inline struct offsets."""
    result = {}
    mode = raw.get(('', 'GameModeFactory.RoguelikeGameMode'), {})
    inputs = raw.get(('Torappu.Battle.Roguelike', 'RoguelikeInput'), {})
    meta = raw.get(('Torappu.Battle', 'BattleRoguelikeMeta'), {})
    inout = raw.get(('Torappu.Battle', 'BattleInOut'), {})
    parameters = raw.get(('', 'BattleInOut.InParams'), {})
    attributes = raw.get(('Torappu', 'AttributesData'), {})
    if 'massLevel' in attributes:
        result['PcPreviewStaticFields'] = {'MASS_LEVEL': hex(attributes['massLevel'])}
    if 'm_input' in mode:
        result['PcRoguelikeGameModeFields'] = {'INPUT': hex(mode['m_input'])}
    if {'relicBuffs', 'meta'} <= inputs.keys() and 'topicId' in meta:
        result['PcRoguelikeInputFields'] = {
            'RELIC_BUFFS': hex(inputs['relicBuffs']), 'TOPIC_ID': hex(inputs['meta'] + meta['topicId'])}
    if '<input>k__BackingField' in inout and {'levelData', 'difficulty'} <= parameters.keys():
        offset = inout['<input>k__BackingField']
        result['PcBattleInOutFields'] = {
            'INPUT_LEVEL': hex(offset + parameters['levelData']),
            'INPUT_DIFFICULTY': hex(offset + parameters['difficulty'])}
    return result


def profile(dump: Path, platform: str, source: dict, *, defaults=None):
    classes, enums, missing, fatal = build_offsets(dump)
    if fatal:
        raise ValueError(f'{platform}: missing critical fields: {fatal}')
    raw, _ = parse_dump(dump)
    complete = {name: dict(values) for name, values in (defaults or {}).items()
                if name not in enums}
    if platform == 'pc_x64':
        for name in ('PcRoguelikeGameModeFields', 'PcRoguelikeInputFields', 'PcBattleInOutFields',
                     'PcPreviewStaticFields'):
            complete.pop(name, None)
        classes.update(_pc_preview_fields(raw))
    for name, fields in classes.items():
        complete.setdefault(name, {}).update(fields)
    bc = raw.get(('Torappu.Battle', 'BattleController'), {})
    logger = raw.get(('Torappu.Battle', 'BattleLogger'), {})
    runtime = {
        'rng': {'KLASS_NAME': '0x10', 'KLASS_NAMESPAZE': '0x18',
                'KLASS_STATIC_FIELDS': '0xB8', 'BC_STATIC_IMP': hex(bc['s_randomImp']),
                'BC_STATIC_TRIVIAL': hex(bc['s_randomTrivial'])},
        'deploy': {'LOGGER_CONTROLLER': hex(logger['m_controller']),
                   'LOGGER_LOGS': hex(logger['m_logs']), 'LOGGER_SQUAD': hex(logger['m_squad'])},
        'stage_global': {'coroutine_types': scheduler_coroutines(raw)},
    }
    return {'schema_version': 1, 'platform': platform,
            'source': f'reference/{platform}/dump.cs', 'source_sha256': sha256_file(dump),
            'generated_at': datetime.now(timezone.utc).isoformat(), 'classes': complete,
            'enums': enums, 'runtime': runtime, 'source_info': source,
            'validation': {'critical_fields_present': True, 'generated_structure_count': len(classes),
                           'missing_optional_fields': missing,
                           'inherited_layouts': sorted(set(complete) - set(classes)),
                           'live_field_table': platform == 'android_arm64'}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game', type=Path, default=Path(r'E:\Hypergryph Launcher\games\Arknights'))
    parser.add_argument('--output', type=Path, default=REPO_ROOT / 'game_data')
    parser.add_argument('--work', type=Path, default=REPO_ROOT / '.cache/game_update')
    parser.add_argument('--android-serial', default='127.0.0.1:16384')
    args = parser.parse_args(argv)
    if args.output.is_symlink() or getattr(args.output, 'is_junction', lambda: False)():
        raise ValueError('Refusing to replace a linked game_data directory')
    game, work_root, output = args.game.resolve(), args.work.resolve(), args.output.resolve()
    if not work_root.is_relative_to(REPO_ROOT / '.cache'):
        raise ValueError('Update work directory must stay inside project .cache')
    work_root.mkdir(parents=True, exist_ok=True)
    if (output in (REPO_ROOT, game, work_root) or output.is_relative_to(work_root)
            or work_root.is_relative_to(output) or output.is_relative_to(game)):
        raise ValueError('Invalid bundle output directory')
    if output.exists() and not (output / 'manifest.json').is_file():
        raise ValueError('Refusing to replace a directory without a game_data manifest')
    with tempfile.TemporaryDirectory(prefix='run-', dir=work_root) as scratch:
        build_bundle(game, Path(scratch), output, args.android_serial)


def build_bundle(game: Path, work: Path, output: Path, serial: str):
    version = official_windows_version()
    ark_data = verify_ark_data(game, version['clientVersion'])
    cli = REPO_ROOT / 'AssetStudio-ArknightsStudio/AssetStudioCLI/bin/Release/net8.0/ArknightsStudioCLI.exe'
    if not cli.is_file():
        raise FileNotFoundError(cli)
    print('[1/7] Extract base and hot tables from cache copies', flush=True)
    resource_sources = prepare_windows_resources(game, work, version)
    for name in ('base', 'hot'):
        target = work / 'inputs' / name / 'anon'
        if target.is_dir():
            run([cli, target, '-t', 'textAsset', '-m', 'exportRaw', '-g', 'none',
                 '-o', work / f'raw_{name}', '--log-level', 'warning'], work / f'assets_{name}.log')
    print('[2/7] Extract PC and emulator-specific structure sources', flush=True)
    pc_dump, pc_transform = dump_pc(game, work)
    if sha256_file(pc_dump) != ark_data['files']['dump.cs']['sha256']:
        raise ValueError('Fresh PC dump differs from the verified Ark_data dump')
    android_dump, android_source = snapshot_android(work, serial)
    if android_source['version'] != version['clientVersion']:
        raise ValueError(f'Android client {android_source["version"]} differs from Windows {version["clientVersion"]}')
    print('[3/7] Build merged catalogs', flush=True)
    with tempfile.TemporaryDirectory(prefix='stage-', dir=work) as stage_name:
        stage = Path(stage_name)
        catalogs = stage / 'catalogs'
        tables = stage / 'tables'
        sources = extract_tables([work / 'raw_base', work / 'raw_hot'], tables)
        missing_tables = set(TABLE_PREFIXES) - {'battle_misc_table'} - sources.keys()
        if missing_tables:
            raise ValueError(f'Incomplete resource tables: {sorted(missing_tables)}')
        schema = stage / 'schemas/table_fields.json'
        write_json(schema, build_table_schema(pc_dump))
        for side in ('character', 'enemy'):
            run([sys.executable, REPO_ROOT / f'ark_parser/{side}/extract_{side}_data.py',
                 '--tables-dir', tables, '--out-dir', catalogs, '--schema', schema],
                work / f'parse_{side}.log')
        from core.emulator.deploy_tracker.char_names import build_char_names
        from core.emulator.enemy_health.enemy_db import parse_handbook
        write_json(catalogs / 'char_names.json', build_char_names(str(tables / 'character_table.bin')))
        write_json(catalogs / 'enemy_names.json', parse_handbook(str(tables / 'enemy_handbook_table.bin')))
        garrison_catalogs, garrison = build_garrison_catalogs(
            tables, catalogs, pc_dump, version['resVersion'], int(datetime.now(timezone.utc).timestamp()))
        for name, data in garrison_catalogs.items():
            write_json(catalogs / f'{name}.json', data)
        garrison['catalogs'] = sorted(f'catalogs/{name}.json' for name in garrison_catalogs)
        print('[4/7] Extract current animation and ability data', flush=True)
        effect_inputs = work / 'effect_inputs'
        run([cli, effect_inputs, '-t', 'textAsset,monoBehaviour', '-m', 'exportRaw',
             '-g', 'filename', '-o', work / 'effect_raw', '--log-level', 'warning'],
            work / 'effects_assets.log')
        run([sys.executable, REPO_ROOT / 'ark_parser/extract_effect_frames.py',
             '--assets-root', effect_inputs, '--catalogs-dir', catalogs,
             '--out', catalogs / 'effect_frames.json'], work / 'effect_frames.log')
        effects = json.loads((catalogs / 'effect_frames.json').read_text(encoding='utf-8'))
        for category in ('characters', 'enemies'):
            if not any(row.get('anims') for row in effects.get(category, {}).values()):
                raise ValueError(f'No {category} animation events extracted')
        print('[5/7] Write separate Android and PC profiles', flush=True)
        from core.emulator.enemy_health.game_structs import DECLARED_LAYOUT_DEFAULTS
        for platform, dump, info, baseline in (
                ('pc_x64', pc_dump, {'version': version['clientVersion'], 'metadata_transform': pc_transform,
                                    'binary_sha256': sha256_file(game / 'GameAssembly.dll'),
                                    'metadata_sha256': sha256_file(game / 'Arknights_Data/il2cpp_data/Metadata/global-metadata.dat')}, None),
                ('android_arm64', android_dump, android_source, DECLARED_LAYOUT_DEFAULTS)):
            destination = stage / 'reference' / platform / 'dump.cs'
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dump, destination)
            write_json(stage / 'offsets' / f'{platform}.json', profile(destination, platform, info, defaults=baseline))
        approved_override = REPO_ROOT / 'game_data/overrides/android_arm64.json'
        if approved_override.is_file():
            patch = json.loads(approved_override.read_bytes())
            bindings = patch.get('runtime', {}).get('stage_global', {}).get('counter_bindings', {})
            if bindings and all(bindings.get(key) == android_source[key] for key in ('binary_sha256', 'metadata_sha256')):
                write_json(stage / 'overrides/android_arm64.json',
                           {'runtime': {'stage_global': {'counter_bindings': bindings}}})
        guide = REPO_ROOT / 'docs/game_data.md'
        if guide.is_file():
            shutil.copy2(guide, stage / 'README.md')
        report = {'counts': {}, 'catalog_changes': {}, 'offset_changes': [], 'garrison': garrison}
        for name in ('characters', 'skills', 'enemy_database', 'stage_enemy_usage'):
            current = json.loads((catalogs / f'{name}.json').read_text(encoding='utf-8'))
            report['counts'][name] = len(current)
            previous_catalog = output / 'catalogs' / f'{name}.json'
            if previous_catalog.is_file():
                previous_rows = json.loads(previous_catalog.read_text(encoding='utf-8'))
                report['catalog_changes'][name] = {
                    'added': sorted(set(current) - set(previous_rows)),
                    'removed': sorted(set(previous_rows) - set(current))}
        previous_offsets = output / 'offsets' / 'android_arm64.json'
        if previous_offsets.is_file():
            old = json.loads(previous_offsets.read_text(encoding='utf-8'))['classes']
            new = json.loads((stage / 'offsets/android_arm64.json').read_text(encoding='utf-8'))['classes']
            for cls, fields in old.items():
                for field, value in fields.items():
                    replacement = new.get(cls, {}).get(field)
                    if replacement is not None and int(str(value), 0) != int(str(replacement), 0):
                        report['offset_changes'].append({'class': cls, 'field': field,
                                                         'before': value, 'after': replacement})
        report['source_validation'] = {'android_emulator': serial,
                                       'android_version': android_source['version'],
                                       'live_field_table': True}
        write_json(stage / 'update_report.json', report)
        print('[6/7] Hash and validate bundle', flush=True)
        files = {str(path.relative_to(stage)).replace('\\', '/'): {'sha256': sha256_file(path), 'size': path.stat().st_size}
                 for path in sorted(stage.rglob('*')) if path.is_file()}
        inputs = {name: info['sha256'] for name, info in files.items()
                  if name.startswith(('tables/', 'catalogs/', 'schemas/', 'reference/', 'overrides/'))}
        inputs['android_apk'] = android_source['apk_sha256']
        identity = sha256(json.dumps({'resources': resource_sources, 'files': inputs},
                                     sort_keys=True).encode()).hexdigest()[:12]
        metadata = {'schema_version': 1, 'data_version': datetime.now().strftime('%Y-%m-%d') + '-' + identity,
                    'generated_at': datetime.now(timezone.utc).isoformat(), 'runtime_platform': 'android_arm64',
                    'android_game_version': android_source['version'], 'emulator_serial': serial,
                    'pc_game_version': version['clientVersion'], 'resource_data_version': version['resVersion'],
                    'resource_sources': resource_sources, 'garrison': garrison,
                    'pc_game_path': str(game), 'files': files, 'tables': sources,
                    'tools': {'il2cpp_dumper_sha256': sha256_file(REPO_ROOT / 'Ark_data/Il2CppDumper.exe'),
                              'asset_studio_sha256': sha256_file(cli)}}
        for row in metadata['tables'].values():
            row['source_layer'] = 'hot' if Path(row['source']).parent.name == 'raw_hot' else 'base'
            row['source'] = f"{row['source_layer']}/{Path(row['source']).name}"
        write_json(stage / 'manifest.json', metadata)
        errors = validate_bundle(stage)
        if errors:
            raise ValueError(errors)
        if official_windows_version() != version:
            raise ValueError('Official Windows version changed during the update')
        if not garrison['starts_at'] <= int(datetime.now(timezone.utc).timestamp()) <= garrison['ends_at']:
            raise ValueError('Official garrison season changed during the update')
        print('[7/7] Replace game_data with the complete candidate', flush=True)
        replace_bundle(stage, output)
    print(f'Updated {output}; data version {metadata["data_version"]}; Android {android_source["version"]}', flush=True)


if __name__ == '__main__':
    main()
