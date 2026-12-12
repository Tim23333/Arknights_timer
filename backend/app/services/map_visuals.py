"""Validate the portable map art index used by the shared map renderer."""
import json
from pathlib import PurePosixPath
import re
from PIL import Image, UnidentifiedImageError


MAP_INDEX = 'resources/metadata/map/visuals.json'
_TILE = re.compile(r'tile_[a-z0-9_]+')
_DEVICE = re.compile(r'(?:trap|token)_[A-Za-z0-9_]+')
_COLOR = re.compile(r'#[0-9a-fA-F]{6}')
_MOTIFS = frozenset(('corners', 'waves', 'rings', 'grid', 'diagonal', 'crosshatch', 'link', 'chevrons',
                     'dots', 'cracks', 'stamp', 'portal', 'stripes', 'bars'))


def load_visuals(snapshot):
    path = snapshot.file(MAP_INDEX)
    if path is None:
        return None
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError('地块和装置索引超出大小限制')
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or data.get('version') != 1:
        raise ValueError('地块和装置索引版本无效')
    if any(not isinstance(data.get(key), dict) for key in ('atlases','tiles','symbols','devices')):
        raise ValueError('地块和装置索引字段无效')
    atlases = data['atlases']
    for entry in atlases.values():
        if not isinstance(entry, dict) or not isinstance(entry.get('path'), str):
            raise ValueError('地图图集路径无效')
        name = PurePosixPath(entry['path'])
        image_path = snapshot.file(entry['path'])
        if (list(name.parts[:3]) != ['resources', 'images', 'map'] or name.suffix != '.webp'
                or image_path is None
                or any(type(entry[key]) is not int or not 0 < entry[key] <= 8192 for key in ('width', 'height'))):
            raise ValueError('地图图集配置无效')
        try:
            with Image.open(image_path) as image:
                if image.format != 'WEBP' or image.size != (entry['width'], entry['height']):
                    raise ValueError('地图图集格式或像素尺寸不一致')
                image.verify()
        except (UnidentifiedImageError, Image.DecompressionBombError) as error:
            raise ValueError('地图图集图片无效或尺寸过大') from error
    for key, tile in data['tiles'].items():
        if not _TILE.fullmatch(key) or not isinstance(tile, dict):
            raise ValueError('地块视觉标识无效')
        if (tile.get('symbol') is not None and tile['symbol'] not in data['symbols']
                or tile.get('tint') is not None and not _COLOR.fullmatch(tile['tint'])
                or tile.get('motif') is not None and tile['motif'] not in _MOTIFS
                or any(tile.get(name) is not None and not _TILE.fullmatch(tile[name])
                       for name in ('render_as', 'geometry_as'))):
            raise ValueError('地块视觉样式无效')
    for collection in ('symbols', 'devices'):
        for key, icon in data[collection].items():
            if not isinstance(icon, dict) or not isinstance(icon.get('atlas'), str):
                raise ValueError('地图图标引用无效')
            if collection == 'devices' and not _DEVICE.fullmatch(key):
                raise ValueError('装置图标标识无效')
            page = atlases[icon['atlas']]
            x, y, width, height = icon['rect']
            if (any(type(n) is not int for n in (x, y, width, height))
                    or min(x, y) < 0 or min(width, height) < 1
                    or x + width > page['width'] or y + height > page['height']):
                raise ValueError('地图图集坐标超出边界')
    return data
