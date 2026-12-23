# ID-52 硬件拓扑与模拟器架构

本文档按**实机物理设备拓扑自顶向下**描述 Icom ID-52 / ID-52E（并标注与 ID-50A/E 的关键共用/差异边界）的系统组成与当前模拟器实现状态。每个子模块统一按三项说明：

- **实机**：芯片型号、接口、地址映射与主要职责
- **当前模拟**：模拟器对应模块与建模方式
- **简化 / 未实现**：与实机的已知差异、省略项或桩行为

各子模块末尾直接附对应的专题文档链接；后续缺口与进度见 [hardware/roadmap.md](hardware/roadmap.md)。

## 1. 系统拓扑总览与固件基线

```text
IC1  R5F571MLDDBG (RX71M, 240 MHz / PCLKB 60 MHz, Big-Endian)
├── 片内存储与模数转换
│   ├── Code Flash 4 MiB   (0xFFC00000..0xFFFFFFFF)  ← component1.bin + Bootloader
│   ├── Data Flash 64 KiB  (0x00100000..0x0010FFFF)
│   ├── Main SRAM 512 KiB  (0x00000000..0x0007FFFF)
│   ├── ECCRAM 32 KiB      (0x00FF8000..0x00FFFFFF)
│   └── S12AD0 (P40..P47: 电池/DCIN/WX/CTCSS/ARSSI/BRSSI)
├── 直连外部存储、显示与高速接口
│   ├── IC27  IS29GL256    32 MiB Parallel NOR  (0x05000000..0x05FFFFFF, PG4 翻页)  ← component4.bin
│   ├── IC28  IS66WVE1M16EBLL  2 MiB ExSRAM     (0x07000000..0x071FFFFF, 16-bit)
│   ├── DS12  ST7796S      320×280 RGB565 LCD   (0x06000000..0x0601FFFF, A16 cmd/data)
│   ├── SDHI  microSD 卡槽 (DMAC2, FAT16/FAT32) ← sd.img
│   └── USBa  (0x000D0400) + IC23 TS3USB30ERSWR（部分实现）
├── 板级总线从设备与协处理器（LOGIC UNIT）
│   ├── IC20  EN25Q40B     512 KiB SPI NOR      (SCIFA10 + P1.6 CS#)  ← component3.bin
│   ├── IC31/IC32  GT24C1024 × 2  256 KiB EEPROM (P1.14/15 I²C, 0xA0/A2/A4/A6)
│   ├── IC6   RX8130CE     RTC                  (P7.0/P6.5 I²C, 7-bit 0x32, IR[64])
│   ├── IC2   STM32L051R8H6  Sub-CPU            (PORT6/PORTG 5 线同步串口)
│   ├── IC18  TMS320C5517  DSP                  (SCI1 + P2.5/P3.4/PJ.5 + IR[60])
│   ├── IC5   HRM1016      Bluetooth 模块       (SCI6, BTTXD/BTRXD, BTAF/BTMIC，部分实现)
│   ├── IC25  TLV320AIC3105 音频 Codec          (P80/P82 I²C, SSI/DMAC4/DMAC5 + SpMicJack)
│   ├── GPS 板 IC2 GSU-141A                     (J8↔J3, SCI2 / UART0)
│   └── 按键与旋钮  IC37/IC38 SN74HC595 + S13/S14/S15(PTT)
└── 板间连接器  LOGIC J5 ↔ MAIN J303（50 针）
    ├── PLL 控制  PLLDATA/PLLCK/APLLSTB/BPLLSTB（经 IC2 控制 LMX2571）
    ├── 模拟/控制  DATA/CK/IOSTB/DASTB、AUNLK/BUNLK、PCON1/PCON2、BTVIN/BTDETO/TTEMP
    └── 射频音频  ARSSI/BRSSI、ANOISE/BNOISE、ADET/BDET、AAF/BAF、MOD_DATA/CLK/LRCLK
```

### 设备连接与模拟覆盖图

**实线**表示模拟器已接入的访问或信号路径，**虚线**表示待验证的功能关联。橙色节点只覆盖部分行为，灰色节点尚缺完整模型。图中省略部分控制线和中断回路。

### 主控、存储与音频

从 RX 主控沿总线查找设备。片内代码 Flash 和 IC27 并行 NOR 走存储器映射，IC20 经 SCIFA10 读取，TF 卡经片内 SD 主机控制器（`0x0008AC00`）与 DMAC2（`0x00082080`）接入。

