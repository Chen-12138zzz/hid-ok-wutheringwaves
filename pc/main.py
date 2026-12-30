"""ok-ww PC 端主入口（全流程：采集 -> 视觉识别 -> 状态机决策 -> 自然化执行 -> 串口 HID -> 五层安全守卫）。

用法示例（在项目根目录执行）：
    # 1. Dry-Run 调试预览（完整运行采集、视觉识别与状态机决策，严禁下发键鼠指令）
    python -m pc.main --dry-run

    # 2. 实机自动战斗 + 战后声骸吸收（默认暂停，进入游戏后按 F8 启动/暂停，按 F9 安全退出）
    python -m pc.main

    # 3. 双屏实机战斗并开启副屏状态叠加窗
    python -m pc.main --preview --monitor 0
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import replace
from datetime import datetime
import logging
from pathlib import Path
import signal
import sys
import time
from typing import List, Optional

import cv2
import numpy as np

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pc.capture import create_capturer, enable_dpi_awareness  # noqa: E402
from pc.combat import (  # noqa: E402
    CombatActions,
    CombatFSM,
    DEFAULT_KEYMAP_YAML,
    DEFAULT_ROTATION_YAML,
    DEFAULT_SESSION_HISTORY_CSV,
    FarmMode,
    FsmDecision,
    FsmPhase,
    KeymapConfig,
    ReviveHandler,
    RewardCancelHandler,
    RotationConfig,
    SessionStats,
    StageRestarter,
)
from pc.hid import HidTransport, HumanizedConfig, HumanizedController  # noqa: E402
from pc.safety import DEFAULT_GAME_PROCESS, ForegroundGuard, GlobalHotkeyController  # noqa: E402
from pc.vision import (  # noqa: E402
    CombatDetector,
    CombatState,
    DEFAULT_RETRY_BUTTON_ROI,
    DEFAULT_REVIVE_CONFIRM_BUTTON_ROI,
    DEFAULT_REWARD_CANCEL_BUTTON_ROI,
    DEFAULT_ROI_YAML,
    DEFAULT_TEMPLATES_DIR,
    render_dry_run_overlay,
)

logger = logging.getLogger(__name__)

DEFAULT_HARDWARE_YAML = _REPO_ROOT / "pc" / "config" / "hardware.yaml"
DEFAULT_CAPTURE_DIR = _REPO_ROOT / "captures"


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ok-ww 鸣潮视觉识别与自动化战斗主程序")
    parser.add_argument(
        "--gui",
        action="store_true",
        help="启动轻量图形化控制台界面（等价于 python -m pc.gui）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只读调试预览模式：运行采集、视觉识别与状态机决策并绘制叠加窗，禁止下发键鼠指令",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="实机模式下额外开启 OpenCV 状态叠加预览窗（适合双屏监控）",
    )
    parser.add_argument(
        "--no-window",
        action="store_true",
        help="禁用 OpenCV 预览窗口（仅终端日志输出，最低开销）",
    )
    parser.add_argument("--debug", action="store_true", help="输出详细调试日志")
    parser.add_argument("--port", type=str, default=None, help="覆盖 hardware.yaml 中的串口号")
    parser.add_argument("--baud", type=int, default=None, help="覆盖 hardware.yaml 中的波特率")
    parser.add_argument(
        "--hardware-config", type=Path, default=DEFAULT_HARDWARE_YAML, help="hardware.yaml 路径"
    )
    parser.add_argument(
        "--roi-config", type=Path, default=DEFAULT_ROI_YAML, help="roi_16_9.yaml 路径"
    )
    parser.add_argument(
        "--keymap-config", type=Path, default=DEFAULT_KEYMAP_YAML, help="keymap.yaml 路径"
    )
    parser.add_argument(
        "--rotation-config", type=Path, default=DEFAULT_ROTATION_YAML, help="team_rotation.yaml 路径"
    )
    parser.add_argument(
        "--farm-mode",
        choices=("respawn_in_place", "restart_challenge", "restart_challenge_intro_wait"),
        default=None,
        help=(
            "覆盖 team_rotation.yaml 中的刷怪刷新模式："
            "respawn_in_place(原地刷新) / restart_challenge(副本 Esc 重新挑战) / "
            "restart_challenge_intro_wait(副本重新挑战并在重进后检测约13秒血条)"
        ),
    )
    parser.add_argument(
        "--templates-dir", type=Path, default=DEFAULT_TEMPLATES_DIR, help="声骸吸收模板目录"
    )
    parser.add_argument(
        "--backend", choices=("auto", "dxgi", "wgc"), default="auto", help="画面采集后端"
    )
    parser.add_argument(
        "--process",
        type=str,
        default=DEFAULT_GAME_PROCESS,
        help=f"前台窗口校验白名单进程，逗号分隔（默认: {DEFAULT_GAME_PROCESS}）",
    )
    parser.add_argument(
        "--monitor", type=int, default=None, help="整屏采集显示器编号（0=主屏，1=副屏）"
    )
    parser.add_argument("--image", type=Path, default=None, help="离线截图路径（需配合 --dry-run）")
    parser.add_argument("--fps", type=int, default=30, help="目标主循环帧率（默认: 30）")
    parser.add_argument("--preview-scale", type=float, default=None, help="预览窗缩放比例")
    return parser.parse_args(argv)


def _save_snapshot(frame: np.ndarray, rendered: np.ndarray, prefix: str) -> None:
    DEFAULT_CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
    fh, fw = frame.shape[:2]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    raw_path = DEFAULT_CAPTURE_DIR / f"{prefix}_{fw}x{fh}_{stamp}.png"
    ann_path = DEFAULT_CAPTURE_DIR / f"{prefix}_{fw}x{fh}_{stamp}_overlay.png"
    cv2.imwrite(str(raw_path), frame)
    cv2.imwrite(str(ann_path), rendered)
    logger.info("已保存截图: %s | %s", raw_path, ann_path)


def run_app(args: argparse.Namespace) -> int:
    enable_dpi_awareness()

    hw_cfg = (
        HumanizedConfig.from_yaml(args.hardware_config)
        if args.hardware_config.exists()
        else HumanizedConfig()
    )
    keymap_cfg = (
        KeymapConfig.from_yaml(args.keymap_config)
        if args.keymap_config.exists()
        else KeymapConfig()
    )
    rot_cfg = (
        RotationConfig.from_yaml(args.rotation_config)
        if args.rotation_config.exists()
        else RotationConfig()
    )
    if args.farm_mode is not None:
        rot_cfg = replace(
            rot_cfg,
            farming=replace(rot_cfg.farming, mode=FarmMode.parse(args.farm_mode)),
        )
    detector = CombatDetector(roi_yaml_path=args.roi_config, templates_dir=args.templates_dir)

    processes = [p.strip() for p in args.process.split(",") if p.strip()]
    stop_requested = {"value": False}

    # 先构建前置声明引用，便于焦点丢失与热键回调安全清键并重置 FSM
    fsm_ref: dict[str, Optional[CombatFSM]] = {"fsm": None}
    transport_ref: dict[str, Optional[HidTransport]] = {"transport": None}
    session_stats = SessionStats()

    def _on_pause_or_blur() -> None:
        tr = transport_ref["transport"]
        if tr is not None and tr.is_connected:
            tr.release_all()
        fsm_obj = fsm_ref["fsm"]
        if fsm_obj is not None:
            fsm_obj.reset()

    def _on_echo_absorbed(_count: int) -> None:
        st = session_stats.record_echo_absorbed(1)
        logger.info(
            "[声骸统计] 已吸收声骸，当前累计 %d 个（F8 自动化开启时长 %s）。",
            st.absorbed_echoes,
            st.active_runtime_text,
        )

    def _on_hotkey_toggle(running: bool) -> None:
        st = session_stats.set_automation_active(running)
        logger.info(
            "自动化状态切换 -> %s | F8 累计时长 %s | 已吸收声骸 %d 个",
            "运行中 (F8)" if running else "已暂停 (F8)",
            st.active_runtime_text,
            st.absorbed_echoes,
        )

    guard = ForegroundGuard(
        allowed_processes=processes,
        on_focus_lost=lambda _info: _on_pause_or_blur(),
    )

    transport = HidTransport(
        port=args.port or hw_cfg.serial.port,
        baudrate=args.baud or hw_cfg.serial.baudrate,
        heartbeat_interval_ms=hw_cfg.serial.heartbeat_interval_ms,
        dry_run=args.dry_run,
        guard_fn=guard,
    )
    transport_ref["transport"] = transport

    controller = HumanizedController(transport=transport, config=hw_cfg)
    actions = CombatActions(controller=controller, keymap=keymap_cfg)
    reward_handler = RewardCancelHandler(
        actions=actions,
        cancel_button_roi=detector.config.rois.get(
            "box_reward_cancel_button", DEFAULT_REWARD_CANCEL_BUTTON_ROI
        ),
    )
    restarter = StageRestarter(
        actions=actions,
        config=rot_cfg.farming,
        retry_button_roi=detector.config.rois.get("box_retry_button", DEFAULT_RETRY_BUTTON_ROI),
        reward_handler=reward_handler,
    )
    revive_handler = ReviveHandler(
        actions=actions,
        config=rot_cfg.auto_revive,
        confirm_button_roi=detector.config.rois.get(
            "box_revive_confirm_button", DEFAULT_REVIVE_CONFIRM_BUTTON_ROI
        ),
    )
    fsm = CombatFSM(
        actions=actions,
        config=rot_cfg,
        restarter=restarter,
        revive_handler=revive_handler,
        reward_handler=reward_handler,
        on_echo_absorbed=_on_echo_absorbed,
        execute_actions=not args.dry_run,
    )
    fsm_ref["fsm"] = fsm

    def _request_stop() -> None:
        stop_requested["value"] = True
        session_stats.set_automation_active(False)
        _on_pause_or_blur()

    def _sigint_handler(_signum, _frame) -> None:
        logger.info("收到 Ctrl+C，正在释放全部键鼠并安全退出...")
        _request_stop()

    signal.signal(signal.SIGINT, _sigint_handler)

    hotkeys = GlobalHotkeyController(
        on_toggle=_on_hotkey_toggle,
        on_pause=_on_pause_or_blur,
        on_exit=_request_stop,
    )

    show_window = (args.dry_run or args.preview) and not args.no_window
    static_frame: Optional[np.ndarray] = None
    capturer = None

    try:
        if not args.dry_run:
            pong = transport.connect(
                start_heartbeat=True,
                ping_timeout_s=hw_cfg.serial.ping_timeout_s,
            )
            if pong.estop_locked:
                logger.warning("ESP32-S3 当前处于板载 BOOT 物理急停锁定态，请按一下 BOOT 键解锁。")

        if args.image is not None:
            if not args.dry_run:
                logger.error("--image 离线截图模式仅允许配合 --dry-run 使用。")
                return 2
            static_frame = cv2.imread(str(args.image), cv2.IMREAD_COLOR)
            if static_frame is None:
                logger.error("无法读取离线图片: %s", args.image)
                return 1
        else:
            capturer = create_capturer(
                backend=args.backend,
                allowed_processes=processes,
                target_fps=args.fps,
                capture_monitor_index=args.monitor,
            )
            capturer.start()

        hotkeys.start()
        window_name = "ok-ww Monitor (F8:run/pause F9/Q:quit S:shot C:reset-element)"
        if show_window:
            cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)

        def _grab_fresh_state() -> Optional[CombatState]:
            f = static_frame if static_frame is not None else capturer.grab()  # type: ignore[union-attr]
            return detector.detect(f) if f is not None else None

        def _is_combat_active() -> bool:
            if stop_requested["value"] or hotkeys.exit_requested:
                return False
            if args.dry_run:
                return True
            return hotkeys.is_running and guard.is_game_foreground()

        min_interval_s = 1.0 / max(1, int(args.fps))
        ts_window: deque[float] = deque(maxlen=30)
        detect_ms_window: deque[float] = deque(maxlen=120)
        last_log_ts = 0.0

        logger.info(
            "主循环已就绪: mode=%s, farm_mode=%s, backend=%s。按 F8 启动/暂停，按 F9 安全退出。",
            "DRY-RUN" if args.dry_run else "LIVE-HID (默认暂停)",
            rot_cfg.farming.mode.value,
            "image" if static_frame is not None else capturer.backend_name,  # type: ignore[union-attr]
        )

        while not stop_requested["value"] and not hotkeys.exit_requested:
            loop_t0 = time.perf_counter()
            frame = static_frame if static_frame is not None else capturer.grab()  # type: ignore[union-attr]

            if frame is None:
                if show_window:
                    placeholder = np.zeros((540, 960, 3), dtype=np.uint8)
                    cv2.putText(
                        placeholder,
                        f"Waiting for 16:9 game window ({', '.join(processes)})...",
                        (32, 260),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.72,
                        (180, 220, 255),
                        2,
                        cv2.LINE_AA,
                    )
                    cv2.imshow(window_name, placeholder)
                    if (cv2.waitKey(50) & 0xFF) in (ord("q"), 27):
                        break
                else:
                    time.sleep(0.05)
                continue

            ts_window.append(time.perf_counter())
            fps = (
                (len(ts_window) - 1) / max(1e-6, ts_window[-1] - ts_window[0])
                if len(ts_window) >= 2
                else 0.0
            )

            state, debug = detector.detect_with_debug(frame)
            detect_ms_window.append(debug.detect_ms)
            fg_ok = guard.is_game_foreground()

            if args.dry_run:
                decision = fsm.step(state, grab_state_fn=None, is_active_fn=lambda: True)
            elif hotkeys.is_running and fg_ok:
                decision = fsm.step(
                    state,
                    grab_state_fn=_grab_fresh_state,
                    is_active_fn=_is_combat_active,
                )
            else:
                if fsm.phase != FsmPhase.IDLE:
                    _on_pause_or_blur()
                decision = FsmDecision(
                    FsmPhase.IDLE,
                    "PAUSED" if not hotkeys.is_running else "FG_BLOCKED",
                )

            now = time.monotonic()
            stats_snap = session_stats.snapshot()
            if (now - last_log_ts) >= 1.5:
                avg_ms = sum(detect_ms_window) / len(detect_ms_window)
                logger.info(
                    "FPS=%.1f det=%.2fms | fg=%s run=%s | f8=%s echo=%d | %s | slot=%d E=%s Q=%s R=%s conc=%.0f%%",
                    fps,
                    avg_ms,
                    fg_ok,
                    hotkeys.is_running,
                    stats_snap.active_runtime_text,
                    stats_snap.absorbed_echoes,
                    decision.format_text(),
                    state.current_slot,
                    state.e_ready,
                    state.q_ready,
                    state.r_ready,
                    state.concerto_ratio * 100.0,
                )
                last_log_ts = now

            if show_window:
                avg_ms = sum(detect_ms_window) / len(detect_ms_window)
                rendered = render_dry_run_overlay(
                    frame,
                    config=detector.config,
                    state=state,
                    debug=debug,
                    fps=fps,
                    fg_ok=fg_ok,
                    running=hotkeys.is_running,
                    dry_run=args.dry_run,
                    decision_text=decision.format_text(),
                    active_runtime_s=stats_snap.active_runtime_s,
                    absorbed_echo_count=stats_snap.absorbed_echoes,
                    extra_lines=[
                        f"DETECT_AVG({len(detect_ms_window)}f): {avg_ms:.2f} ms | [F8] Run/Pause | [F9/Q] Quit | [S] Shot | [C] Reset Elem"
                    ],
                )
                fh, fw = rendered.shape[:2]
                scale = (
                    args.preview_scale
                    if args.preview_scale is not None
                    else min(1.0, 1280.0 / float(fw))
                )
                disp = (
                    cv2.resize(
                        rendered,
                        (int(round(fw * scale)), int(round(fh * scale))),
                        interpolation=cv2.INTER_AREA,
                    )
                    if scale < 0.999
                    else rendered
                )
                cv2.imshow(window_name, disp)
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27):
                    break
                if key == ord("c"):
                    detector.reset_caches()
                    logger.info("已重置协奏属性色缓存。")
                elif key == ord("s"):
                    _save_snapshot(frame, rendered, "dryrun" if args.dry_run else "live")

            elapsed = time.perf_counter() - loop_t0
            if elapsed < min_interval_s:
                time.sleep(min_interval_s - elapsed)

        return 0
    finally:
        final_stats = session_stats.set_automation_active(False)
        if final_stats.active_runtime_s >= 1.0 or final_stats.absorbed_echoes > 0:
            logger.info("本次运行统计：%s。", session_stats.format_summary())
            try:
                saved = session_stats.append_csv_record(
                    DEFAULT_SESSION_HISTORY_CSV,
                    farm_mode=rot_cfg.farming.mode.value,
                    dry_run=args.dry_run,
                )
                if saved is not None:
                    logger.info("统计记录已追加保存至: %s", saved)
            except Exception as exc:
                logger.warning("保存会话统计 CSV 失败: %s", exc)
        logger.info("正在执行退出清理：释放全部键鼠并关闭资源...")
        hotkeys.stop()
        transport.close(send_release=True)
        if show_window:
            cv2.destroyAllWindows()
        if capturer is not None:
            capturer.stop()


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    if args.gui:
        from pc.gui import run_gui

        return run_gui()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    return run_app(args)


if __name__ == "__main__":
    raise SystemExit(main())
