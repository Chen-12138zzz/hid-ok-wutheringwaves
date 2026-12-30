"""鸣潮通用轮切战斗有限状态机（CombatFSM）。

完整覆盖 PLAN.md 第 6.2 节优先级规则、中键锁敌防振荡、变奏入场缓冲、
E 技能 2.0 s 防空按保护、大招 7.0 s 动画保护、3.0 s 切人闭环校验与战后声骸吸收触发。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import logging
import random
import time
from typing import Callable, Optional

from pc.vision.state import CombatState

from .actions import CombatActions
from .config import FarmMode, RotationConfig
from .echo_absorber import AbsorbOutcome, PostCombatAbsorber
from .revive_handler import ReviveHandler, ReviveOutcome
from .reward_cancel import RewardCancelHandler, RewardCancelOutcome
from .stage_restarter import RestartOutcome, StageRestarter

logger = logging.getLogger(__name__)


class FsmPhase(str, Enum):
    """战斗状态机高层阶段。"""

    IDLE = "IDLE"
    COMBAT = "COMBAT"
    LIBERATION_WAIT = "LIBERATION_WAIT"
    REVIVE = "REVIVE"
    REWARD_CANCEL = "REWARD_CANCEL"
    POST_COMBAT_ABSORB = "POST_COMBAT_ABSORB"
    STAGE_RESTART = "STAGE_RESTART"


@dataclass(frozen=True)
class FsmDecision:
    """单次状态机步进的决策摘要（可用于日志与 Dry-Run 叠加展示）。"""

    phase: FsmPhase
    action: str
    detail: str = ""

    def format_text(self) -> str:
        return f"[{self.phase.value}] {self.action}" + (f" ({self.detail})" if self.detail else "")


class CombatFSM:
    """消费只读 CombatState 快照的战斗轮切状态机。"""

    def __init__(
        self,
        actions: CombatActions,
        config: Optional[RotationConfig] = None,
        absorber: Optional[PostCombatAbsorber] = None,
        restarter: Optional[StageRestarter] = None,
        revive_handler: Optional[ReviveHandler] = None,
        reward_handler: Optional[RewardCancelHandler] = None,
        on_echo_absorbed: Optional[Callable[[int], None]] = None,
        execute_actions: bool = True,
        rng: Optional[random.Random] = None,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.actions = actions
        self.cfg = config or RotationConfig()
        self._rng = rng or random.Random()
        self._clock = clock_fn
        self._sleep = sleep_fn
        self.execute_actions = bool(execute_actions)
        self._on_echo_absorbed = on_echo_absorbed
        self.absorbed_echo_count: int = 0
        self.reward_handler = reward_handler or RewardCancelHandler(
            actions=actions,
            rng=self._rng,
            clock_fn=self._clock,
            sleep_fn=self._sleep,
        )
        self.absorber = absorber or PostCombatAbsorber(
            actions=actions,
            config=self.cfg.post_combat_absorb,
            reward_handler=self.reward_handler,
            rng=self._rng,
            clock_fn=self._clock,
            sleep_fn=self._sleep,
        )
        self.restarter = restarter or StageRestarter(
            actions=actions,
            config=self.cfg.farming,
            reward_handler=self.reward_handler,
            rng=self._rng,
            clock_fn=self._clock,
            sleep_fn=self._sleep,
        )
        self.revive_handler = revive_handler or ReviveHandler(
            actions=actions,
            config=self.cfg.auto_revive,
            rng=self._rng,
            clock_fn=self._clock,
            sleep_fn=self._sleep,
        )

        self.phase: FsmPhase = FsmPhase.IDLE
        self._last_slot: int = -1
        self._on_field_since: float = 0.0
        self._last_switch_ts: float = 0.0
        self._intro_buffer_until: float = 0.0

        self._last_combat_signal_ts: float = 0.0
        self._not_in_team_since: Optional[float] = None

        self._last_lock_ts: float = 0.0
        self._lock_fail_streak: int = 0

        self._e_first_try_ts: Optional[float] = None
        self._e_cooldown_until: float = 0.0
        self._q_cooldown_until: float = 0.0
        self._r_cooldown_until: float = 0.0

        self._liberation_start_ts: float = 0.0
        self._liberation_saw_hide: bool = False
        self._liberation_recover_streak: int = 0

        self._normal_count: int = 0
        self._combat_zoomed_out: bool = False
        self._absorb_cooldown_until: float = 0.0
        self._restart_cooldown_until: float = 0.0
        self._idle_non_combat_since: Optional[float] = None
        self._post_combat_search_done: bool = False
        self._restart_fail_streak: int = 0
        self._post_restart_engage_pending: bool = False
        self._in_combat_silence: bool = False
        self._silence_recombat_streak: int = 0
        self._idle_target_only_streak: int = 0
        self._combat_saw_enemy_hp: bool = False
        self._retry_dialog_streak: int = 0
        self._boss_intro_wait_start_ts: float = 0.0
        self._boss_intro_wait_until: float = 0.0

    def reset(self) -> None:
        """暂停、失焦或退出时重置内部状态。"""
        self.phase = FsmPhase.IDLE
        self._last_slot = -1
        self._on_field_since = 0.0
        self._intro_buffer_until = 0.0
        self._not_in_team_since = None
        self._lock_fail_streak = 0
        self._e_first_try_ts = None
        self._e_cooldown_until = 0.0
        self._q_cooldown_until = 0.0
        self._r_cooldown_until = 0.0
        self._liberation_saw_hide = False
        self._liberation_recover_streak = 0
        self._normal_count = 0
        self._combat_zoomed_out = False
        self._absorb_cooldown_until = 0.0
        self._restart_cooldown_until = 0.0
        self._idle_non_combat_since = None
        self._post_combat_search_done = False
        self._restart_fail_streak = 0
        self._post_restart_engage_pending = False
        self._in_combat_silence = False
        self._silence_recombat_streak = 0
        self._boss_intro_wait_start_ts = 0.0
        self._boss_intro_wait_until = 0.0
        self._idle_target_only_streak = 0
        self._combat_saw_enemy_hp = False
        self._retry_dialog_streak = 0
        self._boss_intro_wait_start_ts = 0.0
        self._boss_intro_wait_until = 0.0
        self.revive_handler.reset()

    def _is_restart_challenge_mode(self) -> bool:
        return self.cfg.farming.mode.is_restart_mode

    def _is_boss_intro_wait_mode(self) -> bool:
        return self.cfg.farming.mode.wait_boss_intro

    def _effective_out_of_combat_grace_s(self) -> float:
        if self._is_restart_challenge_mode():
            return min(self.cfg.out_of_combat_grace_s, self.cfg.farming.fast_out_of_combat_s)
        return self.cfg.out_of_combat_grace_s

    def _run_post_combat_flow(
        self,
        state: CombatState,
        grab_state_fn: Optional[Callable[[], Optional[CombatState]]],
        is_active_fn: Callable[[], bool],
        *,
        from_idle: bool = False,
        idle_proactive_search: bool = False,
    ) -> FsmDecision:
        """执行战后/非战斗声骸吸收（含蚊香式移动检测）及（副本模式下）自动重新挑战闭环。"""
        is_restart_mode = self._is_restart_challenge_mode()
        self._combat_zoomed_out = False
        self._idle_non_combat_since = None

        # 战斗刚结束时若已误触“领取奖励”弹窗，第一时间先点击取消
        if self.execute_actions and grab_state_fn is not None:
            entry_state = state if state.has_reward_dialog else grab_state_fn()
            if entry_state is not None and entry_state.has_reward_dialog:
                logger.warning("[FSM] 战后入口检测到误触“领取奖励”弹窗，先点击取消。")
                self.phase = FsmPhase.REWARD_CANCEL
                r_out = self.reward_handler.run(
                    grab_state_fn=grab_state_fn,
                    is_active_fn=is_active_fn,
                )
                if r_out == RewardCancelOutcome.ABORTED:
                    self.phase = FsmPhase.IDLE
                    return FsmDecision(FsmPhase.IDLE, "REWARD_CANCEL", r_out.value)
                state = grab_state_fn() or state

        skip_repeat_search = (
            not from_idle
            and not idle_proactive_search
            and self._post_combat_search_done
            and not self._combat_saw_enemy_hp
            and not state.has_absorb_prompt
        )
        if skip_repeat_search:
            logger.info("[FSM] 本次脱战未检测到真实敌人血条且本轮已完成声骸检测，跳过重复蚊香式搜索。")

        run_absorb = (
            not skip_repeat_search
            and self.cfg.post_combat_absorb.enabled
            and self.execute_actions
            and grab_state_fn is not None
            and (
                not idle_proactive_search
                or state.has_absorb_prompt
                or self.cfg.post_combat_absorb.enable_search_walk
            )
        )
        if run_absorb:
            if idle_proactive_search:
                logger.info("[FSM] 非战斗态持续无战况，启动蚊香式移动检测声骸，无果则直接重新挑战...")
            elif from_idle:
                logger.info("[FSM] 待机态检测到声骸“吸收”提示，直接执行吸收。")
            else:
                logger.info("[FSM] 战斗结束，进入战后声骸吸收与蚊香式检测流程...")
            self.phase = FsmPhase.POST_COMBAT_ABSORB
            # 副本战后刚脱战时禁用 in_combat 假阳性打断；非战斗主动巡检时允许撞到真怪立即开打
            interrupt_on_combat = True if idle_proactive_search else (not is_restart_mode)
            if idle_proactive_search:
                outcome = self.absorber.run(
                    grab_state_fn=grab_state_fn,
                    is_active_fn=is_active_fn,
                    interrupt_on_combat=interrupt_on_combat,
                    initial_state=state if state.has_absorb_prompt else None,
                    skip_drop_wait=True,
                )
            else:
                outcome = self.absorber.run(
                    grab_state_fn=grab_state_fn,
                    is_active_fn=is_active_fn,
                    interrupt_on_combat=interrupt_on_combat,
                    initial_state=state if state.has_absorb_prompt else None,
                )
            logger.info("[FSM] 声骸检测与吸收流程结束: outcome=%s", outcome.value)
            if outcome == AbsorbOutcome.ABSORBED:
                self.absorbed_echo_count += 1
                if self._on_echo_absorbed is not None:
                    try:
                        self._on_echo_absorbed(self.absorbed_echo_count)
                    except Exception as exc:
                        logger.exception("on_echo_absorbed 回调执行异常: %s", exc)
                self._absorb_cooldown_until = self._clock() + 2.5
            else:
                self._absorb_cooldown_until = self._clock() + 0.5
            if outcome == AbsorbOutcome.REENTERED_COMBAT:
                fresh = grab_state_fn() or state
                self._enter_combat(fresh, self._clock())
                return FsmDecision(FsmPhase.COMBAT, "ABSORB_INTERRUPTED_RECOMBAT")

            if outcome != AbsorbOutcome.CANCELLED:
                self._post_combat_search_done = True
                # 吸收结束后复核一次是否延迟弹出“领取奖励”弹窗，避免误停留在领奖界面
                post_abs = grab_state_fn()
                if post_abs is not None and post_abs.has_reward_dialog:
                    logger.warning("[FSM] 吸收结束后检测到误触“领取奖励”弹窗，立即点击取消。")
                    self.phase = FsmPhase.REWARD_CANCEL
                    r_out = self.reward_handler.run(
                        grab_state_fn=grab_state_fn,
                        is_active_fn=is_active_fn,
                    )
                    if r_out == RewardCancelOutcome.ABORTED:
                        self.phase = FsmPhase.IDLE
                        return FsmDecision(FsmPhase.IDLE, "REWARD_CANCEL", r_out.value)

            should_restart = (
                outcome != AbsorbOutcome.CANCELLED
                if (idle_proactive_search or not from_idle)
                else outcome == AbsorbOutcome.ABSORBED
            )
            if should_restart:
                restart_dec = self._maybe_run_stage_restart(
                    state,
                    grab_state_fn=grab_state_fn,
                    is_active_fn=is_active_fn,
                    prefix_detail=outcome.value,
                )
                if restart_dec is not None:
                    return restart_dec
            self.phase = FsmPhase.IDLE
            return FsmDecision(
                FsmPhase.IDLE,
                "IDLE_SEARCH_ABSORB"
                if idle_proactive_search
                else ("IDLE_ABSORB" if from_idle else "POST_COMBAT_ABSORB"),
                outcome.value,
            )

        if from_idle and not idle_proactive_search:
            return FsmDecision(FsmPhase.IDLE, "IDLE_ABSORB_READY")

        if self.execute_actions:
            self._post_combat_search_done = True
        restart_dec = self._maybe_run_stage_restart(
            state,
            grab_state_fn=grab_state_fn,
            is_active_fn=is_active_fn,
            prefix_detail="idle_no_combat"
            if idle_proactive_search
            else ("absorb_disabled" if not self.cfg.post_combat_absorb.enabled else "dry_run"),
        )
        if restart_dec is not None:
            return restart_dec

        if self.execute_actions:
            self.actions.release_all()
        self.phase = FsmPhase.IDLE
        return FsmDecision(
            FsmPhase.IDLE,
            "OUT_OF_COMBAT",
            "absorb_ready" if self.cfg.post_combat_absorb.enabled else "idle",
        )

    def _choose_next_slot(self, current_slot: int, team_size: int) -> int:
        valid_order = [s for s in self.cfg.rotation_order if 0 <= s < team_size]
        if len(valid_order) < 2:
            return current_slot
        if current_slot in valid_order:
            idx = valid_order.index(current_slot)
            return valid_order[(idx + 1) % len(valid_order)]
        return valid_order[0]

    def _sync_slot_change(self, state: CombatState, now: float) -> None:
        if state.in_team and state.current_slot >= 0 and state.current_slot != self._last_slot:
            self._last_slot = state.current_slot
            self._on_field_since = now
            self._normal_count = 0
            self._e_first_try_ts = None

    def _enter_combat(self, state: CombatState, now: float) -> None:
        self.phase = FsmPhase.COMBAT
        self._last_combat_signal_ts = now
        self._on_field_since = now
        self._last_slot = state.current_slot
        self._normal_count = 0
        self._e_first_try_ts = None
        self._lock_fail_streak = 0
        self._idle_non_combat_since = None
        self._idle_target_only_streak = 0
        self._combat_saw_enemy_hp = bool(state.has_enemy_hp)
        if state.has_enemy_hp:
            self._post_combat_search_done = False
        self._restart_fail_streak = 0
        self._post_restart_engage_pending = False
        self._in_combat_silence = False
        self._silence_recombat_streak = 0
        self._boss_intro_wait_start_ts = 0.0
        self._boss_intro_wait_until = 0.0
        if (
            self.execute_actions
            and not self._combat_zoomed_out
            and self.cfg.camera.zoom_out_on_combat_start
        ):
            self.actions.zoom_camera(self.cfg.camera.zoom_out_steps)
            self._combat_zoomed_out = True

    def _execute_switch_closed_loop(
        self,
        target_slot: int,
        has_intro: bool,
        grab_state_fn: Optional[Callable[[], Optional[CombatState]]],
        is_active_fn: Callable[[], bool],
    ) -> bool:
        """切人闭环校验（最长重试 3.0 s，中途硬直夹杂普攻，支持变奏动画等待）。"""
        if not self.execute_actions:
            return True

        deadline = self._clock() + self.cfg.switch_retry_timeout_s
        last_attempt_ts = 0.0
        attempt = 0

        while self._clock() < deadline:
            if not is_active_fn():
                self.actions.release_all()
                return False

            now = self._clock()
            if attempt == 0 or (now - last_attempt_ts) >= 0.55:
                if attempt > 0:
                    # 空中或硬直未能切人时，先穿插一次普攻落地/取消硬直再重试
                    self.actions.normal_attack(include_gap=False)
                if not self.actions.switch_slot(target_slot):
                    return False
                last_attempt_ts = self._clock()
                attempt += 1

            if grab_state_fn is None:
                break

            self._sleep(0.06)
            latest = grab_state_fn()
            if latest is None:
                continue

            # 切人目标是已阵亡角色时，游戏会立即弹出“选择复苏物品”弹窗 -> 立刻原地点击确认复活
            if latest.has_revive_dialog and self.cfg.auto_revive.enabled:
                logger.info(
                    "[FSM] 切人至 %d 号位触发“选择复苏物品”弹窗，立即自动复活...",
                    target_slot + 1,
                )
                prev_phase = self.phase
                self.phase = FsmPhase.REVIVE
                outcome = self.revive_handler.run(
                    grab_state_fn=grab_state_fn,
                    is_active_fn=is_active_fn,
                )
                done_ts = self._clock()
                self._last_switch_ts = done_ts
                self._last_combat_signal_ts = done_ts
                self._not_in_team_since = None
                self.phase = FsmPhase.IDLE if outcome == ReviveOutcome.CANCELLED else prev_phase
                after = grab_state_fn()
                if after is not None and after.in_team and after.current_slot >= 0:
                    self._last_slot = after.current_slot
                    self._on_field_since = done_ts
                    self._normal_count = 0
                    self._e_first_try_ts = None
                return outcome == ReviveOutcome.REVIVED

            # 切人触发变奏动画时队伍 HUD 会短暂隐藏，等待其恢复
            if not latest.in_team:
                continue

            if latest.current_slot == target_slot:
                done_ts = self._clock()
                self._last_switch_ts = done_ts
                self._last_slot = target_slot
                self._on_field_since = done_ts
                self._normal_count = 0
                self._e_first_try_ts = None
                if has_intro:
                    buf_s = self._rng.uniform(
                        self.cfg.intro_buffer_min_s, self.cfg.intro_buffer_max_s
                    )
                    self._intro_buffer_until = done_ts + buf_s
                return True

        # 切人超时未成功也写入冷却，避免连续卡在 3 s 切人重试循环里不普攻
        self._last_switch_ts = self._clock()
        return False

    def _handle_liberation_wait(self, state: CombatState, now: float) -> FsmDecision:
        elapsed = now - self._liberation_start_ts
        if not state.in_team:
            self._liberation_saw_hide = True
            self._liberation_recover_streak = 0
            if elapsed >= self.cfg.liberation_timeout_s:
                logger.warning("大招动画等待超时 (%.1f s)，恢复常规判定。", elapsed)
                self.phase = FsmPhase.COMBAT
                self._last_combat_signal_ts = now
                self._in_combat_silence = False
                self._silence_recombat_streak = 0
                return FsmDecision(self.phase, "LIBERATION_TIMEOUT")
            return FsmDecision(FsmPhase.LIBERATION_WAIT, "WAIT_ULT_ANIM", f"{elapsed:.1f}s")

        # in_team 为 True：已看过隐藏后需防抖（避免大招特效单帧闪白误判 HUD 恢复提前退出保护）
        if self._liberation_saw_hide:
            self._liberation_recover_streak += 1
            required_frames = 3 if elapsed < 0.85 else 2
            confirmed = (elapsed >= 0.85 and state.has_enemy_hp) or (
                self._liberation_recover_streak >= required_frames
            )
            if not confirmed:
                return FsmDecision(FsmPhase.LIBERATION_WAIT, "WAIT_ULT_RECOVER", f"{elapsed:.1f}s")
            self._liberation_recover_streak = 0
            self.phase = FsmPhase.COMBAT
            self._last_combat_signal_ts = now
            self._in_combat_silence = False
            self._silence_recombat_streak = 0
            return FsmDecision(self.phase, "LIBERATION_DONE", f"{elapsed:.1f}s")

        # 未看过隐藏且超过 0.85 s（按键被吞或 R 误报），返回战斗态并加冷却防止死循环按 R 饿死普攻
        if elapsed >= 0.85:
            self._r_cooldown_until = now + 2.5
            self._liberation_recover_streak = 0
            self.phase = FsmPhase.COMBAT
            self._last_combat_signal_ts = now
            self._in_combat_silence = False
            self._silence_recombat_streak = 0
            return FsmDecision(self.phase, "LIBERATION_DONE", f"{elapsed:.1f}s")

        return FsmDecision(FsmPhase.LIBERATION_WAIT, "WAIT_ULT_START", f"{elapsed:.2f}s")

    def _maybe_run_stage_restart(
        self,
        state: CombatState,
        grab_state_fn: Optional[Callable[[], Optional[CombatState]]],
        is_active_fn: Callable[[], bool],
        prefix_detail: str = "",
    ) -> Optional[FsmDecision]:
        """当配置为重新挑战模式时，执行 Esc -> 点击“重新挑战”重进关卡闭环。"""
        if not self.cfg.farming.mode.is_restart_mode:
            return None
        if self._clock() < self._restart_cooldown_until:
            return None

        if not self.execute_actions or grab_state_fn is None:
            self.phase = FsmPhase.IDLE
            detail = f"{prefix_detail},restart_ready" if prefix_detail else "restart_ready"
            return FsmDecision(FsmPhase.IDLE, "STAGE_RESTART_READY", detail)

        logger.info("[FSM] 当前为重新挑战模式，开始执行 Esc -> 点击“重新挑战”重进关卡...")
        self.phase = FsmPhase.STAGE_RESTART
        outcome = self.restarter.run(grab_state_fn=grab_state_fn, is_active_fn=is_active_fn)
        logger.info("[FSM] 副本重新挑战流程结束: outcome=%s", outcome.value)

        if outcome == RestartOutcome.REENTERED_COMBAT:
            fresh = grab_state_fn() or state
            self._enter_combat(fresh, self._clock())
            return FsmDecision(FsmPhase.COMBAT, "STAGE_RESTART_COMBAT")

        if outcome == RestartOutcome.RESTARTED:
            now_ts = self._clock()
            self._restart_fail_streak = 0
            self._post_combat_search_done = False
            self._idle_non_combat_since = now_ts
            self.phase = FsmPhase.IDLE
            if self._is_boss_intro_wait_mode():
                wait_s = max(1.0, float(self.cfg.farming.boss_intro_wait_s))
                self._boss_intro_wait_start_ts = now_ts
                self._boss_intro_wait_until = now_ts + wait_s
                self._post_restart_engage_pending = False
                logger.info(
                    "[FSM] 关卡重进完成，开始检测 Boss 登场血条（最长 %.1f s，检测到血条立即开打）...",
                    wait_s,
                )
                tag = f"wait_boss_hp_{wait_s:.0f}s"
                detail = f"{prefix_detail},{tag}" if prefix_detail else tag
                return FsmDecision(FsmPhase.IDLE, "STAGE_RESTART", detail)
            self._post_restart_engage_pending = True
            detail = f"{prefix_detail},restarted" if prefix_detail else "restarted"
            return FsmDecision(FsmPhase.IDLE, "STAGE_RESTART", detail)

        if outcome == RestartOutcome.CANCELLED:
            self._idle_non_combat_since = None
            self.phase = FsmPhase.IDLE
            return FsmDecision(FsmPhase.IDLE, "STAGE_RESTART", outcome.value)

        self._restart_fail_streak += 1
        backoff_mul = min(4, 1 << max(0, self._restart_fail_streak - 1))
        cooldown_s = min(15.0, float(self.cfg.farming.retry_cooldown_s) * float(backoff_mul))
        self._restart_cooldown_until = self._clock() + cooldown_s
        self._idle_non_combat_since = self._clock()
        if self._restart_fail_streak >= 3 and outcome == RestartOutcome.DIALOG_NOT_FOUND:
            logger.warning(
                "[FSM] 连续 %d 次未检测到“重新挑战”弹窗，将在 %.1f s 后重试（若当前身处大世界，请切换为“原地刷新模式”）。",
                self._restart_fail_streak,
                cooldown_s,
            )
        else:
            logger.info(
                "[FSM] 重新挑战未成功 (%s)，%.1f s 后自动重试（第 %d 次）。",
                outcome.value,
                cooldown_s,
                self._restart_fail_streak,
            )
        self.phase = FsmPhase.IDLE
        return FsmDecision(FsmPhase.IDLE, "STAGE_RESTART", outcome.value)

    def _probe_engage_after_restart(
        self,
        state: CombatState,
        grab_state_fn: Optional[Callable[[], Optional[CombatState]]],
        is_active_fn: Callable[[], bool],
    ) -> FsmDecision:
        """刚重进关卡仍未进战时，补走一次短距前移 W + 锁敌探测，避免半路发呆或误重开。"""
        self._post_restart_engage_pending = False
        if (
            not self.execute_actions
            or grab_state_fn is None
            or not self.cfg.farming.walk_forward_after_reload
        ):
            self._idle_non_combat_since = self._clock()
            return FsmDecision(FsmPhase.IDLE, "ENGAGE_AFTER_RESTART", "skip")

        logger.info("[FSM] 重进关卡后仍未进战，补走前移 W 并试探锁敌...")
        not_team_streak = {"n": 0}

        def _poll() -> Optional[str]:
            if not is_active_fn():
                return "cancelled"
            st = grab_state_fn()
            if st is None:
                return None
            if st.has_revive_dialog or st.has_retry_dialog or st.has_reward_dialog:
                return "dialog"
            if not st.in_team:
                not_team_streak["n"] += 1
                if not_team_streak["n"] >= 4:
                    return "not_in_team"
                return None
            not_team_streak["n"] = 0
            if st.in_combat:
                return "combat"
            return None

        walk_s = max(0.8, min(2.0, float(self.cfg.farming.walk_forward_s)))
        walk_res = self.actions.walk_direction("w", walk_s, poll_abort_fn=_poll)
        if walk_res == "combat":
            fresh = grab_state_fn() or state
            self._enter_combat(fresh, self._clock())
            return FsmDecision(FsmPhase.COMBAT, "ENTER_COMBAT", "after_restart_probe")
        if walk_res in ("cancelled", "blocked"):
            self.actions.release_all()
            return FsmDecision(FsmPhase.IDLE, "ENGAGE_AFTER_RESTART", "cancelled")

        if is_active_fn():
            self.actions.toggle_lock_target()
            self._sleep(0.25)
            fresh = grab_state_fn()
            if fresh is not None and fresh.in_team and fresh.in_combat:
                self._enter_combat(fresh, self._clock())
                return FsmDecision(FsmPhase.COMBAT, "ENTER_COMBAT", "after_restart_lock")

        self._idle_non_combat_since = self._clock()
        return FsmDecision(FsmPhase.IDLE, "ENGAGE_AFTER_RESTART", "no_enemy_yet")

    def _handle_revive_dialog(
        self,
        state: CombatState,
        grab_state_fn: Optional[Callable[[], Optional[CombatState]]],
        is_active_fn: Callable[[], bool],
        *,
        resume_combat: bool,
    ) -> FsmDecision:
        """处理战斗或待机中弹出的“选择复苏物品”弹窗并平滑恢复战斗。"""
        if not self.execute_actions or grab_state_fn is None:
            return FsmDecision(FsmPhase.REVIVE, "REVIVE_READY", "dialog_detected")

        self.phase = FsmPhase.REVIVE
        self._not_in_team_since = None
        outcome = self.revive_handler.run(
            grab_state_fn=grab_state_fn,
            is_active_fn=is_active_fn,
        )
        logger.info("[FSM] 自动复活流程结束: outcome=%s", outcome.value)

        if outcome == ReviveOutcome.CANCELLED:
            self.phase = FsmPhase.IDLE
            return FsmDecision(FsmPhase.IDLE, "AUTO_REVIVE", outcome.value)

        fresh = grab_state_fn() or state
        now = self._clock()
        self._last_switch_ts = now

        if resume_combat or (fresh.in_team and fresh.in_combat):
            self.phase = FsmPhase.COMBAT
            self._last_combat_signal_ts = now
            if fresh.in_team and fresh.current_slot >= 0:
                self._last_slot = fresh.current_slot
                self._on_field_since = now
                self._normal_count = 0
                self._e_first_try_ts = None
            return FsmDecision(FsmPhase.COMBAT, "AUTO_REVIVE", outcome.value)

        self.phase = FsmPhase.IDLE
        return FsmDecision(FsmPhase.IDLE, "AUTO_REVIVE", outcome.value)

    def _handle_reward_dialog(
        self,
        state: CombatState,
        grab_state_fn: Optional[Callable[[], Optional[CombatState]]],
        is_active_fn: Callable[[], bool],
        *,
        prev_phase: FsmPhase,
    ) -> FsmDecision:
        """处理战后或交互误触弹出的“领取奖励”弹窗并点击“取消”恢复。"""
        if not self.execute_actions or grab_state_fn is None:
            return FsmDecision(FsmPhase.REWARD_CANCEL, "REWARD_CANCEL_READY", "dialog_detected")

        self.phase = FsmPhase.REWARD_CANCEL
        self._not_in_team_since = None
        outcome = self.reward_handler.run(
            grab_state_fn=grab_state_fn,
            is_active_fn=is_active_fn,
        )
        logger.info("[FSM] 误触奖励弹窗取消流程结束: outcome=%s", outcome.value)

        if outcome == RewardCancelOutcome.ABORTED:
            self.phase = FsmPhase.IDLE
            return FsmDecision(FsmPhase.IDLE, "REWARD_CANCEL", outcome.value)

        fresh = grab_state_fn() or state
        if fresh.in_team and fresh.in_combat:
            self.phase = FsmPhase.COMBAT
            self._last_combat_signal_ts = self._clock()
            return FsmDecision(FsmPhase.COMBAT, "REWARD_CANCEL", outcome.value)

        if prev_phase in (FsmPhase.COMBAT, FsmPhase.LIBERATION_WAIT):
            # 保持 COMBAT 且不刷新 _last_combat_signal_ts，下一帧即可平滑进入战后脱战/吸收/重开流程
            self.phase = FsmPhase.COMBAT
            return FsmDecision(FsmPhase.COMBAT, "REWARD_CANCEL", outcome.value)

        self.phase = FsmPhase.IDLE
        return FsmDecision(FsmPhase.IDLE, "REWARD_CANCEL", outcome.value)

    def step(
        self,
        state: CombatState,
        grab_state_fn: Optional[Callable[[], Optional[CombatState]]] = None,
        is_active_fn: Callable[[], bool] = lambda: True,
    ) -> FsmDecision:
        """执行单步状态机决策与动作下发。"""
        now = self._clock()

        # 0. 角色阵亡“选择复苏物品”弹窗最高优先级处理（优先于大招等待与 7 s 非队伍安全停机）
        if state.has_revive_dialog and self.cfg.auto_revive.enabled:
            return self._handle_revive_dialog(
                state,
                grab_state_fn=grab_state_fn,
                is_active_fn=is_active_fn,
                resume_combat=self.phase in (FsmPhase.COMBAT, FsmPhase.LIBERATION_WAIT),
            )

        # 0.25. 战后或交互误触“领取奖励”弹窗：立刻点击左侧“取消”（绝不点“确认”消耗波片）
        if state.has_reward_dialog:
            return self._handle_reward_dialog(
                state,
                grab_state_fn=grab_state_fn,
                is_active_fn=is_active_fn,
                prev_phase=self.phase,
            )

        # 0.5. 重新挑战模式下若已处于“确认离开 / 重新挑战”弹窗，直接接管点击重开（防卡死在 WAIT_HUD -> SAFETY_STOP）
        # 战斗态/大招动画态下需连续 2 帧确认，防止技能闪白单帧误判弹窗导致直接重开正在打的副本。
        if (
            state.has_retry_dialog
            and self._is_restart_challenge_mode()
            and now >= self._restart_cooldown_until
        ):
            self._retry_dialog_streak += 1
            required_retry_frames = 2 if self.phase in (FsmPhase.COMBAT, FsmPhase.LIBERATION_WAIT) else 1
            if self._retry_dialog_streak >= required_retry_frames:
                self._retry_dialog_streak = 0
                self._not_in_team_since = None
                restart_dec = self._maybe_run_stage_restart(
                    state,
                    grab_state_fn=grab_state_fn,
                    is_active_fn=is_active_fn,
                    prefix_detail="dialog_already_open",
                )
                if restart_dec is not None:
                    return restart_dec
        else:
            self._retry_dialog_streak = 0

        # 1. 大招动画保护态优先处理（不因动画遮挡血条/队伍栏误判脱战）
        if self.phase == FsmPhase.LIBERATION_WAIT:
            return self._handle_liberation_wait(state, now)

        in_boss_intro_wait = (
            self.phase == FsmPhase.IDLE
            and self._is_boss_intro_wait_mode()
            and self._boss_intro_wait_until > 0.0
        )

        # 2. 非队伍 HUD 安全保护（持续 > 7.0 s 强制停手清键防误触菜单/复活框）
        if not state.in_team:
            self._idle_target_only_streak = 0
            if in_boss_intro_wait and now < self._boss_intro_wait_until:
                elapsed_wait = max(0.0, now - self._boss_intro_wait_start_ts)
                total_wait = max(1.0, self._boss_intro_wait_until - self._boss_intro_wait_start_ts)
                self._not_in_team_since = None
                return FsmDecision(
                    FsmPhase.IDLE,
                    "WAIT_BOSS_HP",
                    f"hud_hidden {elapsed_wait:.1f}/{total_wait:.1f}s",
                )
            if self._not_in_team_since is None:
                self._not_in_team_since = now
            hidden_s = now - self._not_in_team_since
            if hidden_s >= self.cfg.not_in_team_timeout_s:
                if self.execute_actions:
                    self.actions.release_all()
                self.reset()
                return FsmDecision(FsmPhase.IDLE, "SAFETY_STOP", f"not_in_team {hidden_s:.1f}s")
            return FsmDecision(self.phase, "WAIT_HUD", f"{hidden_s:.1f}s")

        was_hud_hidden = self._not_in_team_since is not None
        self._not_in_team_since = None
        if was_hud_hidden and self.phase == FsmPhase.COMBAT:
            # 战斗中因大招/变奏/过场演出短暂隐藏 HUD，恢复后重置脱战计时基准，避免将 WAIT_HUD 时长误判为脱战
            self._last_combat_signal_ts = now
            self._in_combat_silence = False
            self._silence_recombat_streak = 0
        self._sync_slot_change(state, now)

        # 3. IDLE 态：等待进入战斗信号；副本重新挑战模式下持续非战斗则自动蚊香式移动检测，无果直接重新挑战
        is_restart_mode = self._is_restart_challenge_mode()
        can_absorb_now = (
            state.has_absorb_prompt
            and self.cfg.post_combat_absorb.enabled
            and now >= self._absorb_cooldown_until
        )
        if self.phase == FsmPhase.IDLE:
            # 登场前摇等待模式：按下重新挑战并重进后，持续检测约 13 s 有没有敌人血条，检测到直接开打
            if in_boss_intro_wait:
                elapsed_wait = max(0.0, now - self._boss_intro_wait_start_ts)
                total_wait = max(1.0, self._boss_intro_wait_until - self._boss_intro_wait_start_ts)
                if state.has_enemy_hp:
                    self._boss_intro_wait_start_ts = 0.0
                    self._boss_intro_wait_until = 0.0
                    logger.info(
                        "[FSM] 重新挑战后第 %.1f s 检测到敌人血条，立即开打！",
                        elapsed_wait,
                    )
                    self._enter_combat(state, now)
                    return FsmDecision(
                        FsmPhase.COMBAT,
                        "ENTER_COMBAT",
                        f"boss_hp_{elapsed_wait:.1f}s",
                    )
                if now < self._boss_intro_wait_until:
                    self._idle_target_only_streak = 0
                    self._idle_non_combat_since = now
                    return FsmDecision(
                        FsmPhase.IDLE,
                        "WAIT_BOSS_HP",
                        f"{elapsed_wait:.1f}/{total_wait:.1f}s",
                    )
                logger.warning(
                    "[FSM] 重新挑战后检测血条 %.1f s 超时仍未检测到血条，准备重新触发挑战。",
                    total_wait,
                )
                self._boss_intro_wait_start_ts = 0.0
                self._boss_intro_wait_until = 0.0
                self._post_combat_search_done = True
                self._idle_non_combat_since = now

            # 副本挑战模式下若已站在声骸“吸收”提示前，优先吸收并重开，避免光效误判进战打空气
            if is_restart_mode and can_absorb_now:
                self._idle_target_only_streak = 0
                return self._run_post_combat_flow(
                    state,
                    grab_state_fn=grab_state_fn,
                    is_active_fn=is_active_fn,
                    from_idle=True,
                )

            # 进战判定防假阳性：
            # 1) 见到真实敌人血条 (has_enemy_hp) 立即进战；
            # 2) 仅锁敌图标金色命中 (has_target 且无血条) 易受声骸吸收金光/场景粒子误报：
            #    - 副本模式本轮已完成吸收/搜索等待重开期间，或刚吸收完成冷却期内，屏蔽无血条假进战；
            #    - 其他待机态需连续 3 帧命中才确认进战。
            should_enter_combat = False
            if state.has_enemy_hp:
                self._idle_target_only_streak = 0
                should_enter_combat = True
            elif state.has_target:
                suppress_target_only = (
                    (is_restart_mode and self._post_combat_search_done)
                    or (now < self._absorb_cooldown_until)
                )
                if suppress_target_only:
                    self._idle_target_only_streak = 0
                else:
                    self._idle_target_only_streak += 1
                    if self._idle_target_only_streak >= 3:
                        self._idle_target_only_streak = 0
                        should_enter_combat = True
            else:
                self._idle_target_only_streak = 0

            if should_enter_combat:
                self._enter_combat(state, now)
                return FsmDecision(FsmPhase.COMBAT, "ENTER_COMBAT", f"slot={state.current_slot}")
            if can_absorb_now:
                self._idle_target_only_streak = 0
                return self._run_post_combat_flow(
                    state,
                    grab_state_fn=grab_state_fn,
                    is_active_fn=is_active_fn,
                    from_idle=True,
                )

            if is_restart_mode:
                if self._idle_non_combat_since is None:
                    self._idle_non_combat_since = now

                # 若上次重开失败仍在退避冷却中，显示清晰倒计时并在到期后自动恢复
                if now < self._restart_cooldown_until:
                    rem = self._restart_cooldown_until - now
                    return FsmDecision(FsmPhase.IDLE, "WAIT_RESTART_COOLDOWN", f"rem={rem:.1f}s")

                # 上次已完成蚊香声骸检测但重开失败 -> 冷却结束后直接重试重新挑战，不再白绕一圈
                if self._post_combat_search_done:
                    restart_dec = self._maybe_run_stage_restart(
                        state,
                        grab_state_fn=grab_state_fn,
                        is_active_fn=is_active_fn,
                        prefix_detail="idle_retry_restart",
                    )
                    if restart_dec is not None:
                        return restart_dec

                idle_s = now - self._idle_non_combat_since
                threshold_s = self.cfg.farming.idle_search_after_s
                if idle_s >= threshold_s:
                    if self._post_restart_engage_pending:
                        return self._probe_engage_after_restart(
                            state,
                            grab_state_fn=grab_state_fn,
                            is_active_fn=is_active_fn,
                        )
                    return self._run_post_combat_flow(
                        state,
                        grab_state_fn=grab_state_fn,
                        is_active_fn=is_active_fn,
                        from_idle=True,
                        idle_proactive_search=True,
                    )
                return FsmDecision(
                    FsmPhase.IDLE,
                    "WAIT_IDLE_SEARCH",
                    f"{idle_s:.1f}/{threshold_s:.1f}s",
                )

            return FsmDecision(FsmPhase.IDLE, "WAIT_COMBAT")

        # 4. COMBAT 态：检查快速脱战条件（副本模式下见到“吸收”提示无视残留红金光立刻脱战吸收）
        if is_restart_mode and can_absorb_now:
            logger.info("[FSM] 副本模式检测到声骸“吸收”提示，立即结束战斗进入吸收。")
            return self._run_post_combat_flow(
                state,
                grab_state_fn=grab_state_fn,
                is_active_fn=is_active_fn,
                from_idle=False,
            )

        if state.in_combat:
            if state.has_enemy_hp:
                self._combat_saw_enemy_hp = True
                self._post_combat_search_done = False
            # 仅在已明确进入脱战静默观察态时，过滤无 Boss 血条的单帧场景特效假阳性
            if self._in_combat_silence and not state.has_boss_hp:
                self._silence_recombat_streak += 1
                if self._silence_recombat_streak >= 2:
                    self._last_combat_signal_ts = now
                    self._in_combat_silence = False
                    self._silence_recombat_streak = 0
                else:
                    no_combat_before = now - self._last_combat_signal_ts
                    grace_s = self._effective_out_of_combat_grace_s()
                    if no_combat_before >= grace_s:
                        self._in_combat_silence = False
                        return self._run_post_combat_flow(
                            state,
                            grab_state_fn=grab_state_fn,
                            is_active_fn=is_active_fn,
                            from_idle=False,
                        )
                    return FsmDecision(
                        FsmPhase.COMBAT,
                        "WAIT_OUT_OF_COMBAT",
                        f"{no_combat_before:.2f}/{grace_s:.1f}s",
                    )
            else:
                self._last_combat_signal_ts = now
                self._in_combat_silence = False
                self._silence_recombat_streak = 0
        else:
            self._silence_recombat_streak = 0
            no_combat_s = now - self._last_combat_signal_ts
            grace_s = self._effective_out_of_combat_grace_s()
            if no_combat_s >= grace_s or can_absorb_now:
                self._in_combat_silence = False
                return self._run_post_combat_flow(
                    state,
                    grab_state_fn=grab_state_fn,
                    is_active_fn=is_active_fn,
                    from_idle=False,
                )
            # 连续无战斗信号达到静默阈值时立刻停手观察，避免对着空气放技能/特效重置脱战计时
            if no_combat_s >= self.cfg.combat_silence_after_s:
                self._in_combat_silence = True
                return FsmDecision(
                    FsmPhase.COMBAT,
                    "WAIT_OUT_OF_COMBAT",
                    f"{no_combat_s:.2f}/{grace_s:.1f}s",
                )

        # 5. 锁敌防振荡（发现敌人血条但未锁定 -> 遵守 200 ms 等待与 450 ms 冷却）
        if state.has_target:
            self._lock_fail_streak = 0
        elif state.has_enemy_hp:
            since_lock_ms = (now - self._last_lock_ts) * 1000.0
            if since_lock_ms >= max(self.cfg.lock_wait_ms, self.cfg.lock_retry_cooldown_ms):
                if (
                    self.cfg.camera.search_pan_on_target_lost
                    and self._lock_fail_streak >= 3
                    and self.execute_actions
                ):
                    dx = self.cfg.camera.search_pan_dx * (1 if self._lock_fail_streak % 2 == 0 else -1)
                    self.actions.pan_camera(dx, 0)
                if self.execute_actions:
                    self.actions.toggle_lock_target()
                self._last_lock_ts = self._clock()
                self._lock_fail_streak += 1
                return FsmDecision(FsmPhase.COMBAT, "LOCK_TARGET", f"try={self._lock_fail_streak}")

        # 6. 变奏入场普攻缓冲（0.9 s ~ 1.2 s），平滑度过入场硬直
        if now < self._intro_buffer_until:
            if self.execute_actions:
                self.actions.normal_attack(include_gap=True)
            return FsmDecision(
                FsmPhase.COMBAT,
                "INTRO_BUFFER_ATTACK",
                f"rem={self._intro_buffer_until - now:.2f}s",
            )

        # 7. 优先级 1：共鸣解放 (R)（带防误报/防吞键冷却；当前帧无战斗信号时禁止空放大招）
        if state.in_combat and state.r_ready and now >= self._r_cooldown_until:
            if self.execute_actions:
                self.actions.cast_liberation()
            self._liberation_start_ts = self._clock()
            self._liberation_saw_hide = False
            self._liberation_recover_streak = 0
            self.phase = FsmPhase.LIBERATION_WAIT
            return FsmDecision(FsmPhase.LIBERATION_WAIT, "CAST_R")

        # 8. 优先级 2：声骸技能 (Q)
        if self.cfg.enable_echo and state.q_ready and now >= self._q_cooldown_until:
            if self.execute_actions:
                self.actions.cast_echo()
            self._q_cooldown_until = self._clock() + 1.0
            return FsmDecision(FsmPhase.COMBAT, "CAST_Q")

        # 9. 优先级 3：共鸣技能 (E) + 2.0 s 防空按保护
        if not state.e_ready:
            self._e_first_try_ts = None
        elif now >= self._e_cooldown_until:
            if self._e_first_try_ts is None:
                self._e_first_try_ts = now
            if (now - self._e_first_try_ts) < self.cfg.e_stuck_timeout_s:
                if self.execute_actions:
                    self.actions.cast_resonance()
                return FsmDecision(FsmPhase.COMBAT, "CAST_E")
            logger.debug("E 技能连续亮起超过 %.1f s，触发防空按冷却。", self.cfg.e_stuck_timeout_s)
            self._e_cooldown_until = now + 2.5
            self._e_first_try_ts = None

        # 10. 优先级 4：切人条件检查（切人 CD >= 1.1 s，协奏满或站场超时 6.5 s；无战斗信号时禁止切人）
        can_switch = (
            state.in_combat
            and state.team_size >= 2
            and (now - self._last_switch_ts) >= self.cfg.switch_cooldown_s
        )
        on_field_s = now - self._on_field_since
        if can_switch and (state.concerto_full or on_field_s >= self.cfg.max_on_field_s):
            next_slot = self._choose_next_slot(state.current_slot, state.team_size)
            if next_slot != state.current_slot:
                reason = "concerto_full" if state.concerto_full else f"timeout_{on_field_s:.1f}s"
                switched = self._execute_switch_closed_loop(
                    target_slot=next_slot,
                    has_intro=state.concerto_full,
                    grab_state_fn=grab_state_fn,
                    is_active_fn=is_active_fn,
                )
                return FsmDecision(
                    FsmPhase.COMBAT,
                    f"SWITCH_SLOT_{next_slot + 1}",
                    f"{reason}, ok={switched}",
                )

        # 11. 优先级 5：重击与普攻穿插
        pref = self.cfg.slot_pref(state.current_slot)
        should_heavy = (
            state.forte_full
            or (pref.prefer_heavy and self._normal_count >= 1)
            or (self._normal_count >= pref.heavy_every_n_normals)
        )
        if should_heavy:
            if self.execute_actions:
                self.actions.heavy_attack(hold_ms=pref.heavy_hold_ms)
            self._normal_count = 0
            return FsmDecision(
                FsmPhase.COMBAT,
                "HEAVY_ATTACK",
                "forte_full" if state.forte_full else f"hold={pref.heavy_hold_ms:.0f}ms",
            )

        if self.execute_actions:
            self.actions.normal_attack(include_gap=True)
        self._normal_count += 1
        return FsmDecision(FsmPhase.COMBAT, "NORMAL_ATTACK", f"combo={self._normal_count}")
