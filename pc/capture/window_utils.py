"""Win32 DPI 感知、显示器枚举、游戏窗口客户区定位与 16:9 归一化坐标换算。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
import sys
from typing import Iterable, List, Optional, Sequence, Tuple

import numpy as np

from pc.safety.foreground_guard import (
    DEFAULT_GAME_PROCESS,
    get_process_name_by_pid,
    get_window_title,
)

logger = logging.getLogger(__name__)

TARGET_ASPECT_RATIO = 16.0 / 9.0
DEFAULT_ASPECT_TOLERANCE = 0.02
MIN_VALID_HEIGHT = 720

_dpi_initialized = False


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
    ]


@dataclass(frozen=True)
class ClientRect:
    """窗口客户区在虚拟桌面坐标系下的真实物理像素矩形。"""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def aspect_ratio(self) -> float:
        if self.height <= 0:
            return 0.0
        return self.width / float(self.height)

    @property
    def center(self) -> Tuple[int, int]:
        return (self.left + self.width // 2, self.top + self.height // 2)

    def is_valid_16_9(
        self,
        min_height: int = MIN_VALID_HEIGHT,
        aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    ) -> bool:
        if self.width <= 0 or self.height < min_height:
            return False
        return abs(self.aspect_ratio - TARGET_ASPECT_RATIO) <= aspect_tolerance

    def to_tuple(self) -> Tuple[int, int, int, int]:
        return (self.left, self.top, self.right, self.bottom)


@dataclass(frozen=True)
class MonitorInfo:
    """物理显示器边界信息。"""

    index: int
    left: int
    top: int
    right: int
    bottom: int
    is_primary: bool

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    def contains_point(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom

    def to_local_region(self, rect: ClientRect) -> Optional[Tuple[int, int, int, int]]:
        """将桌面绝对坐标矩形转换为当前显示器局部坐标并裁剪至显示器边界。"""
        x1 = max(0, rect.left - self.left)
        y1 = max(0, rect.top - self.top)
        x2 = min(self.width, rect.right - self.left)
        y2 = min(self.height, rect.bottom - self.top)
        if x2 <= x1 or y2 <= y1:
            return None
        return (x1, y1, x2, y2)

    def matches_full_bounds(self, rect: ClientRect, tolerance: int = 2) -> bool:
        """判断客户区是否覆盖整块显示器（全屏 / 无边框全屏）。"""
        return (
            abs(rect.left - self.left) <= tolerance
            and abs(rect.top - self.top) <= tolerance
            and abs(rect.right - self.right) <= tolerance
            and abs(rect.bottom - self.bottom) <= tolerance
        )


@dataclass(frozen=True)
class WindowTarget:
    """定位到的目标游戏窗口信息。"""

    hwnd: int
    pid: int
    process_name: str
    title: str
    client_rect: ClientRect


def enable_dpi_awareness() -> bool:
    """启用 Per-Monitor Aware V2 DPI 感知，确保所有窗口坐标均为物理像素。"""
    global _dpi_initialized
    if _dpi_initialized:
        return True
    if sys.platform != "win32":
        _dpi_initialized = True
        return False

    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            _dpi_initialized = True
            return True
    except Exception:
        pass

    try:
        # 回退到 Windows 8.1+ PROCESS_PER_MONITOR_DPI_AWARE (2)
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        _dpi_initialized = True
        return True
    except Exception:
        pass

    try:
        ctypes.windll.user32.SetProcessDPIAware()
        _dpi_initialized = True
        return True
    except Exception as exc:
        logger.warning("启用 DPI 感知失败: %s", exc)
        return False


def list_monitors() -> List[MonitorInfo]:
    """枚举当前系统全部物理显示器（按主显示器优先排序，与 DXGI output_idx 对齐）。"""
    if sys.platform != "win32":
        return []

    enable_dpi_awareness()
    raw_monitors: List[MonitorInfo] = []

    monitor_enum_proc = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(_RECT),
        wintypes.LPARAM,
    )

    def _callback(hmon, _hdc, _lprc, _lparam) -> bool:
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            raw_monitors.append(
                MonitorInfo(
                    index=len(raw_monitors),
                    left=int(r.left),
                    top=int(r.top),
                    right=int(r.right),
                    bottom=int(r.bottom),
                    is_primary=bool(info.dwFlags & 1),
                )
            )
        return True

    ctypes.windll.user32.EnumDisplayMonitors(0, 0, monitor_enum_proc(_callback), 0)
    # 主显示器置前，其余保持枚举顺序，确保 index 与 DXGI 输出编号一致
    raw_monitors.sort(key=lambda m: (0 if m.is_primary else 1, m.index))
    return [
        MonitorInfo(
            index=i,
            left=m.left,
            top=m.top,
            right=m.right,
            bottom=m.bottom,
            is_primary=m.is_primary,
        )
        for i, m in enumerate(raw_monitors)
    ]


def get_client_rect(hwnd: int) -> Optional[ClientRect]:
    """获取窗口客户区在桌面坐标系下的物理像素矩形（自动剔除标题栏与边框）。"""
    if sys.platform != "win32" or not hwnd:
        return None

    enable_dpi_awareness()
    user32 = ctypes.windll.user32
    if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return None

    rc = _RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rc)):
        return None

    width = int(rc.right - rc.left)
    height = int(rc.bottom - rc.top)
    if width <= 0 or height <= 0:
        return None

    origin = _POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None

    return ClientRect(
        left=int(origin.x),
        top=int(origin.y),
        right=int(origin.x + width),
        bottom=int(origin.y + height),
    )


def get_cursor_pos() -> Optional[Tuple[int, int]]:
    """只读获取当前 Windows 桌面物理像素坐标系下的鼠标指针位置。"""
    if sys.platform != "win32":
        return None
    enable_dpi_awareness()
    pt = _POINT(0, 0)
    if not ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return None
    return (int(pt.x), int(pt.y))


def get_foreground_client_rect() -> Optional[ClientRect]:
    """只读获取当前前台窗口客户区物理像素矩形（用于 16:9 归一化 UI 坐标换算）。"""
    if sys.platform != "win32":
        return None
    enable_dpi_awareness()
    hwnd = int(ctypes.windll.user32.GetForegroundWindow())
    if not hwnd:
        return None
    return get_client_rect(hwnd)


def find_game_window(
    allowed_processes: Iterable[str] = (DEFAULT_GAME_PROCESS,),
    title_keywords: Optional[Iterable[str]] = None,
) -> Optional[WindowTarget]:
    """查找可见且未最小化的目标游戏主窗口（同进程多窗口时选客户区面积最大者）。"""
    if sys.platform != "win32":
        return None

    enable_dpi_awareness()
    allowed = {p.strip().lower() for p in allowed_processes if p and p.strip()}
    keywords = (
        tuple(k.strip().lower() for k in title_keywords if k and k.strip())
        if title_keywords
        else ()
    )

    user32 = ctypes.windll.user32
    candidates: List[WindowTarget] = []

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd, _lparam) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = get_process_name_by_pid(pid.value)
        if proc_name not in allowed:
            return True

        title = get_window_title(hwnd)
        if keywords and not any(kw in title.lower() for kw in keywords):
            return True

        rect = get_client_rect(int(hwnd))
        if rect is None or rect.width < 320 or rect.height < 180:
            return True

        candidates.append(
            WindowTarget(
                hwnd=int(hwnd),
                pid=int(pid.value),
                process_name=proc_name,
                title=title,
                client_rect=rect,
            )
        )
        return True

    user32.EnumWindows(enum_proc(_callback), 0)
    if not candidates:
        return None

    candidates.sort(key=lambda t: t.client_rect.width * t.client_rect.height, reverse=True)
    return candidates[0]


def find_monitor_for_rect(
    rect: ClientRect,
    monitors: Sequence[MonitorInfo],
) -> Optional[MonitorInfo]:
    """根据窗口中心点或最大重叠面积匹配其所在的物理显示器。"""
    if not monitors:
        return None

    cx, cy = rect.center
    for mon in monitors:
        if mon.contains_point(cx, cy):
            return mon

    # 若中心点越界，退化为计算交集面积最大者
    best_mon: Optional[MonitorInfo] = None
    best_area = 0
    for mon in monitors:
        ix1 = max(rect.left, mon.left)
        iy1 = max(rect.top, mon.top)
        ix2 = min(rect.right, mon.right)
        iy2 = min(rect.bottom, mon.bottom)
        area = max(0, ix2 - ix1) * max(0, iy2 - iy1)
        if area > best_area:
            best_area = area
            best_mon = mon

    return best_mon or monitors[0]


def norm_to_pixel_box(
    norm_box: Sequence[float],
    width: int,
    height: int,
) -> Tuple[int, int, int, int]:
    """将 16:9 归一化浮点坐标 [x1, y1, x2, y2] 换算为像素整数框。"""
    if len(norm_box) != 4:
        raise ValueError(f"ROI 坐标必须为 4 元组，收到: {norm_box!r}")
    if width <= 0 or height <= 0:
        raise ValueError(f"无效帧尺寸: width={width}, height={height}")

    x1, y1, x2, y2 = (float(v) for v in norm_box)
    px1 = max(0, min(width, int(round(x1 * width))))
    py1 = max(0, min(height, int(round(y1 * height))))
    px2 = max(0, min(width, int(round(x2 * width))))
    py2 = max(0, min(height, int(round(y2 * height))))

    if px2 < px1:
        px1, px2 = px2, px1
    if py2 < py1:
        py1, py2 = py2, py1
    return (px1, py1, px2, py2)


def pixel_to_norm_box(
    pixel_box: Sequence[int],
    width: int,
    height: int,
    ndigits: int = 4,
) -> Tuple[float, float, float, float]:
    """将像素坐标 [px1, py1, px2, py2] 转换为 16:9 归一化浮点坐标。"""
    if len(pixel_box) != 4:
        raise ValueError(f"像素框必须为 4 元组，收到: {pixel_box!r}")
    if width <= 0 or height <= 0:
        raise ValueError(f"无效帧尺寸: width={width}, height={height}")

    px1, py1, px2, py2 = (int(v) for v in pixel_box)
    if px2 < px1:
        px1, px2 = px2, px1
    if py2 < py1:
        py1, py2 = py2, py1

    nx1 = round(max(0.0, min(1.0, px1 / float(width))), ndigits)
    ny1 = round(max(0.0, min(1.0, py1 / float(height))), ndigits)
    nx2 = round(max(0.0, min(1.0, px2 / float(width))), ndigits)
    ny2 = round(max(0.0, min(1.0, py2 / float(height))), ndigits)
    return (nx1, ny1, nx2, ny2)


def crop_roi(frame: np.ndarray, norm_box: Sequence[float]) -> np.ndarray:
    """按归一化坐标从 BGR 图像中裁剪 ROI 子图。"""
    h, w = frame.shape[:2]
    px1, py1, px2, py2 = norm_to_pixel_box(norm_box, w, h)
    return frame[py1:py2, px1:px2]


def is_valid_16_9_frame(
    frame: Optional[np.ndarray],
    min_height: int = MIN_VALID_HEIGHT,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> bool:
    """校验捕获到的图像帧是否为有效 BGR 16:9 画面且高度 >= 720。"""
    if frame is None or not isinstance(frame, np.ndarray):
        return False
    if frame.ndim != 3 or frame.shape[2] != 3:
        return False
    h, w = frame.shape[:2]
    if h < min_height or w <= 0:
        return False
    return abs((w / float(h)) - TARGET_ASPECT_RATIO) <= aspect_tolerance
