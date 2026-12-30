"""ok-ww 轻量桌面图形界面主窗口（基于标准库 tkinter/ttk）。"""

from __future__ import annotations

import logging
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Optional

from pc.capture import enable_dpi_awareness

from .config_store import load_gui_settings, save_gui_settings
from .engine_runner import (
    EngineRunner,
    QueueLogHandler,
    list_available_monitors,
    list_available_ports,
    probe_esp32_status,
)
from .monitor_panel import MonitorPanel
from .panels import ConfigPanel
from .theme import COLORS, apply_dark_theme

logger = logging.getLogger(__name__)


class OkWwGuiApp:
    """ok-ww 控制台主界面：整合配置表单、实时看板、日志与安全启停控制。"""

    def __init__(self, root: tk.Tk, runner: Optional[EngineRunner] = None) -> None:
        self.root = root
        self.runner = runner or EngineRunner()
        self._log_queue: "queue.Queue[tuple[int, str]]" = queue.Queue(maxsize=500)
        self._log_handler: Optional[QueueLogHandler] = None
        self._probing = False
        self._last_error_shown = ""

        self._setup_window()
        self._setup_logging()
        self._build_layout()
        self._fit_window_to_content()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._schedule_poll()

    def _setup_window(self) -> None:
        self.root.title("ok-ww 鸣潮战斗自动化控制台 (Python 视觉 + ESP32-S3 HID)")
        self.root.geometry("1140x740")
        self.root.minsize(980, 680)
        apply_dark_theme(self.root)

    def _setup_logging(self) -> None:
        root_logger = logging.getLogger()
        if root_logger.level == logging.NOTSET or root_logger.level > logging.INFO:
            root_logger.setLevel(logging.INFO)
        # 屏蔽 comtypes 底层 COM 引用计数 DEBUG 刷屏，保持调试日志清晰
        logging.getLogger("comtypes").setLevel(logging.WARNING)
        handler = QueueLogHandler(self._log_queue)
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%H:%M:%S")
        )
        root_logger.addHandler(handler)
        self._log_handler = handler

    def _build_layout(self) -> None:
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)

        # 顶部标题与核心控制按钮栏
        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 10))

        title_col = ttk.Frame(header)
        title_col.pack(side="left", fill="x", expand=True)
        ttk.Label(title_col, text="ok-ww 控制台", style="HeaderTitle.TLabel").pack(anchor="w")
        ttk.Label(
            title_col,
            text="只读视觉识别 · ESP32-S3 原生 USB HID · 战斗轮切与战后声骸吸收",
            style="HeaderSub.TLabel",
        ).pack(anchor="w")

        btn_col = ttk.Frame(header)
        btn_col.pack(side="right")

        self.start_btn = ttk.Button(
            btn_col,
            text="启动引擎",
            style="Primary.TButton",
            width=12,
            command=self._on_start_stop,
        )
        self.start_btn.pack(side="left", padx=(0, 6))

        self.pause_btn = ttk.Button(
            btn_col,
            text="启动/暂停 (F8)",
            style="Warn.TButton",
            width=14,
            state="disabled",
            command=self._on_toggle_pause,
        )
        self.pause_btn.pack(side="left", padx=(0, 6))

        self.estop_btn = ttk.Button(
            btn_col,
            text="急停清键",
            style="Danger.TButton",
            width=10,
            state="disabled",
            command=self._on_emergency_release,
        )
        self.estop_btn.pack(side="left")

        # 主体左右分栏
        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)

        initial_settings = load_gui_settings()
        ports = list_available_ports()
        monitors = list_available_monitors()

        self.config_panel = ConfigPanel(
            body,
            initial=initial_settings,
            ports=ports,
            monitors=monitors,
            on_refresh_ports=self._on_refresh_ports,
            on_probe_serial=self._on_probe_serial,
            on_save_config=self._on_save_config,
            on_open_calibrator=self._on_open_calibrator,
        )
        self.config_panel.pack(side="left", fill="y", padx=(0, 10))
        self.config_panel.configure(width=365)

        self.monitor_panel = MonitorPanel(
            body,
            on_reset_concerto=self._on_reset_concerto,
            on_reset_stats=self._on_reset_stats,
        )
        self.monitor_panel.pack(side="left", fill="both", expand=True)

        logger.info("图形控制台已就绪。建议先在 Dry-Run 模式下验证识别，再切换实机 HID 模式。")

    def _fit_window_to_content(self) -> None:
        """按当前 DPI 缩放下的实际控件所需尺寸自适应初始窗口宽高，防止底部按钮被裁切。"""
        self.root.update_idletasks()
        req_w = self.root.winfo_reqwidth()
        req_h = self.root.winfo_reqheight()
        scr_w = self.root.winfo_screenwidth()
        scr_h = self.root.winfo_screenheight()
        target_w = min(max(1160, req_w + 24), max(980, scr_w - 60))
        target_h = min(max(760, req_h + 24), max(680, scr_h - 80))
        self.root.geometry(f"{target_w}x{target_h}")
        self.root.minsize(min(target_w, 1020), min(target_h, req_h + 12))

    def _on_refresh_ports(self) -> None:
        ports = list_available_ports()
        self.config_panel.set_ports(ports)
        logger.info("已刷新候选串口列表: %s", ", ".join(ports))

    def _on_probe_serial(self) -> None:
        if self._probing:
            return
        try:
            settings = self.config_panel.collect_settings()
        except ValueError as exc:
            messagebox.showerror("参数错误", str(exc), parent=self.root)
            return

        self._probing = True
        self.config_panel.probe_btn.configure(state="disabled")
        logger.info("正在探测 ESP32-S3 串口 (port=%s, baud=%d)...", settings.port, settings.baudrate)

        def _worker() -> None:
            ok, msg = probe_esp32_status(settings.port, settings.baudrate)
            self.root.after(0, lambda: self._on_probe_done(ok, msg))

        threading.Thread(target=_worker, name="ok-ww-gui-probe", daemon=True).start()

    def _on_probe_done(self, ok: bool, msg: str) -> None:
        self._probing = False
        if not self.runner.is_alive:
            self.config_panel.probe_btn.configure(state="normal")
        if ok:
            logger.info("ESP32-S3 探测成功 -> %s", msg)
            self.monitor_panel.badge_serial.set_status(msg.replace("握手成功: ", ""), "green")
        else:
            logger.warning("ESP32-S3 探测失败 -> %s", msg)
            self.monitor_panel.badge_serial.set_status("握手失败", "red")

    def _on_save_config(self) -> None:
        try:
            settings = self.config_panel.collect_settings()
            save_gui_settings(settings)
            logger.info(
                "配置已保存到 YAML: port=%s, baud=%d, rotation=%s, echo=%s, absorb=%s, farm_mode=%s",
                settings.port,
                settings.baudrate,
                [i + 1 for i in settings.rotation_order],
                settings.enable_echo,
                settings.absorb_enabled,
                settings.farm_mode,
            )
            messagebox.showinfo("保存成功", "当前参数已写入 hardware.yaml 与 team_rotation.yaml。", parent=self.root)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=self.root)

    def _on_open_calibrator(self) -> None:
        if self.runner.is_alive:
            messagebox.showwarning(
                "提示",
                "引擎正在运行中。建议先停止引擎再打开 ROI 校准工具，以免重复占用画面采集。",
                parent=self.root,
            )
            return
        try:
            subprocess.Popen([sys.executable, "-m", "pc.tools.calibrate_roi"])
            logger.info("已启动 ROI 校准工具独立窗口。")
        except Exception as exc:
            messagebox.showerror("启动失败", f"无法打开 ROI 校准工具: {exc}", parent=self.root)

    def _on_start_stop(self) -> None:
        if self.runner.is_alive:
            self.start_btn.configure(state="disabled", text="正在停止...")
            threading.Thread(target=self._stop_engine_async, daemon=True).start()
            return

        try:
            settings = self.config_panel.collect_settings()
        except (ValueError, tk.TclError) as exc:
            messagebox.showerror("参数校验失败", str(exc), parent=self.root)
            return

        logging.getLogger().setLevel(logging.DEBUG if settings.debug_log else logging.INFO)
        self._last_error_shown = ""
        self.config_panel.set_locked(True)
        self.start_btn.configure(text="停止引擎")
        if settings.dry_run:
            self.pause_btn.configure(state="disabled", text="Dry-Run 只读")
        else:
            self.pause_btn.configure(state="normal", text="开始自动化 (F8)")
        self.estop_btn.configure(state="normal")
        self.runner.start(settings)

    def _stop_engine_async(self) -> None:
        self.runner.stop()
        self.root.after(0, self._restore_stopped_buttons)

    def _restore_stopped_buttons(self) -> None:
        self.config_panel.set_locked(False)
        self.start_btn.configure(state="normal", text="启动引擎")
        self.pause_btn.configure(state="disabled", text="启动/暂停 (F8)")
        self.estop_btn.configure(state="disabled")

    def _on_toggle_pause(self) -> None:
        running = self.runner.toggle_pause()
        self.pause_btn.configure(text="暂停自动化 (F8)" if running else "开始自动化 (F8)")

    def _on_emergency_release(self) -> None:
        self.runner.emergency_release()
        self.pause_btn.configure(text="开始自动化 (F8)")

    def _on_reset_concerto(self) -> None:
        self.runner.reset_concerto_cache()

    def _on_reset_stats(self) -> None:
        self.runner.reset_session_stats()

    def _schedule_poll(self) -> None:
        self._drain_logs()
        snap = self.runner.get_snapshot()
        self.monitor_panel.update_snapshot(snap)

        if snap.engine_state in ("STOPPED", "ERROR") and not self.runner.is_alive:
            if str(self.start_btn.cget("text")) != "启动引擎":
                self._restore_stopped_buttons()
            if snap.engine_state == "ERROR" and snap.error_message and snap.error_message != self._last_error_shown:
                self._last_error_shown = snap.error_message
                messagebox.showerror("引擎异常退出", snap.error_message, parent=self.root)
        elif snap.engine_state == "RUNNING":
            if snap.dry_run:
                if str(self.pause_btn.cget("text")) != "Dry-Run 只读":
                    self.pause_btn.configure(state="disabled", text="Dry-Run 只读")
            else:
                label = "暂停自动化 (F8)" if snap.hotkey_running else "开始自动化 (F8)"
                if str(self.pause_btn.cget("text")) != label:
                    self.pause_btn.configure(text=label)

        self.root.after(80, self._schedule_poll)

    def _drain_logs(self) -> None:
        for _ in range(60):
            try:
                levelno, msg = self._log_queue.get_nowait()
            except queue.Empty:
                break
            self.monitor_panel.append_log(levelno, msg)

    def _on_close(self) -> None:
        if self.runner.is_alive:
            self.runner.stop(timeout_s=2.5)
        if self._log_handler is not None:
            logging.getLogger().removeHandler(self._log_handler)
        self.root.destroy()


def run_gui() -> int:
    """启动 ok-ww 图形化控制台主循环。"""
    enable_dpi_awareness()
    root = tk.Tk()
    OkWwGuiApp(root)
    root.mainloop()
    return 0
