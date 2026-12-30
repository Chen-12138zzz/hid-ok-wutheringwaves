"""战后误触“领取奖励”确认弹窗自动取消处理器。

检测到战斗结束或按 F 吸收声骸期间误触弹出“领取奖励”（消耗结晶波片）确认弹窗时，
优先通过 ESP32-S3 相对 HID 鼠标闭环精准点击左侧“取消”按钮（严格校验落点，绝不触碰右侧“确认”）；
若点击后弹窗仍未关闭，则复核弹窗仍在后再点按一次 Esc 兜底退出，并等待队伍 HUD 恢复。
"""

from __future__ import annotations

from enum import Enum
import logging
import random
import time
from typing import Callable, Optional, Sequence, Tuple

from pc.vision.reward_dialog import DEFAULT_REWARD_CANCEL_BUTTON_ROI
from pc.vision.state import CombatState

from .actions import CombatActions

logger = logging.getLogger(__name__)


class RewardCancelOutcome(str, Enum):
    """误触奖励弹窗取消流程执行结果。"""

    CANCELLED_DIALOG = "cancelled_dialog"
    DISMISSED_BY_ESC = "dismissed_by_esc"
    DIALOG_GONE = "dialog_gone"
    FAILED = "failed"
    ABORTED = "aborted"


class RewardCancelHandler:
    """处理战后或吸收声骸期间误触弹出的“领取奖励”确认弹窗。"""

    def __init__(
        self,
        actions: CombatActions,
        cancel_button_roi: Sequence[float] = DEFAULT_REWARD_CANCEL_BUTTON_ROI,
        max_click_retries: int = 2,
        dismiss_timeout_s: float = 1.0,
        recover_hud_timeout_s: float = 1.2,
        rng: Optional[random.Random] = None,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.actions = actions
        self.cancel_button_roi: Tuple[float, float, float, float] = (
            float(cancel_button_roi[0]),
            float(cancel_button_roi[1]),
            float(cancel_button_roi[2]),
            float(cancel_button_roi[3]),
        )
        self.max_click_retries = max(1, int(max_click_retries))
        self.dismiss_timeout_s = max(0.2, float(dismiss_timeout_s))
        self.recover_hud_timeout_s = max(0.2, float(recover_hud_timeout_s))
        self._rng = rng or random.Random()
        self._clock = clock_fn
        self._sleep = sleep_fn

    def _wait_dialog_dismiss(
        self,
        timeout_s: float,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
    ) -> str:
        """等待奖励弹窗消失。返回 'dismissed' / 'timeout' / 'aborted'。"""
        deadline = self._clock() + max(0.1, float(timeout_s))
        while self._clock() < deadline:
            if not is_active_fn():
                self.actions.release_all()
                return "aborted"
            st = grab_state_fn()
            if st is not None and not st.has_reward_dialog:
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
        """弹窗关闭后短暂等待队伍 HUD 恢复，返回是否未中断。"""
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

    def run(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
    ) -> RewardCancelOutcome:
        """执行误触“领取奖励”弹窗取消闭环：优先点击左侧“取消”，失败则 Esc 兜底。"""
        if not is_active_fn():
            self.actions.release_all()
            return RewardCancelOutcome.ABORTED

        # 1. 短暂等待弹窗动画稳定，期间若弹窗已自行关闭则直接返回
        settle_deadline = self._clock() + self._rng.uniform(0.10, 0.16)
        while self._clock() < settle_deadline:
            if not is_active_fn():
                self.actions.release_all()
                return RewardCancelOutcome.ABORTED
            st = grab_state_fn()
            if st is not None and not st.has_reward_dialog:
                return RewardCancelOutcome.DIALOG_GONE
            remaining = settle_deadline - self._clock()
            if remaining <= 0:
                break
            self._sleep(min(0.04, remaining))

        # 2. 通过 ESP32-S3 相对 HID 鼠标闭环点击左侧“取消”按钮
        for attempt in range(self.max_click_retries):
            if not is_active_fn():
                self.actions.release_all()
                return RewardCancelOutcome.ABORTED

            fresh = grab_state_fn()
            if fresh is not None and not fresh.has_reward_dialog:
                if attempt == 0:
                    return RewardCancelOutcome.DIALOG_GONE
                if not self._wait_hud_recover(
                    self.recover_hud_timeout_s, grab_state_fn, is_active_fn
                ):
                    return RewardCancelOutcome.ABORTED
                return RewardCancelOutcome.CANCELLED_DIALOG

            logger.warning(
                "[误触领奖] 检测到“领取奖励”弹窗，通过 ESP32-S3 HID 点击“取消” (尝试 %d/%d)...",
                attempt + 1,
                self.max_click_retries,
            )
            clicked = self.actions.click_normalized_box(
                self.cancel_button_roi,
                is_active_fn=is_active_fn,
            )
            if not clicked:
                if not is_active_fn():
                    return RewardCancelOutcome.ABORTED
                self._sleep(0.08)
                continue

            dismiss_res = self._wait_dialog_dismiss(
                self.dismiss_timeout_s, grab_state_fn, is_active_fn
            )
            if dismiss_res == "aborted":
                return RewardCancelOutcome.ABORTED
            if dismiss_res == "dismissed":
                logger.info("[误触领奖] 已点击“取消”关闭奖励弹窗，等待队伍 HUD 恢复...")
                if not self._wait_hud_recover(
                    self.recover_hud_timeout_s, grab_state_fn, is_active_fn
                ):
                    return RewardCancelOutcome.ABORTED
                return RewardCancelOutcome.CANCELLED_DIALOG

        # 3. 兜底：复核奖励弹窗仍在时点按一次 Esc 关闭，避免误触菜单
        if not is_active_fn():
            self.actions.release_all()
            return RewardCancelOutcome.ABORTED
        still_open = grab_state_fn()
        if still_open is not None and not still_open.has_reward_dialog:
            if not self._wait_hud_recover(
                self.recover_hud_timeout_s, grab_state_fn, is_active_fn
            ):
                return RewardCancelOutcome.ABORTED
            return RewardCancelOutcome.CANCELLED_DIALOG

        logger.warning("[误触领奖] 点击“取消”未关闭奖励弹窗，改按 Esc 兜底关闭。")
        if not self.actions.tap_cancel_esc():
            return RewardCancelOutcome.ABORTED
        esc_res = self._wait_dialog_dismiss(self.dismiss_timeout_s, grab_state_fn, is_active_fn)
        if esc_res == "aborted":
            return RewardCancelOutcome.ABORTED
        if esc_res == "dismissed":
            if not self._wait_hud_recover(
                self.recover_hud_timeout_s, grab_state_fn, is_active_fn
            ):
                return RewardCancelOutcome.ABORTED
            return RewardCancelOutcome.DISMISSED_BY_ESC
        return RewardCancelOutcome.FAILED
