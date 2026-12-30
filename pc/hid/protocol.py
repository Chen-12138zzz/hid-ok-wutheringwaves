"""ESP32-S3 串口二进制通信协议（须与 firmware/esp32s3_hid/protocol.h 及 PLAN.md 第 3.3 节一致）。

帧格式:
    [SOF_0=0xAA][SOF_1=0x55][CMD:1B][LEN:1B][PAYLOAD:0..32B][CRC8:1B]

多字节整型统一使用小端序 (Little-Endian)。
CRC8 使用 CRC-8/SMBUS (poly=0x07, init=0x00, refin=False, refout=False, xorout=0x00)，
计算范围为 [CMD, LEN, PAYLOAD...]。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum, IntFlag
import struct
from typing import List, Union

SOF_0 = 0xAA
SOF_1 = 0x55
SOF_BYTES = bytes((SOF_0, SOF_1))

PROTO_VERSION = 1
MAX_PAYLOAD_LEN = 32
HOLD_MS_MIN = 10
HOLD_MS_MAX = 3000


class CmdCode(IntEnum):
    """串口指令码定义。"""

    PING = 0x01
    HEARTBEAT = 0x02
    RELEASE_ALL = 0x03

    KEY_DOWN = 0x10
    KEY_UP = 0x11
    KEY_TAP = 0x12

    MOUSE_DOWN = 0x20
    MOUSE_UP = 0x21
    MOUSE_CLICK = 0x22
    MOUSE_MOVE = 0x23
    MOUSE_WHEEL = 0x24

    PONG = 0x81
    NACK = 0x8F


class MouseButton(IntFlag):
    """鼠标按键掩码（与 Arduino USBHIDMouse 一致）。"""

    LEFT = 0x01
    RIGHT = 0x02
    MIDDLE = 0x04
    VALID_MASK = LEFT | RIGHT | MIDDLE


class StateFlag(IntFlag):
    """PONG 回包中的固件状态标志位。"""

    NONE = 0x00
    ESTOP_LOCKED = 1 << 0
    WATCHDOG_TRIPPED = 1 << 1


class ProtoError(IntEnum):
    """NACK 错误码定义。"""

    NONE = 0x00
    BAD_CRC = 0x01
    BAD_LEN = 0x02
    UNKNOWN_CMD = 0x03
    ESTOP_LOCKED = 0x04
    INVALID_PARAM = 0x05
    TIMER_FULL = 0x06


# Arduino USBHIDKeyboard 特殊键码映射（Espressif arduino-esp32 USBHIDKeyboard.h）
SPECIAL_KEYCODES: dict[str, int] = {
    "lctrl": 0x80,
    "ctrl": 0x80,
    "left_ctrl": 0x80,
    "lshift": 0x81,
    "shift": 0x81,
    "left_shift": 0x81,
    "lalt": 0x82,
    "alt": 0x82,
    "left_alt": 0x82,
    "lgui": 0x83,
    "win": 0x83,
    "rctrl": 0x84,
    "rshift": 0x85,
    "ralt": 0x86,
    "rgui": 0x87,
    "enter": 0xB0,
    "return": 0xB0,
    "esc": 0xB1,
    "escape": 0xB1,
    "backspace": 0xB2,
    "tab": 0xB3,
    "space": ord(" "),
    "delete": 0xD4,
    "del": 0xD4,
    "right": 0xD7,
    "left": 0xD8,
    "down": 0xD9,
    "up": 0xDA,
    "f1": 0xC2,
    "f2": 0xC3,
    "f3": 0xC4,
    "f4": 0xC5,
    "f5": 0xC6,
    "f6": 0xC7,
    "f7": 0xC8,
    "f8": 0xC9,
    "f9": 0xCA,
    "f10": 0xCB,
    "f11": 0xCC,
    "f12": 0xCD,
}


@dataclass(frozen=True)
class Frame:
    """已校验的协议帧。"""

    cmd: int
    payload: bytes


@dataclass(frozen=True)
class PongInfo:
    """PONG 握手响应解析结果。"""

    proto_ver: int
    state_flags: StateFlag

    @property
    def estop_locked(self) -> bool:
        return bool(self.state_flags & StateFlag.ESTOP_LOCKED)

    @property
    def watchdog_tripped(self) -> bool:
        return bool(self.state_flags & StateFlag.WATCHDOG_TRIPPED)


@dataclass(frozen=True)
class NackInfo:
    """NACK 异常回包解析结果。"""

    orig_cmd: int
    err_code: ProtoError


def crc8_smbus(data: bytes) -> int:
    """计算 CRC-8/SMBUS（poly=0x07, init=0x00, 无反转, xorout=0x00）。"""
    crc = 0x00
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) ^ 0x07) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    return crc


def resolve_keycode(key: Union[str, int]) -> int:
    """将键名或键码转换为 Arduino USBHIDKeyboard 接受的 uint8 键码。

    注意：Arduino Keyboard.press('E') 会附带按下 Shift，
    因此单个英文字母键名默认转为小写 ASCII；如需精确键码可直接传入 int。
    """
    if isinstance(key, int):
        if not 1 <= key <= 0xFF:
            raise ValueError(f"keycode 超出范围 [1, 255]: {key}")
        return key

    if not isinstance(key, str) or not key:
        raise ValueError(f"无效键名: {key!r}")

    normalized = key.strip().lower()
    if normalized in SPECIAL_KEYCODES:
        return SPECIAL_KEYCODES[normalized]

    if len(key) == 1:
        ch = key.lower() if ("A" <= key <= "Z") else key
        code = ord(ch)
        if 1 <= code <= 0x7F:
            return code

    raise ValueError(f"不支持的键名: {key!r}")


def pack_frame(cmd: int, payload: bytes = b"") -> bytes:
    """封装完整二进制帧。"""
    if not 0 <= cmd <= 0xFF:
        raise ValueError(f"cmd 超出 uint8 范围: {cmd}")
    if len(payload) > MAX_PAYLOAD_LEN:
        raise ValueError(f"payload 长度 {len(payload)} 超过上限 {MAX_PAYLOAD_LEN}")

    body = bytes((cmd, len(payload))) + payload
    crc = crc8_smbus(body)
    return SOF_BYTES + body + bytes((crc,))


def pack_ping() -> bytes:
    return pack_frame(CmdCode.PING)


def pack_heartbeat() -> bytes:
    return pack_frame(CmdCode.HEARTBEAT)


def pack_release_all() -> bytes:
    return pack_frame(CmdCode.RELEASE_ALL)


def pack_key_down(key: Union[str, int]) -> bytes:
    keycode = resolve_keycode(key)
    return pack_frame(CmdCode.KEY_DOWN, struct.pack("<B", keycode))


def pack_key_up(key: Union[str, int]) -> bytes:
    keycode = resolve_keycode(key)
    return pack_frame(CmdCode.KEY_UP, struct.pack("<B", keycode))


def pack_key_tap(key: Union[str, int], hold_ms: int) -> bytes:
    keycode = resolve_keycode(key)
    clamped = max(HOLD_MS_MIN, min(HOLD_MS_MAX, int(round(hold_ms))))
    return pack_frame(CmdCode.KEY_TAP, struct.pack("<BH", keycode, clamped))


def _validate_mouse_mask(btn_mask: int) -> int:
    masked = int(btn_mask) & int(MouseButton.VALID_MASK)
    if masked == 0:
        raise ValueError(f"无效鼠标按键掩码: {btn_mask:#x}")
    return masked


def pack_mouse_down(btn_mask: int) -> bytes:
    return pack_frame(CmdCode.MOUSE_DOWN, struct.pack("<B", _validate_mouse_mask(btn_mask)))


def pack_mouse_up(btn_mask: int) -> bytes:
    return pack_frame(CmdCode.MOUSE_UP, struct.pack("<B", _validate_mouse_mask(btn_mask)))


def pack_mouse_click(btn_mask: int, hold_ms: int) -> bytes:
    masked = _validate_mouse_mask(btn_mask)
    clamped = max(HOLD_MS_MIN, min(HOLD_MS_MAX, int(round(hold_ms))))
    return pack_frame(CmdCode.MOUSE_CLICK, struct.pack("<BH", masked, clamped))


def pack_mouse_move(dx: int, dy: int) -> bytes:
    dx_i = int(dx)
    dy_i = int(dy)
    if not (-32768 <= dx_i <= 32767 and -32768 <= dy_i <= 32767):
        raise ValueError(f"鼠标位移超出 int16 范围: dx={dx_i}, dy={dy_i}")
    return pack_frame(CmdCode.MOUSE_MOVE, struct.pack("<hh", dx_i, dy_i))


def pack_mouse_wheel(delta: int) -> bytes:
    delta_i = int(delta)
    if not (-128 <= delta_i <= 127):
        raise ValueError(f"滚轮增量超出 int8 范围: delta={delta_i}")
    return pack_frame(CmdCode.MOUSE_WHEEL, struct.pack("<b", delta_i))


def parse_pong(frame: Frame) -> PongInfo:
    if frame.cmd != CmdCode.PONG or len(frame.payload) != 2:
        raise ValueError(f"非法 PONG 帧: cmd={frame.cmd:#x}, len={len(frame.payload)}")
    proto_ver, flags = struct.unpack("<BB", frame.payload)
    return PongInfo(proto_ver=proto_ver, state_flags=StateFlag(flags))


def parse_nack(frame: Frame) -> NackInfo:
    if frame.cmd != CmdCode.NACK or len(frame.payload) != 2:
        raise ValueError(f"非法 NACK 帧: cmd={frame.cmd:#x}, len={len(frame.payload)}")
    orig_cmd, err_raw = struct.unpack("<BB", frame.payload)
    try:
        err_code = ProtoError(err_raw)
    except ValueError:
        err_code = ProtoError.UNKNOWN_CMD
    return NackInfo(orig_cmd=orig_cmd, err_code=err_code)


class FrameDecoder:
    """流式二进制帧解码器，可抵抗粘包、拆包与串口噪点。"""

    def __init__(self) -> None:
        self._buf = bytearray()
        self.bad_crc_count = 0
        self.bad_len_count = 0

    def reset(self) -> None:
        self._buf.clear()

    def feed(self, data: bytes) -> List[Frame]:
        if data:
            self._buf.extend(data)

        frames: List[Frame] = []
        while True:
            sof_idx = self._buf.find(SOF_BYTES)
            if sof_idx < 0:
                # 保留末尾单个 0xAA，防止帧头跨包拆分
                if self._buf and self._buf[-1] == SOF_0:
                    del self._buf[:-1]
                else:
                    self._buf.clear()
                break

            if sof_idx > 0:
                del self._buf[:sof_idx]

            # 至少需要 4 字节才能读取 SOF(2) + CMD(1) + LEN(1)
            if len(self._buf) < 4:
                break

            cmd = self._buf[2]
            length = self._buf[3]
            if length > MAX_PAYLOAD_LEN:
                self.bad_len_count += 1
                del self._buf[:2]
                continue

            total_len = 5 + length
            if len(self._buf) < total_len:
                break

            body = bytes(self._buf[2 : 4 + length])
            recv_crc = self._buf[4 + length]
            if crc8_smbus(body) != recv_crc:
                self.bad_crc_count += 1
                # 跳过当前帧头，继续搜索后续合法帧
                del self._buf[:2]
                continue

            payload = bytes(self._buf[4 : 4 + length])
            del self._buf[:total_len]
            frames.append(Frame(cmd=cmd, payload=payload))

        return frames
