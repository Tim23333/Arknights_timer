"""Build the offline Tomimi map and playback pack from the pinned GitHub tarball."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import sys
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from PIL import Image


REVISION = 'caef12ff68ec7e4825c258748dda07db3ec9bca3'
SOURCE = 'https://github.com/tanch-p/tomimi-dev'
ROOT = Path(__file__).resolve().parents[1]
MAP_DIRECTORY = 'src/lib/data/stages/ro_stage_data/'
ASSET_MANAGER = 'src/lib/components/StageSimulator/objects/AssetManager.ts'
TRAP_LOOKUP = 'src/lib/data/trap/traps.json'
TABLES = ('src/lib/data/enemy/enemy_database.json', 'src/lib/data/enemy/enemy_skills.json',
          TRAP_LOOKUP, 'src/lib/data/trap/traps_skills.json', 'src/lib/data/term_desc.json')
UI_BADGES = {
    'src/lib/images/is/DLDGPN.webp',
    'src/lib/images/is/enemy_count.webp',
    'src/lib/images/is/icon_profession_token.webp',
    'src/lib/images/is/sprite_cost.webp',
}


def entries(archive: tarfile.TarFile):
    prefix = f'tomimi-dev-{REVISION}/'
    for member in archive:
        if member.isfile() and member.name.startswith(prefix):
            yield member.name.removeprefix(prefix), member


def write(pack: ZipFile, name: str, payload: bytes, compress: bool = True) -> None:
    item = ZipInfo(name)
    item.compress_type = ZIP_DEFLATED if compress else ZIP_STORED
    pack.writestr(item, payload, compresslevel=6 if compress else None)


def enc_json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()


def inspect(source: Path) -> tuple[dict, dict, list, set]:
    metadata, stages, rows, all_names = {}, {}, [], set()
    with tarfile.open(source, 'r|gz') as archive:
        for name, member in entries(archive):
            all_names.add(name)
            if name in (*TABLES, ASSET_MANAGER):
                metadata[name] = archive.extractfile(member).read()
            elif name.endswith('.json') and name.startswith((MAP_DIRECTORY, 'static/stage_data/')):
                filename = name.split('/')[-1]
                body = archive.extractfile(member).read()
                group = json.loads(body)
                group = group.get('data', [group])
                stages[filename] = body
                rows.extend((filename, index, row) for index, row in enumerate(group))
    if len(stages) != 466 or len(rows) != 482 or len(metadata) != len(TABLES) + 1:
        raise ValueError('Tomimi 归档版本或内容完整性校验失败')
    return metadata, stages, rows, all_names


def select_assets(metadata: dict, rows: list, names: set) -> tuple[set, dict, dict]:
    code = metadata[ASSET_MANAGER].decode()
    ignore = set(re.findall(r"'([^']+)'", re.search(r'ENEMY_KEYS_TO_IGNORE = \[(.*?)\];', code, re.S)[1]))
    replacements = [dict(re.findall(r"(\w+):\s*'([^']+)'", re.search(
        rf'{group}_KEYS_TO_REPLACE = \{{(.*?)\}};', code, re.S)[1])) for group in ('ENEMY', 'TRAP')]
    lookup = json.loads(metadata[TRAP_LOOKUP])
    model_assets, selected = {}, {'static/fonts/noto_sans_regular.json', 'static/textures/skzamj.png'}
    selected.update('static/textures/' + name for name in re.findall(r"fileName:\s*'([^']+)'", code))
    selected.update(name for name in names if name.startswith('src/lib/images/battlecommon/') and name.endswith('.webp'))
    enemies = {enemy['prefabKey'] for _, _, row in rows for enemy in row.get('enemies', [])}
    enemies.update(value for _, _, row in rows for value in
                   (row.get('elite_runes') or {}).get('enemy_replace', {}).values() if isinstance(value, str))
    traps = {trap['key'] for _, _, row in rows for field in ('traps', 'token_cards') for trap in row.get(field, [])}
    folders = {}
    for key in sorted(enemies):
        model = replacements[0].get(key, key)
        if key not in ignore:
            folders[key] = (model.removeprefix('enemy_'), model)
    for key in sorted(traps):
        model = replacements[1].get(key, key)
        kind = lookup.get(key, {}).get('modelType')
        if kind == 'spine':
            folders[key] = (model, model)
        elif kind in ('model', 'texture'):
            path = f'models/{model}.glb' if kind == 'model' else f'images/chara_icons/{model}.webp'
            if 'static/' + path in names:
                selected.add('static/' + path)
                model_assets[key] = {'type': kind, 'path': path}
    by_folder = {}
    for name in names:
        if name.startswith('static/spine/'):
            by_folder.setdefault(name.split('/')[2], set()).add(name)
    for key, (folder, model) in folders.items():
        path = f'spine/{folder}/{model}'
        folder_entries = by_folder.get(folder, set())
        if f'static/{path}.atlas' in folder_entries:
            selected.update(folder_entries)
            model_assets[key] = {'type': 'spine', 'path': path}
    for key in ('enemy_10061_cjglon', 'enemy_10062_cjblon'):
        path = f'images/enemy_icons/{key}.webp'
        selected.add('static/' + path)
        model_assets[key] = {'type': 'texture', 'path': path}
    missing = {key: folders[key][1] for key in sorted(set(folders) - model_assets.keys())}
    return selected & names, model_assets, missing


def select_interface_assets(rows: list, names: set, selected: set) -> set:
    catalog = json.loads((ROOT / 'resources/catalog.json').read_text(encoding='utf-8'))
    reused = {entry['gameId'] for entry in catalog['entries'] if entry.get('gameId')}
    enemies = {entry['prefabKey'] for _, _, row in rows for entry in row.get('enemies', ())}
    traps = {entry['key'] for _, _, row in rows for field in ('traps', 'token_cards')
             for entry in row.get(field, ())}
    portraits = {f'static/images/enemy_icons/{key}.webp' for key in enemies - reused}
    portraits.update(f'static/images/chara_icons/{key}.webp' for key in traps - reused)
    return ((portraits | UI_BADGES) & names) - selected


def encode_image(payload: bytes) -> bytes:
    with Image.open(BytesIO(payload)) as image:
        if getattr(image, 'is_animated', False) or image.info.get('icc_profile'):
            return payload
        rgba = image.convert('RGBA')
    output = BytesIO()
    rgba.save(output, format='WEBP', lossless=True, exact=True, method=4)
    encoded = output.getvalue()
    if len(encoded) >= len(payload):
        return payload
    with Image.open(BytesIO(encoded)) as decoded:
        return encoded if decoded.convert('RGBA').tobytes() == rgba.tobytes() else payload


def copy_assets(pack: ZipFile, source: Path, selected: set, webp: bool) -> tuple[dict, int]:
    remapped, saved = {}, 0
    with tarfile.open(source, 'r|gz') as archive, ThreadPoolExecutor(max_workers=8) as pool:
        pending = []

        def flush() -> None:
            nonlocal saved
            for name, size, payload in pending:
                data = payload.result() if hasattr(payload, 'result') else payload
                if name.endswith('.png') and data[:4] == b'RIFF':
                    remapped[name] = name.removesuffix('.png') + '.webp'
                    name = remapped[name]
                    saved += size - len(data)
                write(pack, 'assets/' + name, data, PurePosixPath(name).suffix not in {'.png', '.webp'})
            pending.clear()

        for name, member in entries(archive):
            if name not in selected:
                continue
            body = archive.extractfile(member).read()
            path = name.removeprefix('static/').removeprefix('src/lib/')
            pending.append((path, len(body), pool.submit(encode_image, body) if webp and path.endswith('.png') else body))
            if len(pending) >= 32:
                flush()
        flush()
    return remapped, saved


def build(source: Path, output: Path, webp: bool) -> dict:
    metadata, stages, rows, names = inspect(source)
    selected, models, missing = select_assets(metadata, rows, names)
    interface_assets = select_interface_assets(rows, names, selected)
    selected.update(interface_assets)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix='.tomimi-') as scratch:
        partial = Path(scratch) / 'tomimi.zip'
        with ZipFile(partial, 'w') as pack:
            for filename, data in sorted(stages.items()):
                write(pack, 'stages/' + filename, data)
            for name in TABLES:
                write(pack, 'tables/' + name.split('/')[-1], metadata[name])
            remapped, saved = copy_assets(pack, source, selected, webp)
            manifest = {'version': 1, 'source': SOURCE, 'revision': REVISION,
                        'stages': [{'file': filename, 'row': index, 'id': row['id'], 'levelId': row['levelId'],
                                    'name': row.get('name_zh') or row['levelId'], 'code': row.get('code')}
                                   for filename, index, row in rows],
                        'models': models, 'remapped': remapped, 'missingModels': missing,
                        'interfaceAssets': sorted(name.removeprefix('static/').removeprefix('src/lib/')
                                                  for name in interface_assets),
                        'files': len(selected), 'bytesSavedWithWebp': saved}
            write(pack, 'manifest.json', enc_json(manifest))
        with ZipFile(partial) as pack:
            bad_entry = pack.testzip()
            if bad_entry:
                raise ValueError(f'Tomimi 资源包校验失败：{bad_entry}')
        partial.replace(output)
    with output.open('rb') as stream:
        digest = file_digest(stream, 'sha256').hexdigest()
    return {'bytes': output.stat().st_size, 'sha256': digest, 'mapFiles': len(stages), 'maps': len(rows),
            'assets': len(selected), 'webp': len(remapped), 'webpSavings': saved, 'missingModels': missing}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help=f'{SOURCE}/archive/{REVISION}.tar.gz')
    parser.add_argument('--output', type=Path, default=ROOT / 'resources/simulator/tomimi.zip')
    parser.add_argument('--no-webp', action='store_true')
    parser.add_argument('--gamedata', type=Path, help='Versioned ArknightsGameData checkout for replacement previews')
    parser.add_argument('--deployment', type=Path, default=ROOT / 'resources/simulator/deployment.zip')
    args = parser.parse_args()
    result = build(args.source, args.output, not args.no_webp)
    if args.gamedata:
        if __package__ in (None, ''):
            sys.path.insert(0, str(ROOT))
        from tools.build_replacement_previews import build as supplement
        result['replacementPreviews'] = supplement(args.output, args.deployment, args.gamedata, args.output)
        with args.output.open('rb') as stream:
            result.update(bytes=args.output.stat().st_size, sha256=file_digest(stream, 'sha256').hexdigest())
    print(json.dumps(result, indent=2, ensure_ascii=False))
