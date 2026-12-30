# AI 操控 ESP32-S3 硬件键鼠操作手册

## 一、简介与工作原理

本手册面向需要操控真实电脑桌面的 AI Agent（人工智能代理）与自动化程序，说明如何向 ESP32-S3 开发板发送键盘与鼠标指令，由硬件发出标准 USB HID（Human Interface Device，人机接口设备）信号，实现对操作系统与任意前台窗口的真实物理操控。

系统通信链路如下：

```text
AI Agent / 控制脚本
    │  Python API（推荐）或裸串口二进制帧
    ▼
PC 物理串口（UART0，COMx，921600 bps，8N1）
    ▼
ESP32-S3 开发板（帧解析 + CRC-8 校验 + 非阻塞定时 + 500 ms 看门狗）
    ▼
Native USB OTG 口（标准 USB 键盘 + USB 相对鼠标）
    ▼
Windows 操作系统与当前前台窗口
```

AI 有两种操控接入方式：

1. **Python SDK（推荐）**：直接调用项目内置的 `pc.hid` 模块（`HidTransport` 与 `HumanizedController`），自动获得串口探测、150 ms 后台心跳、自然按键时长波动、三阶贝塞尔鼠标轨迹、前台窗口门禁和进程退出自动清键能力。
2. **原生串口二进制协议**：若 AI 运行在非 Python 环境或需要编写独立 MCP Server（Model Context Protocol Server，模型上下文协议服务端），可直接按第五章协议经串口收发二进制帧。

---

## 二、硬件连接与前置确认

发送任何键鼠指令前，AI 必须确认硬件连接正常且串口可用。

### 2.1 双 Type-C 口连接要求

ESP32-S3 N16R8 开发板带有两个 Type-C 接口，必须同时连接电脑：

- **UART / COM 口**：连接板载 USB 转串口芯片，用于接收 PC 发送的二进制指令帧。
- **USB / OTG 口**：直连芯片原生 USB 引脚，向电脑模拟物理键盘与鼠标。

### 2.2 串口探测与连通性验证

在项目根目录执行以下只读命令，检查可用串口并与 ESP32-S3 完成 `PING` 握手（不下发任何键鼠操作）：

```powershell
python -m pc.tools.test_hid_serial --list-ports
python -m pc.tools.test_hid_serial --mode ping
```

握手成功时，终端会输出串口号、协议版本号（`proto_ver=1`）、物理急停状态（`estop_locked`）和看门狗标志（`watchdog_tripped`）。

### 2.3 固件运行机制与 LED 状态灯

AI 必须掌握固件端的三个核心机制：

- **500 ms 硬件看门狗**：串口建立活跃通信后，若连续 500 ms 未收到任何合法帧，固件会立刻释放全部键盘与鼠标按键。因此控制程序在等待 AI 推理期间必须保持 150 ms 后台心跳不断开。
- **Windows 串口独占**：同一 `COM` 口不能被多个进程同时打开。推荐由一个常驻进程独占串口并向 AI 暴露调用接口，避免每次发一条指令都重复开关串口。
- **板载 RGB LED 状态**：黄色常亮表示待机，绿色常亮表示已连接且正常运行，红色常亮表示板载 `BOOT` 键触发了物理急停锁定，红色闪烁表示触发了 500 ms 看门狗超时清键。

---

## 三、安全操控守则

ESP32-S3 模拟的是真实物理键鼠，一旦失控会直接误操作桌面、终端或编辑器。AI 必须遵守以下五条安全守则：

1. **按任务绑定前台进程白名单**：初始化 `HidTransport` 时，应通过 `ForegroundGuard(allowed_processes=(...))` 指定允许接收输入的目标进程（例如 `notepad.exe`、`chrome.exe` 等）。当用户切走窗口或发生意外弹窗时，传输层会自动拦截输入并下发 `RELEASE_ALL`。
2. **优先发送自带松键的原子指令**：日常点击优先使用 `key_tap()`、`key_hold()`、`mouse_click()`，避免单独发 `key_down()` 后进入漫长推理导致卡键。
3. **组合键与拖拽必须使用 `try...finally`**：凡是显式调用 `key_down()` 或 `mouse_down()` 的组合键、拖拽或长按，必须在 `finally` 块中配对调用 `key_up()` / `mouse_up()` 或 `release_all()`。
4. **控制单次持续时长**：固件 `KEY_TAP` 与 `MOUSE_CLICK` 保持时长硬限幅为 10 ms～3,000 ms；软件侧 `key_hold()` 单次也建议控制在 3,000 ms 以内。
5. **响应物理急停不强行恢复**：收到 `ESTOP_LOCKED`（`0x04`）错误码或 `pong.estop_locked == True` 时，表示人工按下了板载 `BOOT` 键。AI 必须立即中止任务，等待人工再次按下 `BOOT` 键解锁。

