"""纯 OpenCV 七大战斗视觉状态识别器（单帧纯 CPU 平均耗时 < 5 ms）。"""

from __future__ import annotations

from pathlib import Path
import time
from typing import Dict, List, Optional, Tuple, Union

import cv2
import numpy as np

from pc.capture.window_utils import crop_roi, norm_to_pixel_box

from .concerto import ConcertoRingAnalyzer
from .config import DEFAULT_ROI_YAML, DEFAULT_TEMPLATES_DIR, VisionConfig
from .echo_absorb import EchoAbsorbDetector
from .retry_dialog import RetryDialogDetector, RetryDialogResult
from .revive_dialog import ReviveDialogDetector, ReviveDialogResult
from .reward_dialog import RewardDialogDetector, RewardDialogResult
from .state import CombatState, DetectionDebugInfo

_WHITE_BGR_MAX = np.array([255, 255, 255], dtype=np.uint8)


class CombatDetector:
    """消费标准 BGR 16:9 游戏画面，输出不可变 CombatState 状态快照。"""

    def __init__(
        self,
        config: Optional[VisionConfig] = None,
        roi_yaml_path: Union[str, Path] = DEFAULT_ROI_YAML,
        templates_dir: Union[str, Path] = DEFAULT_TEMPLATES_DIR,
    ) -> None:
        self.config = config if config is not None else VisionConfig.from_yaml(roi_yaml_path)
        self.concerto_analyzer = ConcertoRingAnalyzer(self.config)
        self.echo_absorb_detector = EchoAbsorbDetector(self.config, templates_dir=templates_dir)
        self.retry_dialog_detector = RetryDialogDetector(self.config, templates_dir=templates_dir)
        self.revive_dialog_detector = ReviveDialogDetector(self.config, templates_dir=templates_dir)
        self.reward_dialog_detector = RewardDialogDetector(self.config, templates_dir=templates_dir)

    def reset_caches(self) -> None:
        """重置角色属性色缓存（更换配队后调用）。"""
        self.concerto_analyzer.reset_slot_cache()

    @staticmethod
    def _white_pixel_ratio(roi_bgr: np.ndarray, bgr_min: np.ndarray) -> float:
        if roi_bgr.size == 0:
            return 0.0
        mask = cv2.inRange(roi_bgr, bgr_min, _WHITE_BGR_MAX)
        return float(cv2.countNonZero(mask)) / float(roi_bgr.shape[0] * roi_bgr.shape[1])

    def _detect_team_hud(
        self,
        frame_bgr: np.ndarray,
    ) -> Tuple[bool, int, int, Tuple[float, float, float], Tuple[bool, bool, bool]]:
        ratios: List[float] = []
        present: List[bool] = []
        for key_name in ("char_1_key", "char_2_key", "char_3_key"):
            roi = crop_roi(frame_bgr, self.config.rois[key_name])
            r = self._white_pixel_ratio(roi, self.config.team_white_bgr_min)
            ratios.append(r)
            # 上界 0.88 防止全白转场或大招闪白误判为数字存在
            present.append(self.config.team_min_white_ratio <= r <= 0.88)

        present_count = sum(present)
        if present_count == 2:
            # 3 人队常规 HUD：缺失的快捷键数字即为当前在场角色
            missing_idx = present.index(False)
            return True, 3, missing_idx, (ratios[0], ratios[1], ratios[2]), (
                present[0],
                present[1],
                present[2],
            )

        if present_count == 1 and not present[2]:
            # 兼容 2 人队：仅 1/2 号位有效，第 3 位为空
            current_slot = 1 if present[0] else 0
            return True, 2, current_slot, (ratios[0], ratios[1], ratios[2]), (
                present[0],
                present[1],
                present[2],
            )

        return False, 0, -1, (ratios[0], ratios[1], ratios[2]), (
            present[0],
            present[1],
            present[2],
        )

    def _detect_target_lock(
        self,
        frame_bgr: np.ndarray,
    ) -> Tuple[bool, float, Optional[Tuple[int, int, int, int]]]:
        fh, fw = frame_bgr.shape[:2]
        std_box = norm_to_pixel_box(self.config.rois["box_target_std"], fw, fh)
        sx1, sy1, sx2, sy2 = std_box
        std_roi = frame_bgr[sy1:sy2, sx1:sx2]
        std_area = max(1, (sx2 - sx1) * (sy2 - sy1))

        if std_roi.size > 0:
            hsv_std = cv2.cvtColor(std_roi, cv2.COLOR_BGR2HSV)
            gold_std = cv2.inRange(
                hsv_std, self.config.target_gold_hsv_min, self.config.target_gold_hsv_max
            )
            std_ratio = float(cv2.countNonZero(gold_std)) / float(std_area)
            if std_ratio >= self.config.target_min_gold_ratio:
                return True, std_ratio, std_box
        else:
            std_ratio = 0.0

        # 宽搜区兜底（兼容存在额外动作条导致锁敌图标偏移）
        scan_box = norm_to_pixel_box(self.config.rois["box_target_scan"], fw, fh)
        bx1, by1, bx2, by2 = scan_box
        scan_roi = frame_bgr[by1:by2, bx1:bx2]
        if scan_roi.size == 0:
            return False, std_ratio, None

        hsv_scan = cv2.cvtColor(scan_roi, cv2.COLOR_BGR2HSV)
        gold_scan = cv2.inRange(
            hsv_scan, self.config.target_gold_hsv_min, self.config.target_gold_hsv_max
        )
        # 在宽搜区内以标准锁敌图标尺寸滑窗计算局部金色占比最大值，避免大面积零散金色光效误报
        std_w = max(1, sx2 - sx1)
        std_h = max(1, sy2 - sy1)
        kw = min(std_w, gold_scan.shape[1])
        kh = min(std_h, gold_scan.shape[0])
        local_mean = cv2.boxFilter(
            gold_scan,
            ddepth=cv2.CV_32F,
            ksize=(kw, kh),
            normalize=True,
            borderType=cv2.BORDER_CONSTANT,
        )
        scan_equiv_ratio = float(local_mean.max()) / 255.0
        if scan_equiv_ratio >= self.config.target_min_gold_ratio:
            return True, scan_equiv_ratio, scan_box

        return False, max(std_ratio, scan_equiv_ratio), None

    def _detect_boss_hp(self, frame_bgr: np.ndarray) -> Tuple[bool, float]:
        roi = crop_roi(frame_bgr, self.config.rois["box_boss_hp"])
        if roi.size == 0:
            return False, 0.0
        mask = cv2.inRange(roi, self.config.boss_bgr_min, self.config.boss_bgr_max)
        nz = cv2.countNonZero(mask)
        ratio = float(nz) / float(roi.shape[0] * roi.shape[1])
        if ratio < self.config.boss_min_fill_ratio:
            return False, ratio

        # 校验横向血条几何形态（水平跨度 >= 垂直高度 * 3）
        ys, xs = np.where(mask > 0)
        if xs.size == 0:
            return False, ratio
        span_w = int(xs.max() - xs.min() + 1)
        span_h = int(ys.max() - ys.min() + 1)
        min_bar_w = max(24, int(round(roi.shape[1] * 0.08)))
        is_bar = span_w >= min_bar_w and span_w >= span_h * 3
        return is_bar, ratio

    def _detect_mob_hp(self, frame_bgr: np.ndarray) -> List[Tuple[int, int, int, int]]:
        fh, fw = frame_bgr.shape[:2]
        # 限定战场可视区域，避开顶部 Boss 栏、底部技能栏与右侧队伍栏
        ax1 = int(round(0.05 * fw))
        ay1 = int(round(0.10 * fh))
        ax2 = int(round(0.90 * fw))
        ay2 = int(round(0.85 * fh))

        # 1080p 下零拷贝 2x 步进采样，保证全帧血条搜索控制在 ~1 ms 内
        step = 2 if fh >= 1000 else 1
        arena = frame_bgr[ay1:ay2:step, ax1:ax2:step]
        mask = cv2.inRange(arena, self.config.mob_bgr_min, self.config.mob_bgr_max)

        min_h_full = max(3.0, self.config.mob_height_ratio_min * fh)
        max_h_full = max(min_h_full + 2.0, self.config.mob_height_ratio_max * fh)
        min_w_full = max(20.0, 0.020 * fw)
        min_area_sub = max(6, int((min_h_full / step) * (min_w_full / step) * 0.4))

        if cv2.countNonZero(mask) < min_area_sub:
            return []

        num_labels, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        boxes: List[Tuple[int, int, int, int]] = []
        for idx in range(1, num_labels):
            x = int(stats[idx, cv2.CC_STAT_LEFT])
            y = int(stats[idx, cv2.CC_STAT_TOP])
            w = int(stats[idx, cv2.CC_STAT_WIDTH])
            h = int(stats[idx, cv2.CC_STAT_HEIGHT])
            area = int(stats[idx, cv2.CC_STAT_AREA])

            if h <= 0 or w < h * self.config.mob_min_aspect_ratio:
                continue
            w_full = w * step
            h_full = h * step
            if w_full < min_w_full or not (min_h_full <= h_full <= max_h_full):
                continue
            if (float(area) / float(w * h)) < 0.40:
                continue

            boxes.append((ax1 + x * step, ay1 + y * step, ax1 + (x + w) * step, ay1 + (y + h) * step))
        return boxes

    def _detect_skills(self, frame_bgr: np.ndarray) -> Tuple[bool, bool, bool, Dict[str, float]]:
        e_ratio = self._white_pixel_ratio(
            crop_roi(frame_bgr, self.config.rois["box_resonance"]),
            self.config.skill_white_bgr_min,
        )
        q_ratio = self._white_pixel_ratio(
            crop_roi(frame_bgr, self.config.rois["box_echo"]),
            self.config.skill_white_bgr_min,
        )
        r_ratio = self._white_pixel_ratio(
            crop_roi(frame_bgr, self.config.rois["box_liberation"]),
            self.config.skill_white_bgr_min,
        )
        e_ready = self.config.resonance_min_white_ratio <= e_ratio <= 0.85
        q_ready = self.config.echo_min_white_ratio <= q_ratio <= 0.85
        r_ready = self.config.liberation_min_white_ratio <= r_ratio <= 0.85
        return e_ready, q_ready, r_ready, {"e": e_ratio, "q": q_ratio, "r": r_ratio}

    def detect_with_debug(
        self,
        frame_bgr: np.ndarray,
        timestamp: Optional[float] = None,
    ) -> Tuple[CombatState, DetectionDebugInfo]:
        """执行完整七大视觉状态识别，同时返回不可变快照与调试指标。"""
        t0 = time.perf_counter()
        ts = time.monotonic() if timestamp is None else float(timestamp)

        in_team, team_size, current_slot, char_ratios, char_present = self._detect_team_hud(
            frame_bgr
        )
        has_target, target_ratio, target_box = self._detect_target_lock(frame_bgr)
        boss_found, boss_ratio = self._detect_boss_hp(frame_bgr)
        mob_boxes = self._detect_mob_hp(frame_bgr)
        has_enemy_hp = boss_found or (len(mob_boxes) > 0)

        e_ready, q_ready, r_ready, skill_ratios = self._detect_skills(frame_bgr)

        concerto_roi = crop_roi(frame_bgr, self.config.rois["box_concerto"])
        conc_res = self.concerto_analyzer.analyze(
            concerto_roi,
            current_slot=current_slot if in_team else -1,
        )

        forte_roi = crop_roi(frame_bgr, self.config.rois["box_forte_full"])
        forte_ratio = self._white_pixel_ratio(forte_roi, self.config.forte_white_bgr_min)
        forte_full = self.config.forte_min_white_ratio <= forte_ratio <= 0.90

        absorb_res = self.echo_absorb_detector.detect(frame_bgr)
        # 仅在非队伍 HUD 态检测副本 Esc 弹窗、角色阵亡复活弹窗与误触“领取奖励”弹窗，战斗帧零额外耗时
        retry_res = (
            RetryDialogResult()
            if in_team
            else self.retry_dialog_detector.detect(frame_bgr)
        )
        revive_res = (
            ReviveDialogResult()
            if in_team
            else self.revive_dialog_detector.detect(frame_bgr)
        )
        reward_res = (
            RewardDialogResult()
            if in_team
            else self.reward_dialog_detector.detect(frame_bgr)
        )

        detect_ms = (time.perf_counter() - t0) * 1000.0

        state = CombatState(
            timestamp=ts,
            in_team=in_team,
            team_size=team_size,
            current_slot=current_slot,
            has_target=has_target,
            has_enemy_hp=has_enemy_hp,
            e_ready=e_ready,
            q_ready=q_ready,
            r_ready=r_ready,
            concerto_ratio=conc_res.ratio,
            forte_full=forte_full,
            has_pickup_f=absorb_res.has_pickup_f,
            has_absorb_prompt=absorb_res.has_absorb_prompt,
            absorb_need_scroll=absorb_res.absorb_need_scroll,
            has_retry_dialog=retry_res.has_retry_dialog,
            has_boss_hp=boss_found,
            has_revive_dialog=revive_res.has_revive_dialog,
            has_reward_dialog=reward_res.has_reward_dialog,
        )

        debug = DetectionDebugInfo(
            detect_ms=detect_ms,
            char_key_ratios=char_ratios,
            char_key_present=char_present,
            target_gold_ratio=target_ratio,
            target_box_px=target_box,
            boss_hp_found=boss_found,
            boss_hp_ratio=boss_ratio,
            mob_hp_boxes_px=mob_boxes,
            skill_white_ratios=skill_ratios,
            concerto_element=conc_res.element,
            concerto_covered_sectors=conc_res.covered_sectors,
            forte_white_ratio=forte_ratio,
            f_score=absorb_res.f_score,
            f_white_ratio=absorb_res.f_white_ratio,
            f_box_px=absorb_res.f_box_px,
            dialog_3_dots_score=absorb_res.dialog_3_dots_score,
            absorb_score=absorb_res.absorb_score,
            absorb_box_px=absorb_res.absorb_box_px,
            retry_dialog_white_ratio=retry_res.dialog_white_ratio,
            retry_left_dark_ratio=retry_res.left_dark_ratio,
            retry_right_dark_ratio=retry_res.right_dark_ratio,
            retry_text_score=retry_res.text_score,
            revive_dialog_white_ratio=revive_res.dialog_white_ratio,
            revive_confirm_dark_ratio=revive_res.confirm_dark_ratio,
            revive_title_score=revive_res.title_score,
            reward_dialog_white_ratio=reward_res.dialog_white_ratio,
            reward_cancel_dark_ratio=reward_res.cancel_dark_ratio,
            reward_title_score=reward_res.title_score,
        )
        return state, debug

    def detect(
        self,
        frame_bgr: np.ndarray,
        timestamp: Optional[float] = None,
    ) -> CombatState:
        """执行单帧视觉识别并仅返回 CombatState。"""
        state, _ = self.detect_with_debug(frame_bgr, timestamp=timestamp)
        return state
