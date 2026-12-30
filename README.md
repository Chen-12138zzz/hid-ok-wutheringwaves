# **[hid-ok-wutheringwaves](https://github.com/Chen-12138zzz/hid-ok-wutheringwaves)**

`ok-ww` 是一套面向《鸣潮》PC 端的轻量级战斗自动化系统。系统采用“PC 端纯视觉识别与决策 + ESP32-S3 原生 USB HID 硬件执行”架构，不读取或修改游戏内存与文件，不引入 MAA 或 `ok-script` 等第三方自动化框架。

当前项目已完成**第 1～4 阶段全部核心代码开发与 34 项单元测试**（ESP32-S3 固件、多模式画面采集、纯 OpenCV 七大战斗状态识别、轮切状态机与战后声骸吸收全流程已打通）。详细设计与分阶段路线图见 [PLAN.md](PLAN.md)。

## ⚠️ 免责声明

本软件为外部辅助工具，旨在自动化《鸣潮》的部分游戏流程。它完全通过模拟常规用户界面与游戏交互，遵循相关法律法规。本项目旨在简化用户的重复性操作，不会破坏游戏平衡或提供不公平优势，也绝不会修改任何游戏文件或数据。

本软件开源、免费，仅供个人学习与交流使用，请勿用于任何商业或营利性目的。开发者团队拥有本项目的最终解释权。因使用本软件而产生的任何问题，均与本项目及开发者无关。

请注意，根据库洛官方的《鸣潮》公平运营声明：

> 严禁利用任何第三方工具破坏游戏体验。我们将严厉打击使用外挂、加速器、作弊软件、宏脚本等违规工具的行为，这些行为包括但不限于自动挂机、技能加速、无敌模式、瞬移、修改游戏数据等操作。一经查证，我们将视违规情况和次数，采取包括但不限于扣除违规收益、冻结或永久封禁游戏账号等措施。

**使用本软件即表示您已阅读、理解并同意以上声明，并自愿承担一切潜在风险。**

## 硬件准备与双 USB 口接线

本项目基于 **ESP32-S3 N16R8 双 Type-C 接口开发板**（典型形态为 ESP32-S3-DevKitC-1 N16R8）。请使用两根具备数据传输能力的 Type-C 数据线，将开发板的两个接口同时接入同一台 PC：

1. **UART / COM 口**（经板载 USB 转串口芯片连接至 `UART0`）：用于 Arduino IDE 烧录固件，并在运行期接收 PC 端下发的二进制控制帧。
2. **USB / OTG 口**（直连 `GPIO 19`、`GPIO 20`）：仅运行原生 USB HID 设备，向 Windows 系统上报标准 USB 键盘与鼠标信号。

## Arduino IDE 固件编译与烧录步骤

请按以下顺序在 Arduino IDE 中完成固件配置与烧录。

### 1. 安装开发板支持包

打开 Arduino IDE，进入 **文件 → 首选项**，在“附加开发板管理器网址”中填入 Espressif 官方索引地址，随后在 **开发板管理器** 中搜索并安装 `esp32`（建议使用 `3.x` 版本，内含 `rgbLedWrite()` 支持）。

### 2. 打开固件工程并确认引脚配置

在 Arduino IDE 中打开固件主文件：

```text
firmware/esp32s3_hid/esp32s3_hid.ino
```

如需调整硬件参数，请编辑同目录下的 [config.h](firmware/esp32s3_hid/config.h)：

- `UART_BAUD_RATE`：默认 `921600` bps；若线材干扰导致误码，可改为 `115200` bps（需同步修改 `pc/config/hardware.yaml`）。
- `LED_PIN`：默认 `48`（部分 N16R8 批次为 `38`），设置 `ENABLE_LED 0` 可关闭板载灯。
- `ESTOP_BUTTON_PIN`：默认 `0`（板载 `BOOT` 物理急停键）。

### 3. 核对工具菜单必填选项

在 Arduino IDE 顶部菜单 **工具（Tools）** 中严格核对以下配置项。若 `USB Mode` 或 `USB CDC On Boot` 配置错误，固件编译阶段会直接报错提醒。

| Arduino IDE 菜单项 | 必填值                                   | 作用说明                                          |
|:------------------ |:---------------------------------------- |:------------------------------------------------- |
| Board              | `ESP32S3 Dev Module`                     | 匹配 ESP32-S3 芯片                                |
| USB Mode           | `USB-OTG (TinyUSB)`                      | 启用原生 USB HID 键盘与鼠标                       |
| USB CDC On Boot    | `Disabled`                               | 确保 `Serial` 走物理 UART0，原生 USB 口保持纯 HID |
| Flash Size         | `16MB (128Mb)`                           | 匹配 N16 闪存                                     |
| PSRAM              | `OPI PSRAM`                              | 匹配 R8（8 MB Octal PSRAM）                       |
| Partition Scheme   | `Default 4MB with spiffs` 或 `16M Flash` | 保持默认即可                                      |
| Port               | 电脑识别到的 UART `COMx` 口              | 烧录与运行时均使用此串口                          |