---

## 四、Python SDK 实操手册（推荐）

所有示例均在工作区根目录 `d:\Agent\Antigravity\Workspace\ok-ww` 下运行。

### 4.1 建立连接并启动 150 ms 心跳

使用 `with HidTransport(...)` 上下文管理器可自动完成串口自动探测、`PING` 握手、150 ms 后台心跳线程启动，以及异常或退出时的自动 `RELEASE_ALL` 清理：

```python
from pathlib import Path
from pc.capture.window_utils import enable_dpi_awareness
from pc.hid import HidTransport, HumanizedConfig, HumanizedController, MouseButton
from pc.safety import ForegroundGuard

enable_dpi_awareness()  # 确保屏幕坐标与光标查询使用真实物理像素

hw_cfg = HumanizedConfig.from_yaml(Path("pc/config/hardware.yaml"))

# 按当前任务指定允许操控的前台进程名（不区分大小写）
guard = ForegroundGuard(allowed_processes=("notepad.exe",))

with HidTransport(
    port=hw_cfg.serial.port,       # "auto" 自动探测，或显式填 "COM5"
    baudrate=hw_cfg.serial.baudrate,
    heartbeat_interval_ms=hw_cfg.serial.heartbeat_interval_ms,
    guard_fn=guard,
) as transport:
    ctrl = HumanizedController(transport=transport, config=hw_cfg)
    # 在此处持续接收并执行 AI 下发的键鼠指令
```

### 4.2 键盘指令操作

**（1）单键点按与长按**

```python
# 随机自然时长点按（默认 45 ms～90 ms），返回 (是否发送成功, 实际毫秒数)
ok, hold_ms = ctrl.key_tap("enter")
ok, hold_ms = ctrl.key_tap("a", hold_ms=60)

# 长按指定时长（带 ±5% 自然抖动，异常时自动松开）
ok, hold_ms = ctrl.key_hold("w", duration_ms=800)
```

**（2）组合键与快捷键（如 `Ctrl+C`、`Alt+Tab`、`Win+R`）**

固件支持多键同时按下。实现组合键时，按住修饰键、点按主键、再在 `finally` 中释放修饰键：

```python
def send_hotkey(ctrl: HumanizedController, modifier: str, key: str) -> bool:
    if not ctrl.transport.key_down(modifier):
        return False
    try:
        ctrl.wait_action_gap()
        ok, _ = ctrl.key_tap(key, wait=True)
        return ok
    finally:
        ctrl.transport.key_up(modifier)

# 示例：复制（Ctrl+C）
send_hotkey(ctrl, "ctrl", "c")
```

**（3）ASCII 文本输入注意事项**

`pc/hid/protocol.py` 中的 `resolve_keycode()` 会将单个大写字母字符串（如 `"A"`）默认转为小写 ASCII，以防游戏键位误触发 `Shift`。若 AI 需要输入大写字母或 `Shift` 符号（如 `!`、`@`），请采用以下两种方式之一：

- 使用组合键方式显式按住 `"shift"` 再点按对应键；
- 直接传入整数键码（例如 `ord("A")` 为 `65`，Arduino `USBHIDKeyboard.press(65)` 会自动附带 `Shift` 输出大写 `A`）。

**（4）内置支持的字符串键名表**

| 分类 | 可传入键名（不区分大小写） |
| :--- | :--- |
| 字母与数字 | `"a"`～`"z"`、`"0"`～`"9"` 及常见半角符号（如 `" "`、`"-"`、`"."`、`","`、`";"`、`"/"`） |
| 功能键 | `"f1"`～`"f12"` |
| 控制键 | `"enter"` / `"return"`、`"esc"` / `"escape"`、`"tab"`、`"space"`、`"backspace"`、`"delete"` / `"del"` |
| 修饰键 | `"ctrl"` / `"lctrl"` / `"rctrl"`、`"shift"` / `"lshift"` / `"rshift"`、`"alt"` / `"lalt"` / `"ralt"`、`"win"` / `"lgui"` / `"rgui"` |
| 方向键 | `"up"`、`"down"`、`"left"`、`"right"` |

