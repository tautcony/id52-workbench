# 外部外设与板级总线协议取证（Bit-Bang / SPI Flash / 按键 / ADC / 音频）

对象：`build/122`–`build/127` 的 `component1.bin` 与配套 `component3.bin`（256 KiB DSP 镜像）。

## 1. GPIO Bit-Bang 从设备

### 1.1 Sub-CPU 同步串行协议（`emu/subcpu.py`）
- **5 线独立引脚**（`1.22` 与 `1.27` 寄存器与位掩码完全一致）：
  - `CLK`（M→S）：`PORT6.bit4`（`0x0008C026`, `0x10`），空闲高，上升沿锁存 MOSI，RX 时同样由主机驱动 `CLK`；
  - `MOSI`（M→S，兼 RX-ACK）：`PORT6.bit6`（`0x40`），空闲高；
  - `REQ`（M→S）：`PORT6.bit7`（`0x80`），低有效；
  - `ACK`（S→M）：`PORTG.bit1`（`0x0008C050`, `0x02`），低有效；
  - `MISO`（S→M，兼 Slave RX-REQ）：`PORTG.bit6`（`0x40`），空闲高，有待发帧时拉低通知主机。
- **位序与转义**：收发均为 **LSB-first**；载荷中 `0xFB..0xFF` 转义为 `0xFF, (b & 0x0F)`，无校验和。
- **帧格式**：响应帧为 `<0xFC|0xFD>, <offset>, <escaped payload>, 0xFE`，主控 `0xFFE974FA` 拷贝至 `0x4B21A + offset` 并置 `[0x4B29E]=1`。53 字节状态帧含 `302E00`、`010000`、`0x0C 0x00` 频段字、偏移 `48..49` 动态编码器计数值（`DIAL`/`VOL`）与偏移 `50` 按键矩阵列状态。
- **已移除 Hook**：`0xFFE97353`、`0xFFE96F28`，以及 `_apply_encoder` 对 `0x4B21A+48/49`、`0x4BE0C` 的直写。

### 1.2 256 KiB 页交织 I2C EEPROM（`emu/eeprom.py`）
- **GPIO 引脚**（`1.22`/`1.27` 一致）：`PORT1.P15`（`0x20`）为推挽 `SCL`，`PORT1.P14`（`0x10`）为开漏 `SDA`（外部上拉，无 WP 引脚）。
- **256 KiB 高位地址编码（双 128 KiB 芯片按 64 字节页交织）**：
  - 固件地址重排（`1.27` `0xFFF01951` / `1.22` `0xFFF010AE`）：
    `phys = ((addr >> 1) & 0x7FFFFFC0) | (addr & 0x3F) | ((addr << 11) & 0x20000)`
    `ctrl_w = 0xA0 | ((phys >> 15) & 0x06)`（`0xA0`/`0xA2`/`0xA4`/`0xA6`）
  - 从设备逆映射（线性 `52_eeprom.bin` / ICF 偏移）：
    `logical = ((phys & 0x1FFC0) << 1) | (((phys >> 17) & 1) << 6) | (phys & 0x3F)`
- **写回与实机核对**：64 字节页写缓冲仅在 `STOP` 时提交并仅写回修改区间（短文件补 `0xFF`），中止/复位不污染存储；`build/127` 真实执行 `0xFFF01A80` 连续 436 次读出与 `52_JPN_250909.icf` 零字节偏差。
- **已移除 Hook**：`0xFFF01A80`、`0xFFF019ED`。

### 1.3 外部 RTC：Epson RX-8130CE（`emu/rtc.py`）
- **GPIO 引脚**（独立 I2C，`1.22`/`1.27` 一致）：`PORT7.bit0`（`0x01`）为 `SCL`，`PORT6.bit5`（`0x20`）为开漏 `SDA`，7 位地址 `0x32`（`0x64` W / `0x65` R），MSB-first。
- **寄存器与中断**：`0x10..0x16` 为 BCD 时间（`0x13` 为 one-hot 星期掩码，与 `0x4F1DA[6..0]` 反序对应），读起始快照防跨秒撕裂，`STOP` 提交校时；`0x1D` 标志、`0x1C`/`0x1E` 控制 1 Hz 更新中断（`UIE=bit5` 驱动 `ICU.IR[64]`）；`0x20` 用户 RAM、`0x30` 控制；软复位保留时间。
- **已移除 Hook**：`emu/rtc.py` 全部 4 个 Hook（`0xFFF062ED`/`0xFFF06318`/`0xFFF0660A`/`0xFFF06685`）及 `CACHE = 0x4F1DA`。

