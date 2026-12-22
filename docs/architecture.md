# ID-52 固件虚拟机架构：启动流程与硬件抽象

本虚拟机采用纯硬件级外设建模方案，直接从复位向量 `0xFFFFE281` 启动运行 `1.22` / `1.23` / `1.25` / `1.26` / `1.27` 原厂及汉化固件，不依赖固件私有 RAM 地址硬编码或生产路径函数 Hook。

本文从**启动流程**与**硬件抽象**两条主线说明虚拟机的装配、执行时序与各外设模块的内部逻辑；寄存器级偏移与反汇编证据见文末索引。

---

## Python 模块分工

无界面探测直接从 `emu.runtime.session` 导入 `EmuSession`。会话负责把 `emu.core` 的 CPU 和内存总线、`emu.hardware.onchip` 的片内控制器与 `emu.hardware.board` 的板级设备接起来。新增外设时，将寄存器或线路行为放在对应硬件模块，在会话中接线，在 `runtime/monitor.py` 中提供观测数据。

镜像识别和文件转换放在 `emu.utils`，可独立于会话使用。[命令行与 HTTP 入口](../emu/ui_server.py) 启动会话并接入 `emu.server` 的 WebSocket 和 MCP 服务。硬件模型与运行时均不依赖服务层。

## 一、启动流程与虚拟时间调度

### 1. 会话装配与硬件接线（`EmuSession._reset`）

[EmuMachine](../emu/runtime/machine.py) 在初始化或复位时，按“总线 → 片内外设 → 外部总线/从设备 → CPU”的顺序完成板级接线：

```text
MemoryBus (Code Flash 0xFFC00000.., Data Flash, 并行 NOR 0x05000000.., RAM)
  ├── FACI (代码与数据 Flash 擦写)
  ├── SystemController (0x80000..)
  ├── Icu (0x87000..; before_ir_read -> timers.sync, on_change -> cpu.request_reschedule)
  ├── TimerUnit (CMT / TPU0..5 / CMTW0; 到期回调 -> icu, on_deadline_changed -> reschedule)
  ├── GpioController (0x8C000..; PORT3/PORTG 默认上拉 0xFF)
  │     ├── ScifaSpiFlash (SCIFA10 + PORT1.6 CS#, 读写 IC20，运行目录对应 spi.bin)
  │     ├── DspSerial (SCI1 + PORT2.5 CS# / PORT3.4 REQ + ICU.IR[60])
  │     ├── SubCpuDevice (PORT6 / PORTG 5 线同步串行)
  │     ├── KeypadMatrix (PORTC 移位 + PORTJ.3 锁存 + PORT3 侧键 + Sub-CPU payload[50])
  │     ├── Eeprom24xxDevice (PORT1.14/15 I2C -> 256 KiB EEPROM)
  │     └── CalendarClock (PORT7.0/PORT6.5 I2C + ICU.IR[64] 1 Hz)
  ├── GpsSerial (SCI2，Sony GNSS)
  ├── SdhiController (SDHI / DMAC2，可选 SdCard)
  ├── S12AdController (S12AD0/1: 0x89000.. / 0x89100..)
  ├── LcdController (DISPLAY_IO: 0x06000000..0x0601FFFF)
  └── AudioSink (SSI/DMAC4 语音 PCM + CMT1/DMAC0/DAC 提示音)
```

接线完成后，CPU 从复位向量 `0xFFFFFFFC` 读取入口地址 `0xFFFFE281`，先预执行 `60,000` 步完成早启动，再进入按毫秒 tick 推进的主循环。

### 2. 固件冷启动时序

```text
[复位 0xFFFFE281]
   │
   ▼
1. 代码 Flash 空白检查 (0xFFFFE89F)
   │  读取 0xFFDFFFF0..0xFFDFFFFF；全 0xFF（擦除态）则正常返回并跳转应用入口 0xFFE00430
   ▼
2. 时钟与片内总线初始化
   │  PRCR 解锁 → 配置 MOSCCR / PLLCR / SCKCR → 轮询 OSCOVFSR → SYSCR0/1 → MSTPCR*
   ▼
3. 中断向量与系统节拍建立
   │  设置 INTB = 0xFFE00030 → 初始化 ICU.IER/IPR、TPU1 (1 ms)、TPU4 (10 ms)、TPU5 (RTOS)、CMTW0
   ▼
4. 外部存储与协处理器自检
   │  ├─ SCIFA10 读外部 SPI NOR (IC20: EN25Q40B, component3.bin) 校验 DSP 版本串 ("3.41/3.51/3.61-000")
   │  ├─ SCI1 接收 23 字节 DSP (IC18: TMS320C5517AZCHA20) 启动信息帧
   │  ├─ PORT1 I2C 读取 256 KiB 页交织 EEPROM (IC31/IC32: GT24C1024 × 2)
   │  └─ PORT7/PORT6 I2C 读取 IC6 (Epson RX8130CE) 外部 RTC
   ▼
5. 显示初始化与开机按键注入
      ├─ 0x06000000 并行总线发送 ST7796S 初始化序列并开屏 (DISPON)
      ├─ 按键队列按 guest tick 更新，冷启动不注入 MENU
      └─ 进入待机界面，等待用户按键/旋钮事件
```

