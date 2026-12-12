"""Sampling and location workers extracted intact from the desktop controller."""

from __future__ import annotations
from core.emulator.enemy_health import EnemyReader

from .common import DEPLOY_POLL_SEC
from .common import RngService
from .common import TEST_BUILD
from .common import _tlog
from PySide6.QtCore import QThread
from PySide6.QtCore import Signal
from core.emulator.deploy_tracker.ak_deploy_reader import DeployTrackerReader
from core.emulator.enemy_health.guest_addressing import GuestBattleClock
from core.emulator.enemy_health.memcore import MemCore
from core.emulator.enemy_health.scan_timing import timed_scan
from core.emulator.stage_global_state import StageGlobalReader
import threading
import time


class EnemyScanWorker(QThread):
    """后台线程：定位当前关卡、出怪计划和实时敌人列表。"""

    log = Signal(str)
    progress = Signal(int, str)
    done = Signal(bool, str)

    def __init__(
        self, reader: EnemyReader, force: bool = True, policy_provider=None
    ) -> None:
        super().__init__()
        self.reader = reader
        self.force = force
        self.policy_provider = policy_provider
        self.result: tuple[bool, str] | None = None

    def request_stop(self) -> None:
        """Cooperatively stop and wake a scan blocked in the memsrv channel."""
        self.requestInterruption()
        try:
            self.reader.request_poll_stop()
        except Exception:
            try:
                self.reader.close()
            except Exception:
                pass

    def _finish(self, ok: bool, message: str) -> None:
        self.result = (ok, message)
        self.done.emit(ok, message)

    @timed_scan("敌我扫描总计")
    def run(self) -> None:
        try:
            # One scan event feeds both frontend status and the structured journal.
            self.reader.log = lambda m: (self.log.emit(str(m)), _tlog(m))
            self.reader.progress = lambda pct, desc: self.progress.emit(
                int(pct), str(desc)
            )
            if TEST_BUILD:  # 换机扫描失败排查: 先输出 adb 链路诊断
                mc = self.reader.mc
                _tlog("诊断 adb_path =", mc.adb_path)
                _tlog("诊断 adb_serial =", mc.adb_serial or "(自动选择)")
                try:
                    _tlog(
                        "诊断 adb devices:",
                        mc.adb_host("devices", "-l", timeout=10)
                        .decode(errors="replace")
                        .strip()
                        .replace("\r", "")
                        .replace("\n", " | "),
                    )
                except Exception as ex:
                    _tlog("诊断 adb 检查失败:", f"{type(ex).__name__}: {ex}")
            from core.emulator.enemy_health.scan_timing import scan_phase

            with scan_phase(self.log.emit, "敌我连接"):
                pid = self.reader.connect()
            self.log.emit(
                f"ADB {self.reader.mc.adb_serial} / {self.reader.mc.package} / 游戏 PID = {pid}"
            )
            if self.isInterruptionRequested():
                return
            if self.policy_provider is not None:
                self.reader.set_capture_policy(self.policy_provider())
            with scan_phase(self.log.emit, "敌我核心定位与预填充"):
                ok = self.reader.bootstrap(force=self.force)
            if self.isInterruptionRequested():
                return
            if ok:
                # Discovery shares this scan's channel ownership, before polling
                # starts. Optional discovery failure must not fail the core scan.
                source = StageGlobalReader(self.reader, lifecycle_verified=True)
                self.reader._stage_global_source = source
                try:
                    with scan_phase(self.log.emit, "关卡全局状态准备"):
                        source.prepare(
                            self.reader,
                            policy=(
                                self.policy_provider()
                                if self.policy_provider is not None
                                else None
                            ),
                        )
                except Exception as exc:
                    self.log.emit(f"关卡全局状态定位不可用: {type(exc).__name__}")
                if self.isInterruptionRequested():
                    return
                self._finish(
                    True,
                    f"定位完成，预定敌人 {self.reader.planned_count} 个，"
                    f"当前注册实例 {len(self.reader.enemy_addrs)} 个（场上数随后实时判定）",
                )
            else:
                self._finish(False, "定位失败：请确认明日方舟已进入战斗关卡")
        except Exception as e:
            if not self.isInterruptionRequested():
                self._finish(False, f"出错: {e}")
        finally:
            # The reader outlives this QThread; disconnect callbacks to its signals.
            self.reader.log = _tlog
            self.reader.progress = None


