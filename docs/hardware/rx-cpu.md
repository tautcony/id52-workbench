# RX 主控 CPU 与内存总线

对象：`emu/core/cpu.py`（`RxCpu`）、`emu/core/rxops.py`、`emu/core/hooks.py`（`HookManager`）与 `emu/core/memory.py`（`MemoryBus`）。

## 1. RX CPU 核心（`RxCpu` / `rxops`）

### 可选 C 加速模块

启动控制台或首次创建 `RxCpu` 时，`cpu_backend()` 检查同目录的 `_rxcpu.so`。库不存在，或 `_rxcpu.c`、`_onchip.c`、`_onchip.h` 中任一文件比库新时，使用 `CC`（默认 `cc`）编译到同一文件系统的临时目录。通过 `ctypes.CDLL` 加载并绑定 `rx_run_slice` 和 `rx_run_until` 后，才原子替换目标文件。

找不到编译器、编译失败或超时（60 秒）、目录不可写导致构建失败、库加载或符号绑定失败时，本进程使用 Python。构建失败不会加载旧库。启动日志写入标准错误，显示 C 后端是复用还是重新编译，或 Python 回退原因。设置 `ID52_EMU_NO_NATIVE=1` 可跳过检查和编译。

在仓库根目录可独立触发检查并查看结果。

```sh
uv run --locked python -c 'from emu.core.cpu import cpu_backend; print(cpu_backend().description)'
```

后端选择在进程内缓存。更新源码后重启模拟器。若仅修改 Python 侧 ctypes 结构布局或编译选项，需同步更新对应 C 头文件或手动移除旧库以触发构建。启用 C 后端时，诊断等不支持原生执行的路径仍可使用 Python。

### 1.1 架构与字节序模型
- **指令集**：模拟器覆盖 Renesas RXv1 / RXv2 / RXv3；实机 IC1 为 R5F571MLDDBG（RX71M，RXv2）（运行于 Big-Endian 模式 `MDE = 0`）。
- **取指与数据分离**：
  - **数据读写**：`read_u8`/`u16`/`u32` 与 `write_u8`/`u16`/`u32` 均按大端字节序访问总线；
  - **取指令**：主控 ROM 在 Big-Endian 模式下按 32 位字内翻转存放，`MemoryBus` 构造时预生成 `self.code`（`addr ^ 3`），取指令直接读取字交换后的指令流，不经过数据端翻转。
- **寄存器组**：通用寄存器 `R0`（`SP`）–`R15`、`PC`、`PSW`（含 `I` 全局中断使能与 `IPL` 优先级阈值）、`INTB`、`ISP`、`USP`、`EXTB`、`FPSW`、`ACC0`/`ACC1`。

### 1.2 执行、休眠与中断仲裁
- **`WAIT` 指令**：执行 `WAIT` 时置位 `cpu.waiting = True`，`run()` 立即返回 `"waiting"`；外设调度器（`EmuSession._run_steps`）将 `cpu.steps` 直接快进至最近定时器事件，待中断或事件到达时唤醒。
- **中断进入与返回**：`Icu.deliver_to(cpu)` 调用 `cpu.trigger_interrupt(vector, ipl)`，保存 `PC`/`PSW` 至 `ISP` 栈帧、清除 `PSW.I` 并更新 `PSW.IPL`、从 `INTB + 4 * vector` 读取入口跳转；`RTE` 恢复现场。
- **主动让出预算**：`request_reschedule()` 在运行期中断或定时器期限变更时置位 `reschedule_requested`，使 `run()` 提前结束当前步数预算并交还主循环重新计算最近事件。
- **序列匹配快路径**：按指令字节识别循环入口，遇到循环内断点或 Hook 时回退到逐条执行。
  - `_batch_startup_wait`：加速启动期纯 RAM 计数等待循环；
  - `_batch_byte_compare`：加速纯 RAM 字节比较循环（逐字节对齐标志位与剩余步数）。
  - `_batch_display_blit` 和 `_batch_poll` 见下文。可通过 `disabled_fast_paths` 禁用以便逐条对照。
