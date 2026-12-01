"""EngineRuntime orchestration, independent of native window controls."""

from __future__ import annotations

from ..errors import BY_CODE
from ..models.character import CHARACTER_COLUMN_DEFS
from ..models.enemy import ENEMY_COLUMN_DEFS
from ..services.websocket_api import WebSocketApi
from ..version import VERSION
from .common import _tlog
import math
import time


class EngineRuntime:

    def _start_websocket_api(self) -> None:
        """按已加载的持久化开关创建本机 WebSocket 服务。"""
        enabled = bool(
            self._custom_options.get("websocket_api", "enabled")
        )
        self._websocket_api = WebSocketApi(
            enabled=enabled,
            app_version=VERSION,
            status_listener=self.websocketServiceStatus.emit,
            policy_provider=self._field_policy.snapshot,
        )
        self._publish_garrison()
        self._websocket_api.start_if_enabled()

    def _sync_garrison_device(self) -> None:
        options = self._custom_options.get("capture_engines") or {}
        pc = options.get("garrison_pc_only") is True
        self._pc_check.set_enabled(pc and not self._closing)
        tool = self._protocol_tool()
        host = pc or tool == "safe"
        enabled = self._garrison_enabled and not self._closing
        target = None
        if enabled and not host:
            memory = self._enemy_reader.mc
            memory.resume_adb_discovery()
            target = (memory.adb_path, memory.adb_serial)
        route = (enabled, tool, pc, target)
        if route != self._garrison_notice_target:
            self._garrison_notice_timer.stop()
            self._garrison_lifecycle.reset()
            self._error_notices.reset()
            self._protocol_crash_visible = False
            self._garrison_notice_target = route
        selected = self._host_garrison if host else self._device_garrison
        switched = selected is not self._garrison
        if switched:
            self._garrison.configure(None)
            self._garrison.take_pending_snapshot()
            self._garrison = selected
        if host:
            selected.configure((tool == "safe", pc) if enabled else None)
        else:
            selected.enable_protocol(enabled, tool=tool)
            selected.configure(target)
        if switched:
            self._on_garrison_snapshot_changed()

    def _refresh_garrison_notice(self, snapshot: dict | None = None) -> None:
        if self._closing or not self._garrison_enabled:
            self._garrison_notice_timer.stop()
            return
        if snapshot is None:
            snapshot = self._garrison.snapshot()
        protocol, owner = self._garrison.protocol.lifecycle_status()
        lifecycle = self._garrison_lifecycle
        now = time.monotonic()
        notice = lifecycle.observe(snapshot, protocol, owner, now=now)
        timer = self._garrison_notice_timer
        if lifecycle.deadline is None:
            timer.stop()
        else:
            timer.start(max(1, math.ceil((lifecycle.deadline - now) * 1000)))
        meta = snapshot.get("meta") or {}
        code = meta.get("code")
        catalog_error = BY_CODE.get(code) if not lifecycle.owns_error(meta) else None
        protocol_crash = (
            protocol == "worker_failed"
            and (not lifecycle.manual_selection(meta))
            and (not (catalog_error and catalog_error.severity == "error"))
        )
        if catalog_error and (not protocol_crash):
            self._error_notices.notify(code, identify=code == "ADB.ROOT_MISSING")
        if notice is not None:
            if notice.semantic == 'success':
                self._error_notices.reset()
            self._toast.show(
                notice.text,
                level=notice.level,
                semantic=notice.semantic,
                title=notice.title,
                key="garrison-engine",
            )
        if protocol_crash and (not self._protocol_crash_visible):
            self._protocol_errors.notify("ENGINE.WORKER_CRASH_LOOP")
        self._protocol_crash_visible = protocol_crash

    def _publish_garrison(self) -> None:
        api = self._websocket_api
        if api is not None:
            api.publish_garrison(self._garrison.snapshot())

    def _on_garrison_snapshot_changed(self) -> None:
        snapshot = self._garrison.take_pending_snapshot()
        api = self._websocket_api
        if api is not None:
            api.publish_garrison(snapshot)
        self._refresh_garrison_notice(snapshot)
        meta = snapshot.get("meta") or {}
        code = meta.get("code")
        state = (
            snapshot.get("captureSessionId"),
            snapshot.get("status"),
            meta.get("collectionState"),
            code,
            meta.get("reason"),
        )
        if self._diagnostic_logger is not None and state != self._last_garrison_state:
            self._last_garrison_state = state
            spec = BY_CODE.get(code)
            self._diagnostic_logger.emit(
                (
                    "warn"
                    if code and (spec is None or spec.severity != "info")
                    else "info"
                ),
                "garrison.state",
                f"卫戍状态 {meta.get('collectionState')}",
                code=code,
                state=meta.get("collectionState"),
                reason=meta.get("reason"),
            )

    def _protocol_tool(self) -> str:
        """auto 优先使用包内 tcpdump，builtin 使用内置抓包器，safe 使用本机 Npcap。"""
        value = (self._custom_options.get("capture_engines") or {}).get(
            "protocol_tool", "auto"
        )
        return value if value in ("auto", "builtin", "safe") else "auto"

    def _set_protocol_tool(self, tool: str) -> None:
        if tool not in ("auto", "builtin", "safe"):
            raise ValueError("不支持的抓包方式")
        self._custom_options.set("capture_engines", "protocol_tool", tool)
        self._sync_garrison_device()

    def _set_engine_enabled(self, engine, enabled) -> None:
        if engine == "garrison":
            self._garrison_enabled = enabled
            self._sync_garrison_device()
            return
        if enabled == self._general_enabled:
            return
        self._general_enabled = enabled
        if enabled:
            self._enemy_reader.mc.resume_adb_discovery()
            self._start_auto_addressing_if_checked()
            return
        self._suspend_general_capture()

    def _suspend_general_capture(self) -> None:
        self._source_epoch += 1
        self._operations_history.end('general')
        self._webui_runtime_snapshot = {}
        self._auto_refresh_wait_gen += 1
        self._stage_reset_wait_gen += 1
        self._guest_addressing_gen += 1
        self._guest_addressing_active = False
        self._abort_auto_refresh("通用引擎已关闭")
        for kind in ("guest", "deploy", "enemy", "rng"):
            self._request_scan_worker_stop(kind)
        self._stop_enemy_poll()
        self._on_deploy_stop()
        self._on_rng_stop()
        clock, self._guest_clock = (self._guest_clock, None)
        if clock is not None:
            clock.close()
        self._provider.clear_guest()
        if self._websocket_api is not None:
            self._websocket_api.invalidate_domains(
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
                "general_engine_disabled",
            )

    def _on_field_policy_changed(self, policy) -> None:
        """Synchronize projections; workers apply collection at their next boundary."""
        history = getattr(self, "_departure_history", None)
        if history is not None:
            history.discard_disabled(policy)
        if self._websocket_api is not None:
            self._websocket_api.policy_changed()
        for domain, definitions, attr in (
            ("enemy", ENEMY_COLUMN_DEFS, "_enemy_visible_cols"),
            ("character", CHARACTER_COLUMN_DEFS, "_character_visible_cols"),
        ):
            setattr(
                self,
                attr,
                {
                    col["key"]
                    for col in definitions
                    if col["key"] in ("row", "detail")
                    or policy.enabled(f"{domain}.{col['key']}", "display")
                },
            )
        self._enemy_precise_position_enabled = policy.enabled("enemy.precise_pos")
        if self._enemy_poll is None:
            self._enemy_reader.set_capture_policy(policy)
            self._character_reader.set_capture_policy(policy)
        self._webui_runtime_snapshot = {}
        self._provider.set_capture_policy(policy)
        if self._deploy_reader is not None:
            self._deploy_reader.set_capture_policy(policy)
        if self._rng_svc is not None:
            self._rng_svc.set_capture_policy(policy)

    def open_webui(self, port=8768, *, open_browser=True) -> str:
        """Start the local Web UI lazily, keeping game workers on their owner threads."""
        import webbrowser
        from app.services.webui_runtime import WebUiRuntime

        if isinstance(port, bool):
            port = 8768
        if self._webui is None:
            self._webui = WebUiRuntime(self, port=port)
        url = self._webui.start()
        if open_browser:
            webbrowser.open(url)
        return url

    def _shared_detail_requests(self):
        """Merge bounded web selections with WS demand; no game IO here."""
        api = self._websocket_api
        result = api.detail_requests() if api is not None else {}
        webui = self._webui
        local = webui.detail_requests() if webui is not None else {}
        for topic, request in local.items():
            external = result.get(topic, {})
            result[topic] = {
                "rateHz": max(float(external.get("rateHz", 0)), request["rateHz"]),
                "scopeAll": bool(external.get("scopeAll")),
                "ids": set(external.get("ids", ())) | request["ids"],
            }
        return result

    def _on_websocket_api_toggled(self, checked: bool) -> None:
        self._custom_options.set("websocket_api", "enabled", bool(checked))
        if self._websocket_api is not None:
            if checked and self._toast is not None:
                self._toast.show(
                    "正在启动本机 WebSocket 服务…", level="info", semantic="info"
                )
            self._websocket_api.set_enabled(bool(checked))

    def _on_websocket_service_status(self, status: dict) -> None:
        """在 Qt 主线程把服务生命周期状态显示为现有的气泡提示。"""
        if self._closing or self._toast is None:
            return
        enabled = bool(status.get("enabled"))
        port = int(status.get("port") or 0)
        error = str(status.get("error") or "")
        key = (enabled, port, error)
        if key == self._ws_toast_state:
            return
        self._ws_toast_state = key
        if not enabled:
            self._toast.show("本机 WebSocket 服务已关闭", level="info", semantic="info")
        elif error:
            _tlog("WebSocket 服务启动失败:", error)
            self._toast.show("WS 服务启动失败", level="error", semantic="error")
        elif port:
            self._toast.show(
                f"本机 WebSocket 服务已启动：ws://127.0.0.1:{port}",
                level="info",
                semantic="success",
            )
