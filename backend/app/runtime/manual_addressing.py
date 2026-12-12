"""Background host-memory scanner used by the Electron addressing window."""

from __future__ import annotations

from array import array
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby
import logging
import math
import os
import re
import struct
from tempfile import TemporaryFile
import threading
import time

import pymem
import pymem.memory
import psutil

from core.emulator.timer.process_scan import find_emulator_processes, list_processes
from core.emulator.timer.ak_memory_reader import AKMemoryReader
from ..storage_paths import data_root
from .host_access import HostAccess


_LOG = logging.getLogger(__name__)
CHUNK_BYTES = 4 * 1024 * 1024
_RESULT_MEMORY_BYTES = 32 * 1024 * 1024
_RESULT_TOTAL_BYTES = 128 * 1024 * 1024
_SCAN_TRANSIENT_BYTES = 64 * 1024 * 1024
_ADDRESS_BYTES = 8
MAX_RETURNED_CANDIDATES = 100
MAX_REQUEST_CLIENTS = 128
# Much longer than the bounded HTTP/Qt command lifetime; inactive pages expire.
REQUEST_CLIENT_TTL = 15 * 60
_MUTATIONS = frozenset({'start', 'refine', 'apply', 'cancel', 'authorize'})
_CLIENT_ID = re.compile(r'[A-Za-z0-9_-]{8,128}\Z')