```mermaid
flowchart LR
    CPU["IC1 · R5F571MLDDBG (RX71M)"] --- BUS["MemoryBus"]
    BUS --- MEM["片内 Flash / RAM<br/>IC27 IS29GL256 · IC28 IS66WVE1M16EBLL"]
    BUS --- SYS["SYSTEM / ICU / 定时器"]
    BUS --- ADC["S12AD0 / 1"]
    BUS --- LCD["DS12 并行 LCD · ST7796S"]
    BUS --- GPIO["GPIO · 见下图"]
    BUS --- SPI["SCIFA10"] --- NOR["IC20 EN25Q40B · component3"]
    BUS --- SCI["SCI1"] --- DSP["IC18 TMS320C5517 DSP"]
    DSP -.-> RF["射频收发 / 数字语音"]
    BUS --- AUDIO["音频寄存器 (IC25 TLV320AIC3105)"]
    AUDIO --- TX["DMAC4 → SSI"] --> OUT["AudioSink → Web Audio"]
    AUDIO --- BEEP["CMT1 → DMAC0 → DAC"] --> OUT
    AUDIO --- RXDMA["SSI / DMAC5 接收寄存器"]
    MIC["麦克风 / 外接耳麦 (SpMicJack)"] --- RXDMA
    BUS --- SD["SD 主机 · 0x8AC00 / DMAC2"] --- CARD["J3 microSD"]
    BUS --- SCI2["SCI2"] --- GPS["J8 GPS UNIT · Sony GNSS"]
    CPU --- USB["J7 USB · USBa"]
    CPU --- BT["IC5 蓝牙 · HRM1016 (SCI6)"]
    USB -.-> CIV["CI-V 控制协议"]
    BT -.-> CIV

    classDef partial fill:#fff2d6,stroke:#b26700,color:#522e00
    classDef missing fill:#eef0f3,stroke:#687384,color:#263341
    class MEM,SYS,ADC,GPIO,SPI,SCI,SCI2,DSP,AUDIO,RXDMA,MIC,SD,CARD,GPS,USB,BT partial
    class RF,CIV missing
```

### GPIO、面板与 Sub-CPU

按键矩阵的行选和列值走两条路径。主控用 GPIO 选行，Sub-CPU 把列值装入状态帧回传。PTT 与旋钮也经状态帧上报，POWER 和 SQL 则直接改变 PORT3 输入。

```mermaid
flowchart LR
    GPIO["主控 GPIO"] ---|P14 / P15 · I²C| EEPROM["IC31/32 · GT24C1024"]
    GPIO ---|P65 / P70 · I²C| RTC["IC6 · RX8130CE"]
    GPIO -->|PORTG| LIGHT["DS12 LCD 背光"]
    GPIO -->|P16 · 片选| NOR["IC20 EN25Q40B 片选"]
    GPIO ---|P25 片选 / P34 请求| DSP["IC18 DSP 端点"]
    SIDE["S13 [PWR] / S14 [SQL]"] -->|PORT3 bit1 / bit5| GPIO
    GPIO -->|PORTC/J → IC37/38 SN74HC595| MATRIX["S1..S11 面板按键矩阵"]
    MATRIX -->|列值 · 字节 50| SUB["IC2 · STM32L051R8H6"]
    PTT["S15 [PTT]"] -->|字节 51 bit0| SUB
    KNOB["S12 [DIAL]/[VOL]"] -->|字节 48–49| SUB
    POWER["电池 / 外部电源"] -->|电压与供电状态| SUB
    SUB -->|五线同步接口 · 状态帧| GPIO

    classDef partial fill:#fff2d6,stroke:#b26700,color:#522e00
    class GPIO,SUB,DSP,NOR partial
```

图中两处 SPI NOR 和 DSP 分别指同一设备的数据接口与 GPIO 控制线。审计看到 GPIO 访问时，可结合 [id50-id52-boards.md](hardware/id50-id52-boards.md) 和 [subcpu.md](hardware/subcpu.md) 继续定位。

### 外设模拟覆盖清单

