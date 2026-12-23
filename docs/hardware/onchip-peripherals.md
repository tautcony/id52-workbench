# 片内基础外设（SYSTEM / ICU / 定时器 / GPIO）

对应模块：`emu/hardware/onchip/system.py`（`SystemController`）、`icu.py`（`Icu`）、`timers.py`（`TimerUnit`）、`gpio.py`（`GpioController`）。

## 1. SYSTEM / 时钟控制

- **实机**：RX71M 家族寄存器布局（五版固件冷启动配置一致）。关键寄存器：
  - `PRCR`（`0x000803FE`，16-bit）：密钥 `0xA5` 写保护解锁/上锁。
  - `MOSCWTCR`/`HOCOCR`（`0x00080036`）、`MOFCR`（`0x000800A2`）、`MOSCCR`（`0x00080032`）、`PLLCR`/`PLLCR2`（`0x00080028/2A`）、`SCKCR`/`2`/`3`（`0x00080020/24/26`）。
  - `OSCOVFSR`（`0x0008003C`）：只读稳定标志（`bit0` = `MOOVF`，`bit2` = `PLOVF`）。
  - `SYSCR0`（`0x00080006`）：密钥 `0x5A`，使能 `ROME` + `EXBE`。
  - `SYSCR1`（`0x00080008`）：使能片内 RAM。
  - `MSTPCRA..D`（`0x00080010..1C`）：模块停止控制。
  - `RSTSR0`（`0x000800C0`）/ `SWRR`（`0x000800C2`，写 `0xA501` 软件复位）。
- **当前模拟**：`SystemController` 维护上述写保护密钥、动态更新 `OSCOVFSR`（随 `MOSCCR`/`PLLCR2` 变化）、跟踪 `SYSCR`/`MSTPCR` 并响应 `SWRR` 复位请求。
- **简化 / 未实现**：不做振荡器起振与 PLL 锁定时延建模；时钟推进按固定比例近似（`PCLKB = 60 MHz`，`1 step = 4 PCLKB cycles`）。

## 2. 中断控制器（ICU）

- **实机**：
  - `IR[n]`：`0x00087000 + n`（写 0 清除；即使 `IER = 0` 或 `PSW.I = 0` 仍可锁存供轮询）。
  - `IER[n >> 3]`：`0x00087200 + (n >> 3)`，位 `n & 7`。
  - `IPR[k]`：`0x00087300 + k`（低 4 位有效；向量 `28..31` 用 `IPR[4..7]`，向量 `>= 32` 用 `IPR[n]`）。
  - `DMRSR0..7`：`0x00087400 + 4 * ch`；`IRQCR0..15`：`0x00087500..0F`。
  - 关键向量：`58`（`SCI0`）、`60`（`SCI1` / DSP）、`62/63`（`SCI2` / GPS）、`64`（`IRQ0` / RTC）、`67`（`IRQ3`）、`86/87`（`SCI6`）、`94`（`USBa`）、`110`（`GROUPBL0`）、`138/139`（`TPU2`）、`144`（`TPU1`）、`146`（`TMR0/1`）、`160`（`TPU4`）、`164`（`TPU5`）。
- **当前模拟**：`Icu` 在读 `IR[n]` 前调用 `before_ir_read` 同步定时器；`deliver_to(cpu)` 优先把匹配请求交给已注册的 DMA 通道，未消费再按 `IPL > cpu.ipl` 且 `PSW.I == 1` 投递 CPU。
- **简化 / 未实现**：未完整实现 `GROUPBL0` 全部子源、`SCI0`/`SCI6` 外接设备及 `USBa`（V94）真实中断事件。

## 3. 定时器单元（CMT / TPU / CMTW / TMR）

| 通道 | 基址 | 典型配置与向量 | 用途 |
| --- | --- | --- | --- |
| `CMT1` | `0x00088008` | `PCLK/32`, 向量 29 (`DMRSR0 = 29`) | 蜂鸣器频率驱动 |
| `TPU1` | `0x00088120` | 自由运行 `PCLK/64`, 向量 144/135 | 1 ms 主节拍 |
| `TPU2` | `0x00088130` | 自由运行 `PCLK/64`, 向量 138/139（轮询） | Sub-CPU 握手超时 |
| `TPU3` | `0x00088140` | `PCLK/64`, 向量 142/143 | 辅助/周期定时 |
| `TPU4` | `0x00088150` | `TGRA` 清零 `PCLK/64`, 向量 160 | 10 ms 周期定时 |
| `TPU5` | `0x00088160` | `TGRA` 动态重载 `PCLK/64`, 向量 164 | RTOS 调度节拍 |
| `CMTW0` | `0x00094280` | `PCLK/32`, 32-bit `CMWCNT` (`0x94290`) | 轮询延迟/超时比较 |
| `TMR0/1` | `0x00088200` | 级联 `PCLK/1024`, `TCORA = 0x16E2`, 向量 146 | 约 100 ms 电源采样节拍 |

- **当前模拟**：`TimerUnit` 基于 `cpu.steps` 推进上述全部通道，保护 `TPU.TGRA = TCNT + 1` 防回绕，并通过 `next_event_steps()` 向调度循环提供唤醒期限。快照保留 `TMR0/1` 寄存器与分频余量。
- **简化 / 未实现**：未覆盖未使用的通道与输入捕获/PWM 输出波形引脚；指令步数换算为时间是近似模型，不代表实机逐周期精确时序。

## 4. 通用 I/O（GPIO）

- **实机**：`0x0008C000..0x0008C0FF`，包含 `PDR`（`+0x00`）、`PODR`（`+0x20`）、`PIDR`（`+0x40`）、`PMR`（`+0x60`）、`ODR0/1`（`+0x80`）、`PCR`（`+0xC0`）、`DSCR`（`+0xE0`）。
- **当前模拟**：`GpioController` 由 `PDR`/`PODR`/`ODR`/`default_pull` 与外设驱动的 `ext_mask`/`ext_drive` 合成 `PIDR` 线电平，并通过 `watch(port, pin, cb)` 驱动 Sub-CPU、I²C、SPI、按键移位链等 Bit-Bang 外设。`PORT3` 与 `PORTG` 默认上拉 `0xFF`，`PORTC.0`/`PORTC.1`（`ANOISE`/`BNOISE`）默认上拉 `1`。
- **简化 / 未实现**：不模拟开漏电阻 RC 充放电、驱动电流档位（`DSCR`）及电气噪声。

## 5. 验证命令

```sh
uv run --locked python -m unittest tests/emu/hardware/onchip/test_onchip.py -v
```
