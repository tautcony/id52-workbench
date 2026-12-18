# 外部外设与板级总线协议（Bit-Bang / SPI Flash / 按键 / ADC / 音频）

对象：`emu/hardware/board/subcpu.py`、`emu/hardware/board/eeprom.py`、`emu/hardware/board/rtc.py`、`emu/hardware/board/spiflash.py`、`emu/hardware/board/dsp.py`（公共抽象）、`emu/hardware/board/dsp_id52.py`、`emu/hardware/board/dsp_id50.py`、`emu/hardware/board/keypad.py`、`emu/hardware/onchip/adc.py`、`emu/hardware/board/audio.py`，对应 `build/122`–`build/127` 的外设总线协议与内部模拟逻辑。

## 1. GPIO Bit-Bang 从设备

### 1.1 Sub-CPU 同步串行协议（`emu/hardware/board/subcpu.py`）
- 详细引脚、双向状态机、转义规则与 53 字节状态帧布局见 [Sub-CPU 协处理器与同步串行总线](subcpu.md)。
- **已移除 Hook**：`0xFFE97353`、`0xFFE96F28`，以及 `_apply_encoder` 对 `0x4B21A+48/49`、`0x4BE0C` 的直写。

### 1.2 256 KiB 页交织 I2C EEPROM（`IC31` / `IC32`：`GT24C1024` × 2，`emu/hardware/board/eeprom.py`）
- **芯片与引脚**（`1.22`/`1.27` 一致）：两片 Giantec `GT24C1024`（各 128 KiB，合计 256 KiB，`IC31` `A2=0`、`IC32` `A2=1`）；`PORT1.P15`（`0x20`）为推挽 `ECK`（`SCL`），`PORT1.P14`（`0x10`）为开漏 `ESIO`（`SDA`，外部上拉，无 WP 引脚）。
- **256 KiB 高位地址编码（双 128 KiB 芯片按 64 字节页交织）**：
  - 固件地址重排（`1.27` `0xFFF01951` / `1.22` `0xFFF010AE`）：
    `phys = ((addr >> 1) & 0x7FFFFFC0) | (addr & 0x3F) | ((addr << 11) & 0x20000)`
    `ctrl_w = 0xA0 | ((phys >> 15) & 0x06)`（`0xA0`/`0xA2`/`0xA4`/`0xA6`）
  - 从设备逆映射（线性 `52_eeprom.bin` / ICF 偏移）：
    `logical = ((phys & 0x1FFC0) << 1) | (((phys >> 17) & 1) << 6) | (phys & 0x3F)`
- **写回与实机核对**：64 字节页写缓冲仅在 `STOP` 时提交并仅写回修改区间（短文件补 `0xFF`），中止/复位不污染存储；`build/127` 真实执行 `0xFFF01A80` 连续 436 次读出与 `52_JPN_250909.icf` 零字节偏差。
- **已移除 Hook**：`0xFFF01A80`、`0xFFF019ED`。

### 1.3 外部 RTC：`IC6`（Epson `RX8130CE`，`emu/hardware/board/rtc.py`）
- **GPIO 引脚**（独立 I2C，`1.22`/`1.27` 一致）：`PORT7.bit0`（`0x01`）为 `RTC_SCL`，`PORT6.bit5`（`0x20`）为开漏 `RTC_SDA`，7 位地址 `0x32`（`0x64` W / `0x65` R），MSB-first；中断线 `RTC_IRQ` 接 `ICU.IR[64]`。
- **寄存器与中断**：`0x10..0x16` 为 BCD 时间（`0x13` 为 one-hot 星期掩码，与 `0x4F1DA[6..0]` 反序对应），读起始快照防跨秒撕裂，`STOP` 提交校时；`0x1D` 标志、`0x1C`/`0x1E` 控制 1 Hz 更新中断（`UIE=bit5` 驱动 `ICU.IR[64]`）；`0x20` 用户 RAM、`0x30` 控制；软复位保留时间。
- **已移除 Hook**：`emu/hardware/board/rtc.py` 全部 4 个 Hook（`0xFFF062ED`/`0xFFF06318`/`0xFFF0660A`/`0xFFF06685`）及 `CACHE = 0x4F1DA`。

