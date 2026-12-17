# RX 主控 CPU 与内存总线

对象：`emu/core/cpu.py`（`RxCpu`）、`emu/core/rxops.py`、`emu/core/hooks.py`（`HookManager`）与 `emu/core/memory.py`（`MemoryBus`）。

## 1. RX CPU 核心（`RxCpu` / `rxops`）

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
- **序列匹配快路径**：在无断点/Hook 干扰且目标位于可写普通 RAM（排除设备/MMIO）时，对固定指令序列执行批处理加速：
  - `_batch_startup_wait`：加速启动期纯 RAM 计数等待循环；
  - `_batch_byte_compare`：加速纯 RAM 字节比较循环（逐字节对齐标志位与剩余步数）。
  可通过 `disabled_fast_paths` 禁用以便逐条对照。
- **`HookManager` 职责边界**：仅用于调试断点与单元测试，生产硬件模式零外设 Hook。

---

## 2. 内存总线与诊断（`MemoryBus`）

### 2.1 地址空间映射

| 区间 | 大小 | 映射对象 | 访问特性 |
| --- | ---: | --- | --- |
| `0x00000000..0x0007FFFF` | 512 KiB | 片内低地址 RAM (`ram_low`) | 读写（大端） |
| `0x00080000..0x000FFFFF` | 512 KiB | 片内外设 MMIO | 寄存器/区间设备回调 |
| `0x00FF0000..0x00FFFFFF` | 64 KiB | 片内高地址 RAM (`ram_high`) | 读写（大端） |
| `0x05000000..` | 最大 16 MiB | 外部 NOR Flash（`IC27: ISSI IS29GL256`，实机 32 MiB，挂载 `component4.bin`） | 只读 |
| `0x06000000..0x0601FFFF` | 128 KiB | 并行显示接口（`DISPLAY_IO`，`DS12: LCD MODULE` / ST7796S） | 16-bit 写回调（`LcdController`） |
| `0x07000000..0x077FFFFF` | 8 MiB | 外部 RAM（`ext_ram`，实机 `IC28: ISSI IS64WV51216EDBLL` 1 MiB SRAM） | 读写（大端） |
| `0xFFC00000..0xFFDFFFFF` | 2 MiB | 代码 Flash 下半区（擦除态） | 只读恒返回 `0xFF` |
| `0xFFE00000..0xFFFFFFFF` | 2 MiB | 主控程序 ROM (`component1.bin`) | 只读（`code` 预翻转用于取指） |

### 2.2 寄存器绑定与副作用语义
- **统一注册接口**：外设通过 `bind_region()` 或大端寄存器绑定接口注册地址区间，写入时按大端字节掩码提交并保证**一次总线访问只触发一次设备副作用**，禁止为合并部分写而隐式触发有清除副作用的读回调。
- **非法/未实现访问诊断**：
  - 记录当前访问指令 `current_pc` 与来源 `access_origin`（`cpu` / `dma`）；
  - 统计所有未实现或未映射 MMIO 的读写次数与最近 64 条访问历史（`RECENT_MMIO_LIMIT = 64`）；
  - **高频轮询告警（`[MMIO-POLL]`）**：在 `10 ms` 滑动窗口（`POLL_WINDOW_MS = 10`）内同 `(PC, 地址, 宽度, 方向)` 连续命中 `>= 256` 次（`POLL_THRESHOLD = 256`）且读值无变化时触发限频告警（`POLL_ALERT_INTERVAL_MS = 1000`），用于快速定位卡死在未建模硬件状态位的轮询循环。