| 功能 | 当前覆盖 | 缺口或验证边界 |
| --- | --- | --- |
| LCD、背光（DS12） | [lcd-controller.md](hardware/lcd-controller.md) 命令、像素、显示开关与 `DAC1` 亮度模型 | 实机全部命令与时序未验证 |
| 键盘、侧键、旋钮 | [id50-id52-boards.md](hardware/id50-id52-boards.md)、[side-keys.md](hardware/side-keys.md) 可触发固件状态变化 | PTT 输入成功不代表真实射频发射 |
| EEPROM、RTC | GPIO 串行协议、配置持久化与时间推进 | 未逐项核实全部硬件模式 |
| Sub-CPU、电源、ADC | [subcpu.md](hardware/subcpu.md) 53 B 状态帧、电压采样与部分模拟量注入 | 其余字段与温度/电流采样来源待确认 |
| SCI1 DSP、SCIFA10 Flash | [boot.md](hardware/boot.md) 启动握手、版本读取、Flash 部分命令、ID-52 运行期 DV/AMBE 与 `REC Level` | 语音编码、GPS-A、数字静噪与真实擦写时序待补 |
| SSI、DAC、DMAC、Codec | `codec.py` 双页 I²C、`DMAC0/4/5` 提示音/PCM/录音、`SpMicJack` 与 Voice Recorder/TX | 尚缺通用 DMAC 引擎、QSO 录音与独立音频设备 |
| SYSTEM、GPIO、ICU、定时器 | [onchip-peripherals.md](hardware/onchip-peripherals.md) 启动、调度与中断仲裁 | 引脚复用、时钟门控与部分中断源待补 |
| 片内 Code/Data Flash | [rx-cpu.md](hardware/rx-cpu.md) 与 FACI 同步擦写子集，低半区初始为 `0xFF` | FCU 装载、忙时序、锁定位及断电恢复未完整模拟 |
| microSD（SDHI + DMAC2） | [sd-card.md](hardware/sd-card.md) 插卡检测、SDHC 初始化、块读写、机内 `Format` 与落盘 | 热插拔、真实总线超时及写保护切换未模拟 |
| GPS（SCI2 + GSU-141A） | `gps.py` 响应 `@GSTP`/`@GVI`/`@GSOP`/`@BSSL`/`@GNS`/`@GSP`/`@GCD`/`@BUP` 并 1 Hz 发 NMEA | 外接 GPS、热启动星历与完整 AGPS 未模拟 |
| USB（USBa + IC23） | `usb.py` 寄存器、FIFO、VBUS、控制与批量传输桥接 | 外部 VBUS 触发与固件菜单端到端联调待补 |
| 蓝牙（IC5 HRM1016） | `SCI6` 基础命令、电源/复位联动与 `PROTO_CIV` | 扫描/配对/连接、HFP/HSP、SPP/BLE 与 VS-3 待补 |
| RF 基带解调与亚音 | RSSI/静噪联动与 DV 接收解码 | 解调音频、WFM、CTCSS/DTCS 与发射调制待补 |

如需现场统计某窗口的未处理 MMIO 地址，可运行临时审计命令（详见 `tools/analysis/probe_hw.py`）：

```sh
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_hw peripheral-audit \
  --fw 127 --eeprom build/tests/fixtures/eeprom.bin --boot-ticks 6500 --include-boot --ticks 300 --key PTT --key SQL
```

### 已验证固件版本基线

| 升级包版本 | `component1.bin` (主 CPU) | `component3.bin` (DSP) | `component4.bin` (NOR Page 0) | Sub-CPU (`IC2`) |
|---|---|---|---|---|
| ID-52E 1.22 | `3.55` | `3.41-000` | `ab2e0c1535` | `3.02-E00` |
| ID-52E 1.23 | `3.61` | `3.41-000` | `ab2e0c1535` | `3.02-E00` |
| ID-52E 1.25 | `3.81` | `3.51-000` | `ab2e0c1535` | `3.02-E00` |
| ID-52E 1.26 | `3.91` | `3.61-000` | `ab2e0c1535` | `3.02-E00` |
| ID-52E 1.27 | `4.01` | `3.61-000` | `ab2e0c1535` | `3.02-E00` |

## 2. 第一层：主控 SoC（IC1 — Renesas RX71M）

### 2.1 CPU 核心与冷启动流程

- **实机**：`R5F571MLDDBG`，RXv2 核心，主频 240 MHz（`PCLKB = 60 MHz`），大端模式（`MDE = 0`），复位入口 `0xFFFFE281`，`INTB = 0xFFE00030`。复位后先执行代码 Flash 低半区末尾空白检查，再完成时钟与外设初始化。
- **当前模拟**：按指令集解释执行 RXv1/RXv2/RXv3 指令与中断/异常派发（含 `ROTR`/`ROTL`），支持运行目录或组件镜像直接加载冷启动（不注册固件函数 Hook）。
- **简化 / 未实现**：未做流水线、指令缓存、总线等待周期及逐周期时钟精度建模；时钟推进以 tick 抽象；`DIVU` 除零统一清零目的寄存器。
- 详情：[hardware/rx-cpu.md](hardware/rx-cpu.md) · [hardware/boot.md](hardware/boot.md)

