# 从 HLE 壳迁移到硬件级虚拟机：外设建模改造方案

> **历史方案，已归档。** 下文的“当前”、故障现象、阶段目标和启动参数均指迁移期间的环境。现行入口见[运行目录](../hardware/storage.md)，五版冷启动结果见[启动验证](../hardware/hardware-boot.md)，各设备仍待验证的行为见[外设审计](../hardware/peripheral-audit.md)。复查旧问题时仍需记录镜像、输入时序和 MMIO 轨迹，分开核对模拟器回归与实机时序。

**审核结论：先补可观测性和事件调度，再逐项移除 Hook。** 当前最容易造成误判的是双地址轮询漏报、CPU 批处理吞掉显示写入、超时被当作通信成功，以及 EEPROM 高位地址丢失。首个里程碑选用 1.22 握手的成功与超时两条路径，完整待机界面留到依赖外设就绪后验收。

## 1. 现状与多版本基线

当前模拟器运行 `build/127`（固件 `1.27-000`，RX `V4.01`）可正常进入 UI，运行 `build/122`（固件 `1.22-000`，RX `V3.55`）后无画面且无报错日志。

`build/122` 卡死在 Sub-CPU 通讯函数 `0xFFE96DFF`（对应 `1.27` 的 `0xFFE97353`）的轮询循环 `0xFFE96E41..0xFFE96E4B`：

- `R11 = 0x0008C050`（`PORTG.PIDR`，GPIO 输入口，bit1 为 Sub-CPU 握手应答线）；
- `R12 = 0x0008708A`（`ICU.IR[138]`，TPU2 比较匹配 A 超时中断标志）；
- `R13 = 0x0008C026`（`PORT6.PODR`，GPIO 输出口，bit7 为主机 REQ 信号，bit4/bit6 为时钟与数据线）。

固件等待 `PORTG.PIDR.bit1 == 1` 后拉低 `PORT6.PODR.bit7` 发起事务，调用 `0xFFE81B02`（`1.27` 为 `0xFFE81E85`）设置 `TPU2.TGRA`（`0x00088138`）并清零 `ICU.IR[138]`，随后轮询 `PORTG.PIDR.bit1 == 0` 或 `ICU.IR[138].bit0 == 1`。当前 `emu/ui_server.py` 将 `0x0008C050` 恒返回 `0xFF` 且未建模 TPU2/ICU，导致循环无法退出。

### 1.1 五版本固件基线对比（`1.22` / `1.23` / `1.25` / `1.26` / `1.27`）

| 维度 | `1.22` | `1.23` | `1.25` | `1.26` | `1.27` |
| --- | --- | --- | --- | --- | --- |
| RX 主控版本 (`component1.bin`) | `3.55` | `3.61` | `3.81` | `3.91` | `4.01` |
| 复位入口 / 启动 60,000 步后 `INTB` | `0xFFFFE281` / `0xFFE00030` | 同左 | 同左 | 同左 | 同左 |
| Sub-CPU (`component2.bin`) | `3.02-E00` (`c405174d56`) | 完全一致 | 完全一致 | 完全一致 | 完全一致 |
| 外部 NOR (`component4.bin`) | `ab2e0c1535` | 完全一致 | 完全一致 | 完全一致 | 完全一致 |
| DSP (`component3.bin`) | `3.41-000` (`26c3e98d08`) | `3.41-000` (`26c3e98d08`) | `3.51-000` (`abbdb6c76a`) | `3.61-000` (`f082883682`) | `3.61-000` (`f082883682`) |
| 帧缓冲 `0x0000B8DC` 大端字面量次数 | 0 | 0 | 0 | 13 | 13 |
| LCD 外设口 `0x06000000` 大端字面量次数 | 209 | 224 | 209 | 211 | 211 |
| `SYSTEM` (`0x8003C` / `0x80006`) 大端字面量次数 | 3 / 3 | 3 / 4 | 3 / 3 | 3 / 3 | 3 / 3 |

统计口径为原始 `component1.bin` 的 `rom.count(addr.to_bytes(4, "big"))`，包含数据区，漏掉拆分立即数和寄存器间接寻址。不能据此推断实际访问次数或帧缓冲位置。括号内哈希为 SHA-256 前 10 位，另已逐字节比较五版的 component2 和 component4。

五版本共性与差异特征：

