# 片内基础外设与中断源（SYSTEM / ICU / 定时器 / GPIO）

对象：`emu/hardware/onchip/system.py`（`SystemController`）、`emu/hardware/onchip/icu.py`（`Icu`）、`emu/hardware/onchip/timers.py`（`TimerUnit`）、`emu/hardware/onchip/gpio.py`（`GpioController`），对应 `build/122`–`build/127` 的 MMIO 读写轨迹。

## 1. MCU 家族与 SYSTEM / CLOCK 寄存器归属

五版固件冷启动时钟初始化轨迹完全一致，寄存器布局对应 **RX64M / RX71M** 家族：

| 地址 | 宽度 | 寄存器名 | 实测冷启动轨迹与语义 |
| --- | --- | --- | --- |
| `0x000803FE` | 16-bit | `PRCR` | 写 `0xA50B` 解锁，配置完成后写 `0xA500` 上锁；高字节为密钥 `0xA5` |
| `0x00080036` | 8-bit | `MOSCWTCR` / `HOCOCR` | 冷启动写 `0x01`（`PC=0xFFFFE33F`） |
| `0x000800A2` | 8-bit | `MOFCR` | 冷启动写 `0x29`（`PC=0xFFFFE34F`） |
| `0x00080032` | 8-bit | `MOSCCR` | 写 `0x00` 启动主时钟振荡器（`PC=0xFFFFE353`） |
| `0x0008003C` | 8-bit | `OSCOVFSR` | 只读稳定标志：`PC=0xFFFFE35D` 轮询 bit0（`MOOVF`），`PC=0xFFFFE38E` 轮询 bit2（`PLOVF`）；动态反映 `MOSCCR.bit0==0` 与 `PLLCR2.bit0==0` |
| `0x00080028` / `0x0008002A` | 16 / 8-bit | `PLLCR` / `PLLCR2` | 写 `0x1300` / `0x00` 启动 PLL |
| `0x00080020` / `24` / `26` | 32 / 16 / 16-bit | `SCKCR` / `SCKCR2` / `SCKCR3` | 切换系统时钟到 PLL（`0x20C32233`、`0x0041`、`0x0400`） |
| `0x00080006` | 16-bit | `SYSCR0` | 写 `0x5A03`（密钥 `0x5A`，使能 `ROME` + `EXBE`），随后轮询 bit1（`EXBE`）置 1（`PC=0xFFF05935..39`） |
| `0x00080008` | 16-bit | `SYSCR1` | 写 `0x007F` 使能片内 RAM |
| `0x00080010..1C` | 32-bit | `MSTPCRA..D` | 模块停止控制（`MSTPCRB.bit0` 解除 `CMTW0` 停止） |
| `0x000800C0` / `0x000800C2` | 8 / 16-bit | `RSTSR0` / `SWRR` | 复位状态与软件复位寄存器（写 `0xA501` 触发软件复位） |
| `0x000D0040..54` | 8 / 16-bit | 外部 SPI Flash 控制器 | 发送 `0x66`/`0x99`/`0x05`/`0x03` 命令；`0x000D0048` 为 16-bit 状态寄存器（`PC=0xFFE8F282` 等处轮询 bit1），完整建模见[外部外设协议](external-peripherals.md) |

## 2. ICU 寻址与定时器中断源映射

RX64M / RX71M ICU 采用如下寻址规则：

- `IR[n]` = `0x00087000 + n`（写 0 清除，写 1 不置位；中断请求锁存后即使 `IER=0` 或 `PSW.I=0` 仍可被软件轮询）；
- `IER[n >> 3]` = `0x00087200 + (n >> 3)`，位号 `n & 7`；
- `IPR[k]` = `0x00087300 + k`（低 4 位有效）：`CMT0..3`（向量 `28..31`）使用 `IPR[4..7]`，向量 `>= 32` 使用直接下标 `IPR[n]`；
- `DMRSR0..7` 位于 `0x00087400 + 4 * ch`，`IRQCR0..15` 位于 `0x00087500..0x0008750F`。

基于 `PCLKB = 60 MHz`（`15,000 steps/ms` 近似口径下 `1 step = 4 PCLKB cycles`）实测确认的定时器与向量映射：