### 2.2 片内存储与升级保护（Code Flash / Data Flash / Main SRAM / ECCRAM）

- **实机**：
  - Code Flash 4 MiB（`0xFFC00000..0xFFFFFFFF`），含主程序、资源表与 16 KiB Bootloader（`0x1FC000..0x1FFFFF` 文件偏移）。
  - Data Flash 64 KiB（`0x00100000..0x0010FFFF`）。
  - Main SRAM 512 KiB（`0x00000000..0x0007FFFF`），末端 `0x7D300..0x7FFFF` 用于 BL/FACI 与 `DMAC1`。
  - ECCRAM 32 KiB（`0x00FF8000..0x00FFFFFF`）。
- **当前模拟**：统一按字节镜像映射，并在运行目录模式下以固定芯片文件持久化；未覆盖区域初始填充 `0xFF`。代码与打包器已统一采用对齐后的 ROM/RAM 布局：
  - **Code Flash 扩展区**：原厂缓冲 `0x18FE00..0x19FFFF` → App 表 `0x1A0000`（4 KiB）→ Hub Data/Code `0x1A1000..0x1A1FFF` → 固定功能区 `0x1A2000..0x1AFFFF`（`screensaver` `0x1A2000..0x1A9FFF`、`mem_scope` `0x1AA000..0x1AAFFF`）→ 动态 Data 池 `0x1B0000..0x1BFFFF`（64 KiB）→ 动态 Code 池 `0x1C0000..0x1FBFFF`（240 KiB）→ Bootloader `0x1FC000..0x1FFFFF`。
  - **Main SRAM 扩展区**：原厂静态区 `0x00000..0x5F2FF` → 缓冲 `0x5F300..0x63FFF` → 共享工作区 `0x64000`（32 KiB）→ SD App Arena `0x6C000`（32 KiB）→ Hub 控制块 `0x74000`（256 B）→ 统一状态池 `0x74100..0x75FFF`（7.75 KiB）→ 原厂弹性堆 `0x76000..0x7D2FF` → BL/FACI + `DMAC1` `0x7D300..0x7FFFF`。
- **简化 / 未实现**：未模拟 Flash 擦写延时、位翻转与 ECC 校验/纠错中断；`0xFF` 填充仅为模拟初值，不能据此推断实机未编程区域内容。
- 详情：[hardware/storage.md](hardware/storage.md) · [hardware/anti-brick.md](hardware/anti-brick.md)

### 2.3 片内基础外设（SYSTEM / ICU / 定时器 / GPIO / DMAC / S12AD）

- **实机**：包含 `SYSTEM` 时钟与复位控制、`ICU` 中断控制器、`CMT`/`TPU`/`CMTW`/`TMR` 定时器、`GPIO` 端口、`DMAC0..DMAC5` 及 `S12AD0`（`0x00089000`，仅接出 `P40..P47`：`ch0=BTDET`、`ch1=DCIN`、`ch2/3=AWXALT/BWXALT`、`ch4/5=ACTCIN/BCTCIN`、`ch6/7=ARSSI/BRSSI`）。`S12AD1`（`0x00089100`）复用脚已分配给外部并行总线。
- **当前模拟**：建模 `ICU` 中断挂起与 DMA 优先仲裁（`IR[60]` DSP、`IR[64]` RTC、`IR[138/139]` `TPU2`、`IR[144]` `TPU1`、`IR[146]` `TMR0/1`、`IR[164]` `TPU5`）、主要 `DMAC` 通道（`DMAC0` 提示音、`DMAC1` 内存/BL、`DMAC2` SDHI、`DMAC4` 语音、`DMAC5` 麦克风）、`GPIO` 边沿回调与 `S12AD0/1` 的 `ADCSR.ADST` 触发读数。
- **简化 / 未实现**：仅覆盖固件实际用到的通道与寄存器位，未实现完整 DMAC 优先级仲裁、总线抢占、时钟起振时延与低功耗睡眠唤醒时序。
- 详情：[hardware/onchip-peripherals.md](hardware/onchip-peripherals.md)

## 3. 第二层：直连外部存储、显示与高速接口

### 3.1 IC27 — 并行 NOR Flash（IS29GL256）

