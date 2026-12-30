"""画面采集抽象基类（ScreenCapturer）与采集帧元数据定义。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
import time
from typing import Optional

import numpy as np

from .window_utils import DEFAULT_ASPECT_TOLERANCE, MIN_VALID_HEIGHT, is_valid_16_9_frame


@dataclass(frozen=True)
class CaptureFrame:
    """带时间戳与尺寸信息的单帧采集结果（标准 BGR 格式）。"""

    image: np.ndarray
    timestamp: float
    width: int
    height: int
    backend: str
    is_fullscreen: bool = False


class ScreenCapturer(ABC):
    """PC 端只读画面采集抽象基类。

    所有子类统一输出游戏客户区的 BGR 格式 `numpy.ndarray`，并在客户区不满足
    16:9 或高度低于 720（例如游戏最小化）时返回 None，避免下游视觉误判。
    """

    def __init__(
        self,
        target_fps: int = 30,
        min_height: int = MIN_VALID_HEIGHT,
        aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
        enforce_16_9: bool = True,
    ) -> None:
        self.target_fps = max(1, int(target_fps))
        self.min_height = int(min_height)
        self.aspect_tolerance = float(aspect_tolerance)
        self.enforce_16_9 = bool(enforce_16_9)
        self._last_is_fullscreen = False

    @property
    @abstractmethod
    def backend_name(self) -> str:
        """采集后端名称标识（如 'dxgi' / 'wgc'）。"""

    @abstractmethod
    def start(self) -> None:
        """初始化采集器资源。"""

    @abstractmethod
    def stop(self) -> None:
        """释放采集器资源。"""

    @abstractmethod
    def grab(self) -> Optional[np.ndarray]:
        """抓取一帧标准 BGR 客户区图像；目标不可用或分辨率无效时返回 None。"""

    def validate_frame(self, frame: Optional[np.ndarray]) -> Optional[np.ndarray]:
        """按配置校验帧格式与 16:9 约束。"""
        if frame is None or not isinstance(frame, np.ndarray):
            return None
        if frame.ndim != 3 or frame.shape[2] != 3:
            return None
        if self.enforce_16_9 and not is_valid_16_9_frame(
            frame,
            min_height=self.min_height,
            aspect_tolerance=self.aspect_tolerance,
        ):
            return None
        return frame

    def grab_frame(self) -> Optional[CaptureFrame]:
        """抓取一帧并封装为带时间戳的 CaptureFrame。"""
        img = self.grab()
        if img is None:
            return None
        h, w = img.shape[:2]
        return CaptureFrame(
            image=img,
            timestamp=time.monotonic(),
            width=w,
            height=h,
            backend=self.backend_name,
            is_fullscreen=self._last_is_fullscreen,
        )

    def __enter__(self) -> "ScreenCapturer":
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()