class DeployScanWorker(QThread):
    """后台线程: 先定位关卡信息，再定位 BattleLogger；不阻塞 UI。"""

    log = Signal(str)
    stage = Signal(dict)  # 阶段 1 完成即发出，不等待操作链
    done = Signal(object, str)  # (DeployTrackerReader|None, 错误消息)

    def __init__(self, adb_path: str, adb_serial: str = "", *, policy=None) -> None:
        super().__init__()
        self.adb_path = adb_path
        self.adb_serial = adb_serial
        self.capture_policy = policy
        self.result: tuple[object, str] | None = None
        self._io_lock = threading.Lock()
        self._mc: MemCore | None = None
        self._reader: DeployTrackerReader | None = None
        self._transferred = False
        self.initial_state: dict = {}

    def request_stop(self) -> None:
        """Stop the scan and close both channels to wake blocking socket reads."""
        self.requestInterruption()
        with self._io_lock:
            reader, mc = self._reader, self._mc
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass
        if mc is not None:
            try:
                mc.close()
            except Exception:
                pass

    def _finish(self, reader, message: str) -> None:
        self._transferred = reader is not None
        self.result = (reader, message)
        self.done.emit(reader, message)

    @timed_scan("部署扫描总计")
    def run(self) -> None:
        try:
            mc = MemCore(adb_path=self.adb_path, adb_serial=self.adb_serial)
            with self._io_lock:
                self._mc = mc
            if self.isInterruptionRequested():
                mc.close()
                return
            pid = mc.connect()
            self.log.emit(f"游戏 PID = {pid}")
            reader = DeployTrackerReader(mc)
            with self._io_lock:
                self._reader = reader
            if self.capture_policy is not None:
                reader.set_capture_policy(self.capture_policy)
            reader.set_status_callback(
                lambda m: (self.log.emit(str(m)), _tlog("[部署]", m))
            )
            reader.set_stage_callback(lambda info: self.stage.emit(dict(info)))
            if self.isInterruptionRequested():
                reader.close()
                mc.close()
                return
            if reader.locate():
                # Initial memory snapshot belongs on the scan worker, not the UI thread.
                self.initial_state = {
                    **reader.get_state(),
                    "policy_generation": getattr(
                        self.capture_policy, "generation", None
                    ),
                    "collection_state": "current",
                    "sampled_at": time.time(),
                }
                if self.isInterruptionRequested():
                    reader.close()
                    mc.close()
                    return
                self._finish(reader, "")
            else:
                suffix = (
                    "；关卡信息已获取，但操作记录定位失败"
                    if reader.get_stage_info()
                    else ""
                )
                reader.close()
                mc.close()
                self._finish(None, f"定位失败: 请确认已进入作战关卡{suffix}")
        except Exception as e:
            if not self.isInterruptionRequested():
                self._finish(None, f"出错: {e}")
        finally:
            if self._reader is not None:
                self._reader.set_status_callback(_tlog)
                self._reader.set_stage_callback(None)
            if not self._transferred:
                with self._io_lock:
                    reader, mc = self._reader, self._mc
                if reader is not None:
                    try:
                        reader.close()
                    except Exception:
                        pass
                if mc is not None:
                    try:
                        mc.close()
                    except Exception:
                        pass


class DeployPollWorker(QThread):
    """后台线程: 准实时轮询操作日志 (BattleLogger.m_logs)"""

    snapshot = Signal(list, dict, bool)  # events, battle_state, chain_ok

    def __init__(
        self,
        reader: DeployTrackerReader,
        interval: float = DEPLOY_POLL_SEC,
        policy_provider=None,
        latest_frame_provider=None,
    ) -> None:
        super().__init__()
        self.reader = reader
        self.interval = interval
        self._policy_provider = policy_provider
        self._latest_frame_provider = latest_frame_provider
        self._static_generation = None
        self._static_state = {}

    def run(self) -> None:
        while not self.isInterruptionRequested():
            policy = None
            try:
                policy = (
                    self._policy_provider()
                    if self._policy_provider is not None
                    else None
                )
                if policy is not None:
                    self.reader.set_capture_policy(policy)
                ok = self.reader.is_chain_valid()
                if (
                    ok
                    and policy is not None
                    and policy.generation != self._static_generation
                ):
                    # 编队/代理日志是静态域，但重开采集仍须读新代际，不能沿用 UI
                    # 的旧副本。每代际最多一次完整读取，普通轮询只读实时日志。
                    self._static_state = {
                        "stage": self.reader.get_stage_info(),
                        "squad": self.reader.get_squad(),
                        "journal": self.reader.get_journal_events(),
                    }
                    self._static_generation = policy.generation
                events = self.reader.get_events() if ok else []
                battle = self.reader.get_battle_state() if ok else {}
                if policy is not None:
                    battle = {
                        **battle,
                        "policy_generation": policy.generation,
                        "sampled_at": time.time(),
                        "source": "deploy_log",
                        "latestKnownFrame": (
                            self._latest_frame_provider()
                            if self._latest_frame_provider is not None
                            else None
                        ),
                        "collection_state": "current" if ok else "unavailable",
                        "journal_mode": bool(self.reader._journal_logs_list_addr),
                        "static_payload": dict(self._static_state),
                    }
                self.snapshot.emit(events, battle, ok)
            except Exception as exc:
                if self.isInterruptionRequested():
                    break
                self.snapshot.emit(
                    [],
                    {
                        "collection_state": "unavailable",
                        "reason": str(exc),
                        "policy_generation": policy.generation if policy else None,
                    },
                    True,
                )
                # 偶发读失败不判死，结果明确失效，不把 [] 当作成功读到零条记录。
            self.msleep(int(self.interval * 1000))


