"""会话级运行统计：累计 F8 自动化开启时长、首次开启时间、吸收声骸数与 CSV 历史落盘。"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Callable, Optional

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SESSION_HISTORY_CSV = _REPO_ROOT / "logs" / "session_history.csv"

_CSV_HEADERS = (
    "ended_at",
    "first_f8_started_at",
    "f8_active_seconds",
    "f8_active_hms",
    "absorbed_echoes",
    "echoes_per_hour",
    "farm_mode",
    "dry_run",
)


def format_duration(seconds: float) -> str:
    """将秒数格式化为 HH:MM:SS（支持超过 99 小时）。"""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


@dataclass(frozen=True)
class SessionStatsSnapshot:
    """会话统计只读快照（供 GUI、CLI 日志与 OpenCV 叠加窗消费）。"""

    active_runtime_s: float = 0.0
    is_timing: bool = False
    first_started_at: str = ""
    absorbed_echoes: int = 0

    @property
    def active_runtime_text(self) -> str:
        return format_duration(self.active_runtime_s)

    @property
    def echoes_per_hour(self) -> float:
        if self.active_runtime_s < 1.0 or self.absorbed_echoes <= 0:
            return 0.0
        return float(self.absorbed_echoes) / (self.active_runtime_s / 3600.0)


class SessionStats:
    """线程安全的会话统计记录器。

    - 仅在 F8 自动化开启期间累计运行时间（暂停/退出自动冻结计时，恢复后无缝续计）；
    - 累计成功吸收声骸数（不受暂停或切窗重置 FSM 影响）；
    - 会话结束时可将有效记录追加写入 UTF-8-SIG CSV 历史文件便于事后复盘。
    """

    def __init__(
        self,
        clock_fn: Callable[[], float] = time.monotonic,
        wall_now_fn: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._clock = clock_fn
        self._wall_now = wall_now_fn
        self._lock = threading.Lock()
        self._accumulated_s: float = 0.0
        self._active_since: Optional[float] = None
        self._first_started_at: str = ""
        self._absorbed_echoes: int = 0

    def set_automation_active(self, active: bool) -> SessionStatsSnapshot:
        """同步 F8 自动化开启/暂停状态（幂等）。"""
        now_mono = self._clock()
        with self._lock:
            if active:
                if self._active_since is None:
                    self._active_since = now_mono
                    if not self._first_started_at:
                        self._first_started_at = self._wall_now().strftime("%Y-%m-%d %H:%M:%S")
            else:
                if self._active_since is not None:
                    self._accumulated_s += max(0.0, now_mono - self._active_since)
                    self._active_since = None
            return self._snapshot_locked(now_mono)

    def record_echo_absorbed(self, count: int = 1) -> SessionStatsSnapshot:
        """记录成功吸收声骸次数，返回更新后的快照。"""
        delta = max(0, int(count))
        now_mono = self._clock()
        with self._lock:
            self._absorbed_echoes += delta
            return self._snapshot_locked(now_mono)

    def reset(self, *, keep_timing: bool = False) -> SessionStatsSnapshot:
        """清零累计时长与声骸计数。

        当 `keep_timing=True` 且当前正处于 F8 开启计时中时，从当前时刻起重新开始计时。
        """
        now_mono = self._clock()
        with self._lock:
            was_timing = self._active_since is not None
            self._accumulated_s = 0.0
            self._absorbed_echoes = 0
            if keep_timing and was_timing:
                self._active_since = now_mono
                self._first_started_at = self._wall_now().strftime("%Y-%m-%d %H:%M:%S")
            else:
                self._active_since = None
                self._first_started_at = ""
            return self._snapshot_locked(now_mono)

    def snapshot(self) -> SessionStatsSnapshot:
        """返回包含实时计时增量的只读统计快照。"""
        now_mono = self._clock()
        with self._lock:
            return self._snapshot_locked(now_mono)

    def _snapshot_locked(self, now_mono: float) -> SessionStatsSnapshot:
        total_s = self._accumulated_s
        if self._active_since is not None:
            total_s += max(0.0, now_mono - self._active_since)
        return SessionStatsSnapshot(
            active_runtime_s=total_s,
            is_timing=self._active_since is not None,
            first_started_at=self._first_started_at,
            absorbed_echoes=self._absorbed_echoes,
        )

    def format_summary(self) -> str:
        """生成适合日志展示的一行中文统计摘要。"""
        snap = self.snapshot()
        parts = [f"F8 自动化开启时长 {snap.active_runtime_text}"]
        if snap.first_started_at:
            parts.append(f"首次开启 {snap.first_started_at}")
        echo_part = f"累计吸收声骸 {snap.absorbed_echoes} 个"
        if snap.active_runtime_s >= 60.0 and snap.absorbed_echoes > 0:
            echo_part += f"（{snap.echoes_per_hour:.1f} 个/小时）"
        parts.append(echo_part)
        return "，".join(parts)

    def append_csv_record(
        self,
        csv_path: Path = DEFAULT_SESSION_HISTORY_CSV,
        *,
        farm_mode: str = "",
        dry_run: bool = False,
        min_runtime_s: float = 1.0,
    ) -> Optional[Path]:
        """当存在有效运行记录（时长 >= min_runtime_s 或吸收声骸 > 0）时追加写入 CSV。"""
        snap = self.snapshot()
        if snap.active_runtime_s < min_runtime_s and snap.absorbed_echoes <= 0:
            return None

        target = Path(csv_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        write_header = not target.exists() or target.stat().st_size == 0
        ended_at = self._wall_now().strftime("%Y-%m-%d %H:%M:%S")
        rate_str = (
            f"{snap.echoes_per_hour:.2f}"
            if snap.active_runtime_s >= 1.0 and snap.absorbed_echoes > 0
            else "0.00"
        )
        row = (
            ended_at,
            snap.first_started_at,
            f"{snap.active_runtime_s:.1f}",
            snap.active_runtime_text,
            str(snap.absorbed_echoes),
            rate_str,
            farm_mode,
            "true" if dry_run else "false",
        )
        with target.open("a", encoding="utf-8-sig", newline="") as fp:
            writer = csv.writer(fp)
            if write_header:
                writer.writerow(_CSV_HEADERS)
            writer.writerow(row)
        return target
