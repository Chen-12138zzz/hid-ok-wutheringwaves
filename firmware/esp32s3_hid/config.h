#pragma once

#include <Arduino.h>

// ============================================================================
// ESP32-S3 N16R8 硬件与固件配置
// Arduino IDE 必填选项：
//   Board            = ESP32S3 Dev Module
//   USB Mode         = USB-OTG (TinyUSB)
//   USB CDC On Boot  = Disabled   (确保 Serial 走物理 UART0，原生 USB 保持纯 HID)
//   Flash Size       = 16MB (128Mb)
//   PSRAM            = OPI PSRAM
// ============================================================================

// 物理串口 UART0 波特率（若线材干扰导致误码，可降为 115200）
#define UART_BAUD_RATE 921600
#define UART_RX_BUFFER_SIZE 1024

// 物理急停按键：板载 BOOT 键（GPIO 0，低电平触发，启用内部上拉）
#define ESTOP_BUTTON_PIN 0
#define ESTOP_DEBOUNCE_MS 30

// 板载 RGB LED（默认 GPIO 48；部分 N16R8 批次为 GPIO 38，可按需修改）
#define ENABLE_LED 1
#define LED_PIN 48
#define LED_BRIGHTNESS 24
#define LED_BLINK_INTERVAL_MS 200

// 硬件看门狗超时（毫秒）：活跃态下连续超时未收到合法帧则自动释放全部键鼠
#define WATCHDOG_TIMEOUT_MS 500

// 串口帧接收字节间超时（毫秒）：防止残缺帧阻塞状态机
#define FRAME_INTERBYTE_TIMEOUT_MS 50

// 协议常量
#define PROTO_VERSION 1
#define MAX_PAYLOAD_LEN 32

// 非阻塞定时按键参数
#define MAX_ACTIVE_TIMERS 8
#define HOLD_MS_MIN 10
#define HOLD_MS_MAX 3000