class RngScanWorker(QThread):
    """后台线程: attach + 扫描定位 RNG 引擎 (慢, 不能阻塞 UI)"""

    log = Signal(str)
    done = Signal(object, str)  # (RngService|None, 错误消息)

    def __init__(self, adb_path: str, adb_serial: str = "") -> None:
        super().__init__()
        self.adb_path = adb_path
        self.adb_serial = adb_serial
        self.result: tuple[object, str] | None = None
        self._io_lock = threading.Lock()
        self._service = None
        self._transferred = False

    def request_stop(self) -> None:
        """Stop locating and close the RNG memsrv channel when available."""
        self.requestInterruption()
        with self._io_lock:
            service = self._service
        if service is None:
            return
        try:
            service.stop(timeout=0)
        except TypeError:
            service.stop()
        except Exception:
            pass
        reader = getattr(service, "reader", None)
        channel = getattr(reader, "chan", None)
        if channel is not None:
            try:
                channel.close()
            except Exception:
                pass
        mc = getattr(reader, "mc", None)
        if mc is not None:
            try:
                mc.close()
            except Exception:
                pass

    def _finish(self, service, message: str) -> None:
        self._transferred = service is not None
        self.result = (service, message)
        self.done.emit(service, message)

    @timed_scan("随机数扫描总计")
    def run(self) -> None:
        try:
            svc = RngService(
                backend="adb",
                adb_path=self.adb_path,
                adb_serial=self.adb_serial,
                on_status=lambda m: (self.log.emit(str(m)), _tlog("[RNG]", m)),
            )
            with self._io_lock:
                self._service = svc
            if self.isInterruptionRequested():
                self.request_stop()
                return
            if not svc.attach():
                if self.isInterruptionRequested():
                    return
                self._finish(None, "adb 连接失败 (游戏未运行?)")
                return
            if not svc.locate():
                if self.isInterruptionRequested():
                    self.request_stop()
                    return
                self.request_stop()
                self._finish(None, "定位失败: 请确认已进入战斗关卡")
                return
            if self.isInterruptionRequested():
                self.request_stop()
                return
            self._finish(svc, "")
        except Exception as e:
            if not self.isInterruptionRequested():
                self._finish(None, f"出错: {e}")
        finally:
            if not self._transferred:
                self.request_stop()


class GuestAddressWorker(QThread):
    """后台线程：定位 guest 侧 BattleController 时钟（static_fields）。

    ``done`` 信号带 ``(ok, err, clock)``；clock 为定位成功时的
    GuestBattleClock（失败时 None）。emit 回主线程由调用方连接槽处理。
    """

    done = Signal(bool, str, object)  # (ok, err_or_empty, GuestBattleClock|None)

    def __init__(self, adb_serial: str) -> None:
        super().__init__()
        self.adb_serial = adb_serial
        self.clock: GuestBattleClock | None = None
        self.result: tuple[bool, str, object] | None = None
        self._io_lock = threading.Lock()
        self._transferred = False

    def request_stop(self) -> None:
        """Invalidate the result and close memsrv to wake an in-flight locate."""
        self.requestInterruption()
        with self._io_lock:
            clock = self.clock
        if clock is not None:
            try:
                clock.close()
            except Exception:
                pass

    def _finish(self, ok: bool, err: str, clock: GuestBattleClock | None) -> None:
        self._transferred = bool(ok and clock is not None)
        self.result = (ok, err, clock)
        self.done.emit(ok, err, clock)

    @timed_scan("时钟寻址总计")
    def run(self) -> None:
        clock = None
        try:
            clock = GuestBattleClock(adb_serial=self.adb_serial)
            with self._io_lock:
                self.clock = clock
            if self.isInterruptionRequested():
                return
            ok = clock.locate()
            err = clock.last_error or ""
            #            _ga_log(f"locate() 结果: ok={ok} last_error={err!r}")
            #            if ok:
            #                _ga_log(f"static_fields={hex(clock.static_fields)} "
            #                        f"frame_addr={hex(clock.frame_addr)} "
            #                        f"time_addr={hex(clock.time_addr)}")
            if self.isInterruptionRequested():
                return
            self.clock = clock if ok else None
            self._finish(ok, err, self.clock if ok else None)
        except Exception as exc:
            #            _ga_log(f"定位异常: {exc}")
            self.clock = None
            if not self.isInterruptionRequested():
                self._finish(False, str(exc), None)
        finally:
            if not self._transferred and clock is not None:
                try:
                    clock.close()
                except Exception:
                    pass
