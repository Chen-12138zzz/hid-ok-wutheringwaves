"""Windows Graphics Capture (WGC) 备用采集后端（基于 windows-capture）。

适用于双显卡笔记本（核显/独显交错渲染）导致 DXGI 初始化失败的场景。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Iterable, Optional

import numpy as np

from pc.safety.foreground_guard import DEFAULT_GAME_PROCESS

from .base import ScreenCapturer
from .window_utils import (
    DEFAULT_ASPECT_TOLERANCE,
    MIN_VALID_HEIGHT,
    WindowTarget,
    enable_dpi_awareness,
    find_game_window,
)

logger = logging.getLogger(__name__)


def _import_windows_capture() -> Any:
    try:
        import windows_capture  # type: ignore

        return windows_capture
    except ImportError as exc:
        raise RuntimeError(
            "未安装 WGC 备用采集依赖 `windows-capture`。如需启用 WGC 后端，请执行："
            "pip install windows-capture"
        ) from exc


class WgcCapturer(ScreenCapturer):
    """基于 Windows Graphics Capture 的备用画面采集器。"""

    def __init__(
        self,
        allowed_processes: Iterable[str] = (DEFAULT_GAME_PROCESS,),
        title_keywords: Optional[Iterable[str]] = None,
        window_name: Optional[str] = None,
        monitor_index: Optional[int] = None,
        target_fps: int = 30,
        min_height: int = MIN_VALID_HEIGHT,
        aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
        enforce_16_9: bool = True,
        window_finder: Optional[Callable[[], Optional[WindowTarget]]] = None,
        wgc_module_loader: Callable[[], Any] = _import_windows_capture,
    ) -> None:
        super().__init__(
            target_fps=target_fps,
            min_height=min_height,
            aspect_tolerance=aspect_tolerance,
            enforce_16_9=enforce_16_9,
        )
        self.allowed_processes = tuple(allowed_processes)
        self.title_keywords = tuple(title_keywords) if title_keywords else None
        self.window_name = window_name
        self.monitor_index = monitor_index

        self._window_finder = window_finder or (
            lambda: find_game_window(self.allowed_processes, self.title_keywords)
        )
        self._wgc_loader = wgc_module_loader

        self._lock = threading.Lock()
        self._latest_frame: Optional[np.ndarray] = None
        self._latest_ts: float = 0.0
        self._control: Any = None
        self._thread: Optional[threading.Thread] = None
        self._running = False

    @property
    def backend_name(self) -> str:
        return "wgc"

    def _resolve_capture_target(self) -> dict[str, Any]:
        if self.monitor_index is not None:
            self._last_is_fullscreen = True
            # windows-capture 的 monitor_index 从 1 开始计数
            return {"monitor_index": int(self.monitor_index) + 1}

        resolved_title = self.window_name
        if not resolved_title:
            target = self._window_finder()
            if target is None or not target.title:
                raise RuntimeError("未找到可见目标游戏窗口，无法启动 WGC 采集。")
            resolved_title = target.title

        self._last_is_fullscreen = False
        return {"window_name": resolved_title}

    def start(self) -> None:
        if self._running:
            return

        enable_dpi_awareness()
        wgc_mod = self._wgc_loader()
        target_kwargs = self._resolve_capture_target()

        capture = wgc_mod.WindowsCapture(
            cursor_capture=False,
            draw_border=False,
            **target_kwargs,
        )

        @capture.event
        def on_frame_arrived(frame: Any, capture_control: Any) -> None:
            self._control = capture_control
            buf = getattr(frame, "frame_buffer", None)
            if buf is None:
                return
            # WGC 原始帧通常为 BGRA (4 通道)，裁剪为标准 BGR 拷贝
            bgr = np.ascontiguousarray(buf[:, :, :3]) if buf.ndim == 3 and buf.shape[2] >= 3 else None
            valid = self.validate_frame(bgr)
            if valid is not None:
                with self._lock:
                    self._latest_frame = valid
                    self._latest_ts = time.monotonic()

        @capture.event
        def on_closed() -> None:
            logger.info("WGC 采集会话已关闭。")
            self._running = False

        self._running = True
        self._thread = threading.Thread(
            target=self._run_capture,
            args=(capture,),
            name="ok-ww-wgc-capture",
            daemon=True,
        )
        self._thread.start()

    def _run_capture(self, capture: Any) -> None:
        try:
            capture.start()
        except Exception as exc:
            logger.error("WGC 采集线程异常退出: %s", exc)
        finally:
            self._running = False

    def stop(self) -> None:
        self._running = False
        ctrl = self._control
        if ctrl is not None:
            try:
                ctrl.stop()
            except Exception as exc:
                logger.debug("停止 WGC 控制器异常: %s", exc)
            finally:
                self._control = None

        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

        with self._lock:
            self._latest_frame = None
            self._latest_ts = 0.0

    def grab(self) -> Optional[np.ndarray]:
        if not self._running:
            return None
        with self._lock:
            return self._latest_frame
