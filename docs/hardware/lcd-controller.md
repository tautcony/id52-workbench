# 并行 LCD 控制器（ST7796S）与五版本总线协议

对象：`emu/hardware/board/lcd.py`（`LcdController`），对应 `build/122`–`build/127` 对并行 `DISPLAY_IO`（`0x06000000..0x0601FFFF`）的访问协议。

## 1. 总线映射与控制器协议

在 `build/127` + `52_JPN_250909.icf` 冷启动至待机界面及 `VOL`/`MENU` 交互期间，
通过 `MemoryBus.bind_display_io()` 捕获全部访问：

- **总线形态**：16-bit 8080 并行只写总线（全部为 `size=2` 写入，零 1/4 字节写入，零读取）。
- **RS 地址线**：地址位 `A16`（偏移 `0x10000`）作为命令/数据选择：
  - `0x0600FFFE`（`RS = 0`）：命令口，低 8 位为命令码 `0x00xx`；
  - `0x0601FFFE`（`RS = 1`）：数据口，命令参数使用低 8 位 `0x00xx`，`RAMWR` 像素使用完整 16-bit 大端 RGB565 半字。
- **控制器型号与命令集**：**ST7796S**（MIPI DCS + Sitronix CSCON `0xF0` 解锁 `0xC3`/`0x96`、锁定 `0x3C`/`0x69`）：
  - 初始化序列（`tick=673`，`PC=0xFFF1428D..0xFFF146A6`）：`0x28`（DISPOFF）→ `0x36`（MADCTL=`0x48`）→ `0x3A`（COLMOD=`0x55`, 16-bit RGB565）→ 面板/电源/Gamma 配置（`0xB1`/`0xB5`/`0xC0`/`0xC1`/`0xC2`/`0xC5`/`0xE8`/`0xE0`/`0xE1`）→ `0x2A`（`0..319`）→ `0x2B`（`0..279`）→ `0x11`（SLPOUT），清屏后于 `tick=1030` 发 `0x29`（DISPON）。
  - 刷屏序列：每次刷屏设置闭区间窗口 `0x2A (0..319)`、`0x2B (0..279)`，随后发 `0x2C`（RAMWR，`PC=0xFFF1420F`）并连续写入 `89,600` 个 16-bit RGB565 像素（`PC=0xFFF14238`）。

## 2. 五版本一致性核对

扫描五版 `component1.bin`（MDE=0 大端字交换指令流）中所有指向 `0x06000000..0x0601FFFF` 的立即数加载：

| 版本 | `0x0600FFFE` (CMD) | `0x0601FFFE` (DATA) | 其他 `0x0600xxxx` | LCD 驱动区间（`0x497` B） | 固件私有 `FB_BASE` |
| --- | --- | --- | --- | --- | --- |
| `1.22` | 43 | 31 | 0 | `0xFFF139BE..0xFFF13E55` | `0x0000B8D8` |
| `1.23` | 43 | 31 | 0 | `0xFFF13C1B..0xFFF140B2` | `0x0000B8D8` |
| `1.25` | 43 | 31 | 0 | `0xFFF140FF..0xFFF14596` | `0x0000B8D8` |
| `1.26` | 43 | 31 | 0 | `0xFFF1420B..0xFFF146A2` | `0x0000B8DC` |
| `1.27` | 43 | 31 | 0 | `0xFFF14203..0xFFF1469A` | `0x0000B8DC` |

- `1.22` 与 `1.27` 的 LCD 驱动区间长度（`0x497` 字节）及全部 74 处 MMIO 引用相对偏移完全一致；差异仅在于固件私有源缓冲地址（`1.22`–`1.25` 为 `0x0000B8D8`，`1.26`–`1.27` 为 `0x0000B8DC`）与相对跳转位移。
- 切换至 `LcdController` 虚拟 GRAM 后，`emu/ui_server.py` 已完全移除 `FB_BASE = 0x0000B8DC`，五版共享同一帧采集路径。

## 3. 逐像素核对与快照一致性

- **整帧逐像素一致**：`build/127` + `52_JPN_250909.icf` 待机画面（82,126 个非零像素）与 `VOL+1` 重绘后画面（81,612 个非零像素），`LcdController.frame_bytes()`（179,200 字节大端 RGB565）与固件源缓冲 `0x0000B8DC` 均达到 **0 / 89,600 像素差异**。
- **局部窗口更新**：在实机待机 GRAM 上写入 `10×10` 局部窗口（`x=10..19, y=20..29`），窗口内全部 100 像素精确更新，窗口外全部像素零改动。
- **同代快照**：`frame_raw()`、`render_png()`、`frame_png()`（按 `lcd.generation` 和可见状态缓存）、`state_dict()`（暴露 `lcd_generation`）及 `emu/server/stream.py` 统一读取 `LcdController.snapshot()`。

