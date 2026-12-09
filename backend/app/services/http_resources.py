"""Bound response encoding and socket-held bytes, with no field truncation."""
from __future__ import annotations

from contextlib import contextmanager
import json
import sys

from ..resource_control.budget import BudgetExceeded, ByteBudget

_BLOCK = 65536


def _small_json_bound(value, limit=8192):
    """Conservative wire-size bound for the common small clock/status case."""
    pending, size = [value], 0
    while pending:
        item = pending.pop()
        kind = type(item)
        if kind is str:
            size += 6 * len(item) + 2
        elif kind is int:
            size += item.bit_length() + 2
        elif item is None or kind is bool or kind is float:
            size += 32
        elif kind is list or kind is tuple or isinstance(item, dict):
            size += 4 * len(item) + 2
            if size > limit:
                return None
            pending.extend(item)
            if kind is not list and kind is not tuple:
                pending.extend(item.values())
        else:
            return None
        if size > limit:
            return None
    return size


def error_json(data, code, scope=None):
    """Keep the error path available even when normal admission is exhausted."""
    if _small_json_bound(data, 32 * 8192) is not None:
        try:
            raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8')
            if len(raw) <= 8192:
                return raw
        except (ValueError, RecursionError):
            pass
    body = {'error': '请求失败，请查看日志', 'code': code or 'UI.REQUEST_FAILED'}
    if scope:
        body['scope'] = scope
    return json.dumps(body, ensure_ascii=False).encode('utf-8')


class RequestMemory:
    """Reserve input bytes before reading and decoded JSON space before parsing."""

    def __init__(self, limit=1024 * 1024 * 1024):
        self.budget = ByteBudget(limit, name='本地请求')

    def read(self, stream, length, *, json_body=True):
        if type(length) is not int or length < 0:
            raise ValueError('请求长度无效')
        hold = self.budget.reserve(2 * length + _BLOCK)
        try:
            try:
                raw = stream.read(length)
            except (TimeoutError, ConnectionError) as exc:
                raise ValueError('请求内容不完整') from exc
            if len(raw) != length:
                raise ValueError('请求内容不完整')
            if json_body:
                # Structural punctuation inside strings can only raise the estimate.
                members = raw.count(b',') + raw.count(b':')
                containers = raw.count(b'{') + raw.count(b'[')
                hold.resize(_BLOCK + 8 * length + 192 * members + 512 * containers)
            return raw, hold
        except BaseException:
            hold.release()
            raise


class HttpResources:
    def __init__(self, limit: int = 128 * 1024 * 1024) -> None:
        self.budget = ByteBudget(limit, name='本地传输')

    @contextmanager
    def encoded(self, value, *, compact=False, max_bytes=None, passthrough=True, fast_limit=8192):
        if passthrough and isinstance(value, bytes):
            with self.budget.reserve(len(value)):
                yield value
            return
        options = {'separators': (',', ':')} if compact else {}
        if (bound := _small_json_bound(value, min(fast_limit, (self.budget.limit - 2048) // 8))) is not None:
            with self.budget.reserve(2048 + 8 * bound) as hold:
                result = json.dumps(value, ensure_ascii=False, allow_nan=False, **options).encode('utf-8')
                if max_bytes is not None and len(result) > max_bytes:
                    raise BudgetExceeded('实时消息超过传输预算')
                hold.resize(sys.getsizeof(result))
                yield result
            return
        hold = self.budget.reserve(0)
        blocks, length, used = [], 0, _BLOCK
        try:
            encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, **options)
            for text in encoder.iterencode(value):
                text_cost = sys.getsizeof(text)
                for offset in range(0, len(text), _BLOCK // 4):
                    chars = min(len(text) - offset, _BLOCK // 4)
                    temporary = text_cost + 8 * chars + 256
                    needed = len(blocks) * (_BLOCK + 128) + temporary + 1024
                    if needed > hold.size:
                        hold.resize(needed)
                    piece = text[offset:offset + chars].encode('utf-8')
                    if max_bytes is not None and length + len(piece) > max_bytes:
                        raise BudgetExceeded('实时消息超过传输预算')
                    length += len(piece)
                    if used + len(piece) <= _BLOCK:
                        blocks[-1][used:used + len(piece)] = piece
                        used += len(piece)
                        del piece
                        continue
                    data = memoryview(piece)
                    if used < _BLOCK:
                        count = min(len(data), _BLOCK - used)
                        blocks[-1][used:used + count] = data[:count]
                        used += count
                        data = data[count:]
                    if data:
                        needed += _BLOCK + 128
                        if needed > hold.size:
                            hold.resize(needed)
                        blocks.append(bytearray(_BLOCK))
                        used = len(data)
                        blocks[-1][:used] = data
                    del data, piece
            del text
            hold.resize(len(blocks) * (_BLOCK + 128) + length + 1024)
            blocks[-1] = memoryview(blocks[-1])[:used]
            result = b''.join(blocks)
            blocks.clear()
            hold.resize(sys.getsizeof(result))
            yield result
        finally:
            hold.release()