- **共用硬件模型的工作假设**：`PORT1`/`PORT3`/`PORT6`/`PORTG`、`ICU`（`IR[64]`/`IR[138]`/`IR[139]`）、`TPU2`、`CMT1`、`SSI`、`DMAC4`、`DMRSR0` 及并行 LCD 口 `0x06000000` 按同一板级映射实现，逐版记录访问宽度、配置值和顺序验证；
- **Sub-CPU 与外部 NOR 镜像全版本一致**：`component2.bin` 与 `component4.bin` 在 5 个版本中逐字节相同，优先共用从设备，仍须验证各主控发出的命令与版本编码；
- **DSP 版本随固件变化且做精确比对**：主控通过 8 字节精确 `memcmp` 校验 DSP 版本串（`1.22`/`1.23` 校验 `3.41-000`，`1.25` 校验 `3.51-000`，`1.26`/`1.27` 校验 `3.61-000`），该版本串以 16-bit 大端字符形式存在于对应 `component3.bin` 中；
- **RAM 布局与函数地址跨版本漂移**：`FB_BASE = 0x0000B8DC` 在 `1.26`/`1.27` 有字面量命中，`emu/ui_server.py`、`emu/hardware/board/rtc.py`、`emu/hardware/board/audio.py` 中的 20 个函数 Hook 与 RAM 硬编码均绑定 `1.27` 布局；
- **系统时钟初始化待验证**：比较解锁、配置、稳定标志轮询和模块使能轨迹，确认是否存在版本分支。

### 1.2 可复核的启动快照

在仓库根目录使用现有 HLE 会话、同一份 ICF 和各版配套镜像。以下是构造会话后的向量表读数（十六进制），只证明入口地址。尤其 138 与 139 共用入口，不能由此认定固件启用两个 ISR。IPL 应从运行期 IPR 配置和 PSW 取证。当前 `RxCpu.intb` 构造值为 0，表中记录的是固件执行后的值。

| build | 64 | 138 / 139 | 144 | 164 |
| --- | --- | --- | --- | --- |
| 122 | FFECA49D | FFE9EE4F | FFEA49E3 | FFE01C14 |
| 123 | FFECA606 | FFE9EFAA | FFEA4B3E | FFE01C14 |
| 125 | FFECAB73 | FFE9F370 | FFEA4F35 | FFE01C14 |
| 126 / 127 | FFECABDB | FFE9F3A3 | FFEA4F70 | FFE01C14 |

```python
from pathlib import Path
from emu.utils.icf import parse_icf
from emu.runtime.session import EmuSession

image = parse_icf(Path("52_JPN_250909.icf").read_text(encoding="ascii"))
for version in (122, 123, 125, 126, 127):
    root = Path("build") / str(version)
    session = EmuSession((root / "component1.bin").read_bytes(),
                         (root / "component4.bin").read_bytes(), eeprom=image)
    cpu = session.cpu
    print(version, hex(cpu.intb), [hex(session.mem.read_u32(cpu.intb + 4 * n))
                                  for n in (64, 138, 139, 144, 164)])
    if version == 122:
        for _ in range(6):
            session._advance_ticks(100)
            print(session.ticks, hex(cpu.pc), list(map(hex, cpu.r[11:14])))
```

1.22 在 400 / 500 / 600 ms 分别采到 `FFE96E4B / FFE96E41 / FFE96E4B`，R11–R13 与第 1 节一致。此处 ms 是旧调度器的会话时间。迁移后按总线事务定位同一场景，避免依赖固定采样时刻。

## 2. 目标与原则

- **目标**：同一套硬件模型直接启动 `build/122`、`build/123`、`build/125`、`build/126`、`build/127` 及汉化固件，均能进入待机 UI、响应按键与旋钮、输出画面与音频。
- **原则**：
  1. 消除 `emu/ui_server.py`、`emu/hardware/board/rtc.py`、`emu/hardware/board/audio.py` 中的外设函数 Hook 与固件 RAM 地址硬编码；
  2. 按固件真实访问的硬件总线建模：Sub-CPU、EEPROM、外部 RTC 优先验证 GPIO Bit-Bang 串行协议，按实际引脚轨迹定案；
  3. 虚拟 DSP 从配套 `component3.bin` 读取真实 DSP 版本信息，与板级主控/DSP 配套关系一致；
  4. 先在 `MemoryBus` 建立未实现 MMIO 统计、高频轮询检测与访问 PC 记录，再按阶段替换各外设；
  5. 每个阶段在全版本集合（`1.22` / `1.23` / `1.25` / `1.26` / `1.27`）上回归验证。

