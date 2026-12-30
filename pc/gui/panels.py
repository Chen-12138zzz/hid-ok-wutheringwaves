"""左侧配置面板：运行模式、硬件串口、采集参数与战斗/声骸吸收策略。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, List, Optional, Tuple

from pc.combat.config import FarmMode

from .config_store import GuiSettings, format_rotation_text, parse_rotation_text
from .theme import COLORS

_FARM_MODE_OPTIONS: List[Tuple[str, str]] = [
    (FarmMode.RESPAWN_IN_PLACE.value, "原地刷新（大世界/原地等待）"),
    (FarmMode.RESTART_CHALLENGE.value, "重新挑战（副本 Esc -> 重新挑战）"),
    (FarmMode.RESTART_CHALLENGE_INTRO_WAIT.value, "重新挑战（前摇等血条）"),
]


class ConfigPanel(ttk.Frame):
    """左侧参数设置区域，支持读取/应用到 GuiSettings 及运行期锁定。"""

    def __init__(
        self,
        parent: tk.Widget,
        initial: GuiSettings,
        ports: List[str],
        monitors: List[Tuple[Optional[int], str]],
        on_refresh_ports: Callable[[], None],
        on_probe_serial: Callable[[], None],
        on_save_config: Callable[[], None],
        on_open_calibrator: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._monitors = monitors
        self._editable_widgets: List[tk.Widget] = []

        # 绑定变量
        self.dry_run_var = tk.BooleanVar(value=initial.dry_run)
        self.preview_var = tk.BooleanVar(value=initial.show_preview)
        self.debug_var = tk.BooleanVar(value=initial.debug_log)
        self.port_var = tk.StringVar(value=initial.port)
        self.baud_var = tk.StringVar(value=str(initial.baudrate))
        self.backend_var = tk.StringVar(value=initial.backend)
        self.monitor_var = tk.StringVar(value=self._label_for_monitor(initial.monitor))
        self.fps_var = tk.IntVar(value=initial.fps)

        self.rotation_var = tk.StringVar(value=format_rotation_text(initial.rotation_order))
        self.enable_echo_var = tk.BooleanVar(value=initial.enable_echo)
        self.max_on_field_var = tk.DoubleVar(value=initial.max_on_field_s)
        self.absorb_enabled_var = tk.BooleanVar(value=initial.absorb_enabled)
        self.absorb_walk_var = tk.BooleanVar(value=initial.absorb_search_walk)
        self.absorb_loops_var = tk.IntVar(value=initial.absorb_spiral_loops)
        self.absorb_max_search_var = tk.DoubleVar(value=initial.absorb_max_search_s)
        self.zoom_out_var = tk.BooleanVar(value=initial.zoom_out_on_combat_start)
        self.farm_mode_var = tk.StringVar(value=self._label_for_farm_mode(initial.farm_mode))
        self.boss_intro_wait_var = tk.DoubleVar(value=initial.boss_intro_wait_s)
        self.walk_after_reload_var = tk.BooleanVar(value=initial.walk_forward_after_reload)

        self._build_mode_card()
        self._build_hardware_card(ports, on_refresh_ports, on_probe_serial)
        self._build_combat_card()
        self._build_tools_bar(on_save_config, on_open_calibrator)

    def _label_for_monitor(self, monitor_idx: Optional[int]) -> str:
        for idx, label in self._monitors:
            if idx == monitor_idx:
                return label
        return self._monitors[0][1] if self._monitors else "自动追踪窗口"

    def _monitor_for_label(self, label: str) -> Optional[int]:
        for idx, text in self._monitors:
            if text == label:
                return idx
        return None

    @staticmethod
    def _label_for_farm_mode(mode_value: str) -> str:
        for val, label in _FARM_MODE_OPTIONS:
            if val == mode_value:
                return label
        return _FARM_MODE_OPTIONS[0][1]

    @staticmethod
    def _farm_mode_for_label(label: str) -> str:
        for val, text in _FARM_MODE_OPTIONS:
            if text == label:
                return val
        return FarmMode.RESPAWN_IN_PLACE.value

    def _track(self, widget: tk.Widget) -> tk.Widget:
        self._editable_widgets.append(widget)
        return widget

    def _build_mode_card(self) -> None:
        card = ttk.LabelFrame(self, text=" 运行模式 ", style="Card.TLabelframe", padding=(10, 6))
        card.pack(fill="x", pady=(0, 6))

        r1 = self._track(
            ttk.Radiobutton(
                card,
                text="Dry-Run 只读预览（严禁下发键鼠，安全验证）",
                variable=self.dry_run_var,
                value=True,
                style="Card.TRadiobutton",
            )
        )
        r1.pack(anchor="w", pady=(0, 2))

        r2 = self._track(
            ttk.Radiobutton(
                card,
                text="实机 ESP32-S3 HID 模式（默认暂停，按 F8 启动）",
                variable=self.dry_run_var,
                value=False,
                style="Card.TRadiobutton",
            )
        )
        r2.pack(anchor="w", pady=(0, 4))

        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x")
        c1 = self._track(
            ttk.Checkbutton(
                row,
                text="开启 OpenCV 叠加窗",
                variable=self.preview_var,
                style="Card.TCheckbutton",
            )
        )
        c1.pack(side="left", padx=(0, 12))
        c2 = self._track(
            ttk.Checkbutton(
                row,
                text="DEBUG 详细日志",
                variable=self.debug_var,
                style="Card.TCheckbutton",
            )
        )
        c2.pack(side="left")

    def _build_hardware_card(
        self,
        ports: List[str],
        on_refresh_ports: Callable[[], None],
        on_probe_serial: Callable[[], None],
    ) -> None:
        card = ttk.LabelFrame(self, text=" 串口与画面采集 ", style="Card.TLabelframe", padding=(10, 6))
        card.pack(fill="x", pady=(0, 6))
        card.columnconfigure(1, weight=1)

        ttk.Label(card, text="ESP32 串口", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=2)
        port_row = ttk.Frame(card, style="Card.TFrame")
        port_row.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=2)

        self.port_combo = ttk.Combobox(port_row, textvariable=self.port_var, values=ports, width=11)
        self._track(self.port_combo)
        self.port_combo.pack(side="left", fill="x", expand=True)

        refresh_btn = ttk.Button(port_row, text="刷新", width=5, command=on_refresh_ports)
        self._track(refresh_btn)
        refresh_btn.pack(side="left", padx=(4, 0))

        self.probe_btn = ttk.Button(port_row, text="PING", width=5, command=on_probe_serial)
        self._track(self.probe_btn)
        self.probe_btn.pack(side="left", padx=(4, 0))

        ttk.Label(card, text="波特率", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=2)
        baud_combo = ttk.Combobox(
            card,
            textvariable=self.baud_var,
            values=("921600", "460800", "115200"),
            width=12,
        )
        self._track(baud_combo)
        baud_combo.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=2)

        ttk.Label(card, text="采集后端", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=2)
        backend_combo = ttk.Combobox(
            card,
            textvariable=self.backend_var,
            values=("auto", "dxgi", "wgc"),
            state="readonly",
        )
        self._track(backend_combo)
        backend_combo.grid(row=2, column=1, sticky="ew", padx=(8, 0), pady=2)

        ttk.Label(card, text="采集显示器", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=2)
        mon_labels = [label for _, label in self._monitors]
        mon_combo = ttk.Combobox(
            card,
            textvariable=self.monitor_var,
            values=mon_labels,
            state="readonly",
        )
        self._track(mon_combo)
        mon_combo.grid(row=3, column=1, sticky="ew", padx=(8, 0), pady=2)

        ttk.Label(card, text="目标帧率", style="Card.TLabel").grid(row=4, column=0, sticky="w", pady=2)
        fps_spin = ttk.Spinbox(card, from_=10, to=60, increment=5, textvariable=self.fps_var, width=8)
        self._track(fps_spin)
        fps_spin.grid(row=4, column=1, sticky="w", padx=(8, 0), pady=2)

    def _build_combat_card(self) -> None:
        card = ttk.LabelFrame(self, text=" 战斗轮切与声骸吸收 ", style="Card.TLabelframe", padding=(10, 6))
        card.pack(fill="x", pady=(0, 6))
        card.columnconfigure(1, weight=1)

        ttk.Label(card, text="轮切顺序", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=2)
        rot_entry = ttk.Entry(card, textvariable=self.rotation_var)
        self._track(rot_entry)
        rot_entry.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=2)

        ttk.Label(card, text="最大站场(秒)", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=2)
        onfield_spin = ttk.Spinbox(
            card,
            from_=2.0,
            to=20.0,
            increment=0.5,
            textvariable=self.max_on_field_var,
            width=8,
        )
        self._track(onfield_spin)
        onfield_spin.grid(row=1, column=1, sticky="w", padx=(8, 0), pady=2)

        ttk.Label(card, text="刷怪模式", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=2)
        farm_combo = ttk.Combobox(
            card,
            textvariable=self.farm_mode_var,
            values=[label for _, label in _FARM_MODE_OPTIONS],
            state="readonly",
        )
        self._track(farm_combo)
        farm_combo.grid(row=2, column=1, sticky="ew", padx=(8, 0), pady=2)

        ttk.Label(card, text="前摇等血条", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=2)
        intro_row = ttk.Frame(card, style="Card.TFrame")
        intro_row.grid(row=3, column=1, sticky="ew", padx=(8, 0), pady=2)
        intro_spin = ttk.Spinbox(
            intro_row,
            from_=3.0,
            to=30.0,
            increment=1.0,
            textvariable=self.boss_intro_wait_var,
            width=5,
        )
        self._track(intro_spin)
        intro_spin.pack(side="left")
        ttk.Label(
            intro_row,
            text="秒（重进后检测到血条即开打）",
            style="Muted.TLabel",
        ).pack(side="left", padx=(4, 0))

        ttk.Label(card, text="蚊香范围", style="Card.TLabel").grid(row=4, column=0, sticky="w", pady=2)
        spiral_row = ttk.Frame(card, style="Card.TFrame")
        spiral_row.grid(row=4, column=1, sticky="ew", padx=(8, 0), pady=2)

        loops_spin = ttk.Spinbox(
            spiral_row,
            from_=1,
            to=6,
            increment=1,
            textvariable=self.absorb_loops_var,
            width=4,
        )
        self._track(loops_spin)
        loops_spin.pack(side="left")
        ttk.Label(spiral_row, text="圈   上限", style="Card.TLabel").pack(side="left", padx=(4, 4))

        max_s_spin = ttk.Spinbox(
            spiral_row,
            from_=5.0,
            to=60.0,
            increment=2.0,
            textvariable=self.absorb_max_search_var,
            width=5,
        )
        self._track(max_s_spin)
        max_s_spin.pack(side="left")
        ttk.Label(spiral_row, text="秒", style="Card.TLabel").pack(side="left", padx=(4, 0))

        checks = [
            ("自动释放声骸技能 (Q)", self.enable_echo_var),
            ("战后自动按 F 吸收声骸", self.absorb_enabled_var),
            ("原地未见声骸时启用走位绕圈寻骸", self.absorb_walk_var),
            ("重进关卡后自动前移 W 靠近 Boss", self.walk_after_reload_var),
            ("进战时滚轮拉远镜头", self.zoom_out_var),
        ]
        for idx, (label, var) in enumerate(checks, start=5):
            chk = ttk.Checkbutton(card, text=label, variable=var, style="Card.TCheckbutton")
            self._track(chk)
            chk.grid(row=idx, column=0, columnspan=2, sticky="w", pady=1)

    def _build_tools_bar(
        self,
        on_save_config: Callable[[], None],
        on_open_calibrator: Callable[[], None],
    ) -> None:
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(2, 0))

        self.save_btn = ttk.Button(bar, text="保存配置到 YAML", command=on_save_config)
        self._track(self.save_btn)
        self.save_btn.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.roi_btn = ttk.Button(bar, text="打开 ROI 校准工具", command=on_open_calibrator)
        self.roi_btn.pack(side="left", fill="x", expand=True)

        tip = tk.Label(
            self,
            text="快捷键：F8 启动/暂停   |   F9 安全停止   |   板载 BOOT 物理急停",
            bg=COLORS["bg"],
            fg=COLORS["muted"],
            font=("Microsoft YaHei UI", 8),
            anchor="w",
        )
        tip.pack(fill="x", pady=(5, 0))

    def set_ports(self, ports: List[str]) -> None:
        self.port_combo.configure(values=ports)
        if self.port_var.get() not in ports and ports:
            self.port_var.set(ports[0])

    def set_locked(self, locked: bool) -> None:
        """引擎运行期间锁定配置项，避免中途参数错位。"""
        state = "disabled" if locked else "normal"
        readonly_vars = {str(self.backend_var), str(self.monitor_var), str(self.farm_mode_var)}
        for w in self._editable_widgets:
            if isinstance(w, ttk.Combobox) and not locked:
                if str(w.cget("textvariable")) in readonly_vars:
                    w.configure(state="readonly")
                    continue
            w.configure(state=state)

    def collect_settings(self) -> GuiSettings:
        """校验并收集当前表单配置为 GuiSettings。"""
        order = parse_rotation_text(self.rotation_var.get())
        baud = int(self.baud_var.get().strip())
        if baud <= 0:
            raise ValueError("波特率必须为正整数")
        fps = max(5, min(60, int(self.fps_var.get())))
        max_on_field = float(self.max_on_field_var.get())
        if max_on_field < 1.0:
            raise ValueError("最大站场秒数不能小于 1.0 秒")
        spiral_loops = int(self.absorb_loops_var.get())
        if spiral_loops < 1 or spiral_loops > 10:
            raise ValueError("蚊香检测圈数需在 1～10 之间")
        max_search_s = float(self.absorb_max_search_var.get())
        if max_search_s < 2.0:
            raise ValueError("蚊香搜索上限不能小于 2.0 秒")
        boss_intro_wait_s = float(self.boss_intro_wait_var.get())
        if boss_intro_wait_s < 1.0:
            raise ValueError("前摇等血条时长不能小于 1.0 秒")

        return GuiSettings(
            dry_run=bool(self.dry_run_var.get()),
            show_preview=bool(self.preview_var.get()),
            debug_log=bool(self.debug_var.get()),
            backend=self.backend_var.get().strip() or "auto",
            monitor=self._monitor_for_label(self.monitor_var.get()),
            fps=fps,
            port=self.port_var.get().strip() or "auto",
            baudrate=baud,
            rotation_order=order,
            enable_echo=bool(self.enable_echo_var.get()),
            max_on_field_s=max_on_field,
            absorb_enabled=bool(self.absorb_enabled_var.get()),
            absorb_search_walk=bool(self.absorb_walk_var.get()),
            absorb_spiral_loops=spiral_loops,
            absorb_max_search_s=max_search_s,
            zoom_out_on_combat_start=bool(self.zoom_out_var.get()),
            farm_mode=self._farm_mode_for_label(self.farm_mode_var.get()),
            walk_forward_after_reload=bool(self.walk_after_reload_var.get()),
            boss_intro_wait_s=boss_intro_wait_s,
        )
