# P1 菜单文本调用链静态证据（ID-52E 1.27）

## 复现

输入为仓库 `build/127/component1.elf`，来自 `52E127.dat`（SHA-256 `e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce`），Ghidra 12.0 识别为 `RX:LE:32:RXv3`。项目放在 `/tmp/id52-menu-trace`，与 `build/127/ghproj` 隔离。

```sh
mkdir -p /tmp/id52-menu-trace
mkdir -p /tmp/id52-menu-scripts
cp tools/ghidra/TraceMenu127.java /tmp/id52-menu-scripts/
JAVA_HOME=/Library/Java/JavaVirtualMachines/zulu-21.jdk/Contents/Home \
  /Users/tautcony/Tools/ghidra_12.0_PUBLIC/support/analyzeHeadless \
  /tmp/id52-menu-trace id52-menu \
  -import build/127/component1.elf \
  -scriptPath /tmp/id52-menu-scripts -postScript TraceMenu127.java
```
`TraceMenu127.java` 打印解码器交叉引用，以及实际菜单 renderer、文本绘制函数的指令。

## 已确认的路径

| 路径 | Ghidra 反汇编证据 | 判断 |
|---|---|---|
| 字符绘制 | `0xFFF121D7` 调 `0xFFF12219`（`0xFFF12210`）；后者调核心循环 `0xFFF10FAE`（`0xFFF12281`）；循环调解码器 `0xFFF10F3A`（`0xFFF10FED`） | 静态菜单文本到字符解码链已确认 |
| SET 图标前缀列表（普通项支路） | `0xFFF228F5` 调 `0xFFF1E231`；其调用 `0xFFF090D3`。`0xFFF09107` / `0xFFF0910F` 判定当前项；未命中时走 `0xFFF0916F`，置 `R3=0`，`0xFFF09184` 调 `0xFFF121D7` | 该列表项文字用 Font 0（34 px、2-bpp）。此普通/选中区分只针对这条带图标前缀的列表路径，不外推到设置页所有条目 |
| SET 图标前缀列表（当前项支路） | `0xFFF1E231` 的 `0xFFF1E266/26B` 按行状态加图标 role `+0x11A/+0x100`，`0xFFF1E272` 调 `0xFFF117B4`；行匹配后 `0xFFF09163` 调 `0xFFF124A9`，最终于 `0xFFF125CC` 调 `0xFFF10FAE` | `0xFFF09113` 置 `R12=0`，`0xFFF09146` 将其传给 `0xFFF124A9` 的 R3，`0xFFF124B4` 保存为 R13，`0xFFF125AD` 作为 glyph-loop R3，所以当前项文字也用 Font 0（34 px、2-bpp）。此状态区分只针对该图标前缀列表路径 |
| 列表状态 | `0xFFF1E27D` 调 `0xFFF090BC`；该函数检查传入 style / row flag 并返回 0–3 | 行样式受参数控制，不可只按普通/选中标签推断字体 |

## 解码模式来源与未决项

模式来源可沿两条支路追到同一个字节。`0xFFF22823` 在 `0xFFF2285A` 装入 RAM 基址 `0x00FF8000`，`0xFFF228D4` 读取 `[R5+2]`（RAM `0xFF8002`）到 R2，再于 `0xFFF228EF` 把它作为 renderer 参数传给 `0xFFF1E231`。普通项支路由 renderer/`0xFFF090D3` 继续传递。当前项支路中 `0xFFF0915C` 将 R6 放到调用栈 +6，`0xFFF124CA` 以 `+0x3A[SP]` 取回，`0xFFF125C0` 再将 R10 传给 `0xFFF10FAE`。

RAM `0xFF8002` 的写入点在 `0xFFE8B2AD`：`0xFFE8B2A3` 先调用系统语言 getter `0xFFE77343`，随后把返回值写入 `[0xFF8000+2]`。Getter 通常读取运行时 RAM `0x3D684` 的语言值；系统语言编辑特殊态读取运行时 RAM `0x3F2F9`。`0xFFE8B2AF` 另调用显示语言 getter `0xFFE773A1`，并在 `0xFFE8B2B3` 写 `[0xFF8000+3]`，因此 `0xFF8003` 才是显示语言状态字节。两条列表文字路径的 decode mode 来自系统语言 getter，而非显示语言 getter。

解码器 `0xFFF10F3A` 的 R4 为模式：R4 为 0 时返回替代码 `0x81AC`，非零时组合双字节码位。真实菜单的模式字节已追至 `0xFF8002`，但还需追出语言状态写入及运行值，才能判断中文双字节路径是否生效。

页头到绘制函数的独立调用点，以及目标设备语言设置返回的具体值，仍待确认；本文不据此宣称中文码位在真实页面可显示。原始反汇编文本可通过上述命令与 [`TraceMenu127.java`](../../tools/ghidra/TraceMenu127.java) 复现。脚本也会反汇编 getter 和写入 RAM 字节的函数范围。