### 4. 上传与设备上电检查

点击 **上传（Upload）** 完成烧录，随后将两个 Type-C 接口均接入 PC。正常情况下应同时满足以下两项现象：

- Windows 设备管理器中同时出现 UART 串口 `COMx`，以及新增的标准 HID 键盘与鼠标设备。
- 开发板板载 RGB LED 亮起**黄色常亮**（上电待机态）。

板载 RGB LED 状态编码如下：

| LED 状态 | 固件状态           | 说明                                                 |
|:-------- |:------------------ |:---------------------------------------------------- |
| 黄色常亮 | `STANDBY`          | 上电待机，或收到 `RELEASE_ALL` 后处于安全暂停态      |
| 绿色常亮 | `ACTIVE`           | 已与 PC 建立通信并持续收到心跳，正常运行中           |
| 红色常亮 | `ESTOP_LOCKED`     | 板载 `BOOT` 键触发物理急停锁定，拒绝执行键鼠指令     |
| 红色闪烁 | `WATCHDOG_TIMEOUT` | 触发 `500 ms` 硬件看门狗超时保护并已自动释放全部键鼠 |

## PC 端环境安装与第 1 阶段联调

### 1. 安装 Python 依赖

建议使用 Python 3.10 及以上版本，在项目根目录执行：

```powershell
pip install -r requirements.txt
```

### 2. 运行离线单元测试

在连接硬件前，可先运行 PC 端单元测试，校验二进制协议、CRC-8/SMBUS、三阶贝塞尔加减速轨迹（零累计误差）以及前台安全门禁逻辑：

```powershell
python -m unittest discover -s tests -v
```

### 3. 硬件串口与记事本安全联调

联调工具 [test_hid_serial.py](pc/tools/test_hid_serial.py) 默认启用**前台窗口进程白名单保护**（默认仅允许 `notepad.exe`），窗口失焦时会自动拦截输出并立即发送 `RELEASE_ALL`。

先查看本机候选串口并执行 `PING → PONG` 握手：

```powershell
python -m pc.tools.test_hid_serial --list-ports
python -m pc.tools.test_hid_serial --mode ping
```

如需手动指定串口号，可追加 `--port COM5`（或在 [hardware.yaml](pc/config/hardware.yaml) 中修改 `serial.port`）。握手成功后，打开 Windows 记事本，按以下顺序逐项验收：

```powershell
# 1. 键盘随机时长短按与长按测试（切换焦点到记事本后自动开始）
python -m pc.tools.test_hid_serial --mode keyboard --process notepad.exe

# 2. 鼠标左/中/右键点击微颤、大位移贝塞尔加减速移动（误差为 0）与滚轮测试
python -m pc.tools.test_hid_serial --mode mouse --process notepad.exe

# 3. 500 ms 硬件看门狗超时自动清键测试（停止心跳后观察按键自动释放且红灯闪烁）
python -m pc.tools.test_hid_serial --mode watchdog --process notepad.exe

#    可选：强制终止进程实测极端崩溃场景下的看门狗保护
python -m pc.tools.test_hid_serial --mode watchdog --process notepad.exe --simulate-crash

# 4. 板载 BOOT 键物理急停锁定与恢复测试
python -m pc.tools.test_hid_serial --mode estop
```

如需仅在控制台预览流程而不发送真实键鼠指令，可在任意命令后追加 `--dry-run`。

## 第 2 阶段：画面采集与 ROI 实时校准

启动《鸣潮》客户端后，可使用 [calibrate_roi.py](pc/tools/calibrate_roi.py) 验证 1080p 与 720p 在全屏、无边框窗口及普通窗口模式下的采集帧率、前台门禁状态与 11 个战斗 UI 的归一化 ROI 坐标。

```powershell
# 1. 查看本机物理显示器编号与坐标
python -m pc.tools.calibrate_roi --list-monitors

# 2. 无界面采集测速（默认追踪 Client-Win64-Shipping.exe，验证 >= 20 FPS 且无黑屏）
python -m pc.tools.calibrate_roi --benchmark 5

# 3. 打开实时可视化 ROI 校准窗口（自动显示 FPS 与 ForegroundGuard 状态）
python -m pc.tools.calibrate_roi

# 4. 如需在双屏副屏预览主屏全屏游戏，或加载离线 PNG 截图微调
python -m pc.tools.calibrate_roi --monitor 0
python -m pc.tools.calibrate_roi --image captures/ww_1920x1080.png
```

校准窗口常用快捷键如下：

