"""Own game capture and application lifetime independently of every frontend."""

from __future__ import annotations

from ..battle_session_cache import BattleSessionCache
from ..custom_options import CustomOptions
from ..field_policy import FIELD_REGISTRY
from ..field_policy import PolicyStore
from ..models.character import CHARACTER_COLUMN_DEFS
from ..models.character import default_character_precision
from ..models.character import load_character_columns
from ..models.enemy import ENEMY_COLUMN_DEFS
from ..models.enemy import default_precision_values
from ..models.enemy import load_visible_columns
from ..services.departure_history import DepartureHistory
from ..services.device_watch import EmulatorWatch
from ..services.error_notice import ErrorNotifier
from ..services.garrison_scene_notice import SceneNotice
from ..services.frontend_presentation import FrontendPresentation
from ..services.garrison_capture import GarrisonCapture
from ..services.garrison_host_capture import HostCapture
from ..services.garrison_host_source import HostSource
from ..services.operations_history import OperationsHistory
from ..services.garrison_capture import executable_path
from ..services.garrison_lifecycle import GarrisonLifecycle
from ..services.garrison_report_store import GarrisonReportStore
from ..services.timer_provider import TimerDataProvider
from ..models.notifications import OVERVIEW_TOAST_MODES, GARRISON_TOAST_MODES
from ..toast import ToastManager
from ..version import VERSION
from .common import RNG_PREDICT_LEN
from .common import RUNTIME_ROOT
from .common import SLOW_UI_MS
from .common import TEST_BUILD
from .common import _is_admin
from .common import _tlog
from PySide6.QtCore import QCoreApplication
from PySide6.QtCore import QObject
from ..storage.preference_migration import runtime_settings
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtCore import Signal
from concurrent.futures import ThreadPoolExecutor
from core.emulator.character_status import CharacterReader
from core.emulator.enemy_health import EnemyReader
from core.emulator.enemy_health.memcore import MemCore
from core.emulator.stage_global_state.profiling import StageProfiler
import logging
import sys
import threading

import os

from .engine import EngineRuntime
from .lifecycle import LifecycleRuntime
from .capture import CaptureRuntime
from .addressing import AddressingRuntime
from .rng import RngRuntime
from .deploy import DeployRuntime
from .snapshots import SnapshotRuntime
from .manual_addressing import ManualAddressing
from .pc_capture import PcCapture


