"""第 4 阶段单元测试：战斗轮切状态机、闭环切人、防卡死/防振荡保护与战后声骸吸收流程。"""

from __future__ import annotations

import random
import unittest

from pc.capture.window_utils import ClientRect
from pc.combat import (
    AbsorbOutcome,
    AutoReviveConfig,
    CombatActions,
    CombatFSM,
    DEFAULT_KEYMAP_YAML,
    DEFAULT_ROTATION_YAML,
    FarmMode,
    FarmingConfig,
    FsmPhase,
    KeymapConfig,
    PostCombatAbsorbConfig,
    PostCombatAbsorber,
    RestartOutcome,
    ReviveHandler,
    ReviveOutcome,
    RewardCancelHandler,
    RewardCancelOutcome,
    RotationConfig,
    SessionStats,
    StageRestarter,
    format_duration,
)
from pc.hid import CmdCode, FrameDecoder, HidTransport, HumanizedConfig, HumanizedController
from pc.vision.state import CombatState


class _FakeSerial:
    def __init__(self) -> None:
        self.is_open = True
        self.written = bytearray()

    def write(self, data: bytes) -> int:
        self.written.extend(data)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.is_open = False


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, float(seconds))


def _mk_state(**overrides) -> CombatState:
    base = dict(
        timestamp=0.0,
        in_team=True,
        team_size=3,
        current_slot=0,
        has_target=True,
        has_enemy_hp=True,
        e_ready=False,
        q_ready=False,
        r_ready=False,
        concerto_ratio=0.0,
        forte_full=False,
        has_pickup_f=False,
        has_absorb_prompt=False,
        absorb_need_scroll=False,
        has_retry_dialog=False,
        has_revive_dialog=False,
        has_reward_dialog=False,
    )
    base.update(overrides)
    return CombatState(**base)


