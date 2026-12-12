# -*- coding: utf-8 -*-
"""TDD: custom_options 模块读写、默认值、即时生效与变更通知。"""
import json
import tempfile
import unittest
from pathlib import Path

from backend.app.custom_options import (
    DEFAULTS,
    CustomOptions,
    default_path,
    load,
    save,
)


class CustomOptionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "custom_options.json"

    def test_first_run_capture_defaults(self):
        opts = CustomOptions(self.path).load()
        self.assertTrue(opts.get("capture_engines", "general_default"))
        self.assertFalse(opts.get("capture_engines", "garrison_default"))
        self.assertTrue(opts.get("auto_detect_stage_change", "enabled"))
        self.assertTrue(opts.get("auto_addressing", "enabled"))
        self.assertFalse(opts.get("websocket_api", "enabled"))

    def test_defaults_toast_enabled_with_five_level_durations(self):
        self.assertIn("toast", DEFAULTS)
        toast = DEFAULTS["toast"]
        self.assertTrue(toast["enabled"])
        durations = toast["duration_ms"]
        self.assertEqual(
            set(durations), {"trace", "debug", "info", "warn", "error"})
        for lvl, ms in durations.items():
            self.assertGreater(ms, 0)

    def test_load_missing_file_returns_defaults(self):
        data = load(self.path)
        self.assertEqual(data, DEFAULTS)
        # 不存在的文件不会自动创建，以免污染目录
        self.assertFalse(self.path.exists())

    def test_save_and_load_roundtrip(self):
        data = load(self.path)
        data["auto_detect_stage_change"]["enabled"] = False
        data["websocket_api"]["enabled"] = True
        save(self.path, data)

        reloaded = load(self.path)
        self.assertFalse(reloaded["auto_detect_stage_change"]["enabled"])
        self.assertTrue(reloaded["websocket_api"]["enabled"])

    def test_malformed_engine_section_falls_back_without_discarding_other_settings(self):
        save(self.path, {"capture_engines": "old-format", "toast": {"enabled": False}})
        opts = CustomOptions(self.path).load()
        self.assertTrue(opts.get("capture_engines", "general_default"))
        self.assertFalse(opts.get("toast", "enabled"))
        opts.set("capture_engines", "general_default", False)
        self.assertFalse(CustomOptions(self.path).load().get("capture_engines", "general_default"))

    def test_legacy_garrison_target_is_discarded_without_changing_emulator_preference(self):
        save(self.path, {"capture_engines": {"garrison_pc_only": True, "protocol_tool": "builtin"}})
        opts = CustomOptions(self.path).load()
        self.assertNotIn("garrison_pc_only", opts.get("capture_engines"))
        self.assertEqual(opts.get("capture_engines", "protocol_tool"), "builtin")
        self.assertEqual(opts.get("capture_engines", "pc_protocol_tool"), "safe")

        opts.set("capture_engines", "garrison_default", True)
        saved = json.loads(self.path.read_text(encoding="utf-8"))["capture_engines"]
        self.assertNotIn("garrison_pc_only", saved)
        self.assertEqual(saved["protocol_tool"], "builtin")
        self.assertTrue(saved["garrison_default"])

    def test_pc_tool_validates_independently_and_survives_reload(self):
        save(self.path, {"capture_engines": {"protocol_tool": "builtin", "pc_protocol_tool": "auto"}})
        opts = CustomOptions(self.path).load()
        self.assertEqual(opts.get("capture_engines", "pc_protocol_tool"), "safe")
        opts.set("capture_engines", "pc_protocol_tool", "enhanced")
        reloaded = CustomOptions(self.path).load().get("capture_engines")
        self.assertEqual((reloaded["protocol_tool"], reloaded["pc_protocol_tool"]), ("builtin", "enhanced"))

    def test_bad_toast_duration_preserves_valid_sibling_options(self):
        for value in ("broken", {"error": -1, "info": 1000}):
            with self.subTest(value=value):
                save(self.path, {"toast": {"enabled": False, "duration_ms": value}})
                with self.assertLogs("backend.app.custom_options", level="WARNING"):
                    toast = CustomOptions(self.path).load().get("toast")
                self.assertFalse(toast["enabled"])
                self.assertEqual(toast["duration_ms"]["error"], DEFAULTS["toast"]["duration_ms"]["error"])
                if isinstance(value, dict):
                    self.assertEqual(toast["duration_ms"]["info"], 1000)

    def test_save_writes_valid_json(self):
        save(self.path, DEFAULTS)
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw, DEFAULTS)

    def test_custom_options_get_set_and_persist(self):
        opts = CustomOptions(self.path)
        opts.load()
        self.assertTrue(opts.get("auto_detect_stage_change", "enabled"))

        opts.set("auto_detect_stage_change", "enabled", False)

        # 内存即时生效
        self.assertFalse(opts.get("auto_detect_stage_change", "enabled"))

        # 已写盘，可被另一个实例读回
        opts2 = CustomOptions(self.path)
        opts2.load()
        self.assertFalse(opts2.get("auto_detect_stage_change", "enabled"))

    def test_auto_addressing_get_set_and_persist(self):
        opts = CustomOptions(self.path)
        opts.load()
        self.assertTrue(opts.get("auto_addressing", "enabled"))

        opts.set("auto_addressing", "enabled", False)
        self.assertFalse(opts.get("auto_addressing", "enabled"))

        opts2 = CustomOptions(self.path)
        opts2.load()
        self.assertFalse(opts2.get("auto_addressing", "enabled"))

    def test_set_notifies_listeners(self):
        opts = CustomOptions(self.path)
        opts.load()
        seen = []
        opts.add_listener(lambda: seen.append("changed"))

        opts.set("auto_detect_stage_change", "enabled", True)
        self.assertEqual(seen, ["changed"])

    def test_default_path_points_to_custom_options_json(self):
        p = Path(default_path())
        self.assertEqual(p.name, "custom_options.json")


if __name__ == "__main__":
    unittest.main()
