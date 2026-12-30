"""轻量现代暗色 ttk 主题与实时状态看板小组件。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

COLORS = {
    "bg": "#16191f",
    "card": "#20252e",
    "card_alt": "#262c37",
    "border": "#333b49",
    "text": "#e7edf6",
    "muted": "#95a1b3",
    "accent": "#4c8bf5",
    "accent_hover": "#629bff",
    "green": "#2ecc71",
    "green_bg": "#1b3a2b",
    "amber": "#f5a623",
    "amber_bg": "#3c3018",
    "red": "#e5534b",
    "red_bg": "#3d2022",
    "inactive_bg": "#282e39",
    "inactive_fg": "#7d889a",
    "log_bg": "#12151a",
}

FONT_FAMILY = "Microsoft YaHei UI"
FONT_MONO = "Consolas"


def apply_dark_theme(root: tk.Tk) -> ttk.Style:
    """配置清爽、高对比度的暗色系 ttk 风格。"""
    root.configure(bg=COLORS["bg"])
    style = ttk.Style(root)
    style.theme_use("clam")

    style.configure(
        ".",
        background=COLORS["bg"],
        foreground=COLORS["text"],
        font=(FONT_FAMILY, 9),
    )
    style.configure("TFrame", background=COLORS["bg"])
    style.configure("Card.TFrame", background=COLORS["card"])
    style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["text"])
    style.configure("Card.TLabel", background=COLORS["card"], foreground=COLORS["text"])
    style.configure(
        "Muted.TLabel",
        background=COLORS["card"],
        foreground=COLORS["muted"],
        font=(FONT_FAMILY, 8),
    )
    style.configure(
        "CardTitle.TLabel",
        background=COLORS["card"],
        foreground=COLORS["text"],
        font=(FONT_FAMILY, 10, "bold"),
    )
    style.configure(
        "HeaderTitle.TLabel",
        background=COLORS["bg"],
        foreground=COLORS["text"],
        font=(FONT_FAMILY, 13, "bold"),
    )
    style.configure(
        "HeaderSub.TLabel",
        background=COLORS["bg"],
        foreground=COLORS["muted"],
        font=(FONT_FAMILY, 9),
    )
    style.configure(
        "Card.TLabelframe",
        background=COLORS["card"],
        bordercolor=COLORS["border"],
        lightcolor=COLORS["border"],
        darkcolor=COLORS["border"],
        borderwidth=1,
        relief="solid",
    )
    style.configure(
        "Card.TLabelframe.Label",
        background=COLORS["card"],
        foreground="#b8c4d9",
        font=(FONT_FAMILY, 9, "bold"),
    )

    # 按钮样式
    style.configure(
        "TButton",
        background=COLORS["card_alt"],
        foreground=COLORS["text"],
        bordercolor=COLORS["border"],
        lightcolor=COLORS["card_alt"],
        darkcolor=COLORS["card_alt"],
        padding=(10, 6),
        font=(FONT_FAMILY, 9),
    )
    style.map(
        "TButton",
        background=[("active", "#313948"), ("disabled", "#1d2129")],
        foreground=[("disabled", "#616b7a")],
    )

    style.configure(
        "Primary.TButton",
        background=COLORS["accent"],
        foreground="#ffffff",
        bordercolor=COLORS["accent"],
        padding=(14, 7),
        font=(FONT_FAMILY, 9, "bold"),
    )
    style.map(
        "Primary.TButton",
        background=[("active", COLORS["accent_hover"]), ("disabled", "#2c3d59")],
        foreground=[("disabled", "#8fa4c8")],
    )

    style.configure(
        "Danger.TButton",
        background=COLORS["red"],
        foreground="#ffffff",
        bordercolor=COLORS["red"],
        padding=(12, 7),
        font=(FONT_FAMILY, 9, "bold"),
    )
    style.map(
        "Danger.TButton",
        background=[("active", "#f06860"), ("disabled", "#4a2729")],
        foreground=[("disabled", "#9b6b6e")],
    )

    style.configure(
        "Warn.TButton",
        background="#b87a16",
        foreground="#ffffff",
        bordercolor="#b87a16",
        padding=(12, 7),
        font=(FONT_FAMILY, 9, "bold"),
    )
    style.map(
        "Warn.TButton",
        background=[("active", COLORS["amber"]), ("disabled", "#45361d")],
        foreground=[("disabled", "#9a8560")],
    )

    # 复选框 / 单选 / 输入框 / 下拉框
    style.configure(
        "Card.TCheckbutton",
        background=COLORS["card"],
        foreground=COLORS["text"],
        indicatorcolor=COLORS["card_alt"],
        indicatordiameter=14,
    )
    style.map(
        "Card.TCheckbutton",
        background=[("active", COLORS["card"])],
        indicatorcolor=[("selected", COLORS["accent"]), ("active", "#384152")],
    )

    style.configure(
        "Card.TRadiobutton",
        background=COLORS["card"],
        foreground=COLORS["text"],
        indicatorcolor=COLORS["card_alt"],
    )
    style.map(
        "Card.TRadiobutton",
        background=[("active", COLORS["card"])],
        indicatorcolor=[("selected", COLORS["accent"])],
    )

    style.configure(
        "TEntry",
        fieldbackground=COLORS["log_bg"],
        foreground=COLORS["text"],
        bordercolor=COLORS["border"],
        insertcolor=COLORS["text"],
        padding=(6, 4),
    )
    style.configure(
        "TSpinbox",
        fieldbackground=COLORS["log_bg"],
        foreground=COLORS["text"],
        bordercolor=COLORS["border"],
        arrowcolor=COLORS["text"],
        padding=(5, 3),
    )
    style.configure(
        "TCombobox",
        fieldbackground=COLORS["log_bg"],
        background=COLORS["card_alt"],
        foreground=COLORS["text"],
        bordercolor=COLORS["border"],
        arrowcolor=COLORS["text"],
        padding=(5, 3),
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", COLORS["log_bg"])],
        foreground=[("readonly", COLORS["text"])],
        selectbackground=[("readonly", COLORS["accent"])],
    )

    style.configure(
        "Concerto.Horizontal.TProgressbar",
        troughcolor=COLORS["log_bg"],
        background=COLORS["accent"],
        bordercolor=COLORS["border"],
        lightcolor=COLORS["accent"],
        darkcolor=COLORS["accent"],
        thickness=14,
    )

    return style


class StatusBadge(tk.Frame):
    """带彩色小圆点与标题的状态徽章。"""

    def __init__(self, parent: tk.Widget, title: str, initial: str = "-") -> None:
        super().__init__(
            parent,
            bg=COLORS["card_alt"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
            padx=10,
            pady=6,
        )
        self._title = tk.Label(
            self,
            text=title,
            bg=COLORS["card_alt"],
            fg=COLORS["muted"],
            font=(FONT_FAMILY, 8),
            anchor="w",
        )
        self._title.pack(fill="x")

        row = tk.Frame(self, bg=COLORS["card_alt"])
        row.pack(fill="x", pady=(3, 0))

        self._dot = tk.Label(
            row,
            text="●",
            bg=COLORS["card_alt"],
            fg=COLORS["inactive_fg"],
            font=(FONT_FAMILY, 9),
        )
        self._dot.pack(side="left", padx=(0, 5))

        self._val = tk.Label(
            row,
            text=initial,
            bg=COLORS["card_alt"],
            fg=COLORS["text"],
            font=(FONT_FAMILY, 9, "bold"),
            anchor="w",
        )
        self._val.pack(side="left", fill="x", expand=True)

    def set_status(self, text: str, tone: str = "neutral") -> None:
        color_map = {
            "green": COLORS["green"],
            "amber": COLORS["amber"],
            "red": COLORS["red"],
            "accent": COLORS["accent"],
            "neutral": COLORS["inactive_fg"],
        }
        dot_color = color_map.get(tone, COLORS["inactive_fg"])
        self._dot.configure(fg=dot_color)
        self._val.configure(text=text)


class IndicatorTile(tk.Label):
    """高亮方块指示器（用于技能就绪、在场角色槽位、战斗信号）。"""

    def __init__(self, parent: tk.Widget, text: str, width: int = 8) -> None:
        super().__init__(
            parent,
            text=text,
            width=width,
            bg=COLORS["inactive_bg"],
            fg=COLORS["inactive_fg"],
            font=(FONT_FAMILY, 9, "bold"),
            relief="flat",
            padx=6,
            pady=6,
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )

    def set_active(self, active: bool, tone: str = "green", text: str | None = None) -> None:
        if text is not None:
            self.configure(text=text)
        if not active:
            self.configure(
                bg=COLORS["inactive_bg"],
                fg=COLORS["inactive_fg"],
                highlightbackground=COLORS["border"],
            )
            return

        palette = {
            "green": (COLORS["green_bg"], COLORS["green"], COLORS["green"]),
            "amber": (COLORS["amber_bg"], COLORS["amber"], COLORS["amber"]),
            "red": (COLORS["red_bg"], COLORS["red"], COLORS["red"]),
            "accent": ("#1c2e4a", "#7cb2ff", COLORS["accent"]),
        }
        bg, fg, bd = palette.get(tone, palette["green"])
        self.configure(bg=bg, fg=fg, highlightbackground=bd)
