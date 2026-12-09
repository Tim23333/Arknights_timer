"""Bounded storage for rebuildable simulator locator hints."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from backend.app.storage_paths import data_root

_VERSION = 1
MAX_CACHE_BYTES = 1024 * 1024


def cache_path(filename: str) -> Path:
    return data_root() / 'cache' / filename


def locator_scope(game_data: tuple, source: dict) -> str:
    encoded = json.dumps((game_data, source), sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def is_address(value: object) -> bool:
    return type(value) is int and 0 <= value < 1 << 64


def read_cache(path: str | Path, kind: str, scope: str) -> dict | None:
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_CACHE_BYTES + 1)
    if len(raw) > MAX_CACHE_BYTES:
        raise ValueError('地址缓存超过大小上限')
    record = json.loads(raw)
    if (not isinstance(record, dict) or type(record.get('version')) is not int
            or record['version'] != _VERSION or record.get('kind') != kind
            or record.get('scope') != scope):
        return None
    payload = record.get('payload')
    return payload if isinstance(payload, dict) else None


def write_cache(path: str | Path, kind: str, scope: str, payload: dict) -> None:
    path = Path(path)
    record = {'version': _VERSION, 'kind': kind, 'scope': scope, 'payload': payload}
    raw = json.dumps(record, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    if len(raw) > MAX_CACHE_BYTES:
        raise ValueError('地址缓存超过大小上限')
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.' + path.name + '-',
                                     suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)
