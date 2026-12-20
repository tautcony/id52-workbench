# 外设覆盖清单与 MMIO 审计

以 [EmuMachine._reset](../../emu/runtime/machine.py) 的装配和 [MemoryBus](../../emu/core/memory.py) 的实际分派为准。表中区分已有行为和缺口。一个设备可占多个地址，多个板级设备也可共用 GPIO，不能用地址覆盖率估算整机完成度。

## 外设拓扑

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
    MIC["麦克风 / 外接耳麦"] -.-> RXDMA
    BUS --- SD["SD 主机 · 0x8AC00 / DMAC2"] --- CARD["J3 microSD"]
    BUS --- SCI2["SCI2"] --- GPS["J8 GPS UNIT · Sony GNSS"]
    CPU -.-> USB["J7 USB"]
    CPU -.-> BT["IC5 蓝牙 · HRM1016"]
    USB -.-> CIV["CI-V 控制协议"]
    BT -.-> CIV

    classDef partial fill:#fff2d6,stroke:#b26700,color:#522e00
    classDef missing fill:#eef0f3,stroke:#687384,color:#263341
    class MEM,SYS,ADC,GPIO,SPI,SCI,SCI2,DSP,AUDIO,RXDMA,SD,CARD,GPS partial
    class RF,MIC,USB,BT,CIV missing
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

图中两处 SPI NOR 和 DSP 分别指同一设备的数据接口与 GPIO 控制线。审计看到 GPIO 访问时，可结合[板级总线协议](external-peripherals.md)和 [Sub-CPU 帧字段](subcpu.md)继续定位。

## 外设清单

