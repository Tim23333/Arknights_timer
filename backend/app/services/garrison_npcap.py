"""Read-only Windows Npcap adapter. Handles are confined to the worker thread."""
from __future__ import annotations

import ctypes as c
import os
from dataclasses import dataclass
from pathlib import Path

from .garrison_packets import SUPPORTED_LINKS, Segment, decode_segment


class SourceError(RuntimeError):
    """A stable status understood by the protocol worker."""


@dataclass(frozen=True)
class Observed:
    micros: int
    segment: Segment


class _Device(c.Structure):
    pass


_DevicePtr = c.POINTER(_Device)
_Device._fields_ = [('next', _DevicePtr), ('name', c.c_char_p), ('description', c.c_char_p),
                    ('addresses', c.c_void_p), ('flags', c.c_uint32)]


class _Header(c.Structure):
    # Windows timeval remains a pair of 32-bit longs on x64.
    _fields_ = [('seconds', c.c_int32), ('micros', c.c_int32),
                ('caplen', c.c_uint32), ('wirelen', c.c_uint32)]


class _Stats(c.Structure):
    _fields_ = [(name, c.c_uint32) for name in ('recv', 'drop', 'ifdrop', 'capt', 'sent', 'netdrop')]


_Handle = c.c_void_p
_Bytes = c.POINTER(c.c_ubyte)
_CharBuffer = c.POINTER(c.c_char)
_HeaderPtr = c.POINTER(_Header)
_SNAPLEN = 262144


def _system_dll() -> c.CDLL:
    if os.name != 'nt':
        raise SourceError('npcap_missing')
    system = c.create_unicode_buffer(32768)
    length = c.windll.kernel32.GetSystemDirectoryW(system, len(system))
    if not 0 < length < len(system):
        raise SourceError('capture_unavailable')
    path = Path(system.value) / 'Npcap' / 'wpcap.dll'
    try:
        path.stat()
        # Resolve Packet.dll alongside wpcap.dll; never search cwd or PATH.
        return c.CDLL(str(path), winmode=0x100 | 0x800)
    except FileNotFoundError as exc:
        reason = 'capture_unavailable' if getattr(exc, 'winerror', None) == 126 else 'npcap_missing'
        raise SourceError(reason) from exc
    except PermissionError as exc:
        raise SourceError('npcap_permission') from exc
    except OSError as exc:
        raise SourceError('capture_unavailable') from exc


def _check_access() -> None:
    """Honor the driver's AdminOnly ACL before its automatic UAC helper opens."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r'SYSTEM\CurrentControlSet\Services\npcap\Parameters') as key:
            restricted = winreg.QueryValueEx(key, 'AdminOnly')[0]
    except FileNotFoundError:
        return
    except PermissionError as exc:
        raise SourceError('npcap_permission') from exc
    except OSError as exc:
        raise SourceError('capture_unavailable') from exc
    if restricted and not c.windll.shell32.IsUserAnAdmin():
        raise SourceError('npcap_permission')


class Npcap:
    def __init__(self):
        lib = _system_dll()
        signatures = {
            'pcap_lib_version': (c.c_char_p, []),
            'pcap_findalldevs': (c.c_int, [c.POINTER(_DevicePtr), _CharBuffer]),
            'pcap_freealldevs': (None, [_DevicePtr]),
            'pcap_create': (_Handle, [c.c_char_p, _CharBuffer]),
            'pcap_set_snaplen': (c.c_int, [_Handle, c.c_int]),
            'pcap_set_promisc': (c.c_int, [_Handle, c.c_int]),
            'pcap_set_timeout': (c.c_int, [_Handle, c.c_int]),
            'pcap_set_immediate_mode': (c.c_int, [_Handle, c.c_int]),
            'pcap_activate': (c.c_int, [_Handle]),
            'pcap_datalink': (c.c_int, [_Handle]),
            'pcap_setnonblock': (c.c_int, [_Handle, c.c_int, _CharBuffer]),
            'pcap_next_ex': (c.c_int, [_Handle, c.POINTER(_HeaderPtr), c.POINTER(_Bytes)]),
            'pcap_stats': (c.c_int, [_Handle, c.POINTER(_Stats)]),
            'pcap_close': (None, [_Handle]),
        }
        try:
            for name, (result, args) in signatures.items():
                function = getattr(lib, name)
                function.restype, function.argtypes = result, args
        except AttributeError as exc:
            raise SourceError('capture_unavailable') from exc
        if not (lib.pcap_lib_version() or b'').lower().startswith(b'npcap '):
            raise SourceError('npcap_missing')
        self._lib = lib

    def devices(self) -> set[bytes]:
        _check_access()
        first = _DevicePtr()
        error = c.create_string_buffer(256)
        if self._lib.pcap_findalldevs(c.byref(first), error) < 0:
            raise SourceError('capture_unavailable')
        try:
            names = set()
            current = first
            while current:
                item = current.contents
                if item.name and item.name.lower().startswith(b'\\device\\npf_'):
                    names.add(item.name)
                current = item.next
            return names
        finally:
            if first:
                self._lib.pcap_freealldevs(first)

    def open(self, name: bytes) -> NativeAdapter:
        lib = self._lib
        error = c.create_string_buffer(256)
        handle = lib.pcap_create(name, error)
        if not handle:
            raise SourceError('capture_unavailable')
        try:
            for option, value in ((lib.pcap_set_snaplen, _SNAPLEN), (lib.pcap_set_promisc, 0),
                                  (lib.pcap_set_timeout, 50), (lib.pcap_set_immediate_mode, 1)):
                if option(handle, value) < 0:
                    raise SourceError('capture_unavailable')
            result = lib.pcap_activate(handle)
            if result in (-8, -11):
                raise SourceError('npcap_permission')
            if result in (-5, -9):
                raise SourceError('waiting_adapter')
            if result < 0 or lib.pcap_setnonblock(handle, 1, error) < 0:
                raise SourceError('capture_unavailable')
            link = lib.pcap_datalink(handle)
            if link not in SUPPORTED_LINKS:
                raise SourceError('waiting_adapter')
            return NativeAdapter(lib, handle, link)
        except BaseException:
            lib.pcap_close(handle)
            raise


class NativeAdapter:
    def __init__(self, lib: c.CDLL, handle: int, link: int):
        self.lib, self.handle, self.link = lib, handle, link
        self.header, self.payload = _HeaderPtr(), _Bytes()

    def read(self) -> Observed | bool | None:
        result = self.lib.pcap_next_ex(self.handle, c.byref(self.header), c.byref(self.payload))
        if result == 0:
            return None
        if result != 1:
            raise SourceError('capture_unavailable')
        header = self.header.contents
        if not 0 < header.caplen == header.wirelen <= _SNAPLEN:
            return False
        segment = decode_segment(self.link, c.string_at(self.payload, header.caplen))
        return Observed(header.seconds * 1_000_000 + header.micros, segment) if segment else False

    def lost(self) -> int | None:
        stats = _Stats()
        if self.lib.pcap_stats(self.handle, c.byref(stats)) < 0:
            # Some capture devices can read packets but do not provide counters.
            return None
        return stats.drop + stats.ifdrop

    def close(self) -> None:
        if self.handle:
            self.lib.pcap_close(self.handle)
            self.handle = None