- **实机**：32 MiB 并行 NOR（`P63 ROM_CS`），地址线 A0–A22 接主控 A1–A23，最高位由 `PG4`（F13）通过 `YOBI1` 翻页；CPU 窗口 `0x05000000..0x05FFFFFF`。Page 0 对应 `component4.bin`，并在 `0xEFFFF0` 处存有 Bank 1 校验标记。
- **当前模拟**：完整映射 32 MiB 镜像与 `PG4` 翻页逻辑。扩展资源统一从 `NOR_POOL_START = 0xD40000..0xEFFFF0`（1.75 MiB，含 `zh_cn` 中文字库 `GLYPH_ALLOC = 0xD40000`）按 `0x1000` 对齐分配，原厂缓冲保留 `0xD3808C..0xD3FFFF`。
- **简化 / 未实现**：未模拟并行 NOR 的完整 CFI 命令状态机、扇区擦除延时及掉电中断恢复；第 1 页实机内容未确认。
- 详情：[hardware/storage.md](hardware/storage.md)

### 3.2 IC28 — 外部 SRAM（IS66WVE1M16EBLL）

- **实机**：2 MiB（`P61 RAM_CS`），16 位外部总线，地址线 A0–A19 接主控 A1–A20，映射到 `0x07000000..0x071FFFFF`。
- **当前模拟**：作为线性可读写的 2 MiB 内存区域映射。
- **简化 / 未实现**：不模拟 16 位总线拆分访问时序与等待周期。
- 详情：[hardware/storage.md](hardware/storage.md)

### 3.3 DS12 — 主显示屏（ST7796S）

- **实机**：320×280 像素 RGB565（帧缓冲 179,200 B），8080 并行写接口（`P62 LCD_CS`），`DISPLAY_IO` 地址 `0x06000000..0x0601FFFF`，由 `A16` 区分命令与数据；背光由 `PG7` + `DAC1`（`0x88042`）控制。
- **当前模拟**：解析 ST7796S 初始化/窗口/像素写入命令，维护 RGB565 帧缓冲并输出至前端或无头探针截图；结合 `ID52UMAP` 映射表解码汉化外字。
- **简化 / 未实现**：仅支持 8080 写，未建模 LCD 扫描刷新率、撕裂效应（TE）与真实背光亮度曲线。
- 详情：[hardware/lcd-controller.md](hardware/lcd-controller.md)

### 3.4 SDHI — microSD 卡槽

- **实机**：通过 RX71M `SDHI`（`0x0008AC00..0x0008ADFF`、`SD_CLK`/`CMD`/`D0..D3`/`CD`）+ `DMAC2`（`0x00082080`）访问 microSD 卡（FAT16/FAT32）。
- **当前模拟**：按 `sd.img` 整卡镜像模拟 SD 2.0 SDHC 块读写与卡在位状态；运行目录模式下优先使用显式 `--sd`，否则读写目录内 `sd.img`，并支持网页端文件浏览与增删改。
- **简化 / 未实现**：忽略真实 SD 卡命令应答延迟、电压切换、热插拔瞬态与坏块磨损均衡。
- 详情：[hardware/sd-card.md](hardware/sd-card.md)

### 3.5 USB 控制器与切换开关（USBa + IC23 — 部分实现）

- **实机**：片上 `USBa`（`0x000D0400`，ICU 向量 `94`）+ `IC23`（`TS3USB30ERSWR`，`PORT7.1` 切换）+ `VBUS` 检测。承担 CI-V 联机控制、CS-52 写频、SD 读卡器模式及终端/接入点模式。
- **当前模拟**：`emu/hardware/onchip/usb.py`（`UsbController`）已实现寄存器、大端 FIFO（`CFIFO+3` 等）、VBUS 插拔、总线复位、控制传输与批量 IN/OUT 桥接，并接入运行时监控与快照。
- **简化 / 未实现**：外部 VBUS 检测触发器与固件内 USB 菜单（CI-V / 大容量存储）的端到端联动尚待完成。
- 详情：[hardware/roadmap.md](hardware/roadmap.md)

## 4. 第三层：板级总线从设备、协处理器与未实现模块

### 4.1 IC20 — SPI NOR Flash（EN25Q40B）

- **实机**：512 KiB（4 Mbit），挂载在 `SCIFA10`（`0x000D0040..54`）+ `PORT1.6`（`ROM_FCS_C` / `CS#`），由主控与 DSP 共享。低 256 KiB 存放 DSP 启动镜像（`component3.bin`）；`0x10020` 与 `0x3FFEE` 两处存有 DSP 版本串（1.22/1.23 `3.41-000`、1.25 `3.51-000`、1.26/1.27 `3.61-000`）。
- **当前模拟**：支持 `0x66`/`0x99`/`0x05`/`0x03`、写使能、页编程及 4 KiB/64 KiB 擦除，提交后写回 `spi.bin`。
- **简化 / 未实现**：未模拟编程/擦除耗时及写保护引脚物理行为。
- 详情：[hardware/storage.md](hardware/storage.md) · [hardware/id50-id52-boards.md](hardware/id50-id52-boards.md)

