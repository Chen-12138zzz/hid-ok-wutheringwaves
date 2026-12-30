"""GUI 后台运行引擎：在独立线程中调度采集、视觉识别、状态机与 ESP32-S3 安全下发。"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
import logging
from pathlib import Path
import queue
import threading
import time
from typing import Callable, Optional

import cv2
import numpy as np

from pc.capture import create_capturer, list_monitors
from pc.combat import (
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
from pc.hid import (
    HidTransport,
    HumanizedConfig,
    HumanizedController,
    auto_detect_port,
    list_candidate_ports,
    probe_port,
)
from pc.safety import DEFAULT_GAME_PROCESS, ForegroundGuard, GlobalHotkeyController
from pc.vision import (
    CombatDetector,
    CombatState,
    DEFAULT_RETRY_BUTTON_ROI,
    DEFAULT_REVIVE_CONFIRM_BUTTON_ROI,
    DEFAULT_REWARD_CANCEL_BUTTON_ROI,
    DEFAULT_ROI_YAML,
    DEFAULT_TEMPLATES_DIR,
    render_dry_run_overlay,
)

from .config_store import DEFAULT_HARDWARE_YAML, GuiSettings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EngineSnapshot:
    """供 GUI 主线程定时轮询渲染的只读实时状态快照。"""

    engine_state: str = "STOPPED"  # STOPPED / STARTING / RUNNING / STOPPING / ERROR
    dry_run: bool = True
    hotkey_running: bool = False
    fg_ok: bool = False
    fg_process: str = ""
    serial_status: str = "未连接"
    estop_locked: bool = False
    backend_name: str = "-"
    frame_size: str = "-"
    fps: float = 0.0
    detect_ms: float = 0.0
    phase: str = "IDLE"
    decision_text: str = "IDLE: 等待启动"
    in_team: bool = False
    team_size: int = 0
    current_slot: int = -1
    has_target: bool = False
    has_enemy_hp: bool = False
    e_ready: bool = False
    q_ready: bool = False
    r_ready: bool = False
    concerto_ratio: float = 0.0
    concerto_element: str = "-"
    forte_full: bool = False
    has_pickup_f: bool = False
    has_absorb_prompt: bool = False
    has_retry_dialog: bool = False
    has_revive_dialog: bool = False
    has_reward_dialog: bool = False
    farm_mode: str = FarmMode.RESPAWN_IN_PLACE.value
    active_runtime_s: float = 0.0
    automation_started_at: str = ""
    absorbed_echo_count: int = 0
    error_message: str = ""


class QueueLogHandler(logging.Handler):
    """线程安全日志转发器，将格式化后的日志推送至 GUI 有界队列。"""

    def __init__(self, log_queue: "queue.Queue[tuple[int, str]]") -> None:
        super().__init__()
        self._queue = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            try:
                self._queue.put_nowait((record.levelno, msg))
            except queue.Full:
                try:
                    self._queue.get_nowait()
                    self._queue.put_nowait((record.levelno, msg))
                except queue.Empty:
                    pass
        except Exception:
            self.handleError(record)


def probe_esp32_status(port: str = "auto", baudrate: int = 921600) -> tuple[bool, str]:
    """向 ESP32-S3 发送 PING 并返回人类可读的探测结果。"""
    try:
        clean_port = (port or "auto").strip()
        if clean_port.lower() == "auto":
            detected, pong = auto_detect_port(baudrate=int(baudrate))
            flag = " [急停锁定!]" if pong.estop_locked else ""
            return True, f"握手成功: {detected} (proto v{pong.proto_ver}){flag}"
        pong = probe_port(clean_port, baudrate=int(baudrate), timeout_s=0.5)
        if pong is None:
            return False, f"{clean_port} 未收到 PONG（请检查接线、波特率与固件烧录）"
        flag = " [急停锁定!]" if pong.estop_locked else ""
        return True, f"握手成功: {clean_port} (proto v{pong.proto_ver}){flag}"
    except Exception as exc:
        return False, str(exc)


def list_available_ports() -> list[str]:
    """返回候选 COM 口列表（首项固定为 auto）。"""
    try:
        return ["auto"] + list_candidate_ports()
    except Exception:
        return ["auto"]


def list_available_monitors() -> list[tuple[Optional[int], str]]:
    """返回显示器下拉选项列表（首项为自动追踪游戏窗口）。"""
    items: list[tuple[Optional[int], str]] = [(None, "自动追踪窗口")]
    try:
        for mon in list_monitors():
            tag = " 主屏" if mon.is_primary else ""
            items.append((mon.index, f"显示器 {mon.index} ({mon.width}x{mon.height}{tag})"))
    except Exception:
        pass
    return items


class EngineRunner:
    """后台运行线程控制器：对外暴露启停、暂停、急停清键与实时状态快照。"""

    def __init__(
        self,
        hardware_yaml: Path = DEFAULT_HARDWARE_YAML,
        roi_yaml: Path = DEFAULT_ROI_YAML,
        keymap_yaml: Path = DEFAULT_KEYMAP_YAML,
        rotation_yaml: Path = DEFAULT_ROTATION_YAML,
        templates_dir: Path = DEFAULT_TEMPLATES_DIR,
        allowed_process: str = DEFAULT_GAME_PROCESS,
        history_csv_path: Optional[Path] = DEFAULT_SESSION_HISTORY_CSV,
    ) -> None:
        self.hardware_yaml = hardware_yaml
        self.roi_yaml = roi_yaml
        self.keymap_yaml = keymap_yaml
        self.rotation_yaml = rotation_yaml
        self.templates_dir = templates_dir
        self.allowed_process = allowed_process
        self.history_csv_path = history_csv_path

        self._lock = threading.Lock()
        self._snapshot = EngineSnapshot()
        self._stats = SessionStats()
        self._stop_event = threading.Event()
        self._reset_cache_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._hotkeys: Optional[GlobalHotkeyController] = None
        self._transport: Optional[HidTransport] = None
        self._fsm: Optional[CombatFSM] = None
        self._on_state_change: Optional[Callable[[], None]] = None

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def get_snapshot(self) -> EngineSnapshot:
        stats_snap = self._stats.snapshot()
        with self._lock:
            return replace(
                self._snapshot,
                active_runtime_s=stats_snap.active_runtime_s,
                automation_started_at=stats_snap.first_started_at,
                absorbed_echo_count=stats_snap.absorbed_echoes,
            )

    def _update_snapshot(self, **kwargs: object) -> None:
        with self._lock:
            self._snapshot = replace(self._snapshot, **kwargs)

    def start(
        self,
        settings: GuiSettings,
        image_path: Optional[Path] = None,
    ) -> None:
        """在独立后台线程中启动识别与战斗循环。"""
        if self.is_alive:
            return
        self._stop_event.clear()
        self._reset_cache_event.clear()
        self._stats.reset(keep_timing=False)
        self._update_snapshot(
            engine_state="STARTING",
            dry_run=settings.dry_run,
            hotkey_running=False,
            serial_status="Dry-Run 只读" if settings.dry_run else "连接中...",
            error_message="",
            decision_text="STARTING: 正在初始化...",
        )
        self._thread = threading.Thread(
            target=self._run_worker,
            args=(settings, image_path),
            name="ok-ww-gui-engine",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout_s: float = 3.0) -> None:
        """请求后台线程安全停机并释放全部键鼠与串口。"""
        self._stop_event.set()
        hk = self._hotkeys
        if hk is not None:
            hk.pause()
        self._stats.set_automation_active(False)
        tr = self._transport
        if tr is not None and tr.is_connected:
            try:
                tr.release_all()
            except Exception:
                pass
        th = self._thread
        if th is not None and th.is_alive():
            self._update_snapshot(engine_state="STOPPING", decision_text="STOPPING: 正在清键退出...")
            th.join(timeout=timeout_s)
        self._thread = None

    def toggle_pause(self) -> bool:
        """切换 F8 运行/暂停态；仅当引擎运行中有效。"""
        hk = self._hotkeys
        if hk is None or not self.is_alive:
            return False
        running = hk.toggle()
        self._update_snapshot(hotkey_running=running)
        return running

    def emergency_release(self) -> None:
        """紧急停手：强制暂停、重置 FSM 并向 ESP32-S3 发送 RELEASE_ALL。"""
        hk = self._hotkeys
        if hk is not None:
            hk.pause()
        self._stats.set_automation_active(False)
        fsm = self._fsm
        if fsm is not None:
            fsm.reset()
        tr = self._transport
        if tr is not None and tr.is_connected:
            try:
                tr.release_all()
            except Exception as exc:
                logger.warning("急停发送 RELEASE_ALL 失败: %s", exc)
        self._update_snapshot(hotkey_running=False, phase="IDLE", decision_text="IDLE: 已急停清键")
        logger.warning("用户触发 GUI 急停清键 (RELEASE_ALL)。")

    def reset_concerto_cache(self) -> None:
        """请求工作线程清空角色协奏属性色缓存。"""
        self._reset_cache_event.set()
        logger.info("已请求重置角色协奏属性色缓存。")

    def reset_session_stats(self) -> None:
        """清零本次 F8 运行时长与吸收声骸计数（若 F8 正在运行则从此刻重新计时）。"""
        self._stats.reset(keep_timing=True)
        logger.info("已清零本次 F8 运行时长与吸收声骸统计。")

    def _build_configs(self, settings: GuiSettings) -> tuple[HumanizedConfig, KeymapConfig, RotationConfig]:
        hw_cfg = (
            HumanizedConfig.from_yaml(self.hardware_yaml)
            if self.hardware_yaml.exists()
            else HumanizedConfig()
        )
        keymap_cfg = (
            KeymapConfig.from_yaml(self.keymap_yaml)
            if self.keymap_yaml.exists()
            else KeymapConfig()
        )
        base_rot = (
            RotationConfig.from_yaml(self.rotation_yaml)
            if self.rotation_yaml.exists()
            else RotationConfig()
        )
        rot_cfg = replace(
            base_rot,
            rotation_order=settings.rotation_order,
            enable_echo=settings.enable_echo,
            max_on_field_s=max(1.0, float(settings.max_on_field_s)),
            camera=replace(
                base_rot.camera,
                zoom_out_on_combat_start=settings.zoom_out_on_combat_start,
            ),
            post_combat_absorb=replace(
                base_rot.post_combat_absorb,
                enabled=settings.absorb_enabled,
                enable_search_walk=settings.absorb_search_walk,
                spiral_max_loops=max(1, int(settings.absorb_spiral_loops)),
                max_search_s=max(2.0, float(settings.absorb_max_search_s)),
            ),
            farming=replace(
                base_rot.farming,
                mode=FarmMode.parse(settings.farm_mode),
                walk_forward_after_reload=bool(settings.walk_forward_after_reload),
                boss_intro_wait_s=max(1.0, float(settings.boss_intro_wait_s)),
            ),
        )
        return hw_cfg, keymap_cfg, rot_cfg

    def _run_worker(self, settings: GuiSettings, image_path: Optional[Path]) -> None:
        hw_cfg, keymap_cfg, rot_cfg = self._build_configs(settings)
        processes = [p.strip() for p in self.allowed_process.split(",") if p.strip()]

        detector = CombatDetector(
            roi_yaml_path=self.roi_yaml,
            templates_dir=self.templates_dir,
        )

        def _on_pause_or_blur() -> None:
            tr = self._transport
            if tr is not None and tr.is_connected:
                try:
                    tr.release_all()
                except Exception:
                    pass
            fsm_obj = self._fsm
            if fsm_obj is not None:
                fsm_obj.reset()

        guard = ForegroundGuard(
            allowed_processes=processes,
            on_focus_lost=lambda _info: _on_pause_or_blur(),
        )
        transport = HidTransport(
            port=settings.port or hw_cfg.serial.port,
            baudrate=settings.baudrate or hw_cfg.serial.baudrate,
            heartbeat_interval_ms=hw_cfg.serial.heartbeat_interval_ms,
            dry_run=settings.dry_run,
            guard_fn=guard,
        )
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
        def _on_echo_absorbed(_count: int) -> None:
            st = self._stats.record_echo_absorbed(1)
            logger.info(
                "[声骸统计] 已吸收声骸，当前累计 %d 个（F8 自动化开启时长 %s）。",
                st.absorbed_echoes,
                st.active_runtime_text,
            )

        def _on_hotkey_toggle(running: bool) -> None:
            st = self._stats.set_automation_active(running)
            logger.info(
                "自动化状态切换 -> %s | F8 累计时长 %s | 已吸收声骸 %d 个",
                "运行中 (F8)" if running else "已暂停 (F8)",
                st.active_runtime_text,
                st.absorbed_echoes,
            )

        def _on_hotkey_exit() -> None:
            self._stats.set_automation_active(False)
            self._stop_event.set()

        fsm = CombatFSM(
            actions=actions,
            config=rot_cfg,
            restarter=restarter,
            revive_handler=revive_handler,
            reward_handler=reward_handler,
            on_echo_absorbed=_on_echo_absorbed,
            execute_actions=not settings.dry_run,
        )
        hotkeys = GlobalHotkeyController(
            on_toggle=_on_hotkey_toggle,
            on_pause=_on_pause_or_blur,
            on_exit=_on_hotkey_exit,
        )

        self._transport = transport
        self._fsm = fsm
        self._hotkeys = hotkeys

        capturer = None
        static_frame: Optional[np.ndarray] = None
        show_window = bool(settings.show_preview)
        window_name = "ok-ww Preview (Q/ESC: hide preview | F8: run/pause | F9: stop)"

        try:
            serial_status = "Dry-Run 只读模式"
            estop_locked = False
            if not settings.dry_run:
                pong = transport.connect(
                    start_heartbeat=True,
                    ping_timeout_s=hw_cfg.serial.ping_timeout_s,
                )
                estop_locked = pong.estop_locked
                serial_status = f"已连接 {transport.port}" + (" [急停锁定]" if estop_locked else "")
                if estop_locked:
                    logger.warning("ESP32-S3 当前处于板载 BOOT 物理急停锁定态，请按一下 BOOT 键解锁。")

            if image_path is not None:
                if not settings.dry_run:
                    raise RuntimeError("离线图片测试模式仅允许在 Dry-Run 下使用。")
                static_frame = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
                if static_frame is None:
                    raise RuntimeError(f"无法读取图片: {image_path}")
                backend_name = "image"
            else:
                capturer = create_capturer(
                    backend=settings.backend,
                    allowed_processes=processes,
                    target_fps=settings.fps,
                    capture_monitor_index=settings.monitor,
                )
                capturer.start()
                backend_name = capturer.backend_name

            hotkeys.start()
            if show_window:
                cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)

            self._update_snapshot(
                engine_state="RUNNING",
                serial_status=serial_status,
                estop_locked=estop_locked,
                backend_name=backend_name,
                farm_mode=rot_cfg.farming.mode.value,
                decision_text="IDLE: 就绪（按 F8 启动/暂停）",
            )
            logger.info(
                "引擎已启动: mode=%s, farm_mode=%s, backend=%s, port=%s",
                "DRY-RUN" if settings.dry_run else "LIVE-HID",
                rot_cfg.farming.mode.value,
                backend_name,
                transport.port or "dry-run",
            )

            sub_snap_last_ts = {"t": 0.0}
            phase_text_map = {
                FsmPhase.POST_COMBAT_ABSORB: "[POST_COMBAT_ABSORB] 蚊香式移动检测与吸收声骸中...",
                FsmPhase.STAGE_RESTART: "[STAGE_RESTART] Esc -> 点击重新挑战 -> 等待重载中...",
                FsmPhase.REVIVE: "[REVIVE] 自动点击复苏确认中...",
                FsmPhase.REWARD_CANCEL: "[REWARD_CANCEL] 检测到误触奖励界面，正在点击取消...",
            }

            def _grab_fresh_state() -> Optional[CombatState]:
                f = static_frame if static_frame is not None else capturer.grab()  # type: ignore[union-attr]
                if f is None:
                    return None
                st = detector.detect(f)
                now_sub = time.monotonic()
                if (now_sub - sub_snap_last_ts["t"]) >= 0.08:
                    sub_snap_last_ts["t"] = now_sub
                    sub_dec = phase_text_map.get(fsm.phase, f"[{fsm.phase.value}] RUNNING")
                    self._update_snapshot(
                        hotkey_running=hotkeys.is_running,
                        fg_ok=guard.is_game_foreground(),
                        phase=fsm.phase.name,
                        decision_text=sub_dec,
                        in_team=st.in_team,
                        team_size=st.team_size,
                        current_slot=st.current_slot,
                        has_target=st.has_target,
                        has_enemy_hp=st.has_enemy_hp,
                        e_ready=st.e_ready,
                        q_ready=st.q_ready,
                        r_ready=st.r_ready,
                        concerto_ratio=st.concerto_ratio,
                        forte_full=st.forte_full,
                        has_pickup_f=st.has_pickup_f,
                        has_absorb_prompt=st.has_absorb_prompt,
                        has_retry_dialog=st.has_retry_dialog,
                        has_revive_dialog=st.has_revive_dialog,
                        has_reward_dialog=st.has_reward_dialog,
                    )
                return st

            def _is_combat_active() -> bool:
                if self._stop_event.is_set() or hotkeys.exit_requested:
                    return False
                if settings.dry_run:
                    return True
                return hotkeys.is_running and guard.is_game_foreground()

            min_interval_s = 1.0 / max(1, int(settings.fps))
            ts_window: deque[float] = deque(maxlen=30)
            detect_ms_window: deque[float] = deque(maxlen=60)
            last_status_log_ts = 0.0

            while not self._stop_event.is_set() and not hotkeys.exit_requested:
                loop_t0 = time.perf_counter()

                if self._reset_cache_event.is_set():
                    self._reset_cache_event.clear()
                    detector.reset_caches()

                frame = static_frame if static_frame is not None else capturer.grab()  # type: ignore[union-attr]
                fg_ok = guard.is_game_foreground()
                fg_proc = (
                    guard.last_info.process_name
                    if guard.last_info is not None and guard.last_info.process_name
                    else "-"
                )

                if frame is None:
                    self._update_snapshot(
                        hotkey_running=hotkeys.is_running,
                        fg_ok=fg_ok,
                        fg_process=fg_proc,
                        frame_size="等待 16:9 游戏窗口",
                        phase="IDLE",
                        decision_text="IDLE: 等待游戏画面...",
                    )
                    if show_window:
                        key = cv2.waitKey(30) & 0xFF
                        if key in (ord("q"), 27):
                            show_window = False
                            cv2.destroyWindow(window_name)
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
                avg_ms = sum(detect_ms_window) / len(detect_ms_window)

                if settings.dry_run:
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

                fh, fw = frame.shape[:2]
                now_log = time.monotonic()
                stats_snap = self._stats.snapshot()
                if (now_log - last_status_log_ts) >= 2.0:
                    logger.info(
                        "FPS=%.1f det=%.1fms | fg=%s run=%s | f8=%s echo=%d | %s | in_team=%s slot=%d tgt=%s hp=%s E/Q/R=%d%d%d conc=%.0f%%",
                        fps,
                        avg_ms,
                        fg_ok,
                        hotkeys.is_running,
                        stats_snap.active_runtime_text,
                        stats_snap.absorbed_echoes,
                        decision.format_text(),
                        state.in_team,
                        state.current_slot,
                        state.has_target,
                        state.has_enemy_hp,
                        int(state.e_ready),
                        int(state.q_ready),
                        int(state.r_ready),
                        state.concerto_ratio * 100.0,
                    )
                    last_status_log_ts = now_log
                self._update_snapshot(
                    hotkey_running=hotkeys.is_running,
                    fg_ok=fg_ok,
                    fg_process=fg_proc,
                    frame_size=f"{fw}x{fh}",
                    fps=fps,
                    detect_ms=avg_ms,
                    phase=decision.phase.name,
                    decision_text=decision.format_text(),
                    in_team=state.in_team,
                    team_size=state.team_size,
                    current_slot=state.current_slot,
                    has_target=state.has_target,
                    has_enemy_hp=state.has_enemy_hp,
                    e_ready=state.e_ready,
                    q_ready=state.q_ready,
                    r_ready=state.r_ready,
                    concerto_ratio=state.concerto_ratio,
                    concerto_element=debug.concerto_element or "-",
                    forte_full=state.forte_full,
                    has_pickup_f=state.has_pickup_f,
                    has_absorb_prompt=state.has_absorb_prompt,
                    has_retry_dialog=state.has_retry_dialog,
                    has_revive_dialog=state.has_revive_dialog,
                    has_reward_dialog=state.has_reward_dialog,
                    farm_mode=rot_cfg.farming.mode.value,
                )

                if show_window:
                    rendered = render_dry_run_overlay(
                        frame,
                        config=detector.config,
                        state=state,
                        debug=debug,
                        fps=fps,
                        fg_ok=fg_ok,
                        running=hotkeys.is_running,
                        dry_run=settings.dry_run,
                        decision_text=decision.format_text(),
                        active_runtime_s=stats_snap.active_runtime_s,
                        absorbed_echo_count=stats_snap.absorbed_echoes,
                    )
                    scale = min(1.0, 1120.0 / float(fw))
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
                        show_window = False
                        cv2.destroyWindow(window_name)
                    elif key == ord("c"):
                        detector.reset_caches()

                elapsed = time.perf_counter() - loop_t0
                if elapsed < min_interval_s:
                    time.sleep(min_interval_s - elapsed)

        except Exception as exc:
            logger.exception("引擎运行异常: %s", exc)
            self._update_snapshot(
                engine_state="ERROR",
                error_message=str(exc),
                decision_text=f"ERROR: {exc}",
            )
            return
        finally:
            final_stats = self._stats.set_automation_active(False)
            if final_stats.active_runtime_s >= 1.0 or final_stats.absorbed_echoes > 0:
                logger.info("本次运行统计：%s。", self._stats.format_summary())
                if self.history_csv_path is not None:
                    try:
                        saved = self._stats.append_csv_record(
                            self.history_csv_path,
                            farm_mode=rot_cfg.farming.mode.value,
                            dry_run=settings.dry_run,
                        )
                        if saved is not None:
                            logger.info("统计记录已追加保存至: %s", saved)
                    except Exception as exc:
                        logger.warning("保存会话统计 CSV 失败: %s", exc)
            logger.info("引擎正在清理资源：停止热键、释放全部键鼠并关闭采集...")
            hotkeys.stop()
            transport.close(send_release=True)
            if show_window:
                try:
                    cv2.destroyAllWindows()
                except Exception:
                    pass
            if capturer is not None:
                capturer.stop()
            self._hotkeys = None
            self._transport = None
            self._fsm = None
            snap = self.get_snapshot()
            if snap.engine_state != "ERROR":
                self._update_snapshot(
                    engine_state="STOPPED",
                    hotkey_running=False,
                    serial_status="未连接",
                    fps=0.0,
                    detect_ms=0.0,
                    phase="IDLE",
                    decision_text="IDLE: 已停止",
                )