### 1.4 顺带补齐的 CPU 指令
- `emu/cpu.py` 补齐 `ROTR` / `ROTL #imm, Rd`（`0xFD 0x6C..0x6F`，原生 Bit-Bang 代码 `0xFFF7DD2F` 命中）。
- `emu/timers.py` 保护自由运行 `TPU.TGRA = TCNT + 1` 边界，避免 `0xFFE81E85(1)` 误回绕 65,536 计数。

## 2. SCIFA10 SPI Flash（DSP）、按键/ADC 与纯硬件音频

### 2.1 SCIFA10 外部 SPI NOR Flash 与 DSP 版本（`emu/spiflash.py`）
- `0x000D0040..0x000D0054` 为 **SCIFA10 时钟同步 SPI 模式**（`PORT1.bit6` 为低有效 `CS#`），连接 256 KiB JEDEC SPI NOR Flash（`component3.bin`）。
- 固件 `0xFFE8F565` 依次发送 `0x66`、`0x99`、`0x05`（RDSR）与 `0x03 0x03 0xFF 0xEE` 读取 18 字节，取奇数位 8 字节写入 `0x4BD50` 参与精确 `memcmp`：
  - `122`/`123` → `"3.41-000"`，`125` → `"3.51-000"`，`126`/`127` → `"3.61-000"`（五版 `0x10020` 与 `0x3FFEE` 两处一致）。
- CLI 与 `EmuSession` 已支持 `--dsp <component3.bin>`（未指定时自动探测 `--rom` 同目录 `component3.bin`）。
- **已移除 Hook 与桩**：`0xFFEAD7C2`、`0xFFE8F346` 及 `SystemController` 的 `0x0D0048` 过渡占位。

### 2.2 按键矩阵、侧键与 S12AD0/1（`emu/keypad.py`, `emu/adc.py`）
- **侧键**：`PORT3.PIDR`（`0x8C043`）bit5 = `SQL`/`MONI`、bit1 = `PTT`（低有效）。
- **前面板按键矩阵**：`PORTC.PODR`（`0x8C02C`）16-bit 移位寄存器 + `PORTJ.PODR`（`0x8C032`）bit3 锁存输出行选，列输入经 Sub-CPU 状态帧 `payload[50]`（`0x4B24C`）低有效位回传。
- **ADC**：`S12AD0`（`0x00089000..0x0008907F`）与 `S12AD1`（`0x00089100..0x0008917F`）实现 `ADCSR.ADST` 自动清零与 12-bit 通道读数。

### 2.3 纯硬件蜂鸣器触发（`emu/audio.py`）
- 移除 `TONE_STATE = 0x0004F13C` 固件 RAM 依赖，改为绑定 `DMAC0`（`0x00082000`）与 `DAC`（`0x00088040`/`0x00088044`），按纯硬件条件触发：`CMSTR0.STR1 == 1 && DMRSR0 == 29 && DMAC0.DMCNT.DTE == 1 && DMAC0.DMDAR == 0x00088040 && (DMAC0.DMTMD & 0xC000) == 0x4000`（停止时固件切为 `0x1101` 单次排空模式）。

## 3. Hook 清理状态
原始 20 个外设函数 Hook（含延迟、EEPROM、Sub-CPU、RTC、DSP、SPI、按键扫描与门控状态）已全部移除，详见[原生冷启动与外设接线](hardware-boot.md)。

## 4. 关联单元测试
- `tests/test_p1_peripherals.py`、`tests/test_p2_lcd.py`、`tests/test_p3_bitbang.py`、`tests/test_p4_peripherals.py`、`tests/test_emu_audio.py`、`tests/test_hardware_boot.py`。
