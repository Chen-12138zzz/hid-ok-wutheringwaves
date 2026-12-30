"""右侧实时状态看板与滚动日志面板。"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional

from pc.combat.stats import format_duration

from .engine_runner import EngineSnapshot
from .theme import COLORS, FONT_FAMILY, FONT_MONO, IndicatorTile, StatusBadge

_MAX_LOG_LINES = 400


class MonitorPanel(ttk.Frame):
    """展示系统运行状态、战斗视觉指标、协奏进度条及实时日志。"""

    def __init__(
        self,
        parent: tk.Widget,
        on_reset_concerto: Callable[[], None],
        on_reset_stats: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent)
        self._build_status_strip()
        self._build_stats_strip(on_reset_stats)
        self._build_vision_card(on_reset_concerto)
        self._build_log_card()

    def _build_status_strip(self) -> None:
        grid = ttk.Frame(self)
        grid.pack(fill="x", pady=(0, 8))
        for col in range(4):
            grid.columnconfigure(col, weight=1, uniform="badge")

        self.badge_engine = StatusBadge(grid, "引擎状态", "未启动")
        self.badge_engine.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        self.badge_serial = StatusBadge(grid, "ESP32-S3 硬件", "未连接")
        self.badge_serial.grid(row=0, column=1, sticky="nsew", padx=(0, 6))

        self.badge_fg = StatusBadge(grid, "前台窗口守卫", "待检测")
        self.badge_fg.grid(row=0, column=2, sticky="nsew", padx=(0, 6))

        self.badge_perf = StatusBadge(grid, "采集 / 识别", "-")
        self.badge_perf.grid(row=0, column=3, sticky="nsew")

    def _build_stats_strip(self, on_reset_stats: Optional[Callable[[], None]]) -> None:
        row = ttk.Frame(self)
        row.pack(fill="x", pady=(0, 8))
        row.columnconfigure(0, weight=1, uniform="stat_badge")
        row.columnconfigure(1, weight=1, uniform="stat_badge")

        self.badge_runtime = StatusBadge(row, "F8 自动化运行时长", "00:00:00")
        self.badge_runtime.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        self.badge_echoes = StatusBadge(row, "累计吸收声骸数", "0 个")
        self.badge_echoes.grid(row=0, column=1, sticky="nsew", padx=(0, 6))

        self.reset_stats_btn = ttk.Button(
            row,
            text="清零统计",
            width=9,
            command=on_reset_stats if on_reset_stats is not None else (lambda: None),
        )
        self.reset_stats_btn.grid(row=0, column=2, sticky="ns")

    def _build_vision_card(self, on_reset_concerto: Callable[[], None]) -> None:
        card = ttk.LabelFrame(self, text=" 实时战斗状态与状态机决策 ", style="Card.TLabelframe", padding=10)
        card.pack(fill="x", pady=(0, 8))

        # 状态机当前决策 banner
        dec_box = tk.Frame(
            card,
            bg=COLORS["log_bg"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
            padx=10,
            pady=7,
        )
        dec_box.pack(fill="x", pady=(0, 6))

        self.phase_lbl = tk.Label(
            dec_box,
            text="IDLE",
            bg=COLORS["inactive_bg"],
            fg=COLORS["text"],
            font=(FONT_MONO, 9, "bold"),
            padx=8,
            pady=2,
        )
        self.phase_lbl.pack(side="left", padx=(0, 8))

        self.decision_lbl = tk.Label(
            dec_box,
            text="等待启动引擎...",
            bg=COLORS["log_bg"],
            fg=COLORS["text"],
            font=(FONT_MONO, 9),
            anchor="w",
        )
        self.decision_lbl.pack(side="left", fill="x", expand=True)

        # 中文状态诊断条：直观说明当前为何未下发动作或正在执行什么
        self.diag_lbl = tk.Label(
            card,
            text="提示：默认处于 Dry-Run 只读模式；实机打怪请切至「实机 ESP32-S3 HID 模式」→ 启动引擎 → 切回游戏按 F8。",
            bg=COLORS["card_alt"],
            fg=COLORS["muted"],
            font=(FONT_FAMILY, 8),
            anchor="w",
            justify="left",
            padx=8,
            pady=5,
        )
        self.diag_lbl.pack(fill="x", pady=(0, 8))

        # 队伍槽位与技能就绪行
        row_slots = ttk.Frame(card, style="Card.TFrame")
        row_slots.pack(fill="x", pady=(0, 6))

        ttk.Label(row_slots, text="在场角色", style="Muted.TLabel", width=10).pack(side="left")
        self.slot_tiles = [
            IndicatorTile(row_slots, f"{i + 1} 号位", width=7) for i in range(3)
        ]
        for tile in self.slot_tiles:
            tile.pack(side="left", padx=(0, 6))

        self.hud_tile = IndicatorTile(row_slots, "HUD 未知", width=10)
        self.hud_tile.pack(side="right")

        row_skills = ttk.Frame(card, style="Card.TFrame")
        row_skills.pack(fill="x", pady=(0, 6))

        ttk.Label(row_skills, text="技能与信号", style="Muted.TLabel", width=10).pack(side="left")
        self.tile_e = IndicatorTile(row_skills, "E 共鸣", width=7)
        self.tile_q = IndicatorTile(row_skills, "Q 声骸", width=7)
        self.tile_r = IndicatorTile(row_skills, "R 解放", width=7)
        self.tile_target = IndicatorTile(row_skills, "锁敌", width=6)
        self.tile_hp = IndicatorTile(row_skills, "血条", width=6)
        self.tile_forte = IndicatorTile(row_skills, "回路满", width=7)
        self.tile_absorb = IndicatorTile(row_skills, "F 吸收", width=7)

        for tile in (
            self.tile_e,
            self.tile_q,
            self.tile_r,
            self.tile_target,
            self.tile_hp,
            self.tile_forte,
            self.tile_absorb,
        ):
            tile.pack(side="left", padx=(0, 5))

        # 协奏能量条
        row_conc = ttk.Frame(card, style="Card.TFrame")
        row_conc.pack(fill="x", pady=(2, 0))

        ttk.Label(row_conc, text="协奏能量", style="Muted.TLabel", width=10).pack(side="left")
        self.concerto_bar = ttk.Progressbar(
            row_conc,
            orient="horizontal",
            mode="determinate",
            maximum=100.0,
            style="Concerto.Horizontal.TProgressbar",
        )
        self.concerto_bar.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.concerto_lbl = tk.Label(
            row_conc,
            text="0% (-)",
            bg=COLORS["card"],
            fg=COLORS["text"],
            font=(FONT_MONO, 9, "bold"),
            width=12,
            anchor="e",
        )
        self.concerto_lbl.pack(side="left", padx=(0, 6))

        self.reset_elem_btn = ttk.Button(
            row_conc,
            text="重置属性色",
            width=10,
            command=on_reset_concerto,
        )
        self.reset_elem_btn.pack(side="left")

    def _build_log_card(self) -> None:
        card = ttk.LabelFrame(self, text=" 实时运行日志 ", style="Card.TLabelframe", padding=8)
        card.pack(fill="both", expand=True)

        toolbar = ttk.Frame(card, style="Card.TFrame")
        toolbar.pack(fill="x", pady=(0, 4))

        self.frame_info_lbl = ttk.Label(toolbar, text="画面: -", style="Muted.TLabel")
        self.frame_info_lbl.pack(side="left")

        clear_btn = ttk.Button(toolbar, text="清空日志", width=8, command=self.clear_logs)
        clear_btn.pack(side="right")

        text_wrap = ttk.Frame(card, style="Card.TFrame")
        text_wrap.pack(fill="both", expand=True)

        self.log_text = tk.Text(
            text_wrap,
            bg=COLORS["log_bg"],
            fg=COLORS["text"],
            insertbackground=COLORS["text"],
            relief="flat",
            highlightbackground=COLORS["border"],
            highlightthickness=1,
            font=(FONT_MONO, 8),
            wrap="word",
            state="disabled",
            height=11,
        )
        scroll = ttk.Scrollbar(text_wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)

        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self.log_text.tag_configure("INFO", foreground="#d6dfec")
        self.log_text.tag_configure("DEBUG", foreground="#8a96aa")
        self.log_text.tag_configure("WARNING", foreground=COLORS["amber"])
        self.log_text.tag_configure("ERROR", foreground=COLORS["red"])

    def update_snapshot(self, snap: EngineSnapshot) -> None:
        """按最新 EngineSnapshot 刷新全部状态指示器。"""
        # 1. 引擎状态徽章
        if snap.engine_state == "RUNNING":
            if snap.dry_run:
                self.badge_engine.set_status("Dry-Run 预览中", "accent")
            elif snap.hotkey_running:
                self.badge_engine.set_status("实机运行中 (F8)", "green")
            else:
                self.badge_engine.set_status("已暂停 (按 F8)", "amber")
        elif snap.engine_state == "STARTING":
            self.badge_engine.set_status("启动中...", "amber")
        elif snap.engine_state == "STOPPING":
            self.badge_engine.set_status("正在停机...", "amber")
        elif snap.engine_state == "ERROR":
            self.badge_engine.set_status("启动/运行出错", "red")
        else:
            self.badge_engine.set_status("未启动", "neutral")

        # 2. 串口状态徽章
        if snap.estop_locked:
            self.badge_serial.set_status(snap.serial_status, "red")
        elif snap.serial_status.startswith("已连接"):
            self.badge_serial.set_status(snap.serial_status, "green")
        elif "Dry-Run" in snap.serial_status:
            self.badge_serial.set_status("Dry-Run (不发键)", "accent")
        else:
            self.badge_serial.set_status(snap.serial_status, "neutral")

        # 3. 前台窗口守卫徽章
        if snap.engine_state != "RUNNING":
            self.badge_fg.set_status("待机", "neutral")
        elif snap.fg_ok:
            self.badge_fg.set_status("游戏前台已放行", "green")
        else:
            proc = snap.fg_process[:18] if snap.fg_process else "非游戏窗口"
            self.badge_fg.set_status(f"已拦截 ({proc})", "amber")

        # 4. 采集与识别耗时
        if snap.engine_state == "RUNNING" and snap.fps > 0.1:
            self.badge_perf.set_status(f"{snap.fps:.1f} FPS | {snap.detect_ms:.1f}ms", "green")
        else:
            self.badge_perf.set_status("-", "neutral")

        # 4b. F8 自动化运行时长与吸收声骸数统计
        hms = format_duration(snap.active_runtime_s)
        started_hms = snap.automation_started_at[-8:] if snap.automation_started_at else ""
        runtime_text = f"{hms} (首启 {started_hms})" if started_hms else hms
        if snap.engine_state == "RUNNING" and snap.hotkey_running:
            self.badge_runtime.set_status(runtime_text, "green")
        elif snap.active_runtime_s >= 1.0 or started_hms:
            tag = "暂停" if snap.engine_state == "RUNNING" else "已停"
            self.badge_runtime.set_status(f"{runtime_text} [{tag}]", "amber")
        else:
            self.badge_runtime.set_status("00:00:00", "neutral")

        echo_count = max(0, int(snap.absorbed_echo_count))
        if echo_count > 0 and snap.active_runtime_s >= 60.0:
            rate = float(echo_count) / (snap.active_runtime_s / 3600.0)
            echo_text = f"{echo_count} 个 ({rate:.1f}/h)"
        else:
            echo_text = f"{echo_count} 个"
        self.badge_echoes.set_status(echo_text, "green" if echo_count > 0 else "neutral")

        # 5. 状态机决策与中文诊断提示
        self.phase_lbl.configure(text=snap.phase)
        self.decision_lbl.configure(text=snap.decision_text)
        self._update_diagnosis_banner(snap)
        self.frame_info_lbl.configure(
            text=f"后端: {snap.backend_name}  |  画面: {snap.frame_size}"
        )

        # 6. 在场槽位与 HUD
        for idx, tile in enumerate(self.slot_tiles):
            is_cur = snap.in_team and snap.current_slot == idx
            tile.set_active(is_cur, tone="accent")

        if snap.engine_state != "RUNNING":
            self.hud_tile.set_active(False, text="HUD 离线")
        elif snap.in_team:
            self.hud_tile.set_active(True, tone="green", text=f"队伍 HUD ({snap.team_size}人)")
        else:
            self.hud_tile.set_active(True, tone="amber", text="非队伍 HUD")

        # 7. 技能与战斗信号
        self.tile_e.set_active(snap.e_ready, tone="green")
        self.tile_q.set_active(snap.q_ready, tone="green")
        self.tile_r.set_active(snap.r_ready, tone="amber")
        self.tile_target.set_active(snap.has_target, tone="amber")
        self.tile_hp.set_active(snap.has_enemy_hp, tone="red")
        self.tile_forte.set_active(snap.forte_full, tone="accent")
        self.tile_absorb.set_active(snap.has_absorb_prompt or snap.has_pickup_f, tone="green")

        # 8. 协奏能量
        pct = max(0.0, min(100.0, snap.concerto_ratio * 100.0))
        self.concerto_bar.configure(value=pct)
        self.concerto_lbl.configure(text=f"{pct:3.0f}% ({snap.concerto_element})")

    def _update_diagnosis_banner(self, snap: EngineSnapshot) -> None:
        if snap.engine_state != "RUNNING":
            text = "提示：默认处于 Dry-Run 只读模式；实机打怪请切至「实机 ESP32-S3 HID 模式」→ 启动引擎 → 切回游戏按 F8。"
            bg, fg = COLORS["card_alt"], COLORS["muted"]
        elif snap.dry_run:
            text = "当前为 Dry-Run 只读预览（不会控制角色）。如需自动战斗，请停止引擎并改选「实机 ESP32-S3 HID 模式」。"
            bg, fg = COLORS["amber_bg"], COLORS["amber"]
        elif snap.estop_locked:
            text = "ESP32-S3 处于板载 BOOT 物理急停锁定态，请按一下开发板 BOOT 键解除锁定。"
            bg, fg = COLORS["red_bg"], COLORS["red"]
        elif not snap.hotkey_running:
            text = "实机引擎已就绪（默认暂停）：请切换到《鸣潮》游戏窗口并按 F8 开始自动战斗。"
            bg, fg = COLORS["amber_bg"], COLORS["amber"]
        elif not snap.fg_ok:
            proc = snap.fg_process or "非游戏窗口"
            text = f"前台窗口守卫已拦截（当前焦点: {proc}）：请点击《鸣潮》游戏窗口使其位于前台。"
            bg, fg = COLORS["amber_bg"], COLORS["amber"]
        elif snap.phase == "REVIVE" or snap.has_revive_dialog:
            text = "检测到角色阵亡「选择复苏物品」弹窗，正在点击「确认」自动复活..."
            bg, fg = "#1c2e4a", "#8ec0ff"
        elif snap.phase == "REWARD_CANCEL" or snap.has_reward_dialog:
            text = "检测到误触「领取奖励」弹窗，正在点击「取消」退出（防误耗结晶波片）..."
            bg, fg = COLORS["amber_bg"], COLORS["amber"]
        elif snap.phase == "POST_COMBAT_ABSORB":
            text = "正在执行战后/非战斗声骸检测（原地吸收与蚊香式螺旋寻骸），无果则直接重新挑战..."
            bg, fg = "#1c2e4a", "#8ec0ff"
        elif snap.phase == "STAGE_RESTART":
            text = "正在执行重新挑战流程：Esc → 点击「重新挑战」→ 等待关卡重进..."
            bg, fg = "#1c2e4a", "#8ec0ff"
        elif snap.has_retry_dialog:
            text = "检测到副本「确认离开 / 重新挑战」弹窗（可验证识别或在重新挑战模式下自动点击）。"
            bg, fg = "#1c2e4a", "#8ec0ff"
        elif not snap.in_team and snap.phase != "LIBERATION_WAIT":
            text = "未识别到右侧队伍 1/2/3 数字 HUD（可能处于菜单、弹窗或过场动画中），已暂停输出。"
            bg, fg = COLORS["amber_bg"], COLORS["amber"]
        elif snap.phase == "IDLE":
            if "WAIT_BOSS_HP" in snap.decision_text:
                text = f"重新挑战后正在等待 Boss 登场血条：{snap.decision_text}（检测到血条立即开打）。"
            elif "WAIT_RESTART_COOLDOWN" in snap.decision_text:
                text = f"重新挑战冷却重试中：{snap.decision_text}（冷却结束后自动重试 Esc 重新挑战）。"
            elif "WAIT_IDLE_SEARCH" in snap.decision_text:
                text = f"非战斗态观察中：{snap.decision_text}（超时无战况将自动蚊香移动检测声骸并重新挑战）。"
            else:
                mode_labels = {
                    "restart_challenge": "重新挑战模式",
                    "restart_challenge_intro_wait": "重新挑战（前摇等血条）模式",
                    "respawn_in_place": "原地刷新模式",
                }
                mode_label = mode_labels.get(snap.farm_mode, "原地刷新模式")
                text = f"等待战斗信号（当前：{mode_label}）：开怪或按鼠标中键锁敌后将自动开打。"
            bg, fg = "#1c2e4a", "#8ec0ff"
        else:
            text = f"自动执行中：{snap.decision_text}"
            bg, fg = COLORS["green_bg"], COLORS["green"]

        self.diag_lbl.configure(text=text, bg=bg, fg=fg)

    def append_log(self, levelno: int, message: str) -> None:
        tag = "INFO"
        if levelno >= logging.ERROR:
            tag = "ERROR"
        elif levelno >= logging.WARNING:
            tag = "WARNING"
        elif levelno <= logging.DEBUG:
            tag = "DEBUG"

        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n", tag)
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > _MAX_LOG_LINES:
            self.log_text.delete("1.0", f"{line_count - _MAX_LOG_LINES}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_logs(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
