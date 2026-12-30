"""ESP32-S3 PySerial 串口传输层：自动握手、后台心跳线程、异常清键与前台安全门禁。"""

from __future__ import annotations

import atexit
import logging
import threading
import time
from typing import Callable, List, Optional, Sequence, Union

import serial
from serial.tools import list_ports

from .protocol import (
    CmdCode,
    Frame,
    FrameDecoder,
    NackInfo,
    PongInfo,
    ProtoError,
    pack_heartbeat,
    pack_key_down,
    pack_key_tap,
    pack_key_up,
    pack_mouse_click,
    pack_mouse_down,
    pack_mouse_move,
    pack_mouse_up,
    pack_mouse_wheel,
    pack_ping,
    pack_release_all,
    parse_nack,
    parse_pong,
)

logger = logging.getLogger(__name__)

# 常见 ESP32-S3 开发板 USB 转串口芯片关键词，用于在 auto 模式下优先探测
_PREFERRED_PORT_KEYWORDS = (
    "cp210",
    "silicon labs",
    "ch340",
    "ch341",
    "ch343",
    "ch9102",
    "wch",
    "usb-serial",
    "uart",
    "ftdi",
)


def _open_serial_no_reset(port: str, baudrate: int, timeout: float) -> serial.Serial:
    """打开串口且避免触发 ESP32-S3 自动复位电路（禁用 DTR/RTS 电平跳变）。"""
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = baudrate
    ser.bytesize = serial.EIGHTBITS
    ser.parity = serial.PARITY_NONE
    ser.stopbits = serial.STOPBITS_ONE
    ser.timeout = timeout
    ser.write_timeout = 0.5
    ser.dsrdtr = False
    ser.rtscts = False
    ser.dtr = False
    ser.rts = False
    ser.open()
    return ser


def list_candidate_ports() -> List[str]:
    """列出候选 COM 口，优先排列常见 USB-UART 桥接芯片。"""
    ports = list(list_ports.comports())

    def _sort_key(info: object) -> tuple[int, str]:
        desc = f"{getattr(info, 'description', '')} {getattr(info, 'manufacturer', '')}".lower()
        device = str(getattr(info, "device", ""))
        if "bluetooth" in desc:
            return (2, device)
        if any(kw in desc for kw in _PREFERRED_PORT_KEYWORDS):
            return (0, device)
        return (1, device)

    ports.sort(key=_sort_key)
    return [p.device for p in ports if "bluetooth" not in (p.description or "").lower()]


def probe_port(port: str, baudrate: int, timeout_s: float = 0.35) -> Optional[PongInfo]:
    """尝试向指定串口发送 PING 并等待 PONG 响应。"""
    ser: Optional[serial.Serial] = None
    try:
        ser = _open_serial_no_reset(port, baudrate, timeout=0.05)
        ser.reset_input_buffer()
        decoder = FrameDecoder()
        ser.write(pack_ping())
        ser.flush()

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            chunk = ser.read(64)
            if not chunk:
                continue
            for frame in decoder.feed(chunk):
                if frame.cmd == CmdCode.PONG and len(frame.payload) == 2:
                    return parse_pong(frame)
        return None
    except (serial.SerialException, OSError):
        return None
    finally:
        if ser is not None and ser.is_open:
            try:
                ser.close()
            except OSError:
                pass


def auto_detect_port(
    baudrate: int = 921600,
    candidates: Optional[Sequence[str]] = None,
    timeout_s: float = 0.35,
) -> tuple[str, PongInfo]:
    """自动扫描 COM 口并通过 PING -> PONG 握手定位 ESP32-S3 UART0。"""
    ports = list(candidates) if candidates is not None else list_candidate_ports()
    if not ports:
        raise RuntimeError("未检测到可用串口，请确认 ESP32-S3 UART 口已接入电脑并安装驱动。")

    for port in ports:
        logger.debug("探测串口 %s (baud=%d)...", port, baudrate)
        pong = probe_port(port, baudrate=baudrate, timeout_s=timeout_s)
        if pong is not None:
            logger.info("自动探测命中 ESP32-S3: port=%s, proto_ver=%d", port, pong.proto_ver)
            return port, pong

    raise RuntimeError(
        f"已探测串口 {ports}，但均未收到 ESP32-S3 PONG 响应。"
        "请确认固件已烧录、USB CDC On Boot=Disabled、且波特率一致。"
    )