> `emu/ui_server.py` 中的 Trap 日志与 `_check_stall` 当前用于过渡观察，`tests/test_emu_rx.py` 引用的 `firmware_warning` 尚未在 `ui_server.py` 中定义；Phase 0 先统一诊断接口，最终收敛为总线级诊断。

## 3. 版本绑定点盘点

以下地址与桩行为来自现有代码。表中芯片型号、信号含义、线上帧格式及桩函数用途是待验证解释。删除前需保存调用点、寄存器读写序列及对应的成功和失败分支。

### 3.1 函数级 Hook（共 20 个）

| 归属模块 | 位置与地址（1.27） | 对应硬件行为 | 改造方向 |
| --- | --- | --- | --- |
| Sub-CPU 通讯 | `ui_server.py`: `0xFFE97353`, `0xFFE96F28` | `PORT6.PODR` (`0x8C026` bit4/6/7) + `PORTG.PIDR` (`0x8C050` bit1) GPIO Bit-Bang 同步串行 + `TPU2`/`ICU.IR[138]` 超时；4 档时钟延时由 RAM 标志选择 | 建模 GPIO 端口状态机 + Sub-CPU 从设备（应答 53B 状态帧、频段字、编码器计数）+ TPU2/ICU 超时 |
| EEPROM (I2C) | `ui_server.py`: `0xFFF01A80`, `0xFFF019ED` | 24xx 系列 I2C EEPROM（器件地址 `0xA0`/`0xA1`，64B 页边界 `TST #0x3F`），经 `PORT1.PODR`/`PDR` (`0x8C021`/`0x8C001`) GPIO Bit-Bang I2C 驱动 | 建模 GPIO 方向/开漏状态 + 24xx I2C EEPROM 从设备，后端接入 `self.eeprom` 及文件写回 |
| 外部 RTC | `rtc.py`: `0xFFF062ED`, `0xFFF06318`, `0xFFF0660A`, `0xFFF06685` | 经 GPIO Bit-Bang 串行访问外部 RTC 芯片 + `ICU.IR[64]` (`0x87040`, IRQ0) 1 Hz 秒中断 | 建模外部 RTC 串行从设备，保留 `ICU.IR[64]` 1 Hz 触发，删除 4 个 Hook 及 `CACHE = 0x4F1DA` |
| 按键矩阵与侧键 | `ui_server.py`: `0xFFEBB695`, `0xFFEBB2D9` | `0xFFEBB2D9` 读 `PORT3.PIDR` (`0x8C043` bit5=SQL/MONI, bit1=POWER，低有效)；`0xFFEBB695` 扫描按键矩阵行/列 GPIO 及门控信号 | 建模按键矩阵 GPIO 行/列与 `PORT3.PIDR`；PTT 走 Sub-CPU 状态帧第 51 字节（从 0 计）bit0 |
| ADC / 门控状态 | `ui_server.py`: `0xFFE97095`, `0xFFE9755C`, `0xFFE975CA` | 读写 `0x44E82..0x44E85` 同一套 ADC 与门控状态结构体 | 溯源写入 `0x44E82..0x44E85` 的底层硬件寄存器（ADC / GPIO / Sub-CPU）并建模对应外设 |
| DSP 版本与状态 | `ui_server.py`: `0xFFEAD7C2` | 在 8 字节精确 `memcmp` 前写入版本串（`1.22`/`1.23`: `3.41-000`；`1.25`: `3.51-000`；`1.26`/`1.27`: `3.61-000`） | 追踪 DSP 通讯总线，由虚拟 DSP 从设备应答从 `component3.bin` 解析的版本串 |
| 软件延时 / 超时辅助 | `ui_server.py`: `0xFFEB6CF4`, `0xFFEB6D94` | `0xFFEB6CF4` 为基于 1 ms tick 计数器 `[0x44F5A]` 的软件延时循环；`0xFFEB6D94` 为超时比较辅助函数 | CMT/TPU/RTOS tick 正常推进后直接移除 |
| 其余桩函数 | `ui_server.py`: `0x0007D348`（RAM 驻留代码）, `0xFFE6D40A`, `0xFFE8F346`, `0xFFEB6DF7` | 对应外部 Flash/写保护、锁键标志（`0x442F6.bit5`）、初始化错误状态清除 | 反汇编调用链确认底层 MMIO 触发源，用硬件状态机替代后删除 Hook |

