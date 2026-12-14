# ID-52E 1.27 向量 144 与 UI 停止轮询

## 修复后的验证

正式会话从冷启动开始，每个模拟毫秒向 164（IPL 1）和 144（IPL 2）分别分配 7000、3000 步。每个向量独立挂起、合并，屏蔽期间逐步重试也计入预算。这是模拟参数，实机中断频率和优先级尚未核定。消息和编码器计时完全交给固件。

1. CPU 和反汇编器共用短位移解码。启动时 0xFFECE29C 两次分别写到 0x404FD 和 0x40569，0x4BDFF 保持 0xFF。0xFFEFA725 写到 0x8201C。
2. 0xFFE97095 完成时更新 0x44E82、0x44E84 的 bit 0。任务 26 在 0xFFED7EDA 写入 0x8A510，先等 bit 16 置位，再等清零。模拟该寄存器的写入回读后，固件在 0xFFEB7595 和 0xFFEADE7E 分别清除 0x4BE03 和 0x4BE02，已移除两处强制清零钩子。
3. 0xFFE8A56F 等待 0x44FB8 达到 375，约需 1500 个 tick。向量 144 驱动该计时器。进入 UI 后还会执行 0xFFF8BD55 的 FD 74 24 00（ADC #0, R4），已补齐立即数带进位加法。
4. 原厂 1.27 和下述 ICF 实测，12000 tick 内两个向量各投递 12000 次，UI 轮询 3332 次，末次在 11997。第 3000 tick 调高 VOL，第 3001 tick 开启音量条，第 4006 tick 清除。清除时读数 252，固件阈值为 251，轮询可能晚于阈值。

在仓库根目录运行以下两条命令，分别验证正常计时和冻结第一路音量计时。探针使用会话调度，不重复注入中断。两次均执行到 5500 tick，输出保存在 build/v144-session-*.png。

```sh
PYTHONPATH=. uv run --locked --python pypy3.11 --isolated python tools/analysis/probe_vector144.py
PYTHONPATH=. uv run --locked --python pypy3.11 --isolated python tools/analysis/probe_vector144.py --freeze-vol
```

## 修复前的实验记录

以下表格和命令对应旧版模拟器及旧探针。当前解码器已全局修正，旧参数无法重现错误解码。


原厂 build/127/component1.bin、component4.bin 和 52_JPN_250909.icf。探针只影响自身进程，不写 EEPROM 文件。每个模拟毫秒先给向量 164 及其余任务 7000 步，再尝试以 IPL 2 注入 144，运行 3000 步。模拟器拒绝的 144 请求不重试。启用 144 后不再调用局部软件计时补偿。这个调度比例和优先级仅用于复现，尚未核定实机参数。第 1800 tick 将 VOL 加一，总运行 4250 tick。

从仓库根目录运行下列命令，分别追加表中参数。帧保存到 build/v144-*.png。

```sh
PYTHONPATH=. uv run --locked --python pypy3.11 --isolated python tools/analysis/probe_vector144.py
```

| 参数 | 接受 144 次数 | 0xFFEAF6F3 调用次数 | 末次 tick |
|---|---:|---:|---:|
| 默认，第 600 tick 开始 | 3649 | 103 | 673 |
| --correct-store | 3613 | 629 | 4245 |
| --correct-store --start 0 | 4222 | 600 | 4249 |
| --correct-store --start 0 --freeze-vol | 4220 | 640 | 4247 |
| --correct-store --correct-boot-store | 3650 | 0 | 未进入 |

## 为什么停在第 673 tick

1. 0xFFEA501D 每次中断递增 0x44F62。0xFFE6D0D5 比较该值和 0x442F2。现场阈值 62，触发时读到 72。此处有轮询间隔，不能把 73 tick 当成固定超时。
2. 0xFFE6D319 经 0xFFE6CF49 进入 0xFFEFA6EE。0xFFEFA725 的字节 3C 9C 01 由 GNU binutils RX 解码为 MOV.B #1, 28[R1]。本地 binutils-2.43.1/opcodes/rx-decode.opc 的格式是 0011 11sz d dst sppp。第二字节最高位属于偏移，基址寄存器只有三位。偏移为 ((b >> 3) & 16) | (b & 15)，按访问宽度缩放。
3. emu/cpu.py 和 tools/_id52/rxdis.py 将第二字节按 4+4 位拆分。现场 R1=0x82000，R9=0x4BDFE，应写 0x8201C，实际写到 0x4BE0A。第 676 tick，0xFFEB8CD8 读到 1，0xFFEB9025 不再回到 0xFFEB8FF9，转入 0xFFEB8DE8。UI 轮询已正常返回，其他任务仍在执行。
4. --correct-store 只替换这一条写指令的行为。没有跳过向量内的子调用，也没有禁止系统状态转换。该实验不能证明其余指令解码都正确。

## 冷启动的第二处依赖

0xFFECE29C 的 3C C1 20 应向 17[R4] 写入 0x20，旧实现误写 1[R12]，两次都命中 0x4BDFF。第 24 tick，0xFFEB8138 检查 bit 0。旧值 0x20 使固件跳过 0xFFEB7975，纠正后值为 0xFF，进入该函数。仅纠正两条指令已足以复现此差异。

在临时副本统一修正 0x3C..0x3E 后，开机停在 0xFFEBB8D3 的轮询。0xFFE97592 和 0xFFE97600 分别检查 0x44E82 和 0x44E84 的 bit 0，现场为 1 和 0，继续需要 0 和 1。当前 0xFFE97095 桩只返回 0。实验性强制两项通过又停在 0xFFEB79E5 等待 0x4BE02 清零。应继续核实启动输入和协处理器状态，避免把改写启动标志当作正式修复。

## 分频与音量

0xFFEA4F74 读取 0x88126，计算结果在 0xFFEA4FA1 写至 0x88128。0xFFEA541B 已把 R6 改为 0x4BA59。0xFFEA5453、0xFFEA596E、0xFFEA5DA9 分别检查软件分频计数的低位。0xFFEA5BEE 在 200 时清零。0xFFEA5C14 还存在条件调用 0xFFED400F。

VOL 路径从 0xFFEB3359 经 0xFFEB1EF1 到 0xFFE8A352。两路计时为 0x44F86、0x44F88，标志为 0x3F65C、0x3F65D 的 bit 5。0xFFEA5651 每四次中断递增，0xFFE8A02F 检查 >=251，随后清标志并请求重绘。冷启动实验中第 1814 tick 置位，第 2829 tick 清除。只冻结 0x44F86 后，UI 持续运行而音量条留在画面上。另一条静态路径 0xFFE8A375 使用 0x4BA6D 和 0x3F655 bit 6，尚未做动态验证。
