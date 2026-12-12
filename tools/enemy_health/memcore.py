"""
memsrv v5 内存读取底层 (明日方舟 @ MuMu 模拟器)

- ADB 用于设备发现/root/PID/maps、APK 指纹、端口转发和部署 memsrv
- 所有游戏内存读取与扫描只允许 memsrv v5，不保留旧协议、shell/dd 或
  adb exec-out dd 兼容路径
- /proc/<pid>/maps 解析与指针有效性校验
- Il2CppString / C 字符串读取
- TcpChannel: 设备侧常驻 TCP 通道 (adb forward)。优先使用自编译的
  memsrv 服务 (memsrv.c, 打开 /proc/<pid>/mem 一次后每次读取仅一个
  pread64 与设备侧事务，单批约 2-5ms)
"""

import subprocess
import struct
import re
import os
import hashlib
import time
import bisect
import socket
import threading
import glob
from shlex import quote
from typing import Optional, List, Tuple

try:
    from .game_structs import Il2CppString
except ImportError:  # 允许作为独立脚本直接运行
    from game_structs import Il2CppString

DEFAULT_PKG = "com.hypergryph.arknights"
KNOWN_GAME_PACKAGES = (
    DEFAULT_PKG,
    'com.hypergryph.arknights.bilibili',
    'com.YoStarEN.Arknights',
    'com.YoStarJP.Arknights',
    'com.YoStarKR.Arknights',
    'tw.txwy.and.arknights',
)
# MuMu 12 预设端口表: 16384 起步步进 32 覆盖实例 0-6 (与 MAA 兜底表一致);
# 7555 为旧版 MuMu6 残留端口
KNOWN_MUMU_SERIALS = tuple(
    [f'127.0.0.1:{16384 + 32 * i}' for i in range(7)] + ['127.0.0.1:7555'])
BS = 4 * 1024 * 1024  # memsrv 单次读取上限


def probe_adb_executable(path: str) -> tuple[bool, str]:
    """验证用户选择的是可运行的 adb；参数列表调用可处理空格和中文路径。"""
    path = os.path.normpath(path or '')
    if not path or not os.path.isfile(path):
        return False, '所选文件不存在'
    try:
        result = subprocess.run(
            [path, 'version'], capture_output=True, text=True, errors='replace',
            timeout=8,
            creationflags=(getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                           if os.name == 'nt' else 0),
        )
    except subprocess.TimeoutExpired:
        return False, '执行 adb version 超时'
    except OSError as exc:
        return False, f'无法运行所选文件：{exc}'
    output = '\n'.join(
        part.strip() for part in (result.stdout, result.stderr) if part.strip())
    if result.returncode != 0:
        return False, output.splitlines()[0] if output else f'退出码 {result.returncode}'
    return True, output.splitlines()[0] if output else 'ADB 可执行文件验证通过'


def _config_file() -> str:
    """adb 路径配置持久化位置: 打包模式放 exe 旁 (_MEIPASS 是临时目录,
    写进去重启即丢); 开发模式放模块目录"""
    import sys
    if getattr(sys, 'frozen', False):
        from backend.app.storage_paths import portable_root
        return os.path.join(portable_root(),
                            'enemy_adb_config.json')
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config.json')