### 1.4 顺带补齐的 CPU 指令
- `emu/core/cpu.py` 补齐 `ROTR` / `ROTL #imm, Rd`（`0xFD 0x6C..0x6F`，原生 Bit-Bang 代码 `0xFFF7DD2F` 命中）。
- `emu/hardware/onchip/timers.py` 保护自由运行 `TPU.TGRA = TCNT + 1` 边界，避免 `0xFFE81E85(1)` 误回绕 65,536 计数。

## 2. SCIFA10 SPI Flash、DSP 串口、按键、ADC 与音频

### 2.1 SCIFA10 外部 SPI NOR Flash（`IC20`：`Eon EN25Q40B`，`emu/hardware/board/spiflash.py`）
- `0x000D0040..0x000D0054` 为 **SCIFA10 时钟同步 SPI 模式**（`PORT1.bit6` 为低有效 `ROM_FCS_C` / `CS#`），连接外部 SPI NOR Flash（实机 `IC20: EN25Q40B`，4 Mbit / 512 KiB，由主控 `IC1` 与 DSP `IC18` 共享；模拟挂载完整 512 KiB `spi.bin`，更新组件初始化其低 256 KiB）。
- 固件 `0xFFE8F565` 依次发送 `0x66`、`0x99`、`0x05`（RDSR）与 `0x03 0x03 0xFF 0xEE` 读取 18 字节，取奇数位 8 字节写入 `0x4BD50` 参与精确 `memcmp`：
  - `122`/`123` → `"3.41-000"`，`125` → `"3.51-000"`，`126`/`127` → `"3.61-000"`（五版 `0x10020` 与 `0x3FFEE` 两处一致）。
- 模型支持写使能、页编程及 4 KiB / 64 KiB 擦除，提交后写回芯片镜像。旧目录可通过 CLI 的 `--dsp <component3.bin>` 提供初始内容。详见[运行目录与物理存储](storage.md)。

### 2.2 SCI1 DSP 串口（`IC18`：`TI TMS320C5517AZCHA20`，`emu/hardware/board/dsp.py` / `dsp_id52.py` / `dsp_id50.py`）
- `dsp.py` 提供公共抽象 `DspDevice`：版本字段解析、SCI1 寄存器与 `RDRF` 中断处理、`reset()` / `install()` / `tick()` 生命周期；各机型实现只处理自己的协议和引脚行为。
- `DspSerial` 用于 ID-52：绑定 `SCI1`（`0x0008A020..`）、`PORT2.5`（`CS#`）、`PORT3.4`（`REQ`）与 `ICU.IR[60]`（`SCI1_RXI`）。复位时拉高 `PORT3.4` 通知主控读取启动帧；当 `CS#` 为低且固件写入 `TDR` 时，按字节返回 23 字节启动信息帧（长度 `0x16` + 20 字节版本串 + `0xFF`），置位 `SSR.RDRF` 并触发 `ICU.IR[60]`；帧发送完毕后拉低 `PORT3.4`。
- `DspProtocol` 用于 ID-50，绑定同一组 SCI1 寄存器与 `ICU.IR[60]`，并把 `PORTJ.5`（`0x8C052` bit5）作为 DSP 就绪输入驱动，不再由 `ID50_MODEL.gpio_pulls` 强制上拉。复位时队列预置版本帧，主控使能接收并推进 1 ms tick 后按字节经 `RDR` 送出；启动帧送完后同时置 `PORTJ.5=1`、`PORT3.4=0`。
- ID-50 更新 DAT 只提供 0x00000..0x2FFFF 的 DSP 应用镜像；主控还会校验 SPI Flash `0x3FFEE` 的 DSP 引导版本字段 `0.10-000`。`id52 runtime` 创建目录时通过模型声明的 `seed_dsp_flash` 钩子写入该出厂字段；已有目录应重新生成。
- ID-50 运行期帧格式为 `[长度][命令][载荷][0xFF]`，长度包含命令、载荷和结尾 `0xFF`。主控写入 `TDR` 的字节进入请求解析器，已确认的请求/响应帧长度按 `0xFFEC473E` 的长度表实现：
  - `0x01→0x02`（载荷 2）、`0x03→0x04`（42）、`0x05→0x06`（2）、`0x07→0x08`（7）、`0x12→0x0C`（2）、`0x14→0x19`（2）、`0x16→0x09`（3）、`0x40→0x41`（6）、`0x52→0x60`（14）、`0x53→0x73`（1）、`0x54→0x75`（42）、`0x70→0x71`（1）。
  - `0x00` 为版本请求，复位时已排队版本应答，不再重复应答；`0x30`/`0x31` 等无主控消费状态位的帧按无应答处理。当前响应载荷按固定长度零填充，DSP 状态位和各字段的实际语义尚未实现。
  - 主控写 `TDR` 时，若有待送响应字节则经 `RDR` 返回该字节，否则返回空闲 `0xFF` 以保持现有全双工字节交换；`tick()` 在主控未写 `TDR` 时也会继续推进响应队列。

