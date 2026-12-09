"""Import the Unity editor's web-portable terrain and object atlases."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image

from tools.game_data import sha256_file
from tools.verify_builtin_resources import verify


PAGES = {
    'terrain': ('skeleton-terrain-symbols.png', 'skeleton-definitions.json'),
    'original': ('prts-object-atlas.png', 'prts-object-icons.json'),
    'supplement': ('prts-object-supplement-atlas.png', 'prts-object-supplement.json'),
    'update': ('prts-device-update-atlas.png', 'prts-device-update-icons.json'),
}


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def _read(path: Path) -> dict:
    return json.loads(path.read_bytes())


def _identity(path: Path) -> dict:
    return {'bytes': path.stat().st_size, 'sha256': sha256_file(path)}


def build(editor_catalog: Path, root: Path, revision: str) -> dict:
    catalog, provenance = _read(root / 'catalog.json'), _read(root / 'sources.json')
    entries = [row for row in catalog['entries'] if not row['id'].startswith('map/')]
    sources = {row['path']: row for row in provenance['files']}
    atlases, tiles, icons, symbols = {}, {}, {}, {}
    image_root = root / 'images/map'
    image_root.mkdir(parents=True, exist_ok=True)
    for page, (image_name, index_name) in PAGES.items():
        origin = f'Arknights_MapEditor/Editor/Catalog/{image_name}'
        source_index = f'Arknights_MapEditor/Editor/Catalog/{index_name}'
        sources[origin] = {'path': origin, 'revision': revision, **_identity(editor_catalog / image_name)}
        sources[source_index] = {'path': source_index, 'revision': revision, **_identity(editor_catalog / index_name)}
        index = _read(editor_catalog / index_name)
        image_path = image_root / f'{page}.webp'
        with Image.open(editor_catalog / image_name) as png:
            image = png.convert('RGBA')
            width, height = image.size
            image.save(image_path, lossless=True, exact=True, method=6)
            with Image.open(image_path) as check:
                if check.convert('RGBA').tobytes() != image.tobytes():
                    raise ValueError(f'WebP changes source pixels: {page}')
        path = image_path.relative_to(root).as_posix()
        atlases[page] = {'path': 'resources/' + path, 'width': width, 'height': height,
                         'source': index.get('sourceVersion') or index.get('source')}
        entries.append({'id': f'map/{page}', 'path': path, 'source': origin, 'category': 'map',
                        'mime': 'image/webp', 'legacyUrls': [], **_identity(image_path)})
        if page == 'terrain':
            for key, definition in index['tiles'].items():
                style = definition.get('editor_visual') or {}
                tiles[key] = {**{key: value for key, value in style.items() if key in {'motif', 'tint'}},
                              **{key: definition[key] for key in ('legend', 'symbol', 'render_as', 'geometry_as')
                                 if key in definition}}
            symbols.update({key: {'atlas': page, 'rect': [slot % 8 * 64, slot // 8 * 64, 64, 64]}
                            for slot, key in enumerate(index['symbols'])})
            continue
        for key, icon in index['icons'].items():
            u, v, w, h = icon['rect']
            x, y, rw, rh = round(u * width), round((1 - v - h) * height), round(w * width), round(h * height)
            if min(x, y) < 0 or min(rw, rh) < 1 or x + rw > width or y + rh > height:
                raise ValueError(f'Icon rectangle outside {page}: {key}')
            icons[key] = {'atlas': page, 'rect': [x, y, rw, rh], 'name': icon.get('name', key),
                          'kind': icon.get('kind') or ('prts-map' if page == 'original' else 'game-ui')}
    visuals = {'version': 1, 'editorRevision': revision, 'atlases': atlases,
               'tiles': tiles, 'symbols': symbols, 'devices': icons}
    index_path = root / 'metadata/map/visuals.json'
    _write(index_path, visuals)
    sources['resources/metadata/map/visuals.json'] = {
        'path': 'resources/metadata/map/visuals.json', **_identity(index_path),
        'derivedFrom': [f'Arknights_MapEditor/Editor/Catalog/{index}' for _, index in PAGES.values()]}
    _write(root / 'catalog.json', {**catalog, 'entries': entries})
    _write(root / 'sources.json', {**provenance, 'files': list(sources.values())})
    verify(root)
    return {'tiles': len(tiles), 'symbols': len(symbols), 'devices': len(icons),
            'bytes': sum((root / page['path'].removeprefix('resources/')).stat().st_size for page in atlases.values())}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('editor_catalog', type=Path)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1] / 'resources')
    args = parser.parse_args()
    print(json.dumps(build(args.editor_catalog, args.root, args.revision)))
