"""自然化输入调度层（HumanizedController）：截断正态时序、点击微颤与三阶贝塞尔加减速鼠标轨迹。"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import random
import time
from typing import Any, Callable, List, Optional, Tuple, Union

import yaml

from .protocol import MouseButton
from .transport import HidTransport


@dataclass(frozen=True)
class TruncNormalRange:
    """截断正态分布采样参数（单位：毫秒）。"""

    min_ms: float
    max_ms: float
    mean_ms: float
    std_ms: float

    def sample(self, rng: random.Random) -> float:
        if self.min_ms >= self.max_ms:
            return float(self.min_ms)
        if self.std_ms <= 0:
            return max(self.min_ms, min(self.max_ms, self.mean_ms))
        for _ in range(16):
            val = rng.gauss(self.mean_ms, self.std_ms)
            if self.min_ms <= val <= self.max_ms:
                return val
        return rng.uniform(self.min_ms, self.max_ms)

    @classmethod
    def from_dict(cls, data: dict[str, Any], default: "TruncNormalRange") -> "TruncNormalRange":
        if not data:
            return default
        return cls(
            min_ms=float(data.get("min", default.min_ms)),
            max_ms=float(data.get("max", default.max_ms)),
            mean_ms=float(data.get("mean", default.mean_ms)),
            std_ms=float(data.get("std", default.std_ms)),
        )


@dataclass(frozen=True)
class ClickMicroJitterConfig:
    """点击/重击期间手部微颤配置。"""

    enabled: bool = True
    probability: float = 0.45
    max_offset_px: int = 2
    heavy_drift_min: int = 1
    heavy_drift_max: int = 2


@dataclass(frozen=True)
class MouseMotionConfig:
    """三阶贝塞尔轨迹与 Minimum-Jerk 加减速配置。"""

    bezier_offset_ratio_min: float = 0.05
    bezier_offset_ratio_max: float = 0.18
    bezier_max_offset_px: float = 65.0
    ease_gamma_min: float = 0.88
    ease_gamma_max: float = 1.15
    step_interval_min_ms: float = 6.0
    step_interval_max_ms: float = 14.0
    mid_noise_px: float = 1.0
    overshoot_enabled: bool = True
    overshoot_min_distance_px: float = 120.0
    overshoot_probability: float = 0.35
    overshoot_ratio_min: float = 0.02
    overshoot_ratio_max: float = 0.05
    min_duration_ms: float = 65.0
    max_duration_ms: float = 480.0


@dataclass(frozen=True)
class SerialConfig:
    """串口连接参数。"""

    port: str = "auto"
    baudrate: int = 921600
    heartbeat_interval_ms: int = 150
    ping_timeout_s: float = 0.6


@dataclass(frozen=True)
class HumanizedConfig:
    """自然化调度完整配置。"""

    serial: SerialConfig = field(default_factory=SerialConfig)
    key_tap_ms: TruncNormalRange = field(
        default_factory=lambda: TruncNormalRange(45.0, 90.0, 65.0, 11.0)
    )
    mouse_click_ms: TruncNormalRange = field(
        default_factory=lambda: TruncNormalRange(40.0, 80.0, 58.0, 10.0)
    )
    normal_attack_gap_ms: TruncNormalRange = field(
        default_factory=lambda: TruncNormalRange(85.0, 145.0, 112.0, 14.0)
    )
    heavy_attack_hold_ms: TruncNormalRange = field(
        default_factory=lambda: TruncNormalRange(520.0, 650.0, 580.0, 30.0)
    )
    action_gap_ms: TruncNormalRange = field(
        default_factory=lambda: TruncNormalRange(55.0, 115.0, 82.0, 14.0)
    )
    wheel_step_gap_ms: TruncNormalRange = field(
        default_factory=lambda: TruncNormalRange(40.0, 80.0, 58.0, 10.0)
    )
    click_micro_jitter: ClickMicroJitterConfig = field(default_factory=ClickMicroJitterConfig)
    mouse_motion: MouseMotionConfig = field(default_factory=MouseMotionConfig)

    @classmethod
    def from_yaml(cls, path: Union[str, Path]) -> "HumanizedConfig":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        defaults = cls()

        ser_raw = raw.get("serial", {}) or {}
        serial_cfg = SerialConfig(
            port=str(ser_raw.get("port", defaults.serial.port)),
            baudrate=int(ser_raw.get("baudrate", defaults.serial.baudrate)),
            heartbeat_interval_ms=int(
                ser_raw.get("heartbeat_interval_ms", defaults.serial.heartbeat_interval_ms)
            ),
            ping_timeout_s=float(ser_raw.get("ping_timeout_s", defaults.serial.ping_timeout_s)),
        )

        timing_raw = raw.get("timing", {}) or {}
        jitter_raw = raw.get("click_micro_jitter", {}) or {}
        motion_raw = raw.get("mouse_motion", {}) or {}

        jitter_cfg = ClickMicroJitterConfig(
            enabled=bool(jitter_raw.get("enabled", defaults.click_micro_jitter.enabled)),
            probability=float(
                jitter_raw.get("probability", defaults.click_micro_jitter.probability)
            ),
            max_offset_px=int(
                jitter_raw.get("max_offset_px", defaults.click_micro_jitter.max_offset_px)
            ),
            heavy_drift_min=int(
                jitter_raw.get("heavy_drift_min", defaults.click_micro_jitter.heavy_drift_min)
            ),
            heavy_drift_max=int(
                jitter_raw.get("heavy_drift_max", defaults.click_micro_jitter.heavy_drift_max)
            ),
        )

        dm = defaults.mouse_motion
        motion_cfg = MouseMotionConfig(
            bezier_offset_ratio_min=float(
                motion_raw.get("bezier_offset_ratio_min", dm.bezier_offset_ratio_min)
            ),
            bezier_offset_ratio_max=float(
                motion_raw.get("bezier_offset_ratio_max", dm.bezier_offset_ratio_max)
            ),
            bezier_max_offset_px=float(
                motion_raw.get("bezier_max_offset_px", dm.bezier_max_offset_px)
            ),
            ease_gamma_min=float(motion_raw.get("ease_gamma_min", dm.ease_gamma_min)),
            ease_gamma_max=float(motion_raw.get("ease_gamma_max", dm.ease_gamma_max)),
            step_interval_min_ms=float(
                motion_raw.get("step_interval_min_ms", dm.step_interval_min_ms)
            ),
            step_interval_max_ms=float(
                motion_raw.get("step_interval_max_ms", dm.step_interval_max_ms)
            ),
            mid_noise_px=float(motion_raw.get("mid_noise_px", dm.mid_noise_px)),
            overshoot_enabled=bool(motion_raw.get("overshoot_enabled", dm.overshoot_enabled)),
            overshoot_min_distance_px=float(
                motion_raw.get("overshoot_min_distance_px", dm.overshoot_min_distance_px)
            ),
            overshoot_probability=float(
                motion_raw.get("overshoot_probability", dm.overshoot_probability)
            ),
            overshoot_ratio_min=float(
                motion_raw.get("overshoot_ratio_min", dm.overshoot_ratio_min)
            ),
            overshoot_ratio_max=float(
                motion_raw.get("overshoot_ratio_max", dm.overshoot_ratio_max)
            ),
            min_duration_ms=float(motion_raw.get("min_duration_ms", dm.min_duration_ms)),
            max_duration_ms=float(motion_raw.get("max_duration_ms", dm.max_duration_ms)),
        )

        return cls(
            serial=serial_cfg,
            key_tap_ms=TruncNormalRange.from_dict(
                timing_raw.get("key_tap_ms", {}), defaults.key_tap_ms
            ),
            mouse_click_ms=TruncNormalRange.from_dict(
                timing_raw.get("mouse_click_ms", {}), defaults.mouse_click_ms
            ),
            normal_attack_gap_ms=TruncNormalRange.from_dict(
                timing_raw.get("normal_attack_gap_ms", {}), defaults.normal_attack_gap_ms
            ),
            heavy_attack_hold_ms=TruncNormalRange.from_dict(
                timing_raw.get("heavy_attack_hold_ms", {}), defaults.heavy_attack_hold_ms
            ),
            action_gap_ms=TruncNormalRange.from_dict(
                timing_raw.get("action_gap_ms", {}), defaults.action_gap_ms
            ),
            wheel_step_gap_ms=TruncNormalRange.from_dict(
                timing_raw.get("wheel_step_gap_ms", {}), defaults.wheel_step_gap_ms
            ),
            click_micro_jitter=jitter_cfg,
            mouse_motion=motion_cfg,
        )


@dataclass(frozen=True)
class TrajectoryStep:
    """单步鼠标相对位移与步后等待时间。"""

    dx: int
    dy: int
    delay_s: float


def _minimum_jerk(u: float) -> float:
    """最小急动度 S 型加减速曲线 s(u) = 10u^3 - 15u^4 + 6u^5。"""
    u = max(0.0, min(1.0, u))
    return u * u * u * (10.0 + u * (-15.0 + 6.0 * u))


def _cubic_bezier(
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    p3: Tuple[float, float],
    s: float,
) -> Tuple[float, float]:
    inv = 1.0 - s
    b0 = inv * inv * inv
    b1 = 3.0 * inv * inv * s
    b2 = 3.0 * inv * s * s
    b3 = s * s * s
    x = b0 * p0[0] + b1 * p1[0] + b2 * p2[0] + b3 * p3[0]
    y = b0 * p0[1] + b1 * p1[1] + b2 * p2[1] + b3 * p3[1]
    return x, y


def _sample_bezier_segment(
    start: Tuple[float, float],
    end: Tuple[float, float],
    duration_ms: float,
    cfg: MouseMotionConfig,
    rng: random.Random,
    apply_noise: bool = True,
) -> List[Tuple[float, float, float]]:
    """采样一段三阶贝塞尔 + Minimum-Jerk 连续浮点路径，返回 [(x, y, dt_s), ...]。"""
    seg_dx = end[0] - start[0]
    seg_dy = end[1] - start[1]
    dist = math.hypot(seg_dx, seg_dy)

    avg_step_ms = max(2.0, 0.5 * (cfg.step_interval_min_ms + cfg.step_interval_max_ms))
    num_steps = max(2, int(round(duration_ms / avg_step_ms)))

    # 构造法向随机偏移控制点 P1 / P2
    if dist > 1e-6:
        nx = -seg_dy / dist
        ny = seg_dx / dist
    else:
        nx, ny = 0.0, 0.0

    t1 = rng.uniform(0.20, 0.40)
    t2 = rng.uniform(0.60, 0.80)
    sign1 = rng.choice((-1.0, 1.0))
    # 大多数呈自然弧线（同侧），少数呈轻微 S 弧（异侧）
    sign2 = sign1 if rng.random() < 0.75 else -sign1

    max_off = min(cfg.bezier_max_offset_px, dist * 0.25)
    off1 = min(max_off, dist * rng.uniform(cfg.bezier_offset_ratio_min, cfg.bezier_offset_ratio_max)) * sign1
    off2 = min(max_off, dist * rng.uniform(cfg.bezier_offset_ratio_min, cfg.bezier_offset_ratio_max)) * sign2

    p0 = start
    p1 = (start[0] + seg_dx * t1 + nx * off1, start[1] + seg_dy * t1 + ny * off1)
    p2 = (start[0] + seg_dx * t2 + nx * off2, start[1] + seg_dy * t2 + ny * off2)
    p3 = end

    gamma = rng.uniform(cfg.ease_gamma_min, cfg.ease_gamma_max)

    # 先生成每步随机间隔并归一化到目标时长
    raw_dts = [
        rng.uniform(cfg.step_interval_min_ms, cfg.step_interval_max_ms) for _ in range(num_steps)
    ]
    raw_total = sum(raw_dts)
    scale = duration_ms / raw_total if raw_total > 0 else 1.0
    dts_ms = [dt * scale for dt in raw_dts]

    points: List[Tuple[float, float, float]] = []
    elapsed = 0.0
    for idx, dt_ms in enumerate(dts_ms, start=1):
        elapsed += dt_ms
        t = min(1.0, elapsed / duration_ms) if duration_ms > 0 else 1.0
        s = _minimum_jerk(t ** gamma)
        fx, fy = _cubic_bezier(p0, p1, p2, p3, s)

        # 中段叠加极微幅手部噪点，起止点衰减至 0 保证落点精准
        if apply_noise and cfg.mid_noise_px > 0 and idx < num_steps:
            envelope = math.sin(math.pi * t)
            amp = cfg.mid_noise_px * envelope
            fx += rng.uniform(-amp, amp)
            fy += rng.uniform(-amp, amp)

        points.append((fx, fy, dt_ms / 1000.0))

    return points


def generate_mouse_trajectory(
    total_dx: int,
    total_dy: int,
    cfg: MouseMotionConfig,
    duration_ms: Optional[float] = None,
    rng: Optional[random.Random] = None,
) -> List[TrajectoryStep]:
    """生成带随机弧线偏移、加减速剖面、可选末端过冲与亚像素残差补偿的鼠标轨迹。

    保证所有步进的整型位移总和严格等于 (total_dx, total_dy)，累计误差为 0。
    """
    dx_i = int(total_dx)
    dy_i = int(total_dy)
    if dx_i == 0 and dy_i == 0:
        return []

    rng = rng or random.Random()
    dist = math.hypot(dx_i, dy_i)

    # 极短位移直接 1～2 步输出，避免无意义弧线
    if dist <= 3.0:
        dt_s = rng.uniform(cfg.step_interval_min_ms, cfg.step_interval_max_ms) / 1000.0
        return [TrajectoryStep(dx=dx_i, dy=dy_i, delay_s=dt_s)]

    if duration_ms is None:
        # 基于距离非线性估算自然手速耗时（Fitts 风格平滑增长）
        estimated = 45.0 + 12.5 * math.sqrt(dist) + rng.uniform(-12.0, 18.0)
        duration_ms = max(cfg.min_duration_ms, min(cfg.max_duration_ms, estimated))
    else:
        duration_ms = max(15.0, float(duration_ms))

    use_overshoot = (
        cfg.overshoot_enabled
        and dist >= cfg.overshoot_min_distance_px
        and rng.random() < cfg.overshoot_probability
    )

    if use_overshoot:
        ratio = rng.uniform(cfg.overshoot_ratio_min, cfg.overshoot_ratio_max)
        ux = dx_i / dist
        uy = dy_i / dist
        nx = -uy
        ny = ux
        perp_jitter = dist * ratio * rng.uniform(-0.35, 0.35)
        over_x = dx_i + ux * (dist * ratio) + nx * perp_jitter
        over_y = dy_i + uy * (dist * ratio) + ny * perp_jitter

        main_dur = duration_ms * rng.uniform(0.78, 0.85)
        settle_dur = max(20.0, duration_ms - main_dur)

        float_points = _sample_bezier_segment(
            (0.0, 0.0), (over_x, over_y), main_dur, cfg, rng, apply_noise=True
        )
        settle_points = _sample_bezier_segment(
            (over_x, over_y), (float(dx_i), float(dy_i)), settle_dur, cfg, rng, apply_noise=False
        )
        float_points.extend(settle_points)
    else:
        float_points = _sample_bezier_segment(
            (0.0, 0.0), (float(dx_i), float(dy_i)), duration_ms, cfg, rng, apply_noise=True
        )

    # 亚像素残差累加器：强制最终整型位移总和与 (dx_i, dy_i) 严格相等
    steps: List[TrajectoryStep] = []
    acc_x = 0
    acc_y = 0
    last_idx = len(float_points) - 1

    for idx, (fx, fy, dt_s) in enumerate(float_points):
        if idx == last_idx:
            step_dx = dx_i - acc_x
            step_dy = dy_i - acc_y
        else:
            step_dx = int(round(fx - acc_x))
            step_dy = int(round(fy - acc_y))

        acc_x += step_dx
        acc_y += step_dy
        steps.append(TrajectoryStep(dx=step_dx, dy=step_dy, delay_s=dt_s))

    return steps


class HumanizedController:
    """面向战斗与测试层的统一自然化键鼠控制器。

    所有下发到 ESP32-S3 的键鼠动作均经过本层进行随机时长采样与鼠标轨迹平滑。
    """

    def __init__(
        self,
        transport: HidTransport,
        config: Optional[HumanizedConfig] = None,
        rng: Optional[random.Random] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.transport = transport
        self.config = config or HumanizedConfig()
        self._rng = rng or random.Random()
        self._sleep = sleep_fn

    def _sample_jitter_offset(self) -> Tuple[int, int]:
        max_off = max(1, int(self.config.click_micro_jitter.max_offset_px))
        for _ in range(8):
            jx = self._rng.randint(-max_off, max_off)
            jy = self._rng.randint(-max_off, max_off)
            if jx != 0 or jy != 0:
                return jx, jy
        return 1, 0

    def wait_action_gap(self) -> float:
        """等待一次随机化的动作切换间隙，返回实际等待秒数。"""
        gap_s = self.config.action_gap_ms.sample(self._rng) / 1000.0
        self._sleep(gap_s)
        return gap_s

    def wait_normal_attack_gap(self) -> float:
        """等待一次随机化的普攻连点抬起间隔，返回实际等待秒数。"""
        gap_s = self.config.normal_attack_gap_ms.sample(self._rng) / 1000.0
        self._sleep(gap_s)
        return gap_s

    def release_all(self) -> None:
        self.transport.release_all()

    def key_tap(
        self,
        key: Union[str, int],
        hold_ms: Optional[int] = None,
        wait: bool = True,
    ) -> Tuple[bool, int]:
        """随机化时长的键盘短按点按。返回 (是否下发成功, 实际保持毫秒数)。"""
        actual_hold = (
            int(round(hold_ms))
            if hold_ms is not None
            else int(round(self.config.key_tap_ms.sample(self._rng)))
        )
        ok = self.transport.key_tap(key, actual_hold)
        if ok and wait:
            self._sleep(actual_hold / 1000.0)
        return ok, actual_hold

    def key_hold(
        self,
        key: Union[str, int],
        duration_ms: float,
        jitter_ratio: float = 0.05,
    ) -> Tuple[bool, int]:
        """键盘长按（如蓄力技能或持续按键），支持轻微时长抖动并在异常时确保松开。"""
        jitter = duration_ms * jitter_ratio
        actual_ms = max(15, int(round(duration_ms + self._rng.uniform(-jitter, jitter))))
        if not self.transport.key_down(key):
            return False, actual_ms
        try:
            self._sleep(actual_ms / 1000.0)
        finally:
            self.transport.key_up(key)
        return True, actual_ms

    def mouse_click(
        self,
        button: int = MouseButton.LEFT,
        hold_ms: Optional[int] = None,
        allow_micro_jitter: bool = True,
        wait: bool = True,
    ) -> Tuple[bool, int]:
        """鼠标按键随机时长点击；启用微颤时在按住阶段叠加 ±1~2 px 轻微位移。"""
        actual_hold = (
            int(round(hold_ms))
            if hold_ms is not None
            else int(round(self.config.mouse_click_ms.sample(self._rng)))
        )

        jitter_cfg = self.config.click_micro_jitter
        do_jitter = (
            allow_micro_jitter
            and jitter_cfg.enabled
            and button == MouseButton.LEFT
            and self._rng.random() < jitter_cfg.probability
        )

        if not do_jitter:
            ok = self.transport.mouse_click(button, actual_hold)
            if ok and wait:
                self._sleep(actual_hold / 1000.0)
            return ok, actual_hold

        if not self.transport.mouse_down(button):
            return False, actual_hold

        try:
            split = self._rng.uniform(0.30, 0.70)
            first_s = (actual_hold * split) / 1000.0
            second_s = (actual_hold * (1.0 - split)) / 1000.0
            self._sleep(first_s)
            jx, jy = self._sample_jitter_offset()
            self.transport.mouse_move(jx, jy)
            self._sleep(second_s)
        finally:
            self.transport.mouse_up(button)

        return True, actual_hold

    def normal_attack(self, include_gap: bool = True) -> Tuple[bool, int]:
        """执行一次普攻（左键随机短按 + 可选随机抬起间隔）。"""
        ok, hold_ms = self.mouse_click(button=MouseButton.LEFT, allow_micro_jitter=True, wait=True)
        if ok and include_gap:
            self.wait_normal_attack_gap()
        return ok, hold_ms

    def heavy_attack(self, hold_ms: Optional[float] = None) -> Tuple[bool, int]:
        """执行一次重击（左键长按 520 ms~650 ms，按配置叠加 1~2 次极微幅手部漂移）。"""
        if hold_ms is not None:
            jitter = min(25.0, hold_ms * 0.05)
            actual_ms = max(200, int(round(hold_ms + self._rng.uniform(-jitter, jitter))))
        else:
            actual_ms = int(round(self.config.heavy_attack_hold_ms.sample(self._rng)))

        if not self.transport.mouse_down(MouseButton.LEFT):
            return False, actual_ms

        try:
            jitter_cfg = self.config.click_micro_jitter
            if jitter_cfg.enabled and jitter_cfg.heavy_drift_max > 0:
                drift_count = self._rng.randint(
                    max(0, jitter_cfg.heavy_drift_min),
                    max(jitter_cfg.heavy_drift_min, jitter_cfg.heavy_drift_max),
                )
            else:
                drift_count = 0

            if drift_count <= 0:
                self._sleep(actual_ms / 1000.0)
            else:
                # 在按住中段随机插入 1~2 次极微幅漂移
                cuts = sorted(self._rng.uniform(0.20, 0.85) for _ in range(drift_count))
                prev = 0.0
                for cut in cuts:
                    self._sleep((actual_ms * (cut - prev)) / 1000.0)
                    jx, jy = self._sample_jitter_offset()
                    if not self.transport.mouse_move(jx, jy):
                        return False, actual_ms
                    prev = cut
                self._sleep((actual_ms * (1.0 - prev)) / 1000.0)
        finally:
            self.transport.mouse_up(MouseButton.LEFT)

        return True, actual_ms

    def mouse_move_smooth(
        self,
        total_dx: int,
        total_dy: int,
        duration_ms: Optional[float] = None,
    ) -> Tuple[bool, List[TrajectoryStep]]:
        """按三阶贝塞尔随机弧线与 Minimum-Jerk 加减速曲线执行相对鼠标移动。"""
        steps = generate_mouse_trajectory(
            total_dx=total_dx,
            total_dy=total_dy,
            cfg=self.config.mouse_motion,
            duration_ms=duration_ms,
            rng=self._rng,
        )
        for idx, step in enumerate(steps):
            if step.dx != 0 or step.dy != 0:
                if not self.transport.mouse_move(step.dx, step.dy):
                    return False, steps[:idx]
            if idx < len(steps) - 1:
                self._sleep(step.delay_s)
        return True, steps

    def mouse_wheel_smooth(self, total_steps: int) -> bool:
        """单步拆发 + 随机间隔滚动鼠标滚轮（正值向上，负值向下）。"""
        count = abs(int(total_steps))
        if count == 0:
            return True
        direction = 1 if total_steps > 0 else -1

        for idx in range(count):
            if not self.transport.mouse_wheel(direction):
                return False
            if idx < count - 1:
                gap_s = self.config.wheel_step_gap_ms.sample(self._rng) / 1000.0
                self._sleep(gap_s)
        return True
