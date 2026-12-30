"""角色阵亡“选择复苏物品”弹窗自动复活处理器。

检测到战斗中弹出“选择复苏物品”弹窗时，通过 ESP32-S3 相对 HID 鼠标闭环点击右下角“确认”按钮
立即复活角色；若复苏物品处于 60 秒冷却或已耗尽（点击确认后弹窗未关闭），则自动按 Esc 关闭
弹窗并返回战斗，避免角色原地停滞或反复误点。
"""

from __future__ import annotations

from enum import Enum
import logging
import random
import time
from typing import Callable, Optional, Sequence, Tuple

from pc.vision.revive_dialog import DEFAULT_REVIVE_CONFIRM_BUTTON_ROI
from pc.vision.state import CombatState

from .actions import CombatActions
from .config import AutoReviveConfig

logger = logging.getLogger(__name__)


class ReviveOutcome(str, Enum):
    """自动复活流程执行结果。"""

    DISABLED = "disabled"
    REVIVED = "revived"
    COOLDOWN_OR_EMPTY = "cooldown_or_empty"
    DIALOG_GONE = "dialog_gone"
    CANCELLED = "cancelled"


class ReviveHandler:
    """处理战斗中角色阵亡弹出的“选择复苏物品”弹窗。"""

    def __init__(
        self,
        actions: CombatActions,
        config: Optional[AutoReviveConfig] = None,
        confirm_button_roi: Sequence[float] = DEFAULT_REVIVE_CONFIRM_BUTTON_ROI,
        rng: Optional[random.Random] = None,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.actions = actions
        self.cfg = config or AutoReviveConfig()
        self.confirm_button_roi: Tuple[float, float, float, float] = (
            float(confirm_button_roi[0]),
            float(confirm_button_roi[1]),
            float(confirm_button_roi[2]),
            float(confirm_button_roi[3]),
        )
        self._rng = rng or random.Random()
        self._clock = clock_fn
        self._sleep = sleep_fn
        self._fail_cooldown_until: float = 0.0

    def reset(self) -> None:
        """重置失败冷却计时器。"""
        self._fail_cooldown_until = 0.0

    def _wait_dialog_dismiss(
        self,
        timeout_s: float,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
    ) -> str:
        """等待复活弹窗消失。返回 'dismissed' / 'timeout' / 'cancelled'。"""
        deadline = self._clock() + max(0.1, float(timeout_s))
        while self._clock() < deadline:
            if not is_active_fn():
                self.actions.release_all()
                return "cancelled"
            st = grab_state_fn()
            if st is not None and not st.has_revive_dialog:
                return "dismissed"
            remaining = deadline - self._clock()
            if remaining <= 0:
                break
            self._sleep(min(0.04, remaining))
        return "timeout"

    def _wait_hud_recover(
        self,
        timeout_s: float,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
    ) -> bool:
        """弹窗关闭后短暂等待队伍 HUD 恢复，返回是否未取消。"""
        deadline = self._clock() + max(0.1, float(timeout_s))
        while self._clock() < deadline:
            if not is_active_fn():
                self.actions.release_all()
                return False
            st = grab_state_fn()
            if st is not None and st.in_team:
                return True
            remaining = deadline - self._clock()
            if remaining <= 0:
                break
            self._sleep(min(0.04, remaining))
        return True

    def _dismiss_with_esc(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
    ) -> bool:
        """按 Esc 关闭无法复活的弹窗，返回是否未取消。"""
        if not is_active_fn():
            self.actions.release_all()
            return False
        if not self.actions.tap_cancel_esc():
            return False
        wait_res = self._wait_dialog_dismiss(1.0, grab_state_fn, is_active_fn)
        if wait_res == "cancelled":
            return False
        return self._wait_hud_recover(0.8, grab_state_fn, is_active_fn)

    def run(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
    ) -> ReviveOutcome:
        """执行自动复活闭环：点击“确认”复活，冷却/耗尽时按 Esc 关闭弹窗继续战斗。"""
        if not self.cfg.enabled:
            return ReviveOutcome.DISABLED
        if not is_active_fn():
            self.actions.release_all()
            return ReviveOutcome.CANCELLED

        # 1. 短暂等待弹窗动画稳定，期间若弹窗已自行消失则直接返回
        settle_deadline = self._clock() + self._rng.uniform(0.10, 0.16)
        while self._clock() < settle_deadline:
            if not is_active_fn():
                self.actions.release_all()
                return ReviveOutcome.CANCELLED
            st = grab_state_fn()
            if st is not None and not st.has_revive_dialog:
                return ReviveOutcome.DIALOG_GONE
            remaining = settle_deadline - self._clock()
            if remaining <= 0:
                break
            self._sleep(min(0.04, remaining))

        # 2. 若近期刚确认复苏物品处于 60 s 冷却或已耗尽，直接按 Esc 关闭弹窗避免反复空点
        now = self._clock()
        if now < self._fail_cooldown_until:
            logger.info(
                "[自动复活] 复苏物品处于冷却重试保护期（剩余 %.1f s），按 Esc 关闭弹窗继续战斗。",
                self._fail_cooldown_until - now,
            )
            ok = self._dismiss_with_esc(grab_state_fn, is_active_fn)
            return ReviveOutcome.COOLDOWN_OR_EMPTY if ok else ReviveOutcome.CANCELLED

        # 3. 通过 ESP32-S3 相对 HID 鼠标闭环点击右下角“确认”按钮
        max_retries = max(1, int(self.cfg.max_click_retries))
        for attempt in range(max_retries):
            if not is_active_fn():
                self.actions.release_all()
                return ReviveOutcome.CANCELLED

            fresh = grab_state_fn()
            if fresh is not None and not fresh.has_revive_dialog:
                if attempt == 0:
                    return ReviveOutcome.DIALOG_GONE
                self._fail_cooldown_until = 0.0
                if not self._wait_hud_recover(
                    self.cfg.recover_hud_timeout_s, grab_state_fn, is_active_fn
                ):
                    return ReviveOutcome.CANCELLED
                return ReviveOutcome.REVIVED

            logger.info(
                "[自动复活] 检测到“选择复苏物品”弹窗，通过 ESP32-S3 HID 点击“确认”复活 (尝试 %d/%d)...",
                attempt + 1,
                max_retries,
            )
            clicked = self.actions.click_normalized_box(
                self.confirm_button_roi,
                is_active_fn=is_active_fn,
            )
            if not clicked:
                if not is_active_fn():
                    return ReviveOutcome.CANCELLED
                self._sleep(0.10)
                continue

            dismiss_res = self._wait_dialog_dismiss(
                self.cfg.dismiss_timeout_s, grab_state_fn, is_active_fn
            )
            if dismiss_res == "cancelled":
                return ReviveOutcome.CANCELLED
            if dismiss_res == "dismissed":
                self._fail_cooldown_until = 0.0
                logger.info("[自动复活] 角色复活成功，等待队伍 HUD 恢复...")
                if not self._wait_hud_recover(
                    self.cfg.recover_hud_timeout_s, grab_state_fn, is_active_fn
                ):
                    return ReviveOutcome.CANCELLED
                return ReviveOutcome.REVIVED

        # 4. 点击“确认”后弹窗仍未消失（通常为 60 s 冷却中或复苏物品耗尽），按 Esc 关闭继续战斗
        logger.warning(
            "[自动复活] 点击“确认”后复活弹窗未关闭（可能处于 60 s 冷却或复苏物品不足），按 Esc 关闭弹窗继续战斗。"
        )
        self._fail_cooldown_until = self._clock() + max(1.0, float(self.cfg.fail_cooldown_s))
        ok = self._dismiss_with_esc(grab_state_fn, is_active_fn)
        return ReviveOutcome.COOLDOWN_OR_EMPTY if ok else ReviveOutcome.CANCELLED