### 4.2 IC31 / IC32 — 双片交错 EEPROM（GT24C1024 × 2）

- **实机**：各 128 KiB（合计 256 KiB），64 B 页交错组织；`PORT1.15`（`ECK`/`SCL`）与 `PORT1.14`（开漏 `ESIO`/`SDA`）I²C 访问，控制字节 `0xA0/0xA2/0xA4/0xA6`。地址映射：`logical = ((phys & 0x1FFC0) << 1) | (((phys >> 17) & 1) << 6) | (phys & 0x3F)`。
- **当前模拟**：64 B 页写缓冲仅在 `STOP` 提交并写回修改区间；支持 `--icf` 导入、`--eeprom` 直写或空白 `0xFF` 初始化。
- **简化 / 未实现**：无 EEPROM 写周期等待（tWR）与写入寿命限制；ID-52 原理图中两片 `WP` 脚未标注接地符号，实机写保护电平待确认。
- 详情：[hardware/id50-id52-boards.md](hardware/id50-id52-boards.md) · [hardware/storage.md](hardware/storage.md)

### 4.3 IC6 — RTC 实时时钟（Epson RX8130CE）

- **实机**：`PORT7.0`（`RTC_SCL`）/ `PORT6.5`（开漏 `RTC_SDA`）I²C（7 位地址 `0x32`），`RTC_IRQ` 接 `ICU.IR[64]`。`0x10..0x16` 为 BCD 时间（`0x13` 为 one-hot 星期），`0x1C`/`0x1E` 控制 1 Hz 更新中断，`0x20` 为用户 RAM，`0x30` 为控制寄存器。
- **当前模拟**：读起始快照防跨秒撕裂，`STOP` 提交校时，软复位保留时间，支持 1 Hz 更新中断。
- **简化 / 未实现**：无独立晶振温漂、备用电池掉电维持与毫秒级闹钟电气脉冲。
- 详情：[hardware/id50-id52-boards.md](hardware/id50-id52-boards.md)

### 4.4 IC2 — Sub-CPU（STM32L051R8H6）

- **实机**：固件 `3.02-E00`（64 KiB Flash / 2 KiB EEPROM / 8 KiB SRAM），通过 `PORT6 / PORTG` 5 线同步串口与主 CPU 通信，上报 53 B 状态帧（电源采样、按键列值、偏移 48/49 旋钮、偏移 51 `PTT`、偏移 52 `PLL` 锁定标志），并经 `PLLCK`/`PLLDATA`/`STB` 控制 A/B 路 `LMX2571` PLL。
- **当前模拟**：协议级状态机模拟 5 线同步串口交互，支持动态调整电池/外接电源电压及 A/B 路扫频 RSSI/静噪联动。
- **简化 / 未实现**：不执行 STM32L051 原厂二进制固件；温度/电流采样固定为稳态默认值，5 ticks 静噪响应与 60 ticks 面板状态判定为模拟参数。
- 详情：[hardware/subcpu.md](hardware/subcpu.md)

### 4.5 IC18 — 基带/声码 DSP（TMS320C5517AZCHA20）

- **实机**：128 KiB ROM / 320 KiB RAM，通过 `SCI1`（`0x0008A020`）+ `PORT2.5`（`CS#`）/ `PORT3.4`（`DSP_REQ`）/ `PORTJ.5` 与 `ICU.IR[60]` 与主 CPU 通信。复位回报 23 B 启动信息帧（`16 00 [20 B 版本] FF`），负责 AMBE 语音编解码、数字调制解调及频谱采样。
- **当前模拟**：公共基类 `DspDevice` 模拟 `SCI1` 时钟同步传输；ID-52 由 `DspSerial` 实现运行期协议（`0x02` 状态、`0x04` 42 B DV 接收头 + CRC-16、`0x08` 慢速数据、`0x03`/`0x07` 发射捕获、`0x19` 录音电平 `REC Level`）并接入 `pymbelib` 软解 9 B D-STAR AMBE-2400 PCM 混音。
- **简化 / 未实现**：未逐指令模拟 C55x DSP 核；尚缺语音编码、GPS-A 帧交互与数字静噪，射频中频采样与空口信道衰落由合成数据或直通路径代替。
- 详情：[hardware/boot.md](hardware/boot.md) · [hardware/id50-id52-boards.md](hardware/id50-id52-boards.md)

### 4.6 GPS 板 IC2 — 卫星定位接收机（GSU-141A）

