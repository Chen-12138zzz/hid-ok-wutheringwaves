#pragma once

#include <Arduino.h>
#include <stdint.h>
#include "config.h"

// ============================================================================
// 串口二进制通信协议（须与 pc/hid/protocol.py 及 PLAN.md 第 3.3 节严格一致）
// 帧格式：[SOF_0=0xAA][SOF_1=0x55][CMD:1B][LEN:1B][PAYLOAD:0..32B][CRC8:1B]
// CRC8：CRC-8/SMBUS (poly=0x07, init=0x00, refin=false, refout=false, xorout=0x00)
//       计算范围：[CMD, LEN, PAYLOAD...]
// 字节序：Little-Endian
// ============================================================================

static constexpr uint8_t FRAME_SOF_0 = 0xAA;
static constexpr uint8_t FRAME_SOF_1 = 0x55;

// PC -> ESP32-S3 指令码
enum CmdCode : uint8_t {
  CMD_PING        = 0x01,  // LEN=0
  CMD_HEARTBEAT   = 0x02,  // LEN=0
  CMD_RELEASE_ALL = 0x03,  // LEN=0

  CMD_KEY_DOWN    = 0x10,  // uint8 keycode (LEN=1)
  CMD_KEY_UP      = 0x11,  // uint8 keycode (LEN=1)
  CMD_KEY_TAP     = 0x12,  // uint8 keycode, uint16 hold_ms (LEN=3)

  CMD_MOUSE_DOWN  = 0x20,  // uint8 btn_mask (LEN=1)
  CMD_MOUSE_UP    = 0x21,  // uint8 btn_mask (LEN=1)
  CMD_MOUSE_CLICK = 0x22,  // uint8 btn_mask, uint16 hold_ms (LEN=3)
  CMD_MOUSE_MOVE  = 0x23,  // int16 dx, int16 dy (LEN=4)
  CMD_MOUSE_WHEEL = 0x24,  // int8 delta (LEN=1)

  // ESP32-S3 -> PC 回包指令码
  CMD_PONG        = 0x81,  // uint8 proto_ver, uint8 state_flags (LEN=2)
  CMD_NACK        = 0x8F,  // uint8 orig_cmd, uint8 err_code (LEN=2)
};

// PONG state_flags 位定义
static constexpr uint8_t STATE_FLAG_ESTOP_LOCKED     = (1u << 0);
static constexpr uint8_t STATE_FLAG_WATCHDOG_TRIPPED = (1u << 1);

// NACK 错误码
enum ProtoError : uint8_t {
  ERR_NONE          = 0x00,
  ERR_BAD_CRC       = 0x01,
  ERR_BAD_LEN       = 0x02,
  ERR_UNKNOWN_CMD   = 0x03,
  ERR_ESTOP_LOCKED  = 0x04,
  ERR_INVALID_PARAM = 0x05,
  ERR_TIMER_FULL    = 0x06,
};

// 鼠标按键掩码（与 USBHIDMouse 常量一致）
static constexpr uint8_t BTN_MASK_LEFT   = 0x01;
static constexpr uint8_t BTN_MASK_RIGHT  = 0x02;
static constexpr uint8_t BTN_MASK_MIDDLE = 0x04;
static constexpr uint8_t BTN_MASK_VALID  = (BTN_MASK_LEFT | BTN_MASK_RIGHT | BTN_MASK_MIDDLE);

struct Frame {
  uint8_t cmd;
  uint8_t len;
  uint8_t payload[MAX_PAYLOAD_LEN];
};

enum class ParseResult : uint8_t {
  NONE = 0,
  FRAME_OK,
  ERROR_BAD_LEN,
  ERROR_BAD_CRC,
};

// CRC-8/SMBUS (poly=0x07, init=0x00)
inline uint8_t crc8_smbus_update(uint8_t crc, uint8_t data) {
  crc ^= data;
  for (uint8_t i = 0; i < 8; ++i) {
    if (crc & 0x80u) {
      crc = static_cast<uint8_t>((crc << 1) ^ 0x07u);
    } else {
      crc = static_cast<uint8_t>(crc << 1);
    }
  }
  return crc;
}

