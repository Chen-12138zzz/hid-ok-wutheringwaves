"""PC 端画面采集包：DXGI 主采集、WGC 备用采集与 Win32 窗口/DPI 工具。"""

from __future__ import annotations

import logging
from typing import Iterable, Optional

from pc.safety.foreground_guard import DEFAULT_GAME_PROCESS

from .base import CaptureFrame, ScreenCapturer
from .dxgi_capture import DxgiCapturer
from .wgc_capture import WgcCapturer
from .window_utils import (
    ClientRect,
    DEFAULT_ASPECT_TOLERANCE,
    MIN_VALID_HEIGHT,
    MonitorInfo,
    TARGET_ASPECT_RATIO,
    WindowTarget,
    crop_roi,
    enable_dpi_awareness,
    find_game_window,
    find_monitor_for_rect,
    get_client_rect,
    get_cursor_pos,
    get_foreground_client_rect,
    is_valid_16_9_frame,
    list_monitors,
    norm_to_pixel_box,
    pixel_to_norm_box,
)

logger = logging.getLogger(__name__)


def create_capturer(
    backend: str = "auto",
    allowed_processes: Iterable[str] = (DEFAULT_GAME_PROCESS,),
    title_keywords: Optional[Iterable[str]] = None,
    target_fps: int = 30,
    enforce_16_9: bool = True,
    capture_monitor_index: Optional[int] = None,
) -> ScreenCapturer:
    """按配置创建画面采集器；`auto` 模式优先 DXGI，失败时回退 WGC。"""
    mode = backend.strip().lower()
    if mode == "dxgi":
        return DxgiCapturer(
            allowed_processes=allowed_processes,
            title_keywords=title_keywords,
            target_fps=target_fps,
            enforce_16_9=enforce_16_9,
            capture_monitor_index=capture_monitor_index,
        )

    if mode == "wgc":
        return WgcCapturer(
            allowed_processes=allowed_processes,
            title_keywords=title_keywords,
            monitor_index=capture_monitor_index,
            target_fps=target_fps,
            enforce_16_9=enforce_16_9,
        )

    if mode == "auto":
        dxgi = DxgiCapturer(
            allowed_processes=allowed_processes,
            title_keywords=title_keywords,
            target_fps=target_fps,
            enforce_16_9=enforce_16_9,
            capture_monitor_index=capture_monitor_index,
        )
        try:
            dxgi.start()
            return dxgi
        except Exception as exc:
            logger.warning("DXGI 采集初始化失败，尝试回退至 WGC 备用后端: %s", exc)
            dxgi.stop()
            wgc = WgcCapturer(
                allowed_processes=allowed_processes,
                title_keywords=title_keywords,
                monitor_index=capture_monitor_index,
                target_fps=target_fps,
                enforce_16_9=enforce_16_9,
            )
            wgc.start()
            return wgc

    raise ValueError(f"不支持的采集后端: {backend!r}（可选: auto / dxgi / wgc）")


__all__ = [
    "CaptureFrame",
    "ClientRect",
    "DEFAULT_ASPECT_TOLERANCE",
    "DxgiCapturer",
    "MIN_VALID_HEIGHT",
    "MonitorInfo",
    "ScreenCapturer",
    "TARGET_ASPECT_RATIO",
    "WgcCapturer",
    "WindowTarget",
    "create_capturer",
    "crop_roi",
    "enable_dpi_awareness",
    "find_game_window",
    "find_monitor_for_rect",
    "get_client_rect",
    "get_cursor_pos",
    "get_foreground_client_rect",
    "is_valid_16_9_frame",
    "list_monitors",
    "norm_to_pixel_box",
    "pixel_to_norm_box",
]