- **实机**：位于独立 GPS 板（LOGIC `J8` ↔ GPS `J3`），经 `SCI2`（`0x0008A040`，向量 `62`/`63`）`G_TXD/G_RXD` 通信，另有 `G_RES` 与 `GPS2` 电源控制，输出 NMEA 定位与授时语句。
- **当前模拟**：`GpsSerial` 响应串口接收，按模拟 tick 从独立 UTC 基准推进并输出 NMEA 语句，支持自定义经纬度注入与快照保存。
- **简化 / 未实现**：未建模卫星星历、`GPSC` 断电、`G_RES` 时序、冷/热启动捕获时间及多径信号质量。
- 详情：[hardware/id50-id52-boards.md](hardware/id50-id52-boards.md)

### 4.7 IC5 — 蓝牙模块（HRM1016 — 部分实现）

- **实机**：仅 ID-52 配备，经 `SCI6`（`BTTXD/BTRXD`）串口控制，音频另走 `BTAF/BTMIC`。
- **当前模拟**：已实现 `SCI6` 通信、电源/复位联动、基础信息/改名/波特率及 `PROTO_CIV` 接口；`0x0E` 当前固定返回无连接状态。
- **简化 / 未实现**：尚缺扫描发现、配对/连接状态机、HFP/HSP 音频（`BTAF/BTMIC`）、SPP/BLE 数据透传与 VS-3 按键。
- 详情：[hardware/id50-id52-boards.md](hardware/id50-id52-boards.md)

### 4.8 按键与旋转编码器

- **实机**：`S1..S11` 经 `IC37/IC38`（`SN74HC595` 移位/锁存器，`PORTC / PORTJ.3`）选行、Sub-CPU 偏移 50 回传列电平；`S13 [PWR]`、`S14 [SQL]` 直连 `PORT3.1/5`；`S15 [PTT]` 经 Sub-CPU 偏移 51 `bit0` 上报；`DIAL`/`VOL` 编码器经 Sub-CPU 偏移 48/49 上报。
- **当前模拟**：按对应移位寄存器、GPIO 位与 Sub-CPU 状态位注入按键与编码器步进事件。
- **简化 / 未实现**：未模拟机械触点抖动（debounce）。
- 详情：[hardware/side-keys.md](hardware/side-keys.md) · [hardware/subcpu.md](hardware/subcpu.md)

### 4.9 音频链路与外接附件（IC25 — TLV320AIC3105 + SpMicJack）

- **实机**：主控用 `P80/P82`（`CODEC_CLK/DATA`）配置 `IC25`；`IC25` 与 `IC18` 间用 `SC_CLK/LR/SDI/SDO` 传音频，主控与 `IC18` 间另走 `DSP_ASDI/ASDO/AWS`。输出经 `SSI` + `DMAC4`（8 kHz 16-bit PCM 语音）与 `CMT1` + `DMAC0` + `DAC`（提示音）；输入经 `IC25` + `DMAC5`（麦克风 `0x0007F000` 4 KiB 环缓冲）；外接耳麦/手咪经 `J301/J302` 插孔与 `MIC_PTT` 接入。
- **当前模拟**：`emu/hardware/board/codec.py` 实现 `TLV320AIC3105` 双页 I²C 控制寄存器与 DAC/ADC 增益静音联动；`AudioSink` 按 8 kHz 混音 `SSI`/`DMAC4` PCM、DSP AMBE 解码语音与方波提示音；`DMAC5`/`SSI RX` 已支持麦克风注入并跑通 Voice Recorder 与 Voice TX 录制/回放；`emu/hardware/board/accessory.py`（`SpMicJack`）模拟插拔检测、外接 `MIC_PTT` 与路由遥测。
- **简化 / 未实现**：尚缺 Voice TX 与 QSO 录音全流程回放验证、独立宿主机内外音频设备、功放频响、AGC 及声学回声。
- 详情：[hardware/boot.md](hardware/boot.md) · [hardware/roadmap.md](hardware/roadmap.md)

### 4.10 主板射频与板间信号（LOGIC J5 ↔ MAIN J303 — 部分抽象）

- **实机**：50 针板间连接器传输三类信号：
  - **控制**：`PLLDATA/PLLCK/APLLSTB/BPLLSTB`、`DATA/CK/IOSTB/DASTB`（I/O 扩展与偏置/静噪 DAC）、`AUNLK/BUNLK`、`PCON1/PCON2`（供电控制）、`BTVIN/BTDETO/TTEMP`（电压与温度监测）。
  - **接收**：`ARSSI/BRSSI`、`ANOISE/BNOISE`、`ADET/BDET`、`AAF/BAF` 与 `IC307` 功放。
  - **发射**：`MOD_DATA/CLK/LRCLK` 送至功放/滤波器/天线开关。
