"""Build, verify or export a reproducible game resource snapshot."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from backend.app.services.resource_versions import ResourceSnapshot, ResourceVersions, managed_path, manifest_bytes
from backend.app.version import VERSION
from tools.game_data import manifest, sha256_file
from tools.verify_builtin_resources import verify


ROOT = Path(__file__).resolve().parents[1]
_DECK = 'resources/simulator/deployment.zip'
_SIMULATION = 'resources/simulator/tomimi.zip'


def _json(path: Path) -> dict:
    return json.loads(path.read_bytes())


def _geometry(level: dict) -> list:
    keys = [tile['tileKey'] if isinstance(tile, dict) else tile[0] for tile in level['tiles']]
    return [[keys[cell] for cell in row] for row in level['map']]


def _compatibility(resources: Path) -> tuple[dict, dict]:
    with closing(ZipFile(resources / _DECK.removeprefix('resources/'))) as deployment, closing(
            ZipFile(resources / _SIMULATION.removeprefix('resources/'))) as simulator:
        listing = json.loads(deployment.read('stages.json'))
        source = json.loads(simulator.read('manifest.json'))
        levels = {row['path'].rsplit('/', 1)[-1]: row for row in listing['stages']}
        stages = []
        for entry in source['stages']:
            level = levels.get(entry['levelId'])
            status = 'offline-reference'
            if level and level['id'] == entry['id']:
                deployment_data = json.loads(deployment.read(f"levels/{level['path']}.json"))
                record = json.loads(simulator.read('stages/' + entry['file']))
                config = record['data'][entry['row']] if 'data' in record else record
                if _geometry(deployment_data) == _geometry(config['mapData']):
                    status = 'deployment-tile-layout-match'
            stages.append({'id': entry['id'], 'levelId': entry['levelId'], 'file': entry['file'],
                           'row': entry['row'], 'compatibility': status})
    return ({'sources': listing['sources'], 'stages': len(listing['stages']), 'compatibility': 'offline-reference'},
            {'source': source['source'], 'revision': source['revision'], 'stages': stages,
             **({'replacementPreviews': source['replacementPreviews']} if 'replacementPreviews' in source else {})})


def _pack(relative: str) -> str:
    if relative.startswith('game_data/'):
        return 'game-data'
    if relative.startswith(('resources/images/map/', 'resources/metadata/map/')):
        return 'map-visuals'
    if relative == _DECK or relative.startswith('resources/images/deployment/'):
        return 'levels'
    if relative == _SIMULATION:
        return 'simulation'
    return 'game-images'


def build(root: Path, revision: int) -> dict:
    resources, data = root / 'resources', root / 'game_data'
    verify(resources)
    version = manifest(data)
    files = {'resources/' + entry['path']: {'sha256': entry['sha256'], 'bytes': entry['bytes']}
             for entry in _json(resources / 'catalog.json')['entries']
             if managed_path('resources/' + entry['path'])}
    for relative in ('catalog.json', 'sources.json', 'metadata/map/visuals.json'):
        path = resources / relative
        if path.is_file():
            files['resources/' + relative] = {'sha256': sha256_file(path), 'bytes': path.stat().st_size}
    for path in data.glob('*/*'):
        logical = path.relative_to(root).as_posix()
        if path.is_file() and managed_path(logical):
            files[logical] = {'sha256': sha256_file(path), 'bytes': path.stat().st_size}
    packs = {}
    for name, entry in sorted(files.items()):
        packs.setdefault(_pack(name), {'files': {}})['files'][name] = entry
    if _DECK in files and _SIMULATION in files:
        levels, simulation = _compatibility(resources)
        packs['levels'].update(levels)
        packs['simulation'].update(simulation)
    packs['game-data']['dataVersion'] = version['data_version']
    packs['game-data']['sources'] = version.get('resource_sources', {})
    return {'version': 1, 'revision': revision, 'minimumToolkit': VERSION,
            'game': {'region': 'CN', 'clientVersion': version['pc_game_version'],
                     'resVersion': version['resource_data_version']}, 'packs': packs}


def _export(snapshot: ResourceSnapshot, output: Path, base: Path | None) -> None:
    omitted = set()
    if base:
        prior = ResourceSnapshot(base.read_bytes(), snapshot.store)
        omitted.update(prior.objects)
    with TemporaryDirectory(dir=output.parent, prefix='.resource-export-') as scratch:
        temporary = Path(scratch) / 'snapshot.zip'
        _write_archive(snapshot, temporary, omitted)
        temporary.replace(output)


def _write_archive(snapshot: ResourceSnapshot, output: Path, omitted: set[str]) -> None:
    with ZipFile(output, 'w') as archive:
        archive.writestr(ZipInfo('snapshot.json'), snapshot.raw, compress_type=ZIP_DEFLATED)
        for relative, entry in sorted(snapshot.files.items()):
            digest = entry['sha256']
            if digest in omitted:
                continue
            omitted.add(digest)
            path = snapshot.file(relative)
            if path is None:
                raise FileNotFoundError(f'导出条目缺失：{relative}')
            compression = ZIP_DEFLATED if path.suffix in {'.json', '.bin'} else ZIP_STORED
            member = ZipInfo('objects/sha256/' + digest)
            member.compress_type = compression
            with path.open('rb') as stream, archive.open(member, 'w') as destination:
                copyfileobj(stream, destination)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--revision', type=int)
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--export', type=Path)
    parser.add_argument('--base', type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    path = root / 'resources/snapshots/bundled.json'
    if args.revision is None and not path.is_file():
        parser.error('--revision is required for the initial snapshot')
    previous = _json(path) if path.is_file() else None
    revision = args.revision if args.revision is not None else previous['revision']
    contents = build(root, revision)
    raw = manifest_bytes(contents)
    with TemporaryDirectory(prefix='breeze-resources-') as scratch:
        store = ResourceVersions(root / 'resources', root / 'game_data', Path(scratch))
        snapshot = ResourceSnapshot(raw, store, bundled=True)
        snapshot.verify()
        if args.verify or args.export:
            if raw != path.read_bytes():
                raise ValueError('内置资源快照与当前构建内容不一致')
        else:
            if (previous and previous['game'] == contents['game'] and raw != path.read_bytes()
                    and revision <= previous['revision']):
                raise ValueError('同一游戏热更的资源内容已变化，请增加 --revision')
            path.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=path.parent, prefix='.resource-manifest-') as stage:
                pending = Path(stage) / 'bundled.json'
                pending.write_bytes(raw)
                pending.replace(path)
        if args.export:
            _export(snapshot, args.export, args.base)
    print(f'{snapshot.id} ({len(snapshot.files)} files)')


if __name__ == '__main__':
    main()
