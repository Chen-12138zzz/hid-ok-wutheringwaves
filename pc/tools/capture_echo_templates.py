"""实机一键提取声骸吸收二值模板工具（f_key.png 与 absorb_zh_cn.png）。

用法（在游戏内走到掉落声骸旁、画面出现单行“F 吸收”提示后执行）：
    # 1. 直接抓取当前鸣潮窗口（或双屏指定 --monitor 0）
    python -m pc.tools.capture_echo_templates
    python -m pc.tools.capture_echo_templates --monitor 0

    # 2. 或从已保存的本地截图提取
    python -m pc.tools.capture_echo_templates --image captures/dryrun_1920x1080_xxx.png
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import List, Optional

import cv2
import numpy as np

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pc.capture import create_capturer, crop_roi, enable_dpi_awareness  # noqa: E402
from pc.safety import DEFAULT_GAME_PROCESS  # noqa: E402
from pc.vision import (  # noqa: E402
    DEFAULT_ROI_YAML,
    DEFAULT_TEMPLATES_DIR,
    EchoAbsorbDetector,
    VisionConfig,
)

_WHITE_MAX = np.array([255, 255, 255], dtype=np.uint8)
_TEXT_WHITE_MIN = np.array([210, 210, 210], dtype=np.uint8)


def _normalize_to_1080p_binary(mask: np.ndarray, frame_h: int) -> np.ndarray:
    """将任意 16:9 分辨率下提取的二值模板统一归一化到 1080p 基准尺寸。"""
    scale = 1080.0 / float(frame_h)
    if abs(scale - 1.0) > 0.01:
        nw = max(4, int(round(mask.shape[1] * scale)))
        nh = max(4, int(round(mask.shape[0] * scale)))
        mask = cv2.resize(mask, (nw, nh), interpolation=cv2.INTER_LINEAR)
    _, binary = cv2.threshold(mask, 127, 255, cv2.THRESH_BINARY)
    return binary


def _trim_binary_bbox(mask: np.ndarray, pad: int = 2) -> np.ndarray:
    ys, xs = np.where(mask > 0)
    if ys.size == 0:
        return mask
    y1 = max(0, int(ys.min()) - pad)
    y2 = min(mask.shape[0], int(ys.max()) + pad + 1)
    x1 = max(0, int(xs.min()) - pad)
    x2 = min(mask.shape[1], int(xs.max()) + pad + 1)
    return mask[y1:y2, x1:x2]


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="从鸣潮实机画面一键提取 F 与“吸收”二值模板")
    parser.add_argument("--image", type=Path, default=None, help="本地游戏截图路径")
    parser.add_argument("--monitor", type=int, default=None, help="整屏采集显示器编号（0=主屏）")
    parser.add_argument("--backend", choices=("auto", "dxgi", "wgc"), default="auto")
    parser.add_argument("--process", type=str, default=DEFAULT_GAME_PROCESS)
    parser.add_argument("--roi-config", type=Path, default=DEFAULT_ROI_YAML)
    parser.add_argument("--templates-dir", type=Path, default=DEFAULT_TEMPLATES_DIR)
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    enable_dpi_awareness()
    cfg = VisionConfig.from_yaml(args.roi_config)

    if args.image is not None:
        frame = cv2.imread(str(args.image), cv2.IMREAD_COLOR)
        if frame is None:
            print(f"[错误] 无法读取图片: {args.image}")
            return 1
    else:
        capturer = create_capturer(
            backend=args.backend,
            allowed_processes=[p.strip() for p in args.process.split(",") if p.strip()],
            capture_monitor_index=args.monitor,
        )
        with capturer:
            frame = None
            for _ in range(20):
                frame = capturer.grab()
                if frame is not None:
                    break
        if frame is None:
            print("[错误] 未采集到有效 16:9 游戏画面，请确认游戏窗口可见或指定 --monitor 0。")
            return 1

    fh, fw = frame.shape[:2]
    print(f"已获取画面: {fw}x{fh}")

    # 1. 提取 F 图标模板
    f_roi = crop_roi(frame, cfg.rois["box_pickup_f"])
    f_mask = cv2.inRange(f_roi, cfg.f_white_bgr_min, _WHITE_MAX)
    f_ratio = float(cv2.countNonZero(f_mask)) / float(max(1, f_mask.size))
    print(f"box_pickup_f 尺寸={f_roi.shape[1]}x{f_roi.shape[0]}, 高亮白占比={f_ratio:.3f}")
    if f_ratio < 0.25:
        print("[警告] box_pickup_f 内高亮白像素偏低，可能未对齐或当前未显示 F 提示，请先用 calibrate_roi 复核 box_pickup_f。")

    # 2. 提取“吸收”文字模板
    abs_roi = crop_roi(frame, cfg.rois["box_absorb_text"])
    abs_mask_raw = cv2.inRange(abs_roi, _TEXT_WHITE_MIN, _WHITE_MAX)
    abs_mask = _trim_binary_bbox(abs_mask_raw, pad=2)
    abs_nz = cv2.countNonZero(abs_mask)
    print(f"box_absorb_text 裁剪尺寸={abs_mask.shape[1]}x{abs_mask.shape[0]}, 白像素数={abs_nz}")
    if abs_nz < 15:
        print("[警告] box_absorb_text 内几乎没有白色文字像素，请先用 calibrate_roi 复核 box_absorb_text。")

    args.templates_dir.mkdir(parents=True, exist_ok=True)
    f_out = args.templates_dir / "f_key.png"
    abs_out = args.templates_dir / "absorb_zh_cn.png"
    cv2.imwrite(str(f_out), _normalize_to_1080p_binary(f_mask, fh))
    cv2.imwrite(str(abs_out), _normalize_to_1080p_binary(abs_mask, fh))
    print(f"已写入 1080p 基准模板: {f_out} | {abs_out}")

    # 3. 保存原始截图用于排查，并立即自检匹配得分
    cap_dir = _REPO_ROOT / "captures"
    cap_dir.mkdir(parents=True, exist_ok=True)
    debug_shot = cap_dir / f"echo_prompt_{fw}x{fh}.png"
    cv2.imwrite(str(debug_shot), frame)

    det = EchoAbsorbDetector(cfg, templates_dir=args.templates_dir)
    res = det.detect(frame)
    print(
        f"自检结果: has_pickup_f={res.has_pickup_f} (f_score={res.f_score:.3f}, w={res.f_white_ratio:.3f}) | "
        f"has_absorb_prompt={res.has_absorb_prompt} (absorb_score={res.absorb_score:.3f}, scroll={res.absorb_need_scroll}) | "
        f"3dots={res.dialog_3_dots_score:.3f}"
    )
    print(f"已保存排查截图: {debug_shot}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
