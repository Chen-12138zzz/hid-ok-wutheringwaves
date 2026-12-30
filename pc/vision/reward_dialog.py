"""战后误触“领取奖励”确认弹窗纯 OpenCV 识别器。

判定流程（同时适配 1080p 与 720p，零重型 OCR）：
1. 校验中央白色弹窗卡片（box_reward_dialog）高亮白像素占比（非白色弹窗快速短路，兼容有无双倍奖励金条）；
2. 校验左按钮“取消”（box_reward_cancel_button）与右按钮“确认”（box_confirm_button）均为深色胶囊按钮且内含白色文字；
3. 在左上角标题搜索区（box_reward_title）对深色文字执行 1080p 基准缩放的“领取奖励”
   二值模板匹配，与“确认离开 / 重新挑战”及“选择复苏物品”等弹窗严格隔离。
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

DEFAULT_REWARD_DIALOG_ROI = (0.2188, 0.2934, 0.7744, 0.7066)
DEFAULT_REWARD_TITLE_ROI = (0.2260, 0.3020, 0.3450, 0.3550)
DEFAULT_REWARD_CANCEL_BUTTON_ROI = (0.2451, 0.6042, 0.4258, 0.6510)
DEFAULT_REWARD_CONFIRM_BUTTON_ROI = (0.5664, 0.6042, 0.7471, 0.6510)


@dataclass(frozen=True)
class RewardDialogResult:
    """“领取奖励”误触确认弹窗单帧识别结果。"""

    has_reward_dialog: bool = False
    dialog_white_ratio: float = 0.0
    cancel_dark_ratio: float = 0.0
    confirm_dark_ratio: float = 0.0
    title_score: float = 0.0


class RewardDialogDetector:
    """纯 OpenCV “领取奖励”确认弹窗检测器。"""

    def __init__(
        self,
        config: VisionConfig,
        templates_dir: Union[str, Path] = DEFAULT_TEMPLATES_DIR,
    ) -> None:
        self._cfg = config
        self._templates_dir = Path(templates_dir)
        self._base_template: Optional[np.ndarray] = self._load_template(
            "reward_title_zh_cn.png"
        )
        self._scaled_cache: Dict[int, Optional[np.ndarray]] = {}

    def _load_template(self, filename: str) -> Optional[np.ndarray]:
        path = self._templates_dir / filename
        if not path.exists():
            logger.debug("未找到领取奖励标题模板文件（将无法匹配标题）: %s", path)
            return None
        img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if img is None or img.size == 0:
            logger.warning("无法读取领取奖励标题模板文件: %s", path)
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

    def _button_white_ratio(self, btn_bgr: np.ndarray) -> float:
        inner = self._crop_button_inner(btn_bgr)
        if inner.size == 0:
            return 0.0
        mask = cv2.inRange(inner, self._cfg.reward_text_white_bgr_min, _WHITE_BGR_MAX)
        return float(cv2.countNonZero(mask)) / float(mask.size)

    def _match_title_text(self, title_roi_bgr: np.ndarray, frame_h: int) -> Tuple[float, float]:
        """返回 (标题区深色文字占比, “领取奖励”模板匹配得分)。"""
        if title_roi_bgr.size == 0:
            return 0.0, 0.0

        gray = cv2.cvtColor(title_roi_bgr, cv2.COLOR_BGR2GRAY)
        text_bin = (gray <= self._cfg.reward_title_dark_gray_max).astype(np.uint8) * 255
        nz = cv2.countNonZero(text_bin)
        dark_ratio = float(nz) / float(text_bin.size)

        tmpl = self._get_scaled_template(frame_h)
        if tmpl is None:
            return dark_ratio, 0.0

        sh, sw = text_bin.shape[:2]
        th, tw = tmpl.shape[:2]
        if sh < th or sw < tw or nz < 16 or nz >= (text_bin.size - 8):
            return dark_ratio, 0.0

        res = cv2.matchTemplate(text_bin, tmpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(res)
        if not np.isfinite(max_val):
            return dark_ratio, 0.0
        return dark_ratio, float(max_val)

    def detect(self, frame_bgr: np.ndarray) -> RewardDialogResult:
        """检测画面中央是否存在“领取奖励”确认弹窗。"""
        fh, _ = frame_bgr.shape[:2]
        rois = self._cfg.rois

        dialog_roi = crop_roi(frame_bgr, rois.get("box_reward_dialog", DEFAULT_REWARD_DIALOG_ROI))
        title_roi = crop_roi(frame_bgr, rois.get("box_reward_title", DEFAULT_REWARD_TITLE_ROI))
        cancel_roi = crop_roi(
            frame_bgr,
            rois.get("box_reward_cancel_button", DEFAULT_REWARD_CANCEL_BUTTON_ROI),
        )
        confirm_roi = crop_roi(
            frame_bgr,
            rois.get("box_confirm_button", DEFAULT_REWARD_CONFIRM_BUTTON_ROI),
        )
        if (
            dialog_roi.size == 0
            or title_roi.size == 0
            or cancel_roi.size == 0
            or confirm_roi.size == 0
        ):
            return RewardDialogResult()

        # 1. 中央白色弹窗主体校验（快速路径：非白色弹窗立即返回）
        dialog_gray = cv2.cvtColor(dialog_roi, cv2.COLOR_BGR2GRAY)
        dialog_white_ratio = float(
            np.count_nonzero(dialog_gray >= self._cfg.reward_dialog_white_gray_min)
        ) / float(dialog_gray.size)
        if dialog_white_ratio < self._cfg.reward_dialog_min_white_ratio:
            return RewardDialogResult(dialog_white_ratio=dialog_white_ratio)

        # 2. 左右双深色胶囊按钮校验（取消 / 确认）
        cancel_gray = cv2.cvtColor(cancel_roi, cv2.COLOR_BGR2GRAY)
        confirm_gray = cv2.cvtColor(confirm_roi, cv2.COLOR_BGR2GRAY)
        cancel_dark_ratio = float(
            np.count_nonzero(cancel_gray <= self._cfg.reward_button_dark_gray_max)
        ) / float(cancel_gray.size)
        confirm_dark_ratio = float(
            np.count_nonzero(confirm_gray <= self._cfg.reward_button_dark_gray_max)
        ) / float(confirm_gray.size)

        if (
            cancel_dark_ratio < self._cfg.reward_button_min_dark_ratio
            or confirm_dark_ratio < self._cfg.reward_button_min_dark_ratio
        ):
            return RewardDialogResult(
                has_reward_dialog=False,
                dialog_white_ratio=dialog_white_ratio,
                cancel_dark_ratio=cancel_dark_ratio,
                confirm_dark_ratio=confirm_dark_ratio,
            )

        # 3. 校验左右按钮内均含白色文字，并在左上角匹配“领取奖励”标题模板
        cancel_white = self._button_white_ratio(cancel_roi)
        confirm_white = self._button_white_ratio(confirm_roi)
        _, title_score = self._match_title_text(title_roi, fh)

        min_white = self._cfg.reward_text_min_white_ratio
        ok = (
            cancel_white >= min_white
            and confirm_white >= (min_white * 0.5)
            and title_score >= self._cfg.reward_title_template_threshold
        )
        return RewardDialogResult(
            has_reward_dialog=ok,
            dialog_white_ratio=dialog_white_ratio,
            cancel_dark_ratio=cancel_dark_ratio,
            confirm_dark_ratio=confirm_dark_ratio,
            title_score=title_score,
        )
