"""第 2 阶段单元测试：ForegroundGuard、GlobalHotkeyController、窗口与 ROI 坐标、DXGI/WGC 采集器。"""

from __future__ import annotations

from pathlib import Path
import unittest

import numpy as np

from pc.capture import (
    ClientRect,
    DxgiCapturer,
    MonitorInfo,
    WgcCapturer,
    WindowTarget,
    crop_roi,
    find_monitor_for_rect,
    is_valid_16_9_frame,
    norm_to_pixel_box,
    pixel_to_norm_box,
)
from pc.hid import CmdCode, FrameDecoder, HidTransport
from pc.safety import (
    DEFAULT_GAME_PROCESS,
    ForegroundGuard,
    ForegroundWindowInfo,
    GlobalHotkeyController,
    VK_F8,
    VK_F9,
)
from pc.tools.calibrate_roi import draw_rois_on_frame, load_roi_config

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeSerial:
    def __init__(self) -> None:
        self.is_open = True
        self.written = bytearray()

    def write(self, data: bytes) -> int:
        self.written.extend(data)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.is_open = False


class _FakeDxgiCamera:
    def __init__(self, width: int = 1920, height: int = 1080) -> None:
        self.width = width
        self.height = height
        self.grab_regions: list = []
        self.next_frames: list = []
        self.raise_once = False
        self.released = False

    def grab(self, region=None):
        self.grab_regions.append(region)
        if self.raise_once:
            self.raise_once = False
            raise RuntimeError("Simulated DXGI COMError")
        if self.next_frames:
            return self.next_frames.pop(0)
        if region is None:
            return np.full((self.height, self.width, 3), 120, dtype=np.uint8)
        x1, y1, x2, y2 = region
        return np.full((y2 - y1, x2 - x1, 3), 120, dtype=np.uint8)

    def stop(self) -> None:
        pass

    def release(self) -> None:
        self.released = True


class TestForegroundGuard(unittest.TestCase):
    def test_match_and_focus_lost_edge(self) -> None:
        state = {
            "info": ForegroundWindowInfo(
                hwnd=1001,
                pid=42,
                process_name="client-win64-shipping.exe",
                title="Wuthering Waves",
                is_minimized=False,
            )
        }
        lost_events: list[ForegroundWindowInfo] = []
        guard = ForegroundGuard(
            allowed_processes=(DEFAULT_GAME_PROCESS,),
            on_focus_lost=lost_events.append,
            provider=lambda: state["info"],
        )

        self.assertTrue(guard.is_game_foreground())
        self.assertEqual(len(lost_events), 0)

        # 最小化时立即返回 False 并触发一次 focus_lost
        state["info"] = ForegroundWindowInfo(
            hwnd=1001,
            pid=42,
            process_name="client-win64-shipping.exe",
            title="Wuthering Waves",
            is_minimized=True,
        )
        self.assertFalse(guard())
        self.assertEqual(len(lost_events), 1)

        # 切换到其他窗口不再重复触发 focus_lost
        state["info"] = ForegroundWindowInfo(
            hwnd=2002,
            pid=99,
            process_name="explorer.exe",
            title="Desktop",
            is_minimized=False,
        )
        self.assertFalse(guard())
        self.assertEqual(len(lost_events), 1)

    def test_integration_with_hid_transport(self) -> None:
        active = {
            "info": ForegroundWindowInfo(
                hwnd=10, pid=1, process_name="client-win64-shipping.exe", title="WW"
            )
        }
        guard = ForegroundGuard(provider=lambda: active["info"])
        fake_ser = _FakeSerial()
        transport = HidTransport(port="COM_TEST", guard_fn=guard)
        transport._ser = fake_ser

        self.assertTrue(transport.key_tap("e", 60))

        # 模拟用户 Alt+Tab 切到桌面
        active["info"] = ForegroundWindowInfo(
            hwnd=20, pid=2, process_name="notepad.exe", title="Untitled"
        )
        self.assertFalse(transport.key_tap("r", 60))

        frames = FrameDecoder().feed(bytes(fake_ser.written))
        self.assertEqual([f.cmd for f in frames], [CmdCode.KEY_TAP, CmdCode.RELEASE_ALL])


