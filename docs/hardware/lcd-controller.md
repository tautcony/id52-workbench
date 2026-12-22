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
uv run --locked python -m unittest tests/emu/hardware/board/test_lcd.py -v
```

## 5. 待机背光与供电（1.27）

原厂 ROM、`52_JPN_250909.icf`，启动 6500 ticks。复现用例直接修改设置 RAM，保留固件同步、计时和 GPIO 输出路径，不修改 EEPROM 文件。

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.hardware.board.test_peripherals.EndToEndHardwareDspTests.test_build_127_auto_backlight_timeout_and_wake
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

使用 `52_JPN_250909.icf` 在 tick 6500 长按 POWER 1500 ticks 后释放，tick 8000 背光仍亮，tick 20000 已进入 WAIT，PG7 拉低且 DAC 为 0。模拟器用 PG7 判断背光，以 WAIT 且背光关闭推断关机。待机超时仅关闭背光。回归用例见 `tests.emu.hardware.board.test_peripherals.EndToEndHardwareDspTests` 的 `test_build_127_ptt_keeps_display_visible` 和 `test_build_127_power_off_and_wake`。

### TXLED 与 BLED（1.27，已确认）

板级框图显示 DS7 双色指示灯由 LED SW 驱动，输入为 `TXLED`（红）和 `BLED`（绿）。以下基于原厂 ROM、默认 EEPROM 夹具（`build/tests/fixtures/eeprom.bin`）在启动 6500 ticks 后对照 `ANOISE`/`BNOISE`（`PORTC.0`/`PORTC.1`）、待机与 PTT 确认：

- **`BLED`（绿灯，高电平有效）= `PF5`（`PORTF.PODR` `0x8C02F` bit5）**
  - `0xFFF0155B` 读取 `PORTC.PIDR`（`0x8C04C`）的 `bit0`（`ANOISE`）和 `bit1`（`BNOISE`），`0` 表示无噪声（静噪打开），`1` 表示有噪声（静噪关闭）。
  - `0xFFEB8840` 刷新函数查询两路静噪状态 `0xFFEB5295(0/1)`，任一路打开时调用 `0xFFF01431(1)` 将 `PF5` 置高，两路都关闭（含发射和关机）时调用 `0xFFF01431(0)` 将 `PF5` 拉低；关机路径 `0xFFEB8E15` 也会清零 `PF5`。
  - 模拟器初始化已为 `PORTC` bit0/bit1 设置默认上拉 `1`（待机无信号），此前因无上拉默认呈 `0`（静噪常开）导致开机后 `PF5` 一直保持高电平。
  - `Busy LED` 设置项在 RAM `0x3D67B`（descriptor 位于文件偏移 `0x2E1B8`，英文串 `0xFFE57B47`），运行时结构体副本位于 `0x41F73`（`0x41B18 + 1115`），并在 `0xFFE866AB`（`0x3BBD4 + 6823`）直接读取。
- **`TXLED`（红灯，高电平有效）**
  - ID-52 手册 9-8 将 TXLED 接到 IC38 QG（引脚 6），对应 16 位移位链锁存值 bit6。1.27 在 tick 6500 后空闲、按住 PTT、释放各 300 ticks，锁存值依次为 `0x0281 → 0x52C0 → 0x0281`。
  - `0xFFEFE9CB` 和 `0xFFEFE815` 确实同步置位和清零 PG0，但仅凭时序相关不能把它当成灯的驱动脚。单测独立改变 PG0 和锁存值来区分两者。
  - ID-50 手册 9-6 将 TXLED 直接接到 IC44 P61。两机的 BLED 均接 PF5。
- **模拟器与 UI 映射**
  - `EmuSession.tx_led_on()` 按机型读取 IC38 QG 或 P61、`EmuSession.busy_led_on()` 读取 `PF5`（均在 `panel_powered()` 且非 `deep_standby` 下有效），在 `state_dict()` 中导出 `tx_led_on` 与 `busy_led_on`，Web UI 在同一颗 `TX / BUSY` 双色灯珠上呈现红/绿状态。

### 主→Sub-CPU TX 命令与 STM32 GPIO 附记（1.27 / 3.02-E00）

- 主 CPU → Sub-CPU 的命令帧在 `0xFFE97223..0xFFE97265` 读取影子缓冲 `0x3F808` 打包为 `fc <偏移> <长度> <字节…> fe`（`0x29` 对应 `0x3F831`），其中 `+42.0/+42.1/+43.1` 随 PTT/按键事件置位，属于按键/发射控制命令，不是 LED 驱动。
- Sub-CPU 固件（`build/tests/fixtures/127/component2.bin`，基址 `0x08000000`）中，`0x08003814` 将主 CPU 下发的偏移 `0x23..0x27` 映射到 STM32L051 的 PA/PB 引脚（多为发射时切换的射频通路/PA 控制线）：
  - `0x23` bit0..2 → `PA8 / PA15 / PB9`
  - `0x24` bit0..3 → `PA7 / PB12 / PA6 / PA5`
  - `0x25` bit0..1 → `PB11 / PB10`
  - `0x26` bit0..3 → `PB13 / PB1 / PB0 / pin10`
  - `0x27` bit0..3 → 打包后交由 `0x08003DF8`

## 文字解码与弹窗

汉化构建在 Shift-JIS 外字区分配双字节码，尾字节可能是 ASCII 标点。一次 1.27 全量词表构建中，“级”“请”“钟”分别为 `E3 2B`、`E4 28`、`E4 3D`。直接按 CP932 解码会产生替代字符和多余的 `+`、`(`、`=`。不同构建的码位分配可以变化。

普通构建、App Hub 和原型共用 `tools/_id52/text.py` 的字形注入流程。构建时将本次的 Unicode 映射紧跟最后一个点阵写入 component4，起点按 4 字节对齐。分配器检查全 FF 空间和 Bank 1 边界，`alloc_end` 包含表尾，`bytes_added` 仍只计算字形点阵。`glyphs.json` 的 `unicode_map` 记录偏移、字节数和条目数，供离线回读校验使用。

[映射格式](../../emu/utils/glyph_map.py) 使用大端字节序。16 字节头依次包含 8 字节标识 `ID52UMAP`、u16 格式版本 1、u16 条目数、u32 正文 CRC32。每条记录由 u16 固件字形码和 u32 Unicode 标量组成，按字形码排序。本次 1.27 全量词表构建包含 559 条，映射区间为 `[0xD7A660, 0xD7B38A)`，共 3370 字节。偏移随字形变化，运行时无需固定地址。

文字观察器在当前 NOR 页首次遇到非 ASCII 文字时查找映射，按页缓存。芯片写入后重新读取，恢复快照时清空缓存。先按固件前导字节规则拆分，再查询对应字符。未命中的字符走 CP932。表缺失、重复、截断、版本未知或校验失败时仍可读取普通日文和画面布局。旧汉化镜像的私有码需重新构建并更新资源后才能可靠显示。运行时无需词表、原厂 DAT 或构建目录。

离线复现可运行 `uv run --locked id52 build --out build/probes/127/unicode-map/full --verify` 和 `uv run --locked id52 bundle --with zh_cn --out build/probes/127/unicode-map/ID52-BUN.dat`。模拟更新已装过汉化的设备时，应检查 Bank 1 版本是否与已安装版本相同。同版本会跳过资源写入，可用 `--bank1-version` 指定不同的版本。

320×280 彩屏的升级弹窗左右边缘在 x=10 和 309，示例上下边缘在 y=61 和 217。观察器沿两侧查找连续双线并核对上下边框，只保留页头、页码和框内起笔的文字。不同宽度及样式的遮罩尚未验证。运行 `uv run --locked python -m unittest tests.emu.runtime.test_screen_text` 验证码位交换、日文回退和文件列表遮挡。
