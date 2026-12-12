"""AddressingRuntime orchestration, independent of native window controls."""

from __future__ import annotations
import logging
import math

from core.emulator.enemy_health.guest_addressing import GuestBattleClock
from ..errors import code_for_reason
from ..models.notifications import OVERVIEW_TOAST_MODES

from .common import AUTO_REFRESH_STEP_TIMEOUT_MS
from .common import GUEST_READY_TIMEOUT_MS
from .common import STAGE_READY_GAME_TIME_THRESHOLD
from .common import STAGE_READY_POLL_MS
from .common import STAGE_READY_STABLE_SAMPLES
from .common import _tlog
from PySide6.QtCore import QTimer
from .workers import GuestAddressWorker

_LOG = logging.getLogger(__name__)
_CLOCK_FIELDS = ('battle.connected', 'battle.gameTime', 'battle.fixedFrame')
_PENDING_SCENES = {'no_active_battle', 'scene_pending', 'scene_transition', 'battle_not_ready',
                   'confirming_battle', 'awaiting_owner_ack', 'awaiting_observation',
                   'awaiting_clock_sample', 'awaiting_clock_publication'}


def _release_guest_clock(clock: GuestBattleClock) -> None:
    try:
        clock.close()
    except Exception:
        _LOG.warning("旧时钟连接释放失败", exc_info=True, extra={'evt': 'runtime.addressing.release'})