class TestGlobalHotkeyController(unittest.TestCase):
    def test_f8_toggle_default_paused_and_f9_exit(self) -> None:
        pressed = {VK_F8: False, VK_F9: False}
        events: list[str] = []

        ctrl = GlobalHotkeyController(
            debounce_s=0.1,
            on_toggle=lambda running: events.append(f"toggle:{running}"),
            on_pause=lambda: events.append("pause"),
            on_exit=lambda: events.append("exit"),
            key_state_fn=lambda vk: pressed.get(vk, False),
        )

        # 默认启动后处于暂停态
        self.assertFalse(ctrl.is_running)
        self.assertFalse(ctrl.exit_requested)

        # 按下 F8 -> 运行态
        pressed[VK_F8] = True
        ctrl.poll_once(now=1.0)
        self.assertTrue(ctrl.is_running)
        self.assertEqual(events, ["toggle:True"])

        # 持续按住不重复翻转
        ctrl.poll_once(now=1.2)
        self.assertTrue(ctrl.is_running)

        # 松开再按 F8 -> 暂停态并触发 pause 回调
        pressed[VK_F8] = False
        ctrl.poll_once(now=1.25)
        pressed[VK_F8] = True
        ctrl.poll_once(now=1.35)
        self.assertFalse(ctrl.is_running)
        self.assertEqual(events, ["toggle:True", "pause", "toggle:False"])

        # 按 F9 -> 退出且无法再被 F8 恢复
        pressed[VK_F8] = False
        ctrl.poll_once(now=1.40)
        pressed[VK_F9] = True
        ctrl.poll_once(now=1.45)
        self.assertTrue(ctrl.exit_requested)
        self.assertFalse(ctrl.is_running)
        self.assertIn("exit", events)

        pressed[VK_F9] = False
        pressed[VK_F8] = True
        ctrl.poll_once(now=2.0)
        self.assertFalse(ctrl.is_running)


class TestWindowUtilsAndRoi(unittest.TestCase):
    def test_client_rect_16_9_validation(self) -> None:
        self.assertTrue(ClientRect(0, 0, 1920, 1080).is_valid_16_9())
        self.assertTrue(ClientRect(100, 50, 1380, 770).is_valid_16_9())  # 1280x720 窗口
        self.assertFalse(ClientRect(0, 0, 640, 360).is_valid_16_9())     # H < 720
        self.assertFalse(ClientRect(0, 0, 1920, 1200).is_valid_16_9())   # 16:10

    def test_dual_monitor_matching_and_local_region(self) -> None:
        monitors = [
            MonitorInfo(index=0, left=0, top=0, right=1920, bottom=1080, is_primary=True),
            MonitorInfo(index=1, left=1920, top=0, right=3840, bottom=1080, is_primary=False),
        ]
        win_on_second = ClientRect(left=2120, top=180, right=3400, bottom=900)  # 1280x720
        mon = find_monitor_for_rect(win_on_second, monitors)
        self.assertIsNotNone(mon)
        assert mon is not None
        self.assertEqual(mon.index, 1)
        self.assertFalse(mon.matches_full_bounds(win_on_second))
        self.assertEqual(mon.to_local_region(win_on_second), (200, 180, 1480, 900))

    def test_roi_16_9_yaml_matches_plan_1080p_and_720p(self) -> None:
        cfg = load_roi_config(REPO_ROOT / "pc" / "config" / "roi_16_9.yaml")
        rois = cfg["rois"]
        expected_keys = {
            "char_1_key",
            "char_2_key",
            "char_3_key",
            "box_resonance",
            "box_echo",
            "box_liberation",
            "box_concerto",
            "box_forte_full",
            "box_target_std",
            "box_target_scan",
            "box_boss_hp",
            "box_pickup_f",
            "box_f_search",
            "box_absorb_text",
            "box_retry_dialog",
            "box_retry_button",
            "box_confirm_button",
            "box_revive_dialog",
            "box_revive_title",
            "box_revive_confirm_button",
            "box_reward_dialog",
            "box_reward_title",
            "box_reward_cancel_button",
        }
        self.assertEqual(set(rois.keys()), expected_keys)

        # 对照 PLAN.md 第 5.1 节关键参考像素（1080p 与 720p）
        self.assertEqual(norm_to_pixel_box(rois["char_1_key"], 1920, 1080), (1738, 214, 1752, 230))
        self.assertEqual(norm_to_pixel_box(rois["box_concerto"], 1920, 1080), (716, 971, 779, 1034))
        self.assertEqual(norm_to_pixel_box(rois["box_concerto"], 1280, 720), (477, 647, 519, 689))
        self.assertEqual(norm_to_pixel_box(rois["box_pickup_f"], 1920, 1080), (1221, 545, 1240, 565))
        self.assertEqual(norm_to_pixel_box(rois["box_pickup_f"], 1280, 720), (814, 363, 827, 376))
        self.assertIn("echo_absorb", cfg["thresholds"])

        # 归一化往返与裁剪尺寸校验
        box_px = norm_to_pixel_box(rois["box_resonance"], 1920, 1080)
        roundtrip = pixel_to_norm_box(box_px, 1920, 1080, ndigits=4)
        for a, b in zip(rois["box_resonance"], roundtrip):
            self.assertAlmostEqual(a, b, delta=0.001)

        img = np.zeros((720, 1280, 3), dtype=np.uint8)
        patch = crop_roi(img, rois["box_liberation"])
        self.assertEqual(patch.shape, (37, 42, 3))

        annotated = draw_rois_on_frame(img, rois, selected_name="box_concerto", status_lines=["FG: OK"])
        self.assertEqual(annotated.shape, img.shape)
        self.assertEqual(int(img.max()), 0)  # 不修改原图