### 2.3 按键矩阵、侧键与 S12AD0/1（`emu/hardware/board/keypad.py`, `emu/hardware/onchip/adc.py`）
- **侧键**（均采用 `TAFG1-12WQR` 开关）：`PORT3.PIDR`（`0x8C043`）bit5 = `S14 [SQL]`（`SQL` / `MONI`）、bit1 = `S13 [PWR]`（`PWR_SW` / `POWER`，低有效）。`S15 [PTT]`（`INTPTT`）经 [Sub-CPU](side-keys.md) `payload[51].bit0` 低有效上报。
- **前面板按键矩阵**（`S1..S11`，`SKRBAAE010` × 11）：`PORTC.PODR`（`0x8C02C`，`CK`/`DATA`）+ `PORTJ.PODR`（`0x8C032` bit3，`LIOSTB`）驱动级联 8-bit 移位寄存器 `IC37` / `IC38`（`SN74HC595BRWN`）输出行选 `KS0..KS3`，列线（`SUBTXD` / `SUBRXD` / `SUB_YOBI2`）经 `IC2`（`STM32L051R8H6`）状态帧 `payload[50]`（`0x4B24C`）低有效位回传。
- **ADC**：`S12AD0`（`0x00089000..0x0008907F`）与 `S12AD1`（`0x00089100..0x0008917F`）实现 `ADCSR.ADST` 触发即清零与 12-bit 通道读数。依维修手册 `IC1`（`R5F571MLDDBG`）原理图，`S12AD0` 仅接出 `P40..P47`（`AN000..AN007`），`S12AD1` 复用引脚（`P9x`/`PDx`/`PEx`）均已分配给外部并行地址/数据总线：
  - `ch0`（`P40`）：`BTDET`（蓝牙设备连接检测：已连接 2.8 V，未连接 0 V）
  - `ch1`（`P41`）：`DCIN`（外部直流电源检测）
  - `ch2` / `ch3`（`P42` / `P43`）：`AWXALT` / `BWXALT`（A/B 频段气象警报音）
  - `ch4` / `ch5`（`P44` / `P45`）：`ACTCIN` / `BCTCIN`（A/B 频段 CTCSS 亚音输入）
  - `ch6` / `ch7`（`P46` / `P47`）：`ARSSI` / `BRSSI`（A/B 频段 S 表；`1.27` 主循环轮询这两路，设为 `0x600` 分别影响上、下频段条形表，不影响电池图标，也不触发 `P-PTT`）
- **可复用探测**：GPIO / Sub-CPU / ADC 端口扫描与主循环 IO 追踪见 `python -m tools.analysis.probe_hw`（[侧键验证](side-keys.md)）。

### 2.4 纯硬件语音与提示音（`IC25`：`TI TLV320AIC3105`，`emu/hardware/board/audio.py`）
- **语音 PCM**：`AudioSink.tick()` 按 8 kHz 从 `SSI` + `DMAC4` 环形缓冲抽取 16-bit 音频帧并输出至前端 Web Audio。
- **提示音合成**：绑定 `CMT1`、`DMAC0`（`0x00082000`）与 `DAC`（`0x00088040`/`0x00088044`），当 `CMSTR0.STR1 == 1 && DMRSR0 == 29 && DMAC0.DMCNT.DTE == 1 && DMAC0.DMDAR == 0x00088040 && (DMAC0.DMTMD & 0xC000) == 0x4000` 时按定时器频率合成方波提示音；固件切为单次排空（`0x1101`）后由 CPU ISR 停表。

## 3. 关联测试
- `tests/test_p3_bitbang.py`、`tests/test_p4_peripherals.py`、`tests/test_emu_audio.py`、`tests/test_dsp.py`。
