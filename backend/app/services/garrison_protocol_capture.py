"""Run opt-in passive protocol collection on the selected Android game socket."""
from collections import OrderedDict, deque
from dataclasses import dataclass
from io import BufferedReader, RawIOBase
from pathlib import Path
from queue import Empty, Full, Queue
import logging
import re
import shlex
import subprocess
import threading
from time import monotonic
from typing import BinaryIO, Callable

from core.emulator.enemy_health.memcore import MemCore

from .garrison_packets import Endpoint, Flow, PcapError, PcapReader, Segment, canonical_address
from .garrison_protocol_report import MatchScope, OPENING_WAIT_SECONDS, ProtocolAnalysis


_LOG = logging.getLogger(__name__)
_PROTOCOL_CODES = {
    'invalid_capture': 'CAPTURE.READ_FAILED',
    'capture_unavailable': 'CAPTURE.SOURCE_UNAVAILABLE',
    'device_error': 'ADB.PROBE_FAILED',
    'worker_failed': 'ENGINE.WORKER_CRASH_LOOP',
}


_LOBBY_PORT, _BATTLE_PORT = 6001, 6101
_PORTS = (_LOBBY_PORT, _BATTLE_PORT)
_DISCOVER_SECONDS = 2.0
_DISCOVER_LOADING_SECONDS = .25
_SNAPSHOT_SECONDS = .5
_SCOPE_GRACE_SECONDS = 1.0
_OPENING_PACKETS = 128
_LOBBY_CAPTURE_SECONDS = 300.0
_EXACT_LISTENER_WAIT = 1.0
_BINARY_PROBE = b'AKPCAP\r\x00\r\n'
_CRLF_PROBE = _BINARY_PROBE.replace(b'\n', b'\r\n')
_OWNER = r'\("(?:[^"\\]|\\.)*",pid=(\d+),fd=\d+\)'
_OWNERS = re.compile(r'users:\(' + _OWNER + '(?:,' + _OWNER + r')*\)')
_PCAP_COUNTS = re.compile(rb'^\s*(\d{1,15}) packets? (captured|received by filter|dropped by kernel|dropped by interface)\s*$')
_COUNT_NAMES = {b'captured': 'captured', b'received by filter': 'received', b'dropped by kernel': 'kernel_dropped',
                b'dropped by interface': 'interface_dropped'}

# A/B 两种抓包方式。auto = 包内 tcpdump 优先、设备自带兜底；builtin = 包内自研抓包器。
PACKET_TOOLS = ('auto', 'builtin')
_GUEST_DIR = '/data/local/.timeline-garrison'
_GUEST_TCPDUMP = _GUEST_DIR + '/tcpdump'
_GUEST_SNIFF = _GUEST_DIR + '/sniff'
_PUSH_RETRY_SECONDS = 60.0        # 推送失败后的重试冷却，避免每次采样都重推


def packet_tool_probe(tool: str) -> str:
    """设备端可用性探测命令；最后一行必须是 uid，供调用方判断 root。"""
    if tool == 'builtin':
        return f'[ -x {_GUEST_SNIFF} ] && command -v ss && id -u'
    # A 方案：包内 tcpdump 优先，缺失时用设备自带 tcpdump。
    return f'( [ -x {_GUEST_TCPDUMP} ] || command -v tcpdump ) && command -v ss && id -u'


def packet_tool_binary(tool: str) -> str:
    return _GUEST_SNIFF if tool == 'builtin' else _GUEST_TCPDUMP


# 构建产物按 ABI 命名，与 private-memsrv-<abi> 同一套约定。
_ABI_SUFFIX = {'arm64-v8a': 'arm64', 'x86_64': 'x86_64', 'armeabi-v7a': 'arm', 'x86': 'x86'}


