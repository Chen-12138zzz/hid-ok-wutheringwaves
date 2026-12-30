#pragma once

#include <Arduino.h>
#include <stdint.h>

#if defined(ARDUINO_USB_MODE) && (ARDUINO_USB_MODE != 0)
#error "Arduino IDE 配置错误：请将 Tools -> USB Mode 设置为 USB-OTG (TinyUSB)。"
#endif

#if defined(ARDUINO_USB_CDC_ON_BOOT) && (ARDUINO_USB_CDC_ON_BOOT != 0)
#error "Arduino IDE 配置错误：请将 Tools -> USB CDC On Boot 设置为 Disabled，确保 Serial 走物理 UART0。"
#endif

#include "USB.h"
#include "USBHIDKeyboard.h"
#include "USBHIDMouse.h"

#include "config.h"
#include "protocol.h"

class HidExecutor {
 public:
  void begin() {
    clearTimers();
    keyboard_.begin();
    mouse_.begin();
    USB.begin();
  }

  void update(uint32_t now_ms) {
    for (uint8_t i = 0; i < MAX_ACTIVE_TIMERS; ++i) {
      if (!timers_[i].active) {
        continue;
      }
      if (static_cast<int32_t>(now_ms - timers_[i].release_at_ms) >= 0) {
        const bool is_mouse = timers_[i].is_mouse;
        const uint8_t code = timers_[i].code;
        timers_[i].active = false;
        if (is_mouse) {
          mouse_.release(code);
        } else {
          keyboard_.release(code);
        }
      }
    }
  }

  void releaseAll() {
    clearTimers();
    keyboard_.releaseAll();
    mouse_.release(BTN_MASK_VALID);
  }

  ProtoError keyDown(uint8_t keycode) {
    if (keycode == 0) {
      return ERR_INVALID_PARAM;
    }
    cancelTimer(false, keycode);
    keyboard_.press(keycode);
    return ERR_NONE;
  }

  ProtoError keyUp(uint8_t keycode) {
    if (keycode == 0) {
      return ERR_INVALID_PARAM;
    }
    cancelTimer(false, keycode);
    keyboard_.release(keycode);
    return ERR_NONE;
  }

  ProtoError keyTap(uint8_t keycode, uint16_t hold_ms, uint32_t now_ms) {
    if (keycode == 0) {
      return ERR_INVALID_PARAM;
    }
    const uint16_t clamped = clampHoldMs(hold_ms);
    if (!scheduleTimer(false, keycode, now_ms + clamped)) {
      return ERR_TIMER_FULL;
    }
    keyboard_.press(keycode);
    return ERR_NONE;
  }

  ProtoError mouseDown(uint8_t btn_mask) {
    const uint8_t masked = btn_mask & BTN_MASK_VALID;
    if (masked == 0) {
      return ERR_INVALID_PARAM;
    }
    forEachMouseButton(masked, [this](uint8_t single_btn) {
      cancelTimer(true, single_btn);
    });
    mouse_.press(masked);
    return ERR_NONE;
  }

  ProtoError mouseUp(uint8_t btn_mask) {
    const uint8_t masked = btn_mask & BTN_MASK_VALID;
    if (masked == 0) {
      return ERR_INVALID_PARAM;
    }
    forEachMouseButton(masked, [this](uint8_t single_btn) {
      cancelTimer(true, single_btn);
    });
    mouse_.release(masked);
    return ERR_NONE;
  }

