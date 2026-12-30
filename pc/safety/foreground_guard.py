"""Win32 前台窗口进程强校验（仅允许目标进程在前台时放行键鼠输出）。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
from pathlib import Path
import sys
from typing import Callable, Iterable, Optional

logger = logging.getLogger(__name__)

DEFAULT_GAME_PROCESS = "Client-Win64-Shipping.exe"

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


@dataclass(frozen=True)
class ForegroundWindowInfo:
    """当前前台窗口快照信息。"""

    hwnd: int
    pid: int
    process_name: str  # 小写进程文件名，如 "client-win64-shipping.exe"
    title: str
    is_minimized: bool = False


def get_process_name_by_pid(pid: int) -> str:
    """根据 Windows 进程 PID 读取进程文件名（小写）。"""
    if sys.platform != "win32" or pid <= 0:
        return ""

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""

    try:
        buf_len = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return Path(buf.value).name.lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def get_window_title(hwnd: int) -> str:
    """读取指定窗口句柄的标题文本。"""
    if sys.platform != "win32" or not hwnd:
        return ""
    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_foreground_window_info() -> ForegroundWindowInfo:
    """获取当前 Windows 前台窗口句柄、PID、进程名与最小化状态。"""
    if sys.platform != "win32":
        return ForegroundWindowInfo(hwnd=0, pid=0, process_name="", title="", is_minimized=False)

    user32 = ctypes.windll.user32
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return ForegroundWindowInfo(hwnd=0, pid=0, process_name="", title="", is_minimized=False)

    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc_name = get_process_name_by_pid(pid.value)
    title = get_window_title(hwnd)
    is_minimized = bool(user32.IsIconic(hwnd))
    return ForegroundWindowInfo(
        hwnd=hwnd,
        pid=int(pid.value),
        process_name=proc_name,
        title=title,
        is_minimized=is_minimized,
    )


class ForegroundGuard:
    """前台窗口进程白名单门禁。

    可直接作为 `guard_fn` 传入 `HidTransport`，每次键鼠指令下发前执行毫秒级校验。
    默认白名单仅为《鸣潮》客户端进程 `Client-Win64-Shipping.exe`。
    """

    def __init__(
        self,
        allowed_processes: Iterable[str] = (DEFAULT_GAME_PROCESS,),
        title_keywords: Optional[Iterable[str]] = None,
        on_focus_lost: Optional[Callable[[ForegroundWindowInfo], None]] = None,
        provider: Callable[[], ForegroundWindowInfo] = get_foreground_window_info,
    ) -> None:
        normalized = {p.strip().lower() for p in allowed_processes if p and p.strip()}
        if not normalized:
            raise ValueError("allowed_processes 不能为空。")
        self.allowed_processes = frozenset(normalized)
        self.title_keywords = (
            tuple(k.strip().lower() for k in title_keywords if k and k.strip())
            if title_keywords
            else ()
        )
        self._on_focus_lost = on_focus_lost
        self._provider = provider
        self._was_foreground = False
        self._last_info: Optional[ForegroundWindowInfo] = None

    @property
    def last_info(self) -> Optional[ForegroundWindowInfo]:
        return self._last_info

    def _matches(self, info: ForegroundWindowInfo) -> bool:
        if not info.hwnd or info.is_minimized:
            return False
        if info.process_name.lower() not in self.allowed_processes:
            return False
        if self.title_keywords:
            title_lower = info.title.lower()
            if not any(kw in title_lower for kw in self.title_keywords):
                return False
        return True

    def is_game_foreground(self) -> bool:
        """检查目标进程是否正处于前台且未最小化；由聚焦变为失焦时触发回调。"""
        info = self._provider()
        self._last_info = info
        allowed = self._matches(info)

        if self._was_foreground and not allowed:
            logger.warning(
                "目标窗口失去焦点，当前前台: process=%s, title=%r",
                info.process_name or "<unknown>",
                info.title,
            )
            if self._on_focus_lost is not None:
                try:
                    self._on_focus_lost(info)
                except Exception as exc:
                    logger.exception("on_focus_lost 回调异常: %s", exc)

        self._was_foreground = allowed
        return allowed

    def __call__(self) -> bool:
        return self.is_game_foreground()
