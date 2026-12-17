# ID-52 固件虚拟机硬件架构说明

本虚拟机采用纯硬件级外设建模方案，直接从复位向量 `0xFFFFE281` 启动运行 `1.22` / `1.23` / `1.25` / `1.26` / `1.27` 原厂及汉化固件，不依赖固件私有 RAM 地址硬编码或生产路径函数 Hook。

## 1. 多版本固件基线（`1.22` / `1.23` / `1.25` / `1.26` / `1.27`）

| 维度 | `1.22` | `1.23` | `1.25` | `1.26` | `1.27` |
| --- | --- | --- | --- | --- | --- |
| RX 主控版本 (`component1.bin`) | `3.55` | `3.61` | `3.81` | `3.91` | `4.01` |
| 复位入口 / 启动后 `INTB` | `0xFFFFE281` / `0xFFE00030` | 同左 | 同左 | 同左 | 同左 |
| Sub-CPU (`component2.bin`) | `3.02-E00` (`c405174d56`) | 完全一致 | 完全一致 | 完全一致 | 完全一致 |
| 外部 NOR (`component4.bin`) | `ab2e0c1535` | 完全一致 | 完全一致 | 完全一致 | 完全一致 |
| DSP (`component3.bin`) | `3.41-000` (`26c3e98d08`) | `3.41-000` (`26c3e98d08`) | `3.51-000` (`abbdb6c76a`) | `3.61-000` (`f082883682`) | `3.61-000` (`f082883682`) |
| 帧缓冲 `0x0000B8DC` 大端字面量次数 | 0 | 0 | 0 | 13 | 13 |
| LCD 外设口 `0x06000000` 大端字面量次数 | 209 | 224 | 209 | 211 | 211 |
| `SYSTEM` (`0x8003C` / `0x80006`) 大端字面量次数 | 3 / 3 | 3 / 4 | 3 / 3 | 3 / 3 | 3 / 3 |

五版本共性与硬件建模要点：

- **板级映射一致**：`PORT1`/`PORT3`/`PORT6`/`PORT7`/`PORTC`/`PORTG`/`PORTJ`、`ICU`、`CMT`/`TPU`/`CMTW0`、`S12AD0/1`、`SCIFA10`/`SCI1`、`SSI`、`DMAC0/4`、`DAC` 及并行 LCD 口 `0x06000000` 在五版中共享同一硬件映射。
- **Sub-CPU 与外部 NOR 全版本一致**：`component2.bin` 与 `component4.bin` 在 5 个版本中逐字节相同，共用同一从设备模型。
- **DSP 版本随固件变化**：主控通过 `SCIFA10` 读取外部 SPI NOR（`component3.bin`）并以 8 字节精确 `memcmp` 校验版本串（`3.41-000` / `3.51-000` / `3.61-000`），且通过 `SCI1` 接收 DSP 启动信息帧。
- **帧采集与输入解耦**：虚拟机从 `0x06000000` 并行 LCD 控制器虚拟 GRAM 采集画面，并通过物理按键矩阵、侧键 GPIO 与 Sub-CPU 编码器状态帧驱动输入，消除对版本私有 RAM 地址（如 `FB_BASE`、`MESSAGE_ID`、`TONE_STATE`）的依赖。

---

## 2. 总体架构

```text
固件机器码 (LLE: 1.22 / 1.23 / 1.25 / 1.26 / 1.27 / 汉化版)
      │
      ▼
RX CPU Core ──► MemoryBus（区间路由、大端子字访问、访问 PC 诊断）
                    ├── RAM / High RAM / ExtRAM / ExtFlash / ROM (0xFFE00000..0xFFFFFFFF)
                    ├── DISPLAY_IO (0x06000000..0x0601FFFF) ──► LCD 控制器 (ST7796S) + 虚拟 GRAM (320×280)
                    └── MMIO (0x00080000..0x000FFFFF) ──► 外设模块
                            ├─ SYSTEM / CLOCK (0x80000..)
                            ├─ ICU 中断控制器 (0x87000..0x875FF)
                            ├─ CMT / TPU / CMTW0 定时器 (0x88000..0x8816F, 0x94280..)
                            ├─ GPIO 端口矩阵 (0x8C000..0x8C0FF)
                            │    ├─ Bit-Bang 从设备：Sub-CPU（3.02-E00 状态帧 / 编码器）
                            │    ├─ Bit-Bang 从设备：24xx 页交织 I2C EEPROM
                            │    ├─ Bit-Bang 从设备：Epson RX-8130CE 外部 RTC
                            │    └─ 物理输入：按键矩阵 + 侧键（含开机脉冲）
                            ├─ S12AD0/1 ADC (0x89000..0x8917F)
                            ├─ SCIFA10 SPI Flash + SCI1 DSP 通讯
                            └─ SSI + DMAC0/4 + DAC 音频（复用 AudioSink）
```

### 2.1 内存、总线与外设契约

- **单一寄存器归属**：外设寄存器通过 `MemoryBus` 大端字节/半字/字接口统一绑定，支持 `read_u8`/`u16`/`u32` 与 `BSET`/`BCLR`/`BTST` 位操作，禁止重叠绑定。
- **一次访问一次副作用**：通过大端字节掩码提交部分写入；`DISPLAY_IO`（`0x06000000..0x0601FFFF`）按 16-bit 8080 并行总线路由至 `LcdController`。
- **可观测的执行与诊断**：`RxCpu.run` 在每条指令开始时记录 `pc`，`MemoryBus` 维护未实现 MMIO 访问统计、高频轮询告警（`[MMIO-POLL]`）与最近访问环形历史；`_check_stall` 负责纯 RAM 死循环诊断。所有循环/绘制批处理均受下一事件期限、断点和步数预算约束。
- **统一虚拟时间与中断仲裁**：按 `10,000 steps/ms`（`PCLKB = 60 MHz`）统一推进定时器、RTC 与音频；到期先锁存外设状态与 `ICU.IR[n]`，优先向已启用的 DMA 通道投递匹配请求，再按 `IER`/`IPR`/`PSW.I`/`IPL` 仲裁 CPU 中断。
- **HookManager 职责边界**：仅用于调试断点与单元测试，生产运行路径零函数级外设 Hook。

### 2.2 存储与持久化边界

- **CLI 必传镜像**：`--rom`（`component1.bin`）、`--dsp`（`component3.bin`）、`--ext`（`component4.bin`）均为必传参数，与 `--icf` 或 `--eeprom` 二选一配合启动。
- **EEPROM 写回策略**：`--icf` 仅在内存中运行并在复位后保留、退出进程后丢弃；`--eeprom` 在 I2C `STOP` 提交页写后仅将实际修改区间写回指定 BIN 文件（256 KiB，空缺补 `0xFF`）。

---

## 3. 各模块取证文档索引

- **启动与向量表**：
  - [原生启动与外设接线](evidence/hardware-boot.md)
  - [启动代码 Flash 空白检查](evidence/boot-bank.md)
  - [五版本中断向量表与 IPL 核对](evidence/interrupt-vectors.md)
- **片内与外部外设**：
  - [片内基础外设与中断源（SYSTEM / ICU / 定时器 / GPIO）](evidence/onchip-peripherals.md)
  - [并行 LCD 控制器（ST7796S）](evidence/lcd-controller.md)
  - [外部外设协议（Sub-CPU / EEPROM / RTC / SPI Flash / 按键 / ADC / 音频）](evidence/external-peripherals.md)
- **CPU 解码与任务调度**：
  - [RX 解码器对照校验](evidence/rx-decode-audit.md)
  - [1.27 固件 RTOS 任务模型](evidence/rtos-task-model.md)
