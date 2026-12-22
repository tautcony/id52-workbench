---
name: pseudoc-skeleton
description: 初始化并在固件逆向与跨版本比对分析中使用 build/pseudoc/ 下的 CODE_HI 伪 C 参考骨架。适用于静态浏览 RX71M 固件逻辑、按 MMIO/RAM/字符串反查函数与调用链、对比 ID-52 1.27 与 ID-52 PLUS 1.13 差异，以及沉淀已确认函数符号。纯模拟器运行调试请配合 trace-emulator 使用。
---

# 使用 CODE_HI 伪 C 参考骨架

`tools/analysis/export_pseudoc_skeleton.py` 复用仓库内置的 MDE=0 反汇编器（`tools._id52.rxdis`），将 RX71M 高 2 MiB 固件（`component1.bin` / `CODE_HI.BIN` / 原厂 `.dat`）离线转译为按 64 KiB 分片的伪 C 参考骨架、函数索引与调用图，输出到被 `.gitignore` 忽略的 `build/pseudoc/` 目录。

该产物定位为**静态分析导航与快速阅读参考**，用于缩短从地址/外设到完整函数语义的定位时间，不替代原汇编核对与动态实验。

## 一、初始化与更新

先检查目标版本目录的 `index.tsv` 是否已存在；缺失、源镜像更新或 `KNOWN_SYMBOLS` 补充后，在仓库根目录执行生成：

```sh
# 1. ID-52 1.27（默认读取 build/tests/fixtures/127/component1.bin，缺夹具先跑 prepare_fixtures）
python3 -m tools.analysis.export_pseudoc_skeleton

# 2. ID-52 PLUS 1.13（直接解包根目录 52PLUSE113.dat，自动识别 id52plus_113 分区）
python3 -m tools.analysis.export_pseudoc_skeleton \
  --rom 52PLUSE113.dat --out build/pseudoc/plus113

# 3. 实机转储或其他镜像
python3 -m tools.analysis.export_pseudoc_skeleton \
  --rom Dump/CODE_HI.BIN --out build/pseudoc/code_hi
```

- 如使用 `uv` 环境，命令前缀替换为 `uv run --locked python`。
- 传入 `.dat` 时脚本自动调用 `tools._id52.dat.unpack` 在内存提取 `component1.bin`，不污染工作区。
- `--profile` 默认为 `auto`：自动区分 `id52_127`（起始 `0xFFE00400`）与 `id52plus_113`（起始 `0xFFE08000`、主代码延伸至 `0xFFF95200`）。

## 二、产物结构（以 `build/pseudoc/<ver>/` 为例）

| 文件 | 用途 | 适用场景 |
| --- | --- | --- |
| `README.md` | 源镜像、profile、函数/指令统计与分片地址表 | 快速确认版本与分片边界 |
| `index.tsv` | 全量函数表（`addr/end/size/insns/name/file/callers/callees/jsr/mmio_count/strings`） | `rg`/`awk` 按地址、名称、字符串定位所在分片 |
| `callgraph.json` | 机器可读的调用图（`callers`/`callees`/`jsr`/`mmio`/`strings`） | 脚本化追踪上下游调用链、跨版本锚点匹配 |
| `symbols.h` | 全部函数原型与 `MMIO8/16/32` 宏 | 查询地址到分片文件名映射 |
| `00_startup_rtos_*.c` .. `99_bootloader_*.c` | 按 64 KiB 地址区间拆分的伪 C 骨架 | 阅读完整函数控制流与访存逻辑 |

## 三、在分析中的标准用法

### 1. 按线索定位函数

- **已知地址**：查 `index.tsv` 找到所属函数与分片文件，再直接读对应 `.c` 文件。
  ```sh
  rg -n '0xFFE97DC6|subcpu_adc_read_txi_v' build/pseudoc/127/index.tsv
  ```
