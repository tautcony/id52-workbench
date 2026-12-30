# 并行 LCD 控制器与显示链路（DS12 — ST7796S）

对应模块：`emu/hardware/board/lcd.py`（`LcdController`）。

## 1. 实机情况

- **物理接口**：16-bit 8080 并行只写总线，映射到 `DISPLAY_IO`（`0x06000000..0x0601FFFF`）。地址线 `A16`（偏移 `0x10000`）作为命令/数据选择（RS）：
  - `0x0600FFFE`（`RS = 0`）：命令口（低 8 位为命令码 `0x00xx`）。
  - `0x0601FFFE`（`RS = 1`）：数据口（参数取低 8 位，`RAMWR` 像素为完整 16-bit 大端 RGB565 半字）。
- **控制器与分辨率**：**ST7796S**，有效显示区 `320 × 280` RGB565（`89,600` 像素 / `179,200` 字节）。初始化配置 `MADCTL = 0x48`、`COLMOD = 0x55`、窗口 `0..319` × `0..279` 后执行 `SLPOUT`（`0x11`）与 `DISPON`（`0x29`）；刷屏通过 `0x2A`、`0x2B`、`0x2C`（`RAMWR`）写入。
- **五版本一致性（1.22–1.27）**：全部 5 版 LCD 驱动长度（`0x497` B）与 74 处 MMIO 引用相对偏移完全一致，仅固件私有源缓冲地址不同（1.22–1.25 为 `0x0000B8D8`，1.26–1.27 为 `0x0000B8DC`）。
- **背光与电源联动**：
  - `PORTG.PODR`（`0x8C030`）`bit7` 控制背光开关（`0x08` 熄灭，`0x88` 开启）。
  - `DAC` 通道 1（`0x88042`）控制背光亮度档位（最高 `0x0BFF`，调暗如 `0x017F`，熄灭为 `0`）。
  - 关机时进入 `WAIT` 并同时拉低 `PG7` 与清零 `DAC`；待机超时仅熄灭背光；按住 `PTT` 时 `PG7` 与 `DAC` 保持有效。

### 双色指示灯

- `BLED`（绿灯，高有效）：`PF5`（`PORTF.PODR` `0x8C02F` `bit5`），由两路静噪状态（`PORTC.0`/`PORTC.1` 低电平有效）驱动。
- `TXLED`（红灯，高有效）：ID-52 接 `IC38 QG`（16 位移位链锁存值 `bit6`）；ID-50 接 `IC44 P61`。

## 2. 当前模拟

- `LcdController` 挂载于 `MemoryBus.bind_display_io()`，强制校验 16-bit 写宽，解析 `CASET`（`0x2A`）、`RASET`（`0x2B`）、`RAMWR`（`0x2C`）、`RAMWRC`（`0x3C`）、`SWRESET` 等命令，维护 `320×280` 虚拟 GRAM 与单调递增的 `generation`。
- 前端、PNG 导出、`frame_raw()` 与 WebSocket 推流统一读取 `LcdController.snapshot()`，完全不依赖固件私有 `FB_BASE`。
- 屏幕亮度在 Web 画布上按 `sqrt(DAC / 0x0BFF)`（上限 1）近似缩放；原始 RGB565 与 PNG 导出不做调光，按 `display_visible()` 判断是否输出黑帧。外接直流电源关机充电时，背光熄灭但 LCD 仍可显示。
- 指示灯状态由 `EmuSession.tx_led_on()` 与 `EmuSession.busy_led_on()` 读取对应锁存位 / `PF5` 导出至 UI。
- 文本观察器按 NOR 页缓存 `ID52UMAP` 映射，未命中时回退 CP932；芯片写入或快照恢复时清空缓存。

### 文字解码与弹窗

文本观察器使用固件字形码和当前 NOR 页的映射表。固件升级等双边框对话框返回 `dialog`，保留页头和弹窗正文，隐藏底层文件列表和光标。

构建工具 `tools/_id52/text.py` 在 `component4` 点阵后追加 `ID52UMAP` 大端表（8 B 标识 + u16 版本 1 + u16 条目数 + u32 CRC32 + `(u16 固件码, u32 Unicode)` 有序记录），供文本观察器准确解码汉化外字。

## 3. 简化 / 未实现

- 不模拟 8080 总线读写回、写周期时序、LCD 扫描刷新率及撕裂效应（TE）。
- Gamma / 电源控制寄存器（`0xB1`/`0xB5`/`0xC0..C5`/`0xE0`/`0xE1`/`0xE8` 等）仅接受不渲染物理光学曲线。
- Web 背光亮度曲线（`sqrt`）为视觉近似，未用实机亮度计标定。
- 升级弹窗遮挡裁剪仅针对当前 `320×280` 彩屏标准双线边框样式（`x=10..309`）。

## 4. 验证命令

```sh
uv run --locked python -m unittest tests/emu/hardware/board/test_lcd.py -v
uv run --locked python -m unittest tests.emu.runtime.test_screen_text
```

### 1.27 关机与唤醒采样

运行 `uv run --locked --isolated --python pypy3.11 python -m unittest tests.e2e.test_id52_e2e.EndToEndHardwareDspTests.test_build_127_power_off_and_wake`。加前缀 `ID52_EMU_NO_NATIVE=1` 可对照 Python 后端。

使用原厂固件、`52_JPN_250909.icf` 和 6500 ticks 启动快照。按住 PWR 1000 ticks 后背光仍亮，画面与待机不同。到 1500 ticks 松键时，C 后端已熄屏，Python 后端仍亮。再过 12000 ticks，两者都进入充电显示。断开直流电源 3000 ticks 后进入深度待机。再次按 PWR 500 ticks，从按下起算 5000 ticks 时 CPU 已唤醒且背光已亮，但两次观测的可见帧仍为空。到 5500 ticks 时都已重绘。以上是模拟器采样时点，不代表实机时限。
