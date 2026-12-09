"""LifecycleRuntime orchestration, independent of native window controls."""

from __future__ import annotations
from PySide6.QtCore import QThread

from ..models.notifications import OVERVIEW_TOAST_MODES
from .common import AUTO_REFRESH_MS
from .common import STAGE_READY_GAME_TIME_THRESHOLD
from .common import STAGE_READY_POLL_MS
from .common import STAGE_READY_STABLE_SAMPLES
from .common import _tlog
from PySide6.QtCore import QTimer
import json
import logging
import math
import socket
import threading
from time import monotonic, perf_counter, sleep
from .workers import GuestAddressWorker
from .pc_capture import ENEMY_LIVE_SCOPES, PC_CLOCK_PERIOD, PC_ENEMY_FAST_PERIOD


def _decode_hook(data: bytes) -> tuple[str, str]:
    raw = json.loads(data.decode("utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("寻址配置须为对象")
    process, address = raw.get("process_name"), raw.get("time_address")
    if not isinstance(process, str) or not isinstance(address, str) or not process.strip() or not address.strip():
        raise ValueError("寻址配置缺少有效的进程名或地址")
    return process.strip(), address.strip()


class LifecycleRuntime:

    def _start_hook_server(self) -> None:
        """启动本地 TCP 服务端，接收寻址工具推送的 hook 数据。"""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self._hook_port = srv.getsockname()[1]
        self._hook_socket = srv
        srv.settimeout(1.0)

        def _serve():
            while not self._stop_event.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                epoch = self._source_epoch
                try:
                    conn.settimeout(1.0)
                    data = b""
                    while (
                        b"\n" not in data
                        and len(data) < 65536
                        and (not self._stop_event.is_set())
                    ):
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    if not data:
                        continue
                    pn, addr = _decode_hook(data)
                except (OSError, UnicodeError, ValueError, TypeError):
                    if not self._closing:
                        logging.getLogger(__name__).exception(
                            "寻址配置接收失败",
                            extra={
                                "evt": "runtime.addressing.hook",
                                "code": "UI.REQUEST_REJECTED",
                            },
                        )
                else:
                    try:
                        with self._provider._lock:
                            if self._capture_source == "emulator" and epoch == self._source_epoch:
                                self._provider.apply_hook(pn, addr)
                    except Exception:
                        if not self._closing:
                            logging.getLogger(__name__).exception("寻址配置应用失败", extra={
                                "evt": "runtime.addressing.apply", "code": "UI.ACTION_FAILED"})
                finally:
                    conn.close()

        self._hook_thread = threading.Thread(
            target=_serve, name="ak-hook-tcp-server", daemon=True
        )
        self._hook_thread.start()

    def _start_workers(self) -> None:
        if self._memory_thread is not None and self._memory_thread.is_alive():
            return
        self._memory_thread = threading.Thread(
            target=self._memory_worker, name="ak-memory-worker", daemon=True
        )
        self._memory_thread.start()
        self._lifecycle_thread = threading.Thread(
            target=self._lifecycle_worker, name="ak-lifecycle-worker", daemon=True
        )
        self._lifecycle_thread.start()
        self._pc_enemy_thread = threading.Thread(
            target=self._pc_enemy_worker, name="ak-pc-enemy-worker", daemon=True
        )
        self._pc_enemy_thread.start()
        self._pc_enemy_fields_threads = tuple(threading.Thread(
            target=self._pc_enemy_fields_worker, args=(scope,), name=f"ak-pc-{scope}", daemon=True
        ) for scope in ENEMY_LIVE_SCOPES)
        for thread in self._pc_enemy_fields_threads:
            thread.start()

    @staticmethod
    def _scan_worker_attr(kind: str) -> str:
        return {
            "guest": "_guest_worker",
            "deploy": "_deploy_scan",
            "enemy": "_enemy_scan",
            "rng": "_rng_worker",
        }[kind]

    def _scan_worker(self, kind: str) -> QThread | None:
        return getattr(self, self._scan_worker_attr(kind), None)

    def _scan_worker_pending(self, kind: str) -> bool:
        """A worker remains owned until its ``finished`` signal is consumed."""
        return self._scan_worker(kind) is not None

    def _connect_scan_worker(self, kind: str, worker: QThread) -> None:
        """Consume worker output only after ``run()`` has completely returned."""
        worker._source_epoch = getattr(self, "_source_epoch", 0)
        worker.finished.connect(
            lambda k=kind, w=worker: self._on_scan_worker_finished(k, w)
        )

    def _request_scan_worker_stop(self, kind: str) -> bool:
        """Request stop without releasing the strong reference to the QThread."""
        worker = self._scan_worker(kind)
        if worker is None:
            return True
        stop = getattr(worker, "request_stop", None)
        if callable(stop):
            stop()
        else:
            worker.requestInterruption()
        return not worker.isRunning()

    @staticmethod
    def _discard_scan_result(kind: str, result) -> None:
        """Close a successfully-created object that can no longer be adopted by UI."""
        if not result:
            return
        resource = result[2] if kind == "guest" else result[0]
        if resource is None:
            return
        if kind == "rng":
            set_listener = getattr(resource, "set_status_listener", None)
            if callable(set_listener):
                set_listener(None)
            try:
                resource.stop(timeout=0)
            except TypeError:
                resource.stop()
            except Exception:
                pass
            reader = getattr(resource, "reader", None)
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
            return
        try:
            resource.close()
        except Exception:
            pass

    def _on_scan_worker_finished(self, kind: str, worker: QThread) -> None:
        """Release a QThread and route its result after native execution has ended."""
        attr = self._scan_worker_attr(kind)
        is_current = getattr(self, attr, None) is worker
        result = getattr(worker, "result", None)
        if is_current:
            setattr(self, attr, None)
        worker.wait(0)
        worker.deleteLater()
        _tlog(
            f"[生命周期] worker {kind}/{id(worker)} finished; current={is_current}, result={result is not None}"
        )
        if not is_current:
            self._discard_scan_result(kind, result)
            return
        if kind == "guest":
            self._guest_addressing_active = False
        if getattr(worker, "_source_epoch", 0) != getattr(self, "_source_epoch", 0):
            self._discard_scan_result(kind, result)
            if getattr(self, "_auto_refresh_stopping_step", None) == kind:
                self._complete_auto_refresh_abort()
            elif getattr(self, "_auto_refresh_step", None) == kind:
                self._abort_auto_refresh("旧会话扫描结果已丢弃")
            return
        if self._closing:
            self._discard_scan_result(kind, result)
            self._schedule_close_retry()
            return
        if self._auto_refresh_stopping_step == kind:
            self._discard_scan_result(kind, result)
            self._complete_auto_refresh_abort()
            return
        if result is None:
            if self._auto_refresh_step == kind:
                self._abort_auto_refresh(f"{kind} 扫描已停止")
            return
        if kind == "guest":
            self._on_guest_addressed(
                getattr(worker, "addressing_gen", self._guest_addressing_gen),
                result[0],
                result[1],
                result[2],
                once=getattr(worker, "addressing_once", False),
            )
        elif kind == "deploy":
            self._on_deploy_scan_done(
                result[0], result[1], getattr(worker, "initial_state", {})
            )
        elif kind == "enemy":
            self._on_enemy_scan_done(result[0], result[1])
        elif kind == "rng":
            self._on_rng_scan_done(result[0], result[1])

    def _schedule_close_retry(self) -> None:
        if not self._closing or self._close_retry_pending:
            return
        self._close_retry_pending = True

        def _retry() -> None:
            self._close_retry_pending = False
            if self._closing:
                self.close()

        QTimer.singleShot(250, self, _retry)

    def _lifecycle_worker(self) -> None:
        """Independent low-rate IO; events retain the existing Qt owner gate."""
        failed = False
        next_pc_tick = 0.
        while not self._stop_event.is_set():
            if self._capture_source == 'pc':
                if not self._pc_general_enabled:
                    self._stop_event.wait(.1)
                    continue
                started = perf_counter()
                if next_pc_tick <= started - PC_CLOCK_PERIOD:
                    next_pc_tick = started
                next_pc_tick += PC_CLOCK_PERIOD
                try:
                    self._poll_pc_clock()
                    failed = False
                except Exception:
                    if not failed:
                        logging.getLogger(__name__).exception('PC 时钟读取失败', extra={
                            'evt': 'runtime.pc.clock', 'code': 'CAPTURE.READ_FAILED'})
                    failed = True
                # On Windows Event.wait can round 8 ms up to a 15.6 ms tick.
                # Python's sleep uses a high-resolution waitable timer here.
                sleep(max(0, next_pc_tick - perf_counter()))
                continue
            if not self._general_enabled:
                self._stop_event.wait(0.25)
                continue
            clock = self._guest_clock
            if clock is not None:
                try:
                    for event in clock.poll_lifecycle():
                        self.battleLifecycle.emit(
                            clock, event, clock.lifecycle_token(require_ack=False)
                        )
                    failed = False
                except Exception:
                    if not failed:
                        logging.getLogger(__name__).exception("对局状态读取失败", extra={
                            "evt": "runtime.lifecycle.poll", "code": "CAPTURE.READ_FAILED"})
                    failed = True
            self._stop_event.wait(0.01)

    def _pc_enemy_worker(self) -> None:
        failed = False
        while not self._stop_event.is_set():
            if self._capture_source != 'pc' or not self._pc_general_enabled:
                self._stop_event.wait(.1)
                continue
            started = perf_counter()
            try:
                self._poll_pc_enemy_fast()
                failed = False
            except Exception:
                if not failed:
                    logging.getLogger(__name__).exception('PC 敌方基础数据读取失败', extra={
                        'evt': 'runtime.pc.enemy', 'code': 'CAPTURE.READ_FAILED'})
                failed = True
            sleep(max(0, PC_ENEMY_FAST_PERIOD - (perf_counter() - started)))

    def _pc_enemy_fields_worker(self, scope) -> None:
        failed = False
        while not self._stop_event.is_set():
            if self._capture_source != 'pc' or not self._pc_general_enabled:
                self._stop_event.wait(.1)
                continue
            started = perf_counter()
            try:
                self._poll_pc_enemy_fields(scope)
                failed = False
            except Exception:
                if not failed:
                    logging.getLogger(__name__).exception('PC 敌方字段读取失败', extra={
                        'evt': 'runtime.pc.enemy.fields', 'code': 'CAPTURE.READ_FAILED'})
                failed = True
            sleep(max(0, PC_CLOCK_PERIOD - (perf_counter() - started)))

    def _memory_worker(self) -> None:
        try:
            self._run_memory_worker()
        finally:
            self._pc_capture.release()

    def _run_memory_worker(self) -> None:
        failed = False
        next_verification = 0.
        while not self._stop_event.is_set():
            if self._capture_source == "pc":
                started = perf_counter()
                try:
                    self._poll_pc()
                    failed = False
                except Exception:
                    if not failed:
                        logging.getLogger(__name__).exception("PC 采集刷新失败", extra={
                            "evt": "runtime.pc.refresh", "code": "CAPTURE.READ_FAILED"})
                    failed = True
                if self._pc_general_enabled:
                    sleep(max(0, PC_CLOCK_PERIOD - (perf_counter() - started)))
                else:
                    self._stop_event.wait(.05)
                continue
            self._pc_capture.suspend_worker()
            if not self._general_enabled:
                self._stop_event.wait(0.25)
                continue
            try:
                api = self._websocket_api
                source_session = api.session_id if api is not None else None
                self._provider.set_capture_policy(self._field_policy.snapshot())
                verifying = getattr(self, "_guest_verifying_gen", None)
                reader = self._guest_clock
                sampled = self._provider.refresh_sample()
                if api is not None and self._general_enabled:
                    published = api.publish_timer(
                        self._provider.get_game_data(), source_session_id=source_session
                    )
                    if (verifying is not None and published and sampled['ok'] and reader is self._guest_clock
                            and verifying == self._guest_addressing_gen and monotonic() >= next_verification):
                        next_verification = monotonic() + .25
                        self.guestSamplePublished.emit(verifying, reader, source_session)
                clock = self._guest_clock
                if (
                    self._auto_addressing_enabled
                    and clock is not None
                    and (not clock.is_stage_locked())
                ):
                    self.guestRelocateRequested.emit()
                failed = False
            except Exception:
                if not failed:
                    logging.getLogger(__name__).exception("通用采集刷新失败", extra={
                        "evt": "runtime.memory.refresh", "code": "CAPTURE.READ_FAILED"})
                failed = True
            self._stop_event.wait(AUTO_REFRESH_MS / 1000)

    def _on_game_time_reset(self) -> None:
        """归0事件回调（广播线程）：通过 Signal 回主线程触发自动刷新链。

        由 TimerDataProvider 在 refresh_sample 所在线程（非 Qt 主线程）广播
        调用；emit Signal 由 Qt 排队到主线程槽 _on_game_time_reset_main，
        避免跨线程操作 UI。
        """
        self.gameTimeReset.emit()

    def _on_battle_lifecycle(self, clock, event: str, token=None) -> None:
        """Qt owner consumes events from the currently bound clock only."""
        if not self._general_enabled:
            return
        if self._closing or clock is not self._guest_clock:
            return
        if event == "exit":
            self._cache_current_deploy(final_reason="battle_exited")
            self._cache_rng_from_service()
            self._on_game_time_reset_main(lifecycle=True, ended=True)
            for kind in ("deploy", "enemy", "rng"):
                self._request_scan_worker_stop(kind)
            self._stop_enemy_poll()
            self._stop_deploy_poll()
            self._on_rng_stop()
            self._toast.show("本关已结束，已停止实时采集，等待新关卡", semantic="info", modes=OVERVIEW_TOAST_MODES)
            self._set_auto_refresh_status("waiting_stage", "本关已结束，等待新关卡")
        elif event == "ready":
            if token is None or token != clock.lifecycle_token(require_ack=False):
                return
            identity = (clock, token[1:])
            if getattr(self, "_lifecycle_owner_identity", None) != identity:
                self._on_game_time_reset_main(lifecycle=True)
                self._lifecycle_owner_identity = identity
            clock.acknowledge_lifecycle(token)

    def _wait_lifecycle_ready(self, gen: int) -> None:
        if not self._stage_reset_wait_current(gen):
            return
        clock = self._guest_clock
        if clock is None or getattr(clock, "lifecycle", None) is None:
            return
        busy = (
            self._auto_refresh_step is not None
            or self._auto_refresh_stopping_step is not None
            or any((self._scan_worker_pending(k) for k in ("deploy", "enemy", "rng")))
            or getattr(self, "_rng_service_stopping", False)
            or any(
                (
                    worker is not None
                    and worker.isRunning()
                    and worker.isInterruptionRequested()
                    for worker in (
                        getattr(self, "_enemy_poll", None),
                        getattr(self, "_deploy_poll", None),
                    )
                )
            )
        )
        if clock.lifecycle_ready() and (not busy):
            self._run_auto_refresh()
            return
        self._set_auto_refresh_status(
            "waiting_stage", "等待新关卡读取链就绪（支持暂停状态）"
        )
        QTimer.singleShot(250, lambda: self._wait_lifecycle_ready(gen))

    def _on_game_time_reset_main(self, *, lifecycle=False, ended=False) -> None:
        """统一作废旧来源；生命周期可用时以实例就绪替代时钟走动。

        归零时旧 BattleController 正在销毁、新对象通常尚未建立。立即扫描会
        命中旧对象并退化为数 GB 全堆扫描；若上一局刷新仍在进行，还会形成
        超时/重入。新的归零先取消旧链，再用独立代际只保留最新一次等待。
        """
        if getattr(self, "_closing", False) or not getattr(
            self, "_general_enabled", True
        ):
            return
        clock = getattr(self, "_guest_clock", None)
        if not lifecycle and getattr(clock, "lifecycle", None) is not None:
            return
        if lifecycle and (not ended):
            self._provider.begin_battle_session()
        self._auto_refresh_wait_gen += 1
        self._stage_reset_wait_gen += 1
        self._source_epoch = getattr(self, "_source_epoch", 0) + 1
        metrics = getattr(self, '_operations_history', None)
        if metrics is not None:
            metrics.end('general')
        self._webui_runtime_snapshot = {}
        history = getattr(self, "_departure_history", None)
        if history is not None and (not ended):
            history.invalidate(self._source_epoch)
        api = getattr(self, "_websocket_api", None)
        if api is not None:
            api.begin_session()
            api.invalidate_domains(
                (
                    "battle",
                    "stage",
                    "enemies",
                    "characters",
                    "enemy_pathing",
                    "enemy_detail",
                    "character_detail",
                    "deploy",
                    "rng",
                    "quality",
                    "stage_global",
                    "stage_map",
                    "stage_units",
                ),
                "session_changed",
            )
        for domain in ("enemy", "character", "deploy", "rng"):
            self._set_status(domain, "关卡已更新：旧来源不可用，请重新扫描")
        reset_gen = self._stage_reset_wait_gen
        _tlog(
            f"[自动刷新] reset generation={reset_gen}; "
            + ("等待新关卡实例就绪" if lifecycle else "等待新关卡 time/frame 稳定走动")
        )
        if (
            self._auto_refresh_step is not None
            or self._auto_refresh_stopping_step is not None
        ):
            self._abort_auto_refresh("检测到更新的关卡，取消上一轮刷新")
        if ended or not self._auto_refresh_enabled:
            return
        if lifecycle:
            self._wait_lifecycle_ready(reset_gen)
            return
        self._wait_new_stage_running_then_refresh(reset_gen)

    def _stage_reset_wait_current(self, gen: int) -> bool:
        return (
            self._auto_refresh_enabled
            and (not getattr(self, "_closing", False))
            and (gen == self._stage_reset_wait_gen)
        )

    def _wait_new_stage_running_then_refresh(
        self,
        gen: int,
        stable_samples: int = 0,
        last_game_time: float | None = None,
        last_frame: int | None = None,
    ) -> None:
        """等待最新一次归零后的游戏时间连续两次为正，再开始刷新。

        若上一局 worker 仍在 stopping，保持等待而不丢失这次新关卡事件；
        worker 真正退出、重入锁解除后再启动最新一局的扫描。
        """
        if not self._stage_reset_wait_current(gen):
            return
        if self._auto_refresh_step is None and self._auto_refresh_stopping_step is None:
            self._set_auto_refresh_status(
                "waiting_clock",
                "检测到关卡变化，等待新局时钟连续前进（暂停时继续等待）",
            )
        game = self._provider.get_clock_sample()
        value = game.get("game_time")
        try:
            game_time = float(value)
        except (TypeError, ValueError):
            game_time = 0.0
        try:
            frame = int(game.get("frame_count"))
        except (TypeError, ValueError):
            frame = None
        ready = (
            math.isfinite(game_time)
            and game_time > STAGE_READY_GAME_TIME_THRESHOLD
            and (frame is not None)
        )
        moved_forward = (
            last_game_time is not None
            and last_frame is not None
            and (frame is not None)
            and (game_time > last_game_time + 1e-06)
            and (frame > last_frame)
        )
        if not ready:
            stable_samples = 0
        elif stable_samples == 0:
            stable_samples = 1
        elif moved_forward:
            stable_samples += 1
        else:
            stable_samples = 1
        busy = (
            self._auto_refresh_step is not None
            or self._auto_refresh_stopping_step is not None
        )
        if stable_samples >= STAGE_READY_STABLE_SAMPLES and (not busy):
            _tlog(
                f"[自动刷新] stage clock ready generation={gen}; time={game_time:.6f}, frame={frame}"
            )
            self._run_auto_refresh()
            return
        QTimer.singleShot(
            STAGE_READY_POLL_MS,
            lambda g=gen, n=stable_samples, t=game_time, f=frame: self._wait_new_stage_running_then_refresh(
                g, n, t, f
            ),
        )

    def _maybe_relocate_guest_clock(self) -> None:
        """主线程槽：guest 时钟地址失效时启动一次重新定位。"""
        if not self._auto_addressing_enabled:
            return
        if self._guest_clock is None:
            return
        if self._guest_clock.is_stage_locked():
            return
        if self._guest_addressing_active or self._scan_worker_pending("guest"):
            return
        self._guest_addressing_gen += 1
        gen = self._guest_addressing_gen
        self._guest_addressing_active = True
        worker = GuestAddressWorker(self._adb_serial_or_default())
        worker.addressing_gen = gen
        self._connect_scan_worker("guest", worker)
        self._guest_worker = worker
        worker.start()