class BackendRuntime(
    QObject,
    EngineRuntime,
    LifecycleRuntime,
    CaptureRuntime,
    AddressingRuntime,
    RngRuntime,
    DeployRuntime,
    SnapshotRuntime,
):
    """QtCore owns queued callbacks, worker identity and cooperative shutdown."""

    gameTimeReset = Signal()
    battleLifecycle = Signal(object, str, object)
    guestRelocateRequested = Signal()
    guestSamplePublished = Signal(int, object, str)
    websocketServiceStatus = Signal(dict)
    garrisonSnapshotChanged = Signal()
    garrisonEnemiesChanged = Signal()
    garrisonProtocolChanged = Signal()
    pcCaptureChanged = Signal()
    rngRuntimeStatus = Signal(str)
    closed = Signal()
    desktopActionRequested = Signal(str)

    def __init__(
        self,
        *,
        options=None,
        settings=None,
        start_services=True,
        diagnostic_logger=None,
    ) -> None:
        super().__init__()
        self.status = {
            "enemy": "未开始扫描",
            "character": "未开始扫描",
            "deploy": "未开始扫描",
            "rng": "未扫描",
        }
        self.progress = {"value": 0, "message": "等待扫描"}
        self._presentation = FrontendPresentation("web")
        self._runtime_profiler = StageProfiler()
        self._custom_options = options if options is not None else CustomOptions()
        self._custom_options.load()
        self._settings = (
            settings
            if settings is not None
            else runtime_settings()
        )
        self._diagnostic_logger = diagnostic_logger
        self._closing = False
        self._shutdown_finalized = False
        self._close_retry_pending = False
        self._quit_when_closed = False
        self._stop_event = threading.Event()
        self._source_epoch = 0
        self._general_frame_checkpoint = None
        self._rng_source_epoch = 0
        self._provider = TimerDataProvider()
        self._manual_addressing = ManualAddressing(
            self._provider, context=lambda: self._source_epoch
        )
        self._provider.subscribe_game_time_reset(self._on_game_time_reset)
        self.gameTimeReset.connect(self._on_game_time_reset_main)
        self.battleLifecycle.connect(self._on_battle_lifecycle)
        self.guestRelocateRequested.connect(self._maybe_relocate_guest_clock)
        self.guestSamplePublished.connect(self._confirm_guest_clock, Qt.ConnectionType.QueuedConnection)
        self.websocketServiceStatus.connect(self._on_websocket_service_status)
        self.rngRuntimeStatus.connect(self._on_rng_runtime_status)
        self._guest_clock = None
        self._guest_addressing_gen = 0
        self._guest_verifying_gen = None
        self._guest_addressing_active = False
        self._guest_worker = None
        self._websocket_api = None
        self._ws_toast_state = None
        self._webui = None
        self._webui_runtime_snapshot = {}
        self._memory_thread = None
        self._lifecycle_thread = None
        self._pc_enemy_thread = None
        self._pc_enemy_fields_threads = ()
        self._hook_port = 0
        self._hook_socket = None
        self._hook_thread = None

        engines = self._custom_options.get("capture_engines")
        self._capture_source = "emulator"
        self._pc_source_lock = threading.RLock()
        self._pc_pending_status = None
        self._pc_pending_diagnostics = {}
        self._pc_status_overflow = 0
        self._pc_capture = PcCapture()
        self._workbench_mode = None
        self._pc_last_sample = None
        self._pc_main_at = self._pc_clock_at = self._pc_rejected_since = None
        self._pc_timeline_frame = None
        self._pc_stage_key = None
        self._pc_mapped_operations = {}
        self._general_enabled = engines.get("general_default") is not False
        self._pc_general_enabled = self._general_enabled
        self._pc_general_epoch = 0
        self._garrison_enabled = engines.get("garrison_default") is True
        store = GarrisonReportStore()
        self._device_garrison = GarrisonCapture(
            executable_path(RUNTIME_ROOT, getattr(sys, "frozen", False)),
            notify=self.garrisonSnapshotChanged.emit,
            notify_protocol_status=self.garrisonProtocolChanged.emit,
            report_store=store,
        )
        self._host_garrison = HostCapture(notify=self.garrisonSnapshotChanged.emit, report_store=store,
                                          notify_pc_enemies=self.garrisonEnemiesChanged.emit,
                                          read_pc_scene=self._pc_capture.read_garrison_scene,
                                          read_pc_enemies=self._pc_capture.read_garrison_enemies,
                                          read_pc_clock=self._pc_capture.read_garrison_clock,
                                          publish_pc_clock=self._publish_garrison_clock,
                                          pc_scene_owner=self._pc_capture.garrison_owner,
                                          enable_pc_scene=self._pc_capture.enable_garrison_scene,
                                          pc_protocol_source=HostSource,
                                          diagnostic=diagnostic_logger.emit if diagnostic_logger is not None else None)
        self._garrison = self._device_garrison
        self._operations_history = OperationsHistory(diagnostic=diagnostic_logger.emit if diagnostic_logger else None)
        self._device_garrison.record_operations = self._operations_history.bind('device')
        self._host_garrison.record_operations = self._operations_history.bind('protocol')
        self.garrisonSnapshotChanged.connect(
            self._on_garrison_snapshot_changed, Qt.ConnectionType.QueuedConnection
        )
        self.garrisonEnemiesChanged.connect(
            self._on_garrison_enemies_changed, Qt.ConnectionType.QueuedConnection
        )
        self.garrisonProtocolChanged.connect(
            self._refresh_garrison_notice, Qt.ConnectionType.QueuedConnection
        )
        self._toast = ToastManager(options=self._custom_options.get("toast"))
        self._custom_options.add_listener(
            lambda: self._toast.update_options(self._custom_options.get("toast"))
        )
        self._battle_adb_notices = ErrorNotifier(
            self._toast, key="battle-adb", title="模拟器采集", modes=OVERVIEW_TOAST_MODES
        )
        self._error_notices = ErrorNotifier(
            self._toast, key="garrison-engine", title="卫戍引擎", modes=GARRISON_TOAST_MODES
        )
        self._protocol_errors = ErrorNotifier(
            self._toast, cooldown=0, key="garrison-engine", title="卫戍协议", modes=GARRISON_TOAST_MODES
        )
        self._pc_error_notices = ErrorNotifier(self._toast, key='pc-capture', title='PC 端采集')
        self._pc_section_key = None
        self._pc_notice_timer = QTimer(self)
        self._pc_notice_timer.setSingleShot(True)
        self._pc_notice_timer.timeout.connect(self._refresh_pc_notice)
        self.pcCaptureChanged.connect(self._consume_pc_capture_status, Qt.ConnectionType.QueuedConnection)
        self._protocol_crash_visible = False
        self._garrison_lifecycle = GarrisonLifecycle()
        self._garrison_notice_target = None
        self._last_garrison_state = None
        self._scene_notice_timer = QTimer(self)
        self._scene_notice_timer.setSingleShot(True)
        self._scene_notice = SceneNotice(
            ErrorNotifier(self._toast, key='garrison-pc-scene', title='卫戍增强采集', modes=GARRISON_TOAST_MODES),
            self._diagnostic_logger, self._scene_notice_timer,
        )
        self._scene_notice_timer.timeout.connect(self._refresh_garrison_notice)
        self._garrison_notice_timer = QTimer(self)
        self._garrison_notice_timer.setSingleShot(True)
        self._garrison_notice_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._garrison_notice_timer.timeout.connect(self._refresh_garrison_notice)

        self._field_policy = PolicyStore(self._custom_options)
        self._provider.set_capture_policy(self._field_policy.snapshot())
        host_only = self._capture_source == "pc" or self._effective_capture_engines()["protocol_tool"] == "safe"
        memory = MemCore(defer_adb_discovery=host_only and not self._general_enabled)
        self._enemy_reader = EnemyReader(mc=memory, log=_tlog, diagnostics=TEST_BUILD)
        self._character_reader = CharacterReader(self._enemy_reader)
        self._enemy_scan = None
        self._enemy_poll = None
        self._enemy_last = []
        self._character_last = []
        self._character_stats_history = []
        self._enemy_dec = default_precision_values()
        self._character_dec = default_character_precision()
        self._character_frame_status_ts = 0.0
        self._character_frame_ms_sum = 0.0
        self._character_frame_ms_count = 0
        self._frame_ts = 0.0
        self._frame_txt = ""
        precise_saved = self._settings.value(
            "enemy_table/precise_position_enabled", self._field_policy.snapshot().enabled("enemy.precise_pos")
        )
        self._enemy_precise_position_enabled = precise_saved is True or str(
            precise_saved
        ).lower() in ("1", "true", "yes")
        self._enemy_reader.set_precise_position_enabled(
            self._enemy_precise_position_enabled
        )
        self._enemy_visible_cols = load_visible_columns(
            self._settings, "enemy_table/visible_columns"
        )
        self._character_visible_cols = load_character_columns(
            self._settings, "character_table/visible_columns"
        )
        self._departure_history = DepartureHistory(log=_tlog)
        self._battle_cache = BattleSessionCache(VERSION)

        self._emulator_watch = EmulatorWatch()
        self._emulator_timer = None
        self._emulator_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="emulator-watch"
        )
        self._emulator_probe = None
        self._emulator_probe_target = None
        self._auto_refresh_enabled = False
        self._auto_addressing_enabled = False
        self._auto_refresh_status = {
            "state": "disabled",
            "message": "自动检测已关闭",
            "step": None,
            "retries": 0,
        }
        self._auto_refresh_wait_gen = 0
        self._stage_reset_wait_gen = 0
        self._auto_refresh_step = None
        self._auto_refresh_stopping_step = None
        self._auto_refresh_abort_reason = ""
        self._auto_refresh_retries = 0
        self._auto_refresh_timeout = QTimer(self)
        self._auto_refresh_timeout.setSingleShot(True)
        self._auto_refresh_timeout.timeout.connect(self._on_auto_refresh_step_timeout)
        self._rng_svc = None
        self._rng_service_stopping = False
        self._rng_worker = None
        self._rng_predict_count = RNG_PREDICT_LEN
        self._rng_timer = QTimer(self)
        self._rng_timer.timeout.connect(self._on_rng_tick)
        self._deploy_reader = None
        self._deploy_scan = None
        self._deploy_poll = None
        self._deploy_events = []
        self._deploy_journal = []
        self._deploy_squad = []
        self._deploy_stage = ""
        self._deploy_stage_info = {}
        self._deploy_seen = 0
        if not (self._custom_options.get("field_policy") or {}).get("fields"):
            self._migrate_field_preferences()
        self._field_policy.subscribe(self._on_field_policy_changed)
        self._on_field_policy_changed(self._field_policy.snapshot())
        if diagnostic_logger is not None:
            diagnostic_logger.set_context_provider(self._diagnostic_context)
        if start_services:
            self._start_hook_server()
            self._start_websocket_api()
            self._start_workers()
            self._start_timers()
            self._sync_garrison_device()
            self._restore_capture_options()

    def _migrate_field_preferences(self) -> None:
        migrated = {
            "enemy.precise_pos": {"collect": self._enemy_precise_position_enabled}
        }
        for domain, columns, visible in (
            ("enemy", ENEMY_COLUMN_DEFS, self._enemy_visible_cols),
            ("character", CHARACTER_COLUMN_DEFS, self._character_visible_cols),
        ):
            for column in columns:
                field = f"{domain}.{column['key']}"
                if field in FIELD_REGISTRY:
                    migrated[field] = {
                        **migrated.get(field, {}),
                        "display": column["key"] in visible,
                    }
        self._field_policy.commit(migrated)

    def _restore_capture_options(self) -> None:
        self._auto_refresh_enabled = bool(
            self._custom_options.get("auto_detect_stage_change").get("enabled")
        )
        self._auto_addressing_enabled = bool(
            self._custom_options.get("auto_addressing").get("enabled")
        )
        self._set_auto_refresh_status(
            "waiting_source" if self._auto_refresh_enabled else "disabled",
            "等待游戏时间源就绪" if self._auto_refresh_enabled else "自动检测已关闭",
        )
        if self._auto_addressing_enabled:
            QTimer.singleShot(300, self, self._start_auto_addressing_if_checked)
        if self._auto_refresh_enabled:
            generation = self._auto_refresh_wait_gen
            QTimer.singleShot(
                0, self, lambda: self._wait_guest_ready_then_refresh(generation)
            )

    def _set_status(self, domain: str, text: str) -> None:
        self.status[domain] = str(text)

    def _set_progress(self, *, value=None, message=None) -> None:
        if value is not None:
            self.progress["value"] = value
        if message is not None:
            self.progress["message"] = message

    def set_rng_predict_count(self, value: int) -> None:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 1 <= value <= 500
        ):
            raise ValueError("随机数预测数量应在 1 到 500 之间")
        self._rng_predict_count = value

    def _ensure_adb(self) -> bool:
        path = self._enemy_reader.mc.adb_path
        if path and os.path.isfile(path):
            self._battle_adb_notices.resolve()
            return True
        self._battle_adb_notices.notify("ADB.DEVICE_NOT_SELECTED")
        return False

    def _start_timers(self) -> None:
        # Sampling is owned by workers. Only unresolved replay frame mappings
        # need a low-frequency owner-thread timer.
        self._replay_frame_timer = QTimer(self)
        self._replay_frame_timer.setInterval(SLOW_UI_MS)
        self._replay_frame_timer.timeout.connect(self._resolve_replay_frames)
        self._replay_frame_timer.start()

    def _resolve_replay_frames(self) -> None:
        if self._deploy_journal and any(
            row.get("frame") is None for row in self._deploy_journal
        ):
            self._deploy_journal = self._attach_deploy_frames(
                self._deploy_journal, self._deploy_journal
            )

    def _switch_frontend(self, action, token=None, client_id=None):
        if action == "page-status":
            return self._presentation.page_status(client_id)
        if client_id is not None:
            self._presentation._validate_client(client_id)
        if action == "desktop":
            self.desktopActionRequested.emit("show-main")
        elif action not in {"status", "claim-web", "confirm-web", "request-web"}:
            raise ValueError("未知界面操作")
        return {**self._presentation.status(), "accepted": True}

    def _enter_enemy_mini_mode(self):
        self.desktopActionRequested.emit("enemy-mini")
        return {"window": "enemy-mini"}

    def _on_open_timer_tool(self):
        self.desktopActionRequested.emit("addressing")
        return {"window": "addressing"}

    def manual_addressing(self, operation: str, params: dict) -> dict:
        if operation not in ("status", "cancel", "processes"):
            self._require_emulator_source()
        return self._manual_addressing.call(operation, params)

    def close(self) -> bool:
        """Cancel I/O first, retain every worker until finished, then quit."""
        if self._shutdown_finalized:
            return True
        if not self._closing:
            self._closing = True
            self._stop_emulator_wait()
            self._emulator_pool.shutdown(wait=False, cancel_futures=True)
            self._cache_current_deploy(final_reason="application_closed")
            self._cache_rng_from_service()
            self._auto_refresh_enabled = False
            self._auto_refresh_wait_gen += 1
            self._stage_reset_wait_gen += 1
            self._auto_refresh_stopping_step = self._auto_refresh_step
            self._auto_refresh_step = None
            self._auto_refresh_timeout.stop()
            self._auto_addressing_enabled = False
            self._guest_addressing_gen += 1
            self._guest_addressing_active = False
            for name in ("_rng_timer", "_garrison_notice_timer", "_pc_notice_timer", "_replay_frame_timer"):
                timer = getattr(self, name, None)
                if timer is not None:
                    timer.stop()
        self._stop_event.set()
        pc_capture_stopped = self._pc_capture.close()
        if self._hook_socket is not None:
            self._close_resource(self._hook_socket, "hook socket")
            self._hook_socket = None
        device_stopped = self._device_garrison.close()
        host_stopped = self._host_garrison.close()
        garrison_stopped = device_stopped and host_stopped
        addressing_stopped = self._manual_addressing.close()
        desktop_host = getattr(self, "_desktop_host", None)
        input_stopped = desktop_host.stop_input() if desktop_host is not None else True
        for kind in ("guest", "deploy", "enemy", "rng"):
            self._request_scan_worker_stop(kind)
        enemy_stopped = self._stop_enemy_poll()
        deploy_stopped = self._stop_deploy_poll()
        rng_stopped = self._on_rng_stop()
        websocket_stopped = (
            self._websocket_api.stop(timeout=0) if self._websocket_api else True
        )
        self._close_resource(self._enemy_reader, "enemy reader")
        self._close_resource(self._deploy_reader, "deploy reader")
        clock, self._guest_clock = self._guest_clock, None
        self._close_resource(clock, "guest clock")
        pending = any(
            self._scan_worker(kind) is not None
            for kind in ("guest", "deploy", "enemy", "rng")
        )
        pending = pending or any(
            thread is not None and thread.is_alive()
            for thread in (
                self._memory_thread,
                self._lifecycle_thread,
                self._pc_enemy_thread,
                *self._pc_enemy_fields_threads,
                self._hook_thread,
            )
        )
        if pending or not all(
            (
                garrison_stopped,
                addressing_stopped,
                pc_capture_stopped,
                enemy_stopped,
                deploy_stopped,
                rng_stopped,
                websocket_stopped,
                input_stopped,
            )
        ):
            self._schedule_close_retry()
            return False
        if not self._departure_history.close(timeout=0):
            self._schedule_close_retry()
            return False
        if self._webui is not None:
            self._webui.stop()
            self._webui = None
        self._provider.clear_guest()
        self._provider.close_host_reader()
        self._deploy_reader = None
        self._rng_svc = None
        self._shutdown_finalized = True
        self.closed.emit()
        if self._quit_when_closed:
            QTimer.singleShot(0, QCoreApplication.instance().quit)
        return True

    @staticmethod
    def _close_resource(resource, label: str) -> None:
        if resource is None:
            return
        try:
            resource.close()
        except Exception:
            logging.getLogger(__name__).exception(
                "关闭后端资源失败 %s",
                label,
                extra={"evt": "runtime.resource.close", "code": "UI.CALLBACK_FAILED"},
            )

    def _diagnostic_context(self) -> dict:
        """为日志包提供当前运行状态；只含排查所需字段，不导出用户数据。"""
        reader = self._enemy_reader
        mc = reader.mc
        channel = getattr(reader, "_chan", None)
        detail_channel = getattr(reader, "_detail_chan", None)
        return {
            "test_build": TEST_BUILD,
            "app_version": VERSION,
            "capture_source": self._capture_source,
            "pc_capture": self._pc_capture.status(include_metrics=False),
            "admin": _is_admin(),
            "runtime_root": str(RUNTIME_ROOT),
            "repo_root": str(RUNTIME_ROOT),
            "adb_path": mc.adb_path or "",
            "adb_serial": mc.adb_serial or "",
            "package": mc.package or "",
            "pid": mc.pid,
            "reader": {
                "battle_controller": hex(reader.bc_addr) if reader.bc_addr else "",
                "scheduler": hex(reader.sched_addr) if reader.sched_addr else "",
                "enemy_list": hex(reader.list_addr) if reader.list_addr else "",
                "unit_manager": (
                    hex(reader.unit_manager_addr) if reader.unit_manager_addr else ""
                ),
                "unit_enemies": (
                    hex(reader.unit_enemies_addr) if reader.unit_enemies_addr else ""
                ),
                "registered_instances": len(reader.enemy_addrs),
                "planned_count": reader.planned_count,
                "resolved_ids": sum(
                    bool(value and value[0]) for value in reader._names.values()
                ),
                "resolved_attributes": sum(
                    bool(value) for value in reader._attr_snapshot.values()
                ),
            },
            "main_channel": {
                "port": getattr(channel, "port", None),
                "mode": getattr(channel, "mode", None),
                "server_version": getattr(channel, "srv_version", None),
            },
            "detail_channel": {
                "port": getattr(detail_channel, "port", None),
                "mode": getattr(detail_channel, "mode", None),
                "server_version": getattr(detail_channel, "srv_version", None),
            },
        }