- **`HookManager` 职责边界**：仅用于调试断点与单元测试，生产硬件模式零外设 Hook。

---

## 2. 内存总线与诊断（`MemoryBus`）

### 2.1 地址空间映射

| 区间 | 大小 | 映射对象 | 访问特性 |
| --- | ---: | --- | --- |
| `0x00000000..0x0007FFFF` | 512 KiB | 片内低地址 RAM (`ram_low`) | 读写（大端） |
| `0x00080000..0x000FFFFF` | 512 KiB | 片内外设 MMIO | 寄存器/区间设备回调 |
| `0x00100000..0x0010FFFF` | 64 KiB | IC1 Data Flash | FACI 擦写 |
| `0x007E0000`、`0x007FE000` | 命令口及寄存器 | IC1 FACI | 同步命令子集 |
| `0x00FF0000..0x00FF7FFF` | 32 KiB | 实机保留区 | 模拟器仍允许读写 |
| `0x00FF8000..0x00FFFFFF` | 32 KiB | 片内 ECCRAM | 模拟普通 RAM 读写，未模拟纠错 |
| `0x05000000..0x05FFFFFF` | 16 MiB 窗口 | IC27 IS29GL256 32 MiB | PG4 选页、缓冲编程、扇区擦除 |
| `0x06000000..0x0601FFFF` | 128 KiB | 并行显示接口（DS12 / ST7796S） | 16-bit 写回调 |
| `0x07000000..0x071FFFFF` | 2 MiB | IC28 IS66WVE1M16EBLL | 读写（大端） |
| `0xFFC00000..0xFFFFFFFF` | 4 MiB | IC1 Code Flash，component1 在高 2 MiB | FACI 擦写 |

