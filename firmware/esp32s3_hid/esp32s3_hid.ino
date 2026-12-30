// ============================================================================
// ok-ww ESP32-S3 N16R8 USB HID 执行固件
// 通信链路：PC --(UART0 921600bps 二进制帧)--> ESP32-S3 --(USB OTG HID)--> PC
// 安全机制：500 ms 硬件看门狗自动清键 + GPIO 0 (BOOT) 物理急停锁定 + RGB LED 状态指示
// ============================================================================

#include "config.h"
#include "protocol.h"
#include "hid_executor.h"

namespace {

enum class DeviceState : uint8_t {
  STANDBY = 0,       // 黄色常亮：上电待机 / 暂停
  ACTIVE,            // 绿色常亮：已连接 PC 正常运行
  ESTOP_LOCKED,      // 红色常亮：BOOT 键物理急停锁定
  WATCHDOG_TIMEOUT,  // 红色闪烁：500 ms 看门狗超时保护并已清键
};

HidExecutor g_hid;
FrameParser g_parser;

DeviceState g_state = DeviceState::STANDBY;
bool g_watchdog_tripped = false;
uint32_t g_last_valid_frame_ms = 0;

// BOOT 键软件消抖状态
bool g_btn_raw_last = true;
bool g_btn_stable = true;
uint32_t g_btn_change_ms = 0;

// LED 刷新缓存（仅颜色变更时调用 rgbLedWrite，避免每帧无意义写 RMT）
uint8_t g_led_r = 255;
uint8_t g_led_g = 255;
uint8_t g_led_b = 255;
bool g_led_initialized = false;

uint8_t buildStateFlags() {
  uint8_t flags = 0;
  if (g_state == DeviceState::ESTOP_LOCKED) {
    flags |= STATE_FLAG_ESTOP_LOCKED;
  }
  if (g_watchdog_tripped) {
    flags |= STATE_FLAG_WATCHDOG_TRIPPED;
  }
  return flags;
}

void setLedColor(uint8_t r, uint8_t g, uint8_t b) {
#if ENABLE_LED
  if (!g_led_initialized || r != g_led_r || g != g_led_g || b != g_led_b) {
    rgbLedWrite(LED_PIN, r, g, b);
    g_led_r = r;
    g_led_g = g;
    g_led_b = b;
    g_led_initialized = true;
  }
#else
  (void)r;
  (void)g;
  (void)b;
#endif
}

void updateLed(uint32_t now_ms) {
  switch (g_state) {
    case DeviceState::STANDBY:
      setLedColor(LED_BRIGHTNESS, LED_BRIGHTNESS, 0);
      break;

    case DeviceState::ACTIVE:
      setLedColor(0, LED_BRIGHTNESS, 0);
      break;

    case DeviceState::ESTOP_LOCKED:
      setLedColor(LED_BRIGHTNESS, 0, 0);
      break;

    case DeviceState::WATCHDOG_TIMEOUT: {
      const bool on = ((now_ms / LED_BLINK_INTERVAL_MS) % 2u) == 0u;
      setLedColor(on ? LED_BRIGHTNESS : 0, 0, 0);
      break;
    }
  }
}

void pollEstopButton(uint32_t now_ms) {
  const bool raw = (digitalRead(ESTOP_BUTTON_PIN) != LOW);
  if (raw != g_btn_raw_last) {
    g_btn_raw_last = raw;
    g_btn_change_ms = now_ms;
  }

  if (static_cast<int32_t>(now_ms - g_btn_change_ms) >= ESTOP_DEBOUNCE_MS) {
    if (g_btn_stable != raw) {
      g_btn_stable = raw;
      // 下降沿（按下 BOOT 键）触发急停切换
      if (!g_btn_stable) {
        g_hid.releaseAll();
        if (g_state == DeviceState::ESTOP_LOCKED) {
          g_state = DeviceState::STANDBY;
        } else {
          g_state = DeviceState::ESTOP_LOCKED;
        }
      }
    }
  }
}

bool isHidActionCommand(uint8_t cmd) {
  switch (cmd) {
    case CMD_KEY_DOWN:
    case CMD_KEY_UP:
    case CMD_KEY_TAP:
    case CMD_MOUSE_DOWN:
    case CMD_MOUSE_UP:
    case CMD_MOUSE_CLICK:
    case CMD_MOUSE_MOVE:
    case CMD_MOUSE_WHEEL:
      return true;
    default:
      return false;
  }
}

void handleFrame(const Frame& frame, uint32_t now_ms) {
  // PING 与 RELEASE_ALL 在任何状态下（含急停锁定）均响应
  if (frame.cmd == CMD_PING) {
    if (frame.len != 0) {
      send_nack(Serial, frame.cmd, ERR_BAD_LEN);
      return;
    }
    g_last_valid_frame_ms = now_ms;
    send_pong(Serial, buildStateFlags());
    return;
  }

  if (frame.cmd == CMD_RELEASE_ALL) {
    if (frame.len != 0) {
      send_nack(Serial, frame.cmd, ERR_BAD_LEN);
      return;
    }
    g_hid.releaseAll();
    g_watchdog_tripped = false;
    g_last_valid_frame_ms = now_ms;
    if (g_state != DeviceState::ESTOP_LOCKED) {
      g_state = DeviceState::STANDBY;
    }
    return;
  }

  if (frame.cmd == CMD_HEARTBEAT) {
    if (frame.len != 0) {
      send_nack(Serial, frame.cmd, ERR_BAD_LEN);
      return;
    }
    g_last_valid_frame_ms = now_ms;
    if (g_state != DeviceState::ESTOP_LOCKED) {
      g_state = DeviceState::ACTIVE;
    }
    return;
  }

  // 急停锁定态拒绝所有键鼠执行指令并回复 NACK
  if (g_state == DeviceState::ESTOP_LOCKED) {
    if (isHidActionCommand(frame.cmd)) {
      send_nack(Serial, frame.cmd, ERR_ESTOP_LOCKED);
    } else {
      send_nack(Serial, frame.cmd, ERR_UNKNOWN_CMD);
    }
    return;
  }

  ProtoError err = ERR_NONE;

  switch (frame.cmd) {
    case CMD_KEY_DOWN:
      if (frame.len != 1) {
        err = ERR_BAD_LEN;
      } else {
        err = g_hid.keyDown(frame.payload[0]);
      }
      break;

    case CMD_KEY_UP:
      if (frame.len != 1) {
        err = ERR_BAD_LEN;
      } else {
        err = g_hid.keyUp(frame.payload[0]);
      }
      break;

    case CMD_KEY_TAP:
      if (frame.len != 3) {
        err = ERR_BAD_LEN;
      } else {
        const uint8_t keycode = frame.payload[0];
        const uint16_t hold_ms = read_u16_le(&frame.payload[1]);
        err = g_hid.keyTap(keycode, hold_ms, now_ms);
      }
      break;

    case CMD_MOUSE_DOWN:
      if (frame.len != 1) {
        err = ERR_BAD_LEN;
      } else {
        err = g_hid.mouseDown(frame.payload[0]);
      }
      break;

    case CMD_MOUSE_UP:
      if (frame.len != 1) {
        err = ERR_BAD_LEN;
      } else {
        err = g_hid.mouseUp(frame.payload[0]);
      }
      break;

    case CMD_MOUSE_CLICK:
      if (frame.len != 3) {
        err = ERR_BAD_LEN;
      } else {
        const uint8_t btn_mask = frame.payload[0];
        const uint16_t hold_ms = read_u16_le(&frame.payload[1]);
        err = g_hid.mouseClick(btn_mask, hold_ms, now_ms);
      }
      break;

    case CMD_MOUSE_MOVE:
      if (frame.len != 4) {
        err = ERR_BAD_LEN;
      } else {
        const int16_t dx = read_i16_le(&frame.payload[0]);
        const int16_t dy = read_i16_le(&frame.payload[2]);
        g_hid.mouseMove(dx, dy);
      }
      break;

    case CMD_MOUSE_WHEEL:
      if (frame.len != 1) {
        err = ERR_BAD_LEN;
      } else {
        const int8_t delta = static_cast<int8_t>(frame.payload[0]);
        g_hid.mouseWheel(delta);
      }
      break;

    default:
      err = ERR_UNKNOWN_CMD;
      break;
  }

  if (err != ERR_NONE) {
    send_nack(Serial, frame.cmd, err);
    return;
  }

  g_last_valid_frame_ms = now_ms;
  g_state = DeviceState::ACTIVE;
}

}  // namespace