| 定时器通道 | 寄存器基址 | 配置特征 | 对应向量 / IPR | 用途 |
| --- | --- | --- | --- | --- |
| `CMT1` | `0x00088008` | `CMCR=0x00C1`（`PCLK/32`, `CMIE=1`） | 29 / `IPR[5]=3` | 蜂鸣器频率驱动（配合 `DMRSR0=29`） |
| `TPU1` | `0x00088120` | `TCR=0x0B`（自由运行, `PCLK/64`），`TGRA` 每次 ISR 递增 `936`（~1 ms） | 144 (`TGI1A`), 135 (`TGI1B`) / `IPR=3` | 1 ms 主节拍（递增 `[0x44F5A]`） |
| `TPU2` | `0x00088130` | `TCR=0x0B`（自由运行, `PCLK/64`），`TIER=0x43`，`IER` 禁能（轮询） | 138 (`TGI2A`), 139 (`TGI2B`) | Sub-CPU 握手超时计数（`TGRA = TCNT + 0x2710/0x3E80`） |
| `TPU3` | `0x00088140` | `TCR=0x0B`，`TIER=0x40` | 142 (`TGI3A`), 143 (`TGI3B`) / `IPR=3` | 周期/辅助定时 |
| `TPU4` | `0x00088150` | `TCR=0x2B`（`TGRA` 清零, `PCLK/64`），`TGRA=9374`（10 ms） | 160 (`TGI4A`) / `IPR=1` | 10 ms 周期定时 |
| `TPU5` | `0x00088160` | `TCR=0x23`（`TGRA` 清零, `PCLK/64`），`TGRA` 动态重载（`0xE9`/`0xB1`/`0x3A8`） | 164 (`TGI5A`) / `IPR=1` | RTOS 调度节拍 |
| `CMTW0` | `0x00094280` | `CMWCR=0x0001`（`PCLK/32`），`CMWSTR=0x0001`，32-bit `CMWCNT` (`0x94290`) | 无 ISR（轮询） | `0xFFEB6CF4` / `0xFFEB6D94` 延迟与超时比较时钟源 |

### 2.1 五版本关键中断向量入口（`INTB = 0xFFE00030`）

| build | 64 (RTC IRQ0) | 138 / 139 (`TPU2`) | 144 (`TPU1`) | 164 (`TPU5`) |
| --- | --- | --- | --- | --- |
| `122` | `FFECA49D` | `FFE9EE4F` | `FFEA49E3` | `FFE01C14` |
| `123` | `FFECA606` | `FFE9EFAA` | `FFEA4B3E` | `FFE01C14` |
| `125` | `FFECAB73` | `FFE9F370` | `FFEA4F35` | `FFE01C14` |
| `126` / `127` | `FFECABDB` | `FFE9F3A3` | `FFEA4F70` | `FFE01C14` |

### 2.2 中断面板命名依据（1.27）

原厂组件、根目录 EEPROM、无 SD 卡，空闲启动到 6500 ticks。按面板条件取使能、挂起或已投递的并集，得到 16 项，其中 V63、V139 在采样时未使能。复现并核对入口及外设地址：

```sh
uv run --locked --isolated --python pypy3.11 python - <<'PY'
from tools.analysis.probe_hw import create_session
s = create_session("127", "build/tests/fixtures/eeprom.bin", 6500)
i, read = s.icu, s.mem.read_u32
for v in range(256):
    if i.is_enabled(v) or i.is_pending(v) or i.delivered[v]:
        print(v, i.is_enabled(v), i.delivered[v], hex(read(0xffe00030 + 4*v)))
for a in (0x9704, 0x9728, 0x974c):
    print(hex(a), hex(read(read(a))))
print(hex(read(0x981c)))
PY
```

