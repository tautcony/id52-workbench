# ID-52 仓库工作指南

从仓库根目录执行命令。先查已有结论和复现入口，再决定本次需要补哪一条证据。

## 开始排查

1. 看 `git status --short` 和相关文件的工作区、暂存区差异。用故障名、固件地址、寄存器名或协议字段搜索 [文档索引](docs/README.md)、实现、测试和现成工具。例：
   ```sh
   rg -in 'PTT|4B24D|47665|INPUT_STATUS_OFFSET' docs emu tests tools -g '!**/dist/**'
   git log -S '0x4B24D' -- docs emu tests tools
   ```
2. 对照固件版本、ROM 是否打补丁、EEPROM、启动阶段、输入持续时间和观察点。条件相同且有可复现证据时，沿用结论，从第一个未解释的环节继续。修复回归时先跑最小复现。
3. 只有版本、模型、输入条件、观测方法改变，或已有证据相互矛盾时才重做大范围扫描。先说明这次能区分哪些假设。上次未命中也要查清扫描范围和采样时机。

## 按问题找入口

| 问题 | 先读 | 优先复用 |
| --- | --- | --- |
| 冷启动、卡死、调度、IRQ | [启动](docs/hardware/boot.md)、[片内外设](docs/hardware/onchip-peripherals.md)、[RTOS](docs/evidence/rtos-task-model.md) | `tests/e2e/test_hardware_boot.py`、`tests/emu/hardware/onchip/test_onchip.py`、`trace-io`、[向量 144 专项](tools/analysis/probe_vector144.py) |
| RX 指令、地址、内存访问 | [CPU](docs/hardware/rx-cpu.md)、[解码审计](docs/evidence/rx-decode-audit.md) | `id52 disasm`、`find-ref`、`trace-pc`、`call-fn`、`tests/emu/core/test_cpu_decode.py`、`tests/emu/core/test_cpu_fastpaths.py`、`tests/emu/core/test_memory_bus.py`、[伪 C 骨架](.agents/skills/pseudoc-skeleton/SKILL.md) |
| 侧键、矩阵、旋钮、ADC | [侧键判据](docs/hardware/side-keys.md)、[Sub-CPU](docs/hardware/subcpu.md)、[板级外设](docs/hardware/external-peripherals.md) | `press-key`、`probe_side_keys`、`tests/emu/hardware/board/test_peripherals.py`、`tests/e2e/test_id52_e2e.py` |
| LCD、音频、快照、浏览器交互 | [架构](docs/architecture.md)、[LCD](docs/hardware/lcd-controller.md) | `tests/emu/hardware/board/test_lcd.py`、`tests/emu/hardware/board/test_audio.py`、`tests/emu/runtime/test_snapshot.py`、`tests/emu/server/test_stream.py` |
| 汉化、字形、菜单、DAT 校验 | [手册](docs/manual.md)、[菜单清单](docs/evidence/menu-catalog.md)、[绘制调用链](docs/evidence/menu-text-callchain.md) | `uv run --locked id52` 的 `catalog`、`text`、`preview`、`build --verify`、`update check` |

## 复用探测工具

自动化测试、探针和手工运行分开存放。保留用户的 `build/radio`、`build/<版本>`、`build/zh` 和根目录 `52_eeprom.bin`，不要默认读取、写回或清理这些文件。首次运行或原厂输入变化后，先在仓库根目录执行：

```sh
uv run --locked python -m tools.analysis.prepare_fixtures
```

