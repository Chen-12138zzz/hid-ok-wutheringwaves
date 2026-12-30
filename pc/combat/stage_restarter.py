"""副本关卡重新挑战控制器（按 Esc -> 视觉确认弹窗 -> ESP32-S3 HID 点击“重新挑战” -> 等待重进与短距前移接怪）。"""

from __future__ import annotations

from enum import Enum
import logging
import random
import time
from typing import Callable, Optional, Sequence, Tuple

from pc.vision.retry_dialog import DEFAULT_RETRY_BUTTON_ROI
from pc.vision.state import CombatState

from .actions import CombatActions
from .config import FarmMode, FarmingConfig
from .reward_cancel import RewardCancelHandler, RewardCancelOutcome

logger = logging.getLogger(__name__)


class RestartOutcome(str, Enum):
    """副本重新挑战流程执行结果。"""

    DISABLED = "disabled"
    RESTARTED = "restarted"
    REENTERED_COMBAT = "reentered_combat"
    DIALOG_NOT_FOUND = "dialog_not_found"
    CLICK_FAILED = "click_failed"
    RELOAD_TIMEOUT = "reload_timeout"
    CANCELLED = "cancelled"


class StageRestarter:
    """在“重新挑战模式”下执行战后 Esc -> 点击“重新挑战” -> 等待重进关卡完整闭环。"""

    def __init__(
        self,
        actions: CombatActions,
        config: Optional[FarmingConfig] = None,
        retry_button_roi: Sequence[float] = DEFAULT_RETRY_BUTTON_ROI,
        reward_handler: Optional[RewardCancelHandler] = None,
        rng: Optional[random.Random] = None,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.actions = actions
        self.cfg = config or FarmingConfig()
        self.retry_button_roi: Tuple[float, float, float, float] = (
            float(retry_button_roi[0]),
            float(retry_button_roi[1]),
            float(retry_button_roi[2]),
            float(retry_button_roi[3]),
        )
        self._rng = rng or random.Random()
        self._clock = clock_fn
        self._sleep = sleep_fn
        self.reward_handler = reward_handler or RewardCancelHandler(
            actions=actions,
            rng=self._rng,
            clock_fn=self._clock,
            sleep_fn=self._sleep,
        )

    def _sleep_poll(
        self,
        duration_s: float,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
        stop_on_combat: bool = True,
        stop_on_reward_dialog: bool = False,
        require_enemy_hp: bool = False,
    ) -> Tuple[Optional[str], Optional[CombatState]]:
        """分段等待并实时监测取消信号、重新进战与误触奖励弹窗。"""
        deadline = self._clock() + max(0.0, float(duration_s))
        last_state: Optional[CombatState] = None
        target_only_streak = 0
        while self._clock() < deadline:
            if not is_active_fn():
                return "cancelled", last_state
            st = grab_state_fn()
            if st is not None:
                last_state = st
                if stop_on_reward_dialog and st.has_reward_dialog:
                    return "reward_dialog", st
                if stop_on_combat and st.in_team:
                    if st.has_enemy_hp:
                        return "combat", st
                    if not require_enemy_hp and st.has_target:
                        target_only_streak += 1
                        if target_only_streak >= 2:
                            return "combat", st
                    else:
                        target_only_streak = 0
                else:
                    target_only_streak = 0
            remaining = deadline - self._clock()
            if remaining <= 0:
                break
            self._sleep(min(0.04, remaining))
        return None, last_state

    def _open_retry_dialog(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
    ) -> Tuple[str, Optional[CombatState]]:
        """按 Esc 呼出“确认离开 / 重新挑战”弹窗；若误开大世界主菜单则自动按 Esc 关闭并返回失败。"""
        initial = grab_state_fn()
        if initial is not None:
            if initial.has_retry_dialog:
                return "found", initial
            if initial.has_revive_dialog:
                return "revive_needed", initial
            if initial.has_reward_dialog:
                logger.warning("[重新挑战] 呼出重开弹窗前检测到误触“领取奖励”弹窗，先点击取消。")
                res = self.reward_handler.run(grab_state_fn, is_active_fn)
                if res == RewardCancelOutcome.ABORTED:
                    return "cancelled", initial

        overall_deadline = self._clock() + max(0.8, float(self.cfg.dialog_wait_timeout_s))
        for attempt in range(max(1, int(self.cfg.max_esc_retries))):
            if not is_active_fn():
                self.actions.release_all()
                return "cancelled", None

            logger.info("[重新挑战] 按 Esc 呼出关卡菜单 (尝试 %d/%d)...", attempt + 1, self.cfg.max_esc_retries)
            if not self.actions.tap_cancel_esc():
                return "cancelled", None

            rem_total = overall_deadline - self._clock()
            if rem_total <= 0:
                break
            per_try = min(1.3, rem_total)
            try_deadline = self._clock() + per_try
            last_st: Optional[CombatState] = None
            non_team_since: Optional[float] = None

            while self._clock() < try_deadline:
                if not is_active_fn():
                    self.actions.release_all()
                    return "cancelled", last_st
                st = grab_state_fn()
                if st is not None:
                    last_st = st
                    if st.has_revive_dialog:
                        return "revive_needed", st
                    if st.has_reward_dialog:
                        logger.warning("[重新挑战] 等待重开弹窗期间检测到误触“领取奖励”弹窗，立即取消。")
                        res = self.reward_handler.run(grab_state_fn, is_active_fn)
                        if res == RewardCancelOutcome.ABORTED:
                            return "cancelled", st
                        non_team_since = None
                        break
                    if st.has_retry_dialog:
                        logger.info("[重新挑战] 已视觉确认“确认离开 / 重新挑战”弹窗。")
                        return "found", st
                    if not st.in_team:
                        if non_team_since is None:
                            non_team_since = self._clock()
                    else:
                        non_team_since = None
                self._sleep(0.04)

            # 若按 Esc 后队伍 HUD 已消失超过 1.0 s 仍未见到“重新挑战”弹窗，极可能身处大世界打开了主菜单
            if (
                last_st is not None
                and not last_st.in_team
                and non_team_since is not None
                and (self._clock() - non_team_since) >= 1.0
            ):
                logger.warning(
                    "[重新挑战] 按 Esc 后未检测到“重新挑战”弹窗（疑似身处大世界而非副本关卡），按 Esc 关闭菜单并中止重开。"
                )
                self.actions.tap_cancel_esc()
                self._sleep_poll(0.8, grab_state_fn, is_active_fn, stop_on_combat=False)
                return "not_found", last_st

        return "not_found", None

    def _click_retry_button(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
    ) -> Tuple[str, bool]:
        """等待弹窗动画稳定后通过 ESP32-S3 闭环移动并点击“重新挑战”，校验弹窗关闭。

        返回 (result_code, saw_loading_on_dismiss)。
        """
        settle_s = self._rng.uniform(0.14, 0.22)
        abort, _ = self._sleep_poll(settle_s, grab_state_fn, is_active_fn, stop_on_combat=False)
        if abort == "cancelled":
            self.actions.release_all()
            return "cancelled", False

        clicked_once = False
        max_clicks = 3
        for click_try in range(max_clicks):
            if not is_active_fn():
                self.actions.release_all()
                return "cancelled", False
            fresh = grab_state_fn()
            if fresh is not None and not fresh.has_retry_dialog:
                if clicked_once or not fresh.in_team:
                    return "clicked", (not fresh.in_team)
                logger.warning("[重新挑战] 点击前弹窗已自行关闭并回到队伍 HUD，判定点击未触发。")
                return "click_failed", False

            logger.info(
                "[重新挑战] 通过 ESP32-S3 HID 闭环点击“重新挑战”按钮 (尝试 %d/%d)...",
                click_try + 1,
                max_clicks,
            )
            ok = self.actions.click_normalized_box(
                self.retry_button_roi,
                is_active_fn=is_active_fn,
            )
            if not ok:
                if not is_active_fn():
                    return "cancelled", False
                self._sleep(0.14)
                continue
            clicked_once = True

            # 等待弹窗消失（确认点击生效）
            dismiss_deadline = self._clock() + 1.5
            while self._clock() < dismiss_deadline:
                if not is_active_fn():
                    self.actions.release_all()
                    return "cancelled", False
                after = grab_state_fn()
                if after is not None and not after.has_retry_dialog:
                    saw_loading = not after.in_team
                    logger.info(
                        "[重新挑战] 弹窗已关闭 (saw_loading=%s)，开始等待关卡重新加载...",
                        saw_loading,
                    )
                    return "clicked", saw_loading
                self._sleep(0.04)

        return "click_failed", False

    def _wait_for_stage_reload(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
        *,
        initial_saw_loading: bool = False,
    ) -> Tuple[str, Optional[CombatState]]:
        """等待点击“重新挑战”后的真实加载黑屏（>= min_loading_s）结束并连续稳定恢复队伍 HUD。"""
        start_ts = self._clock()
        deadline = start_ts + max(2.0, float(self.cfg.reload_timeout_s))
        reload_start_limit = max(0.8, float(self.cfg.reload_start_timeout_s))
        min_loading_s = max(0.05, float(getattr(self.cfg, "min_loading_s", 1.0)))
        loading_since: Optional[float] = start_ts if initial_saw_loading else None
        saw_loading = False
        stable_team_frames = 0
        last_state: Optional[CombatState] = None

        while self._clock() < deadline:
            if not is_active_fn():
                self.actions.release_all()
                return "cancelled", last_state
            st = grab_state_fn()
            if st is not None:
                last_state = st
                if st.has_revive_dialog:
                    return "revive_needed", st
                if not st.in_team and not st.has_retry_dialog:
                    now_t = self._clock()
                    if loading_since is None:
                        loading_since = now_t
                    if (now_t - loading_since) >= min_loading_s:
                        saw_loading = True
                    stable_team_frames = 0
                elif st.in_team and saw_loading:
                    stable_team_frames += 1
                    if stable_team_frames >= 2:
                        # 仅在观测到真实敌人血条时直接判进战，避免吸收金光/出生点特效假阳性
                        if st.has_enemy_hp:
                            logger.info(
                                "[重新挑战] 关卡重进完成并已进入战斗 (耗时 %.1f s)。",
                                self._clock() - start_ts,
                            )
                            return "combat", st
                        logger.info(
                            "[重新挑战] 关卡重进完成，队伍 HUD 已恢复 (耗时 %.1f s)。",
                            self._clock() - start_ts,
                        )
                        return "reloaded", st
                else:
                    # 非队伍界面持续不足 min_loading_s 即回到队伍 HUD（例如弹窗关闭淡出仅 0.4 s）-> 视为未真正重载
                    if loading_since is not None and not saw_loading:
                        logger.warning(
                            "[重新挑战] 非队伍界面仅持续 %.2f s (< %.2f s) 即回到队伍 HUD，疑似仅关闭弹窗未触发重载。",
                            self._clock() - loading_since,
                            min_loading_s,
                        )
                    loading_since = None
                    stable_team_frames = 0
                    if (self._clock() - start_ts) >= reload_start_limit:
                        logger.warning(
                            "[重新挑战] 点击后 %.1f s 内未进入加载画面（持续处于队伍 HUD），判定重开未生效。",
                            reload_start_limit,
                        )
                        return "not_started", st
            self._sleep(0.05)

        logger.warning("[重新挑战] 等待关卡加载恢复队伍 HUD 超时 (%.1f s)。", self.cfg.reload_timeout_s)
        return "timeout", last_state

    def run(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
        *,
        dialog_already_open: bool = False,
    ) -> RestartOutcome:
        """执行完整副本“重新挑战”重进流程。"""
        if not self.cfg.mode.is_restart_mode:
            return RestartOutcome.DISABLED

        # 0. 若入口已处于“重新挑战”弹窗，跳过缓冲与按 Esc，直接点击；若误触“领取奖励”弹窗则先取消
        if not dialog_already_open:
            probe = grab_state_fn()
            if probe is not None:
                if probe.has_retry_dialog:
                    dialog_already_open = True
                elif probe.has_reward_dialog:
                    logger.warning("[重新挑战] 入口检测到误触“领取奖励”弹窗，先点击取消。")
                    res = self.reward_handler.run(grab_state_fn, is_active_fn)
                    if res == RewardCancelOutcome.ABORTED:
                        return RestartOutcome.CANCELLED

        # 1. 战后/吸收后短缓冲（不因吸收特效/场景红金光假阳性中断重开，但若延迟弹出“领取奖励”则立刻取消）
        if not dialog_already_open and self.cfg.restart_delay_s > 0:
            abort, _ = self._sleep_poll(
                self.cfg.restart_delay_s,
                grab_state_fn,
                is_active_fn,
                stop_on_combat=False,
                stop_on_reward_dialog=True,
            )
            if abort == "cancelled":
                self.actions.release_all()
                return RestartOutcome.CANCELLED
            if abort == "reward_dialog":
                logger.warning("[重新挑战] 战后缓冲期间检测到误触“领取奖励”弹窗，先点击取消。")
                res = self.reward_handler.run(grab_state_fn, is_active_fn)
                if res == RewardCancelOutcome.ABORTED:
                    return RestartOutcome.CANCELLED

        # 2. 按 Esc 呼出并视觉确认“确认离开 / 重新挑战”弹窗
        if not dialog_already_open:
            open_res, _ = self._open_retry_dialog(grab_state_fn, is_active_fn)
            if open_res == "cancelled":
                return RestartOutcome.CANCELLED
            if open_res != "found":
                return RestartOutcome.DIALOG_NOT_FOUND

        # 3. 闭环移动鼠标并点击“重新挑战”
        click_res, saw_loading = self._click_retry_button(grab_state_fn, is_active_fn)
        if click_res == "cancelled":
            return RestartOutcome.CANCELLED
        if click_res != "clicked":
            return RestartOutcome.CLICK_FAILED

        # 4. 等待加载画面结束并连续稳定恢复队伍 HUD
        reload_res, _ = self._wait_for_stage_reload(
            grab_state_fn,
            is_active_fn,
            initial_saw_loading=saw_loading,
        )
        if reload_res == "cancelled":
            return RestartOutcome.CANCELLED
        if reload_res == "combat":
            return RestartOutcome.REENTERED_COMBAT
        if reload_res == "not_started":
            return RestartOutcome.CLICK_FAILED
        if reload_res != "reloaded":
            return RestartOutcome.RELOAD_TIMEOUT

        # 5. 关卡重载完成后短稳定等待 + 可选短距前移 W 靠近 Boss 触发开怪
        settle_abort, latest = self._sleep_poll(
            self._rng.uniform(0.20, 0.32),
            grab_state_fn,
            is_active_fn,
            stop_on_combat=True,
            require_enemy_hp=True,
        )
        if settle_abort == "cancelled":
            self.actions.release_all()
            return RestartOutcome.CANCELLED
        if settle_abort == "combat":
            return RestartOutcome.REENTERED_COMBAT

        if (
            self.cfg.walk_forward_after_reload
            and self.cfg.walk_forward_s > 0.05
            and (latest is None or not (latest.in_team and latest.has_enemy_hp))
        ):
            is_intro_wait = self.cfg.mode.wait_boss_intro
            logger.info(
                "[重新挑战] 重进关卡后前移 W 靠近 Boss（最长 %.1f s，%s）...",
                self.cfg.walk_forward_s,
                "检测到血条即停" if is_intro_wait else "进战即停",
            )
            not_team_streak = {"n": 0}
            target_only_streak = {"n": 0}

            def _poll_engage() -> Optional[str]:
                if not is_active_fn():
                    return "cancelled"
                st = grab_state_fn()
                if st is None:
                    return None
                if st.has_revive_dialog or st.has_retry_dialog or st.has_reward_dialog:
                    return "not_in_team"
                if not st.in_team:
                    target_only_streak["n"] = 0
                    not_team_streak["n"] += 1
                    if not_team_streak["n"] >= 4:
                        return "not_in_team"
                    return None
                not_team_streak["n"] = 0
                if st.has_enemy_hp:
                    return "combat"
                if not is_intro_wait and st.has_target:
                    target_only_streak["n"] += 1
                    if target_only_streak["n"] >= 3:
                        return "combat"
                else:
                    target_only_streak["n"] = 0
                return None

            walk_res = self.actions.walk_direction(
                direction="w",
                duration_s=self.cfg.walk_forward_s,
                poll_abort_fn=_poll_engage,
            )
            if walk_res == "combat":
                return RestartOutcome.REENTERED_COMBAT
            if walk_res in ("cancelled", "blocked"):
                self.actions.release_all()
                return RestartOutcome.CANCELLED

            # 常规重新挑战模式：前移结束仍未触发进战时，试探按一次中键锁敌，确认 Boss 是否已在视野内
            # 登场前摇等待模式跳过无血条锁敌，交由 FSM 进入血条检测窗口（检测到血条立刻开打）
            if not is_intro_wait and walk_res == "completed" and is_active_fn():
                self.actions.toggle_lock_target()
                lock_abort, _ = self._sleep_poll(
                    0.26,
                    grab_state_fn,
                    is_active_fn,
                    stop_on_combat=True,
                )
                if lock_abort == "cancelled":
                    self.actions.release_all()
                    return RestartOutcome.CANCELLED
                if lock_abort == "combat":
                    return RestartOutcome.REENTERED_COMBAT

        return RestartOutcome.RESTARTED
