"""Prove that installer maintenance targets belong to this local installation."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
from uuid import UUID, uuid4

from .registry_generated import STORES

LOCATION = 'data-location.json'
PROFILE = STORES['desktop_profile']['relativePath']
ALL_STORES = tuple(store['relativePath'] for store in STORES.values())
MANAGED = tuple(store['relativePath'] for store in STORES.values()
                if store['category'] != 'installed-resource')
EXTERNAL_NAME = '微风的工具包数据'


def ordinary(path: Path, *, directory: bool) -> bool:
    """Use lstat even for missing/broken links; fail closed on Windows junctions."""
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return False
    valid = stat.S_ISDIR if directory else stat.S_ISREG
    if (not valid(entry.st_mode) or
            getattr(entry, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f'需要普通{"目录" if directory else "文件"}：{path}')
    return True


def local_directory(raw: str | Path) -> Path:
    path = Path(raw)
    if (not path.is_absolute() or path == Path(path.anchor) or '..' in path.parts
            or os.name == 'nt' and (len(path.drive) != 2 or any(
                ':' in part or part.endswith(('.', ' ')) for part in path.parts[1:]))):
        raise ValueError(f'安装维护需要本地绝对目录：{path}')
    for ancestor in reversed((path, *path.parents)):
        ordinary(ancestor, directory=True)
    return path


def read_record(path: Path) -> dict:
    if not ordinary(path, directory=False):
        raise ValueError(f'缺少安装维护记录：{path}')
    with path.open('rb') as stream:
        raw = stream.read(32769)
    if len(raw) > 32768:
        raise ValueError(f'安装维护记录过大：{path}')
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise ValueError(f'无法读取安装维护记录：{path}') from error
    if not isinstance(value, dict) or type(value.get('schema')) is not int or value['schema'] != 1:
        raise ValueError(f'无法识别安装维护记录：{path}')
    return value


def write_record(path: Path, record: dict) -> None:
    temp = path.with_name(f'.{path.name}.{uuid4()}.tmp')
    try:
        with temp.open('x', encoding='utf-8') as stream:
            json.dump(record, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def identifier(raw: object) -> str:
    if not isinstance(raw, str) or str(UUID(raw)) != raw:
        raise ValueError('安装维护记录标识无效')
    return raw


def directory_field(record: dict, key: str) -> Path:
    raw = record.get(key)
    if not isinstance(raw, str):
        raise ValueError(f'缺少目录字段：{key}')
    return local_directory(raw)


def data_chain(default: Path, location: dict) -> tuple[Path, ...]:
    """Follow completed migration receipts back to the known install/data anchor."""
    current = directory_field(location, 'current')
    chain = [current]
    while current != default:
        if current.name != EXTERNAL_NAME or len(chain) > 64:
            raise ValueError(f'数据目录缺少属于本安装的迁移链：{current}')
        receipt = read_record(current / '.breeze-migration.json')
        identifier(receipt.get('id'))
        if (directory_field(receipt, 'target') != current
                or not all(isinstance(receipt.get(k), str) and re.fullmatch('[0-9a-f]{64}', receipt[k])
                           for k in ('digest', 'contract'))
                or type(receipt.get('sourceBytes')) is not int or receipt['sourceBytes'] < 0):
            raise ValueError(f'外置数据目录校验回执不完整：{current}')
        source = directory_field(receipt, 'source')
        if any(p.is_relative_to(source) or source.is_relative_to(p) for p in chain):
            raise ValueError('数据目录迁移链重复或相互嵌套')
        current = source
        chain.append(source)
    if 'retained' in location:
        retained = location['retained']
        if not isinstance(retained, dict) or directory_field(retained, 'path') not in chain[1:]:
            raise ValueError('保留副本与数据目录迁移链不一致')
    return tuple(chain)


def check_tree(path: Path) -> None:
    """Inspect every owned subtree before detaching anything; never traverse a link."""
    pending = [path]
    while pending:
        folder = pending.pop()
        ordinary(folder, directory=True)
        with os.scandir(folder) as entries:
            for child in entries:
                child_path = Path(child.path)
                if child.is_dir(follow_symlinks=False):
                    ordinary(child_path, directory=True)
                    pending.append(child_path)
                else:
                    ordinary(child_path, directory=False)
                    check_shared_readonly(child_path)


def check_shared_readonly(path: Path) -> None:
    entry = path.lstat()
    if (entry.st_nlink > 1 and getattr(entry, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_READONLY):
        raise ValueError(f'只读文件有其他硬链接，请先解除共享再清理数据：{path}')