class TestCaptureBackends(unittest.TestCase):
    def test_dxgi_windowed_fullscreen_static_cache_and_recovery(self) -> None:
        monitors = [MonitorInfo(index=0, left=0, top=0, right=1920, bottom=1080, is_primary=True)]
        created_cams: list[_FakeDxgiCamera] = []

        def _factory(_idx: int) -> _FakeDxgiCamera:
            cam = _FakeDxgiCamera(1920, 1080)
            created_cams.append(cam)
            return cam

        current_target = {
            "target": WindowTarget(
                hwnd=555,
                pid=10,
                process_name="client-win64-shipping.exe",
                title="Wuthering Waves",
                client_rect=ClientRect(100, 80, 1380, 800),  # 1280x720 窗口模式
            )
        }

        cap = DxgiCapturer(
            retry_cooldown_s=0.05,
            camera_factory=_factory,
            window_finder=lambda: current_target["target"],
            monitor_lister=lambda: monitors,
        )
        cap.start()

        # 1. 窗口模式按客户区局部区域抓取
        frame1 = cap.grab()
        self.assertIsNotNone(frame1)
        assert frame1 is not None
        self.assertEqual(frame1.shape, (720, 1280, 3))
        self.assertEqual(created_cams[-1].grab_regions[-1], (100, 80, 1380, 800))

        # 2. DXGI 返回 None（画面静止无更新）时复用缓存帧
        created_cams[-1].next_frames.append(None)
        frame2 = cap.grab()
        self.assertIs(frame2, frame1)

        # 3. 切换为 1080p 全屏模式 -> region=None 抓整屏
        current_target["target"] = WindowTarget(
            hwnd=555,
            pid=10,
            process_name="client-win64-shipping.exe",
            title="Wuthering Waves",
            client_rect=ClientRect(0, 0, 1920, 1080),
        )
        frame3 = cap.grab()
        self.assertIsNotNone(frame3)
        assert frame3 is not None
        self.assertEqual(frame3.shape, (1080, 1920, 3))
        self.assertIsNone(created_cams[-1].grab_regions[-1])

        # 4. 窗口最小化/消失 -> 清空缓存并返回 None
        current_target["target"] = None
        self.assertIsNone(cap.grab())
        cap.stop()

    def test_wgc_bgra_to_bgr_conversion(self) -> None:
        class _FakeFrame:
            def __init__(self) -> None:
                self.frame_buffer = np.full((720, 1280, 4), 200, dtype=np.uint8)

        class _FakeControl:
            def __init__(self) -> None:
                self.stopped = False

            def stop(self) -> None:
                self.stopped = True

        class _FakeWindowsCapture:
            def __init__(self, **_kwargs) -> None:
                self.callbacks = {}

            def event(self, fn):
                self.callbacks[fn.__name__] = fn
                return fn

            def start(self) -> None:
                ctrl = _FakeControl()
                self.callbacks["on_frame_arrived"](_FakeFrame(), ctrl)

        class _FakeWgcMod:
            WindowsCapture = _FakeWindowsCapture

        cap = WgcCapturer(
            monitor_index=0,
            wgc_module_loader=lambda: _FakeWgcMod,
        )
        cap.start()
        # 等待 mock 线程交付帧
        if cap._thread is not None:
            cap._thread.join(timeout=1.0)
        # 线程结束后 _running 为 False，验证内部已成功校验并缓存 BGR 3 通道帧
        self.assertIsNotNone(cap._latest_frame)
        assert cap._latest_frame is not None
        self.assertTrue(is_valid_16_9_frame(cap._latest_frame))
        self.assertEqual(cap._latest_frame.shape, (720, 1280, 3))
        cap.stop()


if __name__ == "__main__":
    unittest.main()
