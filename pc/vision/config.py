"""视觉模块配置加载与颜色空间转换辅助函数。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Sequence, Tuple, Union

import cv2
import numpy as np
import yaml

DEFAULT_ROI_YAML = Path(__file__).resolve().parents[1] / "config" / "roi_16_9.yaml"
DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def rgb_to_bgr_array(rgb: Sequence[int]) -> np.ndarray:
    """将配置中的 [R, G, B] 三元组转为 OpenCV BGR uint8 数组。"""
    r, g, b = int(rgb[0]), int(rgb[1]), int(rgb[2])
    return np.array([b, g, r], dtype=np.uint8)


def rgb_range_to_center_hue(
    r_range: Sequence[int],
    g_range: Sequence[int],
    b_range: Sequence[int],
) -> int:
    """将配置中的属性 RGB 范围中值换算为 OpenCV HSV 色相 H ∈ [0, 179]。"""
    r = int(round(0.5 * (r_range[0] + r_range[1])))
    g = int(round(0.5 * (g_range[0] + g_range[1])))
    b = int(round(0.5 * (b_range[0] + b_range[1])))
    bgr_pixel = np.array([[[b, g, r]]], dtype=np.uint8)
    hsv_pixel = cv2.cvtColor(bgr_pixel, cv2.COLOR_BGR2HSV)
    return int(hsv_pixel[0, 0, 0])


@dataclass(frozen=True)
class ElementColorSpec:
    """单个属性的 RGB 范围与 OpenCV HSV 中心色相。"""

    name: str
    bgr_min: np.ndarray
    bgr_max: np.ndarray
    center_hue: int


@dataclass(frozen=True)
class VisionConfig:
    """由 roi_16_9.yaml 解析出的只读视觉配置。"""

    rois: Dict[str, Tuple[float, float, float, float]]
    # 队伍快捷键 1/2/3
    team_white_bgr_min: np.ndarray
    team_min_white_ratio: float
    # 锁敌图标金色外圈
    target_gold_hsv_min: np.ndarray
    target_gold_hsv_max: np.ndarray
    target_min_gold_ratio: float
    # 小怪与 Boss 血条
    mob_bgr_min: np.ndarray
    mob_bgr_max: np.ndarray
    mob_min_aspect_ratio: float
    mob_height_ratio_min: float
    mob_height_ratio_max: float
    boss_bgr_min: np.ndarray
    boss_bgr_max: np.ndarray
    boss_min_fill_ratio: float
    # 技能 E / Q / R 就绪
    skill_white_bgr_min: np.ndarray
    resonance_min_white_ratio: float
    echo_min_white_ratio: float
    liberation_min_white_ratio: float
    # 协奏 72 扇区圆环
    concerto_inner_ratio: float
    concerto_outer_ratio: float
    concerto_sectors: int
    concerto_hue_tol: int
    concerto_s_min: int
    concerto_v_min: int
    concerto_min_pixels_per_sector: int
    concerto_bridge_single_gap: bool
    concerto_elements: Tuple[ElementColorSpec, ...]
    # 共鸣回路满
    forte_white_bgr_min: np.ndarray
    forte_min_white_ratio: float
    # 战后声骸吸收 F / 吸收
    f_white_bgr_min: np.ndarray
    f_min_white_ratio: float
    f_template_threshold: float
    absorb_template_threshold: float
    dialog_3_dots_threshold: float
    absorb_text_offset_x_mul: float
    absorb_text_width_mul: float
    absorb_text_offset_y_mul: float
    absorb_text_height_mul: float
    # 副本 Esc “确认离开 / 重新挑战”弹窗
    retry_dialog_white_gray_min: int = 220
    retry_dialog_min_white_ratio: float = 0.65
    retry_button_dark_gray_max: int = 110
    retry_button_min_dark_ratio: float = 0.55
    retry_text_white_bgr_min: np.ndarray = field(
        default_factory=lambda: np.array([180, 180, 180], dtype=np.uint8)
    )
    retry_text_min_white_ratio: float = 0.012
    retry_text_template_threshold: float = 0.55
    # 角色阵亡“选择复苏物品”复活弹窗
    revive_dialog_white_gray_min: int = 220
    revive_dialog_min_white_ratio: float = 0.65
    revive_button_dark_gray_max: int = 110
    revive_button_min_dark_ratio: float = 0.55
    revive_text_white_bgr_min: np.ndarray = field(
        default_factory=lambda: np.array([180, 180, 180], dtype=np.uint8)
    )
    revive_text_min_white_ratio: float = 0.012
    revive_title_dark_gray_max: int = 145
    revive_title_template_threshold: float = 0.52
    # 战后误触“领取奖励”确认弹窗
    reward_dialog_white_gray_min: int = 220
    reward_dialog_min_white_ratio: float = 0.65
    reward_button_dark_gray_max: int = 110
    reward_button_min_dark_ratio: float = 0.55
    reward_text_white_bgr_min: np.ndarray = field(
        default_factory=lambda: np.array([180, 180, 180], dtype=np.uint8)
    )
    reward_text_min_white_ratio: float = 0.012
    reward_title_dark_gray_max: int = 145
    reward_title_template_threshold: float = 0.52

    @classmethod
    def from_yaml(cls, path: Union[str, Path] = DEFAULT_ROI_YAML) -> "VisionConfig":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        rois_raw = raw.get("rois", {}) or {}
        rois = {k: tuple(float(x) for x in v) for k, v in rois_raw.items()}

        th = raw.get("thresholds", {}) or {}
        team = th.get("team_key", {}) or {}
        target = th.get("target_lock", {}) or {}
        hp = th.get("enemy_hp", {}) or {}
        skill = th.get("skill_ready", {}) or {}
        conc = th.get("concerto", {}) or {}
        forte = th.get("forte_full", {}) or {}
        absorb = th.get("echo_absorb", {}) or {}
        retry = th.get("retry_dialog", {}) or {}
        revive = th.get("revive_dialog", {}) or {}
        reward = th.get("reward_dialog", {}) or {}

        elems: List[ElementColorSpec] = []
        for elem_name, ranges in (conc.get("elements_rgb", {}) or {}).items():
            rr = ranges["r"]
            gg = ranges["g"]
            bb = ranges["b"]
            elems.append(
                ElementColorSpec(
                    name=str(elem_name),
                    bgr_min=rgb_to_bgr_array((rr[0], gg[0], bb[0])),
                    bgr_max=rgb_to_bgr_array((rr[1], gg[1], bb[1])),
                    center_hue=rgb_range_to_center_hue(rr, gg, bb),
                )
            )

        return cls(
            rois=rois,
            team_white_bgr_min=rgb_to_bgr_array(team.get("white_rgb_min", [230, 230, 230])),
            team_min_white_ratio=float(team.get("min_white_ratio", 0.05)),
            target_gold_hsv_min=np.array(target.get("gold_hsv_min", [15, 90, 150]), dtype=np.uint8),
            target_gold_hsv_max=np.array(target.get("gold_hsv_max", [35, 255, 255]), dtype=np.uint8),
            target_min_gold_ratio=float(target.get("min_gold_ratio", 0.05)),
            mob_bgr_min=rgb_to_bgr_array(hp.get("mob_rgb_min", [174, 55, 55])),
            mob_bgr_max=rgb_to_bgr_array(hp.get("mob_rgb_max", [225, 85, 76])),
            mob_min_aspect_ratio=float(hp.get("mob_min_aspect_ratio", 3.0)),
            mob_height_ratio_min=float(hp.get("mob_height_ratio_min", 0.004)),
            mob_height_ratio_max=float(hp.get("mob_height_ratio_max", 0.013)),
            boss_bgr_min=rgb_to_bgr_array(hp.get("boss_rgb_min", [245, 30, 4])),
            boss_bgr_max=rgb_to_bgr_array(hp.get("boss_rgb_max", [255, 185, 75])),
            boss_min_fill_ratio=float(hp.get("boss_min_fill_ratio", 0.015)),
            skill_white_bgr_min=rgb_to_bgr_array(skill.get("white_rgb_min", [244, 246, 250])),
            resonance_min_white_ratio=float(skill.get("resonance_min_white_ratio", 0.025)),
            echo_min_white_ratio=float(skill.get("echo_min_white_ratio", 0.025)),
            liberation_min_white_ratio=float(skill.get("liberation_min_white_ratio", 0.030)),
            concerto_inner_ratio=float(conc.get("radial_inner_ratio", 0.35119)),
            concerto_outer_ratio=float(conc.get("radial_outer_ratio", 0.42261)),
            concerto_sectors=int(conc.get("sectors", 72)),
            concerto_hue_tol=int(conc.get("hue_tolerance", 8)),
            concerto_s_min=int(conc.get("s_min", 100)),
            concerto_v_min=int(conc.get("v_min", 170)),
            concerto_min_pixels_per_sector=int(conc.get("min_pixels_per_sector", 3)),
            concerto_bridge_single_gap=bool(conc.get("bridge_single_gap", True)),
            concerto_elements=tuple(elems),
            forte_white_bgr_min=rgb_to_bgr_array(forte.get("white_rgb_min", [244, 246, 250])),
            forte_min_white_ratio=float(forte.get("min_white_ratio", 0.08)),
            f_white_bgr_min=rgb_to_bgr_array(absorb.get("f_white_rgb_min", [220, 220, 220])),
            f_min_white_ratio=float(absorb.get("f_min_white_ratio", 0.50)),
            f_template_threshold=float(absorb.get("f_template_threshold", 0.74)),
            absorb_template_threshold=float(absorb.get("absorb_template_threshold", 0.68)),
            dialog_3_dots_threshold=float(absorb.get("dialog_3_dots_threshold", 0.60)),
            absorb_text_offset_x_mul=float(absorb.get("text_offset_x_mul", 5.2)),
            absorb_text_width_mul=float(absorb.get("text_width_mul", 6.0)),
            absorb_text_offset_y_mul=float(absorb.get("text_offset_y_mul", -0.8)),
            absorb_text_height_mul=float(absorb.get("text_height_mul", 6.2)),
            retry_dialog_white_gray_min=int(retry.get("dialog_white_gray_min", 220)),
            retry_dialog_min_white_ratio=float(retry.get("dialog_min_white_ratio", 0.65)),
            retry_button_dark_gray_max=int(retry.get("button_dark_gray_max", 110)),
            retry_button_min_dark_ratio=float(retry.get("button_min_dark_ratio", 0.55)),
            retry_text_white_bgr_min=rgb_to_bgr_array(
                retry.get("text_white_rgb_min", [180, 180, 180])
            ),
            retry_text_min_white_ratio=float(retry.get("text_min_white_ratio", 0.012)),
            retry_text_template_threshold=float(retry.get("text_template_threshold", 0.55)),
            revive_dialog_white_gray_min=int(revive.get("dialog_white_gray_min", 220)),
            revive_dialog_min_white_ratio=float(revive.get("dialog_min_white_ratio", 0.65)),
            revive_button_dark_gray_max=int(revive.get("button_dark_gray_max", 110)),
            revive_button_min_dark_ratio=float(revive.get("button_min_dark_ratio", 0.55)),
            revive_text_white_bgr_min=rgb_to_bgr_array(
                revive.get("text_white_rgb_min", [180, 180, 180])
            ),
            revive_text_min_white_ratio=float(revive.get("text_min_white_ratio", 0.012)),
            revive_title_dark_gray_max=int(revive.get("title_dark_gray_max", 145)),
            revive_title_template_threshold=float(revive.get("title_template_threshold", 0.52)),
            reward_dialog_white_gray_min=int(reward.get("dialog_white_gray_min", 220)),
            reward_dialog_min_white_ratio=float(reward.get("dialog_min_white_ratio", 0.65)),
            reward_button_dark_gray_max=int(reward.get("button_dark_gray_max", 110)),
            reward_button_min_dark_ratio=float(reward.get("button_min_dark_ratio", 0.55)),
            reward_text_white_bgr_min=rgb_to_bgr_array(
                reward.get("text_white_rgb_min", [180, 180, 180])
            ),
            reward_text_min_white_ratio=float(reward.get("text_min_white_ratio", 0.012)),
            reward_title_dark_gray_max=int(reward.get("title_dark_gray_max", 145)),
            reward_title_template_threshold=float(reward.get("title_template_threshold", 0.52)),
        )
