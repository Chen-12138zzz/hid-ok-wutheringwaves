"""战斗键位映射、轮切策略与战后声骸吸收配置解析。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, Tuple, Union

import yaml

DEFAULT_KEYMAP_YAML = Path(__file__).resolve().parents[1] / "config" / "keymap.yaml"
DEFAULT_ROTATION_YAML = Path(__file__).resolve().parents[1] / "config" / "team_rotation.yaml"


class FarmMode(str, Enum):
    """自动刷怪循环模式。"""

    RESPAWN_IN_PLACE = "respawn_in_place"      # 原地刷新模式（大世界强敌 / 原地等待下一次进战）
    RESTART_CHALLENGE = "restart_challenge"    # 重新挑战模式（副本 / 讨伐强敌直进 / 战歌重奏：Esc -> 重新挑战）
    RESTART_CHALLENGE_INTRO_WAIT = "restart_challenge_intro_wait"  # 重新挑战（含登场前摇等待）：重进后检测约 13 s 血条，检测到直接开打

    @property
    def is_restart_mode(self) -> bool:
        """是否属于“Esc -> 重新挑战”类副本循环模式。"""
        return self in (
            FarmMode.RESTART_CHALLENGE,
            FarmMode.RESTART_CHALLENGE_INTRO_WAIT,
        )

    @property
    def wait_boss_intro(self) -> bool:
        """是否在按下重新挑战并重进后等待 Boss 登场血条。"""
        return self == FarmMode.RESTART_CHALLENGE_INTRO_WAIT

    @classmethod
    def parse(cls, value: Union[str, "FarmMode"]) -> "FarmMode":
        if isinstance(value, cls):
            return value
        normalized = str(value or "").strip().lower()
        for member in cls:
            if member.value == normalized:
                return member
        raise ValueError(
            f"不支持的刷怪模式: {value!r}（可选: respawn_in_place / restart_challenge / restart_challenge_intro_wait）"
        )


@dataclass(frozen=True)
class KeymapConfig:
    """游戏默认键位配置。"""

    resonance: str = "e"
    liberation: str = "r"
    echo: str = "q"
    dodge: str = "shift"
    team_slots: Tuple[str, str, str] = ("1", "2", "3")
    interact: str = "f"
    cancel: str = "esc"
    move_forward: str = "w"
    move_left: str = "a"
    move_back: str = "s"
    move_right: str = "d"

    @classmethod
    def from_yaml(cls, path: Union[str, Path] = DEFAULT_KEYMAP_YAML) -> "KeymapConfig":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        skills = raw.get("skills", {}) or {}
        slots = raw.get("team_slots", ["1", "2", "3"]) or ["1", "2", "3"]
        inter = raw.get("interaction", {}) or {}
        move = raw.get("movement", {}) or {}

        slot_tuple = (
            str(slots[0]) if len(slots) > 0 else "1",
            str(slots[1]) if len(slots) > 1 else "2",
            str(slots[2]) if len(slots) > 2 else "3",
        )
        return cls(
            resonance=str(skills.get("resonance", "e")),
            liberation=str(skills.get("liberation", "r")),
            echo=str(skills.get("echo", "q")),
            dodge=str(skills.get("dodge", "shift")),
            team_slots=slot_tuple,
            interact=str(inter.get("interact", "f")),
            cancel=str(inter.get("cancel", "esc")),
            move_forward=str(move.get("forward", "w")),
            move_left=str(move.get("left", "a")),
            move_back=str(move.get("back", "s")),
            move_right=str(move.get("right", "d")),
        )


@dataclass(frozen=True)
class SlotPreference:
    """单个角色槽位的重击偏好参数。"""

    prefer_heavy: bool = False
    heavy_every_n_normals: int = 4
    heavy_hold_ms: float = 580.0


@dataclass(frozen=True)
class CameraAssistConfig:
    """镜头缩放与视角微调辅助配置。"""

    zoom_out_on_combat_start: bool = False
    zoom_out_steps: int = -4
    search_pan_on_target_lost: bool = False
    search_pan_dx: int = 180


@dataclass(frozen=True)
class PostCombatAbsorbConfig:
    """战后声骸自动吸收参数。"""

    enabled: bool = True
    drop_wait_min_s: float = 0.6
    drop_wait_max_s: float = 1.0
    f_tap_count: int = 3
    f_tap_interval_min_ms: float = 180.0
    f_tap_interval_max_ms: float = 260.0
    enable_search_walk: bool = True
    search_pattern: str = "spiral"  # "spiral"（纯蚊香式方形螺旋）或 "probe_then_spiral"
    recenter_camera_before_walk: bool = True
    back_step_s: float = 0.7
    forward_step_min_s: float = 1.8
    forward_step_max_s: float = 2.2
    spiral_initial_leg_s: float = 0.50
    spiral_leg_increment_s: float = 0.50
    spiral_max_loops: int = 3
    max_search_s: float = 22.0
    settle_before_f_min_ms: float = 80.0
    settle_before_f_max_ms: float = 150.0
    misclick_esc_after_s: float = 0.6
    not_in_team_abort_frames: int = 5


@dataclass(frozen=True)
class FarmingConfig:
    """自动刷怪循环模式与副本重新挑战参数。"""

    mode: FarmMode = FarmMode.RESPAWN_IN_PLACE
    fast_out_of_combat_s: float = 1.2
    idle_search_after_s: float = 1.5
    restart_delay_s: float = 0.25
    dialog_wait_timeout_s: float = 3.5
    max_esc_retries: int = 3
    reload_start_timeout_s: float = 3.5
    min_loading_s: float = 1.0
    reload_timeout_s: float = 25.0
    walk_forward_after_reload: bool = True
    walk_forward_s: float = 2.0
    boss_intro_wait_s: float = 13.0
    retry_cooldown_s: float = 3.0


@dataclass(frozen=True)
class AutoReviveConfig:
    """战斗中角色阵亡“选择复苏物品”弹窗自动复活参数。"""

    enabled: bool = True
    max_click_retries: int = 2
    dismiss_timeout_s: float = 1.2
    recover_hud_timeout_s: float = 1.5
    fail_cooldown_s: float = 5.0


@dataclass(frozen=True)
class RotationConfig:
    """战斗轮切状态机完整配置。"""

    rotation_order: Tuple[int, ...] = (0, 1, 2)
    enable_echo: bool = True
    max_on_field_s: float = 6.5
    switch_cooldown_s: float = 1.1
    intro_buffer_min_s: float = 0.9
    intro_buffer_max_s: float = 1.2
    lock_wait_ms: float = 200.0
    lock_retry_cooldown_ms: float = 450.0
    e_stuck_timeout_s: float = 2.0
    liberation_timeout_s: float = 7.0
    switch_retry_timeout_s: float = 3.0
    out_of_combat_grace_s: float = 3.0
    combat_silence_after_s: float = 0.35
    not_in_team_timeout_s: float = 7.0
    camera: CameraAssistConfig = field(default_factory=CameraAssistConfig)
    slots: Dict[int, SlotPreference] = field(
        default_factory=lambda: {0: SlotPreference(), 1: SlotPreference(), 2: SlotPreference()}
    )
    post_combat_absorb: PostCombatAbsorbConfig = field(default_factory=PostCombatAbsorbConfig)
    farming: FarmingConfig = field(default_factory=FarmingConfig)
    auto_revive: AutoReviveConfig = field(default_factory=AutoReviveConfig)

    def slot_pref(self, slot: int) -> SlotPreference:
        return self.slots.get(slot, SlotPreference())

    @classmethod
    def from_yaml(cls, path: Union[str, Path] = DEFAULT_ROTATION_YAML) -> "RotationConfig":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        d = cls()
        c = raw.get("combat", {}) or {}
        cam_raw = raw.get("camera", {}) or {}
        slots_raw = raw.get("slots", {}) or {}
        abs_raw = raw.get("post_combat_absorb", {}) or {}
        farm_raw = raw.get("farming", {}) or {}
        rev_raw = raw.get("auto_revive", {}) or {}

        order_raw = c.get("rotation_order", list(d.rotation_order)) or [0, 1, 2]
        order = tuple(int(i) for i in order_raw if int(i) in (0, 1, 2)) or (0, 1, 2)

        slots: Dict[int, SlotPreference] = {}
        for idx in (0, 1, 2):
            s_raw = slots_raw.get(idx, slots_raw.get(str(idx), {})) or {}
            slots[idx] = SlotPreference(
                prefer_heavy=bool(s_raw.get("prefer_heavy", False)),
                heavy_every_n_normals=max(1, int(s_raw.get("heavy_every_n_normals", 4))),
                heavy_hold_ms=float(s_raw.get("heavy_hold_ms", 580.0)),
            )

        da = d.post_combat_absorb
        pattern_raw = str(abs_raw.get("search_pattern", da.search_pattern) or da.search_pattern).strip().lower()
        if pattern_raw not in ("spiral", "probe_then_spiral"):
            pattern_raw = da.search_pattern
        absorb_cfg = PostCombatAbsorbConfig(
            enabled=bool(abs_raw.get("enabled", da.enabled)),
            drop_wait_min_s=float(abs_raw.get("drop_wait_min_s", da.drop_wait_min_s)),
            drop_wait_max_s=float(abs_raw.get("drop_wait_max_s", da.drop_wait_max_s)),
            f_tap_count=max(1, int(abs_raw.get("f_tap_count", da.f_tap_count))),
            f_tap_interval_min_ms=float(
                abs_raw.get("f_tap_interval_min_ms", da.f_tap_interval_min_ms)
            ),
            f_tap_interval_max_ms=float(
                abs_raw.get("f_tap_interval_max_ms", da.f_tap_interval_max_ms)
            ),
            enable_search_walk=bool(abs_raw.get("enable_search_walk", da.enable_search_walk)),
            search_pattern=pattern_raw,
            recenter_camera_before_walk=bool(
                abs_raw.get("recenter_camera_before_walk", da.recenter_camera_before_walk)
            ),
            back_step_s=float(abs_raw.get("back_step_s", da.back_step_s)),
            forward_step_min_s=float(abs_raw.get("forward_step_min_s", da.forward_step_min_s)),
            forward_step_max_s=float(abs_raw.get("forward_step_max_s", da.forward_step_max_s)),
            spiral_initial_leg_s=float(
                abs_raw.get("spiral_initial_leg_s", da.spiral_initial_leg_s)
            ),
            spiral_leg_increment_s=float(
                abs_raw.get("spiral_leg_increment_s", da.spiral_leg_increment_s)
            ),
            spiral_max_loops=max(0, int(abs_raw.get("spiral_max_loops", da.spiral_max_loops))),
            max_search_s=float(abs_raw.get("max_search_s", da.max_search_s)),
            settle_before_f_min_ms=float(
                abs_raw.get("settle_before_f_min_ms", da.settle_before_f_min_ms)
            ),
            settle_before_f_max_ms=float(
                abs_raw.get("settle_before_f_max_ms", da.settle_before_f_max_ms)
            ),
            misclick_esc_after_s=float(
                abs_raw.get("misclick_esc_after_s", da.misclick_esc_after_s)
            ),
            not_in_team_abort_frames=max(
                1, int(abs_raw.get("not_in_team_abort_frames", da.not_in_team_abort_frames))
            ),
        )

        dc = d.camera
        cam_cfg = CameraAssistConfig(
            zoom_out_on_combat_start=bool(
                cam_raw.get("zoom_out_on_combat_start", dc.zoom_out_on_combat_start)
            ),
            zoom_out_steps=int(cam_raw.get("zoom_out_steps", dc.zoom_out_steps)),
            search_pan_on_target_lost=bool(
                cam_raw.get("search_pan_on_target_lost", dc.search_pan_on_target_lost)
            ),
            search_pan_dx=int(cam_raw.get("search_pan_dx", dc.search_pan_dx)),
        )

        df = d.farming
        farm_cfg = FarmingConfig(
            mode=FarmMode.parse(farm_raw.get("mode", df.mode.value)),
            fast_out_of_combat_s=max(
                0.3, float(farm_raw.get("fast_out_of_combat_s", df.fast_out_of_combat_s))
            ),
            idle_search_after_s=max(
                0.3, float(farm_raw.get("idle_search_after_s", df.idle_search_after_s))
            ),
            restart_delay_s=max(0.0, float(farm_raw.get("restart_delay_s", df.restart_delay_s))),
            dialog_wait_timeout_s=max(
                0.5, float(farm_raw.get("dialog_wait_timeout_s", df.dialog_wait_timeout_s))
            ),
            max_esc_retries=max(1, int(farm_raw.get("max_esc_retries", df.max_esc_retries))),
            reload_start_timeout_s=max(
                0.8, float(farm_raw.get("reload_start_timeout_s", df.reload_start_timeout_s))
            ),
            min_loading_s=max(
                0.05, float(farm_raw.get("min_loading_s", df.min_loading_s))
            ),
            reload_timeout_s=max(
                2.0, float(farm_raw.get("reload_timeout_s", df.reload_timeout_s))
            ),
            walk_forward_after_reload=bool(
                farm_raw.get("walk_forward_after_reload", df.walk_forward_after_reload)
            ),
            walk_forward_s=max(0.0, float(farm_raw.get("walk_forward_s", df.walk_forward_s))),
            boss_intro_wait_s=max(
                1.0, float(farm_raw.get("boss_intro_wait_s", df.boss_intro_wait_s))
            ),
            retry_cooldown_s=max(
                0.5, float(farm_raw.get("retry_cooldown_s", df.retry_cooldown_s))
            ),
        )

        dr = d.auto_revive
        revive_cfg = AutoReviveConfig(
            enabled=bool(rev_raw.get("enabled", dr.enabled)),
            max_click_retries=max(1, int(rev_raw.get("max_click_retries", dr.max_click_retries))),
            dismiss_timeout_s=max(
                0.3, float(rev_raw.get("dismiss_timeout_s", dr.dismiss_timeout_s))
            ),
            recover_hud_timeout_s=max(
                0.3, float(rev_raw.get("recover_hud_timeout_s", dr.recover_hud_timeout_s))
            ),
            fail_cooldown_s=max(1.0, float(rev_raw.get("fail_cooldown_s", dr.fail_cooldown_s))),
        )

        return cls(
            rotation_order=order,
            enable_echo=bool(c.get("enable_echo", d.enable_echo)),
            max_on_field_s=float(c.get("max_on_field_s", d.max_on_field_s)),
            switch_cooldown_s=float(c.get("switch_cooldown_s", d.switch_cooldown_s)),
            intro_buffer_min_s=float(c.get("intro_buffer_min_s", d.intro_buffer_min_s)),
            intro_buffer_max_s=float(c.get("intro_buffer_max_s", d.intro_buffer_max_s)),
            lock_wait_ms=float(c.get("lock_wait_ms", d.lock_wait_ms)),
            lock_retry_cooldown_ms=float(
                c.get("lock_retry_cooldown_ms", d.lock_retry_cooldown_ms)
            ),
            e_stuck_timeout_s=float(c.get("e_stuck_timeout_s", d.e_stuck_timeout_s)),
            liberation_timeout_s=float(c.get("liberation_timeout_s", d.liberation_timeout_s)),
            switch_retry_timeout_s=float(
                c.get("switch_retry_timeout_s", d.switch_retry_timeout_s)
            ),
            out_of_combat_grace_s=float(c.get("out_of_combat_grace_s", d.out_of_combat_grace_s)),
            combat_silence_after_s=max(
                0.0, float(c.get("combat_silence_after_s", d.combat_silence_after_s))
            ),
            not_in_team_timeout_s=float(c.get("not_in_team_timeout_s", d.not_in_team_timeout_s)),
            camera=cam_cfg,
            slots=slots,
            post_combat_absorb=absorb_cfg,
            farming=farm_cfg,
            auto_revive=revive_cfg,
        )
