---
name: trace-emulator
description: 分析、调试、实现和验证 id-52-firmware 仓库整个模拟器的行为。适用于追踪源码和固件调用链、定位首次执行分歧、解释模拟结果、修复回归及移植机型。覆盖 RX CPU、内存、启动与调度、中断、外设、存储升级、快照、音视频、服务端和 Web 前端。纯文案翻译、与模拟器无关的 DAT 编辑无需使用。
---

# 追踪模拟器行为

从用户可见的现象或待实现的行为出发，找到负责产生它的代码和状态。按任务交付分析、方案或实现。只分析时保留证据和未决点。要求修复时持续验证到用户原始操作成功。

## 确定比较基准

1. 在仓库根目录遵循 AGENTS.md，检查工作区与暂存区差异。查 docs/README.md、docs/vm-architecture.md、实现、测试和已有探针。回归查 git log -S 或 git log -G，先跑最小复现。可用时按症状查同仓库相关会话，从历史操作找实验入口，再核对当前源码与证据。不要把旧结论直接移植到新版本。
2. 定义具体的验收点，例如复位后读回新版本、恢复快照后下一次 IRQ 一致、浏览器收到并显示正确帧。核对预期来自手册、实机、已知正常版本、固件分支还是推测。优先排除设置、机型能力、输入镜像和启动阶段差异。
3. 固定影响结果的条件，包括模型、ROM 版本和补丁、EEPROM、芯片与 SD 初态、启动方式、虚拟时间、操作序列及观测点。按仓库约定使用只读夹具和隔离运行目录。区分离线初始化、原生冷启动、软件复位和快照恢复。

## 从症状走到首次分歧

```mermaid
flowchart TD
    A[复现并定义预期事件] --> B[从操作向前找入口和实际装配]
    A --> C[从异常结果向后找分支和最后写入者]
    B --> D[选两条路径之间可观察的值]
    C --> D
    D --> E[同一起点记录正常与异常轨迹]
    E --> F{该值符合预期吗}
    F -->|符合| G[追下一位读取者及其分支]
    F -->|错误| H[追上一次写入和输入来源]
    F -->|没有命中| I[核对时窗 映射 调度和旁路]
    G --> J{能指出最早出错的操作吗}
    H --> J
    I --> D
    J -->|不能| D
    J -->|能| K[只改变一个条件并预测下游结果]
    K --> L{原始操作能完成吗}
    L -->|仍有阻塞| C
    L -->|完成| M[撤掉干预 核实正常路径 记录边界]
```

## 手上只有症状时，怎样找到第一处代码

从能在现场直接看到的东西开始。先找到一条跨层连接，再考虑扩大搜索。

- **有按钮或页面文字**。用 `rg -n -F '可见文字' emu/web/src` 找模板，追事件绑定、发送函数及序列化后的字段。用实际发出的字段搜 `emu/server` 和 `emu/runtime`。例如 `rg -n 'keydown|begin_hold|_sync_keypad|keypad =' emu -g '!**/dist/**'`。在接收端按一次键，打印解析后的 action、模型名和设备实际类型。遇到 None 时查赋值分支和复位重建，先解释为什么这次没有实例。
- **只有错误画面**。先取同一 tick 的设备缓冲、EmuSession.frame_raw 和客户端帧，定位首次缺失的一层。设备也没画时从窗口坐标筛选写入 PC。固件文字可用 find-ref 查字符串及指针表，图标可能只有资源编号，改追绘制函数实参。
- **只有某个地址**。先分清 PC、RAM、MMIO、芯片偏移。用 `rg -in '8c043|GPIO_BASE|bind_region|bind_register' emu` 从绝对值退回基址和区域绑定，再从安装调用找到实际回调。按访问宽度跟进 MemoryBus.read_u8/u16/u32 或对应写方法。低 RAM、FACI 和显示区可能直接返回，不经过通用 MMIO。
- **只知道卡住**。连续采几次宿主调用栈、session.ticks、cpu.steps、cpu.pc 和 cpu.waiting。tick 不变而 steps 增长时查单批执行预算；两者都停时看线程等待点；PC 在几个地址间循环时反汇编回跳前的比较，追提供比较值的寄存器和最后一次赋值。不要仅凭重复出现的 PC 判断死循环。
- **只知道某次改动后异常**。对状态字段用 `git log -S '字段' -- emu` 找引入和删除，用 `git log -G '表达式' -- emu` 查改写。比较两版在同一逻辑事件的实参和返回值，避开时间漂移。

