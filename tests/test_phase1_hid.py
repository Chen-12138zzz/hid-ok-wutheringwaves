"""第 1 阶段单元测试：二进制协议、CRC-8/SMBUS、自然化轨迹与安全门禁逻辑。"""

from __future__ import annotations

import math
from pathlib import Path
import random
import struct
import unittest
from unittest import mock

from pc.hid.controller import (
    ClickMicroJitterConfig,
    HumanizedConfig,
    HumanizedController,
    MouseMotionConfig,
    generate_mouse_trajectory,
)
from pc.hid.protocol import (
    CmdCode,
    Frame,
    FrameDecoder,
    HOLD_MS_MAX,
    HOLD_MS_MIN,
    MouseButton,
    PROTO_VERSION,
    ProtoError,
    StateFlag,
    crc8_smbus,
    pack_frame,
    pack_heartbeat,
    pack_key_down,
    pack_key_tap,
    pack_key_up,
    pack_mouse_click,
    pack_mouse_move,
    pack_mouse_wheel,
    pack_ping,
    pack_release_all,
    parse_nack,
    parse_pong,
    resolve_keycode,
)
from pc.hid.transport import HidTransport

REPO_ROOT = Path(__file__).resolve().parents[1]


class FakeSerial:
    """内存模拟串口，用于验证 HidTransport 写帧与安全门禁行为。"""

    def __init__(self) -> None:
        self.is_open = True
        self.written = bytearray()

    def write(self, data: bytes) -> int:
        self.written.extend(data)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.is_open = False


class TestProtocol(unittest.TestCase):
    def test_crc8_smbus_standard_check_vector(self) -> None:
        # CRC-8/SMBUS 标准校验向量：b"123456789" -> 0xF4
        self.assertEqual(crc8_smbus(b"123456789"), 0xF4)
        self.assertEqual(crc8_smbus(b""), 0x00)

    def test_keycode_resolution(self) -> None:
        self.assertEqual(resolve_keycode("e"), ord("e"))
        self.assertEqual(resolve_keycode("E"), ord("e"))
        self.assertEqual(resolve_keycode("1"), ord("1"))
        self.assertEqual(resolve_keycode("shift"), 0x81)
        self.assertEqual(resolve_keycode("esc"), 0xB1)
        self.assertEqual(resolve_keycode("space"), ord(" "))
        self.assertEqual(resolve_keycode(0x81), 0x81)
        with self.assertRaises(ValueError):
            resolve_keycode(0)

    def test_pack_and_decode_all_commands(self) -> None:
        raw_frames = [
            pack_ping(),
            pack_heartbeat(),
            pack_release_all(),
            pack_key_down("e"),
            pack_key_up("e"),
            pack_key_tap("r", 65),
            pack_mouse_click(MouseButton.LEFT, 55),
            pack_mouse_move(-500, 1234),
            pack_mouse_wheel(-3),
        ]
        stream = b"\x00\xFF\xAA\x00" + b"".join(raw_frames)

        decoder = FrameDecoder()
        decoded: list[Frame] = []
        # 逐字节输入模拟极端拆包场景
        for idx in range(len(stream)):
            decoded.extend(decoder.feed(stream[idx : idx + 1]))

        self.assertEqual(len(decoded), len(raw_frames))
        self.assertEqual(decoded[0].cmd, CmdCode.PING)
        self.assertEqual(decoded[0].payload, b"")

        # KEY_TAP payload: <BH
        self.assertEqual(decoded[5].cmd, CmdCode.KEY_TAP)
        self.assertEqual(struct.unpack("<BH", decoded[5].payload), (ord("r"), 65))

        # MOUSE_MOVE payload: <hh
        self.assertEqual(decoded[7].cmd, CmdCode.MOUSE_MOVE)
        self.assertEqual(struct.unpack("<hh", decoded[7].payload), (-500, 1234))

        # MOUSE_WHEEL payload: <b
        self.assertEqual(decoded[8].cmd, CmdCode.MOUSE_WHEEL)
        self.assertEqual(struct.unpack("<b", decoded[8].payload), (-3,))

    def test_hold_ms_clamping(self) -> None:
        f_low = FrameDecoder().feed(pack_key_tap("e", 1))[0]
        f_high = FrameDecoder().feed(pack_key_tap("e", 9999))[0]
        self.assertEqual(struct.unpack("<BH", f_low.payload)[1], HOLD_MS_MIN)
        self.assertEqual(struct.unpack("<BH", f_high.payload)[1], HOLD_MS_MAX)

    def test_corrupted_crc_recovery(self) -> None:
        bad = bytearray(pack_key_down("e"))
        bad[-1] ^= 0xFF
        good = pack_ping()

        decoder = FrameDecoder()
        frames = decoder.feed(bytes(bad) + good)
        self.assertEqual(decoder.bad_crc_count, 1)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].cmd, CmdCode.PING)

    def test_parse_pong_and_nack(self) -> None:
        pong_bytes = pack_frame(
            CmdCode.PONG,
            struct.pack("<BB", PROTO_VERSION, StateFlag.ESTOP_LOCKED | StateFlag.WATCHDOG_TRIPPED),
        )
        nack_bytes = pack_frame(
            CmdCode.NACK,
            struct.pack("<BB", CmdCode.KEY_TAP, ProtoError.ESTOP_LOCKED),
        )
        frames = FrameDecoder().feed(pong_bytes + nack_bytes)
        pong = parse_pong(frames[0])
        nack = parse_nack(frames[1])

        self.assertEqual(pong.proto_ver, PROTO_VERSION)
        self.assertTrue(pong.estop_locked)
        self.assertTrue(pong.watchdog_tripped)
        self.assertEqual(nack.orig_cmd, CmdCode.KEY_TAP)
        self.assertEqual(nack.err_code, ProtoError.ESTOP_LOCKED)


