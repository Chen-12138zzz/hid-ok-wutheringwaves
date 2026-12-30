"""战后声骸吸收提示识别器（纯 OpenCV 轻量模板匹配，零重型 OCR）。

判定流程见 PLAN.md 第 5.2(7) 节：
1. 在 box_f_search 内匹配二值化 F 图标模板（1080p 基准，720p 自动按 0.6667 缩放）；
2. 对命中 F 框执行高亮白像素（R/G/B >= 235）占比 > 0.50 校验，过滤淡入未激活态；
3. 检测 F 右侧 +3.0*f_w 处的 NPC 对话三点图标，命中则拒判防误触；
4. 在 F 右侧动态偏移区匹配简体中文“吸收”二值模板，并判定多行列表偏位（absorb_need_scroll）。
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Dict, Optional, Tuple, Union

import cv2
import numpy as np

from pc.capture.window_utils import norm_to_pixel_box

from .config import DEFAULT_TEMPLATES_DIR, VisionConfig

logger = logging.getLogger(__name__)

_WHITE_BGR_MAX = np.array([255, 255, 255], dtype=np.uint8)
_TEXT_WHITE_BGR_MIN = np.array([210, 210, 210], dtype=np.uint8)
# 将像素三通道最小值 min(B,G,R) 从 [125, 235] 线性映射到 [0, 255]，兼顾第二行略暗非选中文字、720p 细笔画抗锯齿与彩色背景抑制
_SOFT_WHITE_LUT = np.clip(
    (np.arange(256, dtype=np.float32) - 125.0) * (255.0 / 110.0),
    0.0,
    255.0,
).astype(np.uint8)


@dataclass(frozen=True)
class EchoAbsorbResult:
    """战后声骸吸收提示单帧识别结果。"""

    has_pickup_f: bool = False
    has_absorb_prompt: bool = False
    absorb_need_scroll: bool = False
    f_score: float = 0.0
    f_white_ratio: float = 0.0
    f_box_px: Optional[Tuple[int, int, int, int]] = None
    dialog_3_dots_score: float = 0.0
    absorb_score: float = 0.0
    absorb_box_px: Optional[Tuple[int, int, int, int]] = None


class EchoAbsorbDetector:
    """纯 OpenCV F 键与“吸收”文案识别器，按帧高自动缓存缩放后模板。"""

    def __init__(
        self,
        config: VisionConfig,
        templates_dir: Union[str, Path] = DEFAULT_TEMPLATES_DIR,
    ) -> None:
        self._cfg = config
        self._templates_dir = Path(templates_dir)
        self._base_templates: Dict[str, Optional[np.ndarray]] = {
            "f_key": self._load_binary_template("f_key.png"),
            "absorb_zh_cn": self._load_binary_template("absorb_zh_cn.png"),
            "dialog_3_dots": self._load_binary_template("dialog_3_dots.png"),
        }
        self._scaled_cache: Dict[Tuple[str, int, bool], Optional[np.ndarray]] = {}

    def _load_binary_template(self, filename: str) -> Optional[np.ndarray]:
        path = self._templates_dir / filename
        if not path.exists():
            logger.warning("缺少声骸吸收模板文件: %s", path)
            return None
        img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if img is None or img.size == 0:
            logger.warning("无法读取声骸吸收模板文件: %s", path)
            return None
        _, binary = cv2.threshold(img, 127, 255, cv2.THRESH_BINARY)
        return binary

    def _get_scaled_template(
        self,
        name: str,
        frame_h: int,
        *,
        binary: bool = True,
    ) -> Optional[np.ndarray]:
        key = (name, frame_h, binary)
        if key in self._scaled_cache:
            return self._scaled_cache[key]

        base = self._base_templates.get(name)
        if base is None:
            self._scaled_cache[key] = None
            return None

        scale = float(frame_h) / 1080.0
        if abs(scale - 1.0) <= 0.01:
            scaled = base
        else:
            new_w = max(4, int(round(base.shape[1] * scale)))
            new_h = max(4, int(round(base.shape[0] * scale)))
            interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
            resized = cv2.resize(base, (new_w, new_h), interpolation=interp)
            if binary:
                _, scaled = cv2.threshold(resized, 100, 255, cv2.THRESH_BINARY)
            else:
                scaled = resized

        self._scaled_cache[key] = scaled
        return scaled

    @staticmethod
    def _match_binary(
        search_bin: np.ndarray,
        tmpl_bin: Optional[np.ndarray],
    ) -> Tuple[float, Tuple[int, int]]:
        if tmpl_bin is None or search_bin.size == 0:
            return 0.0, (0, 0)
        sh, sw = search_bin.shape[:2]
        th, tw = tmpl_bin.shape[:2]
        if sh < th or sw < tw:
            return 0.0, (0, 0)
        # 快速路径：搜索区无高亮像素或全白无方差时直接跳过
        nz = cv2.countNonZero(search_bin)
        if nz < 5 or nz >= (sh * sw - 2):
            return 0.0, (0, 0)

        res = cv2.matchTemplate(search_bin, tmpl_bin, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if not np.isfinite(max_val):
            return 0.0, (0, 0)
        return float(max_val), (int(max_loc[0]), int(max_loc[1]))

    @staticmethod
    def _match_soft_white(
        search_bgr: np.ndarray,
        tmpl: Optional[np.ndarray],
    ) -> Tuple[float, Tuple[int, int]]:
        """在软白度通道上匹配文字模板，兼容非选中第二行略暗文字与 720p 抗锯齿细笔画。"""
        if tmpl is None or search_bgr.size == 0:
            return 0.0, (0, 0)
        sh, sw = search_bgr.shape[:2]
        th, tw = tmpl.shape[:2]
        if sh < th or sw < tw:
            return 0.0, (0, 0)

        min_ch = search_bgr.min(axis=2)
        soft = cv2.LUT(min_ch, _SOFT_WHITE_LUT)
        soft_max = int(soft.max())
        soft_min = int(soft.min())
        if soft_max < 150 or (soft_max - soft_min) < 40:
            return 0.0, (0, 0)

        res = cv2.matchTemplate(soft, tmpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if not np.isfinite(max_val):
            return 0.0, (0, 0)

        rx, ry = int(max_loc[0]), int(max_loc[1])
        patch = soft[ry : ry + th, rx : rx + tw]
        if patch.size == 0 or int(patch.max()) < 150 or float(patch.std()) < 18.0:
            return 0.0, (rx, ry)
        return float(max_val), (rx, ry)

    def detect(self, frame_bgr: np.ndarray) -> EchoAbsorbResult:
        """在完整 BGR 帧中检测 F 图标与右侧“吸收”文案提示。"""
        fh, fw = frame_bgr.shape[:2]
        f_search_norm = self._cfg.rois.get("box_f_search")
        if f_search_norm is None:
            return EchoAbsorbResult()

        sx1, sy1, sx2, sy2 = norm_to_pixel_box(f_search_norm, fw, fh)
        search_roi = frame_bgr[sy1:sy2, sx1:sx2]
        if search_roi.size == 0:
            return EchoAbsorbResult()

        f_bin = cv2.inRange(search_roi, self._cfg.f_white_bgr_min, _WHITE_BGR_MAX)
        f_tmpl = self._get_scaled_template("f_key", fh)
        f_score, (fx_rel, fy_rel) = self._match_binary(f_bin, f_tmpl)

        if f_tmpl is None or f_score < self._cfg.f_template_threshold:
            return EchoAbsorbResult(f_score=f_score)

        th, tw = f_tmpl.shape[:2]
        fx1 = sx1 + fx_rel
        fy1 = sy1 + fy_rel
        fx2 = min(fw, fx1 + tw)
        fy2 = min(fh, fy1 + th)

        f_patch_bin = f_bin[fy_rel : fy_rel + (fy2 - fy1), fx_rel : fx_rel + (fx2 - fx1)]
        f_white_ratio = (
            float(cv2.countNonZero(f_patch_bin)) / float(f_patch_bin.size)
            if f_patch_bin.size > 0
            else 0.0
        )

        # 过滤淡入半透明态（< 0.50）与全白闪屏（> 0.96）
        if not (self._cfg.f_min_white_ratio < f_white_ratio < 0.96):
            return EchoAbsorbResult(
                has_pickup_f=False,
                f_score=f_score,
                f_white_ratio=f_white_ratio,
                f_box_px=(fx1, fy1, fx2, fy2),
            )

        f_w = float(fx2 - fx1)
        f_h = float(fy2 - fy1)
        f_box = (fx1, fy1, fx2, fy2)

        # 以检出 F 框为锚点，在其右侧动态搜索区（覆盖首行与第二选项行）匹配“吸收”模板
        tx1 = max(0, min(fw, int(round(fx1 + self._cfg.absorb_text_offset_x_mul * f_w))))
        ty1 = max(0, min(fh, int(round(fy1 + self._cfg.absorb_text_offset_y_mul * f_h))))
        tx2 = max(0, min(fw, int(round(tx1 + self._cfg.absorb_text_width_mul * f_w))))
        ty2 = max(0, min(fh, int(round(ty1 + self._cfg.absorb_text_height_mul * f_h))))

        def _check_dialog_3_dots(row_y1: int, row_y2: int) -> float:
            dots_tmpl = self._get_scaled_template("dialog_3_dots", fh, binary=True)
            if dots_tmpl is None:
                return 0.0
            dx1 = max(0, min(fw, int(round(fx1 + 2.2 * f_w))))
            dx2 = max(0, min(fw, int(round(fx1 + 5.2 * f_w))))
            dy1 = max(0, min(fh, row_y1))
            dy2 = max(0, min(fh, row_y2))
            if dx2 <= dx1 or dy2 <= dy1:
                return 0.0
            dots_bin = cv2.inRange(
                frame_bgr[dy1:dy2, dx1:dx2], _TEXT_WHITE_BGR_MIN, _WHITE_BGR_MAX
            )
            score, _ = self._match_binary(dots_bin, dots_tmpl)
            return score

        if tx2 <= tx1 or ty2 <= ty1:
            dialog_score = _check_dialog_3_dots(
                int(round(fy1 - 0.5 * f_h)),
                int(round(fy2 + 0.5 * f_h)),
            )
            return EchoAbsorbResult(
                has_pickup_f=True,
                f_score=f_score,
                f_white_ratio=f_white_ratio,
                f_box_px=f_box,
                dialog_3_dots_score=dialog_score,
            )

        text_roi = frame_bgr[ty1:ty2, tx1:tx2]
        absorb_tmpl = self._get_scaled_template("absorb_zh_cn", fh, binary=False)
        absorb_score, (ax_rel, ay_rel) = self._match_soft_white(text_roi, absorb_tmpl)

        if absorb_tmpl is None or absorb_score < self._cfg.absorb_template_threshold:
            dialog_score = _check_dialog_3_dots(
                int(round(fy1 - 0.5 * f_h)),
                int(round(fy2 + 0.5 * f_h)),
            )
            return EchoAbsorbResult(
                has_pickup_f=True,
                has_absorb_prompt=False,
                f_score=f_score,
                f_white_ratio=f_white_ratio,
                f_box_px=f_box,
                dialog_3_dots_score=dialog_score,
                absorb_score=absorb_score,
            )

        ah, aw = absorb_tmpl.shape[:2]
        ax1 = tx1 + ax_rel
        ay1 = ty1 + ay_rel
        ax2 = min(fw, ax1 + aw)
        ay2 = min(fh, ay1 + ah)

        # 防误触：仅校验与命中“吸收”文案同一行的左侧 NPC 对话三点图标，避免首行 NPC 误拒第二行“吸收”
        ay_mid = 0.5 * float(ay1 + ay2)
        dialog_score = _check_dialog_3_dots(
            int(round(ay_mid - 1.1 * f_h)),
            int(round(ay_mid + 1.1 * f_h)),
        )
        if dialog_score >= self._cfg.dialog_3_dots_threshold:
            return EchoAbsorbResult(
                has_pickup_f=True,
                has_absorb_prompt=False,
                absorb_need_scroll=False,
                f_score=f_score,
                f_white_ratio=f_white_ratio,
                f_box_px=f_box,
                dialog_3_dots_score=dialog_score,
                absorb_score=absorb_score,
            )

        # 若“吸收”文字顶边位于当前高亮 F 框底边下方，判定位于第二行/下方选项，需先滚轮下滚选中
        need_scroll = ay1 > fy2

        return EchoAbsorbResult(
            has_pickup_f=True,
            has_absorb_prompt=True,
            absorb_need_scroll=need_scroll,
            f_score=f_score,
            f_white_ratio=f_white_ratio,
            f_box_px=f_box,
            dialog_3_dots_score=dialog_score,
            absorb_score=absorb_score,
            absorb_box_px=(ax1, ay1, ax2, ay2),
        )
