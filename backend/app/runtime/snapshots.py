"""SnapshotRuntime orchestration, independent of native window controls."""

from __future__ import annotations

from .common import ENEMY_STATE_NAMES
from .common import TEST_BUILD
from .common import _format_enemy_read_mode
from .common import _tlog
from .common import fail_closed_mismatched_enemy_pathing
from core.emulator.enemy_health import game_structs as enemy_gs
from tools.runtime_log import StateLog
from tools.runtime_log import report_poll_snapshot
import time


class SnapshotRuntime:

    def _on_enemy_snapshot(self, snap: dict) -> None:
        try:
            return self._runtime_profiler.call(
                "qt_snapshot", lambda: self._apply_enemy_snapshot(snap)
            )
        finally:
            self._runtime_profiler.report(_tlog)

    def _apply_enemy_snapshot(self, snap: dict) -> None:
        generation = snap.get("policy_generation")
        if (
            generation is not None
            and generation != self._field_policy.snapshot().generation
        ):
            return
        self._webui_runtime_snapshot = snap
        if TEST_BUILD:
            if not hasattr(self, "_snapshot_state_log"):
                self._snapshot_state_log = StateLog()
            report_poll_snapshot(self._snapshot_state_log, _tlog, snap)
        fail_closed_mismatched_enemy_pathing(snap)
        self._departure_history.observe(snap, self._field_policy.snapshot())
        now = time.time()
        api = getattr(self, "_websocket_api", None)
        if api is not None:
            self._runtime_profiler.call(
                "publish_runtime", lambda: api.publish_runtime(snap)
            )
            self._runtime_profiler.call(
                "publish_global", lambda: api.publish_stage_global(snap)
            )
        self._battle_cache.observe_runtime(snap, self._deploy_stage_info)
        if (
            snap.get("ok")
            and snap.get("state") == enemy_gs.BattleState.PLAYING
            and (not self._battle_cache.has_stage_export())
        ):
            self._cache_stage_export()
        if snap.get("state") == enemy_gs.BattleState.FINISHED:
            self._cache_current_deploy(
                {
                    "state": enemy_gs.BattleState.FINISHED,
                    "stateName": "已结束",
                    "playTime": snap.get("play_time", 0.0),
                    "speedLevel": snap.get("speed_level", -1),
                }
            )
            self._cache_rng_from_service()
        elif not snap.get("ok") and self._battle_cache.has_data():
            self._battle_cache.finalize("address_invalid")
        st = ENEMY_STATE_NAMES.get(snap["state"], "?") if snap["state"] >= 0 else "-"
        spd = (
            enemy_gs.SpeedLevel.NAMES.get(snap["speed_level"], "?")
            if snap["speed_level"] >= 0
            else "-"
        )
        t = int(snap["play_time"])
        if now - self._frame_ts >= 0.5:
            self._frame_ts = now
            io = snap.get("io_metrics") or {}
            hz = float(snap.get("sample_hz", 0.0) or 0.0)
            hz_text = f"{hz:.1f}Hz" if hz else ""
            loop_text = (
                f"{float(snap.get('loop_ms', 0.0)):.1f}ms/完整帧"
                if snap.get("loop_ms") is not None
                else ""
            )
            io_text = f"{io.get('batches', 0)}批/{io.get('requests', 0)}读 I/O {float(io.get('io_ms', 0.0)):.1f}ms"
            dropped = int(snap.get("dropped_ui_snapshots", 0) or 0)
            drop_text = f" UI丢旧帧{dropped}" if dropped else ""
            consistency = (
                " 暂停帧一致"
                if snap.get("paused_snapshot") and snap.get("pause_consistent")
                else ""
            )
            guarantee = (
                "60Hz校准中"
                if not hz
                else "完整60Hz" if snap.get("full_60hz") else "未达完整60Hz"
            )
            self._frame_txt = f"   {guarantee} {hz_text} {loop_text} {io_text}{drop_text}{consistency}"
        on_field = snap.get(
            "on_field_count",
            sum(
                (
                    getattr(enemy, "lifecycle", "active") == "active"
                    for enemy in snap["enemies"]
                )
            ),
        )
        planned = snap.get("planned_count", 0)
        total_text = f"场上敌人: {on_field}"
        if planned:
            total_text += f" / 预定: {planned}"
        read_mode = _format_enemy_read_mode(snap)
        scale = snap.get("time_scale")
        scale_text = f"{scale:g}" if isinstance(scale, (int, float)) else "未知"
        precise_text = "精确坐标:关闭"
        if self._enemy_precise_position_enabled:
            current_enemies = [
                enemy
                for enemy in snap["enemies"]
                if getattr(enemy, "lifecycle", "active") == "active"
            ]
            precise_count = sum(
                (
                    bool(getattr(enemy, "precise_pos_valid", False))
                    for enemy in current_enemies
                )
            )
            precise_text = f"精确坐标:同步 {precise_count}/{len(current_enemies)}"
        text = (
            f"读取: {read_mode}   {precise_text}   状态: {st}   倍速: {spd} (x{scale_text})   战斗时间: {t // 60:02d}:{t % 60:02d}   {total_text}"
            + self._frame_txt
        )
        if snap.get("msg"):
            text += f"   ({snap['msg']})"
        if snap.get("ok"):
            self._set_status("enemy", text)
            self._enemy_last = list(snap["enemies"])
        else:
            self._set_status(
                "enemy", f"读取: {read_mode}   {snap.get('msg') or '数据链失效'}"
            )
            if snap.get("pathing_invalidated") or not snap.get(
                "frame_consistent", True
            ):
                self._invalidate_cached_pathing()
        characters = list(snap.get("characters", ()))
        history = snap.get("character_stats_history")
        if history is not None:
            self._character_stats_history = list(history)
        if snap.get("character_ok"):
            char_ms = float(snap.get("character_frame_ms", 0.0) or 0.0)
            if char_ms > 0:
                self._character_frame_ms_sum += char_ms
                self._character_frame_ms_count += 1
            if now - self._character_frame_status_ts >= 0.5:
                self._character_frame_status_ts = now
                real_characters = [
                    character
                    for character in characters
                    if not getattr(character, "is_global_damage_summary", False)
                ]
                ordinary = sum(
                    (not character.is_token for character in real_characters)
                )
                tokens = len(real_characters) - ordinary
                average_ms = (
                    self._character_frame_ms_sum / self._character_frame_ms_count
                    if self._character_frame_ms_count
                    else 0.0
                )
                self._character_frame_ms_sum = 0.0
                self._character_frame_ms_count = 0
                self._set_status(
                    "character",
                    f"实时监控中  干员 {ordinary} / 召唤物与装置 {tokens}"
                    + (f"  {average_ms:.1f}ms/帧" if average_ms else ""),
                )
            self._character_last = characters
        else:
            self._set_status(
                "character", snap.get("character_msg") or "干员容器暂不可读"
            )

    def _invalidate_cached_pathing(self) -> None:
        """A rejected frame must also retire the last displayed path's validity."""
        for enemy in self._enemy_last:
            if getattr(enemy, "lifecycle", "active") != "active":
                continue
            previous = getattr(enemy, "pathing", None)
            sample_frame = (
                previous.get("sample_frame", previous.get("sampleFrame"))
                if isinstance(previous, dict)
                else None
            )
            enemy.pathing = {
                "available": False,
                "sample_frame": sample_frame,
                "consistent": False,
                "path_identity_stable": False,
                "cursor_kind": None,
                "temporarily_diverted": False,
                "intent_end": None,
                "route": None,
                "next_waypoint": None,
                "next_checkpoint": None,
                "checkpoint_countdown": None,
                "reason": "frame_inconsistent",
                "historical": False,
            }