## 4. 模拟器内部实现与验证

- **`LcdController`（`emu/hardware/board/lcd.py`）**：挂载于 `MemoryBus.bind_display_io()`，强制校验 16-bit 写宽；内部维护命令状态机（`CASET` `0x2A`、`RASET` `0x2B`、`RAMWR` `0x2C`、`RAMWRC` `0x3C`、`SWRESET` 等）、当前写入坐标指针及 `320×280` 大端 RGB565 虚拟 GRAM（`179,200` 字节）。每次 GRAM 写入递增 `generation`，确保 `frame_bytes()`、`render_png()` 与 WebSocket 推流读取同一代快照。

```sh
uv run --locked python -m unittest tests/test_p2_lcd.py -v
```

## 5. 待机背光与供电（1.27）

原厂 ROM、`52_JPN_250909.icf`，启动 6500 ticks。复现用例直接修改设置 RAM，保留固件同步、计时和 GPIO 输出路径，不修改 EEPROM 文件。

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest tests.test_p4_peripherals.EndToEndHardwareDspTests.test_build_127_auto_backlight_timeout_and_wake
```

| 设置 | RAM | 运行时副本 | 取值或用途 |
| --- | --- | --- | --- |
| Backlight | `0x3D678` | `0x41F70` | `0xFFEFD9E7` 根据运行状态调整模式 |
| Backlight Timer | `0x3D677` | `0x41F72` | `0xFFEFDA31` 查 `0x9CEC`，25/50/150 个 200 ms 周期 |
| Brightness | `0x3D67A` | `0x41F71` | 档位加一，0 档留给熄灭 |
| Dim Screen | `0x3D712` | `0x41F73` | 1 时进入调暗阶段 |
| Dim Timer | `0x3D713` | `0x41F75` | `0xFFEFDA4D` 查 `0x9C58` |
| Brightness (Dim) | `0x3D714` | `0x41F74` | 档位加一 |

模式指针表（组件文件偏移 `0x2A918`）依次为 OFF、ON、Auto、Auto (DC IN:ON)。原始 ICF 和本次根目录 `52_eeprom.bin` 均为模式 3。空闲至 tick 18500 时，`0x41BE7` 为 6（来自 `0x403B3`），`0xFFEFDAB4` 起的分支持续清零 `0x4BA45`。该条件下保持常亮，未验证真实电源输入检测。

改为 Auto (2)、5sec (0)、Dim Screen OFF 后，按 SQL 200 ticks 再释放。释放后 4500 ticks 仍亮，5500 ticks 时熄灭，再按 SQL 200 ticks 恢复。期间 `PORTF.5` 保持高，`PORTG.PODR`（`0x8C030`）从 `88` 变为 `08` 再恢复 `88`。`0xFFEFDC58` 选择档位，`0xFFEFDB58` 查 `0xFFE06A07`，`0xFFEFDB95` 写 bit 7。模拟器按该输出控制可见帧，保留 GRAM。`0xFFEFDC53` 写 DAC 通道 1（`0x88042`）。Web 画布用 `sqrt(DAC / 0x0BFF)` 近似显示亮度，上限为 1。原始 RGB565 和 PNG 不做调光，熄灭时输出黑帧。快照保留 DAC 值，旧快照没有此字段时沿用全亮显示，开关仍由 GPIO 决定。

调暗对照可在上述用例中保留 ICF 的 `0x3D712 = 1`，其余设置不变。tick 6500 时 DAC 为 `0x0BFF`，tick 12200 时为 `0x017F`，PG7 仍高。此时按 SQL 可恢复最高档。另一次持续空闲时，Dim Timer 首档为 300 个 200 ms 周期，tick 76700 时 PG7 已低，再按 SQL 200 ticks 恢复。未校准实机亮度曲线。

### PTT 与关机的区别（1.27）

使用根目录 `52_eeprom.bin` 启动 6500 ticks 后按住 PTT，`0xFFF0144F` 写 PF5，tick 6524 时 PF5 拉低。期间 PG7 保持高，DAC 为 3071，LCD 仍处于 DISPON 和 SLPOUT 状态。松键后 PF5 恢复高电平。PF5 的实际板级用途待确认，不能用它单独判断面板断电。

使用 `52_JPN_250909.icf` 在 tick 6500 长按 POWER 1500 ticks 后释放，tick 8000 背光仍亮，tick 20000 已进入 WAIT，PG7 拉低且 DAC 为 0。模拟器用 PG7 判断背光，以 WAIT 且背光关闭推断关机。待机超时仅关闭背光。回归用例见 `tests.test_p4_peripherals.EndToEndHardwareDspTests` 的 `test_build_127_ptt_keeps_display_visible` 和 `test_build_127_power_off_and_wake`。