void setup() {
  pinMode(ESTOP_BUTTON_PIN, INPUT_PULLUP);
  g_btn_raw_last = (digitalRead(ESTOP_BUTTON_PIN) != LOW);
  g_btn_stable = g_btn_raw_last;
  g_btn_change_ms = millis();

  updateLed(millis());

  Serial.setRxBufferSize(UART_RX_BUFFER_SIZE);
  Serial.begin(UART_BAUD_RATE);

  g_hid.begin();
}

void loop() {
  const uint32_t now_ms = millis();

  // 1. 最高优先级：轮询板载 BOOT 物理急停键
  pollEstopButton(now_ms);

  // 2. 更新非阻塞定时点按释放表
  g_hid.update(now_ms);

  // 3. 处理物理串口 UART0 收到的协议帧
  while (Serial.available() > 0) {
    const int byte_val = Serial.read();
    if (byte_val < 0) {
      break;
    }

    Frame frame{};
    uint8_t err_cmd = 0;
    const ParseResult res =
        g_parser.feed(static_cast<uint8_t>(byte_val), now_ms, frame, err_cmd);

    if (res == ParseResult::FRAME_OK) {
      handleFrame(frame, now_ms);
    } else if (res == ParseResult::ERROR_BAD_LEN) {
      send_nack(Serial, err_cmd, ERR_BAD_LEN);
    } else if (res == ParseResult::ERROR_BAD_CRC) {
      send_nack(Serial, err_cmd, ERR_BAD_CRC);
    }
  }

  // 4. 500 ms 硬件看门狗检查
  if (g_state == DeviceState::ACTIVE &&
      static_cast<int32_t>(now_ms - g_last_valid_frame_ms) >= WATCHDOG_TIMEOUT_MS) {
    g_hid.releaseAll();
    g_watchdog_tripped = true;
    g_state = DeviceState::WATCHDOG_TIMEOUT;
  }

  // 5. 刷新板载 RGB LED 状态指示
  updateLed(now_ms);
}
