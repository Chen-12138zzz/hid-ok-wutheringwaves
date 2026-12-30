# 项目级代理规范（ok-ww）

## 会话接手规则

1. **开工前先读基线文档**：每次新会话开始前，必须先阅读根目录的 `PLAN.md`，对照第 9 节复选清单确认当前所处阶段与未完成项。
2. **保持文档与代码同步**：完成阶段任务、修改串口协议、或校准实机 ROI / 硬件参数后，必须同步更新 `PLAN.md` 中对应章节与进度勾选框。

## 项目定位与技术栈约束

- **架构分工**：PC 端 Python 只读截屏、轻量 OpenCV 状态识别与状态机决策，通过物理串口（UART0）发送指令给 ESP32-S3；ESP32-S3 通过 Native USB OTG 口输出原生 USB HID 键盘与鼠标信号。
- **PC 端依赖红线**：保持纯自研轻量 Python（OpenCV + NumPy + PySerial + DXGI 主采集 / WGC 备用采集）。**禁止引入 MAA 或 `ok-script` 等第三方自动化框架**，不引入重型深度学习/OCR 推理。
- **合规边界**：仅使用只读屏幕捕获与标准 Arduino USB HID 协议，不读取或修改游戏内存与文件，不涉及反作弊对抗或 USB 设备 VID/PID 伪造。
- **游戏环境基准**：《鸣潮》PC 端默认键位，同时适配 `1920x1080` 与 `1280x720`（统一使用 `16:9` 归一化坐标），兼容独占全屏、无边框窗口与普通窗口模式。当前聚焦战斗循环（普攻、重击、`E`、`R`、`Q` 与 `1`/`2`/`3` 号位轮切）及战后按 `F` 吸收声骸（含短距寻找与误触保护）。

## 硬件与固件硬约定

- **开发板与工具链**：ESP32-S3 N16R8 双 USB 口开发板，使用 **Arduino IDE** 编译烧录。
- **关键编译选项**：`Board = ESP32S3 Dev Module`、`USB Mode = USB-OTG (TinyUSB)`、`USB CDC On Boot = Disabled`（确保 `Serial` 走物理 UART0，`USB` 口保持纯 HID）、`Flash Size = 16MB (128Mb)`、`PSRAM = OPI PSRAM`。
- **通信与引脚**：UART0 默认 `921600 bps`，二进制协议帧头 `0xAA 0x55` + `CRC-8/SMBUS`；物理急停键 `GPIO 0`（`BOOT`）；板载 RGB LED 默认 `GPIO 48`（在 `config.h` 中可配）。
- **实时性要求**：固件端 `KEY_TAP` 与 `MOUSE_CLICK` 必须采用非阻塞时间戳调度，禁止在主循环使用长时间 `delay()`；大位移 `MOUSE_MOVE` 必须在固件端自动拆分为 `[-127, 127]` 上报。

## 工程与安全底线

- **协议三端一致**：改动串口指令或 Payload 时，必须同步修改 `firmware/esp32s3_hid/protocol.h`、`pc/hid/protocol.py` 与 `PLAN.md` 第 3.3 节。
- **双端防失控**：
  - 固件端保留 `500 ms` 看门狗超时自动 `releaseAll()` 与 `BOOT` 键物理急停锁定。
  - PC 端所有键鼠发送路径必须经过前台窗口进程校验（`Client-Win64-Shipping.exe`，仅第 1 阶段联调测试脚本允许临时指定记事本），保留 `F8` 启动/暂停、`F9` 安全退出、`atexit` / 异常自动下发 `RELEASE_ALL` 以及 `--dry-run` 只读预览模式。
- **自然输入调度**：所有键鼠操作统一经由 `pc/hid/controller.py`（`HumanizedController`）下发，键鼠点击与间隔使用随机分布抖动，鼠标相对移动采用带随机偏移的三阶贝塞尔轨迹与非匀速加减速曲线（见 `PLAN.md` 第 6.3 节）。
- **模块化落地**：按 `PLAN.md` 第 8 节目录拆分小模块分步编写，先通过单模块与 Dry-Run 验证，再接入实机键鼠输出。