### 3.2 非 Hook 形式的 1.27 地址硬编码

| 文件 | 硬编码内容 | 跨版本影响 | 改造方向 |
| --- | --- | --- | --- |
| `emu/ui_server.py` | `FB_BASE = 0x0000B8DC` | `1.22`/`1.23`/`1.25` 未确认源地址，可能读错画面 | 前置建模 `0x06000000` 并行 LCD 控制器，从 LCD GRAM 抓帧 |
| `emu/ui_server.py` | `MESSAGE_ID = 0x3F4BC`, `MESSAGE_ELAPSED = 0x44FD8` (`_set_key`) | `1.22`–`1.26` 按 BACK 误改无关 RAM | 删除该直写逻辑，由固件原生按键流程处理弹窗关闭 |
| `emu/ui_server.py` | `_set_key` 写 `0x4BE0C`；`_apply_encoder` 写 `0x4B21A + 48 + idx` 与 `0x4BE0C` | 低版本破坏无关 RAM 且旋钮无效 | 旋钮步进写入 Sub-CPU 虚拟从设备状态帧；`0x4BE0C` 由固件自身维护 |
| `emu/ui_server.py` | 常量 MMIO 桩：`0x8003C`, `0x80006`, `0xD0048`, `0x8C043`, `0x8C050` | `0x8C050=0xFF` 导致 Sub-CPU 握手死锁 | 迁入 SYSTEM / CLOCK / GPIO 外设模型 |
| `emu/ui_server.py` | `InterruptSource(164, 1)` / `InterruptSource(144, 2)` | 需确认 5 个版本中断向量号一致 | 核对全版本向量表，由 ICU + CMT/TPU 统一触发中断 |
| `emu/hardware/board/audio.py` | `TONE_STATE = 0x0004F13C` | 低版本蜂鸣器无法发声或状态异常 | 改为基于 CMT1 启动与 DMAC0/DAC 通道状态的纯硬件判断 |
| `emu/core/cpu.py` | 4 处固定 PC 快路径（`0xFFED7EEC`、`0xFFE8A56F`、`0xFFF14222`、`0xFFF8BB0E`） | 即使指令匹配也可能跳过设备访问和事件 | Phase 0 建立禁用开关，最终删除固定 PC 分派或改为与地址无关的识别 |

## 4. 目标架构

```
固件机器码 (LLE: 1.22 / 1.23 / 1.25 / 1.26 / 1.27 / 汉化版)
      │
      ▼
RX CPU Core ──► MemoryBus（区间路由、大端子字访问、访问 PC 诊断）
                    ├── RAM / High RAM / ExtRAM / ExtFlash / ROM
                    ├── DISPLAY_IO (0x06000000..0x0601FFFF) ──► LCD 控制器 + 虚拟 GRAM (320×280)
                    └── MMIO (0x00080000..0x000FFFFF) ──► 外设管理器（按模块注册区间）
                            ├─ SYSTEM / CLOCK (0x80000..)
                            ├─ ICU 中断控制器 (0x87000..0x875FF)
                            ├─ CMT / TPU 定时器 (0x88000..0x881FF)
                            ├─ GPIO 端口矩阵 (0x8C000..0x8C0FF)
                            │    ├─ Bit-Bang 从设备：Sub-CPU（3.02-E00 状态帧 / 编码器）
                            │    ├─ Bit-Bang 从设备：24xx I2C EEPROM
                            │    ├─ Bit-Bang 从设备：外部 RTC
                            │    └─ 物理输入：按键矩阵 + 侧键（含自动上电脉冲）
                            ├─ ADC / DSP 接口（加载配套 component3.bin 版本）
                            └─ SSI + DMAC + DAC 音频（复用 AudioSink，移除 TONE_STATE）
```

### 4.1 关键设计约束

1. **MemoryBus 能力**：
   - 抽取 `audio.py` 的 `_bind()` 为总线通用大端子字寄存器绑定接口，统一支持 `read_u8`/`u16`/`u32` 与位操作指令 `BSET`/`BCLR`/`BTST`；
   - `DISPLAY_IO_BASE`（`0x06000000`）支持设备读写回调，挂载 LCD 控制器；
   - 总线记录当前访问 `pc`（可在未命中/轮询统计路径按需读取），输出精确的未实现 MMIO 与轮询诊断。