| 功能 | 已有证据 | 缺口或验证边界 |
| --- | --- | --- |
| LCD、背光 | [显示控制器](lcd-controller.md) 有命令、像素、显示开关模型 | 实机全部命令与时序未验证 |
| 键盘、侧键、旋钮 | [矩阵和编码器](external-peripherals.md)、[侧键](side-keys.md) 可触发固件状态变化 | PTT 输入成功不能证明射频发射 |
| EEPROM、RTC | GPIO 上的[串行协议](external-peripherals.md)、配置持久化与时间推进 | 未逐项核实全部硬件模式 |
| Sub-CPU、电源、ADC | [状态帧和电压采样](subcpu.md)、部分模拟量可注入 | 其他字段、命令和模拟信号来源待确认 |
| SCI1 DSP、SCIFA10 Flash | [启动握手](hardware-boot.md)、版本读取、Flash 部分命令、ID-50 DSP 请求/响应帧与就绪引脚 | DSP 响应载荷字段语义、信号处理与真实擦写时序待验证 |
| SSI、DAC、DMA | [音频模型](../../emu/hardware/board/audio.py) 有提示音及 PCM 输出，绑定 DMAC0/4/5 | [Voice Recorder 已验证 DMAC5 采集和 DSP 电平](hardware-roadmap.md#四voice-recorder-录音和-rec-level)，尚无通用 DMA 引擎 |
| SYSTEM、GPIO、ICU、定时器 | [片内外设](onchip-peripherals.md) 覆盖启动和部分调度路径 | 引脚复用、时钟门控、其他通道及中断源需按访问核实 |
| 片内代码及数据 Flash | [内存映射](rx-cpu.md) 与 FACI 同步擦写子集，低 Bank 初始为 FF | FCU 装载、忙时序、锁定位及断电恢复未完整模拟 |
| [TF 卡（SDHI + DMAC2）](sd-card.md) | [SDHI 模型](../../emu/hardware/onchip/sdhi.py) 覆盖插卡检测、SDHC 初始化、块读写、设备内 `Format` 与镜像落盘 | 尚未验证热插拔、真实总线超时及卡写入保护切换 |
| GPS（SCI2 + Sony GNSS） | [GPS 模型](../../emu/hardware/board/gps.py) 绑定 `SCI2`（`0x0008A040`，`RXI2=62`/`TXI2=63`），响应 `@GSTP`/`@GVI`/`@GSOP`/`@BSSL`/`@GNS`/`@GSP`/`@GCD`/`@BUP` 并以 1 Hz 发送 NMEA 0183 句 | 尚未验证外接 GPS、热启动星历缓存及完整 AGPS 流程 |

以下功能未找到对应的独立设备或完整链路。1.27 文本地址仅用于反查入口，不能证明芯片型号、物理连接或协议归属。

| 待建模功能 | 入口或下一项证据 |
| --- | --- |
| 蓝牙及耳机 | Bluetooth Device Information `0xFFE55479`，查模块复位和握手 |
| USB、CI-V | USB Connect `0xFFE5706F`、CI-V USB/Bluetooth `0xFFE57394`，分开验证传输和控制协议 |
| 外接耳麦、附件 | 查插拔检测和音频路由，尚未确认引脚 |
| RF 收发、数字语音 | 跟踪 PTT、SQL 及 DV 模式下的 DSP 交互，尚未确认编解码归属 |

建议先补音频输入、CI-V 和 DSP 运行期通信。USB、蓝牙、射频与数字语音需要先确定设备边界。

## 复现

从仓库根目录运行。省略 `--include-boot` 只统计启动后窗口，省略所有 `--key` 只做空闲对照。默认启动 6500 ticks，之后每组 3000 ticks。去掉 `--json` 和重定向可读文本表格。

```sh
mkdir -p build/probes/127/audit
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_hw peripheral-audit \
  --fw 127 --eeprom build/tests/fixtures/eeprom.bin --boot-ticks 6500 --include-boot \
  --ticks 300 --key PTT --key SQL --json > build/probes/127/audit/report.json
```

启动窗口包括构造会话时的初始 CPU 步数。指定按键时，空闲和各键分别从同一快照恢复，清空前一组统计和轮询历史，每次只持续按住一个键，结束前不松键。各窗口独立计数，tick 使用会话时间。

- `windows[].rows` 按访问起始地址聚合，未处理优先，再按总次数降序。记录读写次数、首次和末次 PC、tick 及最后一次读或写的值。不同宽度共用一行，不保留完整时序。
- `peripheral` 来自已有寄存器或区域名称，未知时不猜设备。`bound` 表示地址有绑定，`unhandled` 表示本窗口至少一次访问走到未实现分支。单向回调可使两者同时为真。已绑定区域内部的默认返回、非法访问及未执行路径不能靠此表排除。
- `poll` 与 `poll_warnings` 沿用[总线轮询告警](rx-cpu.md)。无告警仍可能存在低频轮询。
- 按键窗口的 `new`、`delta_reads`、`delta_writes`、`last_value_changed` 均相对空闲。仅空闲出现的地址列在 `idle_only`。末值相同仍可能有瞬态变化，调度差异也会影响计数。

## 1.27 实测基线

使用独立 ICF 样本（EEPROM SHA-256 前缀 `6b704fbf0d6bc09b`）重跑上面的命令，启动、空闲、PTT 和 SQL 的访问地址数分别为 659、54、77、57，其中未处理地址分别为 316、2、6、2。PTT 和 SQL 相对空闲各新增 23、3 个地址，均无轮询告警。

### 旧 EEPROM 对照

历史采样使用 component1 SHA-256 前缀 `75bee0f8cd4ee512`，与解包清单一致，EEPROM 前缀 `e80726e899d0082c`。各组均未触发轮询告警。

| 窗口 | 访问地址数 | 其中未处理 | 相对空闲新增地址数 |
| --- | ---: | ---: | ---: |
| 启动 | 660 | 327 | — |
| 空闲 | 50 | 3 | — |
| PTT | 75 | 7 | 25 |
| SQL | 53 | 3 | 3 |

空闲时 `0x00087673` 读写各 132 次（首末 PC `0xFFE8DAE5 / 0xFFE8DAED`），`0x0008AC38` 读 66 次（`0xFFF68DAE`，现已由 [sdhi.py](../../emu/hardware/onchip/sdhi.py) 绑定），`0x00089080` 写 44 次（`0xFFECB513`）。

PTT 在 tick 6543–6564 另有四个未处理地址。`0x0008C11F` 读写各 16 次，`0x0008C156..158` 各写 4 次，末值均为 `0x0A`。SQL 未新增未处理地址。反汇编确认，固件先清除 R14 所指字节的 bit7、设置 bit6，再将 R15 低字节写入偏移 55、56、57，随后清除 bit6、设置 bit7。下一步比较松键和其他菜单操作，区分通用引脚配置与 PTT 专用路径。

```sh
uv run --locked id52 disasm --rom build/tests/fixtures/127/component1.bin 0xFFE8DBE7 0xFFE8DBF8
```

存储接线、升级实测及模拟边界见[运行目录与物理存储](storage.md)。
