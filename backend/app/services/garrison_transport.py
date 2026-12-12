"""Private authenticated v5 transport for the selected Android garrison engine."""
import hashlib
from io import BufferedReader
import logging
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import socket
import subprocess
import sys
import threading
from uuid import UUID

from core.emulator.enemy_health.memcore import MemCore, TcpChannel

from ..errors import DeviceError


_LOG = logging.getLogger(__name__)
_GUEST_DIR = '/data/local/.timeline-garrison'
_GUEST_BINARY = _GUEST_DIR + '/memsrv'
_READY = re.compile(rb'READY (/data/local/\.timeline-garrison/\.timeline-garrison-[A-Za-z0-9]{6}/socket)\r?\n')
_ABI_BINARY = {b'arm64-v8a': 'private-memsrv-arm64', b'x86_64': 'private-memsrv-x86_64'}


def private_memsrv_path(root: Path, bundled: bool, name: str) -> Path:
    directory = 'tools/garrison_engine' if bundled else 'backend/build/garrison_engine'
    return root / directory / name


class GuestListener:
    def __init__(self, memory, key: bytes, cancelled: threading.Event):
        self._cancelled = cancelled
        self._stop = threading.Event()
        self._ready = Queue(maxsize=1)
        self._closed = threading.Event()
        self._process = subprocess.Popen(
            [memory._require_adb(), '-s', memory.adb_serial, 'shell', '-T', 'exec',
             _GUEST_BINARY, str(int(memory.pid)), str(int(memory.process_instance[1])), str(UUID(memory.process_instance[0]))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=MemCore._NO_WINDOW, bufsize=0)
        try:
            encoded = key.hex().encode('ascii')
            if self._process.stdin.write(encoded) != len(encoded):
                raise OSError('无法初始化卫戍内存通道')
        except BaseException:
            cleanup_error = None
            for cleanup in (self._process.stdin.close, self._process.kill,
                            lambda: self._process.wait(timeout=2), self._process.stdout.close):
                try:
                    cleanup()
                except (OSError, subprocess.SubprocessError) as error:
                    if cleanup_error is None:
                        cleanup_error = error
            if cleanup_error is not None:
                _LOG.warning('清理未启动的卫戍监听进程失败', exc_info=cleanup_error,
                             extra={'evt': 'garrison.transport.cleanup', 'code': 'ENGINE.IPC_FAILED'})
            raise
        self._reader = threading.Thread(target=self._read_status, name='ak-garrison-listener', daemon=True)
        self._heartbeat = threading.Thread(target=self._keep_alive, name='ak-garrison-lease', daemon=True)
        self._reader.start()
        self._heartbeat.start()

    def _read_status(self) -> None:
        try:
            with BufferedReader(self._process.stdout) as stream:
                self._ready.put_nowait(stream.readline(160))
                if stream.readline(32).rstrip(b'\r\n') == b'CLOSED':
                    self._closed.set()
        except OSError:
            if self._ready.empty():
                self._ready.put_nowait(b'')

    def _keep_alive(self) -> None:
        stdin = self._process.stdin
        try:
            with stdin:
                while not self._stop.is_set() and not self._cancelled.wait(2):
                    if self._stop.is_set():
                        break
                    stdin.write(b'+')
                stdin.write(b'-')
        except OSError:
            pass

    def endpoint(self) -> str:
        try:
            line = self._ready.get(timeout=4)
        except Empty:
            raise RuntimeError('设备端卫戍内存监听启动超时') from None
        match = _READY.fullmatch(line)
        if not match or self._cancelled.is_set():
            raise RuntimeError('设备端卫戍内存监听未就绪')
        return match[1].decode('ascii')

    def close(self) -> bool:
        self._stop.set()
        self._heartbeat.join(timeout=2.5)
        try:
            self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=1)
        self._reader.join(timeout=1)
        return self._closed.is_set()