### 3. 运行期事件循环（`_advance_ticks` / `_run_steps`）

虚拟机以 `1 tick = 1 ms = 10,000 CPU steps`（对应 `PCLKB = 60 MHz`）推进：

1. **注入输入**：在每个 tick 开始时出队到期的按键与编码器事件，更新 `KeypadMatrix` 或 `SubCpuDevice` 状态。
2. **事件驱动步进**：在 `end_steps` 预算内循环执行：
   - 调用 `timers.sync(cpu.steps)` 推进定时器并锁存到期中断；
   - 调用 `icu.deliver_to(cpu)`（先检查 DMA 通道消费，再按 `IER`/`IPR`/`PSW.I`/`IPL` 投递 CPU 中断；每次投递后同步一次 `_sync_keypad()`）；
   - 查询 `timers.next_event_steps(cpu.steps)`，将本轮最大执行步数限制在最近定时器事件之前；
   - 若 CPU 处于 `WAIT` 状态，直接将 `cpu.steps` 快进至事件边界；否则执行 `cpu.run(max_steps=budget)`。
3. **周期外设与停滞检测**：每个 tick 结束后推进 `rtc.advance(ticks)` 与 `audio.tick()`，并通过 `_check_stall()` 监控长时间停留在极小 PC 窗口的死循环。

---

## 控制台与运行时钟

[仿真控制台与 MCP](emu-console.md) 通过 `EmulatorStream` 共用一个运行时钟和输入队列。`emu/runtime/monitor.py` 汇集外设状态与 RAM 读取，`emu/server/mcp_server.py` 通过本机 HTTP 连接同一会话。前端 `emu/web/src/components` 按子系统拆分 Vue 面板，`composables` 分别管理连接、输入、显示、音频和快照。Vite 将 `pcm.worklet.js` 单独打包。

## 二、硬件抽象与内部逻辑

### 1. CPU 核心、总线、时钟与中断仲裁