def _file_hash(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def android_abi(abi_line: str | None) -> str | None:
    lines = [line.strip() for line in (abi_line or '').splitlines() if line.strip()]
    return _ABI_SUFFIX.get(lines[-1]) if lines else None


def bundled_tool_file(tool: str, abi: str | None, root=None) -> Path | None:
    """返回随包分发的 tcpdump/内置抓包器文件；没有构建产物时返回 None。"""
    if not abi:
        return None
    base = Path(root) if root is not None else (
        Path(__file__).resolve().parents[3] / 'tools' / 'garrison_engine' / 'android' / 'bin')
    name = ('private-sniff-' if tool == 'builtin' else 'tcpdump-') + abi
    path = base / name
    return path if path.is_file() else None


def packet_tool_args(tool: str, pairs: list, opening=None, *, binary: str | None = None) -> list:
    """构造设备端抓包命令参数；两种工具输出同一种 pcap 流。

    ``pairs`` 为 (local, remote) 端点对；``opening`` 用于首个大厅→战斗包。
    builtin 的 CLI：``sniff -w - [--pair a:p-b:p ...] [--opening addr --port N]``。
    """
    if tool == 'builtin':
        args = [binary or packet_tool_binary(tool), '-w', '-']
        for local, remote in pairs:
            args += ['--pair', f'{local.address}:{local.port}-{remote.address}:{remote.port}']
        if opening is not None:
            args += ['--opening', opening.address, '--port', str(_BATTLE_PORT)]
        return args

    def pair(src: Endpoint, dst: Endpoint) -> list[str]:
        return ['(', 'src', 'host', src.address, 'and', 'src', 'port', str(src.port),
                'and', 'dst', 'host', dst.address, 'and', 'dst', 'port', str(dst.port), ')']

    predicate: list[str] = []
    for local, remote in pairs:
        predicate += ['(', *pair(local, remote), 'or', *pair(remote, local), ')']
    if opening is not None:
        if predicate:
            predicate = ['(', *predicate, ')', 'or']
        predicate += ['(', '(', 'src', 'host', opening.address, 'and', 'dst', 'port', str(_BATTLE_PORT), ')',
                      'or', '(', 'dst', 'host', opening.address, 'and', 'src', 'port', str(_BATTLE_PORT), ')', ')']
    binary = binary or packet_tool_binary(tool)
    command = [binary, '-i', 'any', '-p', '-U', '-s', '65535', '-w', '-', 'tcp']
    if predicate:
        command += ['and', *predicate]
    return command


@dataclass(frozen=True)
class GuestProcess:
    pid: int
    birth: tuple[str, int]


def _endpoint(value: str) -> Endpoint:
    address, _, port = value.rpartition(':')
    if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError('invalid socket port')
    return Endpoint(canonical_address(address.strip('[]')), int(port))


def owned_flows(output: str, pid: int) -> set[Flow]:
    result = set()
    for line in output.splitlines():
        columns = line.split(None, 5)
        if len(columns) != 6 or columns[0] != 'ESTAB':
            continue
        users = columns[5].strip()
        if not _OWNERS.fullmatch(users) or str(pid) not in re.findall(_OWNER, users):
            continue
        try:
            local, remote = _endpoint(columns[3]), _endpoint(columns[4])
        except ValueError:
            continue
        if remote.port in _PORTS:
            result.add(Flow(local, remote))
    return result


def _capture_flow(candidates: set[Flow], *, loading: bool, current: Flow | None = None) -> Flow | None:
    if len(candidates) == 1:
        return next(iter(candidates))
    if current in candidates:
        return current
    if loading and len(candidates) == 2 and {flow.remote.port for flow in candidates} == set(_PORTS):
        # During loading the lobby connection overlaps the observed 303 battle connection.
        return next(flow for flow in candidates if flow.remote.port == _BATTLE_PORT)
    return None


def _lobby_flow(candidates: set[Flow]) -> Flow | None:
    lobbies = [flow for flow in candidates if flow.remote.port == _LOBBY_PORT]
    return lobbies[0] if len(lobbies) == 1 else None


class OpeningPackets:
    """Quarantine traffic until the guest confirms the exact socket owner."""

    def __init__(self, address: str):
        self.address = address
        start = monotonic()
        self.deadline = start + OPENING_WAIT_SECONDS
        self._lobby_deadline = start + _LOBBY_CAPTURE_SECONDS
        self._packets: deque[tuple[float, Segment]] = deque(maxlen=_OPENING_PACKETS)

    def collect(self, packet: Segment | None, now: float) -> None:
        if packet is None or not (packet.payload or packet.flags & 7):
            return
        if ((packet.src.address == self.address and packet.dst.port == _BATTLE_PORT)
                or (packet.dst.address == self.address and packet.src.port == _BATTLE_PORT)):
            self._packets.append((now, packet))

    def clear(self) -> None:
        self._packets.clear()

    def renew(self, now: float) -> None:
        self.deadline = min(self._lobby_deadline, now + OPENING_WAIT_SECONDS)

    def expire(self, now: float) -> None:
        while self._packets and now - self._packets[0][0] > OPENING_WAIT_SECONDS:
            self._packets.popleft()

    def bind(self, analysis: ProtocolAnalysis, flow: Flow, now: float) -> None:
        analysis.select(flow)
        self.expire(now)
        packets = []
        start_sequence = None
        for arrived, packet in self._packets:
            direction = flow.direction(packet)
            if direction is None:
                continue
            if direction == 'up' and packet.syn and not packet.flags & 16 and packet.sequence != start_sequence:
                start_sequence = packet.sequence
                packets.clear()
            if start_sequence is not None:
                packets.append((arrived, packet))
        self.clear()
        analysis.replay_opening_packets(packets)


class GuestCapture:
    def __init__(self, target: tuple[str, str], tool: str = 'auto'):
        self._base = [target[0], '-s', target[1], 'shell', '-T']
        self._target = target
        self._tool = tool if tool in PACKET_TOOLS else 'auto'
        self._binary = _GUEST_TCPDUMP
        self._push_attempted = False
        self._last_push_attempt = float('-inf')

    def _shell(self, command: str) -> str:
        result = subprocess.run([*self._base, command], capture_output=True, timeout=3,
                                creationflags=MemCore._NO_WINDOW)
        result.check_returncode()
        return result.stdout.decode('utf-8', 'replace')

    def _resolve_binary(self) -> None:
        """auto（A）：包内 tcpdump → 设备自带 tcpdump；builtin（B）：内置抓包器。"""
        if self._tool == 'builtin':
            self._binary = _GUEST_SNIFF
            return
        marker = self._shell(
            f'[ -x {_GUEST_TCPDUMP} ] && echo bundled || echo device').strip().splitlines()
        self._binary = _GUEST_TCPDUMP if marker and marker[-1] == 'bundled' else 'tcpdump'

    def available(self) -> bool:
        # 包内优先：设备上没有、或哈希与包内不一致（EXE 升级、被替换）时重推。
        now = monotonic()
        if now - self._last_push_attempt >= _PUSH_RETRY_SECONDS:
            self._last_push_attempt = now
            if self._should_install_bundled():
                self.push_bundled()
        return self._probe()

    def _should_install_bundled(self) -> bool:
        try:
            abi = android_abi(self._shell('getprop ro.product.cpu.abi'))
        except (OSError, subprocess.SubprocessError):
            return False
        kind, guest = (('builtin', _GUEST_SNIFF) if self._tool == 'builtin'
                       else ('auto', _GUEST_TCPDUMP))
        local = bundled_tool_file(kind, abi)
        if local is None:
            return False
        return self._guest_hash(guest) != _file_hash(local)

    def _guest_hash(self, guest: str) -> str | None:
        try:
            out = self._shell(f'[ -x {guest} ] && sha256sum {guest} 2>/dev/null').strip().splitlines()
        except (OSError, subprocess.SubprocessError):
            return None
        return out[-1].split()[0] if out and len(out[-1].split()) >= 1 else None

    def _guest_exists(self, guest: str) -> bool:
        try:
            return self._shell(f'[ -x {guest} ] && echo yes').strip().endswith('yes')
        except (OSError, subprocess.SubprocessError):
            return False

    def _probe(self) -> bool:
        try:
            probe = self._shell(packet_tool_probe(self._tool)).strip()
        except subprocess.CalledProcessError as error:
            # A remote shell probe can report an absent tool. ADB's own
            # transport failures require a different recovery action.
            if (error.stderr or b'').lstrip().startswith(b'adb:'):
                raise
            return False
        if not probe.endswith('0') or probe.splitlines()[-1].strip() != '0':
            return False
        self._resolve_binary()
        return True

    def push_bundled(self) -> bool:
        """把随包的抓包二进制推到设备私有目录并赋可执行权限。

        A 方案只推 tcpdump；B 方案只推内置抓包器（互不混用，避免偷偷降级）。
        """
        try:
            abi = android_abi(self._shell('getprop ro.product.cpu.abi'))
        except (OSError, subprocess.SubprocessError):
            return False
        kind, guest = (('builtin', _GUEST_SNIFF) if self._tool == 'builtin'
                       else ('auto', _GUEST_TCPDUMP))
        local = bundled_tool_file(kind, abi)
        if local is None or not self._push(local, guest):
            return False
        return self._guest_hash(guest) == _file_hash(local)

    def _push(self, local: Path, guest: str) -> bool:
        adb, serial = self._target
        try:
            subprocess.run([adb, '-s', serial, 'push', str(local), guest], capture_output=True,
                           timeout=30, check=True, creationflags=MemCore._NO_WINDOW)
            self._shell(f'chmod 755 {guest}')
        except (OSError, subprocess.SubprocessError):
            return False
        return True

    def candidates(self, process: GuestProcess) -> set[Flow]:
        raw = self._shell(f'cat /proc/sys/kernel/random/boot_id /proc/{process.pid}/stat; ss -tnp')
        boot, stat, sockets = raw.split('\n', 2)
        birth = int(stat.rsplit(')', 1)[1].split()[19])
        if (boot.strip(), birth) != process.birth or stat.split(' ', 1)[0] != str(process.pid):
            return set()
        return owned_flows(sockets, process.pid)

    def open(self, flow: Flow) -> 'PcapCapture':
        return self._open([(flow.local, flow.remote)])

    def open_opening(self, local_address: str) -> 'PcapCapture':
        return self._open([], opening=OpeningPackets(canonical_address(local_address)))

    def _open(self, pairs: list, *, opening: OpeningPackets | None = None) -> 'PcapCapture':
        args = packet_tool_args(self._tool, pairs, opening, binary=self._binary)
        # The stdin watchdog stops the guest child even if it is waiting for packets.
        command = (r"export LC_ALL=C; printf 'AKPCAP\r\000\r\n' || exit 1; exec 3<&0; "
                   + shlex.join(args) + ' & capture_pid=$!; '
                   '(IFS= read -r unused <&3; kill -TERM "$capture_pid" 2>/dev/null) & watch_pid=$!; '
                   'trap \'kill -TERM "$capture_pid" "$watch_pid" 2>/dev/null\' HUP INT TERM; '
                   'wait "$capture_pid"; result=$?; kill -TERM "$watch_pid" 2>/dev/null; '
                   'wait "$watch_pid" 2>/dev/null; exit "$result"')
        return PcapCapture(subprocess.Popen([*self._base, command], stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           creationflags=MemCore._NO_WINDOW), verify_transport=True, opening=opening)


class _RestorePcapBytes(RawIOBase):
    """Undo CR insertion only after observing it on the same ADB stdout pipe."""

    def __init__(self, stream: BinaryIO):
        self._stream = stream
        self._pending = bytearray()
        self._tail = b''

    def readable(self) -> bool:
        return True

    def readinto(self, target: memoryview) -> int:
        while not self._pending:
            chunk = self._stream.read1(65536)
            if not chunk:
                self._pending.extend(self._tail)
                self._tail = b''
                break
            data = self._tail + chunk
            if data.endswith(b'\r'):
                data, self._tail = data[:-1], b'\r'
            else:
                self._tail = b''
            self._pending.extend(data.replace(b'\r\n', b'\n'))
        count = min(len(target), len(self._pending))
        target[:count] = self._pending[:count]
        del self._pending[:count]
        return count


class PcapCapture:
    def __init__(self, process: subprocess.Popen, *, verify_transport: bool = False,
                 opening: OpeningPackets | None = None):
        self._process = process
        self._verify_transport = verify_transport
        self.opening = opening
        self.packets = Queue(maxsize=128)
        self.overflow = threading.Event()
        self.done = threading.Event()
        self.ready = threading.Event()
        self.listening = threading.Event()
        self.error: str | None = None
        self._read_error: str | None = None
        self._stats = {}
        self._stats_lock = threading.Lock()
        self._dropped_packets = 0
        self._reader = threading.Thread(target=self._read, name='ak-garrison-pcap', daemon=True)
        self._diagnostics = threading.Thread(target=self._read_diagnostics, name='ak-garrison-pcap-stats', daemon=True)
        self._reader.start()
        self._diagnostics.start()

    @staticmethod
    def _packet_stream(stream: BinaryIO) -> BinaryIO:
        probe = stream.readline(len(_CRLF_PROBE))
        if probe == _BINARY_PROBE:
            return stream
        if probe == _CRLF_PROBE:
            return BufferedReader(_RestorePcapBytes(stream))
        raise PcapError('capture_transport')

    def _read_diagnostics(self) -> None:
        try:
            with self._process.stderr as stream:
                while line := stream.readline(512):
                    if line.startswith(b'tcpdump: listening on '):
                        self.listening.set()
                    match = _PCAP_COUNTS.fullmatch(line)
                    if match:
                        with self._stats_lock:
                            self._stats[_COUNT_NAMES[match[2]]] = int(match[1])
        except OSError:
            pass

    def _read(self) -> None:
        try:
            with self._process.stdout as stream:
                packets = self._packet_stream(stream) if self._verify_transport else stream
                decoder = PcapReader(packets)
                self.ready.set()
                for packet in decoder.packets():
                    with self._stats_lock:
                        if not self.overflow.is_set():
                            try:
                                entry = (*packet, monotonic()) if self.opening is not None else packet
                                self.packets.put_nowait(entry)
                                continue
                            except Full:
                                self.overflow.set()
                        self._dropped_packets += 1
        except (OSError, ValueError) as error:
            self.error = 'invalid_capture'
            # Parser codes are constant. Never store bytes from the stream.
            self._read_error = str(error) if isinstance(error, PcapError) else type(error).__name__
        finally:
            self.done.set()

    def take_overflow(self) -> int:
        with self._stats_lock:
            if not self.packets.empty():
                return 0
            dropped, self._dropped_packets = self._dropped_packets, 0
            self.overflow.clear()
            return dropped

    def close(self) -> dict:
        try:
            self._process.stdin.close()
        except BrokenPipeError:
            pass  # The child has already closed its input. Still reap it below.
        except OSError:
            _LOG.warning('关闭协议采集输入失败', exc_info=True,
                         extra={'evt': 'garrison.protocol.cleanup', 'code': 'ENGINE.IPC_FAILED'})
        try:
            if self._process.poll() is None:
                try:
                    self._process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self._process.terminate()
                    try:
                        self._process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        self._process.kill()
                        self._process.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            _LOG.warning('回收协议采集子进程失败', exc_info=True,
                         extra={'evt': 'garrison.protocol.cleanup', 'code': 'ENGINE.IPC_FAILED'})
        self._reader.join(timeout=1)
        self._diagnostics.join(timeout=1)
        with self._stats_lock:
            return {**self._stats, 'read_error': self._read_error,
                    'exit_code': self._process.poll(), 'status_read': not self._diagnostics.is_alive(),
                    'pending_packets': self.packets.qsize(), 'queue_dropped': self._dropped_packets}


class GarrisonProtocolCapture:
    def __init__(self, context: Callable[[], tuple[GuestProcess | None, MatchScope | None]],
                 capture_factory=GuestCapture, *, opening=None, retain=None, notify=None, notify_status=None):
        self._context = context
        self._capture_factory = capture_factory
        self._retain = retain or (lambda _process, _session: False)
        self._opening = opening or (lambda: None)
        self._notify = notify
        self._notify_status = notify_status
        self._verified_session = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._generation = 0
        self._target = None
        self._enabled = False
        self._thread = None
        self._views = OrderedDict()
        self._status = 'disabled'
        self._status_failure: tuple[int, str, Exception] | None = None
        self._tool = 'auto'
        self._analysis_device = None
        self._analysis_process = None
        self._armed_lobby: Flow | None = None
        self._analysis = ProtocolAnalysis()

    def configure(self, target: tuple[str, str] | None, *, enabled: bool,
                  tool: str | None = None) -> None:
        target = target if enabled and target and all(target) else None
        with self._lock:
            changed_tool = tool is not None and tool in PACKET_TOOLS and tool != self._tool
            if tool is not None and tool in PACKET_TOOLS:
                self._tool = tool
            if (target, enabled) == (self._target, self._enabled) and not changed_tool:
                return
            self._target, self._enabled = target, enabled
            self._generation += 1
            self._status_failure = None
            self._status = 'waiting_game' if target else 'waiting_device' if enabled else 'disabled'
            self._verified_session = None
            self._wake.set()
            if target and self._thread is None:
                self._thread = threading.Thread(target=self._run, name='ak-garrison-protocol', daemon=True)
                self._thread.start()
        self._status_changed()

    def lifecycle_status(self) -> tuple[str, str | None]:
        """Current protocol state and the identity it has actually verified."""
        with self._lock:
            return self._status, self._verified_session

    def _status_changed(self) -> None:
        if self._notify_status is not None:
            try:
                self._notify_status()
            except Exception:
                _LOG.exception('卫戍协议状态通知失败', extra={'evt': 'garrison.protocol.notify', 'code': 'UI.CALLBACK_FAILED'})

    def status(self) -> str:
        with self._lock:
            return self._status

    def status_meta(self) -> dict:
        with self._lock:
            return {'protocol_status': self._status, 'protocol_code': _PROTOCOL_CODES.get(self._status)}

    def snapshot(self, session: str) -> dict:
        with self._lock:
            view = self._views.get(session, {})
            current = self._status == 'capturing' and next(reversed(self._views), None) == session
            return {**view, 'inventoryChanges': view.get('inventoryChanges', ()) if current else (),
                    'preparationInventory': view.get('preparationInventory') if current else None,
                    'preparationShop': view.get('preparationShop') if current else None,
                    'capture': {**view.get('capture', {}), 'protocol_status': self._status,
                                'protocol_code': _PROTOCOL_CODES.get(self._status)}}

    def close(self) -> bool:
        self.configure(None, enabled=False)
        with self._lock:
            return self._thread is None or not self._thread.is_alive()

    def _current(self, generation: int) -> bool:
        with self._lock:
            return self._generation == generation

    def _record_failure(self, generation: int, state: str, cause: Exception) -> None:
        with self._lock:
            if generation == self._generation and state != self._status:
                self._status_failure = (generation, state, cause)

    def _publish(self, generation: int, analysis: ProtocolAnalysis, state: str, *, stopping=False) -> None:
        value = analysis.snapshot(state)
        with self._lock:
            previous = self._status
            previous_owner = self._verified_session
            if generation != self._generation:
                if not stopping or self._target is not None:
                    return
                value['capture']['protocol_status'] = self._status
                value['preparationInventory'] = None
                value['preparationShop'] = None
            else:
                self._status = value['capture']['protocol_status']
                self._verified_session = (analysis.session if self._status == 'capturing'
                                          and analysis.has_verified_scope else None)
            status = self._status
            code = _PROTOCOL_CODES.get(status)
            failure = self._status_failure
            cause = failure[2] if failure and failure[:2] == (generation, status) else None
            if generation == self._generation:
                self._status_failure = None
            changed = status != previous or self._verified_session != previous_owner
            value['capture']['protocol_code'] = code
            if analysis.session is not None:
                self._views[analysis.session] = value
                self._views.move_to_end(analysis.session)
                while len(self._views) > 2:
                    self._views.popitem(last=False)
        if changed:
            self._status_changed()
        if status != previous and code:
            _LOG.warning('卫戍协议状态：%s', status, exc_info=cause,
                         extra={'evt': 'garrison.protocol.state', 'code': code})
        if self._notify is not None and analysis.session is not None:
            try:
                self._notify(analysis.session, value)
            except Exception:
                _LOG.exception('卫戍协议战报通知失败', extra={'evt': 'garrison.protocol.notify', 'code': 'UI.CALLBACK_FAILED'})

    def _run(self) -> None:
        try:
            while True:
                try:
                    with self._lock:
                        if self._target is None:
                            self._thread = None
                            return
                        target, generation = self._target, self._generation
                        if target != self._analysis_device:
                            self._analysis = ProtocolAnalysis()
                            self._analysis_device = target
                            self._analysis_process = None
                            self._views.clear()
                        self._wake.clear()
                    source = self._capture_factory(target, tool=self._tool)
                    self._observe(generation, source)
                except Exception:
                    with self._lock:
                        if self._generation != generation:
                            continue
                        self._status = 'worker_failed'
                        self._verified_session = None
                        self._thread = None
                    self._status_changed()
                    _LOG.exception('卫戍协议线程异常退出', extra={'evt': 'garrison.protocol.worker',
                                'code': _PROTOCOL_CODES['worker_failed']})
                    return
        finally:
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None

    def _observe(self, generation: int, source: GuestCapture) -> None:
        analysis = self._analysis
        self._armed_lobby = None
        capture = None
        process = None
        available = False
        was_loading = False
        next_check = next_publish = 0.
        state = 'waiting_game'
        unbound_until = 0.
        try:
            while self._current(generation):
                now = monotonic()
                active, scope = self._context()
                loading = self._opening()
                if active is not None and active != self._analysis_process:
                    if capture is not None:
                        self._finish_capture(analysis, capture, 'process_changed')
                        self._publish(generation, analysis, 'waiting_match')
                        capture = None
                    analysis = self._analysis = ProtocolAnalysis()
                    self._analysis_process = active
                    self._armed_lobby = None
                prior_scope = analysis.scope
                armed = getattr(capture, 'opening', None)
                retaining = (scope is None and capture is not None and process == active and prior_scope is not None
                             and self._retain(active, prior_scope.session))
                new_session = scope is not None and analysis.session is not None and scope.session != analysis.session
                pending_owner = armed is not None and analysis.flow is None
                if capture is not None and new_session and not pending_owner and not analysis.can_handoff(scope):
                    self._finish_capture(analysis, capture, 'session_changed')
                    self._publish(generation, analysis, 'waiting_match')
                    capture = None
                    armed = None
                    next_check = 0.
                analysis.loading_scene = loading
                analysis.synchronize(prior_scope if retaining else scope)
                if scope is not None:
                    unbound_until = now + _SCOPE_GRACE_SECONDS if scope.phase not in (7, 8) else now
                eligible = active is not None and (scope is not None or loading or retaining
                                                    or (armed is not None and now < armed.deadline)
                                                    or (capture is not None and process == active and now < unbound_until))
                if not eligible and capture is not None:
                    drain = prior_scope if prior_scope is not None and prior_scope.phase in (7, 8) else None
                    self._finish_capture(analysis, capture, 'window_closed', drain=drain)
                    capture = armed = None
                    analysis.select(None)
                    next_check = 0.
                if active is None:
                    process, next_check, was_loading = None, 0., False
                    self._publish(generation, analysis, 'waiting_game')
                    self._wake.wait(.25)
                    continue
                first_scope = pending_owner and scope is not None and prior_scope != scope
                if now >= next_check or process != active or first_scope or (loading and not was_loading):
                    process = active
                    interval = _DISCOVER_LOADING_SECONDS if loading or first_scope else _DISCOVER_SECONDS
                    next_check = now + interval
                    state, capture, available = self._update_capture(generation, source, process, analysis, capture, available)
                was_loading = loading
                if not self._current(generation):
                    break
                if capture is not None:
                    state, capture = self._read_capture(analysis, capture, now)
                else:
                    self._wake.wait(.25)
                if now >= next_publish:
                    analysis.expire(now)
                    self._publish(generation, analysis, state)
                    next_publish = now + _SNAPSHOT_SECONDS
        finally:
            if capture is not None:
                self._finish_capture(analysis, capture, 'stopped')
                self._publish(generation, analysis, 'waiting_match', stopping=True)
            analysis.select(None)

    def _update_capture(self, generation: int, source: GuestCapture, process: GuestProcess | None, analysis: ProtocolAnalysis,
                        capture: PcapCapture | None, available: bool) -> tuple:
        state, candidates = 'waiting_game', set()
        if process is not None:
            try:
                available = available or source.available()
                candidates = source.candidates(process) if available and self._current(generation) else set()
                state = 'ambiguous_socket' if len(candidates) > 1 else 'waiting_socket' if available else 'capture_unavailable'
            except (OSError, subprocess.SubprocessError, ValueError, IndexError) as error:
                state = 'device_error'
                self._record_failure(generation, state, error)
        active, scope = self._context()
        loading = self._opening()
        eligible = process is not None and process == active and self._current(generation)
        if state != 'device_error' and self._armed_lobby not in candidates:
            self._armed_lobby = None
        lobby = _lobby_flow(candidates) if eligible and scope is None else None
        armed = getattr(capture, 'opening', None)
        if armed is not None and eligible and analysis.flow is None:
            now = monotonic()
            armed.expire(now)
            if lobby is not None and lobby == self._armed_lobby:
                armed.renew(now)
            # Set the parser's scope before replay. A flow verified earlier can
            # still belong to a previous generation of the same game process.
            first_round = scope is not None and scope.is_opening()
            battles = [flow for flow in candidates if flow.remote.port == _BATTLE_PORT]
            if (now < armed.deadline and first_round and scope.stage_seed is not None and analysis.scope == scope
                    and len(battles) == 1 and battles[0].local.address == armed.address):
                state, next_capture = self._promote_opening(generation, source, process, analysis,
                                                            capture, armed, battles[0])
                return state, next_capture, available
            pending = not battles or (len(battles) == 1 and battles[0].local.address == armed.address)
            if now < armed.deadline and (scope is None or (scope.round in (0, 1) and pending)):
                return 'waiting_match', capture, available
        retained = analysis.flow if analysis.has_verified_scope else None
        if retained is not None and loading and analysis.scope.scene_address != loading:
            retained = None
        flow = _capture_flow(candidates, loading=bool(loading or armed), current=retained)
        if eligible and flow is not None and flow == analysis.flow and capture is not None:
            return 'connected', capture, available
        if capture is not None:
            drain = analysis.scope if analysis.has_verified_scope else None
            self._finish_capture(analysis, capture, 'socket_changed', drain=drain)
        analysis.select(None)
        should_arm = lobby is not None and lobby != self._armed_lobby
        if eligible and (should_arm or (flow is not None and (scope is not None or loading))):
            try:
                with self._lock:
                    if self._generation != generation:
                        return state, None, available
                    if should_arm:
                        opened = source.open_opening(lobby.local.address)
                        self._armed_lobby = lobby
                        state = 'waiting_match'
                    else:
                        opened = source.open(flow)
                        analysis.select(flow)
                        state = 'connected'
                    analysis.capture_opened()
                    return state, opened, available
            except (OSError, subprocess.SubprocessError) as error:
                analysis.restart()
                state = 'capture_unavailable'
                self._record_failure(generation, state, error)
        return state, None, available

    def _promote_opening(self, generation: int, source: GuestCapture, process: GuestProcess,
                         analysis: ProtocolAnalysis, capture: PcapCapture, armed: OpeningPackets,
                         flow: Flow) -> tuple[str, PcapCapture | None]:
        scope = analysis.scope
        try:
            with self._lock:
                if self._generation != generation:
                    return 'waiting_match', capture
                exact = source.open(flow)
                analysis.capture_opened()
        except (OSError, subprocess.SubprocessError):
            return 'waiting_socket', capture
        if not exact.ready.wait(_EXACT_LISTENER_WAIT) or exact.done.is_set() or not self._current(generation):
            self._finish_capture(analysis, exact, 'opening_handoff_unavailable')
            return 'waiting_socket', capture
        # The precise listener already receives this flow. Drain the prefix from
        # the early listener, then feed both into one TCP sequence space.
        summary = capture.close() or {}
        active, current_scope = self._context()
        if (not self._current(generation) or active != process or current_scope is None
                or scope.opening_identity() != current_scope.opening_identity()):
            armed.clear()
            analysis.capture_closed('opening_scope_changed', summary)
            self._finish_capture(analysis, exact, 'opening_scope_changed')
            analysis.select(None)
            return 'waiting_match', None
        if any(summary.get(key) for key in ('kernel_dropped', 'interface_dropped', 'queue_dropped')):
            armed.clear()
        else:
            for _ in range(capture.packets.maxsize):
                try:
                    packet, truncated, *arrival = capture.packets.get_nowait()
                except Empty:
                    break
                if truncated:
                    armed.clear()
                else:
                    armed.collect(packet, arrival[0] if arrival else monotonic())
        summary['pending_packets'] = capture.packets.qsize()
        armed.bind(analysis, flow, monotonic())
        analysis.capture_closed('opening_handoff', summary)
        return 'connected', exact

    @staticmethod
    def _finish_capture(analysis: ProtocolAnalysis, capture: PcapCapture, reason: str, *, drain=None) -> None:
        summary = capture.close() or {}
        if drain is not None and summary.get('pending_packets'):
            scope = analysis.scope
            analysis.synchronize(drain)
            now = monotonic()
            for _ in range(capture.packets.maxsize):
                try:
                    packet, truncated, *_ = capture.packets.get_nowait()
                except Empty:
                    break
                analysis.packet(packet, truncated, now)
            analysis.synchronize(scope)
            summary['pending_packets'] = capture.packets.qsize()
        analysis.capture_closed(reason, summary)

    @staticmethod
    def _read_capture(analysis: ProtocolAnalysis, capture: PcapCapture, now: float) -> tuple:
        armed = getattr(capture, 'opening', None) if analysis.flow is None else None
        if capture.overflow.is_set():
            dropped = capture.take_overflow()
            if dropped:
                if armed is not None:
                    armed.clear()
                analysis.capture_loss('capture_queue_overflow', dropped=dropped)
        try:
            packet, truncated, *arrival = capture.packets.get(timeout=.1)
            if armed is None:
                analysis.packet(packet, truncated, now)
            elif truncated:
                armed.clear()
                analysis.packet(packet, True, now)
            else:
                armed.collect(packet, arrival[0] if arrival else now)
        except Empty:
            if capture.done.is_set():
                GarrisonProtocolCapture._finish_capture(analysis, capture, capture.error or 'unexpected_eof')
                analysis.restart()
                return capture.error or 'waiting_socket', None
        if armed is not None:
            return 'opening_armed' if capture.ready.is_set() or capture.listening.is_set() else 'waiting_match', capture
        return 'connected', capture