2. **Bit-Bang 时序与性能**：
   - Sub-CPU / EEPROM / RTC 的 GPIO Bit-Bang 协议状态机按边沿触发（监听 CLK/SCL 边沿与 SDA/DATA 电平），以虚拟时间约束应答和超时，逐档验证采样边沿；
   - Phase 3 完成后实测 PyPy 下的帧率与冷启动耗时，确认无明显性能回退。
3. **DSP 镜像配套加载**：
   - CLI 与 `EmuSession` 支持 `--dsp <component3.bin>` 参数；未显式指定时，自动检测 `--rom` 同目录下的 `component3.bin`，按 16-bit 大端字节提取真实 DSP 版本串（`3.xx-000`）供虚拟 DSP 应答。
4. **HookManager 职责**：
   - 仅用于调试断点与单元测试，退出外设模拟路径。

### 4.2 总线、CPU 与时间的接口契约

- **单一寄存器归属**。注册时校验整个访问区间、方向、宽度与对齐，重叠绑定报错。现有 `AudioSink` 已绑定 CMSTR0、CMT1、DMRSR0，`CalendarClock` 已绑定 IR[64]。迁移时把存储和写副作用交给对应 CMT、路由模块和 ICU，音频订阅事件、RTC 提交请求。一个比较事件只能推进一次 DMA。
- **一次访问一次副作用**。用大端字节掩码提交写入，禁止为合并部分写隐式调用有清除副作用的读回调。测试高低字节、只读位、写零清除、跨界、位操作及读清标志。`read_bytes/write_bytes` 对设备当前回退到逐字节，不能直接用于要求半字写的 LCD。保留普通 RAM 和取指快路径。区分未映射、已映射未实现、非法宽度，兼容模式记录并按约定返回，独立的严格设备模式报错。
- **可观测的执行**。`RxCpu.run` 在指令开始时保存 PC，DMA 和调试器访问另记来源。Phase 0 关闭 `_batch_poll`（只查旧字典）和 `_batch_display_blit`（只更新 CPU 状态，省略对 `0x0601FFFE` 的写）。所有批处理均受下一事件、断点和步数预算限制。恢复优化前对比逐条执行与分批执行的寄存器、标志、步数、设备访问顺序及 GRAM，覆盖半行截断。
- **统一虚拟时间**。初期沿用 10,000 步/ms 的近似比例，记录分频余数，明确不保证周期精确。复位的 60,000 步也推进设备时间，明确会话 tick 零点和电源脉冲相对时刻。每次执行到最近事件或调用预算边界，MMIO 重设计时器后立即重算期限。到期先锁存设备状态，再仲裁中断，最后执行下一条指令。WAIT 时推进到事件或预算终点，断点和 Trap 冻结时间。替换旧的 70/30 时间片后停用重复注入及重复的音频推进。
- **中断与轮询分离**。逐源确认模块启停、分频、比较后清零、溢出、外设请求使能及 IR 清除规则。请求锁存后即使 CPU 屏蔽也可查询，投递再检查 IER、IPR、PSW.I 和 IPL。测试屏蔽后恢复、重复匹配合并、同刻多源优先级、RTE 和 WAIT 唤醒。不得将向量号直接当作 IPR 下标或将 144/164 预设为某个定时器。
- **有界诊断**。按（指令 PC、地址、宽度、方向）汇总次数、首末时间和最后值，滑动窗口同时覆盖已绑定常量桩和未绑定地址。首版可用 10 ms 内同组合 ≥256 次且读值不变作为候选，连续两窗且无事务进展才告警，同一现场限频。保存最近 64 条访问、当前 IR/屏蔽状态和下一期限。用交替读取 `0x8C050/0x8708A` 验证命中，用正常 GPIO 翻转、短等待、持续刷屏验证无误报。保留 `_check_stall` 检出纯 RAM 循环。

### 4.3 外设取证与异常测试

