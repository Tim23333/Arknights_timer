"""Atomically stage immutable shop segments before publishing their report revision."""
import json
import logging
import re
from collections import Counter
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile


CHUNK_ROWS = 128
_TOKEN = re.compile(r'[0-9a-f]{32}')


def _path(root, session, token):
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ValueError('无效的商店分段清单')
    path = root / f'{session}.{token}.shop'
    if path.is_symlink():
        raise ValueError('无效的商店分段路径')
    return path


def stage(root, session, rows):
    token = uuid4().hex
    path = _path(root, session, token)
    index = []
    bundle = ZipFile(path, 'x', compression=ZIP_STORED, allowZip64=True)
    try:
        with bundle:
            for i in range(0, len(rows), CHUNK_ROWS):
                chunk = rows[i:i + CHUNK_ROWS]
                with bundle.open(f'{i // CHUNK_ROWS}.jsonl', 'w', force_zip64=True) as stream:
                    for row in chunk:
                        stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False,
                                                separators=(',', ':')).encode('utf-8') + b'\n')
                index.append(dict(Counter(row['round'] for row in chunk)))
            bundle.writestr('index.json', json.dumps(index))
        return {'schema': 1, 'token': token, 'count': len(rows)}
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logging.getLogger(__name__).warning('商店分段临时文件清理失败', exc_info=True,
                extra={'evt': 'garrison.archive.cleanup', 'code': 'STORAGE.WRITE_FAILED'})
        raise


def page(root, session, ref, offset, limit, number):
    if not isinstance(ref, dict) or ref.get('schema') != 1:
        raise ValueError('未知的商店分段版本')
    with ZipFile(_path(root, session, ref.get('token'))) as bundle:
        # Version 1 is an uncompressed, fixed-row-count segment format.
        if bundle.getinfo('index.json').compress_type != ZIP_STORED:
            raise ValueError('商店分段格式无效')
        index = json.loads(bundle.read('index.json'))
        if (not isinstance(index, list) or type(ref.get('count')) is not int
                or any(not isinstance(chunk, dict) or any(not key.isdecimal() or type(n) is not int
                          or n <= 0 for key, n in chunk.items()) for chunk in index)
                or ref['count'] <= 0 or len(index) != (ref['count'] + CHUNK_ROWS - 1) // CHUNK_ROWS
                or any(sum(chunk.values()) != min(CHUNK_ROWS, ref['count'] - i * CHUNK_ROWS)
                       for i, chunk in enumerate(index))):
            raise ValueError('商店分段索引无效')
        counts = [sum(chunk.values()) if number is None else chunk.get(str(number), 0) for chunk in index]
        total = sum(counts)
        rows = []
        for i, count in enumerate(counts):
            if offset >= count:
                offset -= count
                continue
            if len(rows) >= limit:
                break
            name = f'{i}.jsonl'
            if bundle.getinfo(name).compress_type != ZIP_STORED:
                raise ValueError('商店分段格式无效')
            expected = min(count - offset, limit - len(rows))
            start = len(rows)
            with bundle.open(name) as stream:
                for line in stream:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError('商店分段记录无效')
                    if number is not None and row.get('round') != number:
                        continue
                    if offset:
                        offset -= 1
                    else:
                        rows.append(row)
                        if len(rows) - start == expected:
                            break
            if len(rows) - start != expected:
                raise ValueError('商店分段与索引不一致')
        return {'schema': 1, 'total': total, 'rows': rows}

