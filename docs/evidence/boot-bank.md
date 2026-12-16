# 1.22 / 1.27 启动时的代码 Flash 空白检查

在两版主控固件中，启动代码都检查低地址代码 Flash 窗口末尾的 16 字节。以更新包 `component1.bin` 启动仿真时，文件的 2 MiB 内容映射到 `0xFFE00000–0xFFFFFFFF`。基线 `dd564b3` 的总线没有映射检查所在的 `0xFFDFFFF0–0xFFDFFFFF`，宽松模式首次字节读取返回 `0x00`。固件因此进入非空白分支，复制并执行 RAM 驻留例程，最终写软件复位寄存器。

| 地址 | 指令或数据流 |
|---|---|
| `0xFFFFE2E9` | 复位入口调用 `0xFFFFE89F`，返回地址为 `0xFFFFE2ED`。 |
| `0xFFFFE89F–0xFFFFE8BE` | 在栈上构造 16 个 `0xFF`，用 `0xFFFFE873` 逐字节比较栈缓冲与 `0xFFDFFFF0` 起始的 16 字节。任一字节不同返回 1，全部一致返回 0。 |
| `0xFFFFE8C1–0xFFFFE8C6` | 一致时执行 `RTSD #4`；有差异时转到 `0xFFFFE8C6` 继续初始化。 |
| `0xFFFFE8E1` | 调用复制例程，将 `0xFFFFF3E0` 起始的 `0x3B4` 字节复制到 `0x0007D300`。 |
| `0xFFFFE8E4` | 调用 `0xFFFFE20C`，其中包含 FCU 初始化及 FCU 固件复制。 |
| `0xFFFFE8E8` | 调用 `0x0007D348`，返回地址为 `0xFFFFE8EC`；RAM 入口对应 ROM `0xFFFFF428`。 |
| ROM `0xFFFFF438–0xFFFFF45D` | 调用双窗口处理例程，该例程从 `0xFFC00000` 与 `0xFFE00000` 开始读取比较。入口把处理结果写到 `0x410`，结果不为 1 时另写 `0x40C = 0xB`。两个结果分支汇合后均写 `0x000800C2 = 0xA501`。对应 RAM 写指令位于 `0x0007D37D`。 |

通过本仓库的 `RxDisassembler(MemoryBus(rom))` 按 RX 指令字节序反汇编。两版的 `0xFFFFE873 ≤ addr < 0xFFFFE902` 字节完全一致，完整 RAM 驻留例程对应的 `0xFFFFF3E0 ≤ addr < 0xFFFFF794` 也完全一致。

用两版原始 `component1.bin` 分别从 `0xFFFFE89F` 执行局部验证。设置栈顶为 `0x400`，预置函数返回地址 `0xFFFFE2ED`，使用无 UI Hook 的 `RxCpu`，记录 `0x000800C2` 写入。

| 低地址窗口读取 | 1.22 / 1.27 实测结果 |
|---|---|
| 沿用基线宽松总线，未映射读取返回 `0x00` | 首个未映射读取为 `0xFFDFFFF0`；执行经过 `0xFFFFE8E8 → 0x0007D348 → 0x0007D37D`，捕获一次 16 位写 `SWRR = 0xA501`。 |
| 映射为擦除态代码 Flash，读取返回 `0xFF` | 经过 `0xFFFFE8C4` 正常返回 `0xFFFFE2ED`；期间没有未映射访问或 SWRR 写入。 |

擦除态对应只有上半窗口数据的仿真初始镜像。该局部验证的覆盖范围到空白分支返回或记录 SWRR 写入为止。
