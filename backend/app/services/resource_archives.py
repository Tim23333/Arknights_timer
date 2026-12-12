"""Bound ZIP metadata before zipfile constructs its full Python directory."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import struct
from typing import BinaryIO
from zipfile import ZipFile


@dataclass(frozen=True)
class ArchiveLimits:
    entries: int = 65536
    directory_bytes: int = 16 * 1024 * 1024
    name_bytes: int = 4096
    expanded_bytes: int = 2 * 1024 * 1024 * 1024
    member_bytes: int = 512 * 1024 * 1024


DEFAULT_LIMITS = ArchiveLimits()
_EOCD = struct.Struct('<4s4H2LH')
_CD = struct.Struct('<4s6H3L5H2L')
_ZIP64_LOCATOR = struct.Struct('<4sLQL')
_ZIP64_EOCD = struct.Struct('<4sQ2H2L4Q')


def _zip64_directory(stream: BinaryIO, eocd_offset: int, classic: tuple[int, int, int]):
    location = eocd_offset - _ZIP64_LOCATOR.size
    if location >= 0:
        stream.seek(location)
        locator = stream.read(_ZIP64_LOCATOR.size)
    else:
        locator = b''
    if not locator.startswith(b'PK\x06\x07'):
        # The classic format can represent exactly 65,535 records.
        if classic[1] == 0xffffffff or classic[2] == 0xffffffff:
            raise ValueError('ZIP64 定位记录缺失')
        return (*classic, eocd_offset)
    if len(locator) != _ZIP64_LOCATOR.size:
        raise ValueError('ZIP64 定位记录截断')
    _, start_disk, zip64_offset, disks = _ZIP64_LOCATOR.unpack(locator)
    if start_disk or disks != 1 or zip64_offset + _ZIP64_EOCD.size > location:
        raise ValueError('ZIP64 定位记录无效')
    stream.seek(zip64_offset)
    fixed = stream.read(_ZIP64_EOCD.size)
    if len(fixed) != _ZIP64_EOCD.size:
        raise ValueError('ZIP64 目录记录缺失')
    signature, length, _, _, disk, cd_disk, n_disk, count, size, offset = _ZIP64_EOCD.unpack(fixed)
    fields = (count, size, offset)
    consistent = all(old == value or old == maximum for old, value, maximum in
                     zip(classic, fields, (0xffff, 0xffffffff, 0xffffffff)))
    if (signature != b'PK\x06\x06' or not consistent or length < 44 or disk or cd_disk
            or n_disk != count or zip64_offset + 12 + length != location):
        raise ValueError('ZIP64 目录记录无效')
    return (*fields, zip64_offset)


def preflight(stream: BinaryIO, limits: ArchiveLimits = DEFAULT_LIMITS) -> dict:
    """Inspect the same descriptor later passed to ZipFile; use constant scan memory."""
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    tail_size = min(size, 65535 + _EOCD.size)
    stream.seek(size - tail_size)
    tail = stream.read(tail_size)
    at = tail.rfind(b'PK\x05\x06')
    # Comments may contain the signature. Only a record ending at EOF qualifies.
    while at >= 0:
        if at + _EOCD.size <= len(tail):
            record = _EOCD.unpack_from(tail, at)
            if at + _EOCD.size + record[-1] == len(tail):
                break
        at = tail.rfind(b'PK\x05\x06', 0, at)
    if at < 0:
        raise ValueError('资源 ZIP 中央目录尾记录无效')
    _, disk, cd_disk, on_disk, count, cd_size, offset, _ = record
    eocd_offset = size - tail_size + at
    if disk or cd_disk or on_disk != count:
        raise ValueError('不支持分卷资源包')
    count, cd_size, offset, directory_end = _zip64_directory(stream, eocd_offset, (count, cd_size, offset))
    if count > limits.entries or cd_size > limits.directory_bytes:
        raise ValueError('资源 ZIP 目录超过条目或字节预算')
    if offset < 0 or offset + cd_size != directory_end or directory_end > size:
        raise ValueError('资源 ZIP 中央目录区间无效')
    stream.seek(offset)
    end, actual, expanded = offset + cd_size, 0, 0
    while stream.tell() < end:
        raw = stream.read(_CD.size)
        if len(raw) != _CD.size:
            raise ValueError('资源 ZIP 中央目录截断')
        values = _CD.unpack(raw)
        signature, flags, unpacked = values[0], values[3], values[9]
        name_len, extra_len, comment_len, start_disk = values[10:14]
        actual += 1
        if (signature != b'PK\x01\x02' or flags & 1 or start_disk
                or actual > limits.entries or not 0 < name_len <= limits.name_bytes
                or stream.tell() + name_len + extra_len + comment_len > end):
            raise ValueError('资源 ZIP 条目元数据无效或超过预算')
        # Per-entry memory is capped by the ZIP uint16 name/extra/comment fields.
        name, extra = stream.read(name_len), stream.read(extra_len)
        if b'\0' in name:
            raise ValueError('资源 ZIP 文件名称无效')
        if unpacked == 0xffffffff:
            pos = 0
            while pos + 4 <= len(extra):
                kind, length = struct.unpack_from('<HH', extra, pos)
                pos += 4
                if pos + length > len(extra):
                    raise ValueError('ZIP64 扩展字段无效')
                if kind == 1:
                    if length < 8:
                        raise ValueError('ZIP64 文件大小缺失')
                    unpacked = struct.unpack_from('<Q', extra, pos)[0]
                    break
                pos += length
            else:
                raise ValueError('ZIP64 文件大小缺失')
        expanded += unpacked
        if unpacked > limits.member_bytes or expanded > limits.expanded_bytes:
            raise ValueError('资源 ZIP 展开大小超过预算')
        stream.seek(comment_len, os.SEEK_CUR)
    if actual != count or stream.tell() != end:
        raise ValueError('资源 ZIP 声明计数与实际目录不一致')
    stream.seek(0)
    return {'entries': actual, 'directoryBytes': cd_size, 'expandedBytes': expanded}


@contextmanager
def bounded_archive(path: Path, limits: ArchiveLimits = DEFAULT_LIMITS):
    with path.open('rb') as stream:
        preflight(stream, limits)
        with ZipFile(stream) as archive:
            yield archive
