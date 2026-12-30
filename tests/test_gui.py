"""ok-ww 图形化控制台单元测试：配置读写、后台引擎 Dry-Run 生命周期与界面初始化验证。"""

from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
import time
import tkinter as tk
import unittest

import cv2
import numpy as np
import yaml

from pc.gui.app import OkWwGuiApp
from pc.gui.config_store import (
    DEFAULT_HARDWARE_YAML,
    GuiSettings,
    format_rotation_text,
    load_gui_settings,
    parse_rotation_text,
    save_gui_settings,
)
from pc.gui.engine_runner import EngineRunner
from pc.combat.config import DEFAULT_ROTATION_YAML


class TestGuiConfigStore(unittest.TestCase):
    def test_rotation_text_parse_and_format(self) -> None:
        self.assertEqual(parse_rotation_text("1,2,3"), (0, 1, 2))
        self.assertEqual(parse_rotation_text("3 -> 1，2"), (2, 0, 1))
        self.assertEqual(parse_rotation_text("2 2 1"), (1, 0))
        self.assertEqual(format_rotation_text((2, 0, 1)), "3,1,2")
        with self.assertRaises(ValueError):
            parse_rotation_text("1,4")
        with self.assertRaises(ValueError):
            parse_rotation_text("   ")

    def test_save_and_reload_preserves_other_yaml_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hw_path = Path(tmp) / "hardware.yaml"
            rot_path = Path(tmp) / "team_rotation.yaml"
            shutil.copy(DEFAULT_HARDWARE_YAML, hw_path)
            shutil.copy(DEFAULT_ROTATION_YAML, rot_path)

            settings = GuiSettings(
                port="COM7",
                baudrate=115200,
                rotation_order=(2, 0, 1),
                enable_echo=False,
                max_on_field_s=8.0,
                absorb_enabled=False,
                absorb_search_walk=False,
                absorb_spiral_loops=4,
                absorb_max_search_s=30.0,
                zoom_out_on_combat_start=True,
                farm_mode="restart_challenge_intro_wait",
                walk_forward_after_reload=False,
                boss_intro_wait_s=14.5,
            )
            save_gui_settings(settings, hardware_yaml=hw_path, rotation_yaml=rot_path)

            reloaded = load_gui_settings(hardware_yaml=hw_path, rotation_yaml=rot_path)
            self.assertEqual(reloaded.port, "COM7")
            self.assertEqual(reloaded.baudrate, 115200)
            self.assertEqual(reloaded.rotation_order, (2, 0, 1))
            self.assertFalse(reloaded.enable_echo)
            self.assertAlmostEqual(reloaded.max_on_field_s, 8.0)
            self.assertFalse(reloaded.absorb_enabled)
            self.assertFalse(reloaded.absorb_search_walk)
            self.assertEqual(reloaded.absorb_spiral_loops, 4)
            self.assertAlmostEqual(reloaded.absorb_max_search_s, 30.0)
            self.assertTrue(reloaded.zoom_out_on_combat_start)
            self.assertEqual(reloaded.farm_mode, "restart_challenge_intro_wait")
            self.assertFalse(reloaded.walk_forward_after_reload)
            self.assertAlmostEqual(reloaded.boss_intro_wait_s, 14.5)

            # 确认高级参数（如 timing / slots）没有丢失
            hw_raw = yaml.safe_load(hw_path.read_text(encoding="utf-8"))
            rot_raw = yaml.safe_load(rot_path.read_text(encoding="utf-8"))
            self.assertIn("timing", hw_raw)
            self.assertIn("mouse_motion", hw_raw)
            self.assertIn("slots", rot_raw)


class TestGuiEngineRunner(unittest.TestCase):
    def test_dry_run_engine_with_offline_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "dummy_1080p.png"
            dummy = np.zeros((1080, 1920, 3), dtype=np.uint8)
            cv2.imwrite(str(img_path), dummy)

            runner = EngineRunner()
            settings = GuiSettings(dry_run=True, show_preview=False, fps=20)
            runner.start(settings, image_path=img_path)

            deadline = time.monotonic() + 4.0
            snap = runner.get_snapshot()
            while time.monotonic() < deadline:
                snap = runner.get_snapshot()
                if snap.engine_state == "RUNNING" and snap.frame_size == "1920x1080":
                    break
                time.sleep(0.05)

            self.assertEqual(snap.engine_state, "RUNNING")
            self.assertEqual(snap.frame_size, "1920x1080")
            self.assertEqual(snap.backend_name, "image")

            runner.reset_concerto_cache()
            runner.emergency_release()
            runner.stop(timeout_s=3.0)

            self.assertFalse(runner.is_alive)
            self.assertEqual(runner.get_snapshot().engine_state, "STOPPED")


class TestGuiWindowInit(unittest.TestCase):
    def test_tk_app_mounts_and_closes_cleanly(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"当前环境无可用图形显示: {exc}")
            return

        root.withdraw()
        app = OkWwGuiApp(root)
        root.update_idletasks()
        collected = app.config_panel.collect_settings()
        self.assertTrue(collected.dry_run)
        self.assertIn(
            collected.farm_mode,
            ("respawn_in_place", "restart_challenge", "restart_challenge_intro_wait"),
        )
        self.assertAlmostEqual(collected.boss_intro_wait_s, 13.0)
        app.config_panel.farm_mode_var.set("重新挑战（副本 Esc -> 重新挑战）")
        self.assertEqual(app.config_panel.collect_settings().farm_mode, "restart_challenge")
        app.config_panel.farm_mode_var.set("重新挑战（前摇等血条）")
        self.assertEqual(
            app.config_panel.collect_settings().farm_mode, "restart_challenge_intro_wait"
        )
        self.assertEqual(collected.absorb_spiral_loops, 3)
        self.assertGreaterEqual(collected.absorb_max_search_s, 21.0)
        # 验证统计徽章与清零按钮正常挂载并响应快照刷新
        from pc.gui.engine_runner import EngineSnapshot

        app.monitor_panel.update_snapshot(
            EngineSnapshot(
                engine_state="RUNNING",
                hotkey_running=True,
                active_runtime_s=3665.0,
                automation_started_at="2026-12-17 00:45:10",
                absorbed_echo_count=12,
            )
        )
        self.assertIn("01:01:05", app.monitor_panel.badge_runtime._val.cget("text"))
        self.assertIn("12 个", app.monitor_panel.badge_echoes._val.cget("text"))
        app._on_reset_stats()
        app._on_close()


if __name__ == "__main__":
    unittest.main()