### 4.3 鼠标指令操作

**（1）点击、双击与滚轮**

```python
# 左键 / 右键 / 中键随机时长点击（左键默认带 1 px～2 px 微颤；精准点击按钮可设 allow_micro_jitter=False）
ctrl.mouse_click(MouseButton.LEFT, allow_micro_jitter=False)
ctrl.mouse_click(MouseButton.RIGHT, allow_micro_jitter=False)
ctrl.mouse_click(MouseButton.MIDDLE, allow_micro_jitter=False)

# 左键双击
ctrl.mouse_click(MouseButton.LEFT, allow_micro_jitter=False)
ctrl.wait_action_gap()
ctrl.mouse_click(MouseButton.LEFT, allow_micro_jitter=False)

# 滚轮平滑滚动（正值向上，负值向下，单步拆发并附带随机间隔）
ctrl.mouse_wheel_smooth(-5)
ctrl.mouse_wheel_smooth(3)
```

**（2）相对平滑移动与拖拽**

USB HID 鼠标原生使用相对位移 `(dx, dy)`。`mouse_move_smooth()` 会生成三阶贝塞尔弧线与 Minimum-Jerk 加减速轨迹，并通过亚像素残差累加器保证总位移零误差：

```python
# 向右移动 260 px、向下移动 120 px
ok, steps = ctrl.mouse_move_smooth(260, 120)

# 鼠标左键拖拽：按下 -> 平滑移动 -> 松开
if ctrl.transport.mouse_down(MouseButton.LEFT):
    try:
        ctrl.wait_action_gap()
        ctrl.mouse_move_smooth(300, 0)
    finally:
        ctrl.transport.mouse_up(MouseButton.LEFT)
```

**（3）移动到屏幕绝对坐标 `(target_x, target_y)` 并点击**

由于 Windows 指针灵敏度与“提高指针精确度”设置会影响单次相对位移的实际像素距离，AI 移动光标到指定屏幕坐标 `(target_x, target_y)` 时，应结合只读 `get_cursor_pos()` 与 ESP32 相对位移执行闭环收敛（通常 2～4 步即可精确命中）：

```python
import time
from pc.capture.window_utils import get_cursor_pos

def move_and_click_abs(
    ctrl: HumanizedController,
    target_x: int,
    target_y: int,
    button: int = MouseButton.LEFT,
    tolerance_px: int = 4,
    max_attempts: int = 7,
) -> bool:
    pos = get_cursor_pos()
    if pos is None:
        return False
    cx, cy = pos
    gain_x, gain_y = 1.0, 1.0

    for _ in range(max_attempts):
        err_x, err_y = target_x - cx, target_y - cy
        if abs(err_x) <= tolerance_px and abs(err_y) <= tolerance_px:
            break
        cmd_dx = int(round(err_x / gain_x)) or (1 if err_x > 0 else -1)
        cmd_dy = int(round(err_y / gain_y)) or (1 if err_y > 0 else -1)
        ok, _ = ctrl.mouse_move_smooth(cmd_dx, cmd_dy)
        if not ok:
            return False
        time.sleep(0.045)
        new_pos = get_cursor_pos()
        if new_pos is None:
            return False
        act_dx, act_dy = new_pos[0] - cx, new_pos[1] - cy
        if abs(cmd_dx) >= 12 and abs(act_dx) >= 4 and (act_dx * cmd_dx) > 0:
            gain_x = max(0.25, min(4.0, act_dx / cmd_dx))
        if abs(cmd_dy) >= 12 and abs(act_dy) >= 4 and (act_dy * cmd_dy) > 0:
            gain_y = max(0.25, min(4.0, act_dy / cmd_dy))
        cx, cy = new_pos

    if abs(target_x - cx) > tolerance_px * 2 or abs(target_y - cy) > tolerance_px * 2:
        return False
    ok, _ = ctrl.mouse_click(button=button, allow_micro_jitter=False)
    return ok
```

### 4.4 全键释放与安全退出

任何异常分支或任务中断时，调用 `ctrl.release_all()`（或 `transport.release_all()`）。该指令不受 `dry_run` 与前台门禁拦截，会无条件向 ESP32-S3 立即发送 `RELEASE_ALL` 帧，彻底松开全部按键。

---

## 五、串口二进制协议参考（跨语言 / 直发字节流）