class TestHumanizedController(unittest.TestCase):
    def test_load_hardware_yaml(self) -> None:
        cfg = HumanizedConfig.from_yaml(REPO_ROOT / "pc" / "config" / "hardware.yaml")
        self.assertEqual(cfg.serial.baudrate, 921600)
        self.assertEqual(cfg.serial.heartbeat_interval_ms, 150)
        self.assertGreaterEqual(cfg.heavy_attack_hold_ms.min_ms, 500.0)
        self.assertTrue(cfg.click_micro_jitter.enabled)

    def test_trajectory_exact_displacement_zero_error(self) -> None:
        cfg = MouseMotionConfig(overshoot_enabled=True, overshoot_probability=0.5)
        rng = random.Random(2026)

        test_vectors = [
            (0, 0),
            (1, -2),
            (35, 0),
            (0, -45),
            (320, 140),
            (-640, 280),
            (1200, -450),
            (-850, -720),
        ]
        for tx, ty in test_vectors:
            for _ in range(10):
                steps = generate_mouse_trajectory(tx, ty, cfg=cfg, rng=rng)
                self.assertEqual(sum(s.dx for s in steps), tx)
                self.assertEqual(sum(s.dy for s in steps), ty)
                for s in steps:
                    self.assertGreater(s.delay_s, 0.0)

    def test_trajectory_is_curved_and_non_uniform_speed(self) -> None:
        cfg = MouseMotionConfig(overshoot_enabled=False, mid_noise_px=0.0)
        rng = random.Random(42)
        steps = generate_mouse_trajectory(500, 0, cfg=cfg, duration_ms=260.0, rng=rng)
        self.assertGreater(len(steps), 10)

        # 存在法线方向弧线偏移（非机械直线）
        cum_y = []
        acc_y = 0
        for s in steps:
            acc_y += s.dy
            cum_y.append(acc_y)
        self.assertGreater(max(abs(y) for y in cum_y), 5)

        # 中段步长明显大于起步与末端步长（符合 Minimum-Jerk 加减速）
        speeds = [math.hypot(s.dx, s.dy) / s.delay_s for s in steps]
        mid_speed = max(speeds[len(speeds) // 4 : (3 * len(speeds)) // 4])
        self.assertGreater(mid_speed, speeds[0] * 1.5)
        self.assertGreater(mid_speed, speeds[-1] * 1.5)

    def test_click_micro_jitter_and_heavy_attack(self) -> None:
        fake_ser = FakeSerial()
        transport = HidTransport(port="COM_TEST", baudrate=921600, dry_run=False)
        transport._ser = fake_ser

        cfg = HumanizedConfig(
            click_micro_jitter=ClickMicroJitterConfig(
                enabled=True, probability=1.0, max_offset_px=2, heavy_drift_min=2, heavy_drift_max=2
            )
        )
        ctrl = HumanizedController(
            transport=transport,
            config=cfg,
            rng=random.Random(7),
            sleep_fn=lambda _s: None,
        )

        ok, hold_ms = ctrl.mouse_click(MouseButton.LEFT)
        self.assertTrue(ok)
        self.assertTrue(40 <= hold_ms <= 80)

        frames = FrameDecoder().feed(bytes(fake_ser.written))
        cmds = [f.cmd for f in frames]
        self.assertEqual(cmds, [CmdCode.MOUSE_DOWN, CmdCode.MOUSE_MOVE, CmdCode.MOUSE_UP])

        fake_ser.written.clear()
        ok_heavy, heavy_ms = ctrl.heavy_attack()
        self.assertTrue(ok_heavy)
        self.assertTrue(520 <= heavy_ms <= 650)
        heavy_cmds = [f.cmd for f in FrameDecoder().feed(bytes(fake_ser.written))]
        self.assertEqual(
            heavy_cmds,
            [CmdCode.MOUSE_DOWN, CmdCode.MOUSE_MOVE, CmdCode.MOUSE_MOVE, CmdCode.MOUSE_UP],
        )


class TestTransportSafetyGate(unittest.TestCase):
    def test_foreground_guard_blocks_and_sends_single_release_all(self) -> None:
        fake_ser = FakeSerial()
        allowed = {"value": True}
        transport = HidTransport(
            port="COM_TEST",
            guard_fn=lambda: allowed["value"],
        )
        transport._ser = fake_ser

        self.assertTrue(transport.key_tap("e", 60))
        allowed["value"] = False
        # 第一次失焦拦截触发一次 RELEASE_ALL
        self.assertFalse(transport.key_tap("r", 60))
        # 持续失焦时不再重复刷屏 RELEASE_ALL
        self.assertFalse(transport.key_tap("q", 60))

        frames = FrameDecoder().feed(bytes(fake_ser.written))
        self.assertEqual([f.cmd for f in frames], [CmdCode.KEY_TAP, CmdCode.RELEASE_ALL])

    def test_dry_run_blocks_hid_actions_but_allows_release_all(self) -> None:
        fake_ser = FakeSerial()
        transport = HidTransport(port="COM_TEST", dry_run=True)
        transport._ser = fake_ser

        self.assertFalse(transport.key_tap("e", 60))
        self.assertFalse(transport.mouse_click(MouseButton.LEFT, 50))
        self.assertFalse(transport.mouse_move(100, 50))
        transport.release_all()

        frames = FrameDecoder().feed(bytes(fake_ser.written))
        self.assertEqual([f.cmd for f in frames], [CmdCode.RELEASE_ALL])


if __name__ == "__main__":
    unittest.main()
