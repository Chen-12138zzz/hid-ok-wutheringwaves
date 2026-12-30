"""第 1 阶段：ESP32-S3 串口与 USB HID 安全联调工具。

用法示例（建议在项目根目录执行）：
    python -m pc.tools.test_hid_serial --mode ping
    python -m pc.tools.test_hid_serial --mode keyboard --process notepad.exe
    python -m pc.tools.test_hid_serial --mode mouse --process notepad.exe
    python -m pc.tools.test_hid_serial --mode watchdog --process notepad.exe
    python -m pc.tools.test_hid_serial --mode estop
    python -m pc.tools.test_hid_serial --mode all --process notepad.exe --dry-run
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import logging
import os
from pathlib import Path
import signal
import sys
import time
from typing import Iterable, Optional

# 允许直接以脚本方式运行：python pc/tools/test_hid_serial.py
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pc.hid import (  # noqa: E402
    HidTransport,
    HumanizedConfig,
    HumanizedController,
    MouseButton,
    NackInfo,
    ProtoError,
    list_candidate_ports,
)

DEFAULT_CONFIG_PATH = _REPO_ROOT / "pc" / "config" / "hardware.yaml"

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def get_foreground_process_name() -> str:
    """读取当前 Windows 前台窗口对应的进程文件名（小写，例如 notepad.exe）。"""
    if sys.platform != "win32":
        return ""

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""

    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""

    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""

    try:
        buf_len = wintypes.DWORD(260)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return Path(buf.value).name.lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def make_process_guard(allowed_processes: Iterable[str]):
    """构造前台窗口进程白名单校验函数。"""
    allowed = {name.strip().lower() for name in allowed_processes if name.strip()}

    def _guard() -> bool:
        return get_foreground_process_name() in allowed

    return _guard


def wait_for_foreground(allowed_processes: Iterable[str], timeout_s: float = 30.0) -> bool:
    """等待用户将焦点切换至白名单目标窗口（如记事本）。"""
    allowed = sorted({name.strip().lower() for name in allowed_processes if name.strip()})
    print(f"\n[安全门禁] 请在 {timeout_s:.0f} 秒内点击切换到目标窗口: {', '.join(allowed)}")

    deadline = time.monotonic() + timeout_s
    last_proc = None
    while time.monotonic() < deadline:
        proc = get_foreground_process_name()
        if proc in allowed:
            print(f"[安全门禁] 已命中目标前台窗口: {proc}，0.6 秒后开始执行...")
            time.sleep(0.6)
            return get_foreground_process_name() in allowed
        if proc != last_proc:
            print(f"  当前前台窗口: {proc or '<未知>'}（等待切换至 {allowed[0]}...）")
            last_proc = proc
        time.sleep(0.25)

    print("[安全门禁] 等待超时，已取消本次输入测试。")
    return False


def run_ping_test(transport: HidTransport) -> None:
    print("\n=== [1] PING -> PONG 握手测试 ===")
    pong = transport.ping(timeout_s=0.6)
    print(
        f"握手成功: port={transport.port}, proto_ver={pong.proto_ver}, "
        f"estop_locked={pong.estop_locked}, watchdog_tripped={pong.watchdog_tripped}"
    )


def run_keyboard_test(ctrl: HumanizedController, allowed: list[str]) -> None:
    print("\n=== [2] 键盘随机时长短按 / 长按测试 ===")
    if not ctrl.transport.dry_run and not wait_for_foreground(allowed):
        return

    keys = ["1", "2", "3", "e", "q", "r", "space"]
    for key in keys:
        ok, hold_ms = ctrl.key_tap(key)
        print(f"  KEY_TAP({key!r}): sent={ok}, hold_ms={hold_ms}")
        if not ok and not ctrl.transport.dry_run:
            print("  [中断] 前台窗口已离开白名单，停止键盘测试。")
            return
        ctrl.wait_action_gap()

    print("  测试键盘长按 'a' (~650 ms)...")
    ok, hold_ms = ctrl.key_hold("a", duration_ms=650.0)
    print(f"  KEY_HOLD('a'): sent={ok}, hold_ms={hold_ms}")


def run_mouse_test(ctrl: HumanizedController, allowed: list[str]) -> None:
    print("\n=== [3] 鼠标点击抖动 / 贝塞尔加减速相对移动 / 滚轮测试 ===")
    if not ctrl.transport.dry_run and not wait_for_foreground(allowed):
        return

    # 1. 大位移往返移动，校验累计整型位移误差为 0
    for target_dx, target_dy in ((320, 140), (-320, -140)):
        ok, steps = ctrl.mouse_move_smooth(target_dx, target_dy)
        sum_dx = sum(s.dx for s in steps)
        sum_dy = sum(s.dy for s in steps)
        print(
            f"  MOUSE_MOVE({target_dx:+d}, {target_dy:+d}): sent={ok}, "
            f"steps={len(steps)}, sum=({sum_dx:+d}, {sum_dy:+d}), "
            f"err=({sum_dx - target_dx}, {sum_dy - target_dy})"
        )
        if not ok and not ctrl.transport.dry_run:
            print("  [中断] 前台窗口已离开白名单，停止鼠标测试。")
            return
        ctrl.wait_action_gap()

    # 2. 左/中/右键随机时长点击（左键含微颤）
    for label, btn in (
        ("LEFT", MouseButton.LEFT),
        ("MIDDLE", MouseButton.MIDDLE),
        ("RIGHT", MouseButton.RIGHT),
    ):
        ok, hold_ms = ctrl.mouse_click(button=btn)
        print(f"  MOUSE_CLICK({label}): sent={ok}, hold_ms={hold_ms}")
        if not ok and not ctrl.transport.dry_run:
            print("  [中断] 前台窗口已离开白名单，停止鼠标测试。")
            return
        ctrl.wait_action_gap()

    # 3. 滚轮随机间隔单步拆发
    for delta in (4, -4):
        ok = ctrl.mouse_wheel_smooth(delta)
        print(f"  MOUSE_WHEEL({delta:+d}): sent={ok}")
        if not ok and not ctrl.transport.dry_run:
            return
        ctrl.wait_action_gap()


def run_watchdog_test(
    transport: HidTransport,
    allowed: list[str],
    simulate_crash: bool = False,
) -> None:
    print("\n=== [4] 500 ms 硬件看门狗超时自动清键测试 ===")
    if transport.dry_run:
        print("  --dry-run 模式下跳过看门狗实机按键保持测试。")
        return
    if not wait_for_foreground(allowed):
        return

    print("  1. 下发 KEY_DOWN('w') 并立即停止后台心跳...")
    transport.set_heartbeat_enabled(False)
    if not transport.key_down("w"):
        print("  [中断] 前台门禁拦截，未触发测试。")
        return

    if simulate_crash:
        print("  2. [--simulate-crash] 立即强制结束 Python 进程（不发送 RELEASE_ALL）！")
        print("     请观察记事本中的 'w' 在 500 ms 内停止输入，且板载 LED 变为红色闪烁。")
        sys.stdout.flush()
        os._exit(1)

    print("  2. 静默等待 1.2 s（超过 500 ms 看门狗阈值）...")
    time.sleep(1.2)

    pong = transport.ping(timeout_s=0.6)
    print(
        f"  3. 超时后 PING 状态: watchdog_tripped={pong.watchdog_tripped}, "
        f"estop_locked={pong.estop_locked}"
    )
    if pong.watchdog_tripped:
        print("  [通过] 固件已触发看门狗保护并自动清键（LED 应为红色闪烁）。")
    else:
        print("  [警告] 未检测到 watchdog_tripped 标志，请检查心跳或固件状态。")

    print("  4. 发送 RELEASE_ALL 清除看门狗标志并恢复心跳...")
    transport.release_all()
    transport.set_heartbeat_enabled(True)


def run_estop_test(transport: HidTransport) -> None:
    print("\n=== [5] 板载 BOOT 键物理急停锁定与恢复测试 ===")
    received_nacks: list[NackInfo] = []
    prev_cb = transport._on_nack

    def _capture_nack(info: NackInfo) -> None:
        received_nacks.append(info)
        if prev_cb is not None:
            prev_cb(info)

    transport._on_nack = _capture_nack
    try:
        print("  1. 请按下 ESP32-S3 板载 BOOT 键（红灯应变为常亮），等待检测...")
        deadline = time.monotonic() + 20.0
        locked = False
        while time.monotonic() < deadline:
            pong = transport.ping(timeout_s=0.5)
            if pong.estop_locked:
                locked = True
                break
            time.sleep(0.25)

        if not locked:
            print("  [超时] 20 秒内未检测到 BOOT 键急停锁定。")
            return

        print("  [通过] 已检测到 ESTOP_LOCKED=True（红灯常亮）。")

        if not transport.dry_run:
            print("  2. 尝试在锁定态下发测试指令，验证固件拒绝执行并回复 NACK(ESTOP_LOCKED)...")
            saved_guard = transport._guard_fn
            transport.set_guard(None)
            try:
                transport.key_tap("1", 50)
            finally:
                transport.set_guard(saved_guard)
            time.sleep(0.2)
            estop_nack = any(n.err_code == ProtoError.ESTOP_LOCKED for n in received_nacks)
            print(f"     是否收到 ERR_ESTOP_LOCKED NACK: {estop_nack}")

        print("  3. 请再次按下板载 BOOT 键解除锁定（LED 恢复黄色/绿色）...")
        deadline = time.monotonic() + 20.0
        unlocked = False
        while time.monotonic() < deadline:
            pong = transport.ping(timeout_s=0.5)
            if not pong.estop_locked:
                unlocked = True
                break
            time.sleep(0.25)

        if unlocked:
            print("  [通过] 已解除物理急停锁定。")
        else:
            print("  [超时] 20 秒内未检测到解除锁定。")
    finally:
        transport._on_nack = prev_cb


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="ok-ww 第 1 阶段 ESP32-S3 串口与 USB HID 安全联调工具"
    )
    parser.add_argument(
        "--mode",
        choices=("ping", "keyboard", "mouse", "watchdog", "estop", "all"),
        default="ping",
        help="测试模式（默认: ping）",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="hardware.yaml 配置文件路径",
    )
    parser.add_argument(
        "--port",
        type=str,
        default=None,
        help="指定串口号（如 COM5），默认读取 hardware.yaml",
    )
    parser.add_argument(
        "--baud",
        type=int,
        default=None,
        help="指定波特率（默认读取 hardware.yaml，通常 921600）",
    )
    parser.add_argument(
        "--process",
        type=str,
        default="notepad.exe",
        help="允许接收键鼠输入的前台进程白名单（逗号分隔，默认 notepad.exe）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只读预览模式：不向 ESP32-S3 发送键鼠指令",
    )
    parser.add_argument(
        "--simulate-crash",
        action="store_true",
        help="仅配合 --mode watchdog 使用：按住按键后强制终止脚本以实测 500 ms 硬件看门狗",
    )
    parser.add_argument(
        "--list-ports",
        action="store_true",
        help="列出本机候选串口后退出",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="输出调试日志",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    if args.list_ports:
        ports = list_candidate_ports()
        print("候选串口列表:", ports if ports else "<无>")
        return 0

    cfg = HumanizedConfig.from_yaml(args.config) if args.config.exists() else HumanizedConfig()
    port = args.port or cfg.serial.port
    baud = args.baud or cfg.serial.baudrate
    allowed_processes = [p.strip() for p in args.process.split(",") if p.strip()]

    transport = HidTransport(
        port=port,
        baudrate=baud,
        heartbeat_interval_ms=cfg.serial.heartbeat_interval_ms,
        dry_run=args.dry_run,
        guard_fn=make_process_guard(allowed_processes),
    )

    def _sigint_handler(_signum, _frame):
        print("\n收到 Ctrl+C，正在释放全部键鼠并退出...")
        transport.close(send_release=True)
        raise SystemExit(130)

    signal.signal(signal.SIGINT, _sigint_handler)

    try:
        transport.connect(
            start_heartbeat=True,
            ping_timeout_s=cfg.serial.ping_timeout_s,
        )
        ctrl = HumanizedController(transport=transport, config=cfg)

        if args.mode == "ping":
            run_ping_test(transport)
        elif args.mode == "keyboard":
            run_keyboard_test(ctrl, allowed_processes)
        elif args.mode == "mouse":
            run_mouse_test(ctrl, allowed_processes)
        elif args.mode == "watchdog":
            run_watchdog_test(transport, allowed_processes, simulate_crash=args.simulate_crash)
        elif args.mode == "estop":
            run_estop_test(transport)
        elif args.mode == "all":
            run_ping_test(transport)
            run_keyboard_test(ctrl, allowed_processes)
            run_mouse_test(ctrl, allowed_processes)

        return 0
    finally:
        transport.close(send_release=True)


if __name__ == "__main__":
    raise SystemExit(main())