[瑞萨 RX71M 硬件手册第 4 章](https://www.renesas.com/en/document/mah/rx71m-group-users-manual-hardware-rev120?r=1054476#page=173)标明了保留区与 ECCRAM 的边界。[瑞萨 RAM 规格补充](https://www.renesas.com/en/document/tcu/adds-function-rx64m-group-rx71m-group-users-manualhardware)说明 ECCRAM 支持单比特纠错、双比特检错。模拟器的 `ram_high` 和快照仍覆盖整个 64 KiB 窗口。

1.27 固件用 ECCRAM 保存[系统语言和显示语言状态](../evidence/menu-text-callchain.md#解码模式来源与未决项)。在 `build/127/component1.bin` 上用 `uv run --locked id52 disasm --rom build/127/component1.bin 0xFFE8B2A3 0xFFE8B2B6` 核对写入，将地址换成 `0xFFF2285A 0xFFF228F8` 核对菜单读取。这两处访问不能说明整段用途或 ECC 是否启用。

FACI 在 [faci.py](../../emu/core/faci.py) 中同步处理保护、模式、地址、编程、擦除及 Data Flash 空白检查的子集。代码区写入刷新高区取指缓存，低区保存在完整芯片镜像中。器件接线、升级组件偏移和未覆盖行为见[运行目录与物理存储](storage.md)。

### 2.2 寄存器绑定与副作用语义
- **统一注册接口**：外设通过 `bind_region()` 或大端寄存器绑定接口注册地址区间，写入时按大端字节掩码提交并保证**一次总线访问只触发一次设备副作用**，禁止为合并部分写而隐式触发有清除副作用的读回调。
- **非法/未实现访问诊断**：
  - 记录当前访问指令 `current_pc` 与来源 `access_origin`（`cpu` / `dma`）；
  - 统计所有未实现或未映射 MMIO 的读写次数与最近 64 条访问历史（`RECENT_MMIO_LIMIT = 64`）；
  - **高频轮询告警（`[MMIO-POLL]`）**：在 `10 ms` 滑动窗口（`POLL_WINDOW_MS = 10`）内同 `(PC, 地址, 宽度, 方向)` 连续命中 `>= 256` 次（`POLL_THRESHOLD = 256`）且读值无变化时触发限频告警（`POLL_ALERT_INTERVAL_MS = 1000`），用于快速定位卡死在未建模硬件状态位的轮询循环。

## CPython 主线程 CPU 采样（固件 1.27）

从仓库根目录执行 `uv run --locked python -m tools.analysis.profile_emu`。使用
历史采样使用 `build/127` 的 component1、3、4 和当时的 EEPROM。当前默认使用 `build/tests/fixtures/127` 和 ICF 转换的 EEPROM，关闭诊断，无 SD 镜像或输入。
会话装配后连续运行 6500 ticks 和 5000 ticks。输出在 `build/probes/127/profile/`，
包括 boot、idle 各自的 SVG 火焰图、folded 调用栈和 lines 行采样。SVG 从底部向上读，
宽度包含子调用，悬停可看函数名和样本数。

CPython 3.12.9 复测分别收集 15448、10864 个样本。经过 RxCpu.run 的比例为
95.46%、93.58%。栈顶为 run、step、_f8 的比例合计分别为 52.30%、49.46%。
其中 step 内连续 NOP 扫描循环（cpu.py:630）占总样本的 7.68%、1.28%。
优先用逐条执行对照测量分派和取指开销，单独评估启动期 NOP 扫描。

Unix ITIMER_PROF 请求间隔 2 ms。Python 信号处理偏向函数入口和循环回边，
行号只能定位候选路径，不能据此推算单行耗时或优化收益。未覆盖 PyPy JIT、Web 交互和真机。

### 连续 NOP 与忙等待的区别

上述采样来自优化前版本。RX 的 0x03 路径只扫描连续指令字节，每次迭代都向 ROM
末尾推进。它不检查设备状态。固件用 NOP 延时的可能性仍然存在。模拟器沿用原有
整段计一步的语义，不能据此推断真机周期。真正的轮询循环如 `_batch_startup_wait`
需要考虑 IRQ 和事件预算，不能直接跳过。

无断点和 Hook 时，RxCpu 按入口 PC 缓存代码区中多条 NOP 的结束地址。FACI 更新代码后刷新取指缓存并使 CPU 快路径缓存失效。
首次进入仍扫描，单条直接前进。RAM、断点和 Hook 路径继续逐字节检查。

在改动前后分别执行以下命令。微基准每个解释器各跑五次取中位数。
整机计时关闭采样，固定 RTC 初值为 2026-12-17 12:00:00，比较两个阶段的
PC、步数及片内 RAM SHA-256。

```sh
for py in 3.12 pypy3.11; do
  uv run --locked --isolated --python "$py" python tools/analysis/profile_cpu_insns.py --filter 0x03_NOP --warmup 30000 --iterations 300000
  uv run --locked --isolated --python "$py" python -m tools.analysis.profile_emu --benchmark
done
```

16 字节 NOP 与 BRA.W 循环的 30 万步耗时中位数，CPython 从 200.86 ms 降到
154.46 ms，PyPy 从 10.53 ms 降到 4.70 ms。单条 NOP 对照分别为
159.57 → 149.75 ms 和 2.72 → 2.74 ms。PyPy 五次整机总耗时中位数
12.70 → 12.64 s。测试期间有并行负载和外设代码变化，整机数据仅供参考。
后续优先验证减少重复取指、解码及状态检查，分别测 CPython 和 PyPy，
同时保留单条指令、调试路径及整机状态对照。

固定 RTC 的 CPython 单次对照中，启动 63.48 → 63.25 s，空闲 44.41 → 47.74 s。
两种解释器在 6500 和 11500 ticks 的 PC、步数、片内 RAM 摘要均与原实现一致。
目前只能确认连续 NOP 微基准的收益，不能确认两个解释器的整机收益。

### 固件 PC 和循环统计（1.27，启用 NOP 缓存，关闭显示和轮询批处理）

```sh
ID52_EMU_DISABLED_FAST_PATHS=display_blit,poll uv run --locked --isolated --python pypy3.11 python -m tools.analysis.profile_emu --guest \
  --watch-reg 0xffe97461:8 --watch-reg 0xffeb823a:13 --watch-reg 0xfff14238:15
```

沿用上面的固定 RTC 和两段负载。输出到 `build/probes/127/profile/{boot,idle}-{pc,edges}.csv`。
PC 统计每次 step 的入口，边记录该步执行前后的 PC。短距离回跳可能包含函数返回，
下表用反汇编核实。占比分母是逐步分派数，连续 NOP 算一次，已批处理的步数单列。
启动 63,834,267 次分派，空闲 48,415,980 次。另有 1,165,733 和 1,584,020 步由
0xFFF8BB0E 字节比较批处理完成。两次运行（带和不带寄存器观察）阶段末状态与基准一致。

| 循环 PC 范围（含末条） | 启动回跳 / 区间分派占比 | 空闲回跳 / 区间分派占比 | 证据 |
|---|---:|---:|---|
| FFF14222..FFF1423A | 716800 / 13.49% | 0 | FFF14238 每次写 R15=0601FFFE，等于 8 屏像素量 |
| FFE97461..FFE97463 | 323591 / 1.17% | 350646 / 1.67% | BTST + BEQ，R8 始终为 8708A，等待 ICU.IR[138].bit0 置位 |
| FFEBF1B0..FFEBF1C5 | 64737 / 0.93% | 77736 / 1.47% | 两个递增指针逐字节比较，尚未确认缓冲区类型 |
| FFEB823A..FFEB823E | 116445 / 0.55% | 0 | R13 始终为 4BE02，等待 RAM 字节归零 |

优先评估 LCD 行内批处理，保留每次半字写、事件预算和半行截断，参见
[硬件模型约束](../archive/vm-hardware-model-plan.md)。IR 轮询必须受下次定时器事件约束。
空闲时 404080 次测试中 53434 次退出，平均每次退出约 6.56 次回跳，须衡量批处理开销。

### LCD 行内批处理与忙等待（默认启用）

- `display_blit` 匹配 12 条指令的像素循环。只处理源区间完整落在普通 RAM、目标为
  `0x0601FFFE` 的完整迭代，受剩余步数和行尾限制。每个像素的第 11 步仍调用
  `read_u16` 和 `write_u16`，第 12 步回跳。行尾判断和不足 12 步的尾部逐条执行。
- `poll` 识别两种指令序列，不绑定固件 PC。对 `MOVU.B [Rs], Rd / CMP #0, Rd / BNE`
  仅在源和目标寄存器不同且普通 RAM 字节非零时，按三步一轮消耗本次调度预算。
  对 `BTST #bit, [Rn] / BEQ` 保留每次读取，确保计时器同步和读取副作用发生在原步数。
  请求重新调度时在访存指令后立即归还控制权。两类路径均不跨越调用方提供的步数预算。

用上节命令删除环境变量后复测，启动 LCD、IR 轮询、RAM 轮询分别批处理
8,375,388、741,356、349,095 步，空闲 IR 轮询批处理 805,496 步。
固定 RTC 的开关对照在两个阶段末的 PC、步数、片内 RAM 和 LCD 帧 SHA-256、LCD generation 均相同。
这些计数不能直接换算成墙钟收益。

```sh
for py in 3.12 pypy3.11; do
  uv run --locked --isolated --python "$py" python -m tools.analysis.profile_emu --batches
done
uv run --locked python -m unittest tests.emu.core.test_cpu_fastpaths.TestRxHotLoopFastPaths tests.emu.core.test_cpu_fastpaths.ExecutionFastPathSwitchTests
```

微基准交替开关，预热一对后取五对进程 CPU 时间的中位数。LCD 每次一行 320 像素，
RAM 每次 3000 步，位轮询每次 14 步，使用固定返回零的模拟寄存器。整机对照用
`--benchmark`，关闭组加 `ID52_EMU_DISABLED_FAST_PATHS=display_blit,poll`。
