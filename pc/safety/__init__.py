"""PC 端安全防护层：前台窗口进程强校验与 F8/F9 全局热键控制。"""

from .foreground_guard import (
    DEFAULT_GAME_PROCESS,
    ForegroundGuard,
    ForegroundWindowInfo,
    get_foreground_window_info,
    get_process_name_by_pid,
)
from .hotkey import (
    GlobalHotkeyController,
    VK_F8,
    VK_F9,
)

__all__ = [
    "DEFAULT_GAME_PROCESS",
    "ForegroundGuard",
    "ForegroundWindowInfo",
    "GlobalHotkeyController",
    "VK_F8",
    "VK_F9",
    "get_foreground_window_info",
    "get_process_name_by_pid",
]
