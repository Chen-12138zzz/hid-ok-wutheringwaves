"""战后声骸自动吸收控制器（原地等待 -> F 吸收 -> 前后试探与螺旋绕圈 -> 安全中断与误触恢复）。"""

from __future__ import annotations

from enum import Enum
import logging
import random
import time
from typing import Callable, Optional

from pc.vision.state import CombatState

from .actions import CombatActions
from .config import PostCombatAbsorbConfig
from .reward_cancel import RewardCancelHandler, RewardCancelOutcome

logger = logging.getLogger(__name__)


class AbsorbOutcome(str, Enum):
    """战后声骸吸收执行结果。"""

    DISABLED = "disabled"
    ABSORBED = "absorbed"
    NOT_FOUND = "not_found"
    REENTERED_COMBAT = "reentered_combat"
    CANCELLED = "cancelled"


class PostCombatAbsorber:
    """实现 PLAN.md 第 6.2(6) 节战后声骸吸收流程（步骤 A / B / C）。"""

    def __init__(
        self,
        actions: CombatActions,
        config: Optional[PostCombatAbsorbConfig] = None,
        reward_handler: Optional[RewardCancelHandler] = None,
        rng: Optional[random.Random] = None,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.actions = actions
        self.cfg = config or PostCombatAbsorbConfig()
        self._rng = rng or random.Random()
        self._clock = clock_fn
        self._sleep = sleep_fn
        self.reward_handler = reward_handler or RewardCancelHandler(
            actions=actions,
            rng=self._rng,
            clock_fn=self._clock,
            sleep_fn=self._sleep,
        )

    def _cancel_reward_dialog(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
    ) -> bool:
        """取消误触的“领取奖励”弹窗，返回是否未因用户暂停/失焦而中断。"""
        outcome = self.reward_handler.run(
            grab_state_fn=grab_state_fn,
            is_active_fn=is_active_fn,
        )
        logger.info("[声骸吸收] 误触奖励弹窗取消完成: outcome=%s", outcome.value)
        return outcome != RewardCancelOutcome.ABORTED

    def _confirm_absorb_disappeared(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
        confirm_s: float = 0.24,
    ) -> tuple[str, Optional[CombatState]]:
        """复核队伍 HUD 正常且“吸收”提示已真正消失，避免误触退出或未生效时虚报 ABSORBED。

        返回 (status, last_state):
        - ("absorbed", st): 确认处于队伍 HUD 且复核窗内未再出现“吸收”提示
        - ("still_present", st): 队伍 HUD 下“吸收”提示仍存在（声骸尚未吸走）
        - ("not_in_team", st): 未处于队伍 HUD 或再次触发弹窗，无法确认已吸收
        - ("cancelled", st): 用户暂停、失焦或退出
        """
        deadline = self._clock() + max(0.0, float(confirm_s))
        saw_in_team = False
        last_state: Optional[CombatState] = None

        while True:
            if not is_active_fn():
                return "cancelled", last_state
            st = grab_state_fn()
            if st is not None:
                last_state = st
                if st.has_reward_dialog:
                    if not self._cancel_reward_dialog(grab_state_fn, is_active_fn):
                        return "cancelled", st
                    return "not_in_team", st
                if not st.in_team:
                    return "not_in_team", st
                saw_in_team = True
                if st.has_absorb_prompt:
                    return "still_present", st
            now = self._clock()
            if now >= deadline:
                break
            self._sleep(min(0.06, deadline - now))

        return ("absorbed", last_state) if saw_in_team else ("not_in_team", last_state)

    def _ensure_absorb_selected(
        self,
        state: CombatState,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
        max_scrolls: int = 2,
    ) -> tuple[str, CombatState]:
        """当“吸收”位于第二行/下方选项时，滚轮下滚选中并确认不再偏位，防止误按 F 触发首行领奖。

        返回 (status, latest_state):
        - ("ready", st): “吸收”已在当前选中行，可按 F 吸收
        - ("cancelled", st): 用户暂停/失焦或串口下发被拦截
        - ("abort", st): 滚动后仍未选中“吸收”或“吸收”提示已消失，放弃按 F 防误触
        """
        cur = state
        scrolled = False
        for attempt in range(max(1, int(max_scrolls))):
            if not cur.absorb_need_scroll:
                return "ready", cur
            if not is_active_fn():
                self.actions.release_all()
                return "cancelled", cur
            logger.info(
                "[声骸吸收] 检测到“吸收”位于第二行/下方选项（第 %d 次），向下滚动滚轮 1 格选中。",
                attempt + 1,
            )
            if not self.actions.scroll_interact_down(1):
                return "cancelled", cur
            scrolled = True
            self._sleep(self._rng.uniform(0.12, 0.18))
            refreshed = grab_state_fn()
            if refreshed is None:
                return "ready", cur
            cur = refreshed
            if cur.has_reward_dialog:
                if not self._cancel_reward_dialog(grab_state_fn, is_active_fn):
                    return "cancelled", cur
                return "abort", cur
            if cur.has_absorb_prompt and not cur.absorb_need_scroll:
                return "ready", cur
            if not cur.has_absorb_prompt:
                # 给滚轮切换动画留一次短暂重采样机会；确认“吸收”不在时禁按 F 防误点领奖
                self._sleep(0.08)
                recheck = grab_state_fn()
                if recheck is not None:
                    cur = recheck
                if cur.has_absorb_prompt and not cur.absorb_need_scroll:
                    return "ready", cur
                if not cur.has_absorb_prompt:
                    logger.warning(
                        "[声骸吸收] 滚轮下滚后未检测到“吸收”提示（has_pickup_f=%s），放弃按 F 防误触。",
                        cur.has_pickup_f,
                    )
                    return "abort", cur

        if scrolled and cur.absorb_need_scroll:
            logger.warning(
                "[声骸吸收] 连续滚轮下滚 %d 次后“吸收”仍在下方偏位，放弃按 F 防误触首行选项。",
                max_scrolls,
            )
            return "abort", cur
        return "ready", cur

    def _absorb_at_current_spot(
        self,
        initial_state: CombatState,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
        interrupt_on_combat: bool = True,
    ) -> AbsorbOutcome:
        """步骤 A & C：处理多行偏位滚轮、连按 F 吸收、校验误触弹窗并按 Esc 恢复。"""
        state = initial_state

        tapped_any = False
        misclick_scroll_retried = False
        for tap_idx in range(self.cfg.f_tap_count):
            if not is_active_fn():
                self.actions.release_all()
                return AbsorbOutcome.CANCELLED

            # 多行交互列表：“吸收”位于当前高亮 F 行下方时，先向下滚轮选中并确认已切到“吸收”行
            if state.absorb_need_scroll:
                scroll_status, state = self._ensure_absorb_selected(
                    state,
                    grab_state_fn,
                    is_active_fn,
                )
                if scroll_status == "cancelled":
                    return AbsorbOutcome.CANCELLED
                if scroll_status != "ready":
                    return AbsorbOutcome.NOT_FOUND

            if not self.actions.tap_interact_f():
                return AbsorbOutcome.CANCELLED
            tapped_any = True

            interval_s = (
                self._rng.uniform(self.cfg.f_tap_interval_min_ms, self.cfg.f_tap_interval_max_ms)
                / 1000.0
            )
            self._sleep(interval_s)

            latest = grab_state_fn()
            if latest is None:
                continue
            state = latest
            if (
                interrupt_on_combat
                and latest.in_team
                and latest.in_combat
                and not latest.has_absorb_prompt
            ):
                return AbsorbOutcome.REENTERED_COMBAT

            # 步骤 C：按 F 后若误触“领取奖励”弹窗，立刻点击“取消”退出并复核声骸是否已真正吸收
            if latest.has_reward_dialog:
                if not self._cancel_reward_dialog(grab_state_fn, is_active_fn):
                    return AbsorbOutcome.CANCELLED
                status, confirmed = self._confirm_absorb_disappeared(grab_state_fn, is_active_fn)
                if status == "cancelled":
                    return AbsorbOutcome.CANCELLED
                if status == "absorbed":
                    logger.info("[声骸吸收] 取消误触奖励弹窗后复核“吸收”提示已消失，吸收完成。")
                    return AbsorbOutcome.ABSORBED
                if (
                    status == "still_present"
                    and not misclick_scroll_retried
                    and (tap_idx + 1) < self.cfg.f_tap_count
                    and confirmed is not None
                    and confirmed.absorb_need_scroll
                ):
                    misclick_scroll_retried = True
                    state = confirmed
                    logger.info("[声骸吸收] 取消误触奖励弹窗后检测到多行偏位“吸收”仍在，将在下一轮先滚轮下滚选中。")
                    continue
                logger.warning(
                    "[声骸吸收] 取消误触奖励弹窗后未能确认声骸已吸收 (status=%s)，不计入吸收。",
                    status,
                )
                return AbsorbOutcome.NOT_FOUND

            # 若误触其他对话/界面导致 in_team 消失持续 > 0.6 s，按 Esc 退出并严格复核吸收结果
            if not latest.in_team:
                rec = self._recover_from_misclick_ui(grab_state_fn, is_active_fn)
                if rec == "cancelled":
                    return AbsorbOutcome.CANCELLED
                if rec != "recovered":
                    logger.warning(
                        "[声骸吸收] 退出疑似误触界面超时，队伍 HUD 仍未恢复，判定本次未吸收（不计入吸收）。"
                    )
                    return AbsorbOutcome.NOT_FOUND
                status, confirmed = self._confirm_absorb_disappeared(grab_state_fn, is_active_fn)
                if status == "cancelled":
                    return AbsorbOutcome.CANCELLED
                if status == "absorbed":
                    logger.info("[声骸吸收] 退出误触界面后复核“吸收”提示已消失，吸收完成。")
                    return AbsorbOutcome.ABSORBED
                if (
                    status == "still_present"
                    and not misclick_scroll_retried
                    and (tap_idx + 1) < self.cfg.f_tap_count
                    and confirmed is not None
                    and confirmed.absorb_need_scroll
                ):
                    misclick_scroll_retried = True
                    state = confirmed
                    logger.info("[声骸吸收] 退出误触界面后检测到多行偏位“吸收”仍在，将在下一轮先滚轮下滚选中。")
                    continue
                logger.warning(
                    "[声骸吸收] 退出疑似误触界面后未能确认声骸已吸收 (status=%s)，不计入吸收。",
                    status,
                )
                return AbsorbOutcome.NOT_FOUND

            if not latest.has_pickup_f and not latest.has_absorb_prompt:
                # 复核 0.28 s 确认提示稳定消失：既过滤技能后摇/特效瞬时遮挡导致的假消失，
                # 也给吸收结算留足缓冲，防止紧接着按 Esc 重开打断吸收导致下轮重复计数。
                status, confirmed = self._confirm_absorb_disappeared(
                    grab_state_fn,
                    is_active_fn,
                    confirm_s=0.28,
                )
                if status == "cancelled":
                    return AbsorbOutcome.CANCELLED
                if status == "absorbed":
                    logger.info("[声骸吸收] 第 %d 次按 F 后提示稳定消失，吸收完成。", tap_idx + 1)
                    return AbsorbOutcome.ABSORBED
                if status == "still_present":
                    if confirmed is not None:
                        state = confirmed
                    logger.info(
                        "[声骸吸收] 第 %d 次按 F 后“吸收”提示短暂消失后复现（疑似后摇吞键），继续尝试。",
                        tap_idx + 1,
                    )
                    continue
                if confirmed is not None and not confirmed.in_team:
                    rec = self._recover_from_misclick_ui(grab_state_fn, is_active_fn)
                    if rec == "cancelled":
                        return AbsorbOutcome.CANCELLED
                    if rec == "recovered":
                        re_status, _ = self._confirm_absorb_disappeared(grab_state_fn, is_active_fn)
                        if re_status == "cancelled":
                            return AbsorbOutcome.CANCELLED
                        if re_status == "absorbed":
                            logger.info("[声骸吸收] 第 %d 次按 F 后误触恢复并确认提示消失，吸收完成。", tap_idx + 1)
                            return AbsorbOutcome.ABSORBED
                logger.warning(
                    "[声骸吸收] 第 %d 次按 F 后未能稳定确认提示消失 (status=%s)，不计入吸收。",
                    tap_idx + 1,
                    status,
                )
                return AbsorbOutcome.NOT_FOUND

            # 若 F 提示仍在但“吸收”文案已消失（例如旁边存在副本领奖花柱），复核 0.20 s 稳定消失后停手防误点领奖
            if latest.has_pickup_f and not latest.has_absorb_prompt:
                status, confirmed = self._confirm_absorb_disappeared(
                    grab_state_fn,
                    is_active_fn,
                    confirm_s=0.20,
                )
                if status == "cancelled":
                    return AbsorbOutcome.CANCELLED
                if status == "absorbed":
                    logger.info(
                        "[声骸吸收] 第 %d 次按 F 后“吸收”文案已稳定消失（保留其他交互 F），吸收完成。",
                        tap_idx + 1,
                    )
                    return AbsorbOutcome.ABSORBED
                if status == "still_present":
                    if confirmed is not None:
                        state = confirmed
                    logger.info(
                        "[声骸吸收] 第 %d 次按 F 后“吸收”文案复现，继续尝试。",
                        tap_idx + 1,
                    )
                    continue
                return AbsorbOutcome.NOT_FOUND

        if not tapped_any:
            return AbsorbOutcome.NOT_FOUND
        status, _ = self._confirm_absorb_disappeared(
            grab_state_fn,
            is_active_fn,
            confirm_s=0.12,
        )
        if status == "cancelled":
            return AbsorbOutcome.CANCELLED
        if status == "absorbed":
            logger.info("[声骸吸收] 连按 %d 次 F 后复核“吸收”提示已消失，吸收完成。", self.cfg.f_tap_count)
            return AbsorbOutcome.ABSORBED
        logger.warning(
            "[声骸吸收] 连按 %d 次 F 后仍未能确认“吸收”提示消失 (status=%s)，不计入吸收。",
            self.cfg.f_tap_count,
            status,
        )
        return AbsorbOutcome.NOT_FOUND

    def _recover_from_misclick_ui(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
    ) -> str:
        """误触弹窗保护：检测到“领取奖励”弹窗立即点击取消；否则超时后按 Esc 恢复队伍 HUD。

        返回 "recovered"（已恢复队伍 HUD）、"timeout"（超时仍未恢复）或 "cancelled"（外部中止）。
        """
        start = self._clock()
        while (self._clock() - start) < self.cfg.misclick_esc_after_s:
            if not is_active_fn():
                return "cancelled"
            self._sleep(0.05)
            st = grab_state_fn()
            if st is None:
                continue
            if st.has_reward_dialog:
                if not self._cancel_reward_dialog(grab_state_fn, is_active_fn):
                    return "cancelled"
                after_cancel = grab_state_fn()
                return "recovered" if (after_cancel is not None and after_cancel.in_team) else "timeout"
            if st.in_team:
                return "recovered"

        logger.warning("[声骸吸收] 按 F 后队伍 HUD 消失超过 %.2f s，点按 Esc 退出疑似误触界面。", self.cfg.misclick_esc_after_s)
        self.actions.tap_cancel_esc()
        recover_deadline = self._clock() + 1.5
        while self._clock() < recover_deadline:
            if not is_active_fn():
                return "cancelled"
            self._sleep(0.08)
            st = grab_state_fn()
            if st is None:
                continue
            if st.has_reward_dialog:
                if not self._cancel_reward_dialog(grab_state_fn, is_active_fn):
                    return "cancelled"
                after_cancel = grab_state_fn()
                return "recovered" if (after_cancel is not None and after_cancel.in_team) else "timeout"
            if st.in_team:
                return "recovered"
        return "timeout"

    def _build_search_legs(self) -> list[tuple[str, float]]:
        """构造步骤 B 的走位序列：默认纯蚊香式方形螺旋（由内向外 W->D->S->A 递增），可选前后试探+螺旋。"""
        legs: list[tuple[str, float]] = []
        pattern = str(getattr(self.cfg, "search_pattern", "spiral") or "spiral").strip().lower()
        if pattern == "probe_then_spiral":
            if self.cfg.back_step_s > 0.05:
                legs.append(("s", self.cfg.back_step_s))
            fwd_s = self._rng.uniform(self.cfg.forward_step_min_s, self.cfg.forward_step_max_s)
            if fwd_s > 0.05:
                legs.append(("w", fwd_s))
            dirs = ("d", "s", "a", "w")
        else:
            # 标准蚊香式方形螺旋：每走完 2 条边递增一次步长（1, 1, 2, 2, 3, 3, 4, 4），由内向外均匀覆盖 360°
            dirs = ("w", "d", "s", "a")

        leg_s = max(0.15, float(self.cfg.spiral_initial_leg_s))
        inc_s = max(0.0, float(self.cfg.spiral_leg_increment_s))
        for _ in range(max(0, int(self.cfg.spiral_max_loops))):
            for idx, d in enumerate(dirs):
                legs.append((d, leg_s))
                if idx in (1, 3):
                    leg_s += inc_s
        return legs

    def run(
        self,
        grab_state_fn: Callable[[], Optional[CombatState]],
        is_active_fn: Callable[[], bool],
        *,
        interrupt_on_combat: bool = True,
        initial_state: Optional[CombatState] = None,
        skip_drop_wait: bool = False,
    ) -> AbsorbOutcome:
        """执行完整战后/非战斗声骸吸收流程，返回 AbsorbOutcome。

        当 interrupt_on_combat=False（副本战后立即吸收）时，吸收与寻骸阶段忽略特效导致的
        in_combat 假阳性，避免吸收声骸后被错误拉回战斗而跳过“重新挑战”。
        当 skip_drop_wait=True（非战斗态直接发起蚊香巡检）时，跳过战后掉落缓冲直接开始走位检测。
        """
        if not self.cfg.enabled:
            return AbsorbOutcome.DISABLED

        # 入口若已误触“领取奖励”弹窗，先立刻取消再继续
        if initial_state is not None and initial_state.has_reward_dialog:
            if not is_active_fn():
                return AbsorbOutcome.CANCELLED
            if not self._cancel_reward_dialog(grab_state_fn, is_active_fn):
                return AbsorbOutcome.CANCELLED

        # 快速路径：若进入吸收流程时已检测到“吸收”提示，无需再等掉落缓冲，直接吸收
        if initial_state is not None and initial_state.has_absorb_prompt:
            if not is_active_fn():
                return AbsorbOutcome.CANCELLED
            logger.info("[声骸吸收] 入口帧已命中“吸收”提示，立即吸收。")
            return self._absorb_at_current_spot(
                initial_state,
                grab_state_fn,
                is_active_fn,
                interrupt_on_combat=interrupt_on_combat,
            )

        # 步骤 A：原地掉落缓冲等待（0.6 s ~ 1.0 s），每帧监测“吸收”提示或重新进战
        if not skip_drop_wait:
            wait_s = self._rng.uniform(self.cfg.drop_wait_min_s, self.cfg.drop_wait_max_s)
            wait_deadline = self._clock() + wait_s
            combat_streak = 0
            while self._clock() < wait_deadline:
                if not is_active_fn():
                    return AbsorbOutcome.CANCELLED
                st = grab_state_fn()
                if st is not None:
                    if st.has_reward_dialog:
                        if not self._cancel_reward_dialog(grab_state_fn, is_active_fn):
                            return AbsorbOutcome.CANCELLED
                        continue
                    if st.has_absorb_prompt:
                        logger.info("[声骸吸收] 原地命中“吸收”提示，立即吸收。")
                        return self._absorb_at_current_spot(
                            st,
                            grab_state_fn,
                            is_active_fn,
                            interrupt_on_combat=interrupt_on_combat,
                        )
                    if interrupt_on_combat and st.in_team and st.in_combat:
                        combat_streak += 1
                        if combat_streak >= 2:
                            return AbsorbOutcome.REENTERED_COMBAT
                    else:
                        combat_streak = 0
                self._sleep(0.04)

        if not self.cfg.enable_search_walk:
            logger.info("[声骸吸收] 原地等待未命中“吸收”提示，且未开启走位搜索。")
            return AbsorbOutcome.NOT_FOUND

        logger.info(
            "[声骸吸收] 原地未命中“吸收”提示，开始蚊香式移动检测声骸（pattern=%s, loops=%d, 上限 %.1f s）...",
            self.cfg.search_pattern,
            self.cfg.spiral_max_loops,
            self.cfg.max_search_s,
        )
        # 步骤 B：中键回正视角 + 蚊香式螺旋走位搜索
        if self.cfg.recenter_camera_before_walk:
            if not is_active_fn():
                return AbsorbOutcome.CANCELLED
            self.actions.recenter_camera()
            self._sleep(0.15)

        search_deadline = self._clock() + self.cfg.max_search_s
        found_state: dict[str, Optional[CombatState]] = {"state": None}
        walk_combat_streak = {"n": 0}
        not_in_team_streak = {"n": 0}
        abort_frames = max(1, int(getattr(self.cfg, "not_in_team_abort_frames", 5)))

        def _poll_during_walk() -> Optional[str]:
            if not is_active_fn():
                return "cancelled"
            if self._clock() >= search_deadline:
                return "timeout"
            st = grab_state_fn()
            if st is None:
                return None
            if st.has_reward_dialog:
                return "reward_dialog"
            if st.has_revive_dialog or st.has_retry_dialog:
                return "dialog_open"
            if not st.in_team:
                not_in_team_streak["n"] += 1
                if not_in_team_streak["n"] >= abort_frames:
                    return "not_in_team"
                return None
            not_in_team_streak["n"] = 0
            if st.has_absorb_prompt:
                found_state["state"] = st
                return "found"
            if interrupt_on_combat and st.in_combat:
                walk_combat_streak["n"] += 1
                if walk_combat_streak["n"] >= 2:
                    return "combat"
            else:
                walk_combat_streak["n"] = 0
            return None

        for direction, duration_s in self._build_search_legs():
            remaining = search_deadline - self._clock()
            if remaining <= 0.05:
                break
            reason = self.actions.walk_direction(
                direction=direction,
                duration_s=min(duration_s, remaining),
                poll_abort_fn=_poll_during_walk,
            )
            if reason == "found":
                # 停稳 80 ms ~ 150 ms 再按 F，避免跑动惯性越过交互判定范围
                settle_s = (
                    self._rng.uniform(
                        self.cfg.settle_before_f_min_ms, self.cfg.settle_before_f_max_ms
                    )
                    / 1000.0
                )
                self._sleep(settle_s)
                latest = grab_state_fn() or found_state["state"]
                assert latest is not None
                if (
                    interrupt_on_combat
                    and latest.in_team
                    and latest.in_combat
                    and not latest.has_absorb_prompt
                ):
                    return AbsorbOutcome.REENTERED_COMBAT
                logger.info("[声骸吸收] 蚊香式移动命中“吸收”提示，执行吸收。")
                return self._absorb_at_current_spot(
                    latest,
                    grab_state_fn,
                    is_active_fn,
                    interrupt_on_combat=interrupt_on_combat,
                )

            if reason == "combat":
                logger.info("[声骸吸收] 蚊香式移动中检测到重新进战，立即中断吸收切回战斗。")
                return AbsorbOutcome.REENTERED_COMBAT

            if reason in ("cancelled", "blocked"):
                self.actions.release_all()
                return AbsorbOutcome.CANCELLED

            if reason == "reward_dialog":
                self.actions.release_all()
                logger.warning("[声骸吸收] 蚊香式移动中检测到误触“领取奖励”弹窗，立即点击取消。")
                if not self._cancel_reward_dialog(grab_state_fn, is_active_fn):
                    return AbsorbOutcome.CANCELLED
                return AbsorbOutcome.NOT_FOUND

            if reason in ("not_in_team", "dialog_open"):
                self.actions.release_all()
                logger.info("[声骸吸收] 蚊香式移动中检测到非队伍界面 (%s)，结束寻骸。", reason)
                return AbsorbOutcome.NOT_FOUND

            if reason == "timeout":
                break

        logger.info("[声骸吸收] 蚊香式移动检测无果，未发现可吸收声骸。")
        return AbsorbOutcome.NOT_FOUND
