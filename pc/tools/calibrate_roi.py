"""第 2 阶段：1080p / 720p ROI 实时可视化校准、帧率测速与截图工具。

用法示例（在项目根目录执行）：
    # 1. 实时追踪鸣潮窗口（1080p / 720p，全屏 / 无边框 / 窗口均支持）
    python -m pc.tools.calibrate_roi

    # 2. 双屏场景或无游戏测试：采集指定显示器（0 为主屏，1 为副屏）
    python -m pc.tools.calibrate_roi --monitor 0

    # 3. 离线加载已保存的 1080p / 720p 游戏截图进行 ROI 微调
    python -m pc.tools.calibrate_roi --image captures/ww_1080p.png

    # 4. 无界面测速（验证 FPS >= 20 且无黑屏）
    python -m pc.tools.calibrate_roi --benchmark 5 --monitor 0
"""

from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime
import logging
from pathlib import Path
import sys
import time
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pc.capture import (  # noqa: E402
    create_capturer,
    enable_dpi_awareness,
    list_monitors,
    norm_to_pixel_box,
    pixel_to_norm_box,
)
from pc.safety import DEFAULT_GAME_PROCESS, ForegroundGuard  # noqa: E402

DEFAULT_ROI_PATH = _REPO_ROOT / "pc" / "config" / "roi_16_9.yaml"
DEFAULT_CAPTURE_DIR = _REPO_ROOT / "captures"

# 各类 ROI 的展示配色（BGR）
_ROI_COLORS: Dict[str, Tuple[int, int, int]] = {
    "char_1_key": (255, 220, 80),
    "char_2_key": (255, 190, 50),
    "char_3_key": (255, 160, 20),
    "box_resonance": (80, 230, 80),
    "box_echo": (80, 210, 255),
    "box_liberation": (80, 120, 255),
    "box_concerto": (255, 110, 220),
    "box_forte_full": (255, 255, 120),
    "box_target_std": (0, 215, 255),
    "box_target_scan": (0, 140, 200),
    "box_boss_hp": (70, 70, 255),
    "box_pickup_f": (120, 255, 180),
    "box_f_search": (80, 200, 140),
    "box_absorb_text": (255, 180, 120),
}