class GarrisonChannel(TcpChannel):
    # This name and port identify only the legacy garrison listener during migration.
    PORT = 27276
    SERVICE_NAME = 'memsrv-garrison'
    SERVICE_RESTART_ALL = False

    def __init__(self, memory):
        super().__init__(memory, read_timeout=2.0)
        self._forward = None
        self._listener = None
        self._key = None

    def _checked_adb(self, *args, timeout=5) -> bytes:
        result = self.mc._adb_result(*args, timeout=timeout)
        if result.returncode:
            raise RuntimeError('卫戍内存通道的设备操作失败')
        return result.stdout

    def _deploy(self) -> None:
        frozen = getattr(sys, 'frozen', False)
        root = Path(sys._MEIPASS) if frozen else Path(__file__).resolve().parents[3]
        abi = self._checked_adb('shell', 'getprop ro.product.cpu.abi').strip()
        name = _ABI_BINARY.get(abi)
        if name is None:
            raise RuntimeError('卫戍私有内存服务不支持该 Android 架构')
        binary = private_memsrv_path(root, frozen, name)
        if not binary.is_file():
            raise RuntimeError('缺少卫戍私有内存服务，请先构建设备端程序')
        self._retire_legacy_service()
        command = ('umask 077; test ! -L /data/local || exit 1; '
                   'case "$(stat -c %u:%a /data/local)" in 0:[0-7][0145][0145]) ;; *) exit 1;; esac; '
                   f'test ! -L {_GUEST_DIR} && mkdir -p {_GUEST_DIR} && '
                   f'test "$(stat -c %u {_GUEST_DIR})" = 0 && chmod 700 {_GUEST_DIR} && test ! -L {_GUEST_BINARY}')
        self._checked_adb('shell', command)
        remote = self._checked_adb(
            'shell', f'if test -f {_GUEST_BINARY} && test "$(stat -c %u:%a:%h {_GUEST_BINARY})" = 0:700:1; '
            f'then sha256sum {_GUEST_BINARY}; fi')
        digest = hashlib.sha256(binary.read_bytes()).hexdigest().encode('ascii')
        if remote.split()[:1] != [digest]:
            self._publish_binary(binary, digest.decode('ascii'))

    def _publish_binary(self, binary: Path, digest: str) -> None:
        staging = _GUEST_BINARY + '-' + secrets.token_hex(8)
        try:
            self._checked_adb('push', str(binary), staging, timeout=10)
            self._checked_adb('shell', f'test -f {staging} && test ! -L {staging} && '
                                       f'test "$(sha256sum {staging} | cut -d " " -f1)" = {digest} && '
                                       f'chmod 700 {staging} && mv -f {staging} {_GUEST_BINARY}')
        except (RuntimeError, OSError, subprocess.SubprocessError):
            try:
                self._checked_adb('shell', f'rm -f {staging}')
            except (RuntimeError, OSError, subprocess.SubprocessError):
                _LOG.warning('无法清理卫戍私有内存服务的临时设备文件', exc_info=True,
                             extra={'evt': 'garrison.transport.cleanup', 'code': 'ENGINE.IPC_FAILED'})
            raise

    def _retire_legacy_service(self) -> None:
        old = f'{self.SRV_DIR}/{self.SERVICE_NAME}'
        command = ('legacy_pid() { for p in $(pidof nc); do '
                   'args=$(tr "\\000" "\\n" </proc/$p/cmdline 2>/dev/null) || continue; '
                   f'printf "%s\\n" "$args" | grep -Fqx -- "{old}.sh" && '
                   f'printf "%s\\n" "$args" | grep -Fqx -- "{self.port}" && printf "%s\\n" "$p"; done; '
                   f'for p in $(pidof {self.SERVICE_NAME}); do '
                   'exe=$(readlink /proc/$p/exe) || continue; '
                   f'case "$exe" in "{old}"|"{old} (deleted)") printf "%s\\n" "$p";; esac; done; }}; '
                   'for attempt in 1 2 3; do pids=$(legacy_pid); test -n "$pids" || exit 0; '
                   'for p in $pids; do kill -KILL "$p" 2>/dev/null; done; sleep .05; done; '
                   'test -z "$(legacy_pid)"')
        self._checked_adb('shell', command)
        for row in self._checked_adb('forward', '--list').decode('ascii', 'replace').splitlines():
            parts = row.split()
            if len(parts) == 3 and parts[0] == self.mc.adb_serial and parts[2] == f'tcp:{self.port}':
                if re.fullmatch(r'tcp:[0-9]{1,5}', parts[1]):
                    self._checked_adb('forward', '--remove', parts[1])

    def _ensure_server(self) -> None:
        if self._forward is not None:
            return
        if self.mc.cancelled.is_set() or not self.mc.adb_serial or not self.mc.process_instance:
            raise RuntimeError('卫戍内存会话已取消或缺少设备身份')
        self._deploy()
        if self.mc.cancelled.is_set():
            raise RuntimeError('卫戍内存会话已取消')
        self._key = secrets.token_bytes(32)
        self._listener = GuestListener(self.mc, self._key, self.mc.cancelled)
        path = self._listener.endpoint()
        result = self._checked_adb('forward', 'tcp:0', 'localfilesystem:' + path).strip()
        if not result.isdigit() or not 1 <= int(result) <= 65535:
            raise RuntimeError('无法创建卫戍内存通道的 ADB 转发')
        self._forward = self.host_port = int(result)

    def open(self) -> None:
        self.close()
        try:
            self._ensure_server()
            if self.mc.cancelled.is_set():
                raise RuntimeError('卫戍内存会话已取消')
            self.sock = socket.create_connection(('127.0.0.1', self.host_port), timeout=2)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock.settimeout(self.read_timeout)
            self.sock.sendall(self._key)
            if self._read_exact(8) != self.BANNER:
                raise RuntimeError('卫戍内存通道验证失败')
            self.mode = 'srv'
            self.srv_version = self.PROTOCOL_VERSION
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            try:
                self.dispose()
            except (OSError, RuntimeError, subprocess.SubprocessError):
                _LOG.warning('释放卫戍专用连接失败', exc_info=True,
                             extra={'evt': 'garrison.transport.cleanup', 'code': 'ENGINE.IPC_FAILED'})
            raise

    def rust_credentials(self) -> tuple[int, str]:
        if self._forward is None or self._key is None:
            raise RuntimeError('卫戍内存通道未认证')
        return self._forward, self._key.hex()

    def dispose(self) -> None:
        self.close()
        listener, self._listener = self._listener, None
        forward, self._forward = self._forward, None
        self._key = None
        try:
            if listener is not None and not listener.close():
                raise RuntimeError('未收到卫戍设备端监听关闭确认，设备端租约将自动到期')
        finally:
            if forward is not None:
                self._checked_adb('forward', '--remove', f'tcp:{forward}')


class GarrisonMemory(MemCore):
    def __init__(self, **options):
        super().__init__(**options)
        self.cancelled = threading.Event()

    def channel(self):
        if self._chan is None:
            self._chan = GarrisonChannel(self)
        return super().channel()

    def _ensure_root(self):
        # Reusing the configured device must not restart adbd under another engine.
        uid = self.shell('id -u', timeout=5).strip()
        if uid != '0':
            raise DeviceError(
                'ADB.ROOT_MISSING', f'adbd 以 UID {uid or "未知"} 运行',
                serial=self.adb_serial, uid=uid)

    def close(self):
        self.cancelled.set()
        channel, self._chan = self._chan, None
        if channel is not None:
            channel.dispose()