def _scan_values(data: bytes, base: int, minimum: float, maximum: float) -> array:
    """Preserve the existing four-byte float scan and clock-structure alignment."""
    first = (0x28 - base) & 0xFF
    if first % 4:
        return array('Q')
    try:
        import numpy as np
    except ImportError:
        return array('Q', (base + offset for offset in range(first, len(data) - 3, 256)
                           if minimum <= struct.unpack_from('<f', data, offset)[0] <= maximum))
    values = np.frombuffer(data, count=len(data) // 4, dtype='<f4')[first // 4::64]
    hits = np.flatnonzero((values >= minimum) & (values <= maximum)).astype(np.uint64)
    hits *= 256
    hits += np.uint64(base + first)
    result = array('Q')
    result.frombytes(hits.tobytes())
    return result


class _ScanBudgetExceeded(ValueError):
    pass


class _Candidates:
    """An ordered address vector that can spill to a delete-on-close file."""

    def __init__(self):
        self._values = array('Q')
        self._file = None
        self._file_lock = threading.Lock()
        self._count = 0

    def __len__(self):
        return self._count

    def append_batch(self, addresses):
        total = (self._count + len(addresses)) * _ADDRESS_BYTES
        if total > _RESULT_TOTAL_BYTES:
            raise _ScanBudgetExceeded('扫描范围超出预算，请缩小范围后重试')
        if self._file is None and total <= _RESULT_MEMORY_BYTES:
            self._values.extend(addresses)
        else:
            try:
                if self._file is None:
                    directory = data_root() / 'cache' / 'addressing'
                    directory.mkdir(parents=True, exist_ok=True)
                    self._file = TemporaryFile(dir=directory, buffering=0)
                    self._values.tofile(self._file)
                    self._values = array('Q')
                addresses.tofile(self._file)
            except OSError as error:
                raise _ScanBudgetExceeded('无法暂存扫描结果，请缩小扫描范围或检查存储空间') from error
        self._count += len(addresses)

    def batch(self, start, count):
        if self._file is None:
            return self._values[start:start + count]
        count = min(count, self._count - start)
        result = array('Q')
        with self._file_lock:
            self._file.seek(start * _ADDRESS_BYTES)
            result.fromfile(self._file, count)
        return result

    def __iter__(self):
        if self._file is None:
            yield from self._values
            return
        for offset in range(0, self._count, 8192):
            yield from self.batch(offset, 8192)

    def close(self):
        if self._file is not None:
            self._file.close()
            self._file = None
        self._count = 0
        self._values = array('Q')


class ManualAddressing:
    def __init__(self, provider, *, context=lambda: 0) -> None:
        self._provider = provider
        self._context = context
        self._access = HostAccess(context)
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="host-addressing"
        )
        self._future = None
        self._cancel = threading.Event()
        self._generation = 0
        self._closed = False
        self._candidates = _Candidates()
        self._identity = None
        self._candidate_context = None
        self._request_watermarks: dict[str, tuple[int, float]] = {}
        self._mutation_owner: str | None = None
        self._state = {
            "state": "idle",
            "processName": "",
            "candidateCount": 0,
            "progress": 0,
            "error": "",
            "code": None,
            "requiresAdmin": False,
        }

    def call(self, operation: str, params: dict) -> dict:
        if not isinstance(operation, str) or not isinstance(params, dict):
            raise ValueError('寻址请求参数需要对象')
        if operation in _MUTATIONS:
            only_owned = params.get('onlyOwned', False)
            if operation == 'cancel' and (
                type(only_owned) is not bool or only_owned and 'clientId' not in params
            ):
                raise ValueError('页面关闭取消需要有效客户端标识和布尔所有权标记')
            # Gate and dispatch together. Even non-Qt callers cannot interleave
            # a newer cancellation between accepting and starting an old scan.
            with self._lock:
                current = self._accept_mutation(params)
                foreign_close = (operation == 'cancel' and only_owned
                                 and params.get('clientId') != self._mutation_owner)
                if not current or foreign_close:
                    return {'accepted': False, 'superseded': True,
                            'code': 'UI.REQUEST_REJECTED'}
                result = self._mutate(operation, params)
                self._mutation_owner = params.get('clientId')
                return result
        if operation == "processes":
            rows = list_processes()
            recommended = {row[1] for row in find_emulator_processes(rows)}
            return {
                "processes": [
                    {"name": name, "pid": pid, "recommended": pid in recommended}
                    for name, pid, _path in rows
                ]
            }
        if operation == "status":
            return self.status()
        raise ValueError("未知的寻址操作")

    def _accept_mutation(self, params: dict) -> bool:
        if 'clientId' not in params and 'operationSequence' not in params:
            return True  # Preserve the existing pure-Python API.
        client, sequence = params.get('clientId'), params.get('operationSequence')
        if (not isinstance(client, str) or _CLIENT_ID.fullmatch(client) is None
                or type(sequence) is not int or not 1 <= sequence < 2 ** 53):
            raise ValueError('寻址请求需要有效客户端标识和正整数操作序号')
        now = time.monotonic()
        self._request_watermarks = {
            key: record for key, record in self._request_watermarks.items()
            if now - record[1] < REQUEST_CLIENT_TTL
        }
        previous = self._request_watermarks.get(client)
        if previous is not None and sequence <= previous[0]:
            return False
        if previous is None and len(self._request_watermarks) >= MAX_REQUEST_CLIENTS:
            # Never evict a live cancellation watermark to admit another page.
            raise ValueError('寻址请求客户端过多，请稍后重试')
        self._request_watermarks[client] = sequence, now
        return True

    def _mutate(self, operation: str, params: dict) -> dict:
        if operation == "authorize":
            self._access.authorize(
                params.get("processName", self._state["processName"]),
                params.get("processId"),
            )
            return self.status()
        if operation == "cancel":
            self._access.cancel()
            with self._lock:
                self._cancel.set()
                self._generation += 1
                self._state = {**self._state, "state": "cancelled"}
            return self.status()
        if operation in {"start", "refine"}:
            return self._start(operation, params)
        if operation == "apply":
            return self._apply(params)
        raise ValueError("未知的寻址操作")

    def status(self) -> dict:
        with self._lock:
            access = self._access.status()
            return {
                **self._state,
                **access,
                "requiresAdmin": bool(self._state.get("requiresAdmin"))
                or access.get("requiresAdmin", False),
                "candidateCount": len(self._candidates),
                "candidates": [
                    hex(address)
                    for address in self._candidates.batch(0, MAX_RETURNED_CANDIDATES)
                ],
                "stopping": self._cancel.is_set()
                and self._future is not None
                and not self._future.done(),
            }

    def _start(self, operation: str, params: dict) -> dict:
        process = params.get("processName", self._state["processName"])
        process_id = params.get("processId", self._state.get("processId"))
        if not isinstance(process, str) or not process.strip() or len(process) > 260:
            raise ValueError("请选择有效的模拟器进程")
        if process_id is not None and (
            isinstance(process_id, bool)
            or not isinstance(process_id, int)
            or process_id <= 0
        ):
            raise ValueError("进程PID需要正整数")
        expected = None
        if process_id is not None:
            selected = psutil.Process(process_id)
            if selected.name().casefold() != process.casefold():
                raise ValueError("进程PID与名称不匹配，请刷新进程列表")
            expected = (process_id, selected.create_time())
        values = params.get("min"), params.get("max")
        if (
            any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                for value in values
            )
            or values[0] > values[1]
        ):
            raise ValueError("扫描范围需要有效数字，且最小值应小于或等于最大值")
        with self._lock:
            if self._closed:
                raise ValueError("寻址服务已关闭")
            if self._future is not None and not self._future.done():
                raise ValueError("上一轮寻址正在运行或停止，请稍候")
            if operation == "refine" and (
                not self._candidates
                or process != self._state["processName"]
                or self._candidate_context != self._context()
            ):
                raise ValueError("请先对这个进程完成首次扫描")
            previous = self._candidates if operation == "refine" else ()
            if operation == "start":
                self._candidates.close()
                self._identity = None
            self._generation += 1
            generation = self._generation
            self._cancel = threading.Event()
            self._state = {
                **self._state,
                "state": "scanning",
                "processName": process,
                "processId": process_id,
                "progress": 0,
                "error": "",
                "code": None,
                "requiresAdmin": False,
            }
            self._future = self._pool.submit(
                self._run,
                generation,
                process,
                *values,
                previous,
                self._cancel,
                expected,
                self._context(),
            )
        return self.status()

    def _run(
        self,
        generation,
        process,
        minimum,
        maximum,
        previous,
        cancel,
        expected=None,
        context=0,
    ):
        memory = None
        candidates = None
        try:
            process_id = expected[0] if expected is not None else None
            memory = self._access.open_process(process, process_id) or pymem.Pymem(
                process_id or process
            )
            identity = (
                memory.process_id,
                psutil.Process(memory.process_id).create_time(),
            )
            if expected is not None and identity != expected:
                raise ValueError("进程已重启，请刷新进程列表")
            if previous and identity != self._identity:
                raise ValueError("进程已重启，请重新执行首次扫描")
            if previous:
                candidates = self._refine(memory, previous, minimum, maximum, cancel)
            else:
                candidates = self._first_scan(memory, minimum, maximum, cancel)
            with self._lock:
                if generation == self._generation and not cancel.is_set():
                    if context != self._context():
                        self._state = {**self._state, "state": "expired"}
                        return
                    self._identity = identity
                    self._candidate_context = context
                    self._candidates.close()
                    if isinstance(candidates, _Candidates):
                        self._candidates, candidates = candidates, None
                    else:
                        self._candidates.append_batch(array('Q', sorted(candidates)))
                    self._state = {**self._state, "state": "ready", "progress": 100}
        except Exception as error:
            denied = (
                isinstance(error, (PermissionError, psutil.AccessDenied))
                or getattr(error, "winerror", None) == 5
            )
            # pymem exposes process-open failures through its own exception type.
            denied = denied or isinstance(error, pymem.exception.CouldNotOpenProcess)
            with self._lock:
                if generation == self._generation and not cancel.is_set():
                    self._state = {
                        **self._state,
                        "state": "error",
                        "error": str(error),
                        "code": "UI.REQUEST_REJECTED" if isinstance(error, _ScanBudgetExceeded) else "CAPTURE.READ_FAILED",
                        "requiresAdmin": denied,
                    }
            if not cancel.is_set():
                _LOG.exception(
                    "宿主内存寻址失败",
                    extra={
                        "evt": "runtime.addressing.scan",
                        "code": "CAPTURE.READ_FAILED",
                    },
                )
        finally:
            if isinstance(candidates, _Candidates):
                candidates.close()
            if memory is not None:
                try:
                    memory.close_process()
                except Exception:
                    _LOG.exception(
                        "宿主寻址进程句柄关闭失败",
                        extra={
                            "evt": "runtime.addressing.close",
                            "code": "UI.CALLBACK_FAILED",
                        },
                    )

    def _first_scan(self, memory, minimum, maximum, cancel):
        regions = []
        address = 0
        while not cancel.is_set():
            try:
                region = pymem.memory.virtual_query(memory.process_handle, address)
            except pymem.exception.WinAPIError:
                break
            following = int(region.BaseAddress or 0) + region.RegionSize
            if following <= address:
                break
            address = following
            if (
                region.State != 0x1000
                or not region.Protect & 0x66
                or region.RegionSize < 1024
            ):
                continue
            regions.append((int(region.BaseAddress), region.RegionSize))
        chunks = (
            (base + offset, min(CHUNK_BYTES, size - offset))
            for base, size in regions
            for offset in range(0, size, CHUNK_BYTES)
        )
        total = sum(size for _, size in regions)
        scanned = 0
        candidates = _Candidates()
        # Reserve two chunk widths per lane for the native buffer, decoded
        # alignment mask and compact results. Drain in address order.
        workers = max(1, min((os.cpu_count() or 1) * 2, _SCAN_TRANSIENT_BYTES // (2 * CHUNK_BYTES)))
        pending = deque()
        try:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="host-memory-scan") as pool:
                try:
                    while not cancel.is_set():
                        while len(pending) < workers and (item := next(chunks, None)) is not None:
                            base, size = item
                            future = pool.submit(self._read_chunk, memory.process_handle,
                                                 base, size, minimum, maximum)
                            pending.append((size, future))
                        if not pending:
                            break
                        size, future = pending.popleft()
                        candidates.append_batch(future.result())
                        scanned += size
                        if cancel.is_set():
                            break
                        with self._lock:
                            if cancel is self._cancel:
                                self._state = {
                                    **self._state,
                                    "progress": int(scanned / total * 100) if total else 100,
                                }
                finally:
                    # Retain the process handle until active reads finish.
                    for _, future in pending:
                        future.cancel()
            return candidates
        except BaseException:
            candidates.close()
            raise

    @staticmethod
    def _read_chunk(handle, base, size, minimum, maximum):
        try:
            data = pymem.memory.read_bytes(handle, base, size)
        except pymem.exception.WinAPIError:
            return array('Q')
        return _scan_values(data, base, minimum, maximum)

    @staticmethod
    def _refine(memory, previous, minimum, maximum, cancel):
        survivors = _Candidates()
        try:
            for page_start, addresses in groupby(previous, key=lambda address: address & ~0xFFF):
                if cancel.is_set():
                    break
                try:
                    page = pymem.memory.read_bytes(memory.process_handle, page_start, 0x1000)
                except pymem.exception.WinAPIError:
                    page = None
                batch = array('Q')
                for address in addresses:
                    try:
                        data = (page[address - page_start:address - page_start + 4] if page is not None
                                else pymem.memory.read_bytes(memory.process_handle, address, 4))
                        if minimum <= struct.unpack('<f', data)[0] <= maximum:
                            batch.append(address)
                    except pymem.exception.WinAPIError:
                        continue
                survivors.append_batch(batch)
            return survivors
        except BaseException:
            survivors.close()
            raise

    def _apply(self, params):
        address = params.get("address")
        if not isinstance(address, str):
            raise ValueError("请选择或输入有效的十六进制地址")
        try:
            value = int(address, 16)
        except ValueError as error:
            raise ValueError("时间地址需要十六进制数字") from error
        if not 0x14 < value < 1 << 64:
            raise ValueError("时间地址超出有效范围")
        with self._lock:
            if self._closed or (self._future is not None and not self._future.done()):
                raise ValueError("寻址任务正在执行或服务已关闭")
            process = params.get("processName", self._state["processName"])
            process_id = params.get("processId", self._state.get("processId"))
            if (
                not isinstance(process, str)
                or not process.strip()
                or len(process) > 260
            ):
                raise ValueError("请选择有效的模拟器进程")
            if process_id is not None and (
                isinstance(process_id, bool)
                or not isinstance(process_id, int)
                or process_id <= 0
            ):
                raise ValueError("进程PID需要正整数")
        memory = self._access.open_process(process, process_id)
        if memory is None and process_id is not None:
            selected = psutil.Process(process_id)
            if selected.name().casefold() != process.casefold():
                raise ValueError("进程PID与名称不匹配，请刷新进程列表")
            memory = pymem.Pymem(process_id)
        if memory is not None:
            identity = (
                memory.process_id,
                psutil.Process(memory.process_id).create_time(),
            )
            if self._identity is not None and (
                identity != self._identity or self._candidate_context != self._context()
            ):
                memory.close_process()
                raise ValueError("目标进程已改变，请重新扫描")
            reader = AKMemoryReader(process)
            reader.pm = memory
            return self._provider.configure_host_reader(process, reader, hex(value))
        return self._provider.apply_hook(process, hex(value))

    def close(self) -> bool:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._generation += 1
                self._cancel.set()
                self._pool.shutdown(wait=False, cancel_futures=True)
            access_stopped = self._access.close()
            scan_stopped = self._future is None or self._future.done()
            if scan_stopped:
                self._candidates.close()
            return access_stopped and scan_stopped
