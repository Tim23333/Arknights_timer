"""Bound reusable resource memory while requests retain live Python objects."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import Future, TimeoutError
from contextlib import contextmanager
import sys
import threading
from weakref import WeakValueDictionary, finalize

from .budget import BudgetExceeded, ByteBudget, Reservation

MiB = 1024 * 1024


class WeakDict(dict):
    __slots__ = ('__weakref__',)


def deep_size(value: object) -> int:
    """Measure retained builtin containers once per object identity."""
    visited: set[int] = set()
    pending = [value]
    size = 0
    while pending:
        item = pending.pop()
        identity = id(item)
        if identity in visited:
            continue
        visited.add(identity)
        size += sys.getsizeof(item)
        if isinstance(item, dict):
            pending.extend(item)
            pending.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            pending.extend(item)
    return size


def json_peak(raw_bytes: int) -> int:
    # Small dict/list containers dominate valid dense JSON. Reserve the raw
    # bytes, decoded text, Python objects and measurement's identity set.
    return 65536 + 48 * raw_bytes


class _CacheReservation:
    def __init__(self, cache: WeightedCache, reservation: Reservation) -> None:
        self._cache, self._reservation = cache, reservation
        self._committed = False

    @property
    def size(self) -> int:
        return self._reservation.size

    def resize(self, size: int) -> None:
        # Temporary work may reduce its charge after decoding. Retained
        # objects use keep(), which also checks the strong-retention target.
        if self._committed:
            raise RuntimeError('长期资源预留不能直接调整')
        self._reservation.resize(size)

    def keep(self, size: int) -> None:
        with self._cache._lock:
            if self._committed:
                raise RuntimeError('资源预留已转为长期持有')
            if type(size) is not int or not 0 <= size <= self.size:
                raise BudgetExceeded('后台资源实际大小超出装载预留')
            self._reservation.resize(size)
            self._committed = True
            self._cache._retained += size
            self._cache._trim()

    def release(self) -> None:
        with self._cache._lock:
            if self._committed:
                self._cache._retained -= self.size
                self._committed = False
            self._reservation.release()

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        self.release()


def _release(reservation: _CacheReservation, cleanup) -> None:
    try:
        if cleanup is not None:
            cleanup()
    finally:
        reservation.release()


class WeightedCache:
    """Weak live index plus byte-bounded strong LRU and single-flight loads."""

    def __init__(self, limit: int, *, peak_limit: int | None = None, max_entries: int = 48, max_loads: int = 2,
                 max_waiters: int = 16, max_live: int = 96, wait_timeout: float = 2.0) -> None:
        if not 0 < max_entries <= max_live or max_loads < 1 or max_waiters < 0 or wait_timeout <= 0:
            raise ValueError('资源缓存配置无效')
        peak_limit = limit if peak_limit is None else peak_limit
        if type(limit) is not int or type(peak_limit) is not int or not 0 < limit <= peak_limit:
            raise ValueError('后台资源保留目标或加载峰值无效')
        self._retain_target = limit
        self._budget = ByteBudget(peak_limit, name='后台可重载资源')
        self._retained = 0
        self._max_entries = max_entries
        self._max_live = max_live
        self._max_loads = max_loads
        self._max_waiters = max_waiters
        self._wait_timeout = wait_timeout
        self._idle: OrderedDict = OrderedDict()
        self._live = WeakValueDictionary()
        self._flights: dict[object, Future] = {}
        self._lock = threading.RLock()
        self._capacity = threading.Condition(self._lock)
        self._thread = threading.local()
        self._loads = self._waiting = 0

    def reserve(self, amount: int) -> _CacheReservation:
        with self._lock:
            while self._idle and self._budget.stats()['reserved'] + amount > self._budget.limit:
                self._idle.popitem(last=False)
            return _CacheReservation(self, self._budget.reserve(amount))

    @contextmanager
    def slot(self):
        depth = getattr(self._thread, 'depth', 0)
        with self._lock:
            if depth == 0:
                if self._loads >= self._max_loads:
                    if self._waiting >= self._max_waiters:
                        raise BudgetExceeded('后台资源正在加载，请稍后重试')
                    self._waiting += 1
                    try:
                        if not self._capacity.wait_for(lambda: self._loads < self._max_loads, self._wait_timeout):
                            raise BudgetExceeded('后台资源正在加载，请稍后重试')
                    finally:
                        self._waiting -= 1
                self._loads += 1
        self._thread.depth = depth + 1
        try:
            yield
        finally:
            self._thread.depth = depth
            if depth == 0:
                with self._lock:
                    self._loads -= 1
                    self._capacity.notify_all()

    @contextmanager
    def work(self, peak: int):
        with self.slot(), self.reserve(peak) as reservation:
            yield reservation

    def _retain(self, key, value) -> None:
        self._idle[key] = value
        self._idle.move_to_end(key)
        self._trim()

    def _trim(self) -> None:
        while self._idle and (len(self._idle) > self._max_entries or self._retained > self._retain_target):
            self._idle.popitem(last=False)

    def get(self, key, *, peak: int, load, weight, cleanup=None):
        with self._lock:
            value = self._live.get(key)
            if value is not None:
                self._retain(key, value)
                return value
            future = self._flights.get(key)
            if future is not None:
                if getattr(self._thread, 'depth', 0) or self._waiting >= self._max_waiters:
                    raise BudgetExceeded('等待后台资源的请求过多，请稍后重试')
                self._waiting += 1
            else:
                while self._idle and len(self._live) + len(self._flights) >= self._max_live:
                    self._idle.popitem(last=False)
                if len(self._live) + len(self._flights) >= self._max_live:
                    raise BudgetExceeded('后台资源同时打开数量达到上限，请稍后重试')
                self._flights[key] = Future()
        if future is not None:
            try:
                # Distinguish waiting timeouts from an exception raised by load().
                try:
                    return future.result(timeout=self._wait_timeout)
                except TimeoutError as error:
                    if future.done():
                        return future.result()
                    raise BudgetExceeded('等待后台资源加载超时，请稍后重试') from error
            finally:
                with self._lock:
                    self._waiting -= 1
        return self._load(key, peak, load, weight, cleanup)

    def _load(self, key, peak, load, weight, cleanup):
        reservation = dispose = None
        try:
            with self.slot():
                reservation = self.reserve(peak)
                value = load()
                dispose = cleanup(value) if cleanup is not None else None
                kept = weight(value) if callable(weight) else weight
                if type(kept) is not int or not 0 <= kept <= peak:
                    raise BudgetExceeded('后台资源实际大小超出装载预留')
                reservation.keep(kept)
                with self._lock:
                    # Register the finalizer before publishing either index.
                    finalize(value, _release, reservation, dispose)
                    reservation = dispose = None
                    self._live[key] = value
                    self._retain(key, value)
                    self._flights.pop(key).set_result(value)
                return value
        except BaseException as error:
            with self._lock:
                self._flights.pop(key).set_exception(error)
            raise
        finally:
            if reservation is not None:
                _release(reservation, dispose)

    def clear(self, match=None) -> None:
        with self._lock:
            if match is None:
                self._idle.clear()
            else:
                for key in tuple(self._idle):
                    if match(key):
                        del self._idle[key]

    def stats(self) -> dict:
        with self._lock:
            return {**self._budget.stats(), 'retentionTarget': self._retain_target, 'retained': self._retained,
                    'live': len(self._live), 'cached': len(self._idle),
                    'loading': self._loads, 'waiting': self._waiting}

    def live_keys(self) -> tuple:
        with self._lock:
            return tuple(self._live.keys())


resource_cache = WeightedCache(256 * MiB, peak_limit=768 * MiB)
