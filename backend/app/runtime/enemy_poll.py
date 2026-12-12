"""Sampling and location workers extracted intact from the desktop controller."""

from __future__ import annotations
from core.emulator.enemy_health import EnemyReader

from ..contracts import reject_unverified_counter
from ..field_policy import FIELDS_BY_DOMAIN
from ..services.departure_history import DepartureHistory
from .common import ENEMY_POLL_SEC
from .common import _tlog
from PySide6.QtCore import QThread
from PySide6.QtCore import Signal
from core.emulator.character_status import CharacterReader
from core.emulator.enemy_health import game_structs as enemy_gs
from core.emulator.enemy_health.frame_metrics import CaptureRate
from core.emulator.enemy_health.frame_metrics import EffectiveFrameMetrics
from core.emulator.stage_global_state import StageGlobalReader
import ctypes
import json
import sys
import threading
import time


from .enemy_details import EnemyDetailSampling


class EnemyPollWorker(QThread, EnemyDetailSampling):
    """后台线程: 常驻通道准实时轮询敌人数据"""

    snapshot = Signal(dict)

    def __init__(
        self,
        reader: EnemyReader,
        character_reader: CharacterReader | None = None,
        interval: float = ENEMY_POLL_SEC,
        detail_request_provider=None,
        policy_provider=None,
        latest_frame_provider=None,
    ) -> None:
        super().__init__()
        self.reader = reader
        self.character_reader = character_reader
        self.interval = interval
        self._detail_lock = threading.Lock()
        # EnemyReader 与 CharacterReader 共用详情 TCP 通道，详情请求必须串行化。
        self._shared_detail_io_lock = threading.Lock()
        self._detail_addr = 0
        self._detail_due = 0.0
        self._detail_heavy_cache = None
        self._detail_loading = False
        self._detail_error = ""
        self._character_detail_lock = threading.Lock()
        self._character_detail_addr = 0
        self._character_detail_due = 0.0
        self._character_detail_cache = None
        self._character_detail_loading = False
        self._character_detail_error = ""
        # 外部完整详情由单一共享任务读取，全部客户端复用同一缓存。
        self._detail_request_provider = detail_request_provider
        self._policy_provider = policy_provider
        self._latest_frame_provider = latest_frame_provider
        # Android 2.7.81 membership/ownership was verified on an active wave
        # across progressing frames (2026-10-13). Keep all per-sample guards;
        # this is not permission to accept an arbitrary nonzero coroutine.
        self._stage_global_reader = getattr(reader, "_stage_global_source", None)
        if self._stage_global_reader is None:
            self._stage_global_reader = StageGlobalReader(
                reader, lifecycle_verified=True
            )
        self._active_policy = None
        self._capture_signature = None
        self._require_character_metrics = character_reader is not None
        self._external_detail_lock = threading.Lock()
        self._external_detail_due = 0.0
        self._external_detail_loading = False
        self._external_enemy_details: dict[int, object] = {}
        self._external_character_details: dict[int, object] = {}
        self._external_detail_error = ""
        self._external_detail_error_context = None
        self._external_detail_request_signature = None
        self._external_detail_target_identities = None
        self._external_detail_revision = 0
        self.track_unattributed_damage = False
        self._snapshot_lock = threading.Lock()
        self._latest_snapshot = None
        self._snapshot_signal_pending = False
        self._dropped_ui_snapshots = 0
        self._last_complete_snapshot = None
        self._sample_window_started = time.perf_counter()
        self._sample_window_count = 0
        self._sample_hz = 0.0
        self._deadline_misses = 0
        self._effective_frames = EffectiveFrameMetrics()
        self._capture_rate = CaptureRate()
        self.record_operations = None

    def take_latest_snapshot(self):
        """GUI 只取最新帧；忙碌期间产生的旧帧不会在 Qt 队列中堆积。"""
        with self._snapshot_lock:
            snap = self._latest_snapshot
            self._latest_snapshot = None
            self._snapshot_signal_pending = False
            return snap

    def take_last_complete_snapshot(self):
        """返回采样线程见过的最后一份 PLAYING 完整帧。"""
        with self._snapshot_lock:
            return self._last_complete_snapshot

    def _publish_snapshot(self, snap: dict) -> None:
        should_emit = False
        with self._snapshot_lock:
            if (
                snap.get("ok")
                and snap.get("state")
                in (enemy_gs.BattleState.INITED, enemy_gs.BattleState.PLAYING)
                and snap.get("frame_consistent", True)
            ):
                self._last_complete_snapshot = snap
            if self._snapshot_signal_pending:
                self._dropped_ui_snapshots += 1
            else:
                self._snapshot_signal_pending = True
                should_emit = True
            snap["dropped_ui_snapshots"] = self._dropped_ui_snapshots
            self._latest_snapshot = snap
        if should_emit:
            # 信号参数仅用于唤醒 GUI；槽函数会从双缓冲区取最新快照。
            self.snapshot.emit(snap)

    def set_track_unattributed_damage(self, enabled: bool) -> None:
        self.track_unattributed_damage = bool(enabled)

    def _collect_complete_snapshot(self) -> dict:
        policy = self._policy_provider() if self._policy_provider is not None else None
        channel = getattr(self.reader, "_chan", None)
        if policy is not None:
            # A policy is fixed for the complete enemy+character frame. Invalidate
            # before executing the old device plan, not after disabled reads occur.
            collected_ids = policy.collected_ids
            if self._capture_signature != collected_ids:
                if channel is not None and hasattr(channel, "clear_frame_prefetch"):
                    channel.clear_frame_prefetch()
                self._stage_global_reader.clear_capture_plan()
                self._capture_signature = collected_ids
                self._require_character_metrics = any(
                    spec.id in collected_ids for spec in FIELDS_BY_DOMAIN["character"]
                )
                with self._detail_lock:
                    self._detail_heavy_cache = None
                with self._character_detail_lock:
                    self._character_detail_cache = None
                with self._external_detail_lock:
                    self._external_enemy_details.clear()
                    self._external_character_details.clear()
                    self._external_detail_revision += 1
            self._active_policy = policy
            self.reader.set_capture_policy(policy)
            if self.character_reader is not None:
                self.character_reader.set_capture_policy(policy)
            self.track_unattributed_damage = policy.enabled(
                "character.unattributed_damage"
            )
        sampled_at = time.time()
        # Slow discovery belongs exclusively to EnemyScanWorker.
        guard_addr = 0
        if channel is not None and hasattr(channel, "configure_frame_guard"):
            guard_addr = 0
            if getattr(self.reader, "_bc_static_fields", 0):
                guard_addr = (
                    self.reader._bc_static_fields
                    + enemy_gs.BattleControllerStaticFields.FIXED_FRAME_COUNT
                )
            channel.configure_frame_guard(guard_addr, 4, 3)
        try:
            # Warm plans queue a separate guarded domain in the core request.
            # Cold plans read independently; neither path shares validity.
            self._stage_global_reader.begin_optional(guard_addr)
        except Exception:
            # Optional initialization/topology failure never prevents core read.
            pass
        optional_memory = getattr(self._stage_global_reader, "memory", None)
        if channel is not None and hasattr(channel, "begin_frame_prefetch"):
            try:
                channel.begin_frame_prefetch()
            except Exception:
                # 与普通 batch_read 一致，由 poll_fast 报告 memsrv v5 错误。
                pass
        core_initial = (
            channel.device_frame_guard()
            if channel is not None and hasattr(channel, "device_frame_guard")
            else {}
        )
        optional_guard = getattr(optional_memory, "guard", {})
        optional_initial = (
            dict(optional_guard) if isinstance(optional_guard, dict) else {}
        )
        try:
            snap = self.reader.poll_fast()
        except Exception as e:
            snap = {
                "ok": False,
                "state": -1,
                "speed_level": -1,
                "time_scale": 0.0,
                "play_time": 0.0,
                "enemies": [],
                "msg": f"轮询出错: {e}",
                "strict_60hz": False,
            }
        frame_start = snap.get("fixed_frame")
        snap["origin_time_scale"] = snap.get("time_scale")
        if self.isInterruptionRequested():
            return snap
        if self.character_reader is not None:
            try:
                char_snap = self.character_reader.poll_fast(
                    snap.get("enemies"), self.track_unattributed_damage
                )
            except Exception as e:
                char_snap = {
                    "ok": False,
                    "characters": [],
                    "msg": f"干员轮询出错: {e}",
                    "frame_ms": 0.0,
                }
            snap["character_ok"] = bool(char_snap.get("ok"))
            snap["characters"] = list(char_snap.get("characters", ()))
            snap["global_damage_summary"] = char_snap.get("global_damage_summary")
            snap["character_msg"] = char_snap.get("msg", "")
            snap["character_frame_ms"] = char_snap.get("frame_ms", 0.0)

        try:
            runtime = self._stage_global_reader.sample_runtime(policy)
        except Exception:
            runtime = {}
        snap["_stage_runtime"] = runtime
        snap["pause_keys_active"] = runtime.get("isPaused")
        snap["time_scale"] = runtime.get("timeScale")

        if self.isInterruptionRequested():
            return snap
        # v5 在设备内围绕整份常驻读取计划检查逻辑帧并原地重试，不再为帧尾
        # 守卫额外进行一次主机↔模拟器往返。
        guard = (
            channel.device_frame_guard()
            if channel is not None and hasattr(channel, "device_frame_guard")
            else {}
        )
        if not guard.get("attempts"):
            # 首帧尚未上传设备计划；只在这一次保留主机端守卫。稳定帧以及
            # 拓扑变更后的重试均由设备内守卫覆盖。
            try:
                host_guard = self.reader.read_frame_guard_fast()
                guard = {
                    "attempts": 1,
                    "start": frame_start,
                    "end": host_guard.get("frame"),
                    "complete": (
                        frame_start is not None
                        and frame_start == host_guard.get("frame")
                    ),
                }
                if isinstance(host_guard.get("play_time"), (int, float)):
                    snap["play_time"] = host_guard["play_time"]
            except Exception as exc:
                snap["frame_guard_error"] = f"{type(exc).__name__}: {exc}"
                guard = {
                    "attempts": 1,
                    "start": frame_start,
                    "end": None,
                    "complete": False,
                }
        frame_end = guard.get("end")
        # Saved m_originTimeScale is not the current Unity engine multiplier.
        # Pause keys and native multiplier are independently read in this batch.
        paused = snap.get("pause_keys_active")
        if not isinstance(paused, bool):
            paused = None
        snap["frame_start"] = frame_start
        snap["frame_end"] = frame_end
        snap["device_frame_attempts"] = int(guard.get("attempts", 0) or 0)
        snap["frame_consistent"] = bool(
            guard.get("complete", False)
            and frame_start is not None
            and guard.get("start") == frame_start == frame_end
        )
        try:
            global_result, optional_consistent = (
                self._stage_global_reader.sample_optional(policy, snap, guard_addr)
            )
        except Exception as exc:
            global_result = {
                "values": {},
                "field_states": {},
                "runtime": {},
                "error": type(exc).__name__,
            }
            optional_consistent = False
        snap.pop("_stage_runtime", None)
        optional_guard = getattr(optional_memory, "guard", {})
        self._effective_frames.observe_guards(
            core_initial,
            guard,
            optional_initial,
            optional_guard if isinstance(optional_guard, dict) else {},
            frame_start,
        )
        snap["stage_global"] = global_result
        global_consistent = snap["frame_consistent"] and optional_consistent
        # These two fields are sampled by the core chain. A map/wave failure
        # cannot erase them or force their values through the optional guard.
        runtime_ids = {
            "stage_global.isPaused": "isPaused",
            "stage_global.timeScale": "timeScale",
        }
        for field_id, key in runtime_ids.items():
            enabled = policy is None or policy.enabled(field_id)
            value = runtime.get(key) if enabled else None
            global_result.setdefault("values", {})[field_id] = value
            global_result.setdefault("field_states", {})[field_id] = {
                "collectionState": (
                    "not_collected"
                    if not enabled
                    else "current" if value is not None else "unavailable"
                ),
                "reason": (
                    "not_collected"
                    if not enabled
                    else "" if value is not None else "read_failed"
                ),
            }
        snap["paused_snapshot"] = paused
        snap["pause_consistent"] = (
            bool(snap["frame_consistent"]) if isinstance(paused, bool) else None
        )
        snap["sampled_at"] = sampled_at
        snap["accepted_at"] = time.time()
        snap["policy_generation"] = policy.generation if policy is not None else None
        DepartureHistory.capture_identity(self.reader, snap)
        snap["_history_epoch"] = getattr(self, "_source_epoch", 0)
        latest_frame = (
            self._latest_frame_provider()
            if self._latest_frame_provider is not None
            else None
        )
        snap["latest_known_frame"] = latest_frame
        for field_id, record in global_result.get("field_states", {}).items():
            static = record.get("collectionState") == "static"
            record.update(
                generation=snap["policy_generation"],
                latestKnownFrame=latest_frame,
                acceptedFrame=frame_end,
            )
            if reject_unverified_counter(field_id, record):
                global_result.get("values", {})[field_id] = None
                continue
            record.setdefault("sourceFrame", frame_start)
            valid = (
                snap["frame_consistent"]
                if field_id in runtime_ids
                else global_consistent
            )
            if (
                not static
                and not valid
                and record.get("collectionState") != "not_collected"
            ):
                record.update(
                    collectionState="unavailable",
                    reason="inconsistent_capture",
                    code="CAPTURE.FRAME_INCONSISTENT",
                )
                global_result.get("values", {})[field_id] = None
        global_result["meta"] = {
            "runtimeFrame": frame_start,
            "latestKnownFrame": latest_frame,
            "frameConsistent": global_consistent,
            "sourceEpoch": snap["_history_epoch"],
            "sourceSessionId": getattr(self, "_publication_session_id", None),
        }
        if global_result["meta"]["sourceSessionId"] is None:
            global_result["meta"].pop("sourceSessionId")
        for entity in list(snap.get("enemies", ())) + list(snap.get("characters", ())):
            for record in getattr(entity, "field_states", {}).values():
                record["latestKnownFrame"] = latest_frame
                record["acceptedFrame"] = frame_end
        if not self.isInterruptionRequested():
            self._append_detail(snap)
            self._append_character_detail(snap)
            self._append_external_details(snap)
        # 首帧进入 poll_fast 时通道可能刚刚创建，重新取一次以提交首帧计划。
        channel = getattr(self.reader, "_chan", channel)
        if channel is not None and hasattr(channel, "end_frame_prefetch"):
            channel.end_frame_prefetch()
        self._effective_frames.observe(
            snap, require_character=self.character_reader is not None
        )
        report = self._effective_frames.report()
        if report is not None:
            _tlog(
                "[effective-frame-metrics] " + json.dumps(report, separators=(",", ":"))
            )
        return snap

    def run(self) -> None:
        # Windows 默认睡眠粒度 15.6ms, 提到 1ms 才能睡出 <16ms 的轮询间隔
        winmm = (
            getattr(ctypes.windll, "winmm", None) if sys.platform == "win32" else None
        )
        # Qt 主线程一次批量更新表格时可能连续持有默认约 5ms 的 GIL；把切换
        # 粒度缩到 1ms，让采样线程能在同一逻辑帧内及时完成解析。此项只改变
        # Python 线程调度，不降低采样/显示频率，也不复用上一帧数据。
        old_switch_interval = sys.getswitchinterval()
        switch_interval_changed = old_switch_interval > 0.0015
        if switch_interval_changed:
            sys.setswitchinterval(0.001)
        if winmm:
            winmm.timeBeginPeriod(1)
        try:
            next_deadline = time.perf_counter()
            self._sample_window_started = next_deadline
            self._sample_window_count = 0
            while not self.isInterruptionRequested():
                t0 = time.perf_counter()
                channel = getattr(self.reader, "_chan", None)
                if channel is not None and hasattr(channel, "reset_frame_stats"):
                    channel.reset_frame_stats()

                snap = self._collect_complete_snapshot()
                if self.isInterruptionRequested():
                    break
                # 无论暂停还是运行中，起止逻辑帧不一致都说明本轮读取跨帧。
                # 最多立即重读三次；仍跨帧时不发布，GUI 保留上一份完整帧。
                # v5 在设备侧执行常驻计划并校验逻辑帧，通常一次即可完成。
                frame_retries = 0
                while (
                    not snap.get("frame_consistent")
                    and frame_retries < 3
                    and not self.isInterruptionRequested()
                ):
                    frame_retries += 1
                    snap = self._collect_complete_snapshot()
                if self.isInterruptionRequested():
                    break
                snap["frame_retries"] = frame_retries
                snap["pause_retries"] = (
                    frame_retries if snap.get("paused_snapshot") else 0
                )
                suppress_inconsistent_snapshot = not bool(snap.get("frame_consistent"))

                finished = time.perf_counter()
                loop_ms = (finished - t0) * 1000.0
                self._sample_window_count += 1
                elapsed = finished - self._sample_window_started
                if elapsed >= 1.0:
                    self._sample_hz = self._sample_window_count / elapsed
                    self._sample_window_started = finished
                    self._sample_window_count = 0

                channel = getattr(self.reader, "_chan", None)
                io_metrics = (
                    channel.frame_stats()
                    if channel is not None and hasattr(channel, "frame_stats")
                    else {}
                )
                snap["loop_ms"] = round(loop_ms, 2)
                snap["sample_hz"] = round(self._sample_hz, 2)
                snap["deadline_misses"] = self._deadline_misses
                snap["io_metrics"] = io_metrics
                snap["capture_metrics"] = self._capture_rate.observe(
                    snap,
                    require_character=self._require_character_metrics,
                    started=t0,
                    finished=finished,
                    on_report=self.record_operations,
                )
                snap["full_60hz"] = bool(
                    snap.get("strict_60hz")
                    and self._sample_hz >= 59.0
                    and snap.get("frame_consistent")
                    and snap.get("pause_consistent", True)
                    and (self.character_reader is None or snap.get("character_ok"))
                )
                if not suppress_inconsistent_snapshot:
                    self._publish_snapshot(snap)
                else:
                    # 路径列具有更严格的 fail-closed 契约：跨帧失败不能让 UI
                    # 和 WebSocket 继续展示上一帧路线。发布一个仅用于失效提示
                    # 的快照；其余表格数据仍由主线程保留最后一份完整帧。
                    self._publish_snapshot(
                        {
                            **snap,
                            "ok": False,
                            "character_ok": False,
                            "pathing_invalidated": True,
                            "msg": "路径同帧校验未通过，正在同步重试",
                        }
                    )

                next_deadline += self.interval
                remaining = next_deadline - time.perf_counter()
                if remaining > 0:
                    self.msleep(max(1, int(remaining * 1000)))
                else:
                    self._deadline_misses += 1
                    # 不补发已经错过的历史帧；从当前时刻重新建立 60Hz 截止线。
                    next_deadline = time.perf_counter()
        finally:
            self._capture_rate.interrupt(self.record_operations)
            if winmm:
                winmm.timeEndPeriod(1)
            if (
                switch_interval_changed
                and abs(sys.getswitchinterval() - 0.001) < 0.0001
            ):
                sys.setswitchinterval(old_switch_interval)