| 对象 | 实施前须确认 | 最小验收 |
| --- | --- | --- |
| GPIO / Sub-CPU | 区分输出锁存、方向、上拉、外部驱动与实际线电平，方向切换也可产生边沿。记录 REQ、ACK、采样沿、位序、收发切换及帧边界。现桩在 RAM 中写两字节头和 53 字节载荷，长度填 55，线上长度与校验仍待证实 | 正常应答先于超时，固件接收并解析版本和编码器。断开从机时由真实计数器触发超时，重试时清除旧事件。覆盖中途撤销、迟到 ACK 和编码器 255↔0 回绕 |
| EEPROM | `emu/utils/icf.py` 定义容量 `0x40000`，16 位偏移仅能覆盖四分之一。跟踪四个 64 KiB 区间的控制字、片选或额外地址字节。`0xA0/0xA1` 是含读写位的候选控制字，`0x3F` 掩码只证明驱动分块线索 | 在四个区间同偏移写不同值并重读，覆盖 `0xFFFF/0x10000`、末地址、页尾、重复起始、末字节 NACK、写忙轮询和复位中断写。未确认映射时拒绝持久化，禁止截断高位 |
| RTC / 复位 | 确认串行协议、BCD 位掩码、读快照和秒信号。注入固定初始日期供回归，生产默认沿用本地时间 | 跨分钟、午夜、闰日、校时与 IRQ 清除。软复位保留 RTC 和已提交 EEPROM，清空在途事务、旧事件、输入队列和帧缓存 |
| LCD | 跟踪 `0x06000000..0x0601FFFF` 的实际命令、数据宽度、方向、颜色顺序和窗口端点。先用合成轨迹验证，再回放固件初始化 | 四角异色、单像素、换行、窗口重设、复位和不完整传输。raw 保持 179,200 字节大端 RGB565，PNG、状态摘要及流输出读取同一代快照 |
| DSP / NOR | 五份 DSP 镜像均长 `0x40000`，在文件偏移 `0x10020` 和 `0x3FFEE` 各有一份 16 字节版本字段。对当前格式解码两处并核对一致。区分映射只读的 component4 和 `0x7D348` 桩涉及的未知设备 | 显式路径优先，自动发现只在 CLI 完成，向预热和正式会话传入相同字节。缺失、截断、字段冲突给出诊断。有效但错配的镜像返回自身版本，观察固件错误路径，禁止按主控版本补值 |
| 音频 / 输入 | 区分 SSI 环形 DMA 与蜂鸣器触发链，验证 CMT1 到实际输出的路由。电源脉冲与人工输入分别排队 | 固定虚拟时长检查样本数、非静音、停止后静音、DMA 回绕和欠载。覆盖按住、释放、快速连转及启动期间人工按键 |

**持久化边界**：`--icf` 只生成内存副本，`--eeprom` 仅在确认写事务完成后写回实际修改区间。短文件扩展以 `0xFF` 补洞，写失败对外报错并保留待写状态。现有 `0x3F943` 自动修正属于镜像初始化策略，移到显式的用户模式镜像准备步骤，原始 BIN 保留真实值。测试用临时副本，重建会话验证，检查预热、读取和失败事务均未修改源文件。

## 5. 分阶段实施路线

**迁移方式**：保留冻结的 1.27 HLE 对照会话，硬件会话默认不挂固定地址桩。过渡期只在已核验的对照镜像上逐组切换，每个外设只允许一个实现生效。五版每阶段都跑，记录最远完成的事务、首个阻塞点和对应轨迹。已通过的里程碑不得退化，最终阶段不允许跳过。若缺少启动依赖，先用设备回放测试，不能把回放计为整机通过。

### Phase 0：总线基础设施与诊断

- 处理已复现的 `DiagnosticsTests.test_firmware_version_warning_only_for_non_127` 导入失败。将旧版警告限制在过渡 HLE 路径，硬件模式测试改查镜像完整性与实际设备诊断，Phase 5 删除固定版本判断；
- 升级 `MemoryBus`：提供大端寄存器/区间注册接口、`DISPLAY_IO` 设备回调、未实现 MMIO 访问统计（地址、读写次数、首次/最近访问 PC、连续同址读计数）；
- 增加总线级高频轮询告警：`[MMIO-POLL] addr=0x... pc=0x... count=...`；
- 核对 5 个版本（`1.22`–`1.27`）的中断向量表（重点确认向量 144 / 164 / 64 / 138 / 139 及 IPL）。

### Phase 1：片内基础外设（ICU + TPU/CMT + GPIO 框架）

