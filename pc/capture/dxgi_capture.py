"""DXGI Desktop Duplication 主采集后端（BetterCam 优先，自动兼容 dxcam）。

同时支持独占全屏、Flip-Model 全屏、无边框窗口与普通窗口模式，并支持多显示器自动追踪。
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from pc.safety.foreground_guard import DEFAULT_GAME_PROCESS

from .base import ScreenCapturer
from .window_utils import (
    DEFAULT_ASPECT_TOLERANCE,
    MIN_VALID_HEIGHT,
    MonitorInfo,
    WindowTarget,
    enable_dpi_awareness,
    find_game_window,
    find_monitor_for_rect,
    list_monitors,
)

logger = logging.getLogger(__name__)


def _default_dxgi_camera_factory(output_idx: int) -> Any:
    """加载 BetterCam 或 dxcam 并创建输出 BGR 格式的 DXGI 采集实例。"""
    last_err: Optional[Exception] = None
    for mod_name in ("bettercam", "dxcam"):
        try:
            mod = __import__(mod_name)
            cam = mod.create(output_idx=output_idx, output_color="BGR")
            if cam is not None:
                logger.info("已初始化 DXGI 采集器 (%s, output_idx=%d)", mod_name, output_idx)
                return cam
        except Exception as exc:
            last_err = exc
            logger.debug("尝试初始化 %s(output_idx=%d) 失败: %s", mod_name, output_idx, exc)

    raise RuntimeError(
        f"无法初始化 DXGI 采集后端（bettercam/dxcam），output_idx={output_idx}。"
        f"原始错误: {last_err}"
    )


class DxgiCapturer(ScreenCapturer):
    """基于 DXGI Desktop Duplication 的主画面采集器。"""

    def __init__(
        self,
        allowed_processes: Iterable[str] = (DEFAULT_GAME_PROCESS,),
        title_keywords: Optional[Iterable[str]] = None,
        target_fps: int = 30,
        min_height: int = MIN_VALID_HEIGHT,
        aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
        enforce_16_9: bool = True,
        capture_monitor_index: Optional[int] = None,
        retry_cooldown_s: float = 0.35,
        camera_factory: Callable[[int], Any] = _default_dxgi_camera_factory,
        window_finder: Optional[Callable[[], Optional[WindowTarget]]] = None,
        monitor_lister: Callable[[], List[MonitorInfo]] = list_monitors,
    ) -> None:
        super().__init__(
            target_fps=target_fps,
            min_height=min_height,
            aspect_tolerance=aspect_tolerance,
            enforce_16_9=enforce_16_9,
        )
        self.allowed_processes = tuple(allowed_processes)
        self.title_keywords = tuple(title_keywords) if title_keywords else None
        self.capture_monitor_index = capture_monitor_index
        self.retry_cooldown_s = max(0.05, float(retry_cooldown_s))

        self._camera_factory = camera_factory
        self._window_finder = window_finder or (
            lambda: find_game_window(self.allowed_processes, self.title_keywords)
        )
        self._monitor_lister = monitor_lister

        self._camera: Any = None
        self._active_output_idx: Optional[int] = None
        self._monitors_cache: List[MonitorInfo] = []
        self._monitors_ts: float = 0.0
        self._next_retry_ts: float = 0.0

        self._last_frame: Optional[np.ndarray] = None
        self._last_region_sig: Optional[Tuple[int, Optional[Tuple[int, int, int, int]]]] = None
        self._started = False

    @property
    def backend_name(self) -> str:
        return "dxgi"

    def start(self) -> None:
        if self._started:
            return
        enable_dpi_awareness()
        self._refresh_monitors(force=True)
        if self.capture_monitor_index is not None:
            self._ensure_camera(self.capture_monitor_index)
        self._started = True

    def stop(self) -> None:
        self._release_camera()
        self._last_frame = None
        self._last_region_sig = None
        self._started = False

    def _refresh_monitors(self, force: bool = False) -> Sequence[MonitorInfo]:
        now = time.monotonic()
        if force or not self._monitors_cache or (now - self._monitors_ts) > 1.0:
            self._monitors_cache = self._monitor_lister()
            self._monitors_ts = now
        return self._monitors_cache

    def _release_camera(self) -> None:
        if self._camera is not None:
            try:
                if hasattr(self._camera, "stop"):
                    self._camera.stop()
                if hasattr(self._camera, "release"):
                    self._camera.release()
            except Exception as exc:
                logger.debug("释放 DXGI 采集器异常: %s", exc)
            finally:
                self._camera = None
                self._active_output_idx = None

    def _ensure_camera(self, output_idx: int) -> Any:
        if self._camera is not None and self._active_output_idx == output_idx:
            return self._camera

        self._release_camera()
        self._camera = self._camera_factory(output_idx)
        self._active_output_idx = output_idx
        self._last_frame = None
        self._last_region_sig = None
        return self._camera

    def _invalidate_cache(self) -> None:
        self._last_frame = None
        self._last_region_sig = None

    def _grab_from_camera(
        self,
        output_idx: int,
        region: Optional[Tuple[int, int, int, int]],
        hwnd: int,
    ) -> Optional[np.ndarray]:
        now = time.monotonic()
        if now < self._next_retry_ts:
            return None

        try:
            cam = self._ensure_camera(output_idx)
            # 校验区域是否在当前 DXGI 输出分辨率范围内
            if region is not None:
                cam_w = int(getattr(cam, "width", 0) or 0)
                cam_h = int(getattr(cam, "height", 0) or 0)
                if cam_w > 0 and cam_h > 0:
                    x1 = max(0, min(cam_w, region[0]))
                    y1 = max(0, min(cam_h, region[1]))
                    x2 = max(0, min(cam_w, region[2]))
                    y2 = max(0, min(cam_h, region[3]))
                    if x2 <= x1 or y2 <= y1:
                        self._invalidate_cache()
                        return None
                    region = (x1, y1, x2, y2)

            frame = cam.grab(region=region) if region is not None else cam.grab()
        except Exception as exc:
            logger.warning(
                "DXGI 抓取失败（可能发生全屏分辨率切换或设备丢失），将自动重建: %s",
                exc,
            )
            self._release_camera()
            self._invalidate_cache()
            self._next_retry_ts = time.monotonic() + self.retry_cooldown_s
            return None

        sig = (hwnd, region)
        if frame is None:
            # DXGI 在画面静止无脏矩形时会返回 None；若窗口区域未变则复用最近有效帧
            if self._last_frame is not None and self._last_region_sig == sig:
                return self._last_frame
            return None

        valid = self.validate_frame(frame)
        if valid is None:
            self._invalidate_cache()
            return None

        self._last_frame = valid
        self._last_region_sig = sig
        return valid

    def grab(self) -> Optional[np.ndarray]:
        if not self._started:
            self.start()

        # 整屏预览模式（例如校准工具在未启动游戏时预览屏幕）
        if self.capture_monitor_index is not None:
            self._last_is_fullscreen = True
            return self._grab_from_camera(
                output_idx=self.capture_monitor_index,
                region=None,
                hwnd=0,
            )

        target = self._window_finder()
        if target is None:
            self._invalidate_cache()
            return None

        rect = target.client_rect
        if self.enforce_16_9 and not rect.is_valid_16_9(
            min_height=self.min_height,
            aspect_tolerance=self.aspect_tolerance,
        ):
            self._invalidate_cache()
            return None

        monitors = self._refresh_monitors()
        mon = find_monitor_for_rect(rect, monitors)
        if mon is None:
            self._invalidate_cache()
            return None

        is_fullscreen = mon.matches_full_bounds(rect)
        self._last_is_fullscreen = is_fullscreen

        if is_fullscreen:
            return self._grab_from_camera(output_idx=mon.index, region=None, hwnd=target.hwnd)

        local_region = mon.to_local_region(rect)
        if local_region is None:
            self._invalidate_cache()
            return None

        return self._grab_from_camera(
            output_idx=mon.index,
            region=local_region,
            hwnd=target.hwnd,
        )