| 模块 | 实现文件 | 核心寄存器 / 地址 | 内部逻辑说明 |
|---|---|---|---|
| **RxCpu / rxops / HookManager** | [cpu.py](../emu/core/cpu.py), [rxops.py](../emu/core/rxops.py), [hooks.py](../emu/core/hooks.py) | `R0(SP)..R15`, `PC`, `PSW`, `INTB`, `ISP`, `USP`, `FPSW` | 实现 **RXv1/v2/v3 大端（`MDE=0`）**指令解码与执行：取指令按 32 位字内翻转（`addr ^ 3`），数据读写走大端总线；`WAIT` 置位 `waiting` 并由调度器快进至下一事件，中断到达时经 `trigger_interrupt()` 压栈切 `ISP` 唤醒；支持序列匹配的纯 RAM 等待/字节比较快路径（`_batch_startup_wait`、`_batch_byte_compare`），并在事件/中断变更时通过 `request_reschedule()` 提前交还调度权。`HookManager` 仅用于调试断点与单元测试，生产路径零外设 Hook。 |
| **MemoryBus** | [memory.py](../emu/core/memory.py) | 全地址空间 | 统一路由 4 MiB Code Flash（`0xFFC00000..`）、Data Flash、并行 NOR（`0x05000000..`）、RAM 与设备回调。转换时低 2 MiB 初始填 `0xFF`，FACI 擦写可改变内容并刷新高区取指缓存。存储布局和持久化见[运行目录与物理存储](hardware/storage.md)。按大端字节序拆分/合并 `read_u8/16/32` 与 `write_u8/16/32`（一次访问一次副作用）；记录当前指令 `pc`，维护未实现 MMIO 统计与 `[MMIO-POLL]` 高频轮询滑动窗口告警。 |
| **SystemController** | [system.py](../emu/hardware/onchip/system.py) | `0x00080000..0x000803FF` | 建模 `PRCR`（`0xA5` 密钥保护）、`MOSCCR`/`PLLCR2` 写入后动态置位 `OSCOVFSR` 稳定标志（`MOOVF`/`PLOVF`）、`SYSCR0`/`SYSCR1`、`MSTPCRA..D` 及 `SWRR` 软件复位（写 `0xA501` 触发）。 |
| **Icu** | [icu.py](../emu/hardware/onchip/icu.py) | `0x00087000..0x000875FF` | 管理 `IR[n]`（写 0 清除、写 1 无效，读前触发 `before_ir_read` 同步定时器）、`IER`、`IPR`（向量 `28..31` 映射到 `IPR[4..7]`，其余直接下标）与 `DMRSR0..7`。投递时优先将匹配向量转交已注册的 DMA 通道，未消费再按 `IPL > cpu.ipl` 且 `PSW.I == 1` 仲裁最高优先级中断交付 CPU。 |
| **TimerUnit** | [timers.py](../emu/hardware/onchip/timers.py) | `CMT`/`TPU`: `0x88000..`, `CMTW0`: `0x94280..`, [TMR0/1](hardware/onchip-peripherals.md#tmr01-与电源采样): `0x88200` | 基于 `cpu.steps` 与 `PCLKB=60 MHz` 换算各通道分频计数。`TPU` 区分自由运行与 `TGRA` 比较清零模式，保护 `TGRA = TCNT + 1` 边界防止 65,536 回绕；匹配时置位对应 `ICU.IR` 并通过 `next_event_steps()` 为主循环提供精确唤醒期限。 |
| **GpioController** | [gpio.py](../emu/hardware/onchip/gpio.py) | `0x0008C000..0x0008C0FF` | 维护 `PDR`（方向）、`PODR`（输出锁存）、`ODR`（开漏）、`default_pull`（上拉）与外部设备驱动 `ext_mask`/`ext_drive`，实时合成 `PIDR` 实际线电平（开漏输出 1 时释放为高阻，由上拉或外部设备拉低）。外部设备通过 `watch(port, pin, cb)` 监听引脚边沿与方向变化。 |

### 2. 显示控制器

- **LcdController**（[lcd.py](../emu/hardware/board/lcd.py)）：
  - 挂载在 `DISPLAY_IO`（`0x06000000..0x0601FFFF`），模拟 `DS12`（**ST7796S**）16-bit 8080 只写并行总线。
  - 通过地址位 `A16`（`0x0600FFFE` vs `0x0601FFFE`）区分命令口与数据口，解析 `CASET`（`0x2A`）、`RASET`（`0x2B`）、`RAMWR`（`0x2C`）、`RAMWRC`（`0x3C`）及 `MADCTL`/`COLMOD`/`DISPON` 等命令。
  - 内部维护 `320×280` 大端 RGB565 虚拟 GRAM（`179,200` 字节）及递增版本号 `generation`，`frame_raw()`、`render_png()` 与 WebSocket 推流共享同一代快照。

### 3. GPIO Bit-Bang 外部从设备

| 模块 | 实现文件 | 物理引脚 | 内部协议与状态机 |
|---|---|---|---|
| **SubCpuDevice** | [subcpu.py](../emu/hardware/board/subcpu.py) | `PORT6.4` (`CLK`), `PORT6.6` (`MOSI`), `PORT6.7` (`REQ`), `PORTG.1` (`ACK`), `PORTG.6` (`MISO`) | 监听 `REQ` 下降沿与 `CLK` 边沿执行 LSB-first 同步串行收发；载荷对 `0xFB..0xFF` 做 `0xFF, (b & 0x0F)` 转义。收到主控请求后，拉低 `MISO` 通知应答并返回 53 字节状态帧（含 `302E00` 版本、频段字、偏移 `48..49` 编码器计数值与偏移 `50` 按键矩阵列状态）。 |
| **Eeprom24xxDevice** | [eeprom.py](../emu/hardware/board/eeprom.py) | `PORT1.15` (`ECK`/`SCL`), `PORT1.14` (`ESIO`/`SDA`) | 监听开漏 I2C 时序（`START` / 重复 `START` / `STOP` / `ACK`/`NACK`）。对应双 `GT24C1024`（`IC31`/`IC32`）：固件将 256 KiB 线性空间按双 128 KiB 芯片 64 字节页交织重排后通过控制字 `0xA0`/`0xA2`/`0xA4`/`0xA6` 寻址；设备内部做逆映射还原线性偏移，页写仅在 `STOP` 时提交 64 字节缓冲并仅将修改区间写回 `--eeprom` 文件。 |
| **CalendarClock** | [rtc.py](../emu/hardware/board/rtc.py) | `PORT7.0` (`RTC_SCL`), `PORT6.5` (`RTC_SDA`), `ICU.IR[64]` (`RTC_IRQ`) | 模拟 `IC6` **Epson RX8130CE** 独立 I2C（7 位地址 `0x32`）。读 `0x10..0x16` 时锁存时间快照防跨秒撕裂，写 `STOP` 提交校时；`advance(ticks)` 每 1,000 ms 推进虚拟时间并在使能 `UIE` 时置位 `ICU.IR[64]`。 |

### 4. SPI、串口、输入与音频

| 模块 | 实现文件 | 硬件接口 | 内部逻辑说明 |
|---|---|---|---|
| **ScifaSpiFlash** | [spiflash.py](../emu/hardware/board/spiflash.py) | `SCIFA10` (`0x000D0040..`) + `PORT1.6` (`CS#`) | 模拟 `IC20` **Eon EN25Q40B** SPI NOR Flash（挂载 `spi.bin`，低 256 KiB 由 component3 初始化），支持写使能、页编程和 4 KiB / 64 KiB 擦除，读取命令包括 `0x66`/`0x99`（复位）、`0x05`（RDSR）与 `0x03`（READ），供主控读取并校验 DSP 版本串。 |
| **DspDevice / DspSerial / DspProtocol** | [dsp.py](../emu/hardware/board/dsp.py)、[dsp_id52.py](../emu/hardware/board/dsp_id52.py)、[dsp_id50.py](../emu/hardware/board/dsp_id50.py) | `SCI1` (`0x0008A020..`) + `PORT2.5` (`CS#`) / `PORT3.4` (`REQ`) / `PORTJ.5` (`READY`) + `ICU.IR[60]` | `DspDevice` 提供公共 SCI1 寄存器、版本解析与生命周期抽象；`DspSerial` 服务 ID-52，返回 23 字节启动信息帧并处理运行期 DV 帧；`DspProtocol` 服务 ID-50，解析 `[长度][命令][载荷][0xFF]` 请求帧并按已知长度返回响应帧，`tick()` 推进响应队列，启动帧完成后驱动 `PORTJ.5` 就绪信号（见[外部外设](hardware/external-peripherals.md)）。 |
| **KeypadMatrix** | [keypad.py](../emu/hardware/board/keypad.py) | `PORTC` (`PODR`), `PORTJ.3`, `PORT3.1/5` | 监听 `PORTC.5` 上升沿移入 `IC37/IC38`（`SN74HC595BRWN`）16-bit 行选掩码、`PORTJ.3` 上升沿锁存，计算当前行被按下的 `S1..S11` 按键列掩码并实时写入 `SubCpuDevice` 状态帧偏移 50；`S15 [PTT]` 经 Sub-CPU 状态帧偏移 51 的 bit0 低有效传递，`S13 [PWR]`/`S14 [SQL]` 直接驱动 `PORT3.1`/`PORT3.5`。 |
| **S12AdController** | [adc.py](../emu/hardware/onchip/adc.py) | `S12AD0` (`0x89000..`) / `S12AD1` (`0x89100..`) | 写入 `ADCSR.ADST` 启动转换后立即清零标志并输出 12-bit 通道读数（默认满量程/稳定电源值）。 |
| **AudioSink** | [audio.py](../emu/hardware/board/audio.py) | `SSI` (`0x8A500..`), `DMAC0`/`DMAC4` (`0x82000..`), `DAC` (`0x88040..`) | [接收路径](hardware/roadmap.md#probe-audio)由 IC25 和 DMAC5 提供麦克风采集。输出混合 DSP 语音、SSI 和提示音。**语音**由 `AudioSink.tick()` 按 8 kHz 从 `DMAC4` 环形缓冲抽取 16-bit PCM；**提示音**绑定 `CMT1` 比较事件经 `ICU` 优先转交 `DMAC0 → DAC`（连续重复传输期间发声，切为单次排空后由 CPU ISR 停表），按定时器频率合成方波提示音。 |

### 5. 会话、配置与推流辅助

| 模块 | 实现文件 | 职责与内部逻辑 |
|---|---|---|
| **EmuSession** | [session.py](../emu/runtime/session.py) | 继承 EmuMachine，提供快照保存和恢复入口。[快照模块](../emu/runtime/snapshot.py) 直接读写 EmuMachine 的状态。 |
| **EmuMachine** | [machine.py](../emu/runtime/machine.py) | 管理冷启动接线、按键/编码器异步事件队列、虚拟时间推进、停滞检测（`_check_stall`）。 |
| **FrameCommitter / WebSocket** | [stream.py](../emu/server/stream.py) | `FrameCommitter` 以客户机时间 `15 ticks` 稳定窗口（最长等待 `150 ticks`）防撕裂提交帧，通过 WebSocket 二进制帧（`0x01` 原始画面、`0x04` zlib 压缩整帧、`0x02` PCM 音频、`0x03` Flush）实时推流至前端。`FrameEncoder` 对标准 320×280 RGB565 帧做整帧压缩，实测待机/菜单/音量帧从 179,200 字节降至 6,740 / 27,240 / 8,382 字节（约 3.8%–15.2%）；不可压缩或非标准帧回退 `0x01`，前端解压后仍走原有整帧绘制路径。不支持 `DecompressionStream` 的客户端可用 `?frames=raw` 退回原始帧。 |
| **ICF 编解码** | [icf.py](../emu/utils/icf.py) | 在 `.icf` 配置文件与 256 KiB EEPROM 线性镜像间双向转换，空缺字节以 `0xFF` 填充并在导出时重算 `#CD` 校验字段。 |

### 关机后的实时调度

实时运行时，普通 `WAIT` 且背光关闭，或进入深待机时，驱动把空闲批次从 5 ms 延长到最多 50 ms。输入队列和 RTC 秒边界限制批次长度，最小调度单位仍为 5 ms。WebSocket 驱动可被本连接的消息唤醒，后台线程可被控制请求唤醒。输入入队前先按已过去的时间推进空闲批次，避免把按键时间回填到批次开头。同一会话的其他连接无法直接打断驱动连接的 `select`，最多等当前批次结束。状态广播仍为每 0.5 秒一次。

普通 `WAIT` 保留每毫秒的定时器、中断和外设处理。深待机无唤醒请求时，直接推进到下一次输入、RTC 秒边界或预算末尾，保留 tick 和 seq 计数，CPU 步数不变。到期输入先作用于硬件，再检查唤醒。

用 `uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.hardware.board.test_peripherals.EndToEndHardwareDspTests.test_build_127_power_off_and_wake tests.emu.server.test_stream.HoldTests` 验证。1.27 原厂测试镜像、ICF EEPROM，启动 6500 ticks，按住 PWR 1500 ticks，松开后再走 12000 ticks，观测到普通 `WAIT`（PC `0xFFF04E5A`）。深待机边界由独立单测构造。

---

## 三、多版本固件基线与取证索引

### 1. 五版本固件基线（`1.22` / `1.23` / `1.25` / `1.26` / `1.27`）

| 维度 | `1.22` | `1.23` | `1.25` | `1.26` | `1.27` |
| --- | --- | --- | --- | --- | --- |
| RX 主控版本 (`component1.bin`) | `3.55` | `3.61` | `3.81` | `3.91` | `4.01` |
| 复位入口 / 启动后 `INTB` | `0xFFFFE281` / `0xFFE00030` | 同左 | 同左 | 同左 | 同左 |
| Sub-CPU (`component2.bin`) | `3.02-E00` (`c405174d56`) | 完全一致 | 完全一致 | 完全一致 | 完全一致 |
| 外部 NOR (`component4.bin`) | `ab2e0c1535` | 完全一致 | 完全一致 | 完全一致 | 完全一致 |
| DSP (`component3.bin`) | `3.41-000` (`26c3e98d08`) | `3.41-000` (`26c3e98d08`) | `3.51-000` (`abbdb6c76a`) | `3.61-000` (`f082883682`) | `3.61-000` (`f082883682`) |

### 2. 分模块硬件分析与取证索引

- **硬件与外设分析结论（`docs/hardware/`）**：
  - [RX 主控 CPU 与内存总线](hardware/rx-cpu.md)（`RxCpu` 执行模型、快路径与 `MemoryBus` 地址映射/诊断）
  - [原生冷启动与外设接线](hardware/boot.md)（含早启动代码 Flash 空白检查、双接收链路与全版本验收）
  - [片内基础外设与中断源](hardware/onchip-peripherals.md)（`SYSTEM`、`ICU`、定时器配置与五版本向量表）
  - [并行 LCD 控制器（ST7796S）](hardware/lcd-controller.md)
  - [Sub-CPU 协处理器与同步串行总线](hardware/subcpu.md)
  - [外部外设与板级总线协议](hardware/external-peripherals.md)（`I2C EEPROM`、`RTC`、`SCIFA10`、`SCI1`、按键、`ADC`、音频）
- **逆向取证与校验审计（`docs/evidence/`）**：
  - [RX 解码器对照校验](evidence/rx-decode-audit.md)
  - [1.27 固件 RTOS 任务模型](evidence/rtos-task-model.md)