- 建模 **ICU**（`0x00087000..`）：支持 `IR[n]` 读写清零、`IER` 使能、`IPR` 优先级，替代 `0x87040` 硬编码与固定 `InterruptSource`；
- 建模 **TPU2**（`0x00088138` 为 TGRA 候选地址）与 **CMT**：按分频推进各自计数器。TPU2 匹配 `TGRA`/`TGRB` 时置位 `ICU.IR[138]`/`IR[139]`；
- 建模 **GPIO**（`0x0008C000..`）：支持 `PDR`/`PODR`/`PIDR` 及按引脚挂载外部信号回调；
- 建模 **SYSTEM** 模块：按寄存器语义实现 `0x8003C`、`0x80006`、`0xD0048` 的实际归属及语义（尤其 `0xD0048` 待查），兼容各版初始化序列；
- 验证：移除 `0xFFEB6CF4`、`0xFFEB6D94` 后，`1.27` 正常推进。

**Phase 1 退出条件**：提前实施 Phase 3 的最小握手测试夹具，分别模拟不应答和按时应答。前者验证 IR[138] 置位及固件超时分支，后者验证进入传输且无残留超时。夹具仅用于测试。若电源键扫描先于目标事务，提前实现 Phase 4 的电源键引脚。

### Phase 2：并行 LCD 控制器建模

- 反汇编 `1.22`–`1.27` 对 `0x06000000` 区间的访问，确认命令/数据口偏移（RS 地址线）与开窗/写 GRAM 命令；
- 实现 `LcdController`：维护 320×280 RGB565 虚拟 GRAM，解析窗口坐标与像素写入；
- `ui_server.py` 的 `frame_raw()`、`render_png()`、`state_dict()` 切换为从 `LcdController` 抓帧，删除 `FB_BASE = 0x0000B8DC`；
- 验证：`1.27` 在整帧传输完成、源缓冲稳定且方向与颜色归一化后逐像素比较。局部更新只比窗口内像素，并检查窗口外 GRAM 保持不变。

### Phase 3：GPIO Bit-Bang 外设（Sub-CPU、EEPROM、RTC）

1. **Sub-CPU 从设备**：
   - 反汇编确认 `PORT6`/`PORTG` 全部握手与收发引脚（REQ/ACK/CLK/MOSI/MISO）；
   - 实现协议状态机，应答 53 字节状态帧（`302E00` 版本、频段字、动态编码器计数）；
   - 删除 `0xFFE97353`、`0xFFE96F28` Hook，以及 `_apply_encoder` 对 `0x4B21A+48`、`0x4BE0C` 的直写。
2. **24xx I2C EEPROM 从设备**：
   - 反汇编确认 `PORT1` SDA/SCL 引脚编号与开漏切换顺序；
   - 确认高位地址编码后实现 I2C 解码（START / 重复 START / STOP / 控制字 / 偏移 / 页写与顺序读 / ACK 与 NACK），后端读写 `self.eeprom` 并同步 `--eeprom` 文件；
   - 删除 `0xFFF01A80`、`0xFFF019ED` Hook。
3. **外部 RTC 从设备**：
   - 反汇编确认 `0xFFF062ED` / `0xFFF06318` / `0xFFF0660A` / `0xFFF06685` 底层引脚与协议，实现基于 `ticks` 的 BCD 寄存器读写；
   - 删除 `emu/hardware/board/rtc.py` 全部 4 个 Hook 及 `CACHE = 0x4F1DA`。

### Phase 4：按键矩阵、ADC、DSP 与音频

- **按键与侧键**：建模 `PORT3.PIDR`（`0x8C043`）及按键矩阵扫描引脚，`KEY_MATRIX` 改为物理引脚映射，冷启动不注入按键；删除 `0xFFEBB695`、`0xFFEBB2D9`、`0xFFE6D40A` 及 `_set_key` 对 `MESSAGE_ID`/`0x4BE0C` 的直写；
- **ADC 与门控**：反汇编并建模底层寄存器，删除 `0xFFE97095`、`0xFFE9755C`、`0xFFE975CA`；
- **DSP 与剩余桩**：确认 `0xFFEAD7C2`、`0x0007D348`、`0xFFE8F346`、`0xFFEB6DF7` 的底层寄存器交互；接入 `--dsp component3.bin` 版本解析，补齐对应外设模型后删除 Hook；
- **音频**：改造 `emu/hardware/board/audio.py`，基于 CMT1 / DMAC0 / DAC 寄存器状态控制蜂鸣器，移除 `TONE_STATE = 0x0004F13C`。