若 AI 需要通过 Node.js、Go、Rust、C# 或独立 MCP Server 直接操作串口，请严格遵循以下二进制协议（与 `firmware/esp32s3_hid/protocol.h` 和 `pc/hid/protocol.py` 完全一致）。

### 5.1 串口参数与帧结构

- **串口配置**：默认 `921600` bps（`8N1`），无硬件流控。打开串口前必须将 `DTR` 与 `RTS` 置为 `False`，防止 ESP32-S3 复位重启。
- **字节序**：所有多字节整型（`uint16`、`int16`）均为小端序（Little-Endian）。
- **帧结构**：

```text
+--------+--------+------+-----+------------------+-------+
| SOF_0  | SOF_1  | CMD  | LEN |     PAYLOAD      | CRC8  |
|  0xAA  |  0x55  | 1 B  | 1 B |    0～32 字节     |  1 B  |
+--------+--------+------+-----+------------------+-------+
```

- **CRC8 算法**：CRC-8/SMBUS（多项式 `0x07`，初始值 `0x00`，无输入输出反转，结果异或 `0x00`），校验字节范围为 `[CMD, LEN, PAYLOAD...]`。

### 5.2 PC → ESP32-S3 指令表

| CMD | 指令名 | Payload 格式（小端序） | 行为说明 |
| :--- | :--- | :--- | :--- |
| `0x01` | `PING` | 无（`LEN=0`） | 握手与状态查询，固件回复 `0x81 PONG` |
| `0x02` | `HEARTBEAT` | 无（`LEN=0`） | 保活心跳，每 150 ms 发送一次以重置 500 ms 看门狗 |
| `0x03` | `RELEASE_ALL` | 无（`LEN=0`） | 立即释放全部键盘键、鼠标键并清空固件定时槽 |
| `0x10` | `KEY_DOWN` | `uint8 keycode` | 按下指定键（Arduino `USBHIDKeyboard` 键码） |
| `0x11` | `KEY_UP` | `uint8 keycode` | 松开指定键 |
| `0x12` | `KEY_TAP` | `uint8 keycode`, `uint16 hold_ms` | 固件非阻塞定时点按，到期自动松开（限幅 10 ms～3,000 ms） |
| `0x20` | `MOUSE_DOWN` | `uint8 btn_mask` | 按下鼠标键（`0x01` 左、`0x02` 右、`0x04` 中，可按位或组合） |
| `0x21` | `MOUSE_UP` | `uint8 btn_mask` | 松开鼠标键 |
| `0x22` | `MOUSE_CLICK` | `uint8 btn_mask`, `uint16 hold_ms` | 固件非阻塞鼠标点击，到期自动松开（限幅 10 ms～3,000 ms） |
| `0x23` | `MOUSE_MOVE` | `int16 dx`, `int16 dy` | 鼠标相对位移，固件自动按 `-127`～`127` 拆分多包上报 |
| `0x24` | `MOUSE_WHEEL` | `int8 delta` | 鼠标滚轮滚动（正值向上，负值向下） |

### 5.3 标准十六进制示例帧

以下示例帧均已通过 `pc/hid/protocol.py` 校验，可直接用于串口调试工具或自研客户端单测：

| 含义 | 完整十六进制字节流 |
| :--- | :--- |
| `PING` 握手 | `AA 55 01 00 15` |
| `HEARTBEAT` 心跳 | `AA 55 02 00 2A` |
| `RELEASE_ALL` 全部松键 | `AA 55 03 00 3F` |
| `KEY_TAP` 点按 `'a'`（`0x61`）60 ms | `AA 55 12 03 61 3C 00 67` |
| `MOUSE_CLICK` 左键（`0x01`）55 ms | `AA 55 22 03 01 37 00 63` |
| `MOUSE_MOVE` 相对移动 `dx=+100, dy=-50` | `AA 55 23 04 64 00 CE FF 0A` |
| `MOUSE_WHEEL` 向下滚 3 格（`-3`） | `AA 55 24 01 FD 00` |

### 5.4 ESP32-S3 → PC 回包与错误码

固件正常执行高频键鼠指令时静默不回包，以降低串口阻塞；仅在收到 `PING` 或发生异常时返回以下两类帧：

- **`0x81 PONG`**：Payload 为 `[proto_ver: uint8, state_flags: uint8]`。`state_flags` 的 `bit0` 表示物理急停锁定（`ESTOP_LOCKED`），`bit1` 表示看门狗曾超时（`WATCHDOG_TRIPPED`）。
- **`0x8F NACK`**：Payload 为 `[orig_cmd: uint8, err_code: uint8]`，错误码定义如下：