class TestPhase4Combat(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FakeClock()
        self.fake_ser = _FakeSerial()
        self.transport = HidTransport(port="COM_TEST", dry_run=False)
        self.transport._ser = self.fake_ser
        self.ctrl = HumanizedController(
            transport=self.transport,
            config=HumanizedConfig(),
            rng=random.Random(123),
            sleep_fn=self.clock.sleep,
        )
        self.actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

    def _sent_frames(self):
        return FrameDecoder().feed(bytes(self.fake_ser.written))

    def test_load_yaml_configs(self) -> None:
        km = KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML)
        rot = RotationConfig.from_yaml(DEFAULT_ROTATION_YAML)
        self.assertEqual(km.resonance, "e")
        self.assertEqual(km.interact, "f")
        self.assertEqual(km.team_slots, ("1", "2", "3"))
        self.assertEqual(rot.rotation_order, (0, 1, 2))
        self.assertTrue(rot.post_combat_absorb.enabled)
        self.assertAlmostEqual(rot.switch_cooldown_s, 1.1)

    def test_priority_r_q_e_and_e_stuck_guard(self) -> None:
        cfg = RotationConfig(e_stuck_timeout_s=2.0, liberation_timeout_s=7.0)
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            rng=random.Random(1),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        # 进战
        d0 = fsm.step(_mk_state())
        self.assertEqual(d0.action, "ENTER_COMBAT")

        # 优先级 1：R 优先于 Q 与 E，释放后进入 LIBERATION_WAIT
        d1 = fsm.step(_mk_state(r_ready=True, q_ready=True, e_ready=True))
        self.assertEqual(d1.action, "CAST_R")
        self.assertEqual(fsm.phase, FsmPhase.LIBERATION_WAIT)

        # 大招动画期间 in_team=False 不触发脱战，恢复 in_team=True 后回到 COMBAT
        self.clock.sleep(1.0)
        d_anim = fsm.step(_mk_state(in_team=False, has_target=False, has_enemy_hp=False))
        self.assertEqual(d_anim.phase, FsmPhase.LIBERATION_WAIT)
        self.clock.sleep(1.0)
        d_done = fsm.step(_mk_state(in_team=True))
        self.assertEqual(d_done.action, "LIBERATION_DONE")
        self.assertEqual(fsm.phase, FsmPhase.COMBAT)

        # 优先级 2：Q 优先于 E
        d2 = fsm.step(_mk_state(q_ready=True, e_ready=True))
        self.assertEqual(d2.action, "CAST_Q")

        # 优先级 3：E 连续亮起超过 2.0 s 触发防空按冷却，不再死按 E
        d3 = fsm.step(_mk_state(e_ready=True))
        self.assertEqual(d3.action, "CAST_E")
        self.clock.sleep(2.1)
        d4 = fsm.step(_mk_state(e_ready=True))
        self.assertEqual(d4.action, "NORMAL_ATTACK")

    def test_r_false_positive_does_not_starve_normal_attack(self) -> None:
        fsm = CombatFSM(self.actions, clock_fn=self.clock, sleep_fn=self.clock.sleep)
        fsm.step(_mk_state())
        # R 误报为 True 但实际按 R 未隐藏 HUD -> 0.85 s 后退出并进入 2.5 s 冷却，允许正常普攻
        self.assertEqual(fsm.step(_mk_state(r_ready=True)).action, "CAST_R")
        self.clock.sleep(0.90)
        self.assertEqual(fsm.step(_mk_state(r_ready=True)).action, "LIBERATION_DONE")
        self.assertEqual(fsm.step(_mk_state(r_ready=True)).action, "NORMAL_ATTACK")

    def test_target_lock_anti_oscillation(self) -> None:
        fsm = CombatFSM(self.actions, clock_fn=self.clock, sleep_fn=self.clock.sleep)
        fsm.step(_mk_state(has_target=False, has_enemy_hp=True))

        # 第一次发现血条未锁敌 -> 按中键锁敌
        d1 = fsm.step(_mk_state(has_target=False, has_enemy_hp=True))
        self.assertEqual(d1.action, "LOCK_TARGET")

        # 100 ms 内处于冷却窗口，禁止再次按中键（避免刚锁上又解锁）
        self.clock.sleep(0.10)
        d2 = fsm.step(_mk_state(has_target=False, has_enemy_hp=True))
        self.assertNotEqual(d2.action, "LOCK_TARGET")

        # 超过 450 ms 后允许重试锁敌
        self.clock.sleep(0.50)
        d3 = fsm.step(_mk_state(has_target=False, has_enemy_hp=True))
        self.assertEqual(d3.action, "LOCK_TARGET")

    def test_closed_loop_switch_and_intro_buffer(self) -> None:
        cfg = RotationConfig(switch_cooldown_s=1.1, intro_buffer_min_s=1.0, intro_buffer_max_s=1.0)
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            rng=random.Random(2),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        fsm.step(_mk_state(current_slot=0))
        self.clock.sleep(1.5)

        # 模拟切人瞬间先闪现一帧 in_team=False（变奏动画），再落到 2 号位 (slot=1)
        seq = iter([
            _mk_state(in_team=False, current_slot=-1),
            _mk_state(in_team=True, current_slot=1),
        ])
        d_sw = fsm.step(
            _mk_state(current_slot=0, concerto_ratio=1.0),
            grab_state_fn=lambda: next(seq, _mk_state(current_slot=1)),
        )
        self.assertEqual(d_sw.action, "SWITCH_SLOT_2")
        self.assertIn("ok=True", d_sw.detail)

        # 满协奏切入后应进入变奏普攻缓冲（不立刻按 E）
        d_buf = fsm.step(_mk_state(current_slot=1, e_ready=True))
        self.assertEqual(d_buf.action, "INTRO_BUFFER_ATTACK")

    def test_not_in_team_7s_safety_stop(self) -> None:
        fsm = CombatFSM(self.actions, clock_fn=self.clock, sleep_fn=self.clock.sleep)
        fsm.step(_mk_state())
        self.fake_ser.written.clear()

        fsm.step(_mk_state(in_team=False, has_target=False, has_enemy_hp=False))
        self.clock.sleep(7.2)
        d_stop = fsm.step(_mk_state(in_team=False, has_target=False, has_enemy_hp=False))
        self.assertEqual(d_stop.action, "SAFETY_STOP")
        self.assertEqual(fsm.phase, FsmPhase.IDLE)
        self.assertIn(CmdCode.RELEASE_ALL, [f.cmd for f in self._sent_frames()])

    def test_post_combat_absorb_scroll_and_f_tap(self) -> None:
        absorber = PostCombatAbsorber(
            actions=self.actions,
            config=PostCombatAbsorbConfig(drop_wait_min_s=0.1, drop_wait_max_s=0.1),
            rng=random.Random(3),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        seq = iter([
            # 原地发现“吸收”且需滚轮下滚
            _mk_state(has_target=False, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True, absorb_need_scroll=True),
            # 滚轮后刷新帧
            _mk_state(has_target=False, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True, absorb_need_scroll=False),
            # 第一次按 F 后提示消失 -> 提前结束
            _mk_state(has_target=False, has_enemy_hp=False, has_pickup_f=False, has_absorb_prompt=False),
        ])
        outcome = absorber.run(
            grab_state_fn=lambda: next(seq, _mk_state(has_target=False, has_enemy_hp=False)),
            is_active_fn=lambda: True,
        )
        self.assertEqual(outcome, AbsorbOutcome.ABSORBED)
        cmds = [f.cmd for f in self._sent_frames()]
        self.assertIn(CmdCode.MOUSE_WHEEL, cmds)
        self.assertIn(CmdCode.KEY_TAP, cmds)

    def test_post_combat_search_walk_interrupts_on_combat_and_releases_keys(self) -> None:
        absorber = PostCombatAbsorber(
            actions=self.actions,
            config=PostCombatAbsorbConfig(
                drop_wait_min_s=0.08,
                drop_wait_max_s=0.08,
                recenter_camera_before_walk=False,
            ),
            rng=random.Random(4),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        polls = {"n": 0}

        def _grab():
            polls["n"] += 1
            # 前 4 次无提示进入走位，第 5 次走位中引到新怪 -> 立刻中断
            if polls["n"] >= 5:
                return _mk_state(has_target=False, has_enemy_hp=True)
            return _mk_state(has_target=False, has_enemy_hp=False)

        outcome = absorber.run(grab_state_fn=_grab, is_active_fn=lambda: True)
        self.assertEqual(outcome, AbsorbOutcome.REENTERED_COMBAT)

        # 验证走位期间发出的每个 KEY_DOWN 均被成对 KEY_UP 释放
        cmds = [f.cmd for f in self._sent_frames()]
        self.assertEqual(cmds.count(CmdCode.KEY_DOWN), cmds.count(CmdCode.KEY_UP))
        self.assertGreaterEqual(cmds.count(CmdCode.KEY_DOWN), 1)

    def test_post_combat_misclick_esc_recovery(self) -> None:
        absorber = PostCombatAbsorber(
            actions=self.actions,
            config=PostCombatAbsorbConfig(
                drop_wait_min_s=0.05,
                drop_wait_max_s=0.05,
                misclick_esc_after_s=0.3,
            ),
            rng=random.Random(5),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        # 第一帧命中 F+吸收；按 F 后持续 in_team=False 超过 0.3 s -> 应自动按 Esc (0xB1)
        state_calls = {"n": 0}

        def _grab():
            state_calls["n"] += 1
            if state_calls["n"] == 1:
                return _mk_state(has_target=False, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True)
            if state_calls["n"] <= 12:
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=False)
            return _mk_state(in_team=True, has_target=False, has_enemy_hp=False)

        outcome = absorber.run(grab_state_fn=_grab, is_active_fn=lambda: True)
        self.assertEqual(outcome, AbsorbOutcome.ABSORBED)
        tap_keys = [f.payload[0] for f in self._sent_frames() if f.cmd == CmdCode.KEY_TAP]
        self.assertIn(ord("f"), tap_keys)
        self.assertIn(0xB1, tap_keys)  # Esc

    def test_click_normalized_box_closed_loop_with_non_unit_gain(self) -> None:
        # 模拟 Windows 指针灵敏度增益 1.6x：发送相对 HID 位移时实际桌面光标按 1.6x 移动
        cursor = [960.0, 540.0]
        gain = 1.6
        orig_move = self.transport.mouse_move

        def _sim_move(dx: int, dy: int) -> bool:
            ok = orig_move(dx, dy)
            if ok:
                cursor[0] += dx * gain
                cursor[1] += dy * gain
            return ok

        self.transport.mouse_move = _sim_move  # type: ignore[method-assign]
        actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
            get_cursor_pos_fn=lambda: (int(round(cursor[0])), int(round(cursor[1]))),
            get_client_rect_fn=lambda: ClientRect(0, 0, 1920, 1080),
            rng=random.Random(7),
        )
        retry_box = (0.2451, 0.6042, 0.4258, 0.6510)
        ok = actions.click_normalized_box(retry_box)
        self.assertTrue(ok)
        # 光标必须准确落入目标按钮像素范围内
        self.assertTrue(int(0.2451 * 1920) <= cursor[0] <= int(0.4258 * 1920))
        self.assertTrue(int(0.6042 * 1080) <= cursor[1] <= int(0.6510 * 1080))
        cmds = [f.cmd for f in self._sent_frames()]
        self.assertIn(CmdCode.MOUSE_MOVE, cmds)
        self.assertIn(CmdCode.MOUSE_CLICK, cmds)

    def test_click_normalized_box_aborts_if_cursor_stalls_outside(self) -> None:
        # 光标卡死在按钮外（例如鼠标被游戏锁死）-> 严禁下发 MOUSE_CLICK
        actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
            get_cursor_pos_fn=lambda: (100, 100),
            get_client_rect_fn=lambda: ClientRect(0, 0, 1920, 1080),
            rng=random.Random(8),
        )
        ok = actions.click_normalized_box((0.2451, 0.6042, 0.4258, 0.6510))
        self.assertFalse(ok)
        cmds = [f.cmd for f in self._sent_frames()]
        self.assertNotIn(CmdCode.MOUSE_CLICK, cmds)

    def test_stage_restarter_happy_path_and_open_world_safety(self) -> None:
        # 1. 副本正常路径：Esc -> 弹出重新挑战弹窗 -> 点击 -> 黑屏加载 -> 恢复 HUD -> 前移 W 接怪
        cursor = [960.0, 540.0]
        orig_move = self.transport.mouse_move

        def _sim_move(dx: int, dy: int) -> bool:
            ok = orig_move(dx, dy)
            if ok:
                cursor[0] += dx
                cursor[1] += dy
            return ok

        self.transport.mouse_move = _sim_move  # type: ignore[method-assign]
        actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
            get_cursor_pos_fn=lambda: (int(round(cursor[0])), int(round(cursor[1]))),
            get_client_rect_fn=lambda: ClientRect(0, 0, 1920, 1080),
            rng=random.Random(9),
        )
        restarter = StageRestarter(
            actions=actions,
            config=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE,
                restart_delay_s=0.05,
                dialog_wait_timeout_s=2.0,
                reload_timeout_s=10.0,
                walk_forward_after_reload=True,
                walk_forward_s=1.5,
            ),
            rng=random.Random(9),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        phase = {"stage": "idle"}
        orig_tap = self.transport.key_tap
        orig_click = self.transport.mouse_click
        walk_polls = {"n": 0}

        def _sim_tap(key, hold_ms):
            ok = orig_tap(key, hold_ms)
            if ok and key == "esc" and phase["stage"] == "idle":
                phase["stage"] = "dialog"
            return ok

        def _sim_click(btn, hold_ms):
            ok = orig_click(btn, hold_ms)
            if ok and phase["stage"] == "dialog":
                phase["stage"] = "loading"
            return ok

        self.transport.key_tap = _sim_tap  # type: ignore[method-assign]
        self.transport.mouse_click = _sim_click  # type: ignore[method-assign]
        loading_polls = {"n": 0}

        def _grab():
            if phase["stage"] == "idle":
                return _mk_state(in_team=True, has_target=False, has_enemy_hp=False)
            if phase["stage"] == "dialog":
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=True)
            if phase["stage"] == "loading":
                loading_polls["n"] += 1
                if loading_polls["n"] >= 23:
                    phase["stage"] = "reloaded"
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=False)
            walk_polls["n"] += 1
            if walk_polls["n"] >= 16:
                return _mk_state(in_team=True, has_target=False, has_enemy_hp=True)
            return _mk_state(in_team=True, has_target=False, has_enemy_hp=False)

        outcome = restarter.run(grab_state_fn=_grab, is_active_fn=lambda: True)
        self.assertEqual(outcome, RestartOutcome.REENTERED_COMBAT)
        cmds = [f.cmd for f in self._sent_frames()]
        self.assertIn(CmdCode.MOUSE_CLICK, cmds)
        self.assertEqual(cmds.count(CmdCode.KEY_DOWN), cmds.count(CmdCode.KEY_UP))

        # 2. 大世界安全保护：按 Esc 后进入非“重新挑战”菜单 -> 自动再按 Esc 关闭且严禁点击鼠标
        self.fake_ser.written.clear()
        self.transport.key_tap = orig_tap  # type: ignore[method-assign]
        self.transport.mouse_click = orig_click  # type: ignore[method-assign]
        esc_seen = {"n": 0}

        def _grab_open_world():
            # 第一次检测为常规 HUD，按 Esc 后变为非队伍菜单但无 retry dialog
            esc_seen["n"] += 1
            if esc_seen["n"] == 1:
                return _mk_state(in_team=True, has_target=False, has_enemy_hp=False)
            return _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=False)

        outcome_ow = restarter.run(grab_state_fn=_grab_open_world, is_active_fn=lambda: True)
        self.assertEqual(outcome_ow, RestartOutcome.DIALOG_NOT_FOUND)
        ow_frames = self._sent_frames()
        ow_esc_count = sum(
            1 for f in ow_frames if f.cmd == CmdCode.KEY_TAP and f.payload[0] == 0xB1
        )
        self.assertGreaterEqual(ow_esc_count, 2)  # 打开菜单 + 自动关闭菜单
        self.assertNotIn(CmdCode.MOUSE_CLICK, [f.cmd for f in ow_frames])

    def test_fsm_farm_mode_respawn_vs_restart(self) -> None:
        # 1. 原地刷新模式：脱战后不触发 StageRestarter
        called = {"count": 0}

        class _SpyRestarter(StageRestarter):
            def run(self, grab_state_fn, is_active_fn):
                called["count"] += 1
                return RestartOutcome.RESTARTED

        cfg_respawn = RotationConfig(
            out_of_combat_grace_s=0.5,
            post_combat_absorb=PostCombatAbsorbConfig(enabled=False),
            farming=FarmingConfig(mode=FarmMode.RESPAWN_IN_PLACE),
        )
        fsm_respawn = CombatFSM(
            self.actions,
            config=cfg_respawn,
            restarter=_SpyRestarter(self.actions, config=cfg_respawn.farming),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        fsm_respawn.step(_mk_state())
        self.clock.sleep(0.6)
        dec1 = fsm_respawn.step(
            _mk_state(has_target=False, has_enemy_hp=False),
            grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(dec1.action, "OUT_OF_COMBAT")
        self.assertEqual(called["count"], 0)

        # 2. 重新挑战模式：脱战后自动调用 StageRestarter
        cfg_restart = RotationConfig(
            out_of_combat_grace_s=0.5,
            post_combat_absorb=PostCombatAbsorbConfig(enabled=False),
            farming=FarmingConfig(mode=FarmMode.RESTART_CHALLENGE),
        )
        fsm_restart = CombatFSM(
            self.actions,
            config=cfg_restart,
            restarter=_SpyRestarter(self.actions, config=cfg_restart.farming),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        fsm_restart.step(_mk_state())
        self.clock.sleep(0.6)
        dec2 = fsm_restart.step(
            _mk_state(has_target=False, has_enemy_hp=False),
            grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(dec2.action, "STAGE_RESTART")
        self.assertEqual(called["count"], 1)

    def test_restart_mode_fast_out_of_combat_and_silence_guard(self) -> None:
        cfg = RotationConfig(
            out_of_combat_grace_s=3.0,
            combat_silence_after_s=0.35,
            post_combat_absorb=PostCombatAbsorbConfig(enabled=False),
            farming=FarmingConfig(mode=FarmMode.RESTART_CHALLENGE, fast_out_of_combat_s=1.2),
        )
        called = {"count": 0}

        class _SpyRestarter(StageRestarter):
            def run(self, grab_state_fn, is_active_fn):
                called["count"] += 1
                return RestartOutcome.RESTARTED

        fsm = CombatFSM(
            self.actions,
            config=cfg,
            restarter=_SpyRestarter(self.actions, config=cfg.farming),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        fsm.step(_mk_state())
        self.fake_ser.written.clear()

        # 无战斗信号 0.1 s：即使 r_ready=True 且协奏满，也不应空放大招或切人
        self.clock.sleep(0.10)
        d_early = fsm.step(
            _mk_state(has_target=False, has_enemy_hp=False, r_ready=True, concerto_ratio=1.0)
        )
        self.assertNotIn(d_early.action, ("CAST_R", "SWITCH_SLOT_2"))

        # 无战斗信号达到 0.40 s（>= 0.35 s 静默阈值）：立即停手观察等待脱战确认
        self.clock.sleep(0.30)
        self.fake_ser.written.clear()
        d_wait = fsm.step(_mk_state(has_target=False, has_enemy_hp=False, e_ready=True))
        self.assertEqual(d_wait.action, "WAIT_OUT_OF_COMBAT")
        self.assertEqual(len(self._sent_frames()), 0)

        # 达到副本快速脱战阈值 1.2 s（远快于大世界 3.0 s）：立刻触发 STAGE_RESTART
        self.clock.sleep(0.85)
        d_restart = fsm.step(
            _mk_state(has_target=False, has_enemy_hp=False),
            grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(d_restart.action, "STAGE_RESTART")
        self.assertEqual(called["count"], 1)

    def test_restart_mode_absorb_ignores_false_combat_and_triggers_restart(self) -> None:
        # 模拟副本中 Boss 刚死出现“吸收”提示，同时吸收特效触发假阳性 has_target/has_enemy_hp
        # 期望：立即脱战吸收 -> 忽略假阳性完成吸收 -> 直接调用 StageRestarter，绝不拉回战斗
        called = {"count": 0}

        class _SpyRestarter(StageRestarter):
            def run(self, grab_state_fn, is_active_fn):
                called["count"] += 1
                return RestartOutcome.RESTARTED

        cfg = RotationConfig(
            post_combat_absorb=PostCombatAbsorbConfig(
                enabled=True,
                drop_wait_min_s=0.1,
                drop_wait_max_s=0.1,
                f_tap_count=3,
            ),
            farming=FarmingConfig(mode=FarmMode.RESTART_CHALLENGE),
        )
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            restarter=_SpyRestarter(self.actions, config=cfg.farming),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        fsm.step(_mk_state())

        # 按 F 吸收后模拟：特效引发假阳性 in_combat=True，且旁边仍有领奖花柱导致 has_pickup_f=True、has_absorb_prompt=False
        grab_seq = iter([
            _mk_state(has_target=True, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=False),
            _mk_state(has_target=True, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=False),
        ])
        dec = fsm.step(
            _mk_state(has_target=True, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True),
            grab_state_fn=lambda: next(
                grab_seq,
                _mk_state(has_target=False, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=False),
            ),
        )
        self.assertEqual(dec.action, "STAGE_RESTART")
        self.assertEqual(called["count"], 1)
        # 验证仅按了 1 次 F（吸完后“吸收”文案消失即停手，不再连按误点领奖花柱）
        f_taps = [f for f in self._sent_frames() if f.cmd == CmdCode.KEY_TAP and f.payload[0] == ord("f")]
        self.assertEqual(len(f_taps), 1)

    def test_stage_restarter_ignores_false_combat_before_reload_and_during_loading(self) -> None:
        # 模拟：吸收后短缓冲、按 Esc 等弹窗、点击重新挑战及加载插画期间均出现假阳性 in_combat=True
        # 期望：重开流程不被打断，仅在真正加载恢复队伍 HUD 后才检测进战
        cursor = [960.0, 540.0]
        orig_move = self.transport.mouse_move

        def _sim_move(dx: int, dy: int) -> bool:
            ok = orig_move(dx, dy)
            if ok:
                cursor[0] += dx
                cursor[1] += dy
            return ok

        self.transport.mouse_move = _sim_move  # type: ignore[method-assign]
        actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
            get_cursor_pos_fn=lambda: (int(round(cursor[0])), int(round(cursor[1]))),
            get_client_rect_fn=lambda: ClientRect(0, 0, 1920, 1080),
            rng=random.Random(11),
        )
        restarter = StageRestarter(
            actions=actions,
            config=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE,
                restart_delay_s=0.15,
                dialog_wait_timeout_s=2.0,
                reload_timeout_s=10.0,
                walk_forward_after_reload=False,
            ),
            rng=random.Random(11),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        phase = {"stage": "delay"}
        loading_polls = {"n": 0}
        orig_tap = self.transport.key_tap
        orig_click = self.transport.mouse_click

        def _sim_tap(key, hold_ms):
            ok = orig_tap(key, hold_ms)
            if ok and key == "esc" and phase["stage"] == "delay":
                phase["stage"] = "dialog"
            return ok

        def _sim_click(btn, hold_ms):
            ok = orig_click(btn, hold_ms)
            if ok and phase["stage"] == "dialog":
                phase["stage"] = "loading"
            return ok

        self.transport.key_tap = _sim_tap  # type: ignore[method-assign]
        self.transport.mouse_click = _sim_click  # type: ignore[method-assign]

        def _grab():
            if phase["stage"] == "delay":
                # 吸收后特效引发假阳性 has_target=True
                return _mk_state(in_team=True, has_target=True, has_enemy_hp=False)
            if phase["stage"] == "dialog":
                # 弹窗期仍有假阳性 has_enemy_hp=True
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=True, has_retry_dialog=True)
            if phase["stage"] == "loading":
                loading_polls["n"] += 1
                if loading_polls["n"] >= 23:
                    phase["stage"] = "reloaded"
                # 加载插画期（in_team=False）假阳性 has_enemy_hp=True 不应提前退出加载等待
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=True, has_retry_dialog=False)
            return _mk_state(in_team=True, has_target=False, has_enemy_hp=False)

        outcome = restarter.run(grab_state_fn=_grab, is_active_fn=lambda: True)
        self.assertEqual(outcome, RestartOutcome.RESTARTED)
        self.assertGreaterEqual(loading_polls["n"], 4)
        self.assertIn(CmdCode.MOUSE_CLICK, [f.cmd for f in self._sent_frames()])

    def test_revive_handler_happy_path_and_cooldown_esc_fallback(self) -> None:
        # 1. 正常复活路径：检测到复苏弹窗 -> ESP32-S3 闭环点击“确认” -> 弹窗关闭并恢复 HUD
        cursor = [960.0, 540.0]
        orig_move = self.transport.mouse_move
        orig_click = self.transport.mouse_click

        def _sim_move(dx: int, dy: int) -> bool:
            ok = orig_move(dx, dy)
            if ok:
                cursor[0] += dx
                cursor[1] += dy
            return ok

        dialog_open = {"value": True}

        def _sim_click(btn, hold_ms):
            ok = orig_click(btn, hold_ms)
            if ok:
                dialog_open["value"] = False
            return ok

        self.transport.mouse_move = _sim_move  # type: ignore[method-assign]
        self.transport.mouse_click = _sim_click  # type: ignore[method-assign]
        actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
            get_cursor_pos_fn=lambda: (int(round(cursor[0])), int(round(cursor[1]))),
            get_client_rect_fn=lambda: ClientRect(0, 0, 1920, 1080),
            rng=random.Random(12),
        )
        handler = ReviveHandler(
            actions=actions,
            config=AutoReviveConfig(
                enabled=True,
                max_click_retries=2,
                dismiss_timeout_s=0.4,
                recover_hud_timeout_s=0.5,
                fail_cooldown_s=5.0,
            ),
            rng=random.Random(12),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        def _grab_happy():
            if dialog_open["value"]:
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_revive_dialog=True)
            return _mk_state(in_team=True, current_slot=1, has_target=True, has_enemy_hp=True, has_revive_dialog=False)

        outcome = handler.run(grab_state_fn=_grab_happy, is_active_fn=lambda: True)
        self.assertEqual(outcome, ReviveOutcome.REVIVED)
        # 光标必须准确落入“确认”按钮矩形内
        self.assertTrue(int(0.6035 * 1920) <= cursor[0] <= int(0.7832 * 1920))
        self.assertTrue(int(0.7014 * 1080) <= cursor[1] <= int(0.7483 * 1080))
        self.assertIn(CmdCode.MOUSE_CLICK, [f.cmd for f in self._sent_frames()])

        # 2. 60 s 冷却/物品耗尽回退：点击“确认”后弹窗仍未关闭 -> 自动按 Esc 关闭并进入冷却保护期
        self.fake_ser.written.clear()
        self.transport.mouse_click = orig_click  # type: ignore[method-assign]
        orig_tap = self.transport.key_tap
        cd_open = {"value": True}

        def _sim_tap(key, hold_ms):
            ok = orig_tap(key, hold_ms)
            if ok and key == "esc":
                cd_open["value"] = False
            return ok

        self.transport.key_tap = _sim_tap  # type: ignore[method-assign]

        def _grab_cd():
            if cd_open["value"]:
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_revive_dialog=True)
            return _mk_state(in_team=True, current_slot=0, has_target=True, has_enemy_hp=True, has_revive_dialog=False)

        outcome_cd = handler.run(grab_state_fn=_grab_cd, is_active_fn=lambda: True)
        self.assertEqual(outcome_cd, ReviveOutcome.COOLDOWN_OR_EMPTY)
        tap_keys = [f.payload[0] for f in self._sent_frames() if f.cmd == CmdCode.KEY_TAP]
        self.assertIn(0xB1, tap_keys)  # Esc

        # 冷却保护期内再次弹窗 -> 直接按 Esc 关闭，不再重复点击“确认”
        self.fake_ser.written.clear()
        cd_open["value"] = True
        outcome_cd2 = handler.run(grab_state_fn=_grab_cd, is_active_fn=lambda: True)
        self.assertEqual(outcome_cd2, ReviveOutcome.COOLDOWN_OR_EMPTY)
        frames_cd2 = self._sent_frames()
        self.assertNotIn(CmdCode.MOUSE_CLICK, [f.cmd for f in frames_cd2])
        self.assertIn(0xB1, [f.payload[0] for f in frames_cd2 if f.cmd == CmdCode.KEY_TAP])

    def test_fsm_auto_revive_in_step_and_switch_closed_loop(self) -> None:
        revive_calls = {"count": 0}

        class _SpyReviveHandler(ReviveHandler):
            def run(self, grab_state_fn, is_active_fn):
                revive_calls["count"] += 1
                return ReviveOutcome.REVIVED

        cfg = RotationConfig(switch_cooldown_s=1.1, auto_revive=AutoReviveConfig(enabled=True))
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            revive_handler=_SpyReviveHandler(self.actions, config=cfg.auto_revive),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        # 1. 战斗中直接弹出“选择复苏物品” -> 优先于 7 s 非队伍保护立即复活并保持 COMBAT 态
        fsm.step(_mk_state(current_slot=0))
        dec_step = fsm.step(
            _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_revive_dialog=True),
            grab_state_fn=lambda: _mk_state(in_team=True, current_slot=1, has_target=True, has_enemy_hp=True),
        )
        self.assertEqual(dec_step.action, "AUTO_REVIVE")
        self.assertEqual(fsm.phase, FsmPhase.COMBAT)
        self.assertEqual(revive_calls["count"], 1)

        # 2. 轮切按 1/2/3 切到阵亡角色立刻弹出复苏弹窗 -> 闭环切人立即中断重试并调用复活
        self.clock.sleep(1.5)
        seq = iter([
            _mk_state(in_team=False, current_slot=-1, has_revive_dialog=True),
            _mk_state(in_team=True, current_slot=2, has_target=True, has_enemy_hp=True),
        ])
        dec_sw = fsm.step(
            _mk_state(current_slot=1, concerto_ratio=1.0),
            grab_state_fn=lambda: next(seq, _mk_state(in_team=True, current_slot=2)),
        )
        self.assertEqual(dec_sw.action, "SWITCH_SLOT_3")
        self.assertIn("ok=True", dec_sw.detail)
        self.assertEqual(revive_calls["count"], 2)

    def test_spiral_search_pattern_and_not_in_team_flicker_tolerance(self) -> None:
        cfg = PostCombatAbsorbConfig(
            search_pattern="spiral",
            recenter_camera_before_walk=False,
            spiral_initial_leg_s=0.20,
            spiral_leg_increment_s=0.15,
            spiral_max_loops=1,
            max_search_s=2.0,
            not_in_team_abort_frames=5,
        )
        absorber = PostCombatAbsorber(
            actions=self.actions,
            config=cfg,
            rng=random.Random(21),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        legs = absorber._build_search_legs()
        # 标准蚊香式方形螺旋：W -> D -> S -> A，且前两条边等长、后两条边递增
        self.assertEqual([d for d, _ in legs], ["w", "d", "s", "a"])
        self.assertAlmostEqual(legs[0][1], 0.20)
        self.assertAlmostEqual(legs[1][1], 0.20)
        self.assertAlmostEqual(legs[2][1], 0.35)
        self.assertAlmostEqual(legs[3][1], 0.35)

        # 走位过程中每 10 帧闪现 1 帧 in_team=False：应容忍不误判 CANCELLED，走完后返回 NOT_FOUND
        polls = {"n": 0}

        def _grab_flicker():
            polls["n"] += 1
            if polls["n"] % 10 == 0:
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=False)
            return _mk_state(in_team=True, has_target=False, has_enemy_hp=False)

        outcome = absorber.run(
            grab_state_fn=_grab_flicker,
            is_active_fn=lambda: True,
            interrupt_on_combat=False,
            skip_drop_wait=True,
        )
        self.assertEqual(outcome, AbsorbOutcome.NOT_FOUND)
        cmds = [f.cmd for f in self._sent_frames()]
        self.assertEqual(cmds.count(CmdCode.KEY_DOWN), cmds.count(CmdCode.KEY_UP))
        self.assertEqual(cmds.count(CmdCode.KEY_DOWN), 4)

    def test_restart_mode_idle_non_combat_spiral_search_then_restart(self) -> None:
        # 副本重新挑战模式下处于非战斗 IDLE 态（且没有掉落声骸）：
        # 持续达到 idle_search_after_s 后自动执行蚊香移动检测，检测无果则直接重新挑战
        restart_calls = {"count": 0}

        class _SpyRestarter(StageRestarter):
            def run(self, grab_state_fn, is_active_fn):
                restart_calls["count"] += 1
                return RestartOutcome.REENTERED_COMBAT

        cfg = RotationConfig(
            post_combat_absorb=PostCombatAbsorbConfig(
                enabled=True,
                enable_search_walk=True,
                recenter_camera_before_walk=False,
                spiral_initial_leg_s=0.10,
                spiral_leg_increment_s=0.05,
                spiral_max_loops=1,
                max_search_s=1.0,
            ),
            farming=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE,
                idle_search_after_s=1.0,
            ),
        )
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            restarter=_SpyRestarter(self.actions, config=cfg.farming),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        idle_st = _mk_state(has_target=False, has_enemy_hp=False)

        d1 = fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(d1.action, "WAIT_IDLE_SEARCH")
        self.assertEqual(restart_calls["count"], 0)

        self.clock.sleep(1.1)
        d2 = fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(d2.action, "STAGE_RESTART_COMBAT")
        self.assertEqual(restart_calls["count"], 1)
        # 确认确实先执行了蚊香走位方向键移动，无果后直接重新挑战
        cmds = [f.cmd for f in self._sent_frames()]
        self.assertGreaterEqual(cmds.count(CmdCode.KEY_DOWN), 4)
        self.assertEqual(cmds.count(CmdCode.KEY_DOWN), cmds.count(CmdCode.KEY_UP))

    def test_restart_mode_recovers_from_failed_restart_and_open_retry_dialog(self) -> None:
        # 1. 重开失败退回 IDLE 后，冷却到期自动直接重试重新挑战（不卡死、不重复白绕蚊香）
        outcomes = iter([RestartOutcome.CLICK_FAILED, RestartOutcome.REENTERED_COMBAT])
        restart_calls = {"count": 0}
        absorb_calls = {"count": 0}

        class _SpyAbsorber(PostCombatAbsorber):
            def run(self, grab_state_fn, is_active_fn, **kwargs):
                absorb_calls["count"] += 1
                return AbsorbOutcome.NOT_FOUND

        class _SpyRestarter(StageRestarter):
            def run(self, grab_state_fn, is_active_fn):
                restart_calls["count"] += 1
                return next(outcomes, RestartOutcome.REENTERED_COMBAT)

        cfg = RotationConfig(
            out_of_combat_grace_s=0.5,
            post_combat_absorb=PostCombatAbsorbConfig(enabled=True, enable_search_walk=True),
            farming=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE,
                fast_out_of_combat_s=0.5,
                idle_search_after_s=1.0,
                retry_cooldown_s=2.0,
            ),
        )
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            absorber=_SpyAbsorber(self.actions, config=cfg.post_combat_absorb),
            restarter=_SpyRestarter(self.actions, config=cfg.farming),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        idle_st = _mk_state(has_target=False, has_enemy_hp=False)

        # 进战 -> 脱战 -> 蚊香无果 -> 第 1 次重开失败 (CLICK_FAILED)
        fsm.step(_mk_state())
        self.clock.sleep(0.6)
        d_fail = fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(d_fail.action, "STAGE_RESTART")
        self.assertEqual(d_fail.detail, "click_failed")
        self.assertEqual(absorb_calls["count"], 1)
        self.assertEqual(restart_calls["count"], 1)

        # 冷却期内返回 WAIT_RESTART_COOLDOWN
        self.clock.sleep(0.5)
        d_cd = fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(d_cd.action, "WAIT_RESTART_COOLDOWN")

        # 冷却结束后直接重试重开，无需再绕一圈蚊香
        self.clock.sleep(1.6)
        d_retry = fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(d_retry.action, "STAGE_RESTART_COMBAT")
        self.assertEqual(restart_calls["count"], 2)
        self.assertEqual(absorb_calls["count"], 1)

        # 2. 画面已经处于“确认离开 / 重新挑战”弹窗 (in_team=False, has_retry_dialog=True) 时直接接管重开
        fsm.reset()
        dialog_st = _mk_state(
            in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=True
        )
        d_dlg = fsm.step(dialog_st, grab_state_fn=lambda: _mk_state())
        self.assertEqual(d_dlg.action, "STAGE_RESTART_COMBAT")
        self.assertEqual(restart_calls["count"], 3)

    def test_stage_restarter_detects_click_not_triggering_reload(self) -> None:
        # 模拟点击“重新挑战”后弹窗消失，但游戏未进入黑屏加载（持续停留在 in_team=True）
        # 期望：超过 reload_start_timeout_s 立刻判定 CLICK_FAILED，而非误判 RESTARTED
        cursor = [960.0, 540.0]
        orig_move = self.transport.mouse_move
        orig_click = self.transport.mouse_click
        dialog_open = {"value": True}

        def _sim_move(dx: int, dy: int) -> bool:
            ok = orig_move(dx, dy)
            if ok:
                cursor[0] += dx
                cursor[1] += dy
            return ok

        def _sim_click(btn, hold_ms):
            ok = orig_click(btn, hold_ms)
            if ok:
                dialog_open["value"] = False
            return ok

        self.transport.mouse_move = _sim_move  # type: ignore[method-assign]
        self.transport.mouse_click = _sim_click  # type: ignore[method-assign]

        actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
            get_cursor_pos_fn=lambda: (int(round(cursor[0])), int(round(cursor[1]))),
            get_client_rect_fn=lambda: ClientRect(0, 0, 1920, 1080),
            rng=random.Random(22),
        )
        restarter = StageRestarter(
            actions=actions,
            config=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE,
                restart_delay_s=0.0,
                reload_start_timeout_s=1.0,
                reload_timeout_s=10.0,
            ),
            rng=random.Random(22),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        def _grab():
            if dialog_open["value"]:
                return _mk_state(
                    in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=True
                )
            # 弹窗关了但一直停在队伍 HUD，没有黑屏加载
            return _mk_state(in_team=True, has_target=False, has_enemy_hp=False, has_retry_dialog=False)

        t0 = self.clock()
        outcome = restarter.run(grab_state_fn=_grab, is_active_fn=lambda: True)
        self.assertEqual(outcome, RestartOutcome.CLICK_FAILED)
        # 应在 reload_start_timeout_s 附近快速失败，绝不傻等 10 s
        self.assertLess(self.clock() - t0, 3.0)

    def test_silence_period_ignores_single_frame_false_combat_spike(self) -> None:
        called = {"count": 0}

        class _SpyRestarter(StageRestarter):
            def run(self, grab_state_fn, is_active_fn):
                called["count"] += 1
                return RestartOutcome.RESTARTED

        cfg = RotationConfig(
            out_of_combat_grace_s=3.0,
            combat_silence_after_s=0.35,
            post_combat_absorb=PostCombatAbsorbConfig(enabled=False),
            farming=FarmingConfig(mode=FarmMode.RESTART_CHALLENGE, fast_out_of_combat_s=1.2),
        )
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            restarter=_SpyRestarter(self.actions, config=cfg.farming),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        fsm.step(_mk_state())

        # 进入静默脱战观察期
        self.clock.sleep(0.45)
        d1 = fsm.step(_mk_state(has_target=False, has_enemy_hp=False))
        self.assertEqual(d1.action, "WAIT_OUT_OF_COMBAT")

        # 静默期插入 1 帧无 Boss 血条的假阳性粒子信号：不应重置脱战计时
        self.clock.sleep(0.30)
        d_spike = fsm.step(_mk_state(has_target=True, has_enemy_hp=False, has_boss_hp=False))
        self.assertEqual(d_spike.action, "WAIT_OUT_OF_COMBAT")

        # 随后到达 1.2 s 快速脱战阈值：顺利脱战并触发重新挑战
        self.clock.sleep(0.55)
        d_done = fsm.step(
            _mk_state(has_target=False, has_enemy_hp=False),
            grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(d_done.action, "STAGE_RESTART")
        self.assertEqual(called["count"], 1)

    def test_reward_cancel_handler_clicks_cancel_and_esc_fallback(self) -> None:
        # 1. 正常路径：检测到“领取奖励”弹窗 -> ESP32-S3 闭环点击左侧“取消”（严禁点右侧“确认”）
        cursor = [960.0, 540.0]
        orig_move = self.transport.mouse_move
        orig_click = self.transport.mouse_click

        def _sim_move(dx: int, dy: int) -> bool:
            ok = orig_move(dx, dy)
            if ok:
                cursor[0] += dx
                cursor[1] += dy
            return ok

        dialog_open = {"value": True}

        def _sim_click(btn, hold_ms):
            ok = orig_click(btn, hold_ms)
            if ok:
                dialog_open["value"] = False
            return ok

        self.transport.mouse_move = _sim_move  # type: ignore[method-assign]
        self.transport.mouse_click = _sim_click  # type: ignore[method-assign]
        actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
            get_cursor_pos_fn=lambda: (int(round(cursor[0])), int(round(cursor[1]))),
            get_client_rect_fn=lambda: ClientRect(0, 0, 1920, 1080),
            rng=random.Random(31),
        )
        handler = RewardCancelHandler(
            actions=actions,
            max_click_retries=2,
            dismiss_timeout_s=0.3,
            recover_hud_timeout_s=0.4,
            rng=random.Random(31),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        def _grab_happy():
            if dialog_open["value"]:
                return _mk_state(
                    in_team=False, has_target=False, has_enemy_hp=False, has_reward_dialog=True
                )
            return _mk_state(
                in_team=True, has_target=False, has_enemy_hp=False, has_reward_dialog=False
            )

        outcome = handler.run(grab_state_fn=_grab_happy, is_active_fn=lambda: True)
        self.assertEqual(outcome, RewardCancelOutcome.CANCELLED_DIALOG)
        # 光标必须准确落入左侧“取消”按钮 [0.2451, 0.6042, 0.4258, 0.6510]，绝不落入右侧“确认”
        self.assertTrue(int(0.2451 * 1920) <= cursor[0] <= int(0.4258 * 1920))
        self.assertTrue(int(0.6042 * 1080) <= cursor[1] <= int(0.6510 * 1080))
        self.assertIn(CmdCode.MOUSE_CLICK, [f.cmd for f in self._sent_frames()])

        # 2. 点击未关闭时兜底：复核弹窗仍在 -> 点按 Esc 关闭
        self.fake_ser.written.clear()
        self.transport.mouse_click = orig_click  # type: ignore[method-assign]
        orig_tap = self.transport.key_tap
        esc_open = {"value": True}

        def _sim_tap(key, hold_ms):
            ok = orig_tap(key, hold_ms)
            if ok and key == "esc":
                esc_open["value"] = False
            return ok

        self.transport.key_tap = _sim_tap  # type: ignore[method-assign]

        def _grab_esc():
            if esc_open["value"]:
                return _mk_state(
                    in_team=False, has_target=False, has_enemy_hp=False, has_reward_dialog=True
                )
            return _mk_state(
                in_team=True, has_target=False, has_enemy_hp=False, has_reward_dialog=False
            )

        outcome_esc = handler.run(grab_state_fn=_grab_esc, is_active_fn=lambda: True)
        self.assertEqual(outcome_esc, RewardCancelOutcome.DISMISSED_BY_ESC)
        tap_keys = [f.payload[0] for f in self._sent_frames() if f.cmd == CmdCode.KEY_TAP]
        self.assertIn(0xB1, tap_keys)  # Esc

    def test_post_combat_absorb_cancels_misclicked_reward_dialog(self) -> None:
        cancel_calls = {"count": 0}

        class _SpyRewardHandler(RewardCancelHandler):
            def run(self, grab_state_fn, is_active_fn):
                cancel_calls["count"] += 1
                return RewardCancelOutcome.CANCELLED_DIALOG

        absorber = PostCombatAbsorber(
            actions=self.actions,
            config=PostCombatAbsorbConfig(drop_wait_min_s=0.05, drop_wait_max_s=0.05),
            reward_handler=_SpyRewardHandler(self.actions),
            rng=random.Random(32),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        # 按 F 吸收后误触弹出“领取奖励”弹窗 -> 立即调用取消处理器
        seq = iter([
            _mk_state(has_target=False, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True),
            _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_reward_dialog=True),
        ])
        outcome = absorber.run(
            grab_state_fn=lambda: next(
                seq, _mk_state(in_team=True, has_target=False, has_enemy_hp=False)
            ),
            is_active_fn=lambda: True,
        )
        self.assertEqual(outcome, AbsorbOutcome.ABSORBED)
        self.assertEqual(cancel_calls["count"], 1)

    def test_fsm_and_restarter_cancel_post_combat_reward_dialog(self) -> None:
        cancel_calls = {"count": 0}

        class _SpyRewardHandler(RewardCancelHandler):
            def run(self, grab_state_fn, is_active_fn):
                cancel_calls["count"] += 1
                return RewardCancelOutcome.CANCELLED_DIALOG

        cfg = RotationConfig(
            post_combat_absorb=PostCombatAbsorbConfig(enabled=False),
            farming=FarmingConfig(mode=FarmMode.RESTART_CHALLENGE, restart_delay_s=0.10),
        )
        spy_reward = _SpyRewardHandler(self.actions)
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            reward_handler=spy_reward,
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        # 1. FSM.step() 顶层在战后/待机态见到 has_reward_dialog -> 立刻取消，绝不卡在 7 s WAIT_HUD
        dec = fsm.step(
            _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_reward_dialog=True),
            grab_state_fn=lambda: _mk_state(in_team=True, has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(dec.action, "REWARD_CANCEL")
        self.assertEqual(fsm.phase, FsmPhase.IDLE)
        self.assertEqual(cancel_calls["count"], 1)

        # 2. StageRestarter 战后缓冲期延迟弹出“领取奖励” -> 先取消奖励弹窗，再正常按 Esc 点击重新挑战
        cursor = [960.0, 540.0]
        orig_move = self.transport.mouse_move
        orig_tap = self.transport.key_tap
        orig_click = self.transport.mouse_click

        def _sim_move(dx: int, dy: int) -> bool:
            ok = orig_move(dx, dy)
            if ok:
                cursor[0] += dx
                cursor[1] += dy
            return ok

        stage = {"name": "reward_popup"}
        loading_polls = {"n": 0}

        class _DismissRewardHandler(RewardCancelHandler):
            def run(self, grab_state_fn, is_active_fn):
                cancel_calls["count"] += 1
                stage["name"] = "idle"
                return RewardCancelOutcome.CANCELLED_DIALOG

        def _sim_tap(key, hold_ms):
            ok = orig_tap(key, hold_ms)
            if ok and key == "esc" and stage["name"] == "idle":
                stage["name"] = "retry_dialog"
            return ok

        def _sim_click(btn, hold_ms):
            ok = orig_click(btn, hold_ms)
            if ok and stage["name"] == "retry_dialog":
                stage["name"] = "loading"
            return ok

        self.transport.mouse_move = _sim_move  # type: ignore[method-assign]
        self.transport.key_tap = _sim_tap  # type: ignore[method-assign]
        self.transport.mouse_click = _sim_click  # type: ignore[method-assign]

        actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
            get_cursor_pos_fn=lambda: (int(round(cursor[0])), int(round(cursor[1]))),
            get_client_rect_fn=lambda: ClientRect(0, 0, 1920, 1080),
            rng=random.Random(33),
        )
        restarter = StageRestarter(
            actions=actions,
            config=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE,
                restart_delay_s=0.10,
                reload_timeout_s=10.0,
                walk_forward_after_reload=False,
            ),
            reward_handler=_DismissRewardHandler(actions),
            rng=random.Random(33),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        def _grab_stage():
            if stage["name"] == "reward_popup":
                return _mk_state(
                    in_team=False, has_target=False, has_enemy_hp=False, has_reward_dialog=True
                )
            if stage["name"] == "idle":
                return _mk_state(in_team=True, has_target=False, has_enemy_hp=False)
            if stage["name"] == "retry_dialog":
                return _mk_state(
                    in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=True
                )
            if stage["name"] == "loading":
                loading_polls["n"] += 1
                if loading_polls["n"] >= 23:
                    stage["name"] = "reloaded"
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=False)
            return _mk_state(in_team=True, has_target=False, has_enemy_hp=False)

        outcome = restarter.run(grab_state_fn=_grab_stage, is_active_fn=lambda: True)
        self.assertEqual(outcome, RestartOutcome.RESTARTED)
        self.assertEqual(cancel_calls["count"], 2)

    def test_expanded_spiral_defaults_and_3_loop_coverage(self) -> None:
        rot = RotationConfig.from_yaml(DEFAULT_ROTATION_YAML)
        cfg = rot.post_combat_absorb
        self.assertEqual(cfg.spiral_max_loops, 3)
        self.assertAlmostEqual(cfg.spiral_initial_leg_s, 0.50)
        self.assertAlmostEqual(cfg.spiral_leg_increment_s, 0.50)
        self.assertGreaterEqual(cfg.max_search_s, 21.0)

        absorber = PostCombatAbsorber(
            actions=self.actions,
            config=cfg,
            rng=random.Random(41),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        legs = absorber._build_search_legs()
        self.assertEqual(len(legs), 12)
        self.assertEqual([d for d, _ in legs], ["w", "d", "s", "a"] * 3)
        self.assertAlmostEqual(legs[0][1], 0.50)
        self.assertAlmostEqual(legs[-1][1], 3.00)
        self.assertAlmostEqual(sum(dur for _, dur in legs), 21.0)

    def test_session_stats_f8_timing_echo_count_and_csv_export(self) -> None:
        from datetime import datetime
        from pathlib import Path
        import tempfile

        fake_wall = {"dt": datetime(2026, 12, 17, 1, 2, 3)}
        stats = SessionStats(
            clock_fn=self.clock,
            wall_now_fn=lambda: fake_wall["dt"],
        )

        # 未按 F8 开启前不计时
        self.clock.sleep(10.0)
        self.assertAlmostEqual(stats.snapshot().active_runtime_s, 0.0)
        self.assertEqual(stats.snapshot().first_started_at, "")

        # 按 F8 开启运行 65 秒，期间吸收 2 个声骸
        stats.set_automation_active(True)
        self.clock.sleep(65.0)
        stats.record_echo_absorbed(1)
        stats.record_echo_absorbed(1)
        snap1 = stats.snapshot()
        self.assertTrue(snap1.is_timing)
        self.assertAlmostEqual(snap1.active_runtime_s, 65.0)
        self.assertEqual(snap1.active_runtime_text, "00:01:05")
        self.assertEqual(snap1.first_started_at, "2026-12-17 01:02:03")
        self.assertEqual(snap1.absorbed_echoes, 2)

        # 按 F8 暂停 120 秒：计时冻结，不计入运行时间
        stats.set_automation_active(False)
        self.clock.sleep(120.0)
        snap2 = stats.snapshot()
        self.assertFalse(snap2.is_timing)
        self.assertAlmostEqual(snap2.active_runtime_s, 65.0)

        # 再次按 F8 恢复运行 55 秒（总计 120 秒），吸收第 3 个声骸
        fake_wall["dt"] = datetime(2026, 12, 17, 1, 6, 0)
        stats.set_automation_active(True)
        self.clock.sleep(55.0)
        stats.record_echo_absorbed(1)
        stats.set_automation_active(False)
        snap3 = stats.snapshot()
        self.assertAlmostEqual(snap3.active_runtime_s, 120.0)
        self.assertEqual(snap3.active_runtime_text, "00:02:00")
        self.assertEqual(snap3.first_started_at, "2026-12-17 01:02:03")
        self.assertEqual(snap3.absorbed_echoes, 3)
        self.assertAlmostEqual(snap3.echoes_per_hour, 90.0)
        self.assertEqual(format_duration(3661.9), "01:01:01")

        # 导出 CSV 历史记录
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "logs" / "session_history.csv"
            saved = stats.append_csv_record(
                csv_path, farm_mode="restart_challenge", dry_run=False
            )
            self.assertEqual(saved, csv_path)
            content = csv_path.read_text(encoding="utf-8-sig")
            self.assertIn("f8_active_hms", content)
            self.assertIn("00:02:00,3,90.00,restart_challenge,false", content)

        # 清零时若 keep_timing=True 且正在运行，则从此刻重新计时
        stats.set_automation_active(True)
        self.clock.sleep(10.0)
        stats.reset(keep_timing=True)
        self.clock.sleep(5.0)
        snap4 = stats.snapshot()
        self.assertTrue(snap4.is_timing)
        self.assertAlmostEqual(snap4.active_runtime_s, 5.0)
        self.assertEqual(snap4.absorbed_echoes, 0)

    def test_fsm_counts_absorbed_echoes_and_survives_reset(self) -> None:
        outcomes = iter([AbsorbOutcome.ABSORBED, AbsorbOutcome.NOT_FOUND, AbsorbOutcome.ABSORBED])
        callback_counts: list[int] = []

        class _SpyAbsorber(PostCombatAbsorber):
            def run(self, grab_state_fn, is_active_fn, **kwargs):
                return next(outcomes, AbsorbOutcome.NOT_FOUND)

        cfg = RotationConfig(
            out_of_combat_grace_s=0.4,
            post_combat_absorb=PostCombatAbsorbConfig(enabled=True),
            farming=FarmingConfig(mode=FarmMode.RESPAWN_IN_PLACE),
        )
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            absorber=_SpyAbsorber(self.actions, config=cfg.post_combat_absorb),
            on_echo_absorbed=lambda n: callback_counts.append(n),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        idle_st = _mk_state(has_target=False, has_enemy_hp=False)

        # 第 1 场战斗脱战 -> 吸收成功 (+1)
        fsm.step(_mk_state())
        self.clock.sleep(0.5)
        fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(fsm.absorbed_echo_count, 1)

        # 模拟 F8 暂停 / 切窗触发 fsm.reset()：声骸计数不得被清零
        fsm.reset()
        self.assertEqual(fsm.absorbed_echo_count, 1)

        # 第 2 场战斗脱战 -> 未发现声骸 (不加计数)
        fsm.step(_mk_state())
        self.clock.sleep(0.5)
        fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(fsm.absorbed_echo_count, 1)

        # 第 3 场战斗脱战 -> 再次吸收成功 (+1 -> 2)
        fsm.step(_mk_state())
        self.clock.sleep(0.5)
        fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(fsm.absorbed_echo_count, 2)
        self.assertEqual(callback_counts, [1, 2])

    def test_misclick_recovery_does_not_false_count_echo_when_unconfirmed(self) -> None:
        absorber = PostCombatAbsorber(
            actions=self.actions,
            config=PostCombatAbsorbConfig(
                drop_wait_min_s=0.05,
                drop_wait_max_s=0.05,
                f_tap_count=2,
                misclick_esc_after_s=0.3,
            ),
            rng=random.Random(51),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        # 场景 A：按 F 后队伍 HUD 消失超时（按 Esc 1.5 s 仍未恢复 in_team）-> 严禁返回 ABSORBED
        outcome_timeout = absorber.run(
            grab_state_fn=lambda: _mk_state(in_team=False, has_target=False, has_enemy_hp=False),
            is_active_fn=lambda: True,
            initial_state=_mk_state(
                in_team=True, has_target=False, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True
            ),
        )
        self.assertEqual(outcome_timeout, AbsorbOutcome.NOT_FOUND)

        # 场景 B：按 F 后误触界面，按 Esc 恢复队伍 HUD 但“吸收”提示仍在 -> 返回 NOT_FOUND（不虚增计数）
        calls_b = {"n": 0}

        def _grab_still_present():
            calls_b["n"] += 1
            if calls_b["n"] <= 8:
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=False)
            return _mk_state(
                in_team=True,
                has_target=False,
                has_enemy_hp=False,
                has_pickup_f=True,
                has_absorb_prompt=True,
            )

        outcome_still = absorber.run(
            grab_state_fn=_grab_still_present,
            is_active_fn=lambda: True,
            initial_state=_mk_state(
                in_team=True, has_target=False, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True
            ),
        )
        self.assertEqual(outcome_still, AbsorbOutcome.NOT_FOUND)

        # 场景 C：连按完所有 F 后“吸收”提示始终未消失 -> 返回 NOT_FOUND
        outcome_stuck = absorber.run(
            grab_state_fn=lambda: _mk_state(
                in_team=True,
                has_target=False,
                has_enemy_hp=False,
                has_pickup_f=True,
                has_absorb_prompt=True,
            ),
            is_active_fn=lambda: True,
            initial_state=_mk_state(
                in_team=True, has_target=False, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True
            ),
        )
        self.assertEqual(outcome_stuck, AbsorbOutcome.NOT_FOUND)

    def test_restart_mode_post_absorb_ignores_target_only_false_combat_and_skips_repeat_spiral(self) -> None:
        # 复现日志故障：吸收完成 + 重开首次失败进入冷却 -> 冷却期出现无血条 tgt=True 金光假阳性
        # 期望：不被误拉进战斗放技能，冷却到期直接重开，绝不重复计数或再次蚊香式搜索
        restart_outcomes = iter([RestartOutcome.DIALOG_NOT_FOUND, RestartOutcome.REENTERED_COMBAT])
        restart_calls = {"count": 0}
        absorb_calls = {"count": 0}

        class _SpyAbsorber(PostCombatAbsorber):
            def run(self, grab_state_fn, is_active_fn, **kwargs):
                absorb_calls["count"] += 1
                return AbsorbOutcome.ABSORBED

        class _SpyRestarter(StageRestarter):
            def run(self, grab_state_fn, is_active_fn):
                restart_calls["count"] += 1
                return next(restart_outcomes, RestartOutcome.REENTERED_COMBAT)

        cfg = RotationConfig(
            post_combat_absorb=PostCombatAbsorbConfig(enabled=True, enable_search_walk=True),
            farming=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE,
                fast_out_of_combat_s=1.2,
                retry_cooldown_s=3.0,
            ),
        )
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            absorber=_SpyAbsorber(self.actions, config=cfg.post_combat_absorb),
            restarter=_SpyRestarter(self.actions, config=cfg.farming),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        # 战斗中见到“吸收”提示 -> 吸收完成 (+1) -> 重开首次失败进入 3.0 s 冷却
        fsm.step(_mk_state())
        d_first = fsm.step(
            _mk_state(has_target=True, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True),
            grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(d_first.action, "STAGE_RESTART")
        self.assertEqual(d_first.detail, "dialog_not_found")
        self.assertEqual(fsm.absorbed_echo_count, 1)
        self.assertEqual(absorb_calls["count"], 1)
        self.assertEqual(restart_calls["count"], 1)

        # 重开冷却期内连续多帧出现吸收金光假阳性 (has_target=True, has_enemy_hp=False)
        for _ in range(5):
            self.clock.sleep(0.4)
            d_glow = fsm.step(
                _mk_state(has_target=True, has_enemy_hp=False, e_ready=True),
                grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
            )
            self.assertEqual(d_glow.phase, FsmPhase.IDLE)
            self.assertEqual(d_glow.action, "WAIT_RESTART_COOLDOWN")

        # 冷却结束后即使仍有无血条假阳性，也直接重试重开，绝不进假战斗或再绕蚊香
        self.clock.sleep(1.2)
        d_retry = fsm.step(
            _mk_state(has_target=True, has_enemy_hp=False),
            grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(d_retry.action, "STAGE_RESTART_COMBAT")
        self.assertEqual(restart_calls["count"], 2)
        self.assertEqual(absorb_calls["count"], 1)
        self.assertEqual(fsm.absorbed_echo_count, 1)

    def test_idle_target_only_debounce_and_no_repeat_spiral_without_enemy_hp(self) -> None:
        absorb_calls = {"count": 0}

        class _SpyAbsorber(PostCombatAbsorber):
            def run(self, grab_state_fn, is_active_fn, **kwargs):
                absorb_calls["count"] += 1
                return AbsorbOutcome.ABSORBED

        cfg = RotationConfig(
            out_of_combat_grace_s=0.5,
            post_combat_absorb=PostCombatAbsorbConfig(enabled=True, enable_search_walk=True),
            farming=FarmingConfig(mode=FarmMode.RESPAWN_IN_PLACE),
        )
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            absorber=_SpyAbsorber(self.actions, config=cfg.post_combat_absorb),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        idle_st = _mk_state(has_target=False, has_enemy_hp=False)

        # 常规 IDLE 态：单帧/双帧无血条 has_target=True 不应立刻进战
        d1 = fsm.step(_mk_state(has_target=True, has_enemy_hp=False))
        d2 = fsm.step(_mk_state(has_target=True, has_enemy_hp=False))
        self.assertEqual(d1.phase, FsmPhase.IDLE)
        self.assertEqual(d2.phase, FsmPhase.IDLE)

        # 真实敌人血条 (has_enemy_hp=True) 0 延迟立即进战 -> 脱战吸收声骸 (+1)
        d_real = fsm.step(_mk_state(has_target=False, has_enemy_hp=True))
        self.assertEqual(d_real.action, "ENTER_COMBAT")
        self.clock.sleep(0.6)
        fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(absorb_calls["count"], 1)
        self.assertEqual(fsm.absorbed_echo_count, 1)

        # 刚吸收完的 2.5 s 冷却期内，连续 5 帧无血条 has_target=True 均屏蔽不进战
        for _ in range(5):
            self.clock.sleep(0.2)
            d_sup = fsm.step(_mk_state(has_target=True, has_enemy_hp=False))
            self.assertEqual(d_sup.phase, FsmPhase.IDLE)

        # 冷却结束后连续 3 帧无血条 has_target=True 进战，但整场从未出现真实血条 -> 脱战不重复蚊香搜索
        self.clock.sleep(2.0)
        self.assertEqual(fsm.step(_mk_state(has_target=True, has_enemy_hp=False)).phase, FsmPhase.IDLE)
        self.assertEqual(fsm.step(_mk_state(has_target=True, has_enemy_hp=False)).phase, FsmPhase.IDLE)
        d_enter = fsm.step(_mk_state(has_target=True, has_enemy_hp=False))
        self.assertEqual(d_enter.action, "ENTER_COMBAT")
        self.clock.sleep(0.6)
        d_out = fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(d_out.action, "OUT_OF_COMBAT")
        self.assertEqual(absorb_calls["count"], 1)

    def test_liberation_wait_flicker_and_wait_hud_do_not_trigger_premature_out_of_combat(self) -> None:
        # 复现 07:54:30~07:54:32 故障：
        # 1) 大招动画早期单/双帧误闪 in_team=True 不应提前退出 LIBERATION_WAIT；
        # 2) COMBAT 态下 WAIT_HUD 隐藏 1.7 s (> fast_out_of_combat_s=1.2 s) 后刚恢复 HUD 的第 1 帧不应秒脱战。
        absorb_calls = {"count": 0}

        class _SpyAbsorber(PostCombatAbsorber):
            def run(self, grab_state_fn, is_active_fn, **kwargs):
                absorb_calls["count"] += 1
                return AbsorbOutcome.NOT_FOUND

        cfg = RotationConfig(
            out_of_combat_grace_s=3.0,
            combat_silence_after_s=0.35,
            post_combat_absorb=PostCombatAbsorbConfig(enabled=True),
            farming=FarmingConfig(mode=FarmMode.RESTART_CHALLENGE, fast_out_of_combat_s=1.2),
        )
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            absorber=_SpyAbsorber(self.actions, config=cfg.post_combat_absorb),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        idle_st = _mk_state(has_target=False, has_enemy_hp=False)

        # 场景 A：释放大招 R -> 0.1 s HUD 隐藏 -> 0.2 s 特效误闪 1 帧 in_team=True -> 继续隐藏至 1.9 s -> 真正恢复
        fsm.step(_mk_state())
        self.assertEqual(fsm.step(_mk_state(r_ready=True)).action, "CAST_R")
        self.clock.sleep(0.1)
        d_hide = fsm.step(_mk_state(in_team=False, has_target=True, has_enemy_hp=False))
        self.assertEqual(d_hide.phase, FsmPhase.LIBERATION_WAIT)

        # 早期单帧闪白误判 in_team=True：应停留在 LIBERATION_WAIT，不得提前退回 COMBAT
        self.clock.sleep(0.1)
        d_flicker = fsm.step(_mk_state(in_team=True, has_target=False, has_enemy_hp=False))
        self.assertEqual(d_flicker.phase, FsmPhase.LIBERATION_WAIT)
        self.assertEqual(d_flicker.action, "WAIT_ULT_RECOVER")

        # 紧接着恢复大招隐藏画面并持续 1.7 s
        self.clock.sleep(1.7)
        d_anim2 = fsm.step(_mk_state(in_team=False, has_target=False, has_enemy_hp=False))
        self.assertEqual(d_anim2.phase, FsmPhase.LIBERATION_WAIT)

        # 大招结束连续 2 帧恢复 in_team=True（即使首帧尚未刷出血条）-> 正常回到 COMBAT 且不脱战
        self.clock.sleep(0.05)
        self.assertEqual(fsm.step(idle_st, grab_state_fn=lambda: idle_st).action, "WAIT_ULT_RECOVER")
        self.clock.sleep(0.05)
        d_done = fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(d_done.action, "LIBERATION_DONE")
        self.assertEqual(fsm.phase, FsmPhase.COMBAT)
        self.assertEqual(absorb_calls["count"], 0)

        # 场景 B：COMBAT 态因变奏/过场演出进入 WAIT_HUD 持续 1.7 s（> 1.2 s）
        self.clock.sleep(0.1)
        d_wh1 = fsm.step(_mk_state(in_team=False, has_target=False, has_enemy_hp=False))
        self.assertEqual(d_wh1.action, "WAIT_HUD")
        self.clock.sleep(1.7)
        d_wh2 = fsm.step(_mk_state(in_team=False, has_target=False, has_enemy_hp=False))
        self.assertEqual(d_wh2.action, "WAIT_HUD")

        # HUD 刚恢复的第 1 帧即使 tgt=False, hp=False，也绝不能瞬间误判战斗结束
        self.clock.sleep(0.05)
        d_rec = fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(d_rec.phase, FsmPhase.COMBAT)
        self.assertEqual(absorb_calls["count"], 0)

        # 只有 HUD 恢复后再真正持续无战斗信号满 1.2 s 才进入战后流程
        self.clock.sleep(1.25)
        fsm.step(idle_st, grab_state_fn=lambda: idle_st)
        self.assertEqual(absorb_calls["count"], 1)

    def test_absorb_prompt_brief_flicker_retries_and_counts_once(self) -> None:
        # 复现 08:11:25 场景：第 1 次按 F 后因技能后摇吞键/瞬时遮挡，提示仅消失 1 帧后复现
        # 期望：不提前误报 ABSORBED，自动继续按第 2 次 F，稳定消失后才返回 1 次 ABSORBED
        absorber = PostCombatAbsorber(
            actions=self.actions,
            config=PostCombatAbsorbConfig(
                drop_wait_min_s=0.05,
                drop_wait_max_s=0.05,
                f_tap_count=3,
            ),
            rng=random.Random(61),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        tap_count = {"n": 0}
        orig_tap = self.transport.key_tap

        def _sim_tap(key, hold_ms):
            ok = orig_tap(key, hold_ms)
            if ok and key == "f":
                tap_count["n"] += 1
            return ok

        self.transport.key_tap = _sim_tap  # type: ignore[method-assign]
        after_first_f_polls = {"n": 0}

        def _grab():
            if tap_count["n"] <= 1:
                after_first_f_polls["n"] += 1
                # 第 1 次按 F 后第 1 帧瞬时消失，第 2 帧“吸收”提示复现（模拟后摇吞键）
                if after_first_f_polls["n"] == 1:
                    return _mk_state(has_target=False, has_enemy_hp=False, has_pickup_f=False, has_absorb_prompt=False)
                return _mk_state(has_target=False, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True)
            # 第 2 次按 F 后真正稳定消失
            return _mk_state(has_target=False, has_enemy_hp=False, has_pickup_f=False, has_absorb_prompt=False)

        outcome = absorber.run(
            grab_state_fn=_grab,
            is_active_fn=lambda: True,
            initial_state=_mk_state(
                has_target=False, has_enemy_hp=False, has_pickup_f=True, has_absorb_prompt=True
            ),
        )
        self.assertEqual(outcome, AbsorbOutcome.ABSORBED)
        self.assertEqual(tap_count["n"], 2)

    def test_stage_restarter_rejects_short_popup_fade_and_combat_single_frame_retry_dialog(self) -> None:
        # 复现 08:11:27 故障：点击“重新挑战”后弹窗淡出仅 0.4 s 即回到队伍 HUD 且带无血条 tgt=True
        # 期望：判定未真正进入黑屏加载 -> 返回 CLICK_FAILED，绝不误报 REENTERED_COMBAT
        cursor = [960.0, 540.0]
        orig_move = self.transport.mouse_move
        orig_click = self.transport.mouse_click

        def _sim_move(dx: int, dy: int) -> bool:
            ok = orig_move(dx, dy)
            if ok:
                cursor[0] += dx
                cursor[1] += dy
            return ok

        stage = {"name": "dialog"}
        fade_polls = {"n": 0}

        def _sim_click(btn, hold_ms):
            ok = orig_click(btn, hold_ms)
            if ok and stage["name"] == "dialog":
                stage["name"] = "fade"
            return ok

        self.transport.mouse_move = _sim_move  # type: ignore[method-assign]
        self.transport.mouse_click = _sim_click  # type: ignore[method-assign]
        actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
            get_cursor_pos_fn=lambda: (int(round(cursor[0])), int(round(cursor[1]))),
            get_client_rect_fn=lambda: ClientRect(0, 0, 1920, 1080),
            rng=random.Random(62),
        )
        restarter = StageRestarter(
            actions=actions,
            config=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE,
                restart_delay_s=0.0,
                reload_start_timeout_s=1.2,
                min_loading_s=1.0,
                reload_timeout_s=10.0,
                walk_forward_after_reload=False,
            ),
            rng=random.Random(62),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        def _grab_fade():
            if stage["name"] == "dialog":
                return _mk_state(
                    in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=True
                )
            if stage["name"] == "fade":
                fade_polls["n"] += 1
                # 弹窗关闭淡出仅 0.4 s（8 帧 * 0.05 s），随后回到原地且带无血条 tgt=True 假阳性
                if fade_polls["n"] >= 8:
                    stage["name"] = "back_to_hud"
                return _mk_state(
                    in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=False
                )
            return _mk_state(
                in_team=True, has_target=True, has_enemy_hp=False, has_retry_dialog=False
            )

        outcome = restarter.run(grab_state_fn=_grab_fade, is_active_fn=lambda: True)
        self.assertEqual(outcome, RestartOutcome.CLICK_FAILED)

        # 同时验证：战斗态单帧闪白误判 has_retry_dialog=True 不会直接打断正在打的副本
        restart_calls = {"count": 0}

        class _SpyRestarter(StageRestarter):
            def run(self, grab_state_fn, is_active_fn):
                restart_calls["count"] += 1
                return RestartOutcome.RESTARTED

        cfg = RotationConfig(farming=FarmingConfig(mode=FarmMode.RESTART_CHALLENGE))
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            restarter=_SpyRestarter(self.actions, config=cfg.farming),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        fsm.step(_mk_state())
        d_single = fsm.step(
            _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=True),
            grab_state_fn=lambda: _mk_state(),
        )
        self.assertEqual(d_single.phase, FsmPhase.COMBAT)
        self.assertEqual(restart_calls["count"], 0)

    def test_second_row_absorb_scroll_retry_and_abort_when_still_misaligned(self) -> None:
        # 1. 第二行滚轮第 1 次未切中、第 2 次滚轮切中“吸收”后再按 F -> 成功吸收且滚轮先于 F
        absorber = PostCombatAbsorber(
            actions=self.actions,
            config=PostCombatAbsorbConfig(
                drop_wait_min_s=0.05,
                drop_wait_max_s=0.05,
                enable_search_walk=False,
            ),
            rng=random.Random(63),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )
        seq = iter([
            # 第 1 次下滚后仍偏位
            _mk_state(
                has_target=False,
                has_enemy_hp=False,
                has_pickup_f=True,
                has_absorb_prompt=True,
                absorb_need_scroll=True,
            ),
            # 第 2 次下滚后切中“吸收”
            _mk_state(
                has_target=False,
                has_enemy_hp=False,
                has_pickup_f=True,
                has_absorb_prompt=True,
                absorb_need_scroll=False,
            ),
            # 按 F 后“吸收”消失（仅剩首行领奖 F）
            _mk_state(
                has_target=False,
                has_enemy_hp=False,
                has_pickup_f=True,
                has_absorb_prompt=False,
                absorb_need_scroll=False,
            ),
        ])
        initial = _mk_state(
            has_target=False,
            has_enemy_hp=False,
            has_pickup_f=True,
            has_absorb_prompt=True,
            absorb_need_scroll=True,
        )
        outcome = absorber.run(
            grab_state_fn=lambda: next(
                seq,
                _mk_state(
                    has_target=False,
                    has_enemy_hp=False,
                    has_pickup_f=True,
                    has_absorb_prompt=False,
                ),
            ),
            is_active_fn=lambda: True,
            initial_state=initial,
        )
        self.assertEqual(outcome, AbsorbOutcome.ABSORBED)
        frames = self._sent_frames()
        wheel_indices = [i for i, f in enumerate(frames) if f.cmd == CmdCode.MOUSE_WHEEL]
        f_indices = [
            i for i, f in enumerate(frames) if f.cmd == CmdCode.KEY_TAP and f.payload[0] == ord("f")
        ]
        self.assertEqual(len(wheel_indices), 2)
        self.assertEqual(len(f_indices), 1)
        self.assertLess(max(wheel_indices), f_indices[0])

        # 2. 连续 2 次滚轮后“吸收”仍在第二行偏位 -> 严禁盲按 F（避免误触首行“领取奖励”）
        self.fake_ser.written.clear()
        outcome_abort = absorber.run(
            grab_state_fn=lambda: _mk_state(
                has_target=False,
                has_enemy_hp=False,
                has_pickup_f=True,
                has_absorb_prompt=True,
                absorb_need_scroll=True,
            ),
            is_active_fn=lambda: True,
            initial_state=initial,
        )
        self.assertEqual(outcome_abort, AbsorbOutcome.NOT_FOUND)
        abort_frames = self._sent_frames()
        self.assertEqual(sum(1 for f in abort_frames if f.cmd == CmdCode.MOUSE_WHEEL), 2)
        self.assertEqual(
            sum(1 for f in abort_frames if f.cmd == CmdCode.KEY_TAP and f.payload[0] == ord("f")),
            0,
        )

    def test_restart_intro_wait_mode_waits_10s_then_engages_immediately_on_hp(self) -> None:
        restart_calls = {"n": 0}
        absorb_calls = {"n": 0}

        class _StubAbsorber:
            def run(self, **_kwargs):
                absorb_calls["n"] += 1
                return AbsorbOutcome.NOT_FOUND

        class _StubRestarter:
            def run(self, **_kwargs):
                restart_calls["n"] += 1
                return RestartOutcome.RESTARTED

        cfg = RotationConfig(
            out_of_combat_grace_s=3.0,
            not_in_team_timeout_s=7.0,
            farming=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE_INTRO_WAIT,
                fast_out_of_combat_s=1.0,
                idle_search_after_s=1.5,
                boss_intro_wait_s=13.0,
            ),
        )
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            absorber=_StubAbsorber(),  # type: ignore[arg-type]
            restarter=_StubRestarter(),  # type: ignore[arg-type]
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        # 1. 正常进战 -> 脱战 -> 完成声骸检测并按下“重新挑战”重进关卡
        self.assertEqual(fsm.step(_mk_state(has_enemy_hp=True)).action, "ENTER_COMBAT")
        self.clock.sleep(1.1)
        d_restart = fsm.step(
            _mk_state(has_target=False, has_enemy_hp=False),
            grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(d_restart.action, "STAGE_RESTART")
        self.assertIn("wait_boss_hp_13s", d_restart.detail)
        self.assertEqual(restart_calls["n"], 1)
        self.assertEqual(absorb_calls["n"], 1)

        # 2. 前摇期间前 2.5 s 无血条但偶发锁敌图标金光假阳性 -> 保持 WAIT_BOSS_HP，不提前开打也不触发蚊香/重开
        self.clock.sleep(2.5)
        for _ in range(4):
            d_wait = fsm.step(
                _mk_state(has_target=True, has_enemy_hp=False),
                grab_state_fn=lambda: _mk_state(has_target=True, has_enemy_hp=False),
            )
            self.assertEqual(d_wait.action, "WAIT_BOSS_HP")
            self.assertEqual(fsm.phase, FsmPhase.IDLE)
            self.clock.sleep(0.1)

        # 3. 前摇期间若出现过场演出导致 in_team=False 超过 7.0 s -> 不触发 SAFETY_STOP
        self.clock.sleep(7.2)
        d_hud = fsm.step(
            _mk_state(in_team=False, has_target=False, has_enemy_hp=False),
            grab_state_fn=lambda: _mk_state(in_team=False, has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(d_hud.action, "WAIT_BOSS_HP")
        self.assertIn("hud_hidden", d_hud.detail)
        self.assertEqual(restart_calls["n"], 1)
        self.assertEqual(absorb_calls["n"], 1)

        # 4. 第 10.5 s 检测到敌人血条 -> 立刻开打！
        self.clock.sleep(0.4)
        d_fight = fsm.step(
            _mk_state(in_team=True, has_target=False, has_enemy_hp=True),
            grab_state_fn=lambda: _mk_state(in_team=True, has_target=False, has_enemy_hp=True),
        )
        self.assertEqual(d_fight.action, "ENTER_COMBAT")
        self.assertEqual(fsm.phase, FsmPhase.COMBAT)
        self.assertEqual(restart_calls["n"], 1)
        self.assertEqual(absorb_calls["n"], 1)

        # 下一帧立即进入战斗输出
        d_act = fsm.step(_mk_state(in_team=True, has_target=True, has_enemy_hp=True, e_ready=True))
        self.assertEqual(d_act.action, "CAST_E")

    def test_restart_intro_wait_mode_timeout_restarts_without_spiral_search(self) -> None:
        restart_calls = {"n": 0}
        absorb_calls = {"n": 0}

        class _StubAbsorber:
            def run(self, **_kwargs):
                absorb_calls["n"] += 1
                return AbsorbOutcome.NOT_FOUND

        class _StubRestarter:
            def run(self, **_kwargs):
                restart_calls["n"] += 1
                return RestartOutcome.RESTARTED

        cfg = RotationConfig(
            farming=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE_INTRO_WAIT,
                idle_search_after_s=1.5,
                boss_intro_wait_s=13.0,
            ),
        )
        fsm = CombatFSM(
            self.actions,
            config=cfg,
            absorber=_StubAbsorber(),  # type: ignore[arg-type]
            restarter=_StubRestarter(),  # type: ignore[arg-type]
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        # 入口弹窗直接触发第一次重新挑战 -> 进入 13 s 血条等待
        d0 = fsm.step(
            _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=True),
            grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(d0.action, "STAGE_RESTART")
        self.assertEqual(restart_calls["n"], 1)
        self.assertEqual(absorb_calls["n"], 0)

        # 第 12.0 s 仍保持等待，不重开也不绕蚊香
        self.clock.sleep(12.0)
        d_wait = fsm.step(
            _mk_state(has_target=False, has_enemy_hp=False),
            grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(d_wait.action, "WAIT_BOSS_HP")
        self.assertEqual(restart_calls["n"], 1)

        # 超过 13.0 s 仍未检测到血条 -> 直接重新触发挑战（不浪费时间绕蚊香搜声骸）
        self.clock.sleep(1.5)
        d_timeout = fsm.step(
            _mk_state(has_target=False, has_enemy_hp=False),
            grab_state_fn=lambda: _mk_state(has_target=False, has_enemy_hp=False),
        )
        self.assertEqual(d_timeout.action, "STAGE_RESTART")
        self.assertEqual(restart_calls["n"], 2)
        self.assertEqual(absorb_calls["n"], 0)

    def test_stage_restarter_intro_wait_walk_ignores_target_only_and_skips_lock(self) -> None:
        cursor = [960.0, 540.0]
        orig_move = self.transport.mouse_move

        def _sim_move(dx: int, dy: int) -> bool:
            ok = orig_move(dx, dy)
            if ok:
                cursor[0] += dx
                cursor[1] += dy
            return ok

        self.transport.mouse_move = _sim_move  # type: ignore[method-assign]
        actions = CombatActions(
            controller=self.ctrl,
            keymap=KeymapConfig.from_yaml(DEFAULT_KEYMAP_YAML),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
            get_cursor_pos_fn=lambda: (int(round(cursor[0])), int(round(cursor[1]))),
            get_client_rect_fn=lambda: ClientRect(0, 0, 1920, 1080),
            rng=random.Random(77),
        )
        restarter = StageRestarter(
            actions=actions,
            config=FarmingConfig(
                mode=FarmMode.RESTART_CHALLENGE_INTRO_WAIT,
                restart_delay_s=0.05,
                min_loading_s=0.5,
                walk_forward_after_reload=True,
                walk_forward_s=0.5,
                boss_intro_wait_s=13.0,
            ),
            rng=random.Random(77),
            clock_fn=self.clock,
            sleep_fn=self.clock.sleep,
        )

        stage = {"name": "dialog", "loading_start": 0.0}
        orig_click = self.transport.mouse_click

        def _sim_click(btn_mask: int, hold_ms: int) -> bool:
            ok = orig_click(btn_mask, hold_ms)
            if ok and stage["name"] == "dialog":
                stage["name"] = "loading"
                stage["loading_start"] = self.clock()
            return ok

        self.transport.mouse_click = _sim_click  # type: ignore[method-assign]

        def _grab():
            if stage["name"] == "dialog":
                return _mk_state(in_team=False, has_target=False, has_enemy_hp=False, has_retry_dialog=True)
            if stage["name"] == "loading":
                if (self.clock() - stage["loading_start"]) < 0.7:
                    return _mk_state(in_team=False, has_target=False, has_enemy_hp=False)
                stage["name"] = "reloaded"
            # 重进后无血条但有锁敌图标金光假阳性 -> 不应提前判进战，也不应发中键锁敌
            return _mk_state(in_team=True, has_target=True, has_enemy_hp=False)

        outcome = restarter.run(
            grab_state_fn=_grab,
            is_active_fn=lambda: True,
            dialog_already_open=True,
        )
        self.assertEqual(outcome, RestartOutcome.RESTARTED)
        # 确认没有发出中键锁敌（btn_mask=0x04）
        mid_clicks = [
            f for f in self._sent_frames() if f.cmd == CmdCode.MOUSE_CLICK and f.payload[0] == 0x04
        ]
        self.assertEqual(len(mid_clicks), 0)


if __name__ == "__main__":
    unittest.main()