- **已知 MMIO 寄存器或 RAM 全局变量**：直接搜分片 `.c`（基本块内常量传播已将 `基址+偏移` 折叠为 `MMIO8/16/32(0x...)` 或 `*(uint*_t *)0x...`）。
  ```sh
  rg -n '0x0008C02F|0x0004B244' build/pseudoc/127/*.c
  ```
- **已知界面/日志 ASCII 字符串**：搜 `index.tsv` 的 `strings` 列（来自 `.rodata` 引用标注）。
  ```sh
  rg -in 'Memory Scope|VOLTAGE' build/pseudoc/127/index.tsv build/pseudoc/plus113/index.tsv
  ```

### 2. 用 `callgraph.json` 追踪调用链与外设访问者

当需要查清“谁读写了某个外设寄存器”或“某函数的完整上下游”时，直接用一行 Python 过滤 `callgraph.json`，避免盲扫全部 `.c` 文件：

```sh
python3 - << 'EOF'
import json
cg = json.loads(open("build/pseudoc/127/callgraph.json").read())["functions"]
# 例：找出访问 PORTF.PODR (0x0008C02F) 的所有函数
for addr, info in cg.items():
    if "0x0008C02F" in info["mmio"]:
        print(addr, info["name"], info["file"], "callers:", len(info["callers"]))
EOF
```

### 3. 跨版本比对（ID-52 1.27 vs ID-52 PLUS 1.13）

PLUS 1.13 相对 1.27 整体后移 `+0x8000` 且主代码多约 40 KiB，**不能按固定地址直接对齐**，且 `id52plus_113` 刻意未套用 1.27 符号表以防错标。标准配对流程：

1. **取不变量锚点**：在 1.27 的 `callgraph.json` 中取出目标函数的 `mmio` 集合、`strings`、函数 `insns` 规模及上下游度数（`len(callers)` / `len(callees)`）。
2. **在 PLUS 1.13 中筛选候选**：按相同 `mmio` / `strings` 与相近指令数筛出 1–3 个候选函数。
3. **逐段对照伪 C**：并排阅读两边分片 `.c` 中的对应函数，先看新增分支、常量差异与新增调用，再用相同锚点沿 `callees` 向下展开差异点。

### 4. 回落核实边界（避免误判）

伪 C 骨架仅作参考，存在以下已知简化，**写结论或改代码前必须核实**：

- **参数与返回值**：统一写成 4 参 `(r1, r2, r3, r4)` 与 `return r1;`，实际 ABI 参数个数、栈传参或 `void` 返回需看调用点。
- **跨基本块寄存器与条件码**：常量地址传播在标签（`L_XXXXXXXX:`）和函数调用处清空；条件分支 `CC` 仅折叠紧邻的前一条 `CMP`/`TST`/`BTST`，复杂标志复用或 `BGE`/`BLT` 有符号判断需核对原汇编。
- **未转译指令**：FPU、DSP/MAC、串操作（`SMOVF`/`SSTR`）及未解码字节保留为 `/* PC: ASM */` 注释，不会静默丢失。
- **函数边界启发式**：覆盖了全部直接 `BSR` 目标与 `RTS/RTSD/RTE` 后的典型序言，但极少数仅由 `JSR` 跳转表进入的无序言短函数可能并入前一个函数体内。

关键路径核实命令：

```sh
# 原指令核对（与 cpu.py 同源解码）
uv run --locked id52 disasm --rom build/tests/fixtures/127/component1.bin 0xFFE97DC6 0xFFE97DD7
```

涉及运行时状态、IRQ 或外设交互时，转入 `trace-emulator` 用 `probe_hw`（`trace-pc`、`call-fn`、`trace-io`）做动态验证。

## 四、沉淀已确认符号

当某个函数在静态+动态分析中完全确认语义后，将其地址与命名追加到 `tools/analysis/export_pseudoc_skeleton.py` 对应 profile 的 `known_symbols`（如 `KNOWN_SYMBOLS_127`），重跑生成脚本即可同步刷新所有分片中的调用名、`index.tsv` 与 `callgraph.json`。
