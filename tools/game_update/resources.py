"""Prepare only assets named by the current official Windows resource manifest."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import shutil
from urllib.parse import quote
from urllib.request import urlopen
from zipfile import ZipFile


WINDOWS_VERSION = 'https://ak-conf.hypergryph.com/config/prod/official/Windows/version'
WINDOWS_ASSETS = 'https://ak.hycdn.cn/assetbundle/official/Windows/assets'


def download(url: str) -> bytes:
    with urlopen(url, timeout=30) as response:
        return response.read()


def official_windows_version() -> dict:
    version = json.loads(download(WINDOWS_VERSION))
    if not re.fullmatch(r'[0-9a-f-]+', version['resVersion']):
        raise ValueError('Invalid official Windows resource version')
    return version


def effect_asset(name: str) -> bool:
    path = PurePosixPath(name)
    return name.endswith('.ab') and (
        name.startswith(('chararts/', 'charpack/', 'refs/arts/enm_art', 'battle/enm_pfb_'))
        or (str(path.parent) == 'battle/prefabs' and path.name.startswith('[uc]projectiles.'))
    )


def prepare_windows_resources(game: Path, work: Path, version: dict) -> dict:
    assets = game / 'Arknights_Data'
    base = assets / 'StreamingAssets/AB/Windows'
    hot = assets / 'PersistentData/Bundles'
    base_bytes = (base / 'hot_update_list.json').read_bytes()
    hot_bytes = (hot / 'hot_update_list.json').read_bytes()
    base_manifest, hot_manifest = json.loads(base_bytes), json.loads(hot_bytes)
    resource_version = version['resVersion']
    url = f'{WINDOWS_ASSETS}/{resource_version}'
    if hot_manifest['versionId'] != resource_version:
        raise ValueError(f'Windows hot update is {hot_manifest["versionId"]}; expected {resource_version}')
    if (base_manifest['manifestVersion'] != hot_manifest['manifestVersion']
            or hot_bytes != download(f'{url}/hot_update_list.json')):
        raise ValueError('Installed base/hot manifests do not match the official Windows resource set')

    base_rows = {row['name']: row for row in base_manifest['abInfos']}
    counts = {'base_anon': 0, 'hot_anon': 0, 'base_effects': 0, 'hot_effects': 0}
    for row in hot_manifest['abInfos']:
        name = row['name']
        anon = name.startswith('anon/') and name.endswith('.bin')
        if not anon and not effect_asset(name):
            continue
        path = PurePosixPath(name)
        if path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name:
            raise ValueError(f'Invalid resource path: {name}')
        previous = base_rows.get(name)
        from_base = previous and (previous['hash'], previous['abSize']) == (row['hash'], row['abSize'])
        layer = 'base' if from_base else 'hot'
        counts[f'{layer}_{"anon" if anon else "effects"}'] += 1
        destination = work / ('inputs' if anon else 'effect_inputs')
        if anon:
            destination /= layer
        destination /= name
        if not anon and str(path.parent) == 'battle/prefabs':
            destination = destination.with_name('[uc]projectiles.ab')
        destination.parent.mkdir(parents=True, exist_ok=True)
        if from_base:
            local = base / name
            if local.stat().st_size != row['abSize']:
                raise ValueError(f'Base resource size differs from manifest: {name}')
            shutil.copyfile(local, destination)
            continue

        archive_name = quote(name.replace('/', '_').rsplit('.', 1)[0] + '.dat')
        archive = download(f'{url}/{archive_name}')
        if len(archive) != row['totalSize']:
            raise ValueError(f'Hot resource size differs from manifest: {name}')
        with ZipFile(BytesIO(archive)) as package:
            entries = [entry for entry in package.infolist() if not entry.is_dir()]
            if (len(entries) != 1 or PurePosixPath(entries[0].filename).name != path.name
                    or entries[0].file_size != row['abSize']):
                raise ValueError(f'Unexpected hot resource archive: {name}')
            payload = package.read(entries[0])
        local = hot / name
        if local.is_file() and local.read_bytes() != payload:
            raise ValueError(f'Installed hot resource differs from official file: {name}')
        destination.write_bytes(payload)

    return {'base': {'version': base_manifest['versionId'], 'sha256': sha256(base_bytes).hexdigest()},
            'hot': {'version': resource_version, 'sha256': sha256(hot_bytes).hexdigest()},
            'counts': counts}