- `build/tests/fixtures/` 存放从原厂 DAT、ICF 和词表生成的独立测试输入。测试和探针只读。单测可写文件使用带 `id52-test-` 前缀的随机临时目录。
- 按[输出目录表](docs/manual.md#输出目录)存放构建和分析产物。通用工具按输入命名，固定版探针使用实际实验版本。并行构建、同名底包或多种模块组合用独立输出目录。
- `build/probes/<版本>/<实验名>/` 存放诊断输出和专项实验用的可写镜像。并行执行相同实验时使用不同子目录。不要把活动目录作为自动化用例的默认输入。
- 以下地址限 1.27，跨版本先重新定位。默认 `--fw 127` 读取 `build/tests/fixtures/127/`，EEPROM 默认使用从 ICF 转换的 `build/tests/fixtures/eeprom.bin`，启动 6500 ticks。可显式传入 `--eeprom 路径`。静态查询只需 component1，动态探测还读 component4 和可选 component3。

要复现升级后的 Flash 或持久化状态，先用 `uv run --locked id52 runtime 52E127.dat build/probes/127/radio --icf 52_JPN_250909.icf` 初始化独立设备，在该设备上完成实验。已有实验目录无需重新初始化。在子命令后加 `--runtime-dir build/probes/127/radio`，使用[运行目录](docs/hardware/storage.md)内的芯片、EEPROM 和可选 SD 镜像，忽略 `--fw` 和 `--eeprom`。探针的设备写入仅保留在内存中。静态 `find-ref` 和独立 `call-fn` 仍以高 2 MiB 应用区为准。动态探测从复位开始。

向量 144 专项用 `uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_vector144 --start 1`。该实验固定使用 1.27 和 `52_JPN_250909.icf`，先按正常调度运行到指定 tick 再安装观测 Hook，在 tick 3000 注入 VOL +1，到 5500 采样。修正和冻结开关会干预执行，基线请省略。

以下函数仅用于当前 shell。按问题选一条命令，参数放在子命令之后。详见 [probe_hw.py](tools/analysis/probe_hw.py) 和 `id52_probe 子命令 --help`。

```sh
id52_probe() {
  uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_hw "$@"
}
```

| 目的 | 命令示例 |
| --- | --- |
| 找字符串、函数表指针 | `id52_probe find-ref --str 'PTT Lock' 0xFFE650B8` |
| 查看 RX 指令，结束地址不含 | `uv run --locked id52 disasm --rom build/tests/fixtures/127/component1.bin 0xFFE650B8 0xFFE650E9` |
| 观察 GPIO 读取、ADC、IRQ 使能 | `id52_probe trace-io --ports 3,4 --ticks 50` |
| 到达指定 PC 后观察寄存器 | `id52_probe trace-pc --pc 0xFFEBB2D9 --steps 16 --regs 4,5,14,15` |
| 复制启动后的 RAM 到独立 CPU 执行诊断 | `id52_probe call-fn --pc 0xFFE650B8 --bp 0xFFE650E5,0xFFE650E8 --copy 0x4BE1E:5 --copy 0x4B24D:1` |
| 比较按住期间的状态 | `id52_probe press-key --keys PTT,POWER,SQL --hold-ticks 300 --release-ticks 0 --json` |
| 只测指定 GPIO | `id52_probe scan-gpio --port 3 --bits 1,5 --level 0` |
| 逐位翻转一个状态字节 | `id52_probe scan-subcpu --offset 51 --bits 0..2` |
| 对比两个 ADC 通道 | `id52_probe scan-adc --unit 0 --channels 6,7 --values 0x600 --hold-ticks 1200` |

### 避免误判

- `find-ref` 搜索原始字节。无命中时检查基址加偏移、间接函数表和 RX 指令字节序。用反汇编核实命中位置。需要 Ghidra 时先查 [已有脚本](tools/analysis/disassembly)。
- `trace-pc` 直接单步 CPU，未命中时检查等待中断、启动阶段和步数预算。不要据此排除依赖外设调度的路径。`call-fn` 不带 `--copy` 时不会启动会话。
- `scan-*` 和 `press-key` 在一次调用内从同一快照恢复各组，只比较起点与终点。用重复的 `--ram 地址:长度` 追加观察区域，`--save-dir build/probes/127/实验名 --save-all` 保留截图，`--json` 输出结构化差异。需要排除时钟或后台任务时加入等时长空闲对照。
- `press-key` 默认松键后再运行 300 ticks，瞬态可能消失。1.27 按住 300 ticks 时，PTT 使 `0x4B24D.bit0` 清零、`0x47665.bit7` 置位；POWER 和 SQL 分别使 `0x4BE1E` 为 `08`、`01`。三者都可能没有 LCD 差异。验证空闲、长按、松键和诊断返回值直接运行 `uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_side_keys`。
- GPIO 默认跳过部分总线和复用引脚；Sub-CPU 的 `--range` 按整字节取反，逐位验证用 `--offset`。按键通过 GPIO 或状态帧注入，直接写 RAM 的实验只用于隔离下游逻辑。

## 让下一次排查能接着做

- 现有参数能表达的实验，记录命令即可。缺观察点、过滤条件或输出字段时，优先扩展现有子命令。多阶段专项验证可在 `tools/analysis/` 增加模块，复用 `create_session`、`run_probe_from_snapshot`、`diff_ram` 等适用函数。避免复制启动、快照、扫描和截图循环。
- 截图、日志、JSON 放在 `build/probes/` 下按版本和实验区分。可复现步骤放进仓库，避免依赖 `/tmp`、本机绝对路径或未跟踪脚本。
- 在最相关的 `docs/hardware/` 或 `docs/evidence/` 文件更新结论。新增文档补入 [索引](docs/README.md)。同一事实保留一处详细证据，其他位置链接过去。未解决时也记录边界，方便后续接手。

```text
问题与条件：固件 / EEPROM / 启动 tick / 相关改动
复现：命令、输入与空闲对照、采样时点
观察：PC / RAM / 位极性 / 按下与释放结果
判断：已确认、仅在上述条件下未命中、仍待验证
下一步：尚未观测的环节，以及什么结果能区分剩余假设
```

## 验证改动

测试目录镜像源码分层：`tests/emu/{core,hardware/onchip,hardware/board,runtime,server,utils}`、`tests/tools/{id52,analysis,apps}` 以及 `tests/e2e`（共享启动快照加速的全固件端到端验证）。先按类别或单文件运行相关测试，例如 `uv run --locked python -m unittest discover -s tests/emu/hardware -t .` 或 `uv run --locked python -m unittest tests.emu.hardware.board.test_peripherals`。涉及共享 CPU、调度或外设行为时运行全套：

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest discover -s tests -t .
```

前端在 `emu/web` 下用 `npm ci` 安装依赖，修改后运行 `npm run build` 同步仓库跟踪的 `emu/dist`。报告实际运行的验证、跳过项和未覆盖的硬件行为。