def load_adb_config() -> dict:
    import json
    try:
        with open(_config_file(), 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_adb_config(path: str, serial: str = '') -> bool:
    """持久化 ADB 程序和目标设备；列表参数调用无需手工转义路径。"""
    import json
    try:
        with open(_config_file(), 'w', encoding='utf-8') as f:
            json.dump({'adb_path': path, 'adb_serial': serial}, f,
                      ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def save_adb_path(path: str) -> bool:
    """兼容旧调用：更新路径，同时保留已经选择的设备地址。"""
    return save_adb_config(path, load_adb_config().get('adb_serial', ''))


def query_adb_devices(adb_path: str, connect_known: bool = False,
                      connect_serial: str = '') -> list:
    """查询指定 ADB server 的设备，并可主动连接填写地址或 MuMu 常见本地端口。"""
    if not adb_path or not os.path.isfile(adb_path):
        return []
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0

    def run(*args, timeout=8):
        try:
            return subprocess.run(
                [adb_path, *args], capture_output=True, timeout=timeout,
                creationflags=flags)
        except (OSError, subprocess.TimeoutExpired):
            return None

    targets = []
    if connect_serial and ':' in connect_serial:
        targets.append(connect_serial)
    if connect_known:
        targets.extend(KNOWN_MUMU_SERIALS)
    for serial in dict.fromkeys(targets):
        if serial:
            run('connect', serial, timeout=3)
    result = run('devices', '-l')
    if result is None:
        return []
    rows = []
    text = result.stdout.decode('utf-8', errors='replace')
    for line in text.replace('\r', '').split('\n')[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        if state not in ('device', 'offline', 'unauthorized'):
            continue
        rows.append({
            'serial': serial,
            'state': state,
            'description': ' '.join(parts[2:]),
        })
    return rows


def parse_adb_state(text: str) -> str:
    """把 ``adb get-state`` 的输出归一为 device/offline/absent。"""
    value = (text or '').strip().lower()
    # adb 的报错里也含 "device"（error: device 'x' not found），必须先判缺席。
    if ('not found' in value or 'cannot connect' in value or 'refused' in value
            or '积极拒绝' in value or 'no devices' in value):
        return 'absent'
    if 'unauthorized' in value or 'offline' in value:
        return 'offline'
    if 'device' in value.splitlines():
        return 'device'
    return 'absent'


def parse_adb_root_output(text: str) -> str:
    """把 ``adb root`` 的输出归一为 restarted/already/unsupported/unknown。"""
    value = (text or '').strip().lower()
    if 'already running as root' in value:
        return 'already'
    if 'restarting adbd as root' in value:
        return 'restarted'
    if 'cannot run as root' in value or 'production builds' in value:
        return 'unsupported'
    return 'unknown'


def request_adb_root(adb_path: str, serial: str, *, timeout: float = 12.0) -> tuple:
    """显式提权：把目标设备的 adbd 重启为 root。

    这是唯一会重启 adbd 的入口，必须由用户操作触发：adbd 重启会断开共用同一
    设备的其它引擎端口转发。返回 ``(ok, message)``，失败原因可直接给用户看。
    """
    if not adb_path or not serial or not os.path.isfile(adb_path):
        return False, '请先选择有效的 ADB 和设备地址'
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
    try:
        result = subprocess.run([adb_path, '-s', serial, 'root'], capture_output=True,
                                timeout=timeout, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f'adb root 执行失败：{type(exc).__name__}'
    output = (result.stdout + result.stderr).decode('utf-8', errors='replace')
    outcome = parse_adb_root_output(output)
    if outcome == 'unsupported':
        return False, '该模拟器不允许 adb root：请在 MuMu 设置中开启 Root 权限并重启模拟器'
    deadline = time.monotonic() + timeout
    uid = ''
    while time.monotonic() < deadline:
        try:
            subprocess.run([adb_path, 'connect', serial], capture_output=True,
                           timeout=3, creationflags=flags)
            probe = subprocess.run([adb_path, '-s', serial, 'shell', 'id', '-u'],
                                   capture_output=True, timeout=3, creationflags=flags)
            uid = probe.stdout.decode('utf-8', errors='replace').strip() if probe.returncode == 0 else ''
        except (OSError, subprocess.TimeoutExpired):
            uid = ''
        if uid == '0':
            return True, '已获取 Root 权限' if outcome != 'already' else 'adb 已经是 Root'
        time.sleep(0.4)
    return False, 'adbd 重启后仍未获得 Root，请重启模拟器后再试'


def probe_default_emulators(adb_path: str, preferred: str = '', *,
                            timeout: float = 0.4) -> Optional[str]:
    """在 Timeline 认识的默认模拟器地址里找一个在线设备。

    先对已知 MuMu 端口各做一次短超时的 ``adb connect``（目标不存在时立即失败），
    再用一次 ``adb devices`` 收口，返回首个在线序列号。不重启 adbd、不读内存，
    因此可以在监听窗口里按秒级节奏反复调用。
    """
    if not adb_path or not os.path.isfile(adb_path):
        return None
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
    serials = [serial for serial in KNOWN_MUMU_SERIALS if serial]
    if preferred and preferred not in serials:
        serials.insert(0, preferred)
    for serial in serials:
        try:
            subprocess.run([adb_path, 'connect', serial], capture_output=True,
                           timeout=timeout, creationflags=flags)
        except (OSError, subprocess.TimeoutExpired):
            continue
    rows = query_adb_devices(adb_path)
    online = {row['serial'] for row in rows if row.get('state') == 'device'}
    if preferred and preferred in online:
        return preferred
    return next((serial for serial in serials if serial in online), None)


def probe_adb_presence(adb_path: str, serial: str, *, connect: bool = True,
                       timeout: float = 3) -> str:
    """轻量探测目标设备是否就绪，不重启 adbd。

    返回 ``device`` / ``offline`` / ``absent`` / ``unknown``。先开 Timeline 再开
    模拟器时，调用方用它把"未启动"与"读取失败"区分开。
    """
    if not adb_path or not serial or not os.path.isfile(adb_path):
        return 'unknown'
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0

    def state() -> str:
        try:
            result = subprocess.run(
                [adb_path, '-s', serial, 'get-state'], capture_output=True,
                timeout=timeout, creationflags=flags)
        except (OSError, subprocess.TimeoutExpired):
            return 'unknown'
        return parse_adb_state((result.stdout + b'\n' + result.stderr).decode('utf-8', errors='replace'))

    first = state()
    if first == 'device' or not connect or ':' not in serial:
        return first
    try:
        subprocess.run([adb_path, 'connect', serial], capture_output=True,
                       timeout=timeout, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return first
    return state()


def probe_adb_root(adb_path: str, serial: str, timeout: float = 5) -> Optional[bool]:
    """只探测不改变 adbd：True=已是 root，False=非 root，None=探测失败。

    不在这里执行 ``adb root``。adbd 重启属于进程级副作用，会打断共用同一设备
    的其它引擎；需要提权时必须由用户显式触发。
    """
    if not adb_path or not serial or not os.path.isfile(adb_path):
        return None
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
    try:
        result = subprocess.run(
            [adb_path, '-s', serial, 'shell', 'id -u'], capture_output=True,
            timeout=timeout, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    uid = result.stdout.strip()
    return uid == b'0' if uid.isdigit() else None


def find_mumu_adb() -> Optional[str]:
    """查找 adb.exe: 配置缓存 -> 运行中模拟器 -> PATH -> ANDROID_HOME -> 多盘符常见路径 -> 注册表"""
    import shutil
    saved = load_adb_config().get('adb_path')
    if saved and os.path.isfile(saved):
        return saved
    # 优先使用正在运行的模拟器自带的 adb (参考 MAA 探测链: 新版 MuMu 的 adb
    # 在 nx_main/ 下, 且只有它自己的 adb server 会自报 127.0.0.1:16384 之类
    # 的设备地址; PATH/SDK 里的其它 adb 可能认不出模拟器设备)
    running = find_running_emulator_adbs()
    if running:
        return running[0]['adb_path']
    p = shutil.which("adb")
    if p:
        return p
    # Android SDK platform-tools
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        home = os.environ.get(env)
        if home:
            q = os.path.join(home, "platform-tools", "adb.exe")
            if os.path.isfile(q):
                return q
    # 常见 MuMu 安装布局 x 各盘符
    patterns = [
        os.path.join("MuMu9", "emulator", "MuMuPlayer-12.0", "shell", "adb.exe"),
        os.path.join("Netease", "MuMuPlayer-12.0", "shell", "adb.exe"),
        os.path.join("MuMuPlayer-12.0", "shell", "adb.exe"),
        os.path.join("MuMu Player 12", "shell", "adb.exe"),
        os.path.join("MuMu Player 12", "nx_main", "adb.exe"),
        os.path.join("MuMuPlayer-12.0", "nx_main", "adb.exe"),
        os.path.join("MuMu Player 12", "vmonitor", "bin", "adb_server.exe"),
        os.path.join("MuMuPlayer", "shell", "adb.exe"),
        os.path.join("MuMu", "shell", "adb.exe"),
    ]
    for drive in "CDEFG":
        for base in (f"{drive}:\\Program Files", f"{drive}:\\Program Files (x86)",
                     f"{drive}:\\"):
            for pat in patterns:
                q = os.path.join(base, pat)
                if os.path.isfile(q):
                    return q
    try:
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for kp in (r"SOFTWARE\Netease\MuMuPlayer", r"SOFTWARE\Netease\MuMuPlayer-12.0",
                       r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer-12.0",
                       r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer-12.0"):
                try:
                    key = winreg.OpenKey(root, kp)
                    install = None
                    for val in ("InstallDir", "InstallLocation", "DisplayIcon"):
                        try:
                            install = winreg.QueryValueEx(key, val)[0]
                            break
                        except Exception:
                            continue
                    if not install:
                        continue
                    install = install.strip('"')
                    if os.path.isfile(install):        # DisplayIcon 指向 exe
                        install = os.path.dirname(install)
                    for sub in (os.path.join("nx_main", "adb.exe"),
                                os.path.join("shell", "adb.exe")):
                        adb = os.path.join(install, sub)
                        if os.path.isfile(adb):
                            return adb
                except Exception:
                    pass
    except Exception:
        pass
    return None


_EMULATOR_PROCESS_HINTS = (
    'mumu', 'nemu', 'mumunx', 'dnplayer', 'ldplayer', 'ldvboxheadless',
    'nox', 'memu', 'bluestacks', 'hd-player', 'hd-agent',
)
_EMULATOR_ADB_RELATIVE_PATHS = (
    # 新版 MuMu 12 首选: adb 已移至 nx_main (MAA 探测链第一候选)
    os.path.join('nx_main', 'adb.exe'),
    # 新版 MuMu 12 备选: vmonitor 自带的 adb_server
    os.path.join('vmonitor', 'bin', 'adb_server.exe'),
    'adb.exe',
    os.path.join('shell', 'adb.exe'),
    os.path.join('nx_device', '12.0', 'shell', 'adb.exe'),
    os.path.join('emulator', 'MuMuPlayer-12.0', 'shell', 'adb.exe'),
    os.path.join('MuMuPlayer-12.0', 'shell', 'adb.exe'),
    os.path.join('platform-tools', 'adb.exe'),
    'nox_adb.exe',
    'HD-Adb.exe',
)


def _running_process_paths():
    """返回 (进程名, 可执行文件路径)；权限不足的单个进程直接跳过。"""
    try:
        import psutil
    except ImportError:
        return []
    result = []
    for proc in psutil.process_iter(('name', 'exe')):
        try:
            name = proc.info.get('name') or ''
            exe = proc.info.get('exe') or ''
            if name and exe:
                result.append((name, exe))
        except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            continue
    return result


def find_running_emulator_adbs(processes=None):
    """从正在运行的模拟器进程路径反推安装目录中的 ADB 候选。

    返回 [{'adb_path', 'process_name', 'process_path'}]。processes 参数供离线
    测试注入，格式同样为 (name, executable_path)。这里只做浅层固定路径匹配，
    不递归扫描整块磁盘。
    """
    processes = _running_process_paths() if processes is None else list(processes)
    found = []
    seen = set()
    for process_name, process_path in processes:
        process_name = str(process_name or '')
        process_path = os.path.normpath(str(process_path or ''))
        fingerprint = f'{process_name} {process_path}'.lower()
        if not process_path or not any(hint in fingerprint for hint in _EMULATOR_PROCESS_HINTS):
            continue

        roots = []
        root = os.path.dirname(process_path)
        for _ in range(5):
            if not root or root in roots or os.path.dirname(root) == root:
                break
            roots.append(root)
            root = os.path.dirname(root)

        candidates = []
        for base in roots:
            candidates.extend(os.path.join(base, rel)
                              for rel in _EMULATOR_ADB_RELATIVE_PATHS)
            candidates.extend(glob.glob(os.path.join(base, '*', 'shell', 'adb.exe')))
            candidates.extend(glob.glob(os.path.join(base, '*', '*', 'shell', 'adb.exe')))
        for candidate in candidates:
            candidate = os.path.normpath(candidate)
            key = os.path.normcase(os.path.abspath(candidate))
            if key in seen or not os.path.isfile(candidate):
                continue
            seen.add(key)
            found.append({
                'adb_path': candidate,
                'process_name': process_name,
                'process_path': process_path,
            })
    return found


class TcpChannel:
    """设备侧 memsrv v5 常驻快照服务（adb forward TCP 长连接）。

    只接受 ``AKMSRV5`` 握手。二进制缺失、版本不符或读取异常都会关闭
    socket 并抛错；调用方不得回退到旧协议、shell/dd 或 adb exec-out dd。"""

    PORT = 27271   # 默认端口; 多通道共存时 (如敌人监控 27271 + RNG 27272) 用 port 参数隔离
    SRV_DIR = '/data/local/tmp'
    SERVICE_NAME = 'memsrv'
    SERVICE_RESTART_ALL = True
    PROTOCOL_VERSION = 5
    BANNER_V5 = b"AKMSRV5\n"   # 动态事务 + 设备侧完整帧校验
    BANNER = BANNER_V5
    SCAN_MAGIC = 0xFFFFFFFFFFFFFFFF
    PACKED_READ_MAGIC = 0xFFFFFFFFFFFFFFFE
    TXN_READ_MAGIC = 0xFFFFFFFFFFFFFFFD
    PLAN_UPLOAD_MAGIC = 0xFFFFFFFFFFFFFFFC
    PLAN_EXEC_MAGIC = 0xFFFFFFFFFFFFFFFB
    GUARDED_TXN_MAGIC = 0xFFFFFFFFFFFFFFFA
    COORDINATED_EXEC_MAGIC = 0xFFFFFFFFFFFFFFF9
    MAX_REQUESTS = 8192
    MAX_REQUEST_SIZE = 4 * 1024 * 1024
    MAX_BATCH_BYTES = 64 * 1024 * 1024
    MAX_GUARD_ATTEMPTS = 8
    TXN_KIND_DIRECT = 0
    TXN_KIND_DEREF = 1
    TXN_KIND_ARRAY_DEREF = 2
    TXN_KIND_ARRAY_PTR = 3
    TXN_KIND_LIST_ITEMS = 4
    TXN_REUSE_DATA = 256

    def __init__(self, mc: 'MemCore', read_timeout: float = 5.0, port: int = None):
        self.mc = mc
        self.read_timeout = read_timeout
        self.port = port or self.PORT
        self.host_port = self.port
        self.sock: Optional[socket.socket] = None
        self.mode: Optional[str] = None   # 仅 'srv'
        self.srv_version = 0              # 仅 PROTOCOL_VERSION
        self._memsrv_restarted = False    # 本次 _push_memsrv 是否重推并杀了旧服务
        self._lock = threading.Lock()   # 同一时间只允许一个 batch_read
        self._stats_lock = threading.Lock()
        self._frame_stats = self._new_frame_stats()
        self.read_diagnostics = None
        if os.environ.get('TIMELINE_PROFILE_READS') == '1':
            try:
                from .read_diagnostics import ReadDiagnostics
            except ImportError:  # standalone tools use flat imports
                from read_diagnostics import ReadDiagnostics
            self.read_diagnostics = ReadDiagnostics()
        # v5 把依赖读取计划常驻在设备端。稳定帧只发送 EXEC，不再上传事务描述，
        # 也不在 Windows 端逐结果重扫指针。链路变化产生的未命中仍在当帧实读，
        # 下一帧进入一次拓扑捕获，随后上传新的计划。
        self._prefetch_plan: List[Tuple[int, int]] = []
        self._prefetch_ops = []
        self._prefetch_sizes = []
        self._prefetch_values = {}
        self._prefetch_prefix = {}
        self._frame_plan: List[Tuple[int, int]] = []
        self._frame_plan_seen = set()
        self._frame_ops = []
        self._frame_op_indices = {}
        self._frame_direct_requests = set()
        self._frame_pointer_sources = {}
        self._frame_pointer_values = []
        self._prefetch_active = False
        self._capture_topology = True
        self._capture_next_frame = False
        self._plan_uploaded = False
        self._guard_addr = 0
        self._guard_size = 0
        self._guard_attempts = 3
        self._device_guard = {}
        self._pending_optional_capture = None

    @staticmethod
    def _new_frame_stats() -> dict:
        return {
            'batches': 0,
            'requests': 0,
            'requested_bytes': 0,
            'returned_bytes': 0,
            'io_ms': 0.0,
            'max_batch_ms': 0.0,
        }

    def reset_frame_stats(self) -> None:
        """开始一个逻辑采样帧的 I/O 统计。

        高频主通道只有 EnemyPollWorker 使用；详情页使用独立端口，因此这里
        不会把详情读取混进主帧指标。
        """
        with self._stats_lock:
            self._frame_stats = self._new_frame_stats()
        if self.read_diagnostics is not None:
            report = self.read_diagnostics.report_due(time.monotonic())
            self.read_diagnostics.new_round()
            if report:
                try:
                    print(f'[读取分类 port={self.port}] {report}')
                except Exception:
                    pass  # A closed diagnostic sink must not interrupt sampling.

    def frame_stats(self) -> dict:
        with self._stats_lock:
            return dict(self._frame_stats)

    def _record_batch_stats(self, requests, results, elapsed_ms: float) -> None:
        requested = sum(max(0, int(size)) for _addr, size in requests)
        returned = sum(len(data) for data in (results or ()) if data)
        with self._stats_lock:
            stats = self._frame_stats
            stats['batches'] += 1
            stats['requests'] += len(requests)
            stats['requested_bytes'] += requested
            stats['returned_bytes'] += returned
            stats['io_ms'] += elapsed_ms
            stats['max_batch_ms'] = max(stats['max_batch_ms'], elapsed_ms)

    # ---------- 服务部署 ----------

    def _push_memsrv(self) -> bool:
        """推送 memsrv 二进制 + 包装脚本到设备（SHA-256 幂等）。"""
        self._memsrv_restarted = False
        try:
            local = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 'bin', 'memsrv')
            if not os.path.exists(local):
                return False
            with open(local, 'rb') as binary:
                local_sha256 = hashlib.sha256(binary.read()).hexdigest()
            remote = f'{self.SRV_DIR}/{self.SERVICE_NAME}'
            remote_sha256 = self.mc.shell(
                f"(sha256sum {remote} 2>/dev/null || "
                f"toybox sha256sum {remote} 2>/dev/null || "
                f"cat {remote}.sha256 2>/dev/null)").strip().split()
            remote_sha256 = remote_sha256[0].lower() if remote_sha256 else ''
            if remote_sha256 != local_sha256:
                self.mc.adb('push', local, remote)
                self.mc.shell(f"chmod 755 {remote}")
                self.mc.shell(
                    f"printf '%s\\n' '{local_sha256}' > "
                    f"{remote}.sha256")
                # Refresh only listeners using this service binary family.
                self._kill_own_nc(all_ports=self.SERVICE_RESTART_ALL)
                self._memsrv_restarted = True
            # 包装脚本每次重写: 每次连接都用 pidof 动态解析 PID (游戏重启自愈)
            self.mc.shell(
                f"printf '#!/system/bin/sh\\nexec {remote} "
                f"$(pidof {self.mc.package})\\n' > {remote}.sh")
            self.mc.shell(f"chmod 755 {remote}.sh")
            return True
        except Exception:
            return False

    def _server_up(self) -> bool:
        """端口可连 (注意: nc 活着但服务程序 exec 失败的半死状态也返回 True)"""
        try:
            socket.create_connection(("127.0.0.1", self.host_port), timeout=2).close()
            return True
        except OSError:
            return False

    def _start_service(self):
        """启动设备侧 memsrv v5；部署失败即报错，不启动 shell 服务。"""
        if not self._push_memsrv():
            raise RuntimeError(
                'memsrv v5 二进制缺失或部署失败；已禁用所有兼容读取路径')
        self._launch_service()

    def _launch_service(self):
        self.mc.shell(f"setsid nc -L -p {self.port} "
                      f"{self.SRV_DIR}/{self.SERVICE_NAME}.sh </dev/null >/dev/null 2>&1 &")
        time.sleep(0.5)

    def _kill_own_nc(self, *, all_ports=False):
        """Restart our listener(s) without stopping unrelated engines or apps."""
        wrapper = f'{self.SRV_DIR}/{self.SERVICE_NAME}.sh'
        port_filter = '' if all_ports else (
            f"printf '%s\\n' \"$args\" | grep -Fqx -- '{self.port}' && ")
        self.mc.shell(
            "for p in $(pidof nc); do "
            "args=$(tr '\\0' '\\n' </proc/$p/cmdline 2>/dev/null) || continue; "
            f"printf '%s\\n' \"$args\" | grep -Fqx -- '{wrapper}' && "
            f"{port_filter}kill \"$p\" 2>/dev/null; done",
            timeout=10)

    def _ensure_server(self):
        """启动设备侧服务并建立 adb forward (幂等; 5555 是 adbd 占用, 避开)。
        每次连接都先查版本: 二进制变更时 _push_memsrv 会杀旧服务, 此处负责重启。"""
        self.mc.adb("forward", f"tcp:{self.port}", f"tcp:{self.port}")
        if not self._push_memsrv():
            raise RuntimeError(
                'memsrv v5 二进制缺失或部署失败；无法读取游戏内存')
        if self._memsrv_restarted:
            time.sleep(0.3)           # 等旧 nc 退出
            self._start_service()
            return
        if self._server_up():
            return   # forward 已有, 服务已在
        self._start_service()

    # ---------- 连接 ----------

    def open(self):
        self.close()
        self._ensure_server()
        try:
            self._connect_once()
            return
        except (IOError, OSError):
            self.close()
        # 半死状态 (端口可连但协议不通, 如服务程序 exec 失败): 杀掉本端口 nc 强制重启再试
        try:
            self._kill_own_nc()
        except Exception:
            pass
        time.sleep(0.3)
        self._start_service()
        self._connect_once()   # 再失败直接上抛，不存在兼容读取路径

    def _connect_once(self):
        self.sock = socket.create_connection(("127.0.0.1", self.host_port), timeout=10)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # memsrv v5 主动发送固定 8 字节横幅。
        self.sock.settimeout(1.0)
        try:
            b = self._read_exact(8)
        except (socket.timeout, OSError):
            b = b''
        self.sock.settimeout(self.read_timeout)
        if b == self.BANNER:
            self.mode = 'srv'
            self.srv_version = self.PROTOCOL_VERSION
            return
        self.close()
        label = b.decode('ascii', errors='replace').strip() or '无握手'
        raise IOError(f'仅支持 memsrv v5，设备返回: {label}')

    # ---------- 设备侧扫描 (memsrv v5) ----------

    def scan(self, addr: int, size: int, needles: List[bytes]) -> dict:
        """设备侧模式扫描: 在 [addr, addr+size) 内搜索全部 needle,
        返回 {needle: [命中绝对地址...]}；只允许 memsrv v5。
        命中地址数单针上限 65536 (memsrv MAX_HITS)。"""
        if self.mode != 'srv' or self.srv_version != self.PROTOCOL_VERSION:
            raise RuntimeError('设备侧扫描要求 memsrv v5')
        with self._lock:
            if not self.sock:
                self.open()
            if self.srv_version != self.PROTOCOL_VERSION:
                raise RuntimeError('设备侧扫描要求 memsrv v5')
            try:
                hdr = struct.pack('<Q', self.SCAN_MAGIC)
                hdr += struct.pack('<QQI', addr, size, len(needles))
                for nd in needles:
                    if not (0 < len(nd) <= 64):
                        raise ValueError("needle 长度须为 1..64")
                    hdr += struct.pack('<I', len(nd)) + nd
                self.sock.sendall(hdr)
                out = {}
                for nd in needles:
                    (cnt,) = struct.unpack('<q', self._read_exact(8))
                    if cnt < 0:
                        out[nd] = []
                        continue
                    data = self._read_exact(cnt * 8)
                    out[nd] = list(struct.unpack('<%dQ' % cnt, data))
                return out
            except Exception:
                self.close()
                raise

    def close(self):
        self.clear_frame_prefetch()
        if self.sock:
            # 另一个线程可能正阻塞在 recv()；先 shutdown 才能在 Windows 上
            # 可靠唤醒它，单纯 close() 不保证立即中断跨线程的阻塞读取。
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except (AttributeError, OSError):
                pass
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

    def _read_exact(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            c = self.sock.recv(n - len(buf))
            if not c:
                raise IOError("TCP 通道 EOF")
            buf += c
        return bytes(buf)

    # ---------- 批量读取 ----------

    def begin_frame_prefetch(self) -> bool:
        """执行设备端常驻计划并取得当前完整帧的原始数据。

        这里只复用地址拓扑；返回数据均由设备在本次调用中重新读取，绝不沿用
        上一帧值。稳定拓扑不再在 Windows 端重建依赖图。
        """
        self._prefetch_values = {}
        self._prefetch_prefix = {}
        self._frame_plan = []
        self._frame_plan_seen = set()
        self._frame_ops = []
        self._frame_op_indices = {}
        self._frame_direct_requests = set()
        self._frame_pointer_sources = {}
        self._frame_pointer_values = []
        self._prefetch_active = False
        self._device_guard = {}
        self._capture_topology = bool(
            self._capture_next_frame or not self._plan_uploaded)
        self._capture_next_frame = False
        operations = list(self._prefetch_ops)
        if self.mode != 'srv' or self.srv_version != self.PROTOCOL_VERSION \
                or not self._plan_uploaded or not operations:
            return False
        values, guard = self.execute_frame_plan(operations)
        self._device_guard = guard
        resolved = []
        conflicts = set()
        for index, (op, data) in enumerate(zip(operations, values)):
            request = None
            if op[0] == 'direct':
                request = (int(op[1]), int(op[2]))
            elif op[0] == 'deref':
                _kind, ref, pointer_offset, addend, size = op
                source = values[int(ref)] if 0 <= int(ref) < index else None
                if source and 0 <= int(pointer_offset) <= len(source) - 8:
                    base = struct.unpack_from('<Q', source, int(pointer_offset))[0]
                    request = (base + int(addend), int(size))
            elif op[0] == 'list_items':
                _kind, ref, pointer_offset, count_offset, bound = op
                source = values[int(ref)] if 0 <= int(ref) < index else None
                if (source is not None and 0 <= pointer_offset <= len(source) - 8
                        and 0 <= count_offset <= len(source) - 4):
                    base = struct.unpack_from('<Q', source, pointer_offset)[0]
                    count = struct.unpack_from('<i', source, count_offset)[0]
                    if base and 0 < count <= bound // 8:
                        request = (base + 0x20, count * 8)
            resolved.append(request)
            if request is not None and data is not None and len(data) == request[1]:
                previous = self._prefetch_prefix.get(request[0], b'')
                overlap = min(len(previous), len(data))
                if previous[:overlap] != data[:overlap]:
                    conflicts.add(request[0])
                self._prefetch_values[request] = data
                # Only a complete current-transaction block can cover a
                # shorter request at the identical base address. No cross-
                # frame values, inferred ranges or partial reads are reused.
                if len(data) == request[1]:
                    previous = self._prefetch_prefix.get(request[0], b'')
                    if len(data) > len(previous):
                        self._prefetch_prefix[request[0]] = data
        if conflicts:
            self._device_guard['complete'] = False
            self._capture_next_frame = True
            self._prefetch_values = {key: value for key, value in self._prefetch_values.items()
                                     if key[0] not in conflicts}
            for address in conflicts:
                self._prefetch_prefix.pop(address, None)
        self._prefetch_active = True
        return True

    def queue_optional_capture(self, requests, guard_address, accept):
        """Queue one optional domain for the next resident capture only.

        No values survive a round. Cold plans retain the standalone path.
        The callback receives its own guard, never the core domain's guard.
        """
        if (not requests or not self._plan_uploaded or not self._prefetch_ops
                or not self.sock or self.mode != 'srv'
                or self.srv_version != self.PROTOCOL_VERSION
                or guard_address != self._guard_addr or self._guard_size != 4):
            return False
        if getattr(self, '_pending_optional_capture', None) is not None:
            raise RuntimeError('optional capture already queued')
        operations = [('direct', address, size) for address, size in requests]
        encoded, sizes = self._encode_operations(operations)
        self._pending_optional_capture = (b''.join(encoded), sizes, accept)
        return True

    def end_frame_prefetch(self) -> None:
        """提交本帧实际访问的地址计划，供下一帧重新读取。"""
        self._pending_optional_capture = None
        if self._capture_topology and self._frame_plan:
            self._prefetch_plan = list(self._frame_plan)
            self._prefetch_ops = list(self._frame_ops)
            self.upload_frame_plan(self._prefetch_ops)
            self._plan_uploaded = True
            self._capture_topology = False
            self._capture_next_frame = False
        self._prefetch_values = {}
        self._prefetch_prefix = {}
        self._frame_plan = []
        self._frame_plan_seen = set()
        self._frame_ops = []
        self._frame_op_indices = {}
        self._frame_direct_requests = set()
        self._frame_pointer_sources = {}
        self._frame_pointer_values = []
        self._prefetch_active = False

    def clear_frame_prefetch(self) -> None:
        self._pending_optional_capture = None
        self._prefetch_plan = []
        self._prefetch_ops = []
        self._prefetch_sizes = []
        self._prefetch_values = {}
        self._prefetch_prefix = {}
        self._frame_plan = []
        self._frame_plan_seen = set()
        self._frame_ops = []
        self._frame_op_indices = {}
        self._frame_direct_requests = set()
        self._frame_pointer_sources = {}
        self._frame_pointer_values = []
        self._prefetch_active = False
        self._capture_topology = True
        self._capture_next_frame = False
        self._plan_uploaded = False
        self._device_guard = {}

    def configure_frame_guard(self, addr: int, size: int = 4,
                              attempts: int = 3) -> None:
        """设置设备内完整帧保护字段；变化后下一帧重新上传常驻计划。"""
        config = (int(addr or 0), int(size or 0), max(1, min(8, int(attempts))))
        current = (self._guard_addr, self._guard_size, self._guard_attempts)
        if config == current:
            return
        self._guard_addr, self._guard_size, self._guard_attempts = config
        self._plan_uploaded = False
        self._capture_topology = True

    def device_frame_guard(self) -> dict:
        """返回最近一次设备端计划执行的起止帧与内部重试次数。"""
        return dict(self._device_guard)

    def has_frame_prefetch(self) -> bool:
        """Whether this round has device-plan results (not a validity claim)."""
        return self._prefetch_active

    def _remember_frame_request(self, request, *, plan_direct=False) -> int:
        if not self._capture_topology:
            return -1
        if plan_direct:
            self._frame_direct_requests.add(request)
        known = self._frame_op_indices.get(request)
        if known is not None:
            if plan_direct:
                self._frame_ops[known] = ('direct', request[0], request[1])
            return known
        addr, size = request
        op = ('direct', addr, size)
        # 找离目标地址最近的、本帧前序结果内真实指针。只允许正向小偏移，
        # 覆盖 Object+field/Array+items；误判只会造成预取未命中并同帧实读。
        values = self._frame_pointer_values
        lo = bisect.bisect_left(values, max(0, addr - 0x1000))
        hi = bisect.bisect_right(values, addr)
        if hi > lo and not plan_direct:
            pointer = values[hi - 1]
            source_index, pointer_offset = self._frame_pointer_sources[pointer]
            op = ('deref', source_index, pointer_offset,
                  addr - pointer, size)
        index = len(self._frame_ops)
        self._frame_op_indices[request] = index
        self._frame_ops.append(op)
        self._frame_plan_seen.add(request)
        self._frame_plan.append(request)
        return index

    def bind_frame_dependency(self, request, source_request, source_data, *,
                              pointer_offset=0, addend=0) -> bool:
        """Bind an exact object pointer observed in this capture to a later read.

        Unlike nearest-pointer inference, the caller supplies the actual pointer
        slot and its current bytes. Only next-frame topology changes: no result
        cache, guard or operation index is changed. Forward references fail shut.
        Offsets are explicit caller-owned field offsets, never inferred from
        neighbouring pointers. A complete source block is required.
        """
        if (not self._capture_topology or pointer_offset < 0 or addend < 0
                or pointer_offset + 8 > source_request[1]):
            return False
        source = self._frame_op_indices.get(source_request)
        target = self._frame_op_indices.get(request)
        if source is None or target is None or source >= target:
            return False
        if not source_data or len(source_data) != source_request[1]:
            return False
        pointer = struct.unpack_from('<Q', source_data, pointer_offset)[0]
        if not pointer or pointer + addend != request[0]:
            return False
        self._frame_ops[target] = ('deref', source, pointer_offset, addend, request[1])
        return True

    def bind_counted_list(self, request, source_request, source_data, *,
                          pointer_offset, count_offset, max_count) -> bool:
        """Plan-only IL2CPP pointer-array expansion with a caller-owned bound.

        Uses the same captured header for pointer AND count. The device checks
        array capacity; consumers retain their original object/identity guards.
        Does not cache misses or change current-round acceptance.
        """
        if (not self._capture_topology or not 0 < max_count <= self.MAX_REQUEST_SIZE // 8
                or min(pointer_offset, count_offset) < 0
                or pointer_offset + 8 > source_request[1]
                or count_offset + 4 > source_request[1]
                or source_data is None or len(source_data) != source_request[1]):
            return False
        source = self._frame_op_indices.get(source_request)
        target = self._frame_op_indices.get(request)
        if (source is None or target is None or source >= target
                or request in self._frame_direct_requests):
            return False
        pointer = struct.unpack_from('<Q', source_data, pointer_offset)[0]
        count = struct.unpack_from('<i', source_data, count_offset)[0]
        if (not pointer or not 0 < count <= max_count
                or request != (pointer + 0x20, count * 8)):
            return False
        self._frame_ops[target] = ('list_items', source, pointer_offset,
                                   count_offset, max_count * 8)
        return True

    def _remember_batch_results(self, requests, results, *, plan_direct=False):
        """Resolve exact same-batch pointer edges after preceding bytes arrive.

        Planning only: returned bytes and frame acceptance are unchanged.
        No nearest-pointer search here; only backward, exact object addresses.
        Explicit direct calls retain their original addressing semantics.
        """
        if not self._capture_topology:
            return
        complete_sources = set()
        for request, data in zip(requests, results):
            target = self._frame_op_indices.get(request)
            source = self._frame_pointer_sources.get(request[0])
            if (not plan_direct and request not in self._frame_direct_requests
                    and target is not None and source is not None
                    and source[0] in complete_sources
                    and source[0] < target and self._frame_ops[target][0] == 'direct'):
                self._frame_ops[target] = ('deref', source[0], source[1], 0, request[1])
            self._remember_frame_result(request, data)
            if target is not None and data is not None and len(data) == request[1]:
                complete_sources.add(target)

    def _remember_frame_result(self, request, data) -> None:
        if not self._capture_topology:
            return
        index = self._frame_op_indices.get(request)
        if index is None or not data:
            return
        is_ptr = getattr(self.mc, 'is_ptr', None)
        if not callable(is_ptr):
            return
        # IL2CPP 64 位对象/数组中的引用字段均按 8 字节对齐。
        for offset in range(0, len(data) - 7, 8):
            pointer = struct.unpack_from('<Q', data, offset)[0]
            if pointer in self._frame_pointer_sources or not is_ptr(pointer):
                continue
            self._frame_pointer_sources[pointer] = (index, offset)
            bisect.insort(self._frame_pointer_values, pointer)

    def batch_read(self, requests: List[Tuple[int, int]], *,
                   force_live: bool = False,
                   remember: bool = True,
                   plan_direct: bool = False) -> List[Optional[bytes]]:
        """批量读取；plan_direct 禁止以邻近指针猜测请求的地址依赖。

        只影响下轮计划寻址，不缓存值或跳过帧保护。调用方仍每轮从当前
        父对象解析真实请求地址；地址变化未命中时补读并使本帧失效。
        默认保留既有调用的拓扑策略，显式请求不应依赖无关动态指针。
        """
        normalized = [(int(addr), int(size)) for addr, size in requests]
        if remember and self._capture_topology:
            for request in normalized:
                self._remember_frame_request(request, plan_direct=plan_direct)
        if self._prefetch_active and not force_live:
            out: List[Optional[bytes]] = [None] * len(normalized)
            missing, missing_indices = [], []
            for index, request in enumerate(normalized):
                data = self._prefetch_values.get(request)
                if request not in self._prefetch_values:
                    block = self._prefetch_prefix.get(request[0])
                    if block is not None and 0 < request[1] <= len(block):
                        data = block[:request[1]]
                if data is None:
                    missing_indices.append(index)
                    missing.append(request)
                else:
                    out[index] = data
            if self.read_diagnostics is not None:
                self.read_diagnostics.record('core.plan_hit', [
                    request for request, data in zip(normalized, out) if data is not None])
                self.read_diagnostics.record('core.plan_miss', missing)
            if not missing:
                if remember:
                    self._remember_batch_results(normalized, out, plan_direct=plan_direct)
                return out
            fetched = self._batch_read_live(missing)
            if self.read_diagnostics is not None:
                self.read_diagnostics.miss('core', missing, fetched)
            # 当前设备计划未覆盖新地址；本帧立即实读保证数据最新，下一帧完整
            # 捕获一次拓扑并上传新计划。绝不以旧结果代替当前值。
            self._capture_next_frame = True
            self._device_guard['complete'] = False
            for index, data in zip(missing_indices, fetched):
                out[index] = data
            if remember and self._capture_topology:
                self._remember_batch_results(normalized, out, plan_direct=plan_direct)
            return out
        if self.read_diagnostics is not None:
            self.read_diagnostics.record(
                'core.force_live' if force_live else 'core.unplanned', normalized)
        out = self._batch_read_live(normalized)
        if remember and self._capture_topology:
            self._remember_batch_results(normalized, out, plan_direct=plan_direct)
        return out

    def _batch_read_live(self, requests) -> List[Optional[bytes]]:
        started = time.perf_counter()
        results = None
        with self._lock:
            if not self.sock:
                self.open()
            try:
                if self.mode != 'srv' or self.srv_version != self.PROTOCOL_VERSION:
                    raise RuntimeError('实时读取要求 memsrv v5')
                results = self._batch_srv(requests)
            except Exception:
                self.close()
                raise
        self._record_batch_stats(
            requests, results, (time.perf_counter() - started) * 1000.0)
        return results

    def _read_packed_response(self, requests, *, variable_sizes=()) -> List[Optional[bytes]]:
        (count,) = struct.unpack('<Q', self._read_exact(8))
        if count != len(requests):
            raise IOError(f"memsrv 合并响应数量错误: {count} != {len(requests)}")
        raw_lengths = self._read_exact(count * 8)
        lengths = struct.unpack('<%dq' % count, raw_lengths)
        if any(got > int(request[-1]) for request, got in zip(requests, lengths)):
            raise IOError('memsrv response exceeds declared size')
        payload_size = sum(length for length in lengths if length > 0)
        payload = self._read_exact(payload_size)
        out: List[Optional[bytes]] = []
        offset = 0
        for index, (request, got) in enumerate(zip(requests, lengths)):
            size = int(request[-1])
            if got <= 0:
                out.append(b'' if got == 0 and index in variable_sizes else None)
                continue
            data = payload[offset:offset + got]
            offset += got
            out.append(data if got == size or index in variable_sizes else None)
        return out

    def _batch_srv(self, requests: List[Tuple[int, int]]) -> List[Optional[bytes]]:
        if self.srv_version != self.PROTOCOL_VERSION:
            raise RuntimeError('批量读取要求 memsrv v5')
        hdr = struct.pack('<QQ', self.PACKED_READ_MAGIC, len(requests))
        hdr += b''.join(struct.pack('<QQ', a, s) for a, s in requests)
        self.sock.sendall(hdr)
        return self._read_packed_response(requests)

    def transaction_read(self, operations) -> List[Optional[bytes]]:
        """在设备端顺序执行一组直接/依赖读取，仅 memsrv v5 可用。

        operation 支持：
          ('direct', addr, size)
          ('deref', result_index, pointer_offset, addend, size)
          ('array_deref', result_index, array_pointer_offset, index_offset,
                          object_addend, size)
          ('array_ptr', result_index, array_pointer_offset, index_offset)
        deref 会从前序结果的 pointer_offset 处读取 u64 指针，加 addend 后读取。
        整个事务在同一次主机-模拟器往返内完成；不复用任何上一帧数值。
        """
        if self.mode != 'srv' or self.srv_version != self.PROTOCOL_VERSION:
            raise RuntimeError('设备侧读取事务要求 memsrv v5')
        if not operations:
            return []
        encoded, sizes = self._encode_operations(operations)
        started = time.perf_counter()
        results = None
        with self._lock:
            if not self.sock:
                self.open()
            if self.mode != 'srv' or self.srv_version != self.PROTOCOL_VERSION:
                raise RuntimeError('设备侧读取事务要求 memsrv v5')
            try:
                payload = struct.pack('<QQ', self.TXN_READ_MAGIC,
                                      len(operations)) + b''.join(encoded)
                self.sock.sendall(payload)
                results = self._read_packed_response(
                    [(0, size) for size in sizes], variable_sizes={
                        i for i, op in enumerate(operations) if op[0] == 'list_items'})
            except Exception:
                self.close()
                raise
        direct_requests = [(0, size) for size in sizes]
        self._record_batch_stats(
            direct_requests, results,
            (time.perf_counter() - started) * 1000.0)
        return results

    def guarded_transaction_read(self, operations, guard_addr: int,
                                 guard_size: int = 4,
                                 max_attempts: int = 8):
        """在一次主机往返内执行带逻辑帧守卫的动态事务。

        设备在每次尝试的事务前后读取 ``guard_addr``，两值
        相同才接受，否则在设备内重做全部 operations。返回
        ``(results, guard)``，其中 guard 含 attempts/start/end/complete。

        operations 除 direct/deref 外支持：

        - ``('array_ptr', ref, array_pointer_offset, index_offset)``：返回
          本次事务的 ``array[index]`` u64 对象指针；
        - ``('array_deref', ref, array_pointer_offset, index_offset,
          object_addend, size)``：直接读取本次选中对象的内容。
        """
        guard_addr = int(guard_addr)
        guard_size = int(guard_size)
        max_attempts = int(max_attempts)
        if not operations:
            raise ValueError('守卫事务操作不能为空')
        if not (0 < guard_addr <= 0xFFFFFFFFFFFFFFFF):
            raise ValueError('guard_addr 必须是正的 u64 地址')
        if guard_size not in (4, 8):
            raise ValueError('guard_size 必须是 4 或 8')
        if not (1 <= max_attempts <= self.MAX_GUARD_ATTEMPTS):
            raise ValueError(
                f'max_attempts 必须为 1..{self.MAX_GUARD_ATTEMPTS}')
        encoded, sizes = self._encode_operations(operations)
        started = time.perf_counter()
        results = None
        with self._lock:
            if not self.sock:
                self.open()
            if (self.mode != 'srv'
                    or self.srv_version != self.PROTOCOL_VERSION):
                raise RuntimeError('守卫读取事务要求 memsrv v5')
            try:
                payload = struct.pack(
                    '<QQQII', self.GUARDED_TXN_MAGIC, len(operations),
                    guard_addr, guard_size, max_attempts)
                self.sock.sendall(payload + b''.join(encoded))
                attempts, guard_start, guard_end = struct.unpack(
                    '<QQQ', self._read_exact(24))
                results = self._read_packed_response(
                    [(0, size) for size in sizes], variable_sizes={
                        i for i, op in enumerate(operations) if op[0] == 'list_items'})
            except Exception:
                self.close()
                raise
        direct_requests = [(0, size) for size in sizes]
        self._record_batch_stats(
            direct_requests, results,
            (time.perf_counter() - started) * 1000.0)
        if self.read_diagnostics is not None:
            self.read_diagnostics.transaction(
                'transport.guarded', attempts, guard_start != guard_end)
        return results, self._make_guard_result(
            attempts, guard_start, guard_end, guarded=True)

    @staticmethod
    def _make_guard_result(attempts: int, guard_start: int, guard_end: int,
                           *, guarded: bool) -> dict:
        invalid = 0xFFFFFFFFFFFFFFFF
        return {
            'attempts': int(attempts),
            'start': None if guard_start == invalid else int(guard_start),
            'end': None if guard_end == invalid else int(guard_end),
            'complete': (not guarded or (
                guard_start != invalid and guard_start == guard_end)),
        }

    @staticmethod
    def _encode_operations(operations, *, reuse_data=False):
        """编码设备侧依赖读取操作，返回 (二进制记录, 结果尺寸)。"""
        if len(operations) > TcpChannel.MAX_REQUESTS:
            raise ValueError(
                f'事务操作数不能超过 {TcpChannel.MAX_REQUESTS}')
        encoded = []
        sizes = []
        for index, op in enumerate(operations):
            if not op:
                raise ValueError('空事务操作')
            if op[0] == 'direct':
                _kind, addr, size = op
                addr, size = int(addr), int(size)
                if not (0 < addr <= 0x7FFFFFFFFFFFFFFF):
                    raise ValueError('direct 地址必须是正的 int64')
                TcpChannel._validate_operation_size(size)
                encoded.append(struct.pack(
                    '<IIqqQ', TcpChannel.TXN_KIND_DIRECT, 0, int(addr), 0,
                    size))
                sizes.append(size)
            elif op[0] == 'deref':
                _kind, ref, pointer_offset, addend, size = op
                ref = int(ref)
                pointer_offset, addend, size = (
                    int(pointer_offset), int(addend), int(size))
                if not (0 <= ref < index):
                    raise ValueError('deref 必须引用前序事务结果')
                if not (0 <= pointer_offset <= 0x7FFFFFFFFFFFFFFF - 7):
                    raise ValueError('deref 指针偏移越界')
                if not (-0x8000000000000000 <= addend <= 0x7FFFFFFFFFFFFFFF):
                    raise ValueError('deref addend 越界')
                TcpChannel._validate_operation_size(size)
                encoded.append(struct.pack(
                    '<IIqqQ', TcpChannel.TXN_KIND_DEREF, ref, addend,
                    pointer_offset, size))
                sizes.append(size)
            elif op[0] == 'array_deref':
                (_kind, ref, array_pointer_offset, index_offset,
                 object_addend, size) = op
                ref = int(ref)
                array_pointer_offset = int(array_pointer_offset)
                index_offset = int(index_offset)
                object_addend = int(object_addend)
                size = int(size)
                if not (0 <= ref < index):
                    raise ValueError('array_deref 必须引用前序事务结果')
                packed_offsets = TcpChannel._pack_array_offsets(
                    array_pointer_offset, index_offset)
                if not (-0x8000000000000000
                        <= object_addend <= 0x7FFFFFFFFFFFFFFF):
                    raise ValueError('array_deref object_addend 越界')
                TcpChannel._validate_operation_size(size)
                encoded.append(struct.pack(
                    '<IIqqQ', TcpChannel.TXN_KIND_ARRAY_DEREF, ref,
                    object_addend, packed_offsets, size))
                sizes.append(size)
            elif op[0] == 'list_items':
                _kind, ref, pointer_offset, count_offset, bound = op
                ref, bound = int(ref), int(bound)
                if not 0 <= ref < index:
                    raise ValueError('list_items must reference a preceding result')
                TcpChannel._validate_operation_size(bound)
                if bound % 8:
                    raise ValueError('list_items bound must contain whole pointers')
                offsets = TcpChannel._pack_array_offsets(int(pointer_offset), int(count_offset))
                encoded.append(struct.pack('<IIqqQ', TcpChannel.TXN_KIND_LIST_ITEMS,
                                           ref, 0x20, offsets, bound))
                sizes.append(bound)
            elif op[0] == 'array_ptr':
                _kind, ref, array_pointer_offset, index_offset = op
                ref = int(ref)
                if not (0 <= ref < index):
                    raise ValueError('array_ptr 必须引用前序事务结果')
                packed_offsets = TcpChannel._pack_array_offsets(
                    int(array_pointer_offset), int(index_offset))
                encoded.append(struct.pack(
                    '<IIqqQ', TcpChannel.TXN_KIND_ARRAY_PTR, ref, 0,
                    packed_offsets, 8))
                sizes.append(8)
            else:
                raise ValueError(f'未知事务操作: {op[0]}')
        if reuse_data:
            # Resident data capture only. Explicit transactions (including
            # identity rereads) and array_ptr validation remain fresh reads.
            encoded = [struct.pack('<I', struct.unpack_from('<I', raw)[0]
                                   | TcpChannel.TXN_REUSE_DATA) + raw[4:]
                       if op[0] in ('direct', 'deref', 'list_items') else raw
                       for op, raw in zip(operations, encoded)]
        if sum(sizes) > TcpChannel.MAX_BATCH_BYTES:
            raise ValueError(
                f'事务总读取量不能超过 {TcpChannel.MAX_BATCH_BYTES}')
        return encoded, sizes

    @staticmethod
    def _validate_operation_size(size: int) -> None:
        if not (0 < size <= TcpChannel.MAX_REQUEST_SIZE):
            raise ValueError(
                f'单个事务读取尺寸必须为 1..{TcpChannel.MAX_REQUEST_SIZE}')

    @staticmethod
    def _pack_array_offsets(array_pointer_offset: int,
                            index_offset: int) -> int:
        """把 array/index 在前序结果中的偏移编码到 TxnReq.offset。"""
        if not (0 <= array_pointer_offset <= 0xFFFFFFFF - 7):
            raise ValueError('array 指针偏移越界')
        if not (0 <= index_offset <= 0xFFFFFFFF - 3):
            raise ValueError('array 索引偏移越界')
        packed = ((index_offset & 0xFFFFFFFF) << 32) \
            | (array_pointer_offset & 0xFFFFFFFF)
        # 协议字段是 i64；当高位置位时转为等价有符号值。
        return packed if packed <= 0x7FFFFFFFFFFFFFFF \
            else packed - 0x10000000000000000

    def upload_frame_plan(self, operations) -> None:
        """把稳定帧的依赖读取拓扑上传到设备并常驻。"""
        if not operations:
            raise ValueError('设备帧计划不能为空')
        encoded, sizes = self._encode_operations(operations, reuse_data=True)
        with self._lock:
            if not self.sock:
                self.open()
            if self.mode != 'srv' or self.srv_version != self.PROTOCOL_VERSION:
                raise RuntimeError('常驻帧计划要求 memsrv v5')
            try:
                payload = struct.pack(
                    '<QQQII', self.PLAN_UPLOAD_MAGIC, len(operations),
                    self._guard_addr, self._guard_size, self._guard_attempts)
                self.sock.sendall(payload + b''.join(encoded))
                (accepted,) = struct.unpack('<Q', self._read_exact(8))
                if accepted != len(operations):
                    raise IOError(
                        f'memsrv 帧计划数量错误: {accepted} != {len(operations)}')
                self._prefetch_sizes = list(sizes)
            except Exception:
                self.close()
                raise

        if self.read_diagnostics is not None:
            self.read_diagnostics.transaction('transport.plan_upload')

    def execute_frame_plan(self, operations):
        """执行设备端常驻计划，设备内部重试到起止逻辑帧一致。"""
        sizes = self._prefetch_sizes
        if len(sizes) != len(operations):
            raise RuntimeError('设备帧计划尺寸缓存与操作数量不一致')
        started = time.perf_counter()
        results = None
        pending = getattr(self, '_pending_optional_capture', None)
        self._pending_optional_capture = None
        with self._lock:
            if not self.sock:
                self.open()
            if self.mode != 'srv' or self.srv_version != self.PROTOCOL_VERSION:
                raise RuntimeError('常驻帧计划要求 memsrv v5')
            try:
                if pending is None:
                    payload = struct.pack('<Q', self.PLAN_EXEC_MAGIC)
                else:
                    encoded, optional_sizes, accept = pending
                    payload = struct.pack('<QQ', self.COORDINATED_EXEC_MAGIC,
                                          len(optional_sizes)) + encoded
                self.sock.sendall(payload)
                attempts, guard_start, guard_end = struct.unpack(
                    '<QQQ', self._read_exact(24))
                results = self._read_packed_response(
                    [(0, size) for size in sizes], variable_sizes={
                        i for i, op in enumerate(operations) if op[0] == 'list_items'})
                if pending is not None:
                    optional_meta = struct.unpack('<QQQ', self._read_exact(24))
                    optional_values = self._read_packed_response(
                        [(0, size) for size in optional_sizes])
                    accept(optional_values, self._make_guard_result(
                        *optional_meta, guarded=True))
            except Exception:
                self.close()
                raise
        direct_requests = [(0, size) for size in sizes]
        recorded_results = results
        if pending is not None:
            direct_requests += [(0, size) for size in optional_sizes]
            recorded_results = results + optional_values
        self._record_batch_stats(
            direct_requests, recorded_results,
            (time.perf_counter() - started) * 1000.0)
        guarded = bool(self._guard_addr and self._guard_size in (4, 8))
        guard = self._make_guard_result(
            attempts, guard_start, guard_end, guarded=guarded)
        if self.read_diagnostics is not None:
            self.read_diagnostics.transaction(
                ('transport.coordinated_exec' if pending is not None
                 else 'transport.plan_exec'), attempts, guard_start != guard_end)
        return results, guard

    __del__ = close


class MemCore:
    """ADB 内存读取核心"""

    def __init__(self, adb_path: Optional[str] = None, package: str = DEFAULT_PKG,
                 adb_serial: Optional[str] = None, *, defer_adb_discovery: bool = False):
        config = load_adb_config()
        self._adb_discovery_pending = defer_adb_discovery and not adb_path
        saved_path = config.get('adb_path')
        if self._adb_discovery_pending:
            self.adb_path = saved_path if isinstance(saved_path, str) and saved_path else None
        else:
            self.adb_path = adb_path or find_mumu_adb()
        self.adb_serial = adb_serial if adb_serial is not None \
            else str(config.get('adb_serial') or '')
        # 注意: 此处不强制要求 adb 存在 — 延迟到真正使用时 (_require_adb) 报错,
        # 避免找不到 adb 时整个程序无法启动
        self.package = package
        self.pid: Optional[int] = None
        self.process_instance = None  # Boot ID / start ticks, never inferred from PID alone.
        # maps
        self.regions: List[Tuple[int, int, str, str]] = []
        self._rw_starts: List[int] = []
        self._rw_ends: List[int] = []
        self._chan: Optional[TcpChannel] = None

    def resume_adb_discovery(self) -> None:
        """Complete the deferred startup lookup once an engine actually needs ADB."""
        if self._adb_discovery_pending:
            self.adb_path = find_mumu_adb()
            self._adb_discovery_pending = False

    def _require_adb(self) -> str:
        """返回可用的 adb 路径, 找不到时重新探测一次再报错"""
        if self._adb_discovery_pending:
            self.resume_adb_discovery()
        elif not self.adb_path or not os.path.isfile(self.adb_path):
            self.adb_path = find_mumu_adb()
        if not self.adb_path:
            raise RuntimeError("找不到 adb.exe (MuMu 安装目录 shell\\adb.exe)")
        return self.adb_path

    # ---------- adb ----------

    # Windows 下主程序打包为无控制台 (windowed) 后, 每次调 adb.exe 都会
    # 弹出控制台窗口; CREATE_NO_WINDOW 抑制之
    _NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0

    def _adb_result(self, *args, timeout=30, use_target=True):
        command = [self._require_adb()]
        if use_target and self.adb_serial:
            command += ['-s', self.adb_serial]
        command += list(args)
        return subprocess.run(command, capture_output=True, timeout=timeout,
                              creationflags=self._NO_WINDOW)

    def adb(self, *args, timeout=30) -> bytes:
        return self._adb_result(*args, timeout=timeout, use_target=True).stdout

    def adb_host(self, *args, timeout=30) -> bytes:
        """执行 devices/connect 等 ADB server 命令，不绑定具体设备。"""
        return self._adb_result(*args, timeout=timeout, use_target=False).stdout

    def shell(self, cmd: str, timeout=30) -> str:
        return self.adb("shell", cmd, timeout=timeout).decode('utf-8', errors='replace')

    def _device_rows(self, connect_known=False):
        return query_adb_devices(
            self._require_adb(), connect_known=connect_known,
            connect_serial=self.adb_serial)

    def _pid_for_known_package(self):
        packages = []
        for package in (self.package, *KNOWN_GAME_PACKAGES):
            if package and package not in packages:
                packages.append(package)
        for package in packages:
            pid_s = self.shell(f'pidof {package}', timeout=8).strip()
            if pid_s:
                return package, int(pid_s.split()[0])
        return '', 0

    def _select_device(self) -> None:
        # A configured online target needs no discovery of unrelated TCP ports.
        # This is a live query, not a cached connection state. Keep the original
        # discovery/reconnect path for offline, unauthorized or absent targets.
        if self.adb_serial:
            rows = query_adb_devices(self._require_adb())
            if any(row['serial'] == self.adb_serial and row['state'] == 'device'
                   for row in rows):
                return
        rows = self._device_rows(connect_known=True)
        states = {row['serial']: row['state'] for row in rows}
        if self.adb_serial:
            if states.get(self.adb_serial) != 'device':
                # TCP 设备可能尚未注册到当前 adb server，按用户填写地址连接一次。
                if ':' in self.adb_serial:
                    self.adb_host('connect', self.adb_serial, timeout=5)
                    rows = self._device_rows(connect_known=False)
                    states = {row['serial']: row['state'] for row in rows}
            if states.get(self.adb_serial) != 'device':
                visible = ', '.join(f"{s}({st})" for s, st in states.items()) or '无'
                raise RuntimeError(
                    f'ADB 目标 {self.adb_serial} 不在线；当前设备: {visible}')
            return

        online = [row['serial'] for row in rows if row['state'] == 'device']
        if not online:
            raise RuntimeError(
                'ADB 未发现在线模拟器；请在“选择 ADB”中选择与 MAA 相同的连接地址')
        if len(online) == 1:
            self.adb_serial = online[0]
            return

        # 多设备时先寻找真正运行明日方舟的目标，避免 adb shell 报 more than one device。
        original = self.adb_serial
        matches = []
        try:
            for serial in online:
                self.adb_serial = serial
                package, pid = self._pid_for_known_package()
                if pid:
                    matches.append((serial, package, pid))
            if len(matches) > 1:
                selected = self._resolve_adb_aliases(matches)
            else:
                selected = matches[0] if matches else None
        finally:
            self.adb_serial = original
        if selected is not None:
            self.adb_serial, self.package, _ = selected
            return
        visible = ', '.join(online)
        raise RuntimeError(
            f'ADB 同时存在多个在线设备: {visible}；请在“选择 ADB”中指定连接地址')

    def _resolve_adb_aliases(
        self, matches: list[tuple[str, str, int]],
    ) -> Optional[tuple[str, str, int]]:
        """仅在所有候选地址指向同一个游戏进程时选中一个地址。"""
        identity = None
        for serial, package, pid in matches:
            self.adb_serial = serial
            try:
                instance = self._read_process_instance(pid)
            except (OSError, RuntimeError, ValueError, IndexError, subprocess.TimeoutExpired):
                return None
            if instance is None:
                return None
            candidate = (package, pid, instance)
            if identity is not None and candidate != identity:
                return None
            identity = candidate

        # 沿用 MuMu 端口表的顺序，优先选择 16384 等主端口，再考虑旧版 7555。
        by_serial = {match[0]: match for match in matches}
        return next(
            (by_serial[serial] for serial in KNOWN_MUMU_SERIALS if serial in by_serial),
            matches[0],
        )

    def _ensure_root(self) -> None:
        result = self._adb_result('root', timeout=10)
        message = (result.stdout + result.stderr).decode('utf-8', errors='replace').strip()
        uid = ''
        # adb root 会重启 adbd；MuMu 忙时一秒内未必重新上线，短轮询避免误报无 root。
        for attempt in range(8):
            if attempt:
                time.sleep(0.5)
            if ':' in self.adb_serial:
                try:
                    self.adb_host('connect', self.adb_serial, timeout=4)
                except Exception:
                    pass
            try:
                uid = self.shell('id -u', timeout=5).strip()
            except Exception:
                uid = ''
            if uid == '0':
                return
            # adbd 没有发生重启时无需无意义等待。
            if attempt == 0 and 'restarting adbd as root' not in message.lower():
                break
        extra = f'（adb root: {message}）' if message else ''
        raise RuntimeError(
            'ADB 可以连接/截图，但当前 adbd 没有 root 权限，无法读取游戏进程内存。'
            '截图只需要普通 ADB 权限；请在 MuMu 设置中开启 Root 权限并重启模拟器。' + extra)

    def _read_process_instance(self, pid):
        birth_data = self.shell(
            f'cat /proc/sys/kernel/random/boot_id /proc/{pid}/stat', timeout=5)
        boot_id, process_stat = birth_data.strip().split('\n', 1)
        boot_id = boot_id.strip()
        fields = process_stat.rsplit(')', 1)[1].split()
        if (len(boot_id) == 36 and process_stat.split(' ', 1)[0] == str(pid)
                and len(fields) > 19 and int(fields[19]) > 0):
            return boot_id, int(fields[19])
        return None

    def process_apk_matches(self, digest: str) -> bool:
        """Check the base APK mapped by this process without transferring it."""
        pid, instance = self.pid, self.process_instance
        if not self.adb_serial or not pid or instance is None:
            return False
        paths = {name for _, _, _, name in self.regions
                 if name.startswith('/') and name.endswith('/base.apk')
                 and name.rsplit('/', 2)[-2].startswith(self.package + '-')}
        if len(paths) != 1:
            return False
        apk = quote(f'/proc/{pid}/root' + paths.pop())
        try:
            checksum = self.shell(f'sha256sum {apk}', timeout=10).split()
            return (bool(checksum) and checksum[0] == digest
                    and self._read_process_instance(pid) == instance)
        except (OSError, RuntimeError, ValueError, IndexError, subprocess.TimeoutExpired):
            return False

    def connect(self) -> int:
        """绑定指定模拟器、确认 root，并自动定位不同渠道服的游戏 PID。"""
        self.connection_timings = {}
        def measured(name, operation):
            started = time.perf_counter()
            try:
                return operation()
            finally:
                elapsed = time.perf_counter() - started
                self.connection_timings[name] = elapsed
                print(f'[连接计时] {name}: {elapsed:.3f}s')
        measured('select_device', self._select_device)
        measured('ensure_root', self._ensure_root)
        package, pid = measured('resolve_pid', self._pid_for_known_package)
        if not pid:
            tried = ', '.join(dict.fromkeys((self.package, *KNOWN_GAME_PACKAGES)))
            raise RuntimeError(
                f'ADB 设备 {self.adb_serial} 已连接且具备 root，但找不到游戏进程。'
                f'已尝试包名: {tried}')
        self.package = package
        self.pid = None
        self.process_instance = None
        self.pid = pid
        try:
            # A PID can be reused; history restoration requires process birth.
            # Failure disables restoration without blocking memory capture.
            self.process_instance = measured(
                'process_identity', lambda: self._read_process_instance(pid))
        except (OSError, RuntimeError, ValueError, IndexError):
            pass
        measured('reload_maps', self.reload_maps)
        if not self.regions:
            raise RuntimeError(
                f'已找到游戏进程 {self.package} (PID {pid})，但无法读取 /proc/{pid}/maps。'
                '请确认 MuMu Root 权限已经开启并在开启后重启过模拟器。')
        # maps 可读不等于 /proc/<pid>/mem 可读；只用 memsrv v5 做诊断。
        readable = False
        channel = measured('open_channel', self.channel)
        for start, end, perms, _name in self.regions[:32]:
            if 'r' not in perms or end - start < 0x1000:
                continue
            if channel.batch_read([(start, 1)], remember=False)[0] is not None:
                readable = True
                break
        if not readable:
            raise RuntimeError(
                f'ADB 和游戏进程均已找到，但 memsrv v5 无法读取 /proc/{pid}/mem。'
                'MAA 截图正常不代表具备进程内存权限；请开启 MuMu Root 权限并重启模拟器。')
        return self.pid

    # ---------- 内存读取 ----------

    def channel(self) -> TcpChannel:
        """返回该 MemCore 唯一的 memsrv v5 通道。"""
        if self._chan is None:
            self._chan = TcpChannel(self)
        if not self._chan.sock:
            self._chan.open()
        if self._chan.srv_version != TcpChannel.PROTOCOL_VERSION:
            raise RuntimeError('仅支持 memsrv v5')
        return self._chan

    def close(self) -> None:
        """关闭持有的 memsrv 通道；重复调用安全（幂等）。"""
        if self._chan is not None:
            self._chan.close()
            self._chan = None

    def read(self, addr: int, size: int, timeout=30) -> Optional[bytes]:
        """只通过 memsrv v5 读取；大块自动拆成服务端允许的 4MB 请求。"""
        if size <= 0:
            return b''
        requests = []
        offset = 0
        while offset < size:
            part = min(BS, size - offset)
            requests.append((addr + offset, part))
            offset += part
        values = self.channel().batch_read(requests, remember=False)
        if any(data is None for data in values):
            return None
        return b''.join(values)

    def read_ptr(self, addr: int) -> Optional[int]:
        d = self.read(addr, 8)
        return struct.unpack('<Q', d)[0] if d else None

    def read_int32(self, addr: int) -> Optional[int]:
        d = self.read(addr, 4)
        return struct.unpack('<i', d)[0] if d else None

    def read_float(self, addr: int) -> Optional[float]:
        d = self.read(addr, 4)
        return struct.unpack('<f', d)[0] if d else None

    # ---------- maps / 指针校验 ----------

    def reload_maps(self):
        maps = self.shell(f"cat /proc/{self.pid}/maps", timeout=30)
        self.regions = []
        for line in maps.split('\n'):
            m = re.match(r'^([0-9a-f]+)-([0-9a-f]+)\s+(\S+)\s+\S+\s+\S+\s+\S+\s*(.*)$', line)
            if not m:
                continue
            self.regions.append((int(m.group(1), 16), int(m.group(2), 16),
                                 m.group(3), m.group(4).strip()))
        rw = sorted([(s, e) for s, e, p, n in self.regions if 'rw' in p])
        self._rw_starts = [s for s, e in rw]
        self._rw_ends = [e for s, e in rw]
        # Publish a complete pair for vector consumers; scalar is_ptr is
        # unchanged. The pair contains lists, not a cached numeric index.
        self._rw_pointer_index = (self._rw_starts, self._rw_ends)

    def is_ptr(self, v: int) -> bool:
        """值是否落在某个 rw 内存区域内"""
        if not v or v < 0x10000:
            return False
        i = bisect.bisect_right(self._rw_starts, v) - 1
        return i >= 0 and v < self._rw_ends[i]

    def scan_targets(self, min_addr: int = 0x10000000000) -> List[Tuple[int, int]]:
        """可扫描的匿名 rw 区域 (GC 堆), 排除 scudo/dalvik/jit/stack"""
        out = []
        for s, e, p, n in self.regions:
            if 'rw' not in p or e - s < 0x10000:
                continue
            if s < min_addr:
                continue
            if n and '[anon' not in n:
                continue
            if any(k in n for k in ('scudo', 'dalvik', 'jit', 'stack')):
                continue
            out.append((s, e))
        return out

    def iter_chunks(self, targets=None, cap=32 * 1024 * 1024):
        if targets is None:
            targets = self.scan_targets()
        for s, e in targets:
            a = s
            while a < e:
                yield a, min(a + cap, e)
                a += cap

    # ---------- 字符串 ----------

    def read_ustring(self, addr: int) -> Optional[str]:
        """读取 Il2CppString (UTF-16LE)"""
        d = self.read(addr, 0x80)
        if not d:
            return None
        ln = struct.unpack_from('<i', d, Il2CppString.LENGTH)[0]
        if ln <= 0 or ln > 128:
            return None
        if len(d) < Il2CppString.CHARS + ln * 2:
            d = self.read(addr, Il2CppString.CHARS + ln * 2)
            if not d:
                return None
        try:
            return d[Il2CppString.CHARS:Il2CppString.CHARS + ln * 2].decode('utf-16-le')
        except Exception:
            return None

    def read_cstring(self, addr: int, maxlen: int = 64) -> Optional[str]:
        """读取 C 字符串 (ASCII)"""
        d = self.read(addr, maxlen)
        if not d:
            return None
        end = d.find(b'\x00')
        if end <= 0:
            return None
        try:
            s = d[:end].decode('ascii')
        except Exception:
            return None
        return s if all(32 <= ord(c) < 127 for c in s) else None

    def read_klass_name(self, obj_addr: int) -> Optional[str]:
        """读取 IL2CPP 对象的类名 (obj -> klass -> +0x10 name char*)"""
        klass = self.read_ptr(obj_addr)
        if not klass or not self.is_ptr(klass):
            return None
        name_p = self.read_ptr(klass + 0x10)
        if not name_p or not self.is_ptr(name_p):
            return None
        return self.read_cstring(name_p)