- V58/60/62 分别传入上述三个描述符，公共入口 `0xFFECC638` 读取基址 +5，基址依次为 `0x8A000/20/40`，对应 SCI0/1/2 接收。模型将 SCI1 接到 DSP，SCI2 接到 GPS，V63 为 GPS 发送。
- V86 在 `0xFFE84242` 读取 SCI6 的 `0x8A0C5`，V87 在 `0xFFE841DE` 操作发送中断使能位。SCI0、SCI6 的外接设备及 V67 的信号来源待核对原理图。
- V94 经 `0xFFEADE24` 调用 `0xFFF7A51D`，从 `0x981C` 取 USB 基址 `0xD0400`，访问 +0x40 和 +0x30。V110 在 `0xFFFFEEBA` 逐位检查 `0x87630`，按 [GROUPBL0 组中断](https://www.renesas.com/en/document/apn/rx-family-sci-module-using-firmware-integration-technology#page=11) 标记。两者本次投递均为零，未验证实际事件。
- 定时器见上表。V144 和 V164 分别投递 6487、15793 次，不能把 V164 次数当作毫秒数。

## 3. GPIO 与 Sub-CPU 握手 / 延迟函数核对

- **GPIO 端口布局（`0x0008C000..0x0008C0FF`）**：`PDR`（`+0x00`）、`PODR`（`+0x20`）、`PIDR`（`+0x40`）、`PMR`（`+0x60`）、`ODR0/1`（`+0x80`）、`PCR`（`+0xC0`）、`DSCR`（`+0xE0`）。其中 `PORT3=3`（`PIDR=0x8C043`）、`PORT6=6`（`PODR=0x8C026`）、`PORTG=16`（`PIDR=0x8C050`）。
- **Sub-CPU 握手双分支**（`1.22` `0xFFE96DFF` / `0xFFE81B02`，`1.27` `0xFFE97353` / `0xFFE81E85`）：
  - `REQ`：`PORT6.PODR.bit7`（低有效）；`ACK`：`PORTG.PIDR.bit1`（空闲高、应答低）；`CLK`：`PORT6.PODR.bit4`；`DATA(TX)`：`PORT6.PODR.bit6`。
  - 超时辅助函数 `0xFFE81B02`/`0xFFE81E85` 在关中断下计算 `TPU2.TGRA = TPU2.TCNT + R1` 并清除 `ICU.IR[138]`（不重置 `TCNT`）。
  - **不应答分支**：`TPU2` 匹配 `TGRA` 后置位 `ICU.IR[138]=1`，固件退出轮询循环 `0xFFE96E41..0xFFE96E4B`，拉高 `REQ`/`DATA` 并返回 `R1=1`。
  - **按时应答分支**：`PORTG.PIDR.bit1` 在超时前拉低，固件在 `ICU.IR[138]==0` 状态下退出等待循环，立即经 `PORT6.bit4/bit6` 输出同步串行时钟与数据位流。
- **电源键与 `PORT3` 扫描顺序**：`1.27` 冷启动在 step `34,128`（`0xFFEB7189`）读取 `PORT3.PIDR.bit1`，早于首次 Sub-CPU 握手（step `64,008`）；`GpioController` 默认将 `PORT3` 与 `PORTG` 上拉为 `0xFF`。
- **VFO 主循环 GPIO / IRQ 轮询（`1.27`）**：主循环仅轮询 `PORT3`（`0xFFEBB2D9` 读 bit5=`SQL/MONI` 与 bit1=`POWER` 写入 `0x4BE1E`；`0xFFEAF724` 读 bit1 写入 `0x4BD59`；`0xFFED98D8` 读 bit4=`DSP REQ`）、`PORT4`（`0xFFEC7BD1` / `0xFFEC822B`）与 `PORTG`（Sub-CPU）；`ICU.IER[8]` 使能了 `IRQ3`（向量 `67`，`0xFFECAC27`，`IPR=3`）。
- **延迟函数移除**：`0xFFEB6CF4`（`delay_ms`，冷启动调用 17 次共 ~340 ms）与 `0xFFEB6D94`（`CMTW0.CMWCNT` 比较）均已移除函数 Hook，由真实 `TPU1` 与 `CMTW0` 原生推进。

## 4. 模拟器内部实现与验证

- **`SystemController`（`emu/hardware/onchip/system.py`）**：维护 `PRCR` 写保护密钥、`OSCOVFSR` 动态稳定标志（随 `MOSCCR`/`PLLCR2` 实时更新）、`SYSCR0`/`SYSCR1`、`MSTPCR*` 及 `SWRR` 软件复位（`0xA501`）。
- **`Icu`（`emu/hardware/onchip/icu.py`）**：读 `IR[n]` 前触发 `before_ir_read` 同步定时器；`deliver_to(cpu)` 优先将匹配向量交给已注册的 DMA 通道，未消费再按 `IPL > cpu.ipl` 且 `PSW.I == 1` 仲裁交付 CPU。
- **`TimerUnit`（`emu/hardware/onchip/timers.py`）**：基于 `cpu.steps` 与 `PCLKB = 60 MHz` 推进 `CMT`/`TPU`/`CMTW0`，保护 `TPU.TGRA = TCNT + 1` 防回绕，并通过 `next_event_steps()` 为调度循环提供精确唤醒期限。
- **`GpioController`（`emu/hardware/onchip/gpio.py`）**：由 `PDR`/`PODR`/`ODR`/`default_pull` 与外部设备驱动 `ext_mask`/`ext_drive` 合成 `PIDR` 线电平，并通过 `watch(port, pin, cb)` 驱动全部 Bit-Bang 外设。

关联测试：`tests/emu/hardware/onchip/test_onchip.py`、`tests/emu/core/test_memory_bus.py`：

```sh
uv run --locked python -m unittest tests/emu/hardware/onchip/test_onchip.py -v
```

## TMR0/1 与电源采样

1.27 在 `0xFFEC7107` 初始化 `0x88200` 的级联计数器。TCR 为 48/48，TCCR 为 18/0D（十六进制），PCLK 除以 1024，TCORA 为 `0x16E2`。约每 100 ms 触发向量 146，`0xFFEC7191` 递增 `0x4BE65`。模型覆盖该级联比较 A 模式。快照保存寄存器和分频余量。参见[电压刷新复现](subcpu.md#5-运行中切换电源固件-127)。