## 怎样调试宿主和固件

### 宿主 Python

用 `rg -n 'def _sync_keypad|self.keypad is None' emu/runtime/session.py` 获取当前行号。用 `uv run --locked python -m pdb -m tools.analysis.probe_hw press-key --runtime-dir build/probes/50J105/key-study --keys MENU --hold-ticks 300 --release-ticks 0` 调试已创建的实验目录。先看探针能否走到目标方法。用以下 pdb 命令，N 换为查到的函数体行号。

```text
b emu/runtime/session.py:N
c
where
p self.model.name, self._active_key, self.keypad
up
args
down
n
```

若入口命中但下游没命中，先逐句检查提前返回、条件和动态分派。在断点处用 type(obj) 找实际类，用 where 找调用者。跨队列后调用栈会断开，给生产和消费两端记录相同事件字段和 tick。多线程实时问题优先用限量日志，断点会改变墙钟时序。

### 客体 RX

- 从 PC 反汇编时先核对 ROM 原始字节、映射和指令边界。RAM 中运行的升级程序要取同一时刻的 RAM。按分支的两个后继地址布点，同时记录条件码和提供操作数的寄存器。
- 只看附近数条指令时用 `uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_hw trace-pc --pc 0xFFEBB2D9 --steps 16 --regs 4,5,14,15`。每行是执行前状态，下一行才体现上一条效果。该例为 1.27 候选 PC，未保证当前时窗命中。`step()` 不推进外设，waiting 时直接返回。
- 依赖 IRQ、定时器或任务切换时，在正常调度下观察。以下片段接在 [RAM 追踪示例](references/watch.md) 创建 s 后，单独运行。仅对尚未安装 Hook 的地址使用，避免覆盖原处理。

```python
visits = []
def observe(cpu, mem):
    if len(visits) < 12:
        visits.append((s.ticks, cpu.pc, cpu.psw, cpu.r[5], cpu.r[3]))
    return False

pc = 0xFFF41CCE
if pc in s.hooks._hooks:
    raise RuntimeError("已有 Hook，请在原回调内观察")
s.hooks.register(pc, observe)
try:
    s._advance_ticks(30)
finally:
    s.hooks.unregister(pc)
print(visits)
```

HookManager.dispatch 将 None 当成已处理。观察回调必须显式返回 False 才会继续执行原指令。`run()` 在分派 Hook 前会尝试批处理，直接 step 也不经过 run 的 Hook。未命中时检查这两条路径，参见 [快速路径](references/performance.md)。

### 如何把现场变成下一步

每次选一个能把两种解释分开的观察点。例如 MENU 无响应，在会话入口看到 MENU 但设备为空，下一步查模型装配。设备已驱动而采样不变，查端口方向和采样时刻。采样变了，按 [读写追踪实例](references/watch.md) 找真正使用变化位的指令。不能用屏幕没变否定中间状态的变化。

先写下预测，再从相同快照跑等时空闲和单变量干预。记录 tick、事件、PC、地址与宽度、前后值和下一跳。没有正常样本时用架构语义、独立解码、往返或逐条执行作为参照。主动改 RAM、强制返回或冻结任务只能隔离下游。撤掉干预，用原始入口核实。只要求分析时交付已证实的因果链、最后未知环节及能区分它的实验。要求修复时在首次违反预期的层修复，按 AGENTS.md 验证并记录证据。

## 专项入口

按首次可疑分歧选择一篇。跨层问题沿观察结果切换专项。命令从仓库根目录运行，先按 AGENTS.md 准备所需夹具。历史案例中的地址仅适用于对应版本。

- [指令解码、寄存器结果或轮询异常](references/rx.md)
- [冷启动卡死、IRQ 与任务调度](references/boot.md)
- [升级停滞、Flash 编程和软件复位](references/upgrade.md)
- [SD 开机图、并行 NOR 与持久化](references/storage.md)
- [图标缺失、背光与显示条件](references/display.md)
- [实时限速、待机唤醒、输入和音视频流](references/stream.md)
- [快照恢复与重放分歧](references/snapshot.md)
- [热点定位与快速路径等价性](references/performance.md)
- [新机型、镜像兼容与 DSP 握手](references/models.md)
- [按键矩阵、GPIO 与外设采样](references/io.md)
