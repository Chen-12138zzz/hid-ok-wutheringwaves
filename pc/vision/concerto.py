"""协奏能量圆环 72 扇区角度扫描识别器（纯几何计算，自适应 1080p 与 720p）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import cv2
import numpy as np

from .config import ElementColorSpec, VisionConfig


@dataclass(frozen=True)
class ConcertoResult:
    """单帧协奏能量环识别结果。"""

    ratio: float
    covered_sectors: int
    element: Optional[str]


class ConcertoRingAnalyzer:
    """72 扇区协奏圆环分析器，带极坐标查找表缓存与按槽位属性自动锁定。"""

    def __init__(self, config: VisionConfig) -> None:
        self._cfg = config
        self._polar_cache: Dict[Tuple[int, int], Tuple[np.ndarray, np.ndarray]] = {}
        self._slot_elements: Dict[int, ElementColorSpec] = {}
        self._elements_by_name: Dict[str, ElementColorSpec] = {
            e.name: e for e in config.concerto_elements
        }

    def reset_slot_cache(self) -> None:
        """切换配队时清空已缓存的角色属性色。"""
        self._slot_elements.clear()

    def _get_polar_lut(self, h: int, w: int) -> Tuple[np.ndarray, np.ndarray]:
        """按裁剪尺寸缓存圆环径向掩码与 72 扇区索引（仅计算一次）。"""
        key = (h, w)
        cached = self._polar_cache.get(key)
        if cached is not None:
            return cached

        ys, xs = np.indices((h, w), dtype=np.float32)
        cy = (h - 1) * 0.5
        cx = (w - 1) * 0.5
        dy = ys - cy
        dx = xs - cx
        radius = np.hypot(dx, dy)

        r_min = self._cfg.concerto_inner_ratio * float(h)
        r_max = self._cfg.concerto_outer_ratio * float(h)
        ring_mask = (radius >= r_min) & (radius <= r_max)

        angles = np.arctan2(dy, dx) + np.pi  # [0, 2*pi]
        n_sectors = max(1, self._cfg.concerto_sectors)
        sector_idx = np.floor(angles / (2.0 * np.pi) * n_sectors).astype(np.int32)
        sector_idx = np.clip(sector_idx, 0, n_sectors - 1)

        lut = (ring_mask, sector_idx)
        self._polar_cache[key] = lut
        return lut

    def _match_hue_mask(
        self,
        h_ring: np.ndarray,
        sv_valid: np.ndarray,
        center_hue: int,
    ) -> np.ndarray:
        """在 OpenCV 环形色相空间 [0, 179] 内计算色相容差掩码。"""
        diff = np.abs(h_ring.astype(np.int16) - int(center_hue))
        circ_diff = np.minimum(diff, 180 - diff)
        return sv_valid & (circ_diff <= self._cfg.concerto_hue_tol)

    def _detect_best_element(
        self,
        bgr_ring: np.ndarray,
        h_ring: np.ndarray,
        sv_valid: np.ndarray,
    ) -> Tuple[Optional[ElementColorSpec], int]:
        """在 6 种属性色中选出当前圆环像素匹配数最高的属性。"""
        best_elem: Optional[ElementColorSpec] = None
        best_count = 0

        for elem in self._cfg.concerto_elements:
            # 优先使用精确 RGB 范围计票，并与 HSV 饱和度/亮度过滤结合，避免灰底干扰
            rgb_ok = (
                (bgr_ring[:, 0] >= elem.bgr_min[0])
                & (bgr_ring[:, 0] <= elem.bgr_max[0])
                & (bgr_ring[:, 1] >= elem.bgr_min[1])
                & (bgr_ring[:, 1] <= elem.bgr_max[1])
                & (bgr_ring[:, 2] >= elem.bgr_min[2])
                & (bgr_ring[:, 2] <= elem.bgr_max[2])
            )
            hsv_ok = self._match_hue_mask(h_ring, sv_valid, elem.center_hue)
            count = int(np.count_nonzero(rgb_ok | hsv_ok))
            if count > best_count:
                best_count = count
                best_elem = elem

        return best_elem, best_count

    def analyze(self, roi_bgr: np.ndarray, current_slot: int = -1) -> ConcertoResult:
        """计算 box_concerto 裁剪图中的协奏能量填充比 (0.0～1.0)。"""
        if roi_bgr.size == 0 or roi_bgr.shape[0] < 16 or roi_bgr.shape[1] < 16:
            return ConcertoResult(ratio=0.0, covered_sectors=0, element=None)

        h, w = roi_bgr.shape[:2]
        ring_mask, sector_map = self._get_polar_lut(h, w)
        if not np.any(ring_mask):
            return ConcertoResult(ratio=0.0, covered_sectors=0, element=None)

        hsv = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2HSV)
        bgr_ring = roi_bgr[ring_mask]
        hsv_ring = hsv[ring_mask]
        sec_ring = sector_map[ring_mask]

        h_ring = hsv_ring[:, 0]
        sv_valid = (hsv_ring[:, 1] >= self._cfg.concerto_s_min) & (
            hsv_ring[:, 2] >= self._cfg.concerto_v_min
        )
        if not np.any(sv_valid):
            cached = self._slot_elements.get(current_slot)
            return ConcertoResult(
                ratio=0.0,
                covered_sectors=0,
                element=cached.name if cached is not None else None,
            )

        target_elem = self._slot_elements.get(current_slot)
        if target_elem is not None:
            cached_hits = int(
                np.count_nonzero(self._match_hue_mask(h_ring, sv_valid, target_elem.center_hue))
            )
            # 若更换配队导致缓存属性几乎无命中，自动重新识别该槽位属性
            if cached_hits < 6:
                alt_elem, alt_hits = self._detect_best_element(bgr_ring, h_ring, sv_valid)
                if alt_elem is not None and alt_hits >= 24:
                    target_elem = alt_elem
                    if current_slot >= 0:
                        self._slot_elements[current_slot] = alt_elem
        else:
            best_elem, best_hits = self._detect_best_element(bgr_ring, h_ring, sv_valid)
            target_elem = best_elem
            if best_elem is not None and current_slot >= 0 and best_hits >= 12:
                self._slot_elements[current_slot] = best_elem

        if target_elem is None:
            return ConcertoResult(ratio=0.0, covered_sectors=0, element=None)

        matched = self._match_hue_mask(h_ring, sv_valid, target_elem.center_hue)
        n_sectors = max(1, self._cfg.concerto_sectors)
        counts = np.bincount(sec_ring[matched], minlength=n_sectors)

        # 按 1080p 基准圆环高度 (63 px) 自适应 720p 像素密度
        area_scale = (float(h) / 63.0) ** 2
        eff_min_px = max(1, int(round(self._cfg.concerto_min_pixels_per_sector * area_scale)))
        if h >= 40:
            eff_min_px = max(2, eff_min_px)

        covered = counts >= eff_min_px

        # 桥接刻度线造成的单格孤立缺口（首尾相连环状处理）
        if self._cfg.concerto_bridge_single_gap and n_sectors >= 3:
            prev_cov = np.roll(covered, 1)
            next_cov = np.roll(covered, -1)
            covered = covered | (prev_cov & next_cov)

        covered_count = int(np.count_nonzero(covered))
        ratio = float(covered_count) / float(n_sectors)
        return ConcertoResult(
            ratio=ratio,
            covered_sectors=covered_count,
            element=target_elem.name,
        )