inline uint8_t crc8_smbus_frame(uint8_t cmd, uint8_t len, const uint8_t* payload) {
  uint8_t crc = 0x00;
  crc = crc8_smbus_update(crc, cmd);
  crc = crc8_smbus_update(crc, len);
  for (uint8_t i = 0; i < len; ++i) {
    crc = crc8_smbus_update(crc, payload[i]);
  }
  return crc;
}

inline uint16_t read_u16_le(const uint8_t* buf) {
  return static_cast<uint16_t>(buf[0]) | (static_cast<uint16_t>(buf[1]) << 8);
}

inline int16_t read_i16_le(const uint8_t* buf) {
  return static_cast<int16_t>(read_u16_le(buf));
}

inline void send_frame(Stream& port, uint8_t cmd, const uint8_t* payload, uint8_t len) {
  if (len > MAX_PAYLOAD_LEN) {
    return;
  }
  uint8_t buf[5 + MAX_PAYLOAD_LEN];
  buf[0] = FRAME_SOF_0;
  buf[1] = FRAME_SOF_1;
  buf[2] = cmd;
  buf[3] = len;
  for (uint8_t i = 0; i < len; ++i) {
    buf[4 + i] = payload[i];
  }
  buf[4 + len] = crc8_smbus_frame(cmd, len, payload);
  port.write(buf, static_cast<size_t>(5 + len));
}

inline void send_pong(Stream& port, uint8_t state_flags) {
  const uint8_t payload[2] = { PROTO_VERSION, state_flags };
  send_frame(port, CMD_PONG, payload, 2);
}

inline void send_nack(Stream& port, uint8_t orig_cmd, uint8_t err_code) {
  const uint8_t payload[2] = { orig_cmd, err_code };
  send_frame(port, CMD_NACK, payload, 2);
}

class FrameParser {
 public:
  FrameParser() { reset(); }

  void reset() {
    state_ = State::WAIT_SOF0;
    payload_idx_ = 0;
    frame_.cmd = 0;
    frame_.len = 0;
  }

  ParseResult feed(uint8_t byte, uint32_t now_ms, Frame& out_frame, uint8_t& err_cmd) {
    if (state_ != State::WAIT_SOF0 &&
        static_cast<int32_t>(now_ms - last_byte_ms_) > FRAME_INTERBYTE_TIMEOUT_MS) {
      reset();
    }
    last_byte_ms_ = now_ms;

    switch (state_) {
      case State::WAIT_SOF0:
        if (byte == FRAME_SOF_0) {
          state_ = State::WAIT_SOF1;
        }
        return ParseResult::NONE;

      case State::WAIT_SOF1:
        if (byte == FRAME_SOF_1) {
          state_ = State::WAIT_CMD;
        } else if (byte != FRAME_SOF_0) {
          state_ = State::WAIT_SOF0;
        }
        return ParseResult::NONE;

      case State::WAIT_CMD:
        frame_.cmd = byte;
        state_ = State::WAIT_LEN;
        return ParseResult::NONE;

      case State::WAIT_LEN:
        if (byte > MAX_PAYLOAD_LEN) {
          err_cmd = frame_.cmd;
          reset();
          return ParseResult::ERROR_BAD_LEN;
        }
        frame_.len = byte;
        payload_idx_ = 0;
        state_ = (frame_.len == 0) ? State::WAIT_CRC : State::WAIT_PAYLOAD;
        return ParseResult::NONE;

      case State::WAIT_PAYLOAD:
        frame_.payload[payload_idx_++] = byte;
        if (payload_idx_ >= frame_.len) {
          state_ = State::WAIT_CRC;
        }
        return ParseResult::NONE;

      case State::WAIT_CRC: {
        const uint8_t expected = crc8_smbus_frame(frame_.cmd, frame_.len, frame_.payload);
        if (byte != expected) {
          err_cmd = frame_.cmd;
          reset();
          return ParseResult::ERROR_BAD_CRC;
        }
        out_frame = frame_;
        reset();
        return ParseResult::FRAME_OK;
      }
    }

    reset();
    return ParseResult::NONE;
  }

 private:
  enum class State : uint8_t {
    WAIT_SOF0 = 0,
    WAIT_SOF1,
    WAIT_CMD,
    WAIT_LEN,
    WAIT_PAYLOAD,
    WAIT_CRC,
  };

  State state_ = State::WAIT_SOF0;
  uint32_t last_byte_ms_ = 0;
  uint8_t payload_idx_ = 0;
  Frame frame_{};
};
