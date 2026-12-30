"""角色阵亡“选择复苏物品”复活弹窗纯 OpenCV 识别器。

判定流程（同时适配 1080p 与 720p，零重型 OCR）：
1. 校验中央大尺寸白色弹窗卡片（box_revive_dialog）高亮白像素占比（非白色弹窗快速短路）；
2. 校验右下角“确认”深色胶囊按钮（box_revive_confirm_button）深色占比与内部白色文字，
   同时校验左下对称区无深色按钮（与“确认离开 / 重新挑战”等双按钮弹窗隔离）；
3. 在左上角标题搜索区（box_revive_title）对深色文字执行 1080p 基准缩放的“选择复苏物品”
   二值模板匹配，严格防止误认其他带“确认”按钮的弹窗。
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Dict, Optional, Tuple, Union

import cv2
import numpy as np

from pc.capture.window_utils import crop_roi

from .config import DEFAULT_TEMPLATES_DIR, VisionConfig

logger = logging.getLogger(__name__)

_WHITE_BGR_MAX = np.array([255, 255, 255], dtype=np.uint8)

DEFAULT_REVIVE_DIALOG_ROI = (0.1709, 0.1632, 0.8203, 0.7986)
DEFAULT_REVIVE_TITLE_ROI = (0.1780, 0.1700, 0.3100, 0.2220)
DEFAULT_REVIVE_CONFIRM_BUTTON_ROI = (0.6035, 0.7014, 0.7832, 0.7483)
_REVIVE_LEFT_EMPTY_ROI = (0.2100, 0.7014, 0.4000, 0.7483)


@dataclass(frozen=True)
class ReviveDialogResult:
    """“选择复苏物品”复活弹窗单帧识别结果。"""

    has_revive_dialog: bool = False
    dialog_white_ratio: float = 0.0
    confirm_dark_ratio: float = 0.0
    title_score: float = 0.0


class ReviveDialogDetector:
    """纯 OpenCV “选择复苏物品”复活弹窗检测器。"""

    def __init__(
        self,
        config: VisionConfig,
        templates_dir: Union[str, Path] = DEFAULT_TEMPLATES_DIR,
    ) -> None:
        self._cfg = config
        self._templates_dir = Path(templates_dir)
        self._base_template: Optional[np.ndarray] = self._load_template(
            "revive_title_zh_cn.png"
        )
        self._scaled_cache: Dict[int, Optional[np.ndarray]] = {}

    def _load_template(self, filename: str) -> Optional[np.ndarray]:
        path = self._templates_dir / filename
        if not path.exists():
            logger.debug("未找到复苏弹窗标题模板文件（将回退为结构特征判定）: %s", path)
            return None
        img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if img is None or img.size == 0:
            logger.warning("无法读取复苏弹窗标题模板文件: %s", path)
            return None
        _, binary = cv2.threshold(img, 127, 255, cv2.THRESH_BINARY)
        return binary

    def _get_scaled_template(self, frame_h: int) -> Optional[np.ndarray]:
        if frame_h in self._scaled_cache:
            return self._scaled_cache[frame_h]

        base = self._base_template
        if base is None:
            self._scaled_cache[frame_h] = None
            return None

        scale = float(frame_h) / 1080.0
        if abs(scale - 1.0) <= 0.01:
            scaled = base
        else:
            new_w = max(8, int(round(base.shape[1] * scale)))
            new_h = max(4, int(round(base.shape[0] * scale)))
            interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
            resized = cv2.resize(base, (new_w, new_h), interpolation=interp)
            _, scaled = cv2.threshold(resized, 100, 255, cv2.THRESH_BINARY)

        self._scaled_cache[frame_h] = scaled
        return scaled

    @staticmethod
    def _crop_button_inner(roi_bgr: np.ndarray) -> np.ndarray:
        rh, rw = roi_bgr.shape[:2]
        if rh < 6 or rw < 12:
            return roi_bgr
        ix = int(rw * 0.12)
        iy = int(rh * 0.15)
        if (rw - 2 * ix) < 4 or (rh - 2 * iy) < 4:
            return roi_bgr
        return roi_bgr[iy : rh - iy, ix : rw - ix]

    def _match_title_text(self, title_roi_bgr: np.ndarray, frame_h: int) -> Tuple[float, float]:
        """返回 (标题区深色文字占比, “选择复苏物品”模板匹配得分)。"""
        if title_roi_bgr.size == 0:
            return 0.0, 0.0

        gray = cv2.cvtColor(title_roi_bgr, cv2.COLOR_BGR2GRAY)
        text_bin = (gray <= self._cfg.revive_title_dark_gray_max).astype(np.uint8) * 255
        nz = cv2.countNonZero(text_bin)
        dark_ratio = float(nz) / float(text_bin.size)

        tmpl = self._get_scaled_template(frame_h)
        if tmpl is None:
            return dark_ratio, 1.0 if dark_ratio >= 0.03 else 0.0

        sh, sw = text_bin.shape[:2]
        th, tw = tmpl.shape[:2]
        if sh < th or sw < tw or nz < 16 or nz >= (text_bin.size - 8):
            return dark_ratio, 0.0

        res = cv2.matchTemplate(text_bin, tmpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(res)
        if not np.isfinite(max_val):
            return dark_ratio, 0.0
        return dark_ratio, float(max_val)

    def detect(self, frame_bgr: np.ndarray) -> ReviveDialogResult:
        """检测画面中央是否存在“选择复苏物品”复活弹窗。"""
        fh, _ = frame_bgr.shape[:2]
        rois = self._cfg.rois

        dialog_roi = crop_roi(frame_bgr, rois.get("box_revive_dialog", DEFAULT_REVIVE_DIALOG_ROI))
        title_roi = crop_roi(frame_bgr, rois.get("box_revive_title", DEFAULT_REVIVE_TITLE_ROI))
        confirm_roi = crop_roi(
            frame_bgr,
            rois.get("box_revive_confirm_button", DEFAULT_REVIVE_CONFIRM_BUTTON_ROI),
        )
        if dialog_roi.size == 0 or title_roi.size == 0 or confirm_roi.size == 0:
            return ReviveDialogResult()

        # 1. 中央白色弹窗主体校验（快速路径：非白色弹窗立即返回）
        dialog_gray = cv2.cvtColor(dialog_roi, cv2.COLOR_BGR2GRAY)
        dialog_white_ratio = float(
            np.count_nonzero(dialog_gray >= self._cfg.revive_dialog_white_gray_min)
        ) / float(dialog_gray.size)
        if dialog_white_ratio < self._cfg.revive_dialog_min_white_ratio:
            return ReviveDialogResult(dialog_white_ratio=dialog_white_ratio)

        # 2. 右下角单“确认”深色胶囊按钮校验，并确认左下对称区不是深色按钮
        confirm_gray = cv2.cvtColor(confirm_roi, cv2.COLOR_BGR2GRAY)
        confirm_dark_ratio = float(
            np.count_nonzero(confirm_gray <= self._cfg.revive_button_dark_gray_max)
        ) / float(confirm_gray.size)
        if confirm_dark_ratio < self._cfg.revive_button_min_dark_ratio:
            return ReviveDialogResult(
                has_revive_dialog=False,
                dialog_white_ratio=dialog_white_ratio,
                confirm_dark_ratio=confirm_dark_ratio,
            )

        left_empty_roi = crop_roi(frame_bgr, _REVIVE_LEFT_EMPTY_ROI)
        if left_empty_roi.size > 0:
            left_gray = cv2.cvtColor(left_empty_roi, cv2.COLOR_BGR2GRAY)
            left_dark_ratio = float(
                np.count_nonzero(left_gray <= self._cfg.revive_button_dark_gray_max)
            ) / float(left_gray.size)
            if left_dark_ratio > 0.25:
                return ReviveDialogResult(
                    has_revive_dialog=False,
                    dialog_white_ratio=dialog_white_ratio,
                    confirm_dark_ratio=confirm_dark_ratio,
                )

        # 3. 校验“确认”按钮内存在白色文字，并匹配左上角“选择复苏物品”标题模板
        confirm_inner = self._crop_button_inner(confirm_roi)
        confirm_white = (
            float(
                cv2.countNonZero(
                    cv2.inRange(confirm_inner, self._cfg.revive_text_white_bgr_min, _WHITE_BGR_MAX)
                )
            )
            / float(confirm_inner.size)
            if confirm_inner.size > 0
            else 0.0
        )
        _, title_score = self._match_title_text(title_roi, fh)

        ok = (
            confirm_white >= self._cfg.revive_text_min_white_ratio
            and title_score >= self._cfg.revive_title_template_threshold
        )
        return ReviveDialogResult(
            has_revive_dialog=ok,
            dialog_white_ratio=dialog_white_ratio,
            confirm_dark_ratio=confirm_dark_ratio,
            title_score=title_score,
        )
