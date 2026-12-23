# ID-50 与 ID-52 板级差异对照、原理图依据与双机实测

**ID-50 的主控直接扫描键盘、读取旋钮并串行驱动 LCD。ID-52 的主控通过并行总线访问 LCD、Flash 和 RAM，通过移位寄存器选键盘行，由 Sub-CPU 采集列、PTT 和旋钮。** 两机都有独立 DSP 和 SPI Flash，不能从是否有并行 Flash 推断是否有 DSP 存储器。

## 两款产品的核心架构差异

| 硬件 | ID-50A/E | ID-52A/E | 模拟器共用范围与机型差异 |
| --- | --- | --- | --- |
| 主 CPU | IC44 R5F564MLDDBG（RX64M） | IC1 R5F571MLDDBG（RX71M） | 共用 RX 执行核心和已建模的片内外设，按板配置外部设备 |
| Sub-CPU | 无 | IC2 STM32L051R8H6 | 仅 ID-52 挂载 `SubCpuDevice` 和副控镜像 |
| 外部并行 Flash | 无 | IC27 IS29GL256，32 MiB | 仅 ID-52 挂载并响应 PG4 换页 |
| 外部 PSRAM | 无 | IC28 IS66WVE1M16EBLL，2 MiB | 仅 ID-52 映射 `0x07000000..0x071FFFFF` |
| LCD | DS1，128 × 104 单色，串行 | 320 × 280 显示区，16 位并行 | 分别使用 `MonoLcdController`、`LcdController`，共用前端帧格式 |
| 面板矩阵 | P50～P53 选行，PD0～PD2 读列 | IC38 选行，IC2 读列 | 共用键名，分别由 `KeypadId50`、`KeypadMatrix` 驱动 |
| POWER / SQL | P31 / P35 | P31 / P35 | 均低有效 |
| 内置 PTT | PB5 | IC2 状态帧 | 分别驱动 GPIO 和 `payload[51].bit0` |
| DIAL / VOL | PB0～PB3 正交输入 | IC2 采集 | 分别产生相位变化和 `payload[48:50]` 计数 |
| TX / BUSY 灯 | P61 / PF5 | IC38 QG / PF5 | 红灯分机型，绿灯共用，见[指示灯](lcd-controller.md#txled-与-bled127已确认) |
| Bluetooth | 无 | IC5 HRM1016 | 仅 ID-52 有此模块，未实现蓝牙协议 |
| DSP | IC18 TMS320C5517 | IC18 TMS320C5517 | 共用 SCI1 和中断，启动、握手及运行帧分机型 |
| DSP SPI Flash | IC20 EN25Q40B | IC20 EN25Q40B | 共用 SCIFA10、P16 和 512 KiB 存储模型，出厂内容分机型 |
| EEPROM | IC31、IC32 GT24C1024 | IC31、IC32 GT24C1024 | 共用 P15/P14 和 256 KiB 交织模型 |
| RTC | IC6 RX8130CE | IC6 RX8130CE | 共用 P70/P65 和时钟模型 |
| 音频 Codec | IC25 TLV320AIC3105 | IC25 TLV320AIC3105 | 共用音频输出，未模拟完整 Codec 和模拟滤波链 |
| GPS | GPS 板 IC2 GSU-141A | GPS 板 IC2 GSU-141A | 共用 SCI2、`GpsSerial`、定位配置和快照 |
| microSD | 4 位 SD 总线 | 4 位 SD 总线 | 共用 SDHI，卡镜像可选 |

板型配置见 [models.py](../../emu/runtime/models.py)，实际挂载见 [machine.py](../../emu/runtime/machine.py)。ID-50 旧快照多出的 2 MiB PSRAM 仅在全零时可丢弃。旧快照若没有 GPS 状态，建议从复位启动，让固件重新发送初始化命令。

## 手册依据与读图方法

下表为从封面起算的 PDF 页码。先看第 8 节框图，再用第 9 节原理图的同名网络追线。位号只在所属板内唯一，以下未注明板名的 IC 均在 LOGIC UNIT。树按主控接口展开，共享总线和跨板信号另列。

| 手册文件 | 框图 8-1～8-2 | MAIN 9-1～9-5 | LOGIC 9-6～9-9 | GPS 9-10 |
| --- | --- | --- | --- | --- |
| `ID-50A_E_serv_2023-08.pdf` | 47–48 | 49–53 | 54–57 | 58 |
| `ID-52A:ID-52E SERVICE MANUAL.pdf` | 42–43 | 44–48 | 49–52 | 53 |

两册的 9-6 画主控和存储器，9-7 画面板与接口，9-8 画音频和控制电路，9-9 画 DSP 与启动 Flash。下列接线依据 A/E 版手册。第 1～3 节另记固件行为与模拟器实现，未标机型的地址和帧字段沿用 ID-52，不能直接套用到 ID-50 J1.05。

### ID-50A/E

```text
LOGIC UNIT · IC44 R5F564MLDDBG
├─ 串行显示 → J10 → DS1 LCD
│  └─ P92/P93/P94/P95/P96 → LCDDT/LCDCS/LCDCK/LCDRS/LCDRES
├─ 前面板 S1～S11 → 主控直接扫描，行 P50～P53，列 PD0～PD2
├─ 侧键 → P31 PWR_SW、P35 SQL、PB5 INTPTT
├─ S12 双编码器 → DIUD1/DICK1（PB0/PB2）、DIUD2/DICK2（PB1/PB3）
├─ ECK/ESIO ↔ IC31、IC32 EEPROM
├─ RTC_SCL/RTC_SDA ↔ IC6 RTC，RTC_IRQ 返回主控
├─ DSP 串行接口 ↔ IC18，另有 IC20 共享 SPI Flash、IC25 音频编解码器
├─ SD、USB、GPS → 见下表
└─ J5 ↔ MAIN UNIT J303
```

9-6、9-7 未画出 ID-52 的并行存储器、面板 Sub-CPU 或蓝牙模块。LCD 和键盘共用部分端口组，但各有独立引脚。按 9-7 的键帽标注，行经 D4～D1 依次接 KS0～KS3。

| 行选 | KR0 / PD0 | KR1 / PD1 | KR2 / PD2 |
| --- | --- | --- | --- |
| KS0 / P50 | S4 MODE | S7 CD | S11 MENU |
| KS1 / P51 | S3 DR | S6 ENT | S10 RX-CS |
| KS2 / P52 | S2 M/CALL | S5 LO | S9 V/MHz |
| KS3 / P53 | S1 QUICK | 空 | S8 MAIN |

### ID-52A/E

```text
LOGIC UNIT · IC1 R5F571MLDDBG
├─ 16 位外部总线 D0～D15，按片选分支
│  ├─ P63 ROM_CS → IC27 IS29GL256，并行 NOR 32 MiB
│  ├─ P61 RAM_CS → IC28 IS66WVE1M16EBLL，PSRAM 2 MiB
│  └─ P62 LCD_CS → 滤波网络 → FD0～FD15 → LCD，另有 LCD_RES
├─ CK/DATA、LIOSTB → IC37/IC38 → KS0～KS3 → S1～S11
├─ 同步串行接口 ↔ IC2 STM32L051R8H6（Sub-CPU）
│  ├─ 矩阵列 SUBTXD、SUBRXD、SUB_YOBI2
│  ├─ S15 INTPTT
│  └─ S12 双编码器 DIUD1/DICK1、DIUD2/DICK2
├─ 直接输入 → P31 PWR_SW、P35 SQL
├─ BTTXD/BTRXD ↔ IC5 HRM1016 蓝牙模块，音频另走 BTAF/BTMIC
├─ ECK/ESIO ↔ IC31、IC32 EEPROM
├─ RTC_SCL/RTC_SDA ↔ IC6 RTC，RTC_IRQ 返回主控
├─ DSP 串行接口 ↔ IC18，另有 IC20 共享 SPI Flash、IC25 音频编解码器
├─ SD、USB、GPS → 见下表
└─ J5 ↔ MAIN UNIT J303
```

IC27 的低 23 根地址线接主控 A1～A23，最高位由 PG4 经 YOBI1 选择。IC28 只接主控 A1～A20。详见[存储映射](storage.md)、[LCD 控制器](lcd-controller.md)和 [Sub-CPU 协议](subcpu.md)。同一按键的去程和回程经过不同器件，诊断时要同时观察行锁存和状态帧。

### 两机共用的接口与跨板路径

| 端点 | 连接及方向 | 图号 |
| --- | --- | --- |
| microSD | 主控 ↔ SD_CLK、SD_CMD、SD_D0～D3，SD_CD 检测插卡 | 9-6、9-7 |
| USB | 插座 D+/D− 经保护、滤波和 IC23 TS3USB30ERSWR 切换，分别追踪主控 D+/D− 与 BER_DATA/BER_CK 分支。VBUS 另作供电检测 | 9-7、9-9 |
| GPS UNIT | LOGIC J8 ↔ GPS J3，G_TXD/G_RXD 接 GPS 板 IC2 GSU-141A 的 UART0，另有 G_RES 和 GPS2 电源 | 9-7、9-10 |
| DSP 与启动存储 | 主控 ↔ IC18 的 DSP_CK、DSP_SI/SO、DSP_STB、DSP_REQ/ACK 与主控访问 IC20 的 ROM_CLK_C、ROM_TX_C、ROM_RX_C、ROM_FCS_C 分开。后者与 DSP 的 SPI 端共用 IC20 | 9-6、9-9 |
| 音频 | 主控用 P80/P82（CODEC_CLK/DATA）配置 IC25。IC25 与 IC18 之间用 SC_CLK、SC_LR、SC_SDI/SDO 传音频，主控与 IC18 另有 DSP_ASDI/ASDO、DSP_AWS | 8-2、9-8、9-9 |

**LOGIC J5 ↔ MAIN J303** 是 50 针板间连接器。两端针脚见 9-6 和 9-5，射频信号走向见 8-1。以下 IC 位号均属 MAIN UNIT。

- **控制**　主控共用 PLLDATA、PLLCK，以 APLLSTB、BPLLSTB 分别选通 A、B 路。另一组 DATA、CK 配合 IOSTB、DASTB 等控制 I/O 扩展与 D/A。AUNLK、BUNLK 返回锁定状态。
- **接收**　天线经切换、滤波、混频进入 A/B 接收链。ARSSI/BRSSI 和 ANOISE/BNOISE 返回逻辑板。ADET/BDET 经逻辑板滤波送音频及音调检测，AAF/BAF 返回主板，经过音频选择和 IC307 功放送扬声器。
- **发射**　逻辑板麦克风通路经编解码和 DSP 处理，MOD_DATA、MOD_CLK、MOD_LRCLK 跨板送调制电路，再经相应频段的驱动、功放、滤波和天线开关输出。
- **电源与检测**　主板含直流输入、充电和稳压电路。PCON1/PCON2 控制供电，BTVIN、BTDETO、TTEMP 等用于监测。RTC_SCL/SDA 也引到主板，不能按只有 RTC 一个端点处理。

## 1. GPIO Bit-Bang 从设备

### 1.1 Sub-CPU 同步串行协议（`emu/hardware/board/subcpu.py`）
- 详细引脚、双向状态机、转义规则与 53 字节状态帧布局见 [Sub-CPU 协处理器与同步串行总线](subcpu.md)。
- **已移除 Hook**：`0xFFE97353`、`0xFFE96F28`，以及 `_apply_encoder` 对 `0x4B21A+48/49`、`0x4BE0C` 的直写。

### 1.2 256 KiB 页交织 I2C EEPROM（`IC31` / `IC32`：`GT24C1024` × 2，`emu/hardware/board/eeprom.py`）
- **芯片与引脚**（`1.22`/`1.27` 一致）：两片 Giantec `GT24C1024`（各 128 KiB，合计 256 KiB，两册 9-6 均画为 `IC31` 的 A1 接高、`IC32` 的 A1 接地，两片 A2 均接地）；`PORT1.P15`（`0x20`）为推挽 `ECK`（`SCL`），`PORT1.P14`（`0x10`）为开漏 `ESIO`（`SDA`，外部上拉）。
- **写保护**：两片 WP（D2）相连。ID-50 图中明确接地，ID-52 图中未见该线的接地符号，不能据此确定实机电平。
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
- `dsp.py` 提供公共基类 `DspDevice`：版本字段解析、SCI1 寄存器与 `RDRF`/`ORER` 中断、以及两机共用的时钟同步物理层——绑定 `SCI1`（`0x0008A020..`）、`PORT2.5`（`CS#`，低有效）、`PORT3.4`（`DSP_REQ`，接收队列非空时拉高）与 `ICU.IR[60]`（`SCI1_RXI`）。复位时队列预置 23 字节启动信息帧（长度 `0x16` + 20 字节版本串 + `0xFF`）并拉高 `PORT3.4`；仅当 `CS#` 拉低且主控写 `TDR` 时按字节同步交换，队列排空后拉低 `PORT3.4`。
- `DspSerial` 用于 ID-52：复用 `DspDevice` 的启动帧同步传输，在运行期处理 DV 状态、呼号和慢速数据。见[音频与 DSP 固件验证](roadmap.md#probe-audio)。
- `DspProtocol` 用于 ID-50：复用同一时钟同步传输层，在启动帧传输完成后将 `PORTJ.5`（DSP 就绪）和 `PORTJ.3`（语音帧发送就绪，`0xFFEB7A54` 轮询）同时拉高，不再由 `tick()` 异步推送 `RDR` 字节。
- ID-50 更新 DAT 只提供 `0x00000..0x2FFFF` 的 DSP 应用镜像；主控还会校验 SPI Flash `0x3FFEE` 的 DSP 引导版本字段 `0.10-000`。`id52 runtime` 创建目录时通过模型声明的 `seed_dsp_flash` 钩子写入该出厂字段；已有目录应重新生成。
- ID-50 运行期帧格式为 `[长度][命令][载荷][0xFF]`，长度包含命令、载荷和结尾 `0xFF`。`CS#` 拉低时主控写入 `TDR` 的字节进入请求解析器，请求/响应长度按 `0xFFEC473E` 的长度表实现：
  - `0x01→0x02`（载荷 2）、`0x03→0x04`（42）、`0x05→0x06`（2）、`0x07→0x08`（7）、`0x14→0x19`（2）、`0x16→0x09`（3）、`0x40→0x41`（6）、`0x52→0x60`（14）、`0x53→0x73`（1）、`0x54→0x75`（42）、`0x70→0x71`（1）。
  - `0x00` 为版本请求，复位时已排队版本应答，不再重复应答；`0x30`/`0x31` 等无主控消费状态位的帧按无应答处理。
  - `0x12` 为 6 字节压缩语音声码器帧（DVSI AMBE-2400，不回复 `0x0C`）：收到首帧时置播报中并主动排队 `0x02` 状态帧（载荷 `00 40`，对应主控 `0x156DD.bit6`）。`emu/hardware/board/ambe.py` 使用PyPI 上的纯 Python 解码器 [`pymbelib`](https://pypi.org/project/pymbelib/)，每帧解码为 160 点 8 kHz PCM 写入 `AudioSink.push_dsp_samples()` 并按每帧 20 ms 累加播报时长。播报到期后 `tick()` 清除播报状态并排队 `0x02`（载荷 `00 00`）拉高 `PORT3.4`，主控观察到 `0 → 1 → 0` 后推进下一词。播报期间收到的 `0x01` 请求回复的 `0x02` 亦保持 `0x40` 状态位。其余响应载荷当前按固定长度零填充。

### 2.3 ID-52 按键矩阵、侧键与 S12AD0/1（`emu/hardware/board/keypad.py`, `emu/hardware/onchip/adc.py`）
- **侧键**（均采用 `TAFG1-12WQR` 开关）：`PORT3.PIDR`（`0x8C043`）bit5 = `S14 [SQL]`（`SQL` / `MONI`）、bit1 = `S13 [PWR]`（`PWR_SW` / `POWER`，低有效）。`S15 [PTT]`（`INTPTT`）经 [Sub-CPU](side-keys.md) `payload[51].bit0` 低有效上报。
- **前面板按键矩阵**（`S1..S11`，`SKRBAAE010` × 11）：`PORTC.PODR`（`0x8C02C`，`CK`/`DATA`）+ `PORTJ.PODR`（`0x8C032` bit3，`LIOSTB`）驱动级联 8-bit 移位寄存器 `IC37` / `IC38`（`SN74HC595BRWN`）输出行选 `KS0..KS3`，列线（`SUBTXD` / `SUBRXD` / `SUB_YOBI2`）经 `IC2`（`STM32L051R8H6`）状态帧 `payload[50]`（`0x4B24C`）低有效位回传。
- **ADC**：`S12AD0`（`0x00089000..0x0008907F`）与 `S12AD1`（`0x00089100..0x0008917F`）实现 `ADCSR.ADST` 触发即清零与 12-bit 通道读数。依维修手册 `IC1`（`R5F571MLDDBG`）原理图，`S12AD0` 仅接出 `P40..P47`（`AN000..AN007`），`S12AD1` 复用引脚（`P9x`/`PDx`/`PEx`）均已分配给外部并行地址/数据总线：
  - `ch0`（`P40`）：`BTDET`（电池包检测。两机 8-2 均标 BATT DET，ID-50 的 9-6 标注装入 2.8 V、取下 0 V）
  - `ch1`（`P41`）：`DCIN`（外部直流电源检测）
  - `ch2` / `ch3`（`P42` / `P43`）：`AWXALT` / `BWXALT`（A/B 频段气象警报音）
  - `ch4` / `ch5`（`P44` / `P45`）：`ACTCIN` / `BCTCIN`（A/B 频段 CTCSS 亚音输入）
  - `ch6` / `ch7`（`P46` / `P47`）：`ARSSI` / `BRSSI`（A/B 频段 S 表；`1.27` 主循环轮询这两路，设为 `0x600` 分别影响上、下频段条形表，不影响电池图标，也不触发 `P-PTT`）
- **可复用探测**：GPIO / Sub-CPU / ADC 端口扫描与主循环 IO 追踪见 `python -m tools.analysis.probe_hw`（[侧键验证](side-keys.md)）。

### 2.4 纯硬件语音与提示音（`IC25`：`TI TLV320AIC3105`，`emu/hardware/board/audio.py`）
- **语音 PCM**：`AudioSink.tick()` 按 8 kHz 从 `SSI` + `DMAC4` 环形缓冲（ID-52）抽取 16-bit 音频帧，并与可选 DSP 语音队列（ID-50 语音播报与 ID-52 DV 经 `Ambe2400Decoder` 解码的 8 kHz 单声道 PCM，单声道混入左右声道）及提示音混音后输出至前端 Web Audio。
- **提示音合成**：绑定 `CMT1`、`DMAC0`（`0x00082000`）与 `DAC`（`0x00088040`/`0x00088044`），当 `CMSTR0.STR1 == 1 && DMRSR0 == 29 && DMAC0.DMCNT.DTE == 1 && DMAC0.DMDAR == 0x00088040 && (DMAC0.DMTMD & 0xC000) == 0x4000` 时按定时器频率合成方波提示音；固件切为单次排空（`0x1101`）后由 CPU ISR 停表。

## 3. 关联测试
- `tests/emu/hardware/board/test_bitbang.py`、`tests/emu/hardware/board/test_peripherals.py`、`tests/emu/hardware/board/test_audio.py`、`tests/emu/hardware/board/test_dsp.py`、`tests/emu/hardware/board/test_ambe.py`。

### ID-50 J1.05 板级回归

运行 `uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.hardware.board.test_board_topology`。固件用例从原厂 `50J105.dat` 创建独立临时设备，默认 EEPROM，未打补丁。无 DAT 时跳过该用例。其余用例使用合成 ROM。

- **GPS**　J8 接 GPS 板 J3，G_TXD/G_RXD 对应 P13/P12。两机挂载 SCI2（`0x8A040`，RXI2/TXI2 为 62/63）。J1.05 单独冷启动至 tick 8500 时记录到 11 条命令，最后为 `@GSP`，累计 21 条 NMEA。通过监控接口设置 31.2°N、121.5°E 后，在主控 RAM 中读到 `3112.0000,N,12130.0000,E`。测试验证启动、数据流、串口接收和快照，不覆盖 GPSC 断电、G_RES 时序和真实卫星定位。
- **时钟**　两机 GPS 都从独立 UTC 基准按模拟 tick 推进。RTC 保存可写的本地时间。旧实现将校时后的 RTC 作为下一帧 UTC，J1.05 每次校时再加 9 小时。回归以 UTC 03:34:50、本地 12:34:50 启动，到 tick 19500 时与 UTC+9 相差不到 3 秒。开启 GPS Time Correct 时，固件仍会按 UTC Offset 校正手动设定的时间。
- **供电**　两机共用 `PowerSupply` 生成外接电压、电池识别和电池电压三个采样值。ID-52 经 Sub-CPU 状态帧偏移 36～41 传递，ID-50 由 ADC1 通道 4、0、5 提供。J1.05 的 `0xFFF4137B` 将低 10 位拆成 7+3 位，默认 12 V 外接、7.4 V 电池时 `0x9A3C..41` 为 `04 78 06 58 06 37`。切换锂电 7.8 V、干电 7.5 V 时 `0xEA24` 分别为 868、835，外接 13.8 V 时 `0xEA26` 为 182。
- **侧键与灯**　PB5 INTPTT 低有效，PB4 MIC_PTT 高有效，PB6/PB7 默认高模拟锁相。ADC1 通道 1、6、7 预置 512，属于模拟值，尚未标定。旧值 0xC00 截为 10 位后为零，通道 7 会触发 Temp Sensor Defective。tick 6500 按住 PTT，6800、8000 观察到 P61 TXLED 亮，松开至 8500 熄灭。`0xE9EC & 3` 为 `1 → 0 → 1`。仅验证固件发射状态，未模拟射频输出。
- **QUICK/SPCH**　与 ID-52（从外部并行 NOR `component4` Bank 2 软件解码 4-bit IMA ADPCM 至 PSRAM，再经 `0x7E000 → DMAC4 → SSI` 播放，详见[双机型语音音频分析](../evidence/speech-audio.md)）不同，ID-50 无并行 NOR，语音词条以 6 字节压缩声码器帧（DVSI AMBE-2400）存放在 RX64M 内部 ROM（词表 `0xFFE35F9C` 等），长按 QUICK 时主控通过 SCI1 `0x01`（`08 01 00 00 C0 06 80 11 FF`）通知 DSP 开启语音模式，检查 `PORTJ.3 == 1` 后连续发送 `0x12` 帧，再等待 DSP 经 `0x02`（`0x156DD.bit6`）回报 `0 → 1 → 0` 完成每个词；全程不启动 SSI TEN / DMAC4，`audio.frames_consumed` 保持零。回归验证冷启动后长按 QUICK 可完整播报多词（默认状态约 8 词 / 212 帧）并干净归零（`0x9A21..0x9A24`/`0x156DD`/`0xD187` 均为 0），且播报中途按 MENU 可立即中止并重绘菜单（不模拟声码器音频解码）。ID-52 的语音回归见 `test_quick_speech_stop_returns_to_ui_polling`。
- **旋钮**　`0xFFF416E6..0xFFF416F6` 轮询 PORTB，`0xFFF417C3..0xFFF417D6` 更新 `0xE9E9`（DIAL）、`0xE9EA`（VOL）。按 `(DICK, DIUD)` 记，正向为 `11 → 01 → 00 → 10 → 11`，反向逆序。固件每半周期计一步。模型每相保持 6 ticks，4 ticks 在连续步进中曾漏计。测试分别注入 ±1、±3、±16，每组推进 220 ticks 后比对两路计数。该时长是模拟器采样条件。

### ID-50 J1.05 按键输入采样

原厂 50J105.dat，独立 runtime 默认 EEPROM，未打补丁。首次创建目录后执行下列探测，每组从 tick 6500 的快照翻转单个引脚，保持 30 ticks，比较起止 RAM。

```sh
uv run --locked id52 runtime 50J105.dat build/probes/50J105/key-study
id50_probe() {
  uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_hw "$1" --runtime-dir build/probes/50J105/key-study "${@:2}"
}
id50_probe trace-io --ticks 300
id50_probe scan-gpio --port 3 --bits 1,5 --all --ram 0x8D2D:1 --ram 0xE9EB:1 --hold-ticks 30
id50_probe scan-gpio --port 13 --bits 0..2 --all --ram 0x8D2D:1 --ram 0xE9EB:1 --hold-ticks 30
```

- 0xFFE7BE5B..0xFFE7BE80 检查 P35 连续两次为低后置 bit0，P31 为低时置 bit3。0x8D2D 初值 08，P31 拉高后为 00，P35 单独拉低后为 09。A/E 手册 9-6 确认 P31 为 POWER、P35 为 SQL。J1.05 冷启动时 P31 的释放时机仍待验证。
- 0xFFF41C82 的采样函数把 PE0、PE1、PD0、PD1、PD2 依次写入 0xE9EB 低五位。300 ticks 内每个读取点命中 94 次。PD0..2 分别拉低使 1F 变成 1B、17、0F。A/E 手册确认 PD0～PD2 为 KR0～KR2，行选和键序见上表。ID-52 的列由 Sub-CPU 采集。
- 上述各组 LCD 均无变化，未测松键或等时空闲。下一步追踪 0xE9EB 的消费者，记录采样前 PORT5.PODR 低四位，按行同步拉低单列，对照空闲、持续拉低及释放后的键码。

### ID-50 J1.05 射频接收与扫频

原厂 50J105.dat，独立运行目录，默认 EEPROM，启动 6500 ticks。首次运行创建目录，后续只读。探针从同一启动快照恢复各组，输出在 `build/probes/50J105/rf/`。

```sh
uv run --locked id52 runtime 50J105.dat build/probes/50J105/rf/device
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_rf 50J105 receive
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_rf 50J105
```

- **PLL 总线**　J1.05 在 `0xFFF43009` 逐字节发送，`0xFFF4307D` 选通并发送三个字节。PORTA.PODR 为 `0x8C02A`，PA1 上升沿采 PA0，最高位先行，PA2/PA3 上升沿分别锁存 A/B。按 [LMX2571 寄存器表](https://www.ti.com/lit/ds/symlink/lmx2571.pdf) 解码 F2 的 R17–R22，写 R0 时更新频率。R0.bit12 为掉电。模型只覆盖实测接收配置。
- **参考与中频**　PC5 上升沿采 PC6，P72 分隔控制字，P74 锁存 24 位扩展输出。127 MHz 扫描时末字节从 29 变为 2A，IC206 参考由 57.6 切到 55.95 MHz，随后切回。固定参考会把 127.000 误算成 132.45724 MHz。B 路使用 PA7 锁存的 8 位字，位 1–2 从 01 切到 10 时改用 55.95 MHz。默认双守候按 MAIN、V_MHZ，再分五次 DIAL +1，每次等待 700 ticks。437 到 438 MHz 时捕获 AC，切换后解得 438.000 MHz，固定参考会误报 452.60228 MHz。实测配置下本振为参考频率乘 4 乘分数分频比再除以通道分频数。A/B 中频分别为 58.05/57.15 MHz，按接收范围选高侧或低侧，400 MHz 实测 A 本振 341.95 MHz。解码结果舍入到 10 Hz。
- **接收对照**　双守候默认 145.000、433.000 MHz，DIAL +1 分别到 145.020、433.020。注入同频强度 100、带宽 4 kHz，主 A、主 B 均观察到对应 S 表点亮和 BUSY 置位。长按 MAIN 切单频，另一颗 PLL 停用。
- **扫频**　MENU、DOWN、RIGHT、ENT 打开 Scope，末键后运行 650 + 2000 ticks。单 A、单 B 借用空闲 PLL，双守候主 A、主 B 和单 A 航空 127.000 自扫。唤醒时可先恢复旧频点，探针从第一个扫描槽开始核对 31 列。FM 步长 20 kHz，航空 25 kHz。信号在中心右两列，五组均读到对应 ADC，LCD 峰位置一致。单频含瀑布图，双守候为压缩频谱。31 列覆盖按多轮计。航空一次在 tick 16831 到 16841 驻留 126.750 MHz，前后 ADC 读取为 16827、16842，本轮漏采。探针以 Unsampled dwells 列出此类窗口，并检查累计采样频点集合。
- **静噪差异**　沿用 ID-52 的 60 ticks 延迟时，AN006/007 虽有非零读数，J1.05 频谱仍为空。ID-50 改为 PC0/1 与 RSSI 同步响应。后台扫频未见 PF5 边沿，主段自扫命中时固件会短暂拉高 PF5。保留真实输出，不屏蔽 LED。信号强度映射暂沿用 ID-52，未做整机标定。未覆盖发射频率合成、广播接收和全部参考切换组合。
