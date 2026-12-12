"""RngRuntime orchestration, independent of native window controls."""

from __future__ import annotations

from ..models.notifications import OVERVIEW_TOAST_MODES
from .common import RNG_EXPORT_HISTORY_LEN
from .common import RNG_HISTORY_LEN
from .common import RNG_UI_MS
from .common import RngService
from .common import _tlog
from PySide6.QtCore import QTimer
import time
from .workers import RngScanWorker


class RngRuntime:

    def _on_rng_runtime_status(self, message: str) -> None:
        """主线程槽：显示已移交 RngService 的运行期状态。"""
        if (
            self._closing
            or self._rng_svc is None
            or getattr(self, "_rng_source_epoch", 0)
            != getattr(self, "_source_epoch", 0)
        ):
            return
        text = str(message).strip()
        if text:
            self._set_status("rng", text)

    def _on_rng_scan(self) -> None:
        if not self._general_enabled:
            return
        if RngService is None:
            if self._auto_refresh_step:
                self._abort_auto_refresh("RNG 模块缺失")
            elif self._toast is not None:
                self._toast.show(
                    "RNG 模块缺失，无法扫描", level="error", semantic="error", modes=OVERVIEW_TOAST_MODES
                )
            return
        if not self._ensure_adb():
            self._set_status("rng", "未选择 adb.exe, 取消扫描")
            if self._auto_refresh_step:
                self._abort_auto_refresh("未选择 adb.exe")
            return
        if self._scan_worker_pending("rng"):
            self._set_status("rng", "上一轮 RNG 扫描仍在结束，请稍后重试")
            if self._auto_refresh_step:
                self._abort_auto_refresh("上一轮 RNG 扫描仍在结束")
            return
        if not self._on_rng_stop():
            self._set_status("rng", "上一轮 RNG 服务仍在停止，请稍后重试")
            if self._auto_refresh_step:
                self._abort_auto_refresh("上一轮 RNG 服务仍在停止")
            return
        self._set_status("rng", "扫描定位中 ...")
        self._rng_worker = RngScanWorker(
            self._enemy_reader.mc.adb_path, self._enemy_reader.mc.adb_serial
        )
        self._rng_worker.log.connect(
            lambda m: self._set_status("rng", str(m).strip() or self.status["rng"])
        )
        self._connect_scan_worker("rng", self._rng_worker)
        self._rng_worker.start()

    def _on_rng_scan_done(self, svc, msg: str) -> None:
        if svc is None:
            self._set_status("rng", msg)
            if self._auto_refresh_step is None and self._toast is not None:
                self._toast.show(
                    f"RNG 定位失败：{msg}", level="error", semantic="error", modes=OVERVIEW_TOAST_MODES
                )
            self._on_auto_refresh_step_done("rng", False)
            return
        if self._rng_svc is not None:
            self._discard_scan_result("rng", (svc, ""))
            self._set_status("rng", "上一轮 RNG 服务尚未退出，已丢弃本次结果")
            self._on_auto_refresh_step_done("rng", False)
            return
        set_listener = getattr(svc, "set_status_listener", None)
        if callable(set_listener):
            set_listener(
                lambda message: (
                    self.rngRuntimeStatus.emit(str(message)),
                    _tlog("[RNG]", message),
                )
            )
        self._rng_svc = svc
        self._rng_source_epoch = getattr(self, "_source_epoch", 0)
        self._rng_service_stopping = False
        svc.set_capture_policy(self._field_policy.snapshot())
        svc.start()
        self._rng_timer.start(RNG_UI_MS)
        roles = {t.engine.get("role") for t in svc.trackers()}
        if {"imp", "trivial"} <= roles:
            self._set_status("rng", "监控中（战斗随机 + 表现随机）")
        else:
            self._set_status("rng", "监控中（部分随机引擎未定位）")
        if self._auto_refresh_step is None and self._toast is not None:
            self._toast.show("RNG 监控已启动", level="info", semantic="success", modes=OVERVIEW_TOAST_MODES)
        self._on_auto_refresh_step_done("rng", True)

    @staticmethod
    def _stop_rng_service_once(svc) -> bool:
        """Poll RngService shutdown without blocking the Qt event loop."""
        try:
            stopped = svc.stop(timeout=0)
        except TypeError:
            stopped = svc.stop()
        except Exception:
            return True
        return True if stopped is None else bool(stopped)

    def _on_rng_stop(self) -> bool:
        api = getattr(self, "_websocket_api", None)
        if api is not None:
            api.invalidate_domains(("rng",), "source_stopped")
        self._request_scan_worker_stop("rng")
        self._rng_timer.stop()
        svc = self._rng_svc
        service_stopped = True
        if svc is not None:
            if not self._rng_service_stopping:
                self._cache_rng_from_service(svc)
                set_listener = getattr(svc, "set_status_listener", None)
                if callable(set_listener):
                    set_listener(None)
            self._rng_service_stopping = True
            service_stopped = self._stop_rng_service_once(svc)
            if service_stopped and self._rng_svc is svc:
                self._rng_svc = None
                self._rng_service_stopping = False
            elif not service_stopped:
                QTimer.singleShot(250, lambda s=svc: self._finish_rng_service_stop(s))
        self._set_status(
            "rng", "已停止" if service_stopped else "正在等待 RNG 服务停止 ..."
        )
        return service_stopped

    def _finish_rng_service_stop(self, svc) -> None:
        if self._rng_svc is not svc or not self._rng_service_stopping:
            return
        if not self._stop_rng_service_once(svc):
            QTimer.singleShot(250, lambda s=svc: self._finish_rng_service_stop(s))
            return
        self._rng_svc = None
        self._rng_service_stopping = False
        self._set_status("rng", "已停止")
        if self._closing:
            self._schedule_close_retry()

    def _on_rng_tick(self) -> None:
        svc = self._rng_svc
        if svc is None or getattr(self, "_rng_source_epoch", 0) != getattr(
            self, "_source_epoch", 0
        ):
            return
        try:
            policy = self._field_policy.snapshot()
            svc.set_capture_policy(policy)
            snap = svc.snapshot(RNG_HISTORY_LEN, self._rng_predict_count)
            snap["latestKnownFrame"] = self._provider.peek_frame_count()
            snap["sampledAt"] = time.time()
        except Exception:
            return
        by_role = snap.get("by_role") or {}
        selected = snap.get("selected")
        if not by_role and selected is not None:
            by_role = {selected.get("role"): selected}
        self._battle_cache.observe_rng(by_role)
        api = getattr(self, "_websocket_api", None)
        if api is not None:
            api.publish_rng(snap)

    def build_rng_export(self, role: str) -> dict:
        """Build one role's export from a current source or its final battle cache."""
        from .common import _build_rng_export_payload

        if role not in {"imp", "trivial"}:
            raise ValueError("未知的随机数序列")
        if self._rng_svc is not None and self._rng_source_epoch == self._source_epoch:
            self._cache_rng_from_service()
        data = self._battle_cache.rng_role(role)
        if not data:
            raise ValueError("尚无该随机数序列的数据")
        return _build_rng_export_payload(role, data)

    def _cache_rng_from_service(self, svc=None) -> None:
        svc = svc or self._rng_svc
        if svc is None:
            return
        try:
            snap = svc.snapshot(RNG_EXPORT_HISTORY_LEN, self._rng_predict_count)
        except Exception as exc:
            _tlog(f"[本局缓存] RNG 最终快照失败，沿用上一份: {exc}")
            return
        by_role = snap.get("by_role") or {}
        selected = snap.get("selected")
        if not by_role and selected is not None:
            by_role = {selected.get("role"): selected}
        self._battle_cache.observe_rng(by_role)