- `N` / `B`（或 `Tab`）：切换当前选中的 ROI 区域。
- **鼠标左键拖拽**：重绘当前选中的 ROI 框，自动换算为 `16:9` 归一化坐标。
- `P` / 空格：冻结或恢复当前画面，便于精细拖拽。
- `W`：将更新后的坐标写回 [roi_16_9.yaml](pc/config/roi_16_9.yaml)。
- `S`：保存原始画面与带框标注截图至 `captures/` 目录。
- `R`：重新读取配置文件，放弃未保存修改；`Q` / `Esc` 退出。

## 第 3 阶段：纯 OpenCV 视觉识别与 Dry-Run 实机预览

在启动《鸣潮》并进入战斗或战后掉落声骸场景后，可运行 [main.py](pc/main.py) 的 `--dry-run` 模式。该模式完整执行画面采集、七大战斗状态识别与实时可视化叠加，且禁止下发任何键鼠指令。

```powershell
# 1. 实机鸣潮 Dry-Run 实时叠加预览（不下发键鼠）
python -m pc.main --dry-run

# 2. 双屏场景：在副屏预览主屏全屏游戏
python -m pc.main --dry-run --monitor 0

# 3. 离线加载本地 1080p / 720p 截图检查识别指标
python -m pc.main --dry-run --image captures/ww_1920x1080.png

# 4. 无界面模式：仅在终端周期输出识别结果与纯 CPU 耗时均值
python -m pc.main --dry-run --no-window
```

Dry-Run 预览窗口快捷键如下：

- `S`：保存当前原始画面与叠加标注图至 `captures/`，便于微调 [roi_16_9.yaml](pc/config/roi_16_9.yaml) 中的颜色阈值。
- `C`：清空已缓存的角色协奏属性色（切换队伍成员后可按此键刷新）。
- `Q` / `Esc` 或全局热键 `F9`：安全退出预览。

## 第 4 阶段：实机自动战斗与战后声骸吸收

确认 ESP32-S3 双口已接入、且 `--dry-run` 预览识别正常后，可启动完整实机战斗主程序。程序默认以**暂停态**启动，且强制启用前台进程白名单校验（仅放行 `Client-Win64-Shipping.exe`）。

```powershell
# 1. 启动实机自动战斗与战后声骸吸收（默认暂停，零额外预览开销）
python -m pc.main

# 2. 双屏实机联调：额外开启副屏叠加监控窗，实时查看状态机决策
python -m pc.main --preview --monitor 0

# 3. 如需先在实机中查看状态机决策而不下发真实键鼠指令
python -m pc.main --dry-run

# 4. 启动轻量图形化控制台界面（基于标准库 tkinter，无需额外依赖）
python -m pc.gui
# 或等价命令：
python -m pc.main --gui
```

图形化控制台支持以下功能：

- 切换 **Dry-Run 只读预览** / **实机 ESP32-S3 HID 模式**，并可选择是否弹出 OpenCV 叠加预览窗。
- 刷新并一键 `PING` 探测 ESP32-S3 串口，选择采集后端（`auto` / `dxgi` / `wgc`）与显示器编号。
- 可视化调整轮切顺序、声骸技能 `Q`、最大站场时间、战后声骸吸收与走位绕圈开关，并支持一键保存回 YAML 配置文件。
- 实时展示引擎状态、ESP32 串口状态、前台窗口门禁、采集帧率与识别耗时、当前在场槽位、`E`/`Q`/`R` 技能灯、协奏能量条与运行日志。
- 内置 **启动/暂停 (`F8`)**、**急停清键 (`RELEASE_ALL`)**、**重置协奏属性色** 与 **打开 ROI 校准工具** 快捷按钮。

运行期控制与安全快捷键如下：

- `F8`：切换自动化**运行 / 暂停**。切回暂停时立即向 ESP32-S3 下发 `RELEASE_ALL` 并重置状态机。
- `F9`：立即安全退出程序并释放全部键鼠（含方向键 `W`/`A`/`S`/`D`）。
- 板载 `BOOT` 键：ESP32-S3 硬件级急停锁定（红灯常亮），再次按下解除。
- 轮切顺序、是否按 `Q` 声骸、重击周期及战后声骸吸收开关可在 [team_rotation.yaml](pc/config/team_rotation.yaml) 中按配队微调；键位映射见 [keymap.yaml](pc/config/keymap.yaml)。

## 故障排查

- **自动探测串口失败**：检查 Arduino IDE 中 `USB CDC On Boot` 是否设为 `Disabled`，并确认设备管理器中的 COM 端口号与 [hardware.yaml](pc/config/hardware.yaml) 中的波特率一致。
- **板载 RGB LED 不亮**：部分 ESP32-S3 N16R8 批次将 RGB 灯连接在 `GPIO 38`，请将 [config.h](firmware/esp32s3_hid/config.h) 中的 `LED_PIN` 修改为 `38` 后重新烧录。
- **串口高波特率偶发误码**：将 `config.h` 中的 `UART_BAUD_RATE` 与 `hardware.yaml` 中的 `serial.baudrate` 同步降为 `115200`。