| 错误码 | 常量名 | 含义与 AI 处置方式 |
| :--- | :--- | :--- |
| `0x01` | `BAD_CRC` | CRC-8 校验失败；检查串口干扰或校验实现，重发当前帧 |
| `0x02` | `BAD_LEN` | Payload 字节数与指令定义不符；修正封包代码，停止重试 |
| `0x03` | `UNKNOWN_CMD` | 未知指令码；核对表 5.2 中的 `CMD` 定义 |
| `0x04` | `ESTOP_LOCKED` | 板载 `BOOT` 键急停已锁定；立即停止发包并等待人工再次按下 `BOOT` 键解锁 |
| `0x05` | `INVALID_PARAM` | 键码为 0 或鼠标按键掩码无效；修正参数后重试 |
| `0x06` | `TIMER_FULL` | 固件非阻塞定时槽（上限 8 个并发按键）已满；等待 100 ms 并降低并发发包速率 |

---

## 六、AI 真实操控标准闭环与故障排查

### 6.1 推荐暴露给 AI 的最小工具原语

若将本能力封装为 MCP Server 或本地服务供大模型调用，建议由常驻进程持有 `HidTransport` 与 `HumanizedController`，向 AI 暴露以下 8 个最小原子工具，而非直接让大模型拼接字节流：

1. `capture_screen()`：截取当前屏幕或目标窗口画面，供多模态 AI 观察状态。
2. `get_device_status()`：查询当前前台进程、光标位置、串口连通性与 `estop_locked` 状态。
3. `key_tap(key, hold_ms)`：发送单键点按。
4. `key_hotkey(modifiers, key)`：发送组合键并自动确保释放修饰键。
5. `mouse_move_abs(x, y)` / `mouse_click_abs(x, y, button)`：闭环移动至绝对坐标并点击。
6. `mouse_drag_abs(x1, y1, x2, y2)`：闭环移动至起点、按住左键拖至终点后松开。
7. `mouse_wheel(steps)`：平滑滚轮滚动。
8. `release_all()`：紧急释放全部键盘与鼠标按键。

### 6.2 标准执行闭环

AI 操控真实桌面时，应严格按“观察 → 校验 → 单步执行 → 复核”的节奏推进：

1. **校验环境**：确认设备未处于急停锁定，且当前前台窗口位于允许操作的白名单进程内。
2. **观察画面**：截屏获取最新视觉信息与当前光标位置，定位目标控件的物理像素坐标。
3. **执行单步动作**：调用一次最小原子键鼠工具，检查返回值是否为 `True`。
4. **等待并复核**：等待界面响应（一般操作 200 ms～400 ms，打开软件或网页 1 s～3 s），重新截屏确认预期变化发生；若同一操作连续 3 次无响应，立即停止并向用户汇报。

### 6.3 常见故障排查清单

| 现象 | 常见原因 | 排查与处置方式 |
| :--- | :--- | :--- |
| 所有键鼠方法均返回 `False` | 前台窗口不在 `ForegroundGuard` 白名单，或处于 `dry_run=True` | 检查目标窗口是否在前台且未最小化，核对 `allowed_processes` 配置 |
| 串口打开报 `Access is denied` | 另一进程（如主程序、GUI 或串口监视器）正在占用 `COM` 口 | 关闭占用该串口的其他程序，由单一常驻服务独占串口 |
| 开发板红灯常亮且收到 `ESTOP_LOCKED` | 人工按下了开发板上的 `BOOT` 物理急停键 | 停止所有自动操作，等待人工再次按下 `BOOT` 键解除锁定 |
| 开发板红灯闪烁且按键提前松开 | PC 超过 500 ms 未发任何帧，触发硬件看门狗 | 确认 `HidTransport` 心跳线程已启用，或自研客户端每 150 ms 发送一次 `HEARTBEAT` |
| `mouse_move_smooth()` 发包成功但光标没动 | USB OTG 口未插好、使用了纯充电线，或当前处于隐藏光标的锁视角画面 | 确认双 Type-C 口均用数据线连接电脑，且设备管理器中已识别出 HID 键盘和鼠标 |
| 打开串口瞬间开发板重启失联 | 串口库默认拉高了 `DTR` / `RTS` 触发自动下载复位电路 | 打开串口前显式设置 `dtr=False`、`rts=False`（`HidTransport` 已内置处理） |
