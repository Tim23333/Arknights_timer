"""Sampling and location workers extracted intact from the desktop controller."""

from __future__ import annotations

from ..field_policy import FIELD_REGISTRY
from ..services.websocket_api import entity_public_id
from .common import CHARACTER_DETAIL_FULL_SEC
from .common import ENEMY_DETAIL_FULL_SEC
from core.emulator.character_status import CharacterReader
import threading
import time


class EnemyDetailSampling:
    def set_detail_target(self, addr: int = 0) -> None:
        """选择需要完整实时详情的敌人；0 表示停止详情读取。"""
        with self._detail_lock:
            addr = int(addr or 0)
            if addr != self._detail_addr:
                self._detail_addr = addr
                self._detail_due = 0.0
                self._detail_heavy_cache = None
                self._detail_error = ""

    def _start_detail_refresh(self, addr: int) -> None:
        policy = self._active_policy
        if not self._detail_domain_enabled("enemy_detail", policy):
            return
        session = getattr(self.reader, "bc_addr", 0)
        with self._detail_lock:
            if self._detail_loading or addr != self._detail_addr:
                return
            self._detail_loading = True

        def load() -> None:
            cache = None
            error = ""
            try:
                with self._shared_detail_io_lock:
                    if not self._detail_result_current(policy, session):
                        return
                    full = self.reader.read_enemy_detail(
                        addr, heavy_only=True, policy=policy
                    )
                if full is not None and self._detail_result_current(policy, session):
                    self._finish_detail_metadata(full)
                    if self._detail_crossed_frame(full):
                        error = "详情读取跨逻辑帧，等待重新采样。"
                    else:
                        cache = {
                            "attributes": dict(full.attributes),
                            "raw_attributes": dict(full.raw_attributes),
                            "buffs": list(full.buffs),
                            "global_buffs": list(full.global_buffs),
                            "special_shield": full.special_shield,
                            "special_shield_mask": full.special_shield_mask,
                            "special_shield_sources": list(full.special_shield_sources),
                            "field_states": dict(full.field_states),
                            "policy_generation": full.policy_generation,
                            "session": session,
                            "identity": (full.id_ptr, full.data_ptr),
                        }
                else:
                    error = "敌人详情对象已失效。"
            except Exception as exc:
                error = f"详情刷新失败：{exc}"
            finally:
                with self._detail_lock:
                    if addr == self._detail_addr and self._detail_result_current(
                        policy, session
                    ):
                        if cache is not None:
                            self._detail_heavy_cache = cache
                            self._detail_error = ""
                        elif error:
                            self._detail_heavy_cache = None
                            self._detail_error = error
                        self._detail_due = time.monotonic() + ENEMY_DETAIL_FULL_SEC
                    self._detail_loading = False

        threading.Thread(target=load, name="EnemyDetailRefresh", daemon=True).start()

    @staticmethod
    def _detail_domain_enabled(domain, policy):
        return policy is None or any(
            spec.domain == domain and policy.enabled(spec.id)
            for spec in FIELD_REGISTRY.values()
        )

    def _detail_result_current(self, policy, session):
        """Late async work cannot cross a policy generation or battle identity."""
        if self.isInterruptionRequested() or session != getattr(
            self.reader, "bc_addr", 0
        ):
            return False
        current = (
            self._policy_provider()
            if self._policy_provider is not None
            else self._active_policy
        )
        return (policy is None and current is None) or (
            policy is not None
            and current is not None
            and policy.generation == current.generation
        )

    def _finish_detail_metadata(self, detail):
        # Source/accepted frames are sampled by the isolated reader. The timer
        # cache at actual completion is a separate observation of freshness.
        latest = (
            self._latest_frame_provider()
            if self._latest_frame_provider is not None
            else None
        )
        for record in getattr(detail, "field_states", {}).values():
            record["latestKnownFrame"] = latest
            record["acceptedAt"] = time.time()

    @staticmethod
    def _detail_crossed_frame(detail):
        return any(
            record.get("reason") == "frame_inconsistent"
            for record in getattr(detail, "field_states", {}).values()
        )

    def _append_detail(self, snap: dict) -> None:
        now = time.monotonic()
        with self._detail_lock:
            addr = self._detail_addr
            due = self._detail_due
        if not addr:
            return
        if not self._detail_domain_enabled("enemy_detail", self._active_policy):
            snap["detail_enemy"] = None
            snap["detail_error"] = "敌人详情采集已关闭。"
            return
        if not snap.get("ok"):
            return

        # 只跟踪当前敌人列表中的同一实例；退场后保留最后一帧并给详情页提示。
        roster_enemy = next(
            (
                enemy
                for enemy in snap.get("enemies", ())
                if getattr(enemy, "addr", 0) == addr
                and getattr(enemy, "lifecycle", "active") == "active"
            ),
            None,
        )
        live = roster_enemy is not None
        if not live:
            with self._detail_lock:
                self._detail_heavy_cache = None
            snap["detail_enemy"] = None
            snap["detail_error"] = "敌人已退场或对象已失效，已停止更新。"
            return
        # 重型数据由独立线程+独立 27274 通道读取，主轮询从不等待它。
        if now >= due:
            self._start_detail_refresh(addr)
        with self._detail_lock:
            heavy = dict(self._detail_heavy_cache or {})
            error = self._detail_error
        if heavy and (
            heavy.get("session") != getattr(self.reader, "bc_addr", 0)
            or heavy.get("identity") != (roster_enemy.id_ptr, roster_enemy.data_ptr)
            or (
                self._active_policy is not None
                and heavy.get("policy_generation") != self._active_policy.generation
            )
        ):
            heavy = {}
        # Details are a separate view; do not mutate a canonical basic entity
        # after it has passed the complete-frame acceptance guard.
        # Keep refresh/identity/retirement handling above even on rejected
        # attempts; only skip the copy/merge which cannot be published.
        if snap.get("frame_consistent") is False:
            return
        import copy

        detail_enemy = copy.deepcopy(roster_enemy)
        if "attributes" in heavy:
            detail_enemy.attributes = dict(heavy["attributes"])
        detail_enemy.raw_attributes = dict(heavy.get("raw_attributes", {}))
        detail_enemy.buffs = list(heavy.get("buffs", ()))
        detail_enemy.global_buffs = list(heavy.get("global_buffs", ()))
        detail_enemy.field_states.update(heavy.get("field_states", {}))
        if "special_shield" in heavy:
            detail_enemy.special_shield = heavy["special_shield"]
            detail_enemy.special_shield_mask = heavy.get("special_shield_mask", 0)
            detail_enemy.special_shield_sources = list(
                heavy.get("special_shield_sources", ())
            )
        snap["detail_enemy"] = detail_enemy
        if error:
            snap["detail_error"] = error

    def set_character_detail_target(self, addr: int = 0) -> None:
        with self._character_detail_lock:
            addr = int(addr or 0)
            if addr != self._character_detail_addr:
                self._character_detail_addr = addr
                self._character_detail_due = 0.0
                self._character_detail_cache = None
                self._character_detail_error = ""

    def _start_character_detail_refresh(self, addr: int) -> None:
        policy = self._active_policy
        if not self._detail_domain_enabled("character_detail", policy):
            return
        session = getattr(self.reader, "bc_addr", 0)
        with self._character_detail_lock:
            if (
                self._character_detail_loading
                or addr != self._character_detail_addr
                or self.character_reader is None
            ):
                return
            self._character_detail_loading = True

        def load() -> None:
            detail = None
            error = ""
            try:
                with self._shared_detail_io_lock:
                    if not self._detail_result_current(policy, session):
                        return
                    detail = self.character_reader.read_character_detail(
                        addr, policy=policy
                    )
                if detail is not None:
                    self._finish_detail_metadata(detail)
                    if self._detail_crossed_frame(detail):
                        detail = None
                        error = "详情读取跨逻辑帧，等待重新采样。"
                    else:
                        detail._detail_session = session
                if detail is None:
                    error = error or "干员详情对象已失效。"
            except Exception as exc:
                error = f"干员详情刷新失败：{exc}"
            finally:
                with self._character_detail_lock:
                    if (
                        addr == self._character_detail_addr
                        and self._detail_result_current(policy, session)
                    ):
                        if detail is not None:
                            self._character_detail_cache = detail
                            self._character_detail_error = ""
                        elif error:
                            self._character_detail_cache = None
                            self._character_detail_error = error
                        self._character_detail_due = (
                            time.monotonic() + CHARACTER_DETAIL_FULL_SEC
                        )
                    self._character_detail_loading = False

        threading.Thread(
            target=load, name="CharacterDetailRefresh", daemon=True
        ).start()

    def _append_character_detail(self, snap: dict) -> None:
        with self._character_detail_lock:
            addr = self._character_detail_addr
            due = self._character_detail_due
        if not addr or not snap.get("character_ok"):
            return
        if not self._detail_domain_enabled("character_detail", self._active_policy):
            snap["detail_character"] = None
            snap["character_detail_error"] = "干员详情采集已关闭。"
            return
        live = next(
            (
                character
                for character in snap.get("characters", ())
                if character.addr == addr
            ),
            None,
        )
        if live is None:
            with self._character_detail_lock:
                self._character_detail_cache = None
            snap["detail_character"] = None
            snap["character_detail_error"] = "干员已离场或对象已失效，已停止更新。"
            return
        if time.monotonic() >= due:
            self._start_character_detail_refresh(addr)
        with self._character_detail_lock:
            detail = self._character_detail_cache
            error = self._character_detail_error
        if detail is not None and (
            detail.data_ptr != live.data_ptr
            or detail.cid != live.cid
            or getattr(detail, "_detail_session", None)
            != getattr(self.reader, "bc_addr", 0)
            or (
                self._active_policy is not None
                and detail.policy_generation != self._active_policy.generation
            )
        ):
            detail = None
        import copy

        if snap.get("frame_consistent") is False:
            return
        detail_view = copy.deepcopy(live)
        if detail is not None:
            detail_view = CharacterReader.merge_detail(detail_view, detail)
            detail_view.field_states.update(detail.field_states)
        else:
            snap["character_detail_loading"] = True
        snap["detail_character"] = detail_view
        if error:
            snap["character_detail_error"] = error

    def _start_external_detail_refresh(
        self, enemies, characters, rate_hz: float
    ) -> None:
        policy = self._active_policy
        session = getattr(self.reader, "bc_addr", 0)
        with self._external_detail_lock:
            if self._external_detail_loading:
                return
            self._external_detail_loading = True
            request_signature = self._external_detail_request_signature
        enemy_addrs = [int(getattr(item, "addr", 0) or 0) for item in enemies]
        character_addrs = [int(getattr(item, "addr", 0) or 0) for item in characters]
        requested_enemy_targets = set(enemy_addrs)
        requested_character_targets = set(character_addrs)
        enemy_identities = {
            item.addr: (getattr(item, "id_ptr", None), getattr(item, "data_ptr", None))
            for item in enemies
        }
        character_identities = {
            item.addr: (getattr(item, "cid", None), getattr(item, "data_ptr", None))
            for item in characters
        }
        requested_identities = (
            tuple(sorted(enemy_identities.items())),
            tuple(sorted(character_identities.items())),
        )

        def load() -> None:
            enemy_details, character_details = {}, {}
            error = ""
            enemy_enabled = character_enabled = False
            try:
                enemy_enabled = self._detail_domain_enabled("enemy_detail", policy)
                character_enabled = self._detail_domain_enabled(
                    "character_detail", policy
                )
                with self._shared_detail_io_lock:
                    # Each unit keeps its guarded batch snapshot; units share
                    # one detail channel and are deliberately read serially.
                    for addr in enemy_addrs:
                        if (
                            not self._detail_result_current(policy, session)
                            or not enemy_enabled
                            or addr
                            not in getattr(
                                self, "_external_enemy_targets", set(enemy_addrs)
                            )
                        ):
                            continue
                        detail = self.reader.read_enemy_detail(
                            addr, heavy_only=True, policy=policy
                        )
                        if detail is None:
                            raise RuntimeError(f"敌人详情主体读取失败：0x{addr:x}")
                        self._finish_detail_metadata(detail)
                        enemy_details[addr] = detail
                    for addr in character_addrs:
                        if (
                            not self._detail_result_current(policy, session)
                            or not character_enabled
                            or addr
                            not in getattr(
                                self,
                                "_external_character_targets",
                                set(character_addrs),
                            )
                        ):
                            continue
                        if self.character_reader is None:
                            raise RuntimeError(
                                "source_unavailable: 干员详情读取器不可用"
                            )
                        detail = self.character_reader.read_character_detail(
                            addr, policy=policy
                        )
                        if detail is None:
                            raise RuntimeError(f"干员详情主体读取失败：0x{addr:x}")
                        self._finish_detail_metadata(detail)
                        character_details[addr] = detail
            except Exception as exc:
                error = f"外部详情采样失败：{exc}"
                diagnostic = getattr(self.reader, "_detail_read_log", None)
                if diagnostic is not None:
                    diagnostic.emit(
                        getattr(self.reader, "log", None),
                        "request",
                        {"request": {"reason": "batch_failed"}},
                        None,
                        None,
                    )
            finally:
                with self._external_detail_lock:
                    # The request may have been superseded while detail IO ran.
                    # A late failure must not clear another battle/policy/target's
                    # accepted values or report itself as that target's error.
                    current = self._detail_result_current(policy, session)
                    error_owned = (
                        current
                        and self._external_detail_request_signature == request_signature
                        and getattr(
                            self, "_external_enemy_targets", requested_enemy_targets
                        )
                        == requested_enemy_targets
                        and getattr(
                            self,
                            "_external_character_targets",
                            requested_character_targets,
                        )
                        == requested_character_targets
                        and self._external_detail_target_identities
                        in (None, requested_identities)
                        and (not requested_enemy_targets or enemy_enabled)
                        and (not requested_character_targets or character_enabled)
                    )
                    if not current or (error and not error_owned):
                        self._external_detail_due = 0.0
                    elif not error:
                        self._external_enemy_details = {
                            addr: detail
                            for addr, detail in enemy_details.items()
                            if addr
                            in getattr(
                                self, "_external_enemy_targets", set(enemy_addrs)
                            )
                            and (detail.id_ptr, detail.data_ptr)
                            == enemy_identities[addr]
                        }
                        self._external_character_details = {
                            addr: detail
                            for addr, detail in character_details.items()
                            if addr
                            in getattr(
                                self,
                                "_external_character_targets",
                                set(character_addrs),
                            )
                            and (detail.cid, detail.data_ptr)
                            == character_identities[addr]
                        }
                        self._external_detail_session = session
                        self._external_detail_revision += 1
                        self._external_detail_error = ""
                        self._external_detail_error_context = None
                    else:
                        self._external_enemy_details = {}
                        self._external_character_details = {}
                        # The next complete worker snapshot carries this revision
                        # and existing external_detail_error to the WS publisher.
                        self._external_detail_revision += 1
                        self._external_detail_error = error
                        self._external_detail_error_context = (
                            session,
                            getattr(policy, "generation", None),
                            frozenset(requested_enemy_targets),
                            frozenset(requested_character_targets),
                            request_signature,
                            requested_identities,
                        )
                    if current and (not error or error_owned):
                        self._external_detail_due = time.monotonic() + 1.0 / max(
                            rate_hz, 0.2
                        )
                    self._external_detail_loading = False

        threading.Thread(target=load, name="ExternalDetailRefresh", daemon=True).start()

    def _append_external_details(self, snap: dict) -> None:
        provider = self._detail_request_provider
        requests = provider() if provider is not None else {}
        enemy_request = requests.get("enemy_detail", {})
        character_request = requests.get("character_detail", {})
        if not self._detail_domain_enabled("enemy_detail", self._active_policy):
            enemy_request = {}
        if not self._detail_domain_enabled("character_detail", self._active_policy):
            character_request = {}
        request_signature = tuple(
            (
                bool(request.get("scopeAll")),
                tuple(sorted(str(value) for value in request.get("ids", ()))),
                float(request.get("rateHz", 0.0) or 0.0),
            )
            for request in (enemy_request, character_request)
        )
        rate_hz = max(
            float(enemy_request.get("rateHz", 0.0) or 0.0),
            float(character_request.get("rateHz", 0.0) or 0.0),
        )
        if not snap.get("ok"):
            # The core frame is rejected; never borrow its entities or trigger a
            # new detail read. An independently failed detail request may still
            # deliver its invalidation, but only to its original request owner.
            with self._external_detail_lock:
                session = getattr(self.reader, "bc_addr", 0)
                context = (
                    session,
                    getattr(self._active_policy, "generation", None),
                    frozenset(getattr(self, "_external_enemy_targets", ())),
                    frozenset(getattr(self, "_external_character_targets", ())),
                    request_signature,
                    self._external_detail_target_identities,
                )
                if (
                    self._external_detail_error
                    and self._external_detail_error_context == context
                    and self._detail_result_current(self._active_policy, session)
                ):
                    snap["external_detail_revision"] = self._external_detail_revision
                    snap["external_detail_error"] = self._external_detail_error
            return
        if rate_hz <= 0.0:
            with self._external_detail_lock:
                self._external_enemy_targets = set()
                self._external_character_targets = set()
                self._external_detail_request_signature = request_signature
                self._external_detail_target_identities = ((), ())
                if (
                    self._external_enemy_details
                    or self._external_character_details
                    or self._external_detail_error
                ):
                    self._external_enemy_details = {}
                    self._external_character_details = {}
                    self._external_detail_revision += 1
                self._external_detail_error = ""
                self._external_detail_error_context = None
                snap["external_enemy_details"] = []
                snap["external_character_details"] = []
                snap["external_detail_loading"] = False
                snap["external_detail_revision"] = self._external_detail_revision
            return

        def requested_entities(topic: str, rows, request):
            selected = set(str(item) for item in request.get("ids", ()))
            scope_all = bool(request.get("scopeAll"))
            return [
                entity
                for index, entity in enumerate(rows, 1)
                if scope_all or entity_public_id(topic, entity, index) in selected
            ]

        enemies = requested_entities(
            "enemy", list(snap.get("enemies", ())), enemy_request
        )
        characters = requested_entities(
            "character", list(snap.get("characters", ())), character_request
        )
        enemies = [
            enemy
            for enemy in enemies
            if getattr(enemy, "addr", 0) > 0
            and getattr(enemy, "lifecycle", "active") == "active"
        ]
        characters = [
            character for character in characters if getattr(character, "addr", 0) > 0
        ]
        if not enemies and not characters:
            with self._external_detail_lock:
                self._external_enemy_targets = set()
                self._external_character_targets = set()
                self._external_detail_request_signature = request_signature
                self._external_detail_target_identities = ((), ())
                if (
                    self._external_enemy_details
                    or self._external_character_details
                    or self._external_detail_error
                ):
                    self._external_detail_revision += 1
                self._external_enemy_details = {}
                self._external_character_details = {}
                self._external_detail_error = ""
                self._external_detail_error_context = None
                self._external_detail_due = time.monotonic() + 1.0 / rate_hz
                snap["external_enemy_details"] = []
                snap["external_character_details"] = []
                snap["external_detail_loading"] = False
                snap["external_detail_revision"] = self._external_detail_revision
            return
        enemy_addrs = {int(getattr(item, "addr", 0) or 0) for item in enemies}
        character_addrs = {int(getattr(item, "addr", 0) or 0) for item in characters}
        enemy_identities = {item.addr: (item.id_ptr, item.data_ptr) for item in enemies}
        character_identities = {
            item.addr: (item.cid, item.data_ptr) for item in characters
        }
        target_identities = (
            tuple(sorted(enemy_identities.items())),
            tuple(sorted(character_identities.items())),
        )
        with self._external_detail_lock:
            session = getattr(self.reader, "bc_addr", 0)
            context = (
                session,
                getattr(self._active_policy, "generation", None),
                frozenset(enemy_addrs),
                frozenset(character_addrs),
                request_signature,
                target_identities,
            )
            if (
                self._external_detail_error
                and self._external_detail_error_context != context
            ):
                self._external_detail_error = ""
                self._external_detail_error_context = None
                self._external_detail_revision += 1
            self._external_enemy_targets = enemy_addrs
            self._external_character_targets = character_addrs
            self._external_detail_request_signature = request_signature
            self._external_detail_target_identities = target_identities
            if getattr(self, "_external_detail_session", session) != session:
                self._external_enemy_details.clear()
                self._external_character_details.clear()
            due = self._external_detail_due
        if time.monotonic() >= due:
            self._start_external_detail_refresh(enemies, characters, rate_hz)
        with self._external_detail_lock:
            snap["external_enemy_details"] = [
                detail
                for addr, detail in self._external_enemy_details.items()
                if addr in enemy_addrs
                and (detail.id_ptr, detail.data_ptr) == enemy_identities[addr]
                and (
                    self._active_policy is None
                    or getattr(detail, "policy_generation", None)
                    == self._active_policy.generation
                )
            ]
            snap["external_character_details"] = [
                detail
                for addr, detail in self._external_character_details.items()
                if addr in character_addrs
                and (detail.cid, detail.data_ptr) == character_identities[addr]
                and (
                    self._active_policy is None
                    or getattr(detail, "policy_generation", None)
                    == self._active_policy.generation
                )
            ]
            snap["external_detail_loading"] = self._external_detail_loading
            snap["external_detail_revision"] = self._external_detail_revision
            if (
                self._external_detail_error
                and self._external_detail_error_context == context
            ):
                snap["external_detail_error"] = self._external_detail_error