  ProtoError mouseClick(uint8_t btn_mask, uint16_t hold_ms, uint32_t now_ms) {
    const uint8_t masked = btn_mask & BTN_MASK_VALID;
    if (masked == 0) {
      return ERR_INVALID_PARAM;
    }
    const uint16_t clamped = clampHoldMs(hold_ms);
    const uint32_t release_at = now_ms + clamped;

    // 先校验所有涉及按键都能分配到定时器槽位，避免部分按下
    uint8_t needed = 0;
    forEachMouseButton(masked, [this, &needed](uint8_t single_btn) {
      if (findTimer(true, single_btn) < 0) {
        ++needed;
      }
    });
    if (countFreeTimers() < needed) {
      return ERR_TIMER_FULL;
    }

    forEachMouseButton(masked, [this, release_at](uint8_t single_btn) {
      scheduleTimer(true, single_btn, release_at);
    });
    mouse_.press(masked);
    return ERR_NONE;
  }

  void mouseMove(int16_t dx, int16_t dy) {
    while (dx != 0 || dy != 0) {
      const int8_t step_x = clampToHidDelta(dx);
      const int8_t step_y = clampToHidDelta(dy);
      mouse_.move(step_x, step_y, 0);
      dx = static_cast<int16_t>(dx - step_x);
      dy = static_cast<int16_t>(dy - step_y);
    }
  }

  void mouseWheel(int8_t delta) {
    if (delta != 0) {
      mouse_.move(0, 0, delta);
    }
  }

 private:
  struct ActiveTimer {
    bool active = false;
    bool is_mouse = false;
    uint8_t code = 0;
    uint32_t release_at_ms = 0;
  };

  static uint16_t clampHoldMs(uint16_t hold_ms) {
    if (hold_ms < HOLD_MS_MIN) {
      return HOLD_MS_MIN;
    }
    if (hold_ms > HOLD_MS_MAX) {
      return HOLD_MS_MAX;
    }
    return hold_ms;
  }

  static int8_t clampToHidDelta(int16_t value) {
    if (value > 127) {
      return 127;
    }
    if (value < -127) {
      return -127;
    }
    return static_cast<int8_t>(value);
  }

  template <typename Fn>
  static void forEachMouseButton(uint8_t masked, Fn fn) {
    static constexpr uint8_t kButtons[3] = {
      BTN_MASK_LEFT,
      BTN_MASK_RIGHT,
      BTN_MASK_MIDDLE,
    };
    for (uint8_t b : kButtons) {
      if (masked & b) {
        fn(b);
      }
    }
  }

  void clearTimers() {
    for (uint8_t i = 0; i < MAX_ACTIVE_TIMERS; ++i) {
      timers_[i].active = false;
    }
  }

  int8_t findTimer(bool is_mouse, uint8_t code) const {
    for (uint8_t i = 0; i < MAX_ACTIVE_TIMERS; ++i) {
      if (timers_[i].active && timers_[i].is_mouse == is_mouse && timers_[i].code == code) {
        return static_cast<int8_t>(i);
      }
    }
    return -1;
  }

  uint8_t countFreeTimers() const {
    uint8_t free_count = 0;
    for (uint8_t i = 0; i < MAX_ACTIVE_TIMERS; ++i) {
      if (!timers_[i].active) {
        ++free_count;
      }
    }
    return free_count;
  }

  void cancelTimer(bool is_mouse, uint8_t code) {
    const int8_t idx = findTimer(is_mouse, code);
    if (idx >= 0) {
      timers_[idx].active = false;
    }
  }

  bool scheduleTimer(bool is_mouse, uint8_t code, uint32_t release_at_ms) {
    const int8_t existing = findTimer(is_mouse, code);
    if (existing >= 0) {
      timers_[existing].release_at_ms = release_at_ms;
      return true;
    }
    for (uint8_t i = 0; i < MAX_ACTIVE_TIMERS; ++i) {
      if (!timers_[i].active) {
        timers_[i].active = true;
        timers_[i].is_mouse = is_mouse;
        timers_[i].code = code;
        timers_[i].release_at_ms = release_at_ms;
        return true;
      }
    }
    return false;
  }

  USBHIDKeyboard keyboard_;
  USBHIDMouse mouse_;
  ActiveTimer timers_[MAX_ACTIVE_TIMERS];
};
