"""全局热键控制器：F8 启动/暂停切换（默认暂停）与 F9 立即安全退出。"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# Windows 虚拟键码（Virtual-Key Codes）
VK_F8 = 0x77
VK_F9 = 0x78


def _win32_is_key_pressed(vk_code: int) -> bool:
    """通过 Win32 GetAsyncKeyState 查询按键当前是否被按下（不抢占系统快捷键）。"""
    if sys.platform != "win32":
        return False
    state = ctypes.windll.user32.GetAsyncKeyState(int(vk_code))
    return bool(state & 0x8000)


class GlobalHotkeyController:
    """后台监听 F8 / F9 全局热键，控制自动化运行态与安全退出。

    安全默认约定：
    - 启动后默认处于暂停态 (`is_running == False`)，必须手动按 F8 才会启动；
    - 再次按 F8 切回暂停态时，立即触发 `on_pause` 回调（用于下发 RELEASE_ALL）；
    - 按 F9 立即切回暂停态、标记 `exit_requested` 并触发 `on_pause` 与 `on_exit`。
    """

    def __init__(
        self,
        toggle_vk: int = VK_F8,
        exit_vk: int = VK_F9,
        poll_interval_s: float = 0.02,
        debounce_s: float = 0.18,
        on_toggle: Optional[Callable[[bool], None]] = None,
        on_pause: Optional[Callable[[], None]] = None,
        on_exit: Optional[Callable[[], None]] = None,
        key_state_fn: Callable[[int], bool] = _win32_is_key_pressed,
    ) -> None:
        self.toggle_vk = int(toggle_vk)
        self.exit_vk = int(exit_vk)
        self.poll_interval_s = max(0.005, float(poll_interval_s))
        self.debounce_s = max(0.05, float(debounce_s))
        self._on_toggle = on_toggle
        self._on_pause = on_pause
        self._on_exit = on_exit
        self._key_state_fn = key_state_fn

        self._running_event = threading.Event()  # 默认暂停 (False)
        self._exit_event = threading.Event()
        self._stop_thread_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._toggle_was_down = False
        self._exit_was_down = False
        self._last_toggle_ts = 0.0

    @property
    def is_running(self) -> bool:
        return self._running_event.is_set() and not self._exit_event.is_set()

    @property
    def exit_requested(self) -> bool:
        return self._exit_event.is_set()

    def start(self) -> None:
        """启动后台热键轮询线程。"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_thread_event.clear()
        # 记录初始按键态，避免启动瞬间长按 F8/F9 误触发
        self._toggle_was_down = self._key_state_fn(self.toggle_vk)
        self._exit_was_down = self._key_state_fn(self.exit_vk)
        self._thread = threading.Thread(
            target=self._poll_loop, name="ok-ww-hotkeys", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """停止后台热键轮询线程。"""
        self._stop_thread_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None

    def __enter__(self) -> "GlobalHotkeyController":
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()

    def pause(self) -> None:
        """强制切换至暂停态并触发 on_pause 回调。"""
        was_running = self._running_event.is_set()
        self._running_event.clear()
        if was_running:
            self._invoke_safe(self._on_pause, "on_pause")
            if self._on_toggle is not None:
                self._invoke_safe(lambda: self._on_toggle(False), "on_toggle")

    def resume(self) -> None:
        """切换至运行态（若尚未请求退出）。"""
        if self._exit_event.is_set():
            return
        if not self._running_event.is_set():
            self._running_event.set()
            if self._on_toggle is not None:
                self._invoke_safe(lambda: self._on_toggle(True), "on_toggle")

    def toggle(self) -> bool:
        """翻转运行 / 暂停态，返回切换后的运行状态。"""
        if self._exit_event.is_set():
            return False
        if self._running_event.is_set():
            self.pause()
            return False
        self.resume()
        return True

    def request_exit(self) -> None:
        """立即请求安全退出并清键。"""
        if self._exit_event.is_set():
            return
        self._running_event.clear()
        self._exit_event.set()
        self._invoke_safe(self._on_pause, "on_pause")
        self._invoke_safe(self._on_exit, "on_exit")

    def poll_once(self, now: Optional[float] = None) -> None:
        """执行单次热键边沿检测（便于后台线程循环与单元测试复用）。"""
        ts = time.monotonic() if now is None else now

        exit_down = bool(self._key_state_fn(self.exit_vk))
        if exit_down and not self._exit_was_down:
            logger.info("检测到全局退出热键 (F9)，触发安全退出。")
            self._exit_was_down = True
            self.request_exit()
            return
        self._exit_was_down = exit_down

        toggle_down = bool(self._key_state_fn(self.toggle_vk))
        if toggle_down and not self._toggle_was_down:
            if (ts - self._last_toggle_ts) >= self.debounce_s:
                self._last_toggle_ts = ts
                running = self.toggle()
                logger.info("检测到全局启停热键 (F8)，当前状态: %s", "运行中" if running else "已暂停")
        self._toggle_was_down = toggle_down

    def _poll_loop(self) -> None:
        while not self._stop_thread_event.wait(self.poll_interval_s):
            self.poll_once()
            if self._exit_event.is_set():
                break

    @staticmethod
    def _invoke_safe(callback: Optional[Callable[[], None]], name: str) -> None:
        if callback is None:
            return
        try:
            callback()
        except Exception as exc:
            logger.exception("热键回调 %s 执行异常: %s", name, exc)
