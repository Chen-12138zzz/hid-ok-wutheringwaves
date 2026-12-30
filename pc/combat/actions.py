"""高层战斗与战后走位吸收动作封装（统一经由 HumanizedController 下发）。"""

from __future__ import annotations

import logging
import random
import time
from typing import Callable, Optional, Sequence, Tuple

from pc.capture.window_utils import ClientRect, get_cursor_pos, get_foreground_client_rect
from pc.hid import HumanizedController, MouseButton

from .config import KeymapConfig

logger = logging.getLogger(__name__)


class CombatActions:
    """将战斗意图映射为自然化键鼠动作，所有持续按键均带 try...finally 安全松键。"""

    def __init__(
        self,
        controller: HumanizedController,
        keymap: Optional[KeymapConfig] = None,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
        get_cursor_pos_fn: Callable[[], Optional[Tuple[int, int]]] = get_cursor_pos,
        get_client_rect_fn: Callable[[], Optional[ClientRect]] = get_foreground_client_rect,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.ctrl = controller
        self.keymap = keymap or KeymapConfig()
        self._clock = clock_fn
        self._sleep = sleep_fn
        self._get_cursor_pos = get_cursor_pos_fn
        self._get_client_rect = get_client_rect_fn
        self._rng = rng or random.Random()

    def release_all(self) -> None:
        self.ctrl.release_all()

    def normal_attack(self, include_gap: bool = True) -> bool:
        ok, _ = self.ctrl.normal_attack(include_gap=include_gap)
        return ok

    def heavy_attack(self, hold_ms: Optional[float] = None) -> bool:
        ok, _ = self.ctrl.heavy_attack(hold_ms=hold_ms)
        if ok:
            self.ctrl.wait_action_gap()
        return ok

    def cast_resonance(self) -> bool:
        ok, _ = self.ctrl.key_tap(self.keymap.resonance, wait=True)
        if ok:
            self.ctrl.wait_action_gap()
        return ok

    def cast_echo(self) -> bool:
        ok, _ = self.ctrl.key_tap(self.keymap.echo, wait=True)
        if ok:
            self.ctrl.wait_action_gap()
        return ok

    def cast_liberation(self) -> bool:
        ok, _ = self.ctrl.key_tap(self.keymap.liberation, wait=True)
        if ok:
            self.ctrl.wait_action_gap()
        return ok

    def switch_slot(self, slot_idx: int) -> bool:
        if not 0 <= slot_idx < len(self.keymap.team_slots):
            raise ValueError(f"非法角色槽位索引: {slot_idx}")
        key = self.keymap.team_slots[slot_idx]
        ok, _ = self.ctrl.key_tap(key, wait=True)
        if ok:
            self.ctrl.wait_action_gap()
        return ok

    def toggle_lock_target(self) -> bool:
        ok, _ = self.ctrl.mouse_click(
            button=MouseButton.MIDDLE,
            allow_micro_jitter=False,
            wait=True,
        )
        return ok

    def recenter_camera(self) -> bool:
        """点击鼠标中键回正视角（用于战后走位寻声骸前）。"""
        return self.toggle_lock_target()

    def zoom_camera(self, steps: int) -> bool:
        return self.ctrl.mouse_wheel_smooth(steps)

    def pan_camera(self, dx: int, dy: int = 0) -> bool:
        ok, _ = self.ctrl.mouse_move_smooth(dx, dy)
        return ok

    def tap_interact_f(self) -> bool:
        ok, _ = self.ctrl.key_tap(self.keymap.interact, wait=True)
        return ok

    def tap_cancel_esc(self) -> bool:
        ok, _ = self.ctrl.key_tap(self.keymap.cancel, wait=True)
        return ok

    def scroll_interact_down(self, notches: int = 1) -> bool:
        return self.ctrl.mouse_wheel_smooth(-abs(int(notches)))

    def click_normalized_box(
        self,
        norm_box: Sequence[float],
        *,
        tolerance_px: int = 6,
        max_attempts: int = 7,
        is_active_fn: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """通过 ESP32-S3 相对 HID 鼠标闭环定位并左键点击 16:9 归一化矩形按钮。

        只读查询 Windows 光标坐标与游戏客户区位置，所有移动与点击均经由 HumanizedController 下发；
        点击前严格校验最终光标已落入目标按钮矩形内，防止误点旁侧“确认”按钮。
        """
        if len(norm_box) != 4:
            raise ValueError(f"norm_box 必须为 4 元组，收到: {norm_box!r}")

        rect = self._get_client_rect()
        if rect is None or rect.width <= 0 or rect.height <= 0:
            logger.warning("无法获取前台游戏窗口客户区矩形，取消 UI 点击。")
            return False

        x1, y1, x2, y2 = (float(v) for v in norm_box)
        if x2 < x1:
            x1, x2 = x2, x1
        if y2 < y1:
            y1, y2 = y2, y1

        bx1 = rect.left + int(round(x1 * rect.width))
        by1 = rect.top + int(round(y1 * rect.height))
        bx2 = rect.left + int(round(x2 * rect.width))
        by2 = rect.top + int(round(y2 * rect.height))
        bw = max(1, bx2 - bx1)
        bh = max(1, by2 - by1)

        # 在按钮中心 ±20% 宽、±15% 高范围内随机采样落点，避免每次点击完全同一像素
        target_x = int(round(bx1 + bw * (0.5 + self._rng.uniform(-0.20, 0.20))))
        target_y = int(round(by1 + bh * (0.5 + self._rng.uniform(-0.15, 0.15))))

        pos = self._get_cursor_pos()
        if pos is None:
            logger.warning("无法读取当前鼠标指针位置，取消 UI 点击。")
            return False
        cx, cy = pos

        gain_x = 1.0
        gain_y = 1.0
        stall_count = 0

        for _ in range(max(1, int(max_attempts))):
            if is_active_fn is not None and not is_active_fn():
                self.release_all()
                return False

            err_x = target_x - cx
            err_y = target_y - cy
            if abs(err_x) <= tolerance_px and abs(err_y) <= tolerance_px:
                break

            cmd_dx = int(round(err_x / gain_x))
            cmd_dy = int(round(err_y / gain_y))
            if err_x != 0 and cmd_dx == 0:
                cmd_dx = 1 if err_x > 0 else -1
            if err_y != 0 and cmd_dy == 0:
                cmd_dy = 1 if err_y > 0 else -1

            ok, _ = self.ctrl.mouse_move_smooth(cmd_dx, cmd_dy)
            if not ok:
                return False

            self._sleep(0.045)
            new_pos = self._get_cursor_pos()
            if new_pos is None:
                return False
            nx, ny = new_pos
            act_dx = nx - cx
            act_dy = ny - cy

            if act_dx == 0 and act_dy == 0:
                stall_count += 1
                if stall_count >= 2:
                    break
            else:
                stall_count = 0
                if abs(cmd_dx) >= 12 and abs(act_dx) >= 4 and (act_dx * cmd_dx) > 0:
                    gain_x = max(0.25, min(4.0, float(act_dx) / float(cmd_dx)))
                if abs(cmd_dy) >= 12 and abs(act_dy) >= 4 and (act_dy * cmd_dy) > 0:
                    gain_y = max(0.25, min(4.0, float(act_dy) / float(cmd_dy)))

            cx, cy = nx, ny

        if not (bx1 <= cx <= bx2 and by1 <= cy <= by2):
            logger.warning(
                "闭环移动后光标 (%d, %d) 未落入目标按钮区域 (%d, %d, %d, %d)，放弃点击以防误触。",
                cx,
                cy,
                bx1,
                by1,
                bx2,
                by2,
            )
            return False

        if is_active_fn is not None and not is_active_fn():
            self.release_all()
            return False

        self._sleep(self._rng.uniform(0.06, 0.12))
        ok, _ = self.ctrl.mouse_click(
            button=MouseButton.LEFT,
            allow_micro_jitter=False,
            wait=True,
        )
        return ok

    def direction_to_key(self, direction: str) -> str:
        mapping = {
            "w": self.keymap.move_forward,
            "forward": self.keymap.move_forward,
            "a": self.keymap.move_left,
            "left": self.keymap.move_left,
            "s": self.keymap.move_back,
            "back": self.keymap.move_back,
            "d": self.keymap.move_right,
            "right": self.keymap.move_right,
        }
        key = mapping.get(direction.strip().lower())
        if key is None:
            raise ValueError(f"不支持的移动方向: {direction!r}")
        return key

    def walk_direction(
        self,
        direction: str,
        duration_s: float,
        poll_abort_fn: Optional[Callable[[], Optional[str]]] = None,
        poll_interval_s: float = 0.025,
    ) -> str:
        """按住指定方向键走位，期间高频轮询中断条件，并在 finally 中严格松键。

        返回中断原因字符串；若自然走完设定时长，返回 `"completed"`；
        若下发被门禁/dry-run 拦截，返回 `"blocked"`。
        """
        key = self.direction_to_key(direction)
        if not self.ctrl.transport.key_down(key):
            return "blocked"

        reason = "completed"
        try:
            deadline = self._clock() + max(0.02, float(duration_s))
            while self._clock() < deadline:
                if poll_abort_fn is not None:
                    abort_reason = poll_abort_fn()
                    if abort_reason:
                        reason = abort_reason
                        break
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                self._sleep(min(poll_interval_s, remaining))
        finally:
            try:
                self.ctrl.transport.key_up(key)
            except Exception as exc:
                logger.warning("松开方向键 %r 失败，执行全清键: %s", key, exc)
                self.ctrl.release_all()

        return reason