def load_roi_config(path: Path) -> dict:
    """读取 roi_16_9.yaml 完整配置字典。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if "rois" not in data or not isinstance(data["rois"], dict):
        raise ValueError(f"配置文件缺少 rois 字段: {path}")
    return data


def save_roi_config(path: Path, data: dict) -> None:
    """将校准后的 ROI 配置写回 YAML 文件（保持 key 顺序）。"""
    header = (
        "# 鸣潮 16:9 战斗 UI 归一化 ROI 坐标与视觉阈值配置\n"
        "# 由 pc/tools/calibrate_roi.py 校准保存\n\n"
    )
    dumped = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=None)
    path.write_text(header + dumped, encoding="utf-8")


def draw_rois_on_frame(
    frame: np.ndarray,
    rois: Dict[str, List[float]],
    selected_name: Optional[str] = None,
    drag_box_px: Optional[Tuple[int, int, int, int]] = None,
    status_lines: Optional[List[str]] = None,
) -> np.ndarray:
    """在 BGR 图像副本上绘制全部 ROI 框、选中高亮框与实时状态栏。"""
    canvas = frame.copy()
    h, w = canvas.shape[:2]

    for name, norm_box in rois.items():
        px1, py1, px2, py2 = norm_to_pixel_box(norm_box, w, h)
        is_sel = name == selected_name
        color = (0, 255, 255) if is_sel else _ROI_COLORS.get(name, (200, 200, 200))
        thickness = 3 if is_sel else 2
        cv2.rectangle(canvas, (px1, py1), (px2, py2), color, thickness)

        label = f"{name} ({px2 - px1}x{py2 - py1})" if is_sel else name
        text_y = max(18, py1 - 6)
        cv2.putText(
            canvas,
            label,
            (px1, text_y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5 if w >= 1600 else 0.42,
            (0, 0, 0),
            3,
            cv2.LINE_AA,
        )
        cv2.putText(
            canvas,
            label,
            (px1, text_y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5 if w >= 1600 else 0.42,
            color,
            1,
            cv2.LINE_AA,
        )

    if drag_box_px is not None:
        dx1, dy1, dx2, dy2 = drag_box_px
        cv2.rectangle(canvas, (dx1, dy1), (dx2, dy2), (255, 255, 255), 2)

    if status_lines:
        pad = 8
        line_h = 22
        box_h = pad * 2 + line_h * len(status_lines)
        box_w = min(w - 20, 760)
        overlay = canvas.copy()
        cv2.rectangle(overlay, (10, 10), (10 + box_w, 10 + box_h), (18, 18, 18), -1)
        cv2.addWeighted(overlay, 0.72, canvas, 0.28, 0.0, canvas)

        for idx, line in enumerate(status_lines):
            y = 10 + pad + 16 + idx * line_h
            color = (120, 255, 140) if "FG: OK" in line else (235, 235, 235)
            if "FG: BLOCKED" in line:
                color = (90, 110, 255)
            cv2.putText(
                canvas,
                line,
                (18, y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.52,
                color,
                1,
                cv2.LINE_AA,
            )

    return canvas


def run_benchmark(
    backend: str,
    allowed_processes: List[str],
    monitor_index: Optional[int],
    duration_s: float,
    target_fps: int,
) -> int:
    """无界面采集测速：统计实际 FPS、单帧耗时、分辨率与黑屏检测。"""
    capturer = create_capturer(
        backend=backend,
        allowed_processes=allowed_processes,
        target_fps=target_fps,
        capture_monitor_index=monitor_index,
    )
    print(
        f"开始采集测速: backend={capturer.backend_name}, duration={duration_s:.1f}s, "
        f"monitor={monitor_index}, processes={allowed_processes}"
    )

    frame_count = 0
    black_count = 0
    latencies_ms: List[float] = []
    last_shape: Optional[Tuple[int, int]] = None

    with capturer:
        start_ts = time.perf_counter()
        deadline = start_ts + duration_s
        min_interval = 1.0 / max(1, target_fps)

        while time.perf_counter() < deadline:
            t0 = time.perf_counter()
            frame = capturer.grab()
            dt_ms = (time.perf_counter() - t0) * 1000.0
            if frame is not None:
                frame_count += 1
                latencies_ms.append(dt_ms)
                last_shape = (frame.shape[1], frame.shape[0])
                if int(frame.max()) == 0:
                    black_count += 1
            elapsed_step = time.perf_counter() - t0
            if elapsed_step < min_interval:
                time.sleep(min_interval - elapsed_step)

        total_s = max(1e-6, time.perf_counter() - start_ts)

    if frame_count == 0:
        print("[失败] 未采集到有效 16:9 画面，请确认目标窗口可见且高度 >= 720。")
        return 1

    fps = frame_count / total_s
    avg_ms = sum(latencies_ms) / len(latencies_ms)
    max_ms = max(latencies_ms)
    print(
        f"测速完成: frames={frame_count}, fps={fps:.1f}, resolution={last_shape}, "
        f"grab_avg={avg_ms:.2f}ms, grab_max={max_ms:.2f}ms, black_frames={black_count}"
    )
    if fps >= 20.0 and black_count == 0:
        print("[通过] 采集帧率达到 >= 20 FPS 且无黑屏。")
        return 0
    print("[警告] 未完全满足 >= 20 FPS 且无黑屏标准，请检查采集后端或窗口模式。")
    return 2


def run_interactive_calibrator(
    roi_path: Path,
    backend: str,
    allowed_processes: List[str],
    monitor_index: Optional[int],
    image_path: Optional[Path],
    output_dir: Path,
    preview_scale: Optional[float],
    target_fps: int,
) -> int:
    """运行交互式 ROI 实时预览、鼠标框选校准与截图保存界面。"""
    enable_dpi_awareness()
    cfg_data = load_roi_config(roi_path)
    rois: Dict[str, List[float]] = {
        k: [float(x) for x in v] for k, v in cfg_data["rois"].items()
    }
    roi_names = list(rois.keys())
    selected_idx = 0

    guard = ForegroundGuard(allowed_processes=allowed_processes)

    static_frame: Optional[np.ndarray] = None
    capturer = None
    if image_path is not None:
        static_frame = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
        if static_frame is None:
            print(f"[错误] 无法读取图片: {image_path}")
            return 1
        print(f"已加载离线截图: {image_path} ({static_frame.shape[1]}x{static_frame.shape[0]})")
    else:
        capturer = create_capturer(
            backend=backend,
            allowed_processes=allowed_processes,
            target_fps=target_fps,
            capture_monitor_index=monitor_index,
        )
        capturer.start()

    window_name = "ok-ww ROI Calibrator (N/B:select Drag:edit W:save S:shot P:pause Q:quit)"
    cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)

    drag_state = {
        "dragging": False,
        "start_px": (0, 0),
        "curr_px": (0, 0),
        "scale": 1.0,
        "frame_wh": (1920, 1080),
        "dirty": False,
    }

    def _to_frame_xy(mx: int, my: int) -> Tuple[int, int]:
        scale = max(1e-4, float(drag_state["scale"]))
        fw, fh = drag_state["frame_wh"]
        fx = max(0, min(fw, int(round(mx / scale))))
        fy = max(0, min(fh, int(round(my / scale))))
        return fx, fy

    def _on_mouse(event: int, x: int, y: int, _flags: int, _param) -> None:
        nonlocal selected_idx
        if event == cv2.EVENT_LBUTTONDOWN:
            drag_state["dragging"] = True
            pt = _to_frame_xy(x, y)
            drag_state["start_px"] = pt
            drag_state["curr_px"] = pt
        elif event == cv2.EVENT_MOUSEMOVE and drag_state["dragging"]:
            drag_state["curr_px"] = _to_frame_xy(x, y)
        elif event == cv2.EVENT_LBUTTONUP and drag_state["dragging"]:
            drag_state["dragging"] = False
            end_pt = _to_frame_xy(x, y)
            x1, y1 = drag_state["start_px"]
            x2, y2 = end_pt
            if abs(x2 - x1) >= 4 and abs(y2 - y1) >= 4:
                fw, fh = drag_state["frame_wh"]
                name = roi_names[selected_idx]
                norm = list(pixel_to_norm_box((x1, y1, x2, y2), fw, fh, ndigits=4))
                rois[name] = norm
                drag_state["dirty"] = True
                print(f"[已更新] {name} = {norm} (px={(min(x1,x2), min(y1,y2), max(x1,x2), max(y1,y2))})")

    cv2.setMouseCallback(window_name, _on_mouse)

    paused = False
    frozen_frame: Optional[np.ndarray] = None
    ts_window: deque[float] = deque(maxlen=30)

    print("操作快捷键: [N/B] 切换 ROI | [鼠标拖拽] 重画选中 ROI | [P/空格] 冻结画面 | [W] 写入 YAML | [S] 保存截图 | [R] 重载 | [Q/Esc] 退出")

    try:
        while True:
            if static_frame is not None:
                frame = static_frame
            elif paused and frozen_frame is not None:
                frame = frozen_frame
            else:
                assert capturer is not None
                frame = capturer.grab()
                if frame is not None:
                    frozen_frame = frame
                    ts_window.append(time.perf_counter())

            if frame is None:
                placeholder = np.zeros((540, 960, 3), dtype=np.uint8)
                cv2.putText(
                    placeholder,
                    f"Waiting for 16:9 game window ({', '.join(allowed_processes)})...",
                    (36, 250),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.75,
                    (180, 220, 255),
                    2,
                    cv2.LINE_AA,
                )
                cv2.putText(
                    placeholder,
                    "Tip: Use --monitor 0 for full-screen preview or --image for offline PNG",
                    (36, 295),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (160, 160, 160),
                    1,
                    cv2.LINE_AA,
                )
                cv2.imshow(window_name, placeholder)
                key = cv2.waitKey(50) & 0xFF
                if key in (ord("q"), 27):
                    break
                continue

            fh, fw = frame.shape[:2]
            drag_state["frame_wh"] = (fw, fh)

            if len(ts_window) >= 2:
                fps = (len(ts_window) - 1) / max(1e-6, ts_window[-1] - ts_window[0])
            else:
                fps = 0.0

            fg_ok = guard.is_game_foreground()
            fg_proc = guard.last_info.process_name if guard.last_info else ""
            sel_name = roi_names[selected_idx]
            sel_norm = rois[sel_name]
            sel_px = norm_to_pixel_box(sel_norm, fw, fh)

            source_label = (
                "IMAGE"
                if static_frame is not None
                else f"{capturer.backend_name.upper()} ({'FULL' if capturer._last_is_fullscreen else 'WIN'})"
            )
            status_lines = [
                f"SRC: {source_label} | RES: {fw}x{fh} | FPS: {fps:.1f} | {'PAUSED' if paused else 'LIVE'} | {'UNSAVED*' if drag_state['dirty'] else 'SAVED'}",
                f"FG: {'OK' if fg_ok else 'BLOCKED'} (active={fg_proc or '<none>'})",
                f"ROI [{selected_idx + 1}/{len(roi_names)}]: {sel_name} = {sel_norm}  px={sel_px}",
                "Keys: [N/B] ROI | [Drag] Edit | [P] Freeze | [W] Save YAML | [S] Shot | [R] Reload | [Q] Quit",
            ]

            drag_box = None
            if drag_state["dragging"]:
                sx, sy = drag_state["start_px"]
                cx, cy = drag_state["curr_px"]
                drag_box = (min(sx, cx), min(sy, cy), max(sx, cx), max(sy, cy))

            rendered = draw_rois_on_frame(
                frame,
                rois=rois,
                selected_name=sel_name,
                drag_box_px=drag_box,
                status_lines=status_lines,
            )

            scale = preview_scale if preview_scale is not None else min(1.0, 1280.0 / float(fw))
            drag_state["scale"] = scale
            if scale < 0.999:
                disp = cv2.resize(
                    rendered,
                    (int(round(fw * scale)), int(round(fh * scale))),
                    interpolation=cv2.INTER_AREA,
                )
            else:
                disp = rendered

            cv2.imshow(window_name, disp)
            key = cv2.waitKey(16) & 0xFF
            if key == 255:
                continue
            if key in (ord("q"), 27):
                break
            if key in (ord("n"), 9):  # n / Tab
                selected_idx = (selected_idx + 1) % len(roi_names)
            elif key == ord("b"):
                selected_idx = (selected_idx - 1) % len(roi_names)
            elif key in (ord("p"), ord(" ")):
                paused = not paused
            elif key == ord("w"):
                cfg_data["rois"] = {k: list(v) for k, v in rois.items()}
                save_roi_config(roi_path, cfg_data)
                drag_state["dirty"] = False
                print(f"[已保存] ROI 配置已写入: {roi_path}")
            elif key == ord("r"):
                cfg_data = load_roi_config(roi_path)
                rois = {k: [float(x) for x in v] for k, v in cfg_data["rois"].items()}
                roi_names = list(rois.keys())
                selected_idx = min(selected_idx, len(roi_names) - 1)
                drag_state["dirty"] = False
                print(f"[已重载] 已从 {roi_path} 恢复 ROI 配置。")
            elif key == ord("s"):
                output_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                raw_out = output_dir / f"ww_{fw}x{fh}_{stamp}.png"
                ann_out = output_dir / f"ww_{fw}x{fh}_{stamp}_rois.png"
                cv2.imwrite(str(raw_out), frame)
                cv2.imwrite(str(ann_out), rendered)
                print(f"[已截图] 原始图: {raw_out} | 标注图: {ann_out}")
    finally:
        cv2.destroyAllWindows()
        if capturer is not None:
            capturer.stop()

    return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="ok-ww 第 2 阶段：1080p / 720p 画面采集验证与 ROI 实时校准工具"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_ROI_PATH,
        help="roi_16_9.yaml 配置文件路径",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "dxgi", "wgc"),
        default="auto",
        help="画面采集后端（默认: auto，优先 DXGI）",
    )
    parser.add_argument(
        "--process",
        type=str,
        default=DEFAULT_GAME_PROCESS,
        help=f"目标游戏进程名，逗号分隔（默认: {DEFAULT_GAME_PROCESS}）",
    )
    parser.add_argument(
        "--monitor",
        type=int,
        default=None,
        help="直接采集指定编号显示器（0=主屏, 1=副屏），用于无游戏或双屏预览",
    )
    parser.add_argument(
        "--image",
        type=Path,
        default=None,
        help="离线加载本地 PNG/JPG 游戏截图进行 ROI 校准",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_CAPTURE_DIR,
        help="按 S 保存截图的输出目录（默认: captures/）",
    )
    parser.add_argument(
        "--preview-scale",
        type=float,
        default=None,
        help="预览窗口缩放比例（默认自动适配至 <= 1280 宽）",
    )
    parser.add_argument(
        "--fps",
        type=int,
        default=30,
        help="目标采集帧率（默认: 30）",
    )
    parser.add_argument(
        "--benchmark",
        type=float,
        default=None,
        help="无界面采集测速秒数（例如 --benchmark 5），验证 FPS >= 20 且无黑屏",
    )
    parser.add_argument(
        "--list-monitors",
        action="store_true",
        help="列出本机物理显示器信息后退出",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="输出调试日志",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    if args.list_monitors:
        monitors = list_monitors()
        for mon in monitors:
            print(
                f"Monitor[{mon.index}]: ({mon.left}, {mon.top}) -> ({mon.right}, {mon.bottom}) "
                f"{mon.width}x{mon.height} primary={mon.is_primary}"
            )
        return 0

    processes = [p.strip() for p in args.process.split(",") if p.strip()]

    if args.benchmark is not None:
        return run_benchmark(
            backend=args.backend,
            allowed_processes=processes,
            monitor_index=args.monitor,
            duration_s=max(1.0, float(args.benchmark)),
            target_fps=args.fps,
        )

    return run_interactive_calibrator(
        roi_path=args.config,
        backend=args.backend,
        allowed_processes=processes,
        monitor_index=args.monitor,
        image_path=args.image,
        output_dir=args.output_dir,
        preview_scale=args.preview_scale,
        target_fps=args.fps,
    )


if __name__ == "__main__":
    raise SystemExit(main())