- **当前模拟**：仅抽象 `ARSSI/BRSSI`、`ANOISE/BNOISE`、电源采样及 PLL 频点与静噪联动。
- **简化 / 未实现**：未模拟 `ADET/BDET` 解调音频、WFM 广播、`CTCSS/DTCS` 亚音静噪、`MOD_*` 发射调制、频段滤波器/功放档位、充电状态机与温度保护。
- 详情：[hardware/roadmap.md](hardware/roadmap.md) · [hardware/id50-id52-boards.md](hardware/id50-id52-boards.md)

## 5. 模拟器运行时与软件层

### 5.1 运行目录与离线初始化

通过 `uv run --locked id52 runtime <dat> <dir>` 将升级包（DAT 或仅含一个 DAT 的 ZIP）离线解码为完整芯片镜像并写入独立运行目录，之后用 `./emu.sh --dir <dir>` 启动。运行目录模式不重新应用升级包；若发现目录标记或固定芯片文件，则按完整运行目录校验加载。显式传入的 `--eeprom` / `--sd` 优先级高于目录内同名文件，启动时 `--icf` 仅在当前会话生效。详见 [hardware/storage.md](hardware/storage.md)。

### 5.2 App Hub 与动态扩展层

在原厂固件未使用的对齐空洞之上构建了统一扩展框架：
- **静态表与调度入口**：`0x1A0000..0x1A1FFF`（App 表、Hub Data/Code）
- **固定功能区**：`0x1A2000..0x1AFFFF`（`screensaver`、`mem_scope` 等）
- **动态代码/数据池**：`0x1B0000..0x1FBFFF`（`sd_loader`、`game_2048`、`app_info` 等）
- **统一外部资源池**：IC27 NOR `0xD40000..0xEFFFF0`（含 `zh_cn` 字库与模块资源）
- **统一状态池与工作区**：SRAM `0x64000..0x75FFF`

模拟器本身不修改运行逻辑以“绕过”这些结构；扩展包通过正常固件地址执行，并遵循与实机一致的 Bank 1 启动校验与 `R14` 保存约束。详见 [app-dev-guide.md](app-dev-guide.md)。

## 6. 专题文档索引

| 对应章节 | 文档 | 内容 |
|---|---|---|
| 2.1 | [hardware/rx-cpu.md](hardware/rx-cpu.md) | RX71M 指令集、字节序、寄存器与内存总线 |
| 2.1 / 4.5 / 4.9 | [hardware/boot.md](hardware/boot.md) | 冷启动空白检查、Sub-CPU/DSP 链路、CMT1/DMAC0/DAC |
| 2.2 / 3.1 / 3.2 / 5.1 | [hardware/storage.md](hardware/storage.md) | 运行目录、Flash/NOR/SRAM 完整地址规划与对齐布局 |
| 2.2 | [hardware/anti-brick.md](hardware/anti-brick.md) | Bootloader 与防刷死（Anti-Bricking）分析与方案 |
| 2.3 | [hardware/onchip-peripherals.md](hardware/onchip-peripherals.md) | SYSTEM、ICU、CMT/TPU/CMTW/TMR 与 GPIO 规范 |
| 3.3 | [hardware/lcd-controller.md](hardware/lcd-controller.md) | ST7796S 并行总线协议、背光/双色灯与 `ID52UMAP` 映射 |
| 3.4 | [hardware/sd-card.md](hardware/sd-card.md) | SDHI / DMAC2、FAT16/FAT32 边界与开机图写入 |
| 4.4 / 4.8 | [hardware/subcpu.md](hardware/subcpu.md) | STM32L051 5 线串口协议、53 B 状态帧、电源与双路 PLL |
| 4.8 | [hardware/side-keys.md](hardware/side-keys.md) | `PTT` / `PWR` / `SQL` 侧键映射与采样 |
| 4.1–4.3 / 4.5–4.7 / 4.10 | [hardware/id50-id52-boards.md](hardware/id50-id52-boards.md) | ID-50 与 ID-52 差异对照、原理图依据、板级协议与 ID-50 J1.05 实测细节 |
| 全局（含 3.5 / 4.9 / 4.10） | [hardware/roadmap.md](hardware/roadmap.md) | 硬件抽象缺口分析与后续路线图 |
| 5.2 | [app-dev-guide.md](app-dev-guide.md) | App Hub / `.APP` 开发、Bank 1 启动校验与空间使用说明 |