class HidTransport:
    """PC 端 ESP32-S3 串口传输封装。

    职责：
    1. 维护 UART0 串口连接与线程安全写锁；
    2. 运行独立后台 RX 线程解析 PONG / NACK，并运行 150 ms 后台心跳线程；
    3. 在下发任何键鼠动作前调用安全门禁 `guard_fn`；一旦窗口失焦自动拦截并下发 RELEASE_ALL；
    4. 注册 atexit 清理钩子，确保进程退出或异常时先发送 RELEASE_ALL 再断开串口。
    """

    def __init__(
        self,
        port: str = "auto",
        baudrate: int = 921600,
        heartbeat_interval_ms: int = 150,
        dry_run: bool = False,
        guard_fn: Optional[Callable[[], bool]] = None,
        on_nack: Optional[Callable[[NackInfo], None]] = None,
    ) -> None:
        self._configured_port = port
        self.port: Optional[str] = None if port.lower() == "auto" else port
        self.baudrate = int(baudrate)
        self.heartbeat_interval_s = max(0.05, float(heartbeat_interval_ms) / 1000.0)
        self.dry_run = bool(dry_run)
        self._guard_fn = guard_fn
        self._on_nack = on_nack

        self._ser: Optional[serial.Serial] = None
        self._write_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._heartbeat_active = threading.Event()

        self._rx_thread: Optional[threading.Thread] = None
        self._hb_thread: Optional[threading.Thread] = None

        self._pong_event = threading.Event()
        self._last_pong: Optional[PongInfo] = None
        self._last_nack: Optional[NackInfo] = None
        self._guard_blocked = False
        self._atexit_registered = False

    @property
    def is_connected(self) -> bool:
        return self._ser is not None and self._ser.is_open

    @property
    def last_pong(self) -> Optional[PongInfo]:
        return self._last_pong

    @property
    def last_nack(self) -> Optional[NackInfo]:
        return self._last_nack

    def set_guard(self, guard_fn: Optional[Callable[[], bool]]) -> None:
        """设置或替换前台窗口安全门禁函数。"""
        self._guard_fn = guard_fn
        self._guard_blocked = False

    def connect(self, start_heartbeat: bool = True, ping_timeout_s: float = 0.6) -> PongInfo:
        """打开串口、启动收发线程并完成 PING -> PONG 握手。"""
        if self.is_connected:
            return self.ping(timeout_s=ping_timeout_s)

        if self.port is None:
            detected_port, _ = auto_detect_port(baudrate=self.baudrate)
            self.port = detected_port

        self._ser = _open_serial_no_reset(self.port, self.baudrate, timeout=0.05)
        self._ser.reset_input_buffer()
        self._ser.reset_output_buffer()

        self._stop_event.clear()
        self._guard_blocked = False

        self._rx_thread = threading.Thread(
            target=self._rx_loop, name="esp32-hid-rx", daemon=True
        )
        self._rx_thread.start()

        self._hb_thread = threading.Thread(
            target=self._heartbeat_loop, name="esp32-hid-hb", daemon=True
        )
        self._hb_thread.start()

        if not self._atexit_registered:
            atexit.register(self._safe_atexit_close)
            self._atexit_registered = True

        try:
            pong = self.ping(timeout_s=ping_timeout_s)
        except Exception:
            self.close(send_release=False)
            raise

        if start_heartbeat:
            self.set_heartbeat_enabled(True)

        logger.info(
            "已连接 ESP32-S3 (%s @ %d bps): proto_ver=%d, estop=%s, wdt_tripped=%s",
            self.port,
            self.baudrate,
            pong.proto_ver,
            pong.estop_locked,
            pong.watchdog_tripped,
        )
        return pong

    def close(self, send_release: bool = True) -> None:
        """安全释放全部键鼠并关闭串口与后台线程。"""
        self._heartbeat_active.clear()
        if send_release and self.is_connected:
            try:
                self.release_all()
            except Exception as exc:
                logger.warning("关闭串口前发送 RELEASE_ALL 失败: %s", exc)

        self._stop_event.set()

        if self._hb_thread is not None and self._hb_thread.is_alive():
            self._hb_thread.join(timeout=0.5)
        if self._rx_thread is not None and self._rx_thread.is_alive():
            self._rx_thread.join(timeout=0.5)

        with self._write_lock:
            if self._ser is not None:
                try:
                    if self._ser.is_open:
                        self._ser.flush()
                        self._ser.close()
                except OSError:
                    pass
                self._ser = None

    def _safe_atexit_close(self) -> None:
        try:
            self.close(send_release=True)
        except Exception:
            pass

    def __enter__(self) -> "HidTransport":
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close(send_release=True)

    def set_heartbeat_enabled(self, enabled: bool) -> None:
        """启停 150 ms 后台心跳发送。"""
        if enabled:
            self._heartbeat_active.set()
        else:
            self._heartbeat_active.clear()

    def _write_raw(self, frame_bytes: bytes, flush: bool = False) -> None:
        with self._write_lock:
            if self._ser is None or not self._ser.is_open:
                raise RuntimeError("串口尚未连接。")
            self._ser.write(frame_bytes)
            if flush:
                self._ser.flush()

    def _check_action_allowed(self) -> bool:
        """键鼠动作下发前校验 dry_run 与前台窗口门禁。"""
        if self.dry_run:
            return False

        if self._guard_fn is None:
            self._guard_blocked = False
            return True

        allowed = bool(self._guard_fn())
        if not allowed:
            if not self._guard_blocked:
                self._guard_blocked = True
                logger.warning("前台安全门禁拦截键鼠输出，立即下发 RELEASE_ALL。")
                if self.is_connected:
                    try:
                        self._write_raw(pack_release_all(), flush=True)
                    except Exception as exc:
                        logger.error("门禁拦截后下发 RELEASE_ALL 失败: %s", exc)
            return False

        self._guard_blocked = False
        return True

    def ping(self, timeout_s: float = 0.5) -> PongInfo:
        """发送 PING 并等待固件回复 PONG。"""
        self._pong_event.clear()
        self._write_raw(pack_ping(), flush=True)
        if not self._pong_event.wait(timeout=timeout_s):
            raise TimeoutError(f"等待 ESP32-S3 PONG 超时 ({timeout_s:.2f} s)。")
        assert self._last_pong is not None
        return self._last_pong

    def send_heartbeat(self) -> None:
        """手动发送一帧 HEARTBEAT。"""
        if self.is_connected:
            self._write_raw(pack_heartbeat(), flush=False)

    def release_all(self) -> None:
        """无条件立即发送 RELEASE_ALL（不受 dry_run 或前台门禁阻断）。"""
        if self.is_connected:
            self._write_raw(pack_release_all(), flush=True)

    def key_down(self, key: Union[str, int]) -> bool:
        if not self._check_action_allowed():
            return False
        self._write_raw(pack_key_down(key))
        return True

    def key_up(self, key: Union[str, int]) -> bool:
        if not self._check_action_allowed():
            return False
        self._write_raw(pack_key_up(key))
        return True

    def key_tap(self, key: Union[str, int], hold_ms: int) -> bool:
        if not self._check_action_allowed():
            return False
        self._write_raw(pack_key_tap(key, hold_ms))
        return True

    def mouse_down(self, btn_mask: int) -> bool:
        if not self._check_action_allowed():
            return False
        self._write_raw(pack_mouse_down(btn_mask))
        return True

    def mouse_up(self, btn_mask: int) -> bool:
        if not self._check_action_allowed():
            return False
        self._write_raw(pack_mouse_up(btn_mask))
        return True

    def mouse_click(self, btn_mask: int, hold_ms: int) -> bool:
        if not self._check_action_allowed():
            return False
        self._write_raw(pack_mouse_click(btn_mask, hold_ms))
        return True

    def mouse_move(self, dx: int, dy: int) -> bool:
        if dx == 0 and dy == 0:
            return True
        if not self._check_action_allowed():
            return False
        self._write_raw(pack_mouse_move(dx, dy))
        return True

    def mouse_wheel(self, delta: int) -> bool:
        if delta == 0:
            return True
        if not self._check_action_allowed():
            return False
        self._write_raw(pack_mouse_wheel(delta))
        return True

    def _heartbeat_loop(self) -> None:
        while not self._stop_event.wait(self.heartbeat_interval_s):
            if not self._heartbeat_active.is_set():
                continue
            if not self.is_connected:
                continue
            try:
                self._write_raw(pack_heartbeat())
            except Exception as exc:
                logger.warning("后台心跳发送失败: %s", exc)

    def _rx_loop(self) -> None:
        decoder = FrameDecoder()
        while not self._stop_event.is_set():
            ser = self._ser
            if ser is None or not ser.is_open:
                time.sleep(0.02)
                continue
            try:
                chunk = ser.read(64)
            except (serial.SerialException, OSError):
                if not self._stop_event.is_set():
                    time.sleep(0.05)
                continue

            if not chunk:
                continue

            for frame in decoder.feed(chunk):
                self._handle_rx_frame(frame)

    def _handle_rx_frame(self, frame: Frame) -> None:
        if frame.cmd == CmdCode.PONG and len(frame.payload) == 2:
            self._last_pong = parse_pong(frame)
            self._pong_event.set()
            return

        if frame.cmd == CmdCode.NACK and len(frame.payload) == 2:
            nack = parse_nack(frame)
            self._last_nack = nack
            if nack.err_code == ProtoError.ESTOP_LOCKED:
                logger.warning(
                    "ESP32-S3 处于物理急停锁定态，已拒绝指令 cmd=%#04x",
                    nack.orig_cmd,
                )
            else:
                logger.warning(
                    "收到 ESP32-S3 NACK: orig_cmd=%#04x, err=%s",
                    nack.orig_cmd,
                    nack.err_code.name,
                )
            if self._on_nack is not None:
                try:
                    self._on_nack(nack)
                except Exception as exc:
                    logger.exception("on_nack 回调异常: %s", exc)