class AddressingRuntime:

    def _set_auto_refresh_status(self, state: str, message: str, step=None) -> None:
        """Qt 所有者维护流程快照，不把逐帧轮询变成重复日志或气泡。"""
        status = {
            "state": state,
            "message": message,
            "step": step,
            "retries": self._auto_refresh_retries,
        }
        if status != self._auto_refresh_status:
            self._auto_refresh_status = status
            _tlog("[自动刷新]", message)

    def _on_auto_refresh_toggled(self, checked: bool) -> None:
        """开关"启用自动检测关卡变化并自动刷新插件状态"；配置持久化。

        开启时默认执行一次完整刷新链（deploy→enemy→rng），建立基线；
        此后靠 guest 时钟归 0（新关卡开始）检测触发增量刷新。
        """
        self._auto_refresh_enabled = bool(checked)
        self._auto_refresh_wait_gen += 1
        self._stage_reset_wait_gen += 1
        wait_gen = self._auto_refresh_wait_gen
        self._custom_options.set(
            "auto_detect_stage_change", "enabled", self._auto_refresh_enabled
        )
        self._set_auto_refresh_status(
            "waiting_source" if checked else "disabled",
            "等待游戏时间源就绪" if checked else "自动检测已关闭",
        )
        self._toast.show(
            (
                "自动检测关卡变化已开启，等待游戏时钟"
                if checked
                else "自动检测关卡变化已关闭"
            ),
            semantic="info", modes=OVERVIEW_TOAST_MODES,
        )
        if checked:
            QTimer.singleShot(
                0, lambda g=wait_gen: self._wait_guest_ready_then_refresh(g)
            )

    def _on_toast_enabled_toggled(self, checked: bool) -> None:
        """气泡总开关：持久化 + 即时生效 + 联动时长输入可用性。"""
        self._custom_options.set("toast", "enabled", bool(checked))

    def _on_toast_duration_changed(self, lvl: str, value: int) -> None:
        """某信息种类展示时长修改：即时生效 + 持久化。

        注意：custom_options.set() 按 (section, key, value) 整体写键值，
        直接传 value 会把整个 duration_ms dict 覆盖成 int；必须先读合并后的
        dict、只更新单档、再整体写回。
        """
        opts = self._custom_options.get("toast") or {}
        durations = dict(opts.get("duration_ms") or {})
        durations[lvl] = int(value)
        self._custom_options.set("toast", "duration_ms", durations)

    def _start_guest_addressing_once(self) -> None:
        """从 WebUI 单次定位 guest 时钟，不修改持续自动寻址设置。"""
        if not self._general_enabled:
            raise ValueError("通用引擎已关闭")
        if self._guest_addressing_active or self._scan_worker_pending("guest"):
            raise ValueError("自动寻址正在进行，请等待本次结果")
        self._guest_addressing_gen += 1
        self._guest_addressing_active = True
        worker = GuestAddressWorker(self._adb_serial_or_default())
        worker.addressing_gen = self._guest_addressing_gen
        worker.addressing_once = True
        self._connect_scan_worker("guest", worker)
        self._guest_worker = worker
        if self._toast is not None:
            self._toast.show("正在进行单次自动寻址…", semantic="info", modes=OVERVIEW_TOAST_MODES)
        worker.start()

    def _on_auto_addressing_toggled(self, checked: bool) -> None:
        """开关「启用自动寻址」；开启后后台定位 guest 时钟并持续读 frame/time。"""
        self._custom_options.set("auto_addressing", "enabled", bool(checked))
        if checked:
            self._start_auto_addressing_if_checked()
        else:
            self._auto_addressing_enabled = False
            self._guest_addressing_gen += 1
            self._guest_addressing_active = False
            self._request_scan_worker_stop("guest")
            if self._guest_clock is not None:
                self._guest_clock.close()
                self._guest_clock = None
            self._provider.clear_guest()
            if self._toast is not None:
                self._toast.show("已关闭自动寻址", semantic="info", modes=OVERVIEW_TOAST_MODES)

    def _on_guest_addressed(
        self,
        gen: int,
        ok: bool,
        err: str,
        clock: GuestBattleClock | None,
        *,
        once: bool = False,
    ) -> None:
        """主线程：处理 guest 定位结果（由 Signal 从后台线程调度）。"""
        if gen != self._guest_addressing_gen:
            if clock is not None:
                _release_guest_clock(clock)
            return
        self._guest_addressing_active = False
        if ok and clock is not None:
            clock.require_lifecycle_ack()
            old_clock = self._guest_clock
            self._provider.configure_guest(clock)
            self._guest_clock = clock
            self._guest_verifying_gen = gen
            if old_clock is not None and old_clock is not clock:
                _release_guest_clock(old_clock)
            if self._toast is not None:
                self._toast.show("已定位，等待游戏时钟和逻辑帧", semantic="info", modes=OVERVIEW_TOAST_MODES)
            QTimer.singleShot(GUEST_READY_TIMEOUT_MS, self, lambda: self._guest_verification_timeout(gen, clock))
        else:
            if not once:
                # Suspend this attempt without changing the next startup preference.
                self._auto_addressing_enabled = False
            code = 'CAPTURE.SOURCE_UNAVAILABLE'
            _LOG.warning("自动寻址失败：%s", (err or "无法连接模拟器")[:200],
                         extra={'evt': 'runtime.addressing.locate', 'code': code})
            if self._toast is not None:
                self._toast.show("自动寻址失败", level="error", semantic="error", code=code, modes=OVERVIEW_TOAST_MODES)

    def _awaiting_guest_sample(self, gen: int, clock: GuestBattleClock) -> bool:
        return (not self._closing and self._general_enabled and self._guest_clock is clock
                and self._guest_addressing_gen == gen == self._guest_verifying_gen)

    def _guest_verification_timeout(self, gen: int, clock: GuestBattleClock) -> None:
        if not self._awaiting_guest_sample(gen, clock):
            return
        cause = clock.verification_status()
        policy = self._field_policy.snapshot()
        if not all(policy.enabled(field) for field in _CLOCK_FIELDS):
            cause, reason, code = 'not_collected', "请开启连接状态、游戏时钟和逻辑帧的采集", 'CAPTURE.NOT_COLLECTED'
        elif not all(policy.enabled(field, 'display') for field in _CLOCK_FIELDS):
            cause, reason, code = 'display_disabled', "请开启连接状态、游戏时钟和逻辑帧的显示", None
        else:
            if cause in _PENDING_SCENES:
                code = 'CAPTURE.SCENE_PENDING'
            elif cause in ('short_read', 'decode_failed', 'lifecycle_read_failed'):
                code = 'CAPTURE.READ_FAILED'
            else:
                code = code_for_reason(cause) or 'CAPTURE.SOURCE_UNAVAILABLE'
            reason = {
                "no_active_battle": "等待进入关卡，尚未读到游戏时钟",
                "game_process_changed": "游戏进程已更换，请重新寻址",
                "clock_binding_lost": "游戏时钟连接已失效，请重新寻址",
                "binding_invalid": "关卡状态校验未通过，尚未读到游戏时钟",
                "unsupported_layout": "当前版本的关卡状态无法确认，尚未读到游戏时钟",
            }.get(cause, "尚未读到游戏时钟和逻辑帧，继续等待")
        informational = code in (None, 'CAPTURE.SCENE_PENDING', 'CAPTURE.NOT_COLLECTED')
        level = 'info' if informational else 'warn'
        _LOG.log(logging.INFO if informational else logging.WARNING, "%s（%s）", reason, cause,
                 extra={'evt': 'runtime.addressing.verify', 'code': code})
        if self._toast is not None:
            self._toast.show(reason, semantic=level, level=level, code=code, modes=OVERVIEW_TOAST_MODES)

    def _confirm_guest_clock(self, gen: int, clock: GuestBattleClock, session: str) -> None:
        if not self._awaiting_guest_sample(gen, clock):
            return
        api = self._websocket_api
        if api is None or api.session_id != session:
            return
        # Use the same display projection as the local HTTP state and clock stream.
        _, sample = api.wait_local_update('clock', -1, timeout=0)
        if not sample or sample.get('meta', {}).get('sessionId') != session or sample.get('connected') is not True:
            return
        frame, seconds = sample.get('fixedFrame'), sample.get('gameTime')
        if type(frame) is not int or frame < 0 or type(seconds) not in (int, float) or not math.isfinite(seconds):
            return
        self._guest_verifying_gen = None
        if self._toast is not None:
            self._toast.show("自动寻址成功，已读到游戏时钟和逻辑帧", semantic="success", modes=OVERVIEW_TOAST_MODES)

    def _adb_serial_or_default(self) -> str:
        """返回 guest 寻址用的 adb serial（沿用 enemy_reader 配置，回落到 config.json）。

        优先用当前 enemy_reader 的 adb_serial（「选择 ADB」切换后已更新）；
        为空时回落到 config.json 持久化的 serial（而非硬编码 16384，
        否则用户切换 ADB 后自动寻址仍用旧端口）。
        """
        cfg = getattr(self, "_enemy_reader", None)
        serial = getattr(cfg, "adb_serial", "") if cfg is not None else ""
        if serial:
            return serial
        try:
            from core.emulator.enemy_health.memcore import load_adb_config

            saved = load_adb_config().get("adb_serial") or ""
            if saved:
                return saved
        except Exception:
            pass
        return "127.0.0.1:16384"

    def _start_auto_addressing_if_checked(self) -> None:
        """启动后若开关仍处于开启态，则触发一次自动寻址（恢复上次会话）。"""
        if self._closing:
            return
        self._auto_addressing_enabled = bool(self._custom_options.get("auto_addressing", "enabled"))
        if not self._auto_addressing_enabled or not self._general_enabled:
            return
        if self._guest_clock is not None or self._guest_addressing_active or self._scan_worker_pending("guest"):
            return
        self._guest_addressing_gen += 1
        self._guest_addressing_active = True
        if self._toast is not None:
            self._toast.show("正在自动寻址…", semantic="info", modes=OVERVIEW_TOAST_MODES)
        worker = GuestAddressWorker(self._adb_serial_or_default())
        worker.addressing_gen = self._guest_addressing_gen
        self._connect_scan_worker("guest", worker)
        self._guest_worker = worker
        worker.start()

    def _guest_ready(self) -> bool:
        """guest 侧时间/帧数据源是否已就绪（兼容自动寻址 + 手动寻址）。

        - 自动寻址：GuestBattleClock 已锁定 static_fields。
        - 手动寻址（老方法）：宿主侧 pymem 已配置时间地址。
        """
        if self._guest_clock is not None and self._guest_clock.is_stage_locked():
            return True
        if getattr(self._provider, "time_address_hex", None):
            return True
        return False

    def _auto_refresh_wait_current(self, gen: int) -> bool:
        """等待链是否仍属于当前启用代际。"""
        return self._auto_refresh_enabled and gen == self._auto_refresh_wait_gen

    def _run_auto_refresh_from_wait(self, gen: int) -> None:
        """只让当前代际的初始等待链进入自动刷新。"""
        if self._auto_refresh_wait_current(gen):
            self._run_auto_refresh()

    def _wait_guest_ready_then_refresh(self, gen: int) -> None:
        """等待 guest 时间源就绪 + 时间值变动后执行自动刷新链。

        首次自动刷新分两阶段：
        1. 等 guest 时间源就绪（自动寻址锁定 / 手动寻址配置），30s 超时
           （模拟器/寻址异常时中止，不永久阻塞）。
        2. 等游戏时间值变动（进关卡开始走秒）——主界面空壳时钟恒 0 不动，
           永久等待，用户可能长时间停留主界面后才进关卡。

        两阶段轮询均复查 _auto_refresh_enabled：等待期间用户关闭开关时，
        取消挂起的初始刷新（_run_auto_refresh 亦有兜底守卫）。
        """
        if not self._auto_refresh_wait_current(gen):
            return
        if getattr(self._guest_clock, "lifecycle", None) is not None:
            self._stage_reset_wait_gen += 1
            self._wait_lifecycle_ready(self._stage_reset_wait_gen)
            return
        if self._guest_ready():
            self._wait_game_time_moved_then_refresh(gen)
            return
        ready_polls = {"count": 0}

        def _poll_ready() -> None:
            if not self._auto_refresh_wait_current(gen):
                return
            if self._guest_ready():
                self._wait_game_time_moved_then_refresh(gen)
                return
            if ready_polls["count"] >= GUEST_READY_TIMEOUT_MS // 500:
                if self._auto_refresh_step:
                    self._abort_auto_refresh("guest 时间源未就绪（请先完成寻址）")
                else:
                    self._set_auto_refresh_status(
                        "failed", "时间源未就绪，请完成寻址后重新开启自动检测"
                    )
                    self._toast.show(
                        "自动检测等待超时：请先完成游戏时钟寻址",
                        level="warn",
                        semantic="warn", modes=OVERVIEW_TOAST_MODES,
                    )
                return
            ready_polls["count"] += 1
            QTimer.singleShot(500, _poll_ready)

        QTimer.singleShot(500, _poll_ready)

    def _wait_game_time_moved_then_refresh(
        self,
        gen: int,
        stable_samples: int = 0,
        last_game_time: float | None = None,
        last_frame: int | None = None,
    ) -> None:
        """等待当前时钟连续两次正向增长，不复用跨局锁存的 moved 标志。"""
        if not self._auto_refresh_wait_current(gen):
            return
        if getattr(self._guest_clock, "lifecycle", None) is not None:
            self._stage_reset_wait_gen += 1
            self._wait_lifecycle_ready(self._stage_reset_wait_gen)
            return
        game = self._provider.get_clock_sample()
        self._set_auto_refresh_status(
            "waiting_clock", "等待游戏时钟连续前进（未开局或暂停时不会扫描）"
        )
        try:
            game_time = float(game.get("game_time"))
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
        if stable_samples >= STAGE_READY_STABLE_SAMPLES:
            QTimer.singleShot(0, lambda g=gen: self._run_auto_refresh_from_wait(g))
            return
        QTimer.singleShot(
            STAGE_READY_POLL_MS,
            lambda g=gen, n=stable_samples, t=game_time, f=frame: self._wait_game_time_moved_then_refresh(
                g, n, t, f
            ),
        )

    def _start_auto_refresh_step(self, step: str) -> None:
        """启动自动刷新单步并开始超时计时。"""
        self._auto_refresh_step = step
        labels = {
            "deploy": "1/3 关卡与操作",
            "enemy": "2/3 敌人与干员",
            "rng": "3/3 随机数",
        }
        message = f"正在扫描 {labels[step]}"
        if self._auto_refresh_retries:
            message += f"（重试 {self._auto_refresh_retries}/2）"
        self._set_auto_refresh_status(
            "retrying" if self._auto_refresh_retries else "scanning", message, step
        )
        self._toast.show(message, semantic="info", modes=OVERVIEW_TOAST_MODES)
        _tlog(f"[自动刷新] start step={step}")
        self._auto_refresh_timeout.start(AUTO_REFRESH_STEP_TIMEOUT_MS)
        if step == "deploy":
            self._on_deploy_scan()
        elif step == "enemy":
            self._on_enemy_scan()
        elif step == "rng":
            self._on_rng_scan()

    def _stop_auto_refresh_timeout(self) -> None:
        """停止当前自动刷新步骤的超时计时。"""
        if self._auto_refresh_timeout.isActive():
            self._auto_refresh_timeout.stop()

    def _run_auto_refresh(self, *, manual: bool = False) -> bool:
        """共用操作记录→敌我→随机数扫描；手动刷新不伪造换局或清空历史。"""
        if not getattr(self, "_general_enabled", True):
            if manual:
                raise ValueError("通用引擎已关闭")
            return False
        if getattr(self, "_closing", False):
            if manual:
                raise ValueError("程序正在退出，无法启动全量刷新")
            return False
        if not manual and (not self._auto_refresh_enabled):
            return False
        if (
            self._auto_refresh_step is not None
            or self._auto_refresh_stopping_step is not None
        ):
            if manual:
                raise ValueError("全量刷新仍在运行或停止中，请稍后重试")
            return False
        if manual:
            if any(
                (
                    self._scan_worker_pending(kind)
                    for kind in ("deploy", "enemy", "rng", "guest")
                )
            ):
                raise ValueError("已有扫描尚未结束，请等待后再全量刷新")
            self._auto_refresh_wait_gen += 1
            self._stage_reset_wait_gen += 1
        self._auto_refresh_manual = manual
        self._auto_refresh_retries = 0
        self._toast.show(
            "开始全量刷新…" if manual else "检测到关卡切换，开始自动刷新…",
            level="info",
            semantic="info", modes=OVERVIEW_TOAST_MODES,
        )
        self._start_auto_refresh_step("deploy")
        return True

    def _on_auto_refresh_step_timeout(self) -> None:
        """当前步骤超时：进入 stopping，待 QThread finished 后才解除重入。"""
        step = self._auto_refresh_step
        if step is None:
            return
        self._stop_auto_refresh_timeout()
        self._auto_refresh_stopping_step = step
        self._auto_refresh_abort_reason = f"{step} 扫描超时"
        self._set_auto_refresh_status(
            "stopping", f"{step} 扫描超时，等待工作线程退出", step
        )
        _tlog(f"[自动刷新] timeout step={step}; 请求停止并等待 finished")
        self._request_scan_worker_stop(step)
        if step == "deploy":
            self._on_deploy_stop()
        elif step == "enemy":
            self._stop_enemy_poll()
        elif step == "rng":
            self._on_rng_stop()
        if not self._scan_worker_pending(step):
            self._complete_auto_refresh_abort()

    def _abort_auto_refresh(self, reason: str) -> None:
        """中止刷新；活跃扫描必须先退出，期间保持流程重入锁。"""
        self._stop_auto_refresh_timeout()
        step = self._auto_refresh_step
        if step and self._scan_worker_pending(step):
            self._auto_refresh_stopping_step = step
            self._auto_refresh_abort_reason = reason
            self._request_scan_worker_stop(step)
            return
        self._auto_refresh_abort_reason = reason
        self._complete_auto_refresh_abort()

    def _complete_auto_refresh_abort(self) -> None:
        """Only called with no in-flight scan worker for the stopping step."""
        reason = self._auto_refresh_abort_reason or "扫描已停止"
        self._auto_refresh_stopping_step = None
        self._auto_refresh_abort_reason = ""
        self._auto_refresh_step = None
        self._auto_refresh_retries = 0
        self._auto_refresh_manual = False
        if getattr(self, "_capture_source", "emulator") == "pc":
            self._set_auto_refresh_status("disabled", reason)
            return
        self._set_auto_refresh_status(
            "failed" if self._auto_refresh_enabled else "disabled",
            f"自动刷新中止：{reason}",
        )
        self._toast.show(f"自动刷新中止：{reason}", level="error", semantic="error", modes=OVERVIEW_TOAST_MODES)

    def _on_auto_refresh_step_done(self, step: str, ok: bool) -> None:
        """单个自动刷新步骤完成；失败重试（≤2），成功推进下一步。"""
        if self._auto_refresh_step != step:
            return
        if self._auto_refresh_stopping_step is not None:
            return
        self._stop_auto_refresh_timeout()
        if not self._auto_refresh_enabled and (
            not getattr(self, "_auto_refresh_manual", False)
        ):
            self._abort_auto_refresh("自动刷新已关闭")
            return
        if not ok:
            self._auto_refresh_retries += 1
            if self._auto_refresh_retries <= 2:
                _tlog(f"自动刷新 {step} 失败，重试 {self._auto_refresh_retries}/2")
                self._toast.show(
                    f"自动刷新失败，重试 {self._auto_refresh_retries}/2",
                    level="error",
                    semantic="error", modes=OVERVIEW_TOAST_MODES,
                )
                self._start_auto_refresh_step(step)
                return
            self._abort_auto_refresh(f"{step} 重试 2 次后仍失败")
            return
        self._auto_refresh_retries = 0
        if step == "deploy":
            self._toast.show("操作记录已就绪", level="info", semantic="success", modes=OVERVIEW_TOAST_MODES)
            self._start_auto_refresh_step("enemy")
        elif step == "enemy":
            self._toast.show("敌人数据已就绪", level="info", semantic="success", modes=OVERVIEW_TOAST_MODES)
            self._start_auto_refresh_step("rng")
        elif step == "rng":
            self._auto_refresh_step = None
            self._auto_refresh_manual = False
            self._set_auto_refresh_status(
                "watching" if self._auto_refresh_enabled else "disabled",
                (
                    "全量刷新完成，继续监听关卡变化"
                    if self._auto_refresh_enabled
                    else "全量刷新完成，自动检测仍关闭"
                ),
            )
            self._toast.show("全量刷新完成", level="info", semantic="success", modes=OVERVIEW_TOAST_MODES)