### Phase 5：全版本回归与清理

本轮使用已运行的 `52_eeprom.bin` 和五版原厂组件。具体接线、验证范围及模型限制见 [Phase 5 取证](../hardware/hardware-boot.md)。

- 新增 5 版本自动化回归测试（`build/122`、`build/123`、`build/125`、`build/126`、`build/127`）：
  - 全版本冷启动至待机界面，LCD 虚拟 GRAM 非空、无 DSP/NOR 版本错误弹窗、无未建模 MMIO 轮询告警；
  - 按键（MENU / UP / DOWN / ENT / BACK）与旋钮（DIAL / VOL）可驱动画面变化；
  - EEPROM 读写与重启持久化通过；
- 静态约束：`emu/` 生产代码零 `hooks.register(...)` 调用、零固件私有 RAM/ROM 地址依赖（保留硬件地址和复位向量）；
- 跑通全量测试并补充外设单元测试（I2C EEPROM、GPIO Bit-Bang、LCD GRAM、ICU/TPU、DSP 版本解析）。

### 5.1 回归执行与失败判据

- 单测用合成镜像和可控时钟，集成矩阵为五版原始镜像加现有汉化镜像（记录母版和哈希）。本地缺镜像列出缺项，发布验收缺任一必测项即未通过。运行 `python -m unittest discover -s tests` 并单列整机矩阵结果。
- 固定 ICF、RTC 起点和输入脚本。首轮以 5,000 ms 虚拟时间作为开机上限，按实测校准。待机要求连续两次间隔 100 ms 的稳定区域匹配已审核参考图，排除时钟等动态区域。MENU 进入菜单、方向键移动选中项、ENT 进入子页、BACK 返回、DIAL 和 VOL 改变相应区域。禁止只用非黑帧或整帧哈希变化判定成功。
- 每例记录镜像哈希、解释器、虚拟时间、步数、帧摘要、音频样本数和未实现访问排行。超时、Trap 或错误弹窗时保存截图与第 4.2 节现场。相同输入按单 tick 和批量推进，比较最终设备状态及事件顺序。
- Phase 0 记录 1.27 基线，Phase 3 和 5 在同机同 PyPy 版本下各跑 5 次，分别报告冷启动墙钟中位数、预热后虚拟/实际时间比及固定 10 秒交互的有效帧率。建议中位启动耗时增加或帧率下降超过 20% 时附热点分析，优化须通过逐条执行对照。

## 6. 验收标准

1. `1.22`、`1.23`、`1.25`、`1.26`、`1.27` 及配套汉化镜像全部通过同一套命令行参数（`--icf` + `--rom` + `--ext`，自动或显式加载配套 `--dsp`）正常开机进入待机 UI，按键、旋钮、音频正常，无版本告警弹窗、停滞告警与未实现 MMIO 轮询；
2. `build/127` 画面、交互、音频、EEPROM 写回与现有测试全部通过；
3. `emu/` 生产路径零函数级外设 Hook、零固件特定 RAM/ROM 地址硬编码；
4. 遇到未建模硬件行为时，总线日志直接输出缺失的 MMIO 地址、读写类型、访问 PC 与轮询次数。

## 7. 风险与对策

- **后续未暴露卡死点**：越过 `0xFFE96E45` 后各版本会继续触发其他未建模外设；同时保留 CPU 异常、WAIT、中断屏蔽和 RAM 自旋诊断，避免将所有停滞归因于 MMIO；
- **Bit-Bang 性能**：GPIO 逐 bit 通信指令量高于跳过函数，采用边沿触发解耦延时长度，并在 Phase 3 后实测 PyPy 帧率与冷启动耗时；
- **跨版本初始化差异**：`1.22`/`1.23` 与 `1.25`+ 可能采用不同的初始化顺序，建模以 RX 手册与 5 版本实际访问轨迹为准；
- **测试耦合清理**：`tests/test_emu_rx.py` 中直接依赖 `1.27` RAM 地址（如 `MESSAGE_ID`、`FB_BASE`）的用例需同步切换为外设状态与 LCD 帧缓冲断言。
