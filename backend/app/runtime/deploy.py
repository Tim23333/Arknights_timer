"""DeployRuntime orchestration, independent of native window controls."""

from __future__ import annotations

from ..models.notifications import OVERVIEW_TOAST_MODES
from .common import DEPLOY_DIR_CN
from .common import DEPLOY_OP_CN
from .common import _tlog
from PySide6.QtCore import QTimer
from .workers import DeployScanWorker, DeployPollWorker


class DeployRuntime:

    def _on_deploy_scan(self) -> None:
        if not self._general_enabled:
            return
        if not self._ensure_adb():
            self._set_status("deploy", "未选择 adb.exe, 取消扫描")
            if self._auto_refresh_step:
                self._abort_auto_refresh("未选择 adb.exe")
            return
        if self._scan_worker_pending("deploy"):
            self._set_status("deploy", "上一轮部署扫描仍在结束，请稍后重试")
            if self._auto_refresh_step:
                self._abort_auto_refresh("上一轮部署扫描仍在结束")
            return
        if not self._stop_deploy_poll():
            self._set_status("deploy", "上一轮部署读取仍在停止，请稍后重试")
            if self._auto_refresh_step:
                self._abort_auto_refresh("上一轮部署读取仍在停止")
            return
        self._cache_current_deploy()
        self._deploy_events = []
        self._deploy_journal = []
        self._deploy_squad = []
        self._deploy_stage = ""
        self._deploy_stage_info = {}
        if self._deploy_reader is not None:
            self._deploy_reader.close()
        self._deploy_reader = None
        self._deploy_seen = 0
        self._set_status("deploy", "阶段 1/2：正在扫描关卡信息 ...")
        self._deploy_scan = DeployScanWorker(
            self._enemy_reader.mc.adb_path,
            self._enemy_reader.mc.adb_serial,
            policy=self._field_policy.snapshot(),
        )
        self._deploy_scan.log.connect(
            lambda m: self._set_status(
                "deploy", str(m).strip() or self.status["deploy"]
            )
        )
        self._deploy_scan.stage.connect(
            lambda info, w=self._deploy_scan: self._on_deploy_stage_from_worker(w, info)
        )
        self._connect_scan_worker("deploy", self._deploy_scan)
        self._deploy_scan.start()

    def _deploy_stage_label(self) -> str:
        info = self._deploy_stage_info
        code = info.get("code") or ""
        name = info.get("name") or ""
        stage_id = info.get("stageId") or self._deploy_stage
        return " ".join(
            (x for x in (code, name, f"({stage_id})" if stage_id else "") if x)
        )

    def _on_deploy_stage_from_worker(self, worker, info):
        """Early stage discovery belongs to its scan's source session as well."""
        policy = getattr(worker, "capture_policy", None)
        if (
            policy is not None
            and policy.generation != self._field_policy.snapshot().generation
        ):
            return
        if (
            getattr(self, "_deploy_scan", None) is worker
            and getattr(worker, "_source_epoch", 0) == getattr(self, "_source_epoch", 0)
            and (not getattr(self, "_closing", False))
        ):
            self._on_deploy_stage(info)

    def _on_deploy_stage(self, info: dict) -> None:
        """阶段 1 回调：操作记录仍在定位时，先把关卡信息交给界面/后端状态。"""
        self._deploy_stage_info = dict(info or {})
        self._deploy_stage = self._deploy_stage_info.get("stageId") or ""
        label = (
            self._deploy_stage_label()
            or self._deploy_stage_info.get("levelId")
            or "未知关卡"
        )
        self._set_status(
            "deploy", f"已识别关卡 {label}；阶段 2/2：正在定位操作记录 ..."
        )
        self._battle_cache.observe_stage(self._deploy_stage_info)
        api = getattr(self, "_websocket_api", None)
        if api is not None:
            api.publish_deploy(
                self._deploy_events,
                self._deploy_stage_info,
                self._deploy_squad,
                self._deploy_journal,
            )

    def _on_deploy_scan_done(
        self, reader, msg: str, initial_state: dict | None = None
    ) -> None:
        if reader is None:
            self._set_status("deploy", msg)
            if self._auto_refresh_step is None and self._toast is not None:
                _tlog("操作记录扫描失败:", msg)
                self._toast.show("操作记录扫描失败", level="error", semantic="error", modes=OVERVIEW_TOAST_MODES)
            self._on_auto_refresh_step_done("deploy", False)
            return
        self._deploy_reader = reader
        scan_policy = self._field_policy.snapshot()
        reader.set_capture_policy(scan_policy)
        st = initial_state or {}
        generation = st.get("policy_generation")
        if generation is not None and generation != scan_policy.generation:
            self._deploy_squad = []
            self._deploy_journal = []
            self._deploy_stage_info = {}
            self._deploy_stage = ""
            self._set_status(
                "deploy", "策略已更新：首次扫描数据已丢弃，等待当前策略重新采样"
            )
            started = self._start_deploy_poll()
            self._on_auto_refresh_step_done("deploy", started)
            return
        try:
            self._deploy_squad = st.get("squad") or []
            self._deploy_journal = st.get("journalEvents") or []
            self._deploy_journal = self._attach_deploy_frames(self._deploy_journal, [])
            self._deploy_stage_info = st.get("stage") or {}
            self._deploy_stage = st.get("stageId") or ""
        except Exception:
            pass
        scan_battle = dict(st.get("battle") or {}) if "st" in locals() else {}
        scan_battle.update(
            policy_generation=scan_policy.generation,
            latestKnownFrame=self._provider.peek_frame_count(),
            source_frame=None,
            sampled_at=st.get("sampled_at"),
            collection_state=st.get(
                "collection_state",
                "current" if initial_state is not None else "unavailable",
            ),
        )
        self._cache_current_deploy(scan_battle)
        if self._deploy_journal:
            if not self._start_deploy_poll():
                self._on_auto_refresh_step_done("deploy", False)
                return
            stage = (
                f"   {self._deploy_stage_label()}" if self._deploy_stage_label() else ""
            )
            self._set_status(
                "deploy", f"代理作战序列 {len(self._deploy_journal)} 条 (静态){stage}"
            )
            if self._auto_refresh_step is None and self._toast is not None:
                self._toast.show(
                    f"代理作战序列已就绪（{len(self._deploy_journal)} 条）",
                    level="info",
                    modes=OVERVIEW_TOAST_MODES,
                    semantic="success",
                )
        else:
            if not self._start_deploy_poll():
                self._on_auto_refresh_step_done("deploy", False)
                return
            if self._auto_refresh_step is None and self._toast is not None:
                self._toast.show(
                    "实时轮询模式已启动，监控中", level="info", semantic="success", modes=OVERVIEW_TOAST_MODES
                )
        self._on_auto_refresh_step_done("deploy", True)

    def _start_deploy_poll(self) -> bool:
        if self._deploy_reader is None or not self._stop_deploy_poll():
            self._set_status("deploy", "上一轮部署读取仍在停止，未启动新的监控")
            return False
        worker = DeployPollWorker(
            self._deploy_reader,
            policy_provider=self._field_policy.snapshot,
            latest_frame_provider=self._provider.peek_frame_count,
        )
        worker._source_epoch = getattr(self, "_source_epoch", 0)
        worker.snapshot.connect(
            lambda events, battle, chain_ok, w=worker: self._on_deploy_snapshot_from_worker(
                w, events, battle, chain_ok
            )
        )
        worker.finished.connect(lambda w=worker: self._finish_deploy_poll_stop(w))
        self._deploy_poll = worker
        worker.start()
        stage = f"   {self._deploy_stage_label()}" if self._deploy_stage_label() else ""
        self._set_status("deploy", f"监控中 ...{stage}")
        return True

    def _stop_deploy_poll(self) -> bool:
        """Stop deploy polling without ever destroying a running QThread."""
        api = getattr(self, "_websocket_api", None)
        if api is not None:
            api.invalidate_domains(("deploy", "stage"), "source_stopped")
        worker = self._deploy_poll
        if worker is not None:
            worker.requestInterruption()
            try:
                worker.reader.close()
            except Exception:
                pass
            if worker.isRunning():
                self._set_status("deploy", "正在等待上一轮部署读取停止 ...")
                QTimer.singleShot(
                    250, lambda w=worker: self._finish_deploy_poll_stop(w)
                )
                return False
            self._finish_deploy_poll_stop(worker)
        return True

    def _finish_deploy_poll_stop(self, worker: DeployPollWorker | None = None) -> None:
        worker = worker or self._deploy_poll
        if worker is None:
            return
        if getattr(worker, "_lifecycle_released", False):
            return
        if worker.isRunning():
            QTimer.singleShot(250, lambda w=worker: self._finish_deploy_poll_stop(w))
            return
        worker.wait(0)
        worker._lifecycle_released = True
        if self._deploy_poll is worker:
            self._deploy_poll = None
            if self.status["deploy"] in (
                "正在等待上一轮部署读取停止 ...",
                "正在等待部署读取停止 ...",
                "上一轮部署读取仍在停止，请稍后重试",
                "上一轮部署读取仍在停止，未启动新的监控",
            ):
                self._set_status("deploy", "已停止")
        worker.deleteLater()
        if self._closing:
            self._schedule_close_retry()

    def _on_deploy_stop(self) -> None:
        self._cache_current_deploy()
        stopped = self._stop_deploy_poll()
        if self._deploy_reader is not None:
            self._set_status(
                "deploy", "已停止" if stopped else "正在等待部署读取停止 ..."
            )

    def _on_deploy_snapshot_from_worker(
        self, worker: DeployPollWorker, events: list, battle: dict, chain_ok: bool
    ) -> None:
        if getattr(worker, "_source_epoch", 0) != getattr(self, "_source_epoch", 0):
            return
        generation = battle.get("policy_generation")
        if (
            generation is not None
            and generation != self._field_policy.snapshot().generation
        ):
            return
        if (
            self._deploy_poll is worker
            and (not self._closing)
            and (not worker.isInterruptionRequested())
        ):
            self._on_deploy_snapshot(events, battle, chain_ok)

    def _on_deploy_snapshot(self, events: list, battle: dict, chain_ok: bool) -> None:
        static = battle.get("static_payload")
        if isinstance(static, dict):
            static_generation = battle.get("policy_generation")
            self._deploy_stage_info = static.get("stage") or {}
            self._deploy_squad = static.get("squad") or []
            self._deploy_journal = self._attach_deploy_frames(
                static.get("journal") or [], []
            )
            self._deploy_stage = self._deploy_stage_info.get("stageId") or ""
            self._deploy_static_generation = static_generation
            if battle.get("journal_mode") and chain_ok:
                self._deploy_events = self._attach_deploy_frames(
                    events, self._deploy_events
                )
                self._cache_current_deploy(battle)
                self._set_status(
                    "deploy",
                    f"代理作战序列 {len(self._deploy_journal)} 条（本轮策略已核对）",
                )
                return
        if battle.get("collection_state") == "unavailable" and chain_ok:
            self._set_status("deploy", "本轮操作记录不可用，等待重新读取")
            api = getattr(self, "_websocket_api", None)
            if api is not None:
                api.publish_deploy([], {}, [], [], metadata=battle)
            return
        if not chain_ok:
            self._cache_current_deploy(final_reason="address_invalid")
            self._stop_deploy_poll()
            self._set_status(
                "deploy", "地址链失效 (关卡已结束?)，已保留本局最终缓存，可继续导出"
            )
            return
        if battle:
            stage = (
                f"   {self._deploy_stage_label()}" if self._deploy_stage_label() else ""
            )
            self._set_status(
                "deploy",
                f"监控中{stage}   战斗时间 {battle.get('playTime', 0.0):.1f}s   {battle.get('stateName', '')}   x{battle.get('speedLevel', '?')}",
            )
        if len(events) < self._deploy_seen:
            self._deploy_seen = 0
            previous = []
        else:
            previous = self._deploy_events
        events = self._attach_deploy_frames(events, previous)
        self._deploy_events = events
        self._cache_current_deploy(battle)
        new = events[self._deploy_seen :]
        if new:
            self._deploy_seen = len(events)

    @staticmethod
    def _deploy_event_key(ev: dict) -> tuple:
        return (
            ev.get("timestamp"),
            ev.get("uniqueId"),
            ev.get("op"),
            ev.get("direction"),
            ev.get("gridRow"),
            ev.get("gridCol"),
            ev.get("extraInfo"),
        )

    def _attach_deploy_frames(self, events: list, previous: list) -> list:
        """用主计时器的有界时间-帧缓存给事件补帧，并沿用已经确认的结果。"""
        unresolved = []
        for i, ev in enumerate(events):
            old = previous[i] if i < len(previous) else None
            if (
                old
                and self._deploy_event_key(old) == self._deploy_event_key(ev)
                and (old.get("frame") is not None)
            ):
                for key in (
                    "frame",
                    "frameSource",
                    "frameSampleTime",
                    "frameTimeDelta",
                ):
                    if key in old:
                        ev[key] = old[key]
                continue
            unresolved.append((ev, ev.get("timestamp")))
        matches = self._provider.get_frames_for_game_times(
            [timestamp for _ev, timestamp in unresolved]
        )
        for (ev, _timestamp), match in zip(unresolved, matches):
            if match is None:
                ev["frame"] = None
                continue
            ev["frame"] = match["frame"]
            ev["frameSource"] = match["source"]
            ev["frameSampleTime"] = match["sampleTime"]
            ev["frameTimeDelta"] = match["timeDelta"]
        return events

    @staticmethod
    def _deploy_pos_label(ev: dict) -> str:
        """主坐标：(列,行)，与敌我信息坐标显示一致，例如 gridRow=5,gridCol=8 -> (8,5)。"""
        try:
            row = int(ev.get("gridRow"))
            col = int(ev.get("gridCol"))
        except (TypeError, ValueError):
            return ""
        return f"({col},{row})"

    @staticmethod
    def _deploy_pos_label_legacy(ev: dict) -> str:
        """兼容旧记谱：gridRow 0=A，gridCol 0=1，例如 (5,8) -> F9。"""
        try:
            row = int(ev.get("gridRow"))
            col = int(ev.get("gridCol"))
        except (TypeError, ValueError):
            return ""
        if not (0 <= row < 26 and col >= 0):
            return ""
        return f"{chr(ord('A') + row)}{col + 1}"

    def _cache_current_deploy(
        self, battle: dict | None = None, final_reason: str = ""
    ) -> None:
        self._battle_cache.observe_deploy(
            self._deploy_events,
            battle,
            self._deploy_stage_info,
            self._deploy_journal,
            self._deploy_squad,
        )
        if final_reason:
            self._battle_cache.finalize(final_reason)
        api = getattr(self, "_websocket_api", None)
        if api is not None:
            api.publish_deploy(
                self._deploy_events,
                self._deploy_stage_info,
                self._deploy_squad,
                self._deploy_journal,
                metadata=battle,
            )

    def _build_deploy_export_payload(
        self, events: list, stage_info: dict | None = None
    ) -> dict:
        stage_info = stage_info or self._deploy_stage_info
        actions = []
        for ev in events:
            action = {
                "action_type": DEPLOY_OP_CN.get(ev.get("op"), ev.get("opName", "")),
                "frame": int(ev["frame"]) if ev.get("frame") is not None else None,
                "oper": ev.get("charName") or ev.get("charId") or "",
                "pos": self._deploy_pos_label(ev),
                "pos_legacy": self._deploy_pos_label_legacy(ev),
            }
            if ev.get("op") == 0 and ev.get("direction") in DEPLOY_DIR_CN:
                direction = DEPLOY_DIR_CN[ev["direction"]]
                if direction != "-":
                    action["direction"] = direction
            actions.append(action)
        return {
            "settings": {
                "map_code": stage_info.get("code", ""),
                "map_name": stage_info.get("name", ""),
            },
            "actions": actions,
        }
