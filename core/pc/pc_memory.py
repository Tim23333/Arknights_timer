"""Read Windows x64 bytes and decode fields from a known PC object address."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path, PureWindowsPath
from struct import Struct
import sys
from threading import Lock

from tools.game_data import load_offsets


_QUERY_LIMITED = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
_QUERY = 0x0400  # PROCESS_QUERY_INFORMATION
_READ = 0x0010  # PROCESS_VM_READ
_AMD64 = 0x8664  # IMAGE_FILE_MACHINE_AMD64
_MAX_READ_BYTES = 4 * 1024 * 1024
_SMALL_READ_BYTES = 4096
_NATIVE_BATCH_LIMIT = 128
_FIELD_TYPES = {
    'u8': Struct('<B'),
    'i32': Struct('<i'),
    'u32': Struct('<I'),
    'i64': Struct('<q'),
    'u64': Struct('<Q'),
    'f32': Struct('<f'),
    'f64': Struct('<d'),
}

class _NativeRequest(ctypes.Structure):
    _fields_ = ('address', ctypes.c_uint64), ('size', ctypes.c_uint32), ('destination', ctypes.c_uint32)


class _NativeField(ctypes.Structure):
    _fields_ = ('offset', ctypes.c_uint32), ('width', ctypes.c_uint32)


class _NativeOperation(ctypes.Structure):
    _fields_ = [('address', ctypes.c_uint64)] + [(key, ctypes.c_uint32) for key in (
        'kind', 'reference', 'pointer_offset', 'argument', 'size', 'destination')]


class _BuffMembership(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ('owner', 'double', 'list', 'array')] + [
        ('count', ctypes.c_uint32), ('version', ctypes.c_uint32)]

@lru_cache(maxsize=1)
def native_library():
    if sys.platform != 'win32':
        return None
    source = Path(__file__).resolve()
    paths = (source.with_name('pc_native_batch.dll'),
             source.parents[2] / 'backend' / 'build' / 'pc_native_batch' / 'release' / 'pc_native_batch.dll')
    for path in paths:
        if path.is_file():
            try:
                return ctypes.CDLL(str(path))
            except OSError:
                continue
    return None


@lru_cache(maxsize=1)
def _native_batch_function():
    function = getattr(native_library(), 'pc_read_batch', None)
    if function is not None:
        function.argtypes = (wintypes.HANDLE, ctypes.POINTER(_NativeRequest), ctypes.c_size_t,
            ctypes.POINTER(_NativeField), ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p)
        function.restype = ctypes.c_size_t
    return function


@lru_cache(maxsize=1)
def _native_chain_function():
    function = getattr(native_library(), 'pc_execute_chain', None)
    if function is not None:
        function.argtypes = (wintypes.HANDLE, ctypes.POINTER(_NativeOperation), ctypes.c_size_t,
                             ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p)
        function.restype = ctypes.c_size_t
    return function


@lru_cache(maxsize=1)
def _native_buff_function():
    function = getattr(native_library(), 'pc_read_buff_membership', None)
    if function is not None:
        function.argtypes = (wintypes.HANDLE, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.POINTER(_BuffMembership), ctypes.POINTER(ctypes.c_uint64), ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t))
        function.restype = ctypes.c_int32
    return function


@lru_cache(maxsize=128)
def _native_fields(fields):
    return (_NativeField * len(fields))(*(_NativeField(offset, width) for offset, width in fields)) if fields else None


@lru_cache(maxsize=1)
def _kernel():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.IsWow64Process2.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(wintypes.USHORT), ctypes.POINTER(wintypes.USHORT),
    )
    kernel.IsWow64Process2.restype = wintypes.BOOL
    kernel.K32EnumProcessModules.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel.K32EnumProcessModules.restype = wintypes.BOOL
    kernel.K32GetModuleFileNameExW.argtypes = (
        wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD,
    )
    kernel.K32GetModuleFileNameExW.restype = wintypes.DWORD
    kernel.ReadProcessMemory.argtypes = (
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    )
    kernel.ReadProcessMemory.restype = wintypes.BOOL
    return kernel


@contextmanager
def _process_handle(pid, access):
    if sys.platform != 'win32' or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise OSError('需要 64 位 Windows Python')
    if not 0 < pid < 2**32:
        raise ValueError('PID 超出有效范围')
    kernel = _kernel()
    handle = kernel.OpenProcess(access, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield handle
    finally:
        kernel.CloseHandle(handle)


def _image_path(handle):
    buffer = ctypes.create_unicode_buffer(32768)
    length = wintypes.DWORD(len(buffer))
    if not _kernel().QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
        raise ctypes.WinError(ctypes.get_last_error())
    return PureWindowsPath(buffer.value)


def query_process_image(pid):
    """Identify a process with query rights only."""
    with _process_handle(pid, _QUERY_LIMITED) as handle:
        return _image_path(handle)


class WindowsProcessMemory:
    """Exact, bounded reads while a read-only Windows handle is owned."""

    @classmethod
    @contextmanager
    def open(cls, pid, *, expected_image):
        """Open a known process under the caller's current Windows permissions."""
        with _process_handle(pid, _QUERY | _READ) as handle:
            with cls.borrow(handle, expected_image=expected_image) as memory:
                yield memory

    @classmethod
    @contextmanager
    def borrow(cls, handle, *, expected_image):
        """Validate a read-only grant whose owner retains handle ownership."""
        image_path = _image_path(handle)
        if image_path != PureWindowsPath(expected_image):
            raise OSError(f'目标进程映像不匹配：{image_path}')
        process_machine, native_machine = wintypes.USHORT(), wintypes.USHORT()
        if not _kernel().IsWow64Process2(
            handle, ctypes.byref(process_machine), ctypes.byref(native_machine),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if (process_machine.value or native_machine.value) != _AMD64:
            raise OSError('目标进程不是 Windows x64')
        memory = cls(handle, image_path)
        try:
            yield memory
        finally:
            with memory._lock:
                memory._handle = None

    def __init__(self, handle, image_path):
        self._handle = handle
        self._image_path = image_path
        self._lock = Lock()
        self._read_buffer = ctypes.create_string_buffer(_SMALL_READ_BYTES)
        self._read_size = ctypes.c_size_t()
        self._native_batch = _native_batch_function() if os.environ.get('BREEZE_PC_NATIVE', '1') != '0' else None

    @property
    def native_batches(self):
        return self._native_batch is not None

    @contextmanager
    def parallel_reader(self):
        # The connection's ExitStack closes these readers before the owner
        # closes the borrowed handle. Calls within each lane have private buffers.
        with self._active_handle() as handle:
            reader = WindowsProcessMemory(handle, self._image_path)
        try:
            yield reader
        finally:
            with reader._lock:
                reader._handle = None

    def read_native_batch(self, requests, fields=()):
        function = self._native_batch
        count = len(requests)
        if function is None or not 2 <= count <= _NATIVE_BATCH_LIMIT:
            return None
        offsets, total = [], 0
        entries = (_NativeRequest * count)()
        lane_width = len(fields) * 8
        for index, (address, size) in enumerate(requests):
            if not 0 < size <= _MAX_READ_BYTES or not 0 < address <= 2**64 - size:
                return None
            offsets.append(total)
            entries[index] = _NativeRequest(address, size, total)
            total += lane_width or size
            if total > _MAX_READ_BYTES:
                return None
        output = ctypes.create_string_buffer(total)
        statuses = (ctypes.c_ubyte * count)()
        plan = _native_fields(fields)
        with self._active_handle() as handle:
            calls = function(handle, entries, count, plan, len(fields), output, total, statuses)
        if calls == ctypes.c_size_t(-1).value:
            return None
        raw = output.raw
        values = [raw[offset:offset + (lane_width or size)] if ok else None
                  for offset, (_, size), ok in zip(offsets, requests, statuses)]
        return values, calls

    def execute_native_chain(self, operations):
        function = _native_chain_function() if self._native_batch is not None else None
        count = len(operations)
        if function is None or not 1 <= count <= 8192:
            return None
        entries = (_NativeOperation * count)()
        slots = []
        total = 0
        for index, (kind, *args) in enumerate(operations):
            if kind == 'direct':
                address, size = args
                entry = (address, 0, 0, 0, 0, size, total)
            elif kind == 'deref':
                reference, offset, addend, size = args
                entry = (0, 1, reference, offset, addend, size, total)
            elif kind == 'array_ptr':
                reference, offset, index_offset = args
                size = 8
                entry = (0, 2, reference, offset, index_offset, size, total)
            else:
                return None
            if size <= 0 or total + size > _MAX_READ_BYTES or any(v < 0 for v in entry):
                return None
            entries[index] = _NativeOperation(*entry)
            slots.append((total, total + size))
            total += size
        output = ctypes.create_string_buffer(total)
        statuses = (ctypes.c_ubyte * count)()
        with self._active_handle() as handle:
            calls = function(handle, entries, count, output, total, statuses)
        if calls == ctypes.c_size_t(-1).value:
            return None
        raw = output.raw
        return [raw[start:end] if ok else None for (start, end), ok in zip(slots, statuses)], calls

    def read_native_buff_membership(self, entity, container_offset, buffs_offset):
        function = _native_buff_function() if self._native_batch is not None else None
        if function is None:
            return None
        head, calls = _BuffMembership(), ctypes.c_size_t()
        items = (ctypes.c_uint64 * 512)()
        with self._active_handle() as handle:
            status = function(handle, entity, container_offset, buffs_offset, ctypes.byref(head),
                              items, len(items), ctypes.byref(calls))
        result = (head.owner, bytes(head), tuple(items[:head.count])) if status == 0 else False
        return result, calls.value

    @contextmanager
    def _active_handle(self):
        with self._lock:
            if self._handle is None:
                raise OSError('只读进程句柄已关闭')
            yield self._handle

    def image_base(self):
        """Return the main module address after checking its image identity."""
        kernel = _kernel()
        module = wintypes.HMODULE()
        needed = wintypes.DWORD()
        path = ctypes.create_unicode_buffer(32768)
        with self._active_handle() as handle:
            if not kernel.K32EnumProcessModules(
                handle, ctypes.byref(module), ctypes.sizeof(module), ctypes.byref(needed),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            if needed.value < ctypes.sizeof(module) or not module.value:
                raise OSError('未找到主映像模块')
            if not kernel.K32GetModuleFileNameExW(handle, module, path, len(path)):
                raise ctypes.WinError(ctypes.get_last_error())
        if PureWindowsPath(path.value) != self._image_path:
            raise OSError(f'主模块与已确认的进程映像不一致：{path.value}')
        return module.value

    def module_base(self, image):
        """Locate a module by its exact loaded image path."""
        kernel = _kernel()
        modules = (wintypes.HMODULE * 1024)()
        needed = wintypes.DWORD()
        path = ctypes.create_unicode_buffer(32768)
        with self._active_handle() as handle:
            if not kernel.K32EnumProcessModules(handle, modules, ctypes.sizeof(modules), ctypes.byref(needed)):
                raise ctypes.WinError(ctypes.get_last_error())
            if needed.value > ctypes.sizeof(modules):
                raise OSError('进程模块列表超过读取上限')
            for module in modules[:needed.value // ctypes.sizeof(wintypes.HMODULE)]:
                if (kernel.K32GetModuleFileNameExW(handle, module, path, len(path))
                        and PureWindowsPath(path.value) == PureWindowsPath(image)):
                    return module
        raise OSError(f'当前游戏进程未加载 {PureWindowsPath(image).name}')

    def read(self, address, size):
        if not 0 < size <= _MAX_READ_BYTES or not 0 < address <= 2**64 - size:
            raise ValueError('内存读取范围无效')
        with self._active_handle() as handle:
            buffer = self._read_buffer if size <= _SMALL_READ_BYTES else ctypes.create_string_buffer(size)
            read_size = self._read_size
            read_size.value = 0
            if not _kernel().ReadProcessMemory(
                handle, address, buffer, size, ctypes.byref(read_size),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            if read_size.value != size:
                raise OSError(f'只读取了 {read_size.value}/{size} 字节')
            return buffer[:size]


@dataclass(frozen=True, slots=True)
class PcFieldLayout:
    """A single contiguous read of explicitly typed fields from a PC layout."""

    _start: int
    _size: int
    _fields: tuple[tuple[str, int, Struct], ...]

    @classmethod
    def from_bundle(cls, structure, field_types):
        """Load a structure and compile named scalar fields from the PC data bundle."""
        profile = load_offsets('pc_x64')
        if profile is None:
            raise FileNotFoundError('找不到 game_data 中的 pc_x64 偏移配置')
        return cls.from_profile(profile, structure, field_types)

    @classmethod
    def from_profile(cls, profile, structure, field_types):
        """Compile fields from a PC profile already accepted by the reader."""
        if profile.get('platform') != 'pc_x64':
            raise ValueError('PC 字段必须使用 pc_x64 偏移配置')
        if profile.get('schema_version') != 1:
            raise ValueError('不支持的 pc_x64 偏移配置版本')
        offsets = profile['classes'][structure]
        if not field_types:
            raise ValueError('至少指定一个要读取的字段')

        fields = []
        for name, field_type in field_types.items():
            decoder = _FIELD_TYPES[field_type]
            value = offsets[name]
            offset = int(value, 16) if isinstance(value, str) else value
            if type(offset) is not int or not 0 <= offset <= _MAX_READ_BYTES - decoder.size:
                raise ValueError(f'{structure}.{name} 的偏移无效')
            fields.append((name, offset, decoder))

        start = min(offset for _, offset, _ in fields)
        stop = max(offset + decoder.size for _, offset, decoder in fields)
        return cls(start, stop - start, tuple(fields))

    def _request(self, object_address):
        if not 0 < object_address <= 2**64 - self._start - self._size:
            raise ValueError('对象地址超出有效范围')
        return object_address + self._start, self._size

    def _decode(self, raw):
        if raw is None or len(raw) != self._size:
            raise OSError(f'字段读取长度不完整：{len(raw or b"")}/{self._size} 字节')
        return {
            name: decoder.unpack_from(raw, offset - self._start)[0]
            for name, offset, decoder in self._fields
        }

    def read(self, memory, object_address):
        """Decode a caller-validated object address using the supplied read source."""
        return self._decode(memory.read(*self._request(object_address)))

    def read_many(self, memory, addresses, *, allow_missing=False):
        requests = [self._request(address) for address in addresses]

        def missing(raw):
            return None if allow_missing else self._decode(raw)

        native = getattr(memory, 'batch_layout', None)
        if native is not None:
            lanes = native(requests, tuple((offset - self._start, decoder.size) for _, offset, decoder in self._fields))
            if lanes is not None:
                return [{name: decoder.unpack_from(raw, index * 8)[0]
                         for index, (name, _, decoder) in enumerate(self._fields)}
                        if raw is not None else missing(raw) for raw in lanes]
        return [self._decode(raw) if raw is not None else missing(raw) for raw in memory.batch_read(requests)]
