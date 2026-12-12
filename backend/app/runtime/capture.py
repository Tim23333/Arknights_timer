"""CaptureRuntime orchestration, independent of native window controls."""

from __future__ import annotations

from ..models.notifications import OVERVIEW_TOAST_MODES
from ..services.device_watch import looks_absent
from .common import TEST_BUILD
from .common import _tlog
from PySide6.QtCore import QTimer
from core.emulator.character_status import CharacterReader
from core.emulator.enemy_health import EnemyReader
import logging
from .workers import EnemyScanWorker
from .enemy_poll import EnemyPollWorker


class CaptureRuntime:

    def _adb_scan_is_running(self) -> bool:
        return any(
            (
                self._scan_worker_pending(kind)
                for kind in ("guest", "enemy", "rng", "deploy")
            )
        )

    def _activate_adb_path(self, path: str, serial: str = "") -> bool:
        """停止旧连接并让敌人、RNG、操作记录统一改用新 ADB。"""
        self._cache_current_deploy(final_reason="adb_switched")
        self._cache_rng_from_service()
        if not self._stop_enemy_poll():
            self._toast.show(
                "上一轮敌人内存读取尚未完全退出，请稍后再次选择 ADB。", semantic="warn"
            )
            return False
        rng_stopped = self._on_rng_stop()
        deploy_stopped = self._stop_deploy_poll()
        if not rng_stopped or not deploy_stopped:
            self._toast.show(
                "上一轮 RNG 或部署读取尚未完全退出，请稍后再次选择 ADB。",
                semantic="warn",
            )
            return False
        self._source_epoch = getattr(self, "_source_epoch", 0) + 1
        self._webui_runtime_snapshot = {}
        garrison = getattr(self, "_garrison", None)
        if garrison is not None and garrison is not getattr(self, "_host_garrison", None):
            self._garrison_lifecycle.reset()
            self._garrison_notice_timer.stop()
            garrison.configure(None)
            self._publish_garrison()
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
                ),
                "adb_changed",
            )
        if self._deploy_reader is not None:
            self._deploy_reader.close()
            self._deploy_reader = None
        self._enemy_reader.close()
        self._enemy_reader = EnemyReader(
            adb_path=path, adb_serial=serial, log=_tlog, diagnostics=TEST_BUILD
        )
        if garrison is not None:
            self._sync_garrison_device()
        self._enemy_reader.set_precise_position_enabled(
            self._enemy_precise_position_enabled
        )
        self._character_reader = CharacterReader(self._enemy_reader)
        self._enemy_last.clear()
        self._set_progress(value=0)
        self._set_progress(message="等待扫描")
        self._set_status("enemy", "ADB 已切换，请重新扫描")
        self._character_last.clear()
        self._character_stats_history.clear()
        self._set_status("character", "ADB 已切换，请重新扫描")
        self._set_status("rng", "ADB 已切换，请重新扫描")
        self._deploy_events = []
        self._deploy_journal = []
        self._deploy_squad = []
        self._deploy_stage = ""
        self._deploy_stage_info = {}
        self._deploy_seen = 0
        self._set_status("deploy", "ADB 已切换，请重新扫描")
        return True

    def _on_enemy_scan(self, *, reuse_location=False) -> None:
        if not self._general_enabled:
            return
        if not self._ensure_adb():
            self._set_status("enemy", "状态: 未选择 adb.exe, 取消扫描")
            if self._auto_refresh_step:
                self._abort_auto_refresh("未选择 adb.exe")
            return
        if self._scan_worker_pending("enemy"):
            self._set_status("enemy", "上一轮敌人扫描仍在结束，请稍后重试")
            if self._auto_refresh_step:
                self._abort_auto_refresh("上一轮敌人扫描仍在结束")
            return
        if not self._stop_enemy_poll():
            self._set_status("enemy", "上一轮敌人读取仍在停止，请稍后重试")
            if self._auto_refresh_step:
                self._abort_auto_refresh("上一轮敌人读取仍在停止")
            elif self._toast is not None:
                self._toast.show(
                    "上一轮敌人轮询仍在停止，请稍候", level="warn", semantic="error", modes=OVERVIEW_TOAST_MODES
                )
            return
        self._character_last.clear()
        if not reuse_location:
            self._character_stats_history.clear()
        self._character_frame_ms_sum = 0.0
        self._character_frame_ms_count = 0
        self._set_status("character", "等待共享定位完成 ...")
        self._set_progress(value=0)
        self._set_progress(message="开始定位关卡与出怪序列 ... %p%")
        self._enemy_scan = EnemyScanWorker(
            self._enemy_reader,
            force=not reuse_location,
            policy_provider=self._field_policy.snapshot,
        )
        self._enemy_scan.log.connect(self._on_enemy_log)
        self._enemy_scan.progress.connect(self._on_enemy_progress)
        self._connect_scan_worker("enemy", self._enemy_scan)
        self._enemy_scan.start()

    def _on_enemy_log(self, msg: str) -> None:
        msg = msg.strip()
        if msg:
            self._set_status("enemy", msg)

    def _on_enemy_progress(self, pct: int, desc: str) -> None:
        self._set_progress(value=pct)
        self._set_progress(message=f"{desc} %p%")

    def _on_enemy_scan_done(self, ok: bool, msg: str) -> None:
        if ok:
            self._emulator_watch.observe_success()
            self._stop_emulator_wait()
        elif looks_absent(msg):
            status = self._emulator_watch.observe_failure(msg)
            self._set_status("character", "等待模拟器启动")
            if status.listening:
                self._set_status(
                    "enemy", f"正在监听默认模拟器地址…剩余 {status.seconds_left} 秒"
                )
                self._set_progress(message="等待模拟器启动 …%p%")
                self._start_emulator_wait()
                self._on_auto_refresh_step_done("enemy", False)
                return
            self._set_status(
                "enemy",
                "未发现模拟器：已监听 3 分钟，请在“运行设置 → ADB”中手动选择设备并连接",
            )
            self._set_progress(message="未发现模拟器")
            if self._toast is not None and self._auto_refresh_step is None:
                self._toast.show(
                    "未发现模拟器：请手动选择 ADB 连接模拟器",
                    level="warn",
                    modes=OVERVIEW_TOAST_MODES,
                    semantic="warn",
                )
            self._on_auto_refresh_step_done("enemy", False)
            return
        self._set_status("enemy", msg)
        if ok:
            self._set_progress(value=100)
            self._set_progress(message="就绪")
            char_ok = self._character_reader.bootstrap()
            self._set_status(
                "character",
                (
                    "共享定位完成，准备读取场上干员"
                    if char_ok
                    else "共享定位完成，正在等待干员容器可读"
                ),
            )
            if not self._battle_cache.is_finalized():
                self._cache_stage_export()
            self._start_enemy_poll()
            if self._auto_refresh_step is None and self._toast is not None:
                self._toast.show(
                    "定位完成，进入实时监控", level="info", semantic="success", modes=OVERVIEW_TOAST_MODES
                )
        else:
            self._set_progress(message="定位失败")
            self._set_status("character", "共享定位失败")
            if self._auto_refresh_step is None and self._toast is not None:
                _tlog("定位失败:", msg)
                self._toast.show("定位失败", level="error", semantic="error", modes=OVERVIEW_TOAST_MODES)
        self._on_auto_refresh_step_done("enemy", ok)

    def _start_emulator_wait(self) -> None:
        """在后台探测设备；就绪后自动重新扫描，最多监听 3 分钟。"""
        if self._emulator_timer is None:
            self._emulator_timer = QTimer(self)
            self._emulator_timer.setInterval(3000)
            self._emulator_timer.timeout.connect(self._poll_emulator)
        if not self._emulator_timer.isActive():
            self._emulator_timer.start()

    def _stop_emulator_wait(self) -> None:
        if self._emulator_timer is not None:
            self._emulator_timer.stop()
        if self._emulator_probe is not None:
            self._emulator_probe.cancel()
            self._emulator_probe = None
        self._emulator_watch.observe_success()

    def _poll_emulator(self) -> None:
        if (
            self._closing
            or not self._general_enabled
            or (not self._emulator_timer.isActive())
        ):
            self._stop_emulator_wait()
            return
        from core.emulator.enemy_health.memcore import probe_default_emulators

        mc = getattr(self._enemy_reader, "mc", None)
        serial = getattr(mc, "adb_serial", "")
        target = (getattr(mc, "adb_path", ""), serial, self._source_epoch)
        status = self._emulator_watch.status()
        found = None
        if status.listening:
            if self._emulator_probe is None:
                self._emulator_probe_target = target
                self._emulator_probe = self._emulator_pool.submit(
                    probe_default_emulators, target[0], preferred=serial, timeout=0.4
                )
                return
            if not self._emulator_probe.done():
                return
            probe, self._emulator_probe = (self._emulator_probe, None)
            if target != self._emulator_probe_target:
                return
            try:
                found = probe.result()
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "设备状态探测失败 (%s)",
                    type(exc).__name__,
                    extra={"evt": "adb.probe.watch", "code": "ADB.PROBE_FAILED"},
                )
        if found:
            self._stop_emulator_wait()
            self._emulator_watch.observe_success()
            if found != serial and mc is not None:
                mc.adb_serial = found
            self._set_status("enemy", f"模拟器已上线（{found}），开始定位 …")
            self._set_progress(message="模拟器已上线 …%p%")
            self._on_enemy_scan()
            return
        if status.listening:
            self._set_status(
                "enemy", f"正在监听默认模拟器地址…剩余 {status.seconds_left} 秒"
            )
            return
        self._stop_emulator_wait()
        self._set_status(
            "enemy",
            "未发现模拟器：已监听 3 分钟，请在“运行设置 → ADB”中手动选择设备并连接",
        )
        self._set_progress(message="未发现模拟器")
        if self._toast is not None:
            self._toast.show(
                "未发现模拟器：请手动选择 ADB 连接模拟器", level="warn", semantic="warn", modes=OVERVIEW_TOAST_MODES
            )

    def _cache_stage_export(self) -> None:
        """在地址仍有效时把纯 JSON 关卡计划放入单局缓存。"""
        if not self._enemy_reader.plan_level_id:
            return
        try:
            payload = self._enemy_reader.build_stage_export(self._deploy_stage_info)
        except Exception as exc:
            _tlog(f"[本局缓存] 关卡计划快照失败: {exc}")
            return
        self._battle_cache.observe_stage(self._deploy_stage_info, payload)

    def _on_character_scan(self) -> None:
        """先实时验证共享定位，失效时由 worker 回退完整扫描。"""
        self._on_enemy_scan(reuse_location=True)

    def _start_enemy_poll(self) -> None:
        if not self._stop_enemy_poll():
            self._set_status("enemy", "上一轮敌人读取仍在停止，未启动新的监控")
            return
        self._enemy_reader.resume_polling()
        self._enemy_poll = EnemyPollWorker(
            self._enemy_reader,
            self._character_reader,
            detail_request_provider=self._shared_detail_requests,
            policy_provider=self._field_policy.snapshot,
            latest_frame_provider=self._provider.peek_frame_count,
        )
        self._enemy_poll.set_track_unattributed_damage(
            self._field_policy.snapshot().enabled("character.unattributed_damage")
        )
        worker = self._enemy_poll
        worker._source_epoch = getattr(self, "_source_epoch", 0)
        worker._capture_rate.restore(self._general_frame_checkpoint)
        self._general_frame_checkpoint = None
        record = self._operations_history.bind('general')
        epoch = worker._source_epoch

        def record_current(report):
            if self._source_epoch == epoch:
                record(report)

        worker.record_operations = record_current
        worker.snapshot.connect(
            lambda snapshot, w=worker: self._on_enemy_snapshot_ready(snapshot, w)
        )
        if self._websocket_api is not None:
            worker._publication_session_id = self._websocket_api.session_id
        self._enemy_poll.start()
        self._set_status("enemy", "实时监控中 ...")
        self._set_status("character", "实时监控中 ...")

    def _stop_enemy_poll(self, blocking: bool = False) -> bool:
        self._stop_emulator_wait()
        api = getattr(self, "_websocket_api", None)
        if api is not None:
            api.invalidate_domains(
                (
                    "enemies",
                    "characters",
                    "enemy_pathing",
                    "enemy_detail",
                    "character_detail",
                    "quality",
                    "stage_global",
                    "stage_map",
                    "stage_units",
                ),
                "source_stopped",
            )
        self._webui_runtime_snapshot = {}
        worker = self._enemy_poll
        if worker:
            final_snap = worker.take_last_complete_snapshot()
            if final_snap is not None:
                self._battle_cache.observe_runtime(final_snap, self._deploy_stage_info)
            worker.requestInterruption()
            self._enemy_reader.request_poll_stop()
            wait_ms = 35000 if blocking else 0
            if not worker.wait(wait_ms):
                self._set_status("enemy", "正在等待上一轮敌人读取停止 ...")
                QTimer.singleShot(250, lambda: self._finish_enemy_poll_stop(worker))
                return False
            self._general_frame_checkpoint = worker._capture_rate.checkpoint
            worker.deleteLater()
            self._enemy_poll = None
        return True

    def _finish_enemy_poll_stop(self, worker) -> None:
        if worker is not self._enemy_poll:
            return
        if worker.isRunning():
            QTimer.singleShot(250, lambda: self._finish_enemy_poll_stop(worker))
            return
        worker.wait()
        self._general_frame_checkpoint = worker._capture_rate.checkpoint
        worker.deleteLater()
        self._enemy_poll = None
        self._set_status("enemy", "监控已停止")

    def _on_enemy_snapshot_ready(self, _wake_snapshot: dict, worker=None) -> None:
        """消费工作线程双缓冲区中的最新完整帧，而不是信号携带的旧帧。"""
        poll = self._enemy_poll
        if (
            poll is None
            or (worker is not None and worker is not poll)
            or getattr(poll, "_source_epoch", 0) != getattr(self, "_source_epoch", 0)
            or poll.isInterruptionRequested()
        ):
            return
        snap = poll.take_latest_snapshot()
        if snap is not None:
            self._on_enemy_snapshot(snap)
