"""副本 Esc “确认离开 / 重新挑战”弹窗纯 OpenCV 识别器。

判定流程（同时适配 1080p 与 720p，零重型 OCR）：
1. 校验中央白色弹窗卡片（box_retry_dialog）高亮白像素占比；
2. 校验左按钮（box_retry_button）与右按钮（box_confirm_button）均为深色胶囊按钮且内含白色文字；
3. 在左按钮内部使用 1080p 基准缩放的“重新挑战”二值模板匹配，区分“重新挑战”与普通“取消”弹窗，防误点“确认”离本。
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

DEFAULT_RETRY_DIALOG_ROI = (0.2188, 0.2934, 0.7744, 0.7066)
DEFAULT_RETRY_BUTTON_ROI = (0.2451, 0.6042, 0.4258, 0.6510)
DEFAULT_CONFIRM_BUTTON_ROI = (0.5664, 0.6042, 0.7471, 0.6510)


@dataclass(frozen=True)
class RetryDialogResult:
    """副本“确认离开 / 重新挑战”弹窗单帧识别结果。"""

    has_retry_dialog: bool = False
    dialog_white_ratio: float = 0.0
    left_dark_ratio: float = 0.0
    right_dark_ratio: float = 0.0
    text_score: float = 0.0


class RetryDialogDetector:
    """纯 OpenCV 副本“重新挑战”弹窗检测器。"""

    def __init__(
        self,
        config: VisionConfig,
        templates_dir: Union[str, Path] = DEFAULT_TEMPLATES_DIR,
    ) -> None:
        self._cfg = config
        self._templates_dir = Path(templates_dir)
        self._base_template: Optional[np.ndarray] = self._load_template(
            "retry_challenge_zh_cn.png"
        )
        self._scaled_cache: Dict[int, Optional[np.ndarray]] = {}

    def _load_template(self, filename: str) -> Optional[np.ndarray]:
        path = self._templates_dir / filename
        if not path.exists():
            logger.debug("未找到重新挑战文字模板文件（将回退为结构特征判定）: %s", path)
            return None
        img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if img is None or img.size == 0:
            logger.warning("无法读取重新挑战文字模板文件: %s", path)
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

    def _match_retry_text(self, left_btn_bgr: np.ndarray, frame_h: int) -> Tuple[float, float]:
        """返回 (左按钮内白字占比, “重新挑战”模板匹配得分)。"""
        inner = self._crop_button_inner(left_btn_bgr)
        if inner.size == 0:
            return 0.0, 0.0

        text_bin = cv2.inRange(inner, self._cfg.retry_text_white_bgr_min, _WHITE_BGR_MAX)
        nz = cv2.countNonZero(text_bin)
        white_ratio = float(nz) / float(text_bin.size)

        tmpl = self._get_scaled_template(frame_h)
        if tmpl is None:
            return white_ratio, 1.0 if white_ratio >= self._cfg.retry_text_min_white_ratio else 0.0

        sh, sw = text_bin.shape[:2]
        th, tw = tmpl.shape[:2]
        if sh < th or sw < tw or nz < 8 or nz >= (text_bin.size - 4):
            return white_ratio, 0.0

        res = cv2.matchTemplate(text_bin, tmpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(res)
        if not np.isfinite(max_val):
            return white_ratio, 0.0
        return white_ratio, float(max_val)

    def detect(self, frame_bgr: np.ndarray) -> RetryDialogResult:
        """检测画面中央是否存在副本 Esc 弹出的“确认离开 / 重新挑战”弹窗。"""
        fh, _ = frame_bgr.shape[:2]
        rois = self._cfg.rois

        dialog_roi = crop_roi(frame_bgr, rois.get("box_retry_dialog", DEFAULT_RETRY_DIALOG_ROI))
        left_roi = crop_roi(frame_bgr, rois.get("box_retry_button", DEFAULT_RETRY_BUTTON_ROI))
        right_roi = crop_roi(frame_bgr, rois.get("box_confirm_button", DEFAULT_CONFIRM_BUTTON_ROI))
        if dialog_roi.size == 0 or left_roi.size == 0 or right_roi.size == 0:
            return RetryDialogResult()

        # 1. 中央白色弹窗主体校验（快速路径：非白色弹窗立即返回）
        dialog_gray = cv2.cvtColor(dialog_roi, cv2.COLOR_BGR2GRAY)
        dialog_white_ratio = float(
            np.count_nonzero(dialog_gray >= self._cfg.retry_dialog_white_gray_min)
        ) / float(dialog_gray.size)
        if dialog_white_ratio < self._cfg.retry_dialog_min_white_ratio:
            return RetryDialogResult(dialog_white_ratio=dialog_white_ratio)

        # 2. 左右双深色胶囊按钮校验（防止误认单按钮提示或普通界面）
        left_gray = cv2.cvtColor(left_roi, cv2.COLOR_BGR2GRAY)
        right_gray = cv2.cvtColor(right_roi, cv2.COLOR_BGR2GRAY)
        left_dark_ratio = float(
            np.count_nonzero(left_gray <= self._cfg.retry_button_dark_gray_max)
        ) / float(left_gray.size)
        right_dark_ratio = float(
            np.count_nonzero(right_gray <= self._cfg.retry_button_dark_gray_max)
        ) / float(right_gray.size)

        if (
            left_dark_ratio < self._cfg.retry_button_min_dark_ratio
            or right_dark_ratio < self._cfg.retry_button_min_dark_ratio
        ):
            return RetryDialogResult(
                has_retry_dialog=False,
                dialog_white_ratio=dialog_white_ratio,
                left_dark_ratio=left_dark_ratio,
                right_dark_ratio=right_dark_ratio,
            )

        # 3. 校验右按钮存在白色文字，并对左按钮执行“重新挑战”模板匹配
        right_inner = self._crop_button_inner(right_roi)
        right_white = (
            float(
                cv2.countNonZero(
                    cv2.inRange(right_inner, self._cfg.retry_text_white_bgr_min, _WHITE_BGR_MAX)
                )
            )
            / float(right_inner.size)
            if right_inner.size > 0
            else 0.0
        )
        left_text_white, text_score = self._match_retry_text(left_roi, fh)

        ok = (
            left_text_white >= self._cfg.retry_text_min_white_ratio
            and right_white >= (self._cfg.retry_text_min_white_ratio * 0.5)
            and text_score >= self._cfg.retry_text_template_threshold
        )
        return RetryDialogResult(
            has_retry_dialog=ok,
            dialog_white_ratio=dialog_white_ratio,
            left_dark_ratio=left_dark_ratio,
            right_dark_ratio=right_dark_ratio,
            text_score=text_score,
        )
