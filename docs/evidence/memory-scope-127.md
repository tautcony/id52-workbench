# 1.27 Memory Scope 模拟器实验

## PLUS 1.13 与 1.27 五模块包对照

从仓库根目录运行，首次运行先按仓库指南准备夹具。

```sh
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_bundle --fw 127 --out build/probes/127/hub-usage-v2
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --plus --extended --out build/probes/plus113/scope-final
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --bundle 127 --dat build/probes/127/hub-usage-v2/id52-bundle.dat --extended --out build/probes/127/scope-final
uv run --locked python -m unittest tests.core.test_memory_scope tests.peripherals.test_rf
```

PLUS 读取原厂 `52PLUSE113.dat`、配套 Sub-CPU 和 `52P_USA_240527.icf`。1.27 使用 `52_JPN_250909.icf`，界面为英文。两边使用相同模拟 RF 输入，启动 6500 ticks 后从快照分组测试，短按 100 ticks。主频段接收入口分别为 `0xFFF19989` 和 `0xFFF009AB`。各输出目录的 `sweeps.json` 记录槽号与频率的去重集合、采样 tick、标志低三位和 LCD 局部哈希。集合相同不能证明扫描时序相同。

- 7 个菜单窗口的裁剪图哈希相同。VFO 的 QUICK 有 Band Scope，MR 有 Memory Scope，均可选 Single Sweep 和 Continuous Sweep。扫描中从 SCOPE 按 QUICK 可见 Scope OFF、Single Sweep、Stop Sweeping，VFO 和 CALL 还提供 Scope Mode。
- 11 组扫频记录相同。VFO 以 5 kHz 步进覆盖 145.935 至 146.085 MHz。MR 的 146.010 和 440.000 MHz 位于槽 15、16，DIAL +1 后移至 14、15。单次和连续均命中两频点，再观察 2000 ticks 只有连续模式继续命中。Stop 和 OFF 均无后续命中，前者保留显示使能位。
- 通过 SET → Scope 选择 FIX，再将 Displayed Steps 从 ±15 改为 ±20。41 槽下两信道由 20、21 移至 19、20。两端当前配置的 Scope Mode 编辑器可选 Center、FIX、Scroll (FIX)，静态字符串表中的 Scroll (Center) 未在该配置中出现。

### 中文 QUICK 菜单复核

1.27 五模块包使用上述 EEPROM，启动 6500 ticks 后将界面和系统语言切到中文（实验中将 `0x3D684` 和 `0x3D683` 置 1）。先确认橙框所在频段的模式，另一频段可以同时显示 VFO。按 MENU、DOWN、ENT 打开频谱，橙框选中频谱时按 QUICK。

| 主频段与状态 | 可见选项 |
|---|---|
| MR 扫描中 | 关闭频谱、单次扫描、停止扫描 |
| MR 选择停止扫描，再按 QUICK | 关闭频谱、单次扫描、连续扫描 |
| VFO 或 CALL 扫描中 | 关闭频谱、频谱模式、单次扫描、停止扫描 |

VFO 进入“频谱模式”可选居中、固定、滚动（固定）。按 PLUS 手册第 15-2 页，Memory Scope 只使用居中模式。上面的 FIX 实验先设置 VFO/CALL 模式，再切到 MR，41 槽来自 Displayed Steps。安装汉化时，普通 QUICK 的“记忆频谱”和 SET 中的“频谱模式(VFO/CALL)”使用打包时的中文字库映射。

### 柱状显示与静噪门控核实

对 LCD 的 x=18…314、y=144…181 统计 RGB(57,109,148) 蓝色像素，并比较位置掩码。将上面两条频谱命令的 `--extended` 换成 `--squelch-ticks 0`，输出目录末段改成 `scope-zero-cli`，可复现仅当前进程生效的 31 槽对照。

早期版本仅移植了频率与调制切换，未同步 PLUS 采样状态机中的三处差异，导致旧模型 60 ticks 静噪延迟下 MR 柱高偏多：

1. **MR 静噪门控**（PLUS `0xFFEC51F4..0xFFEC5213` → 1.27 接入点 `0xFFEB69EF`）：两端均先读取 ARSSI（PLUS `1136[0x42068 + rx_band*0x18]`，1.27 `1132[0x41B18 + rx_band*0x18]`）并换算为 `0..8` 档柱高；随后 PLUS 检查当前频段是否处于 Memory Scope 支持模式（模式 0/2），若处于 MR/DR 且对应接收通道的静噪开启标志（PLUS `1128[0x42068 + rx_band*0x18]`，1.27 `1124[0x41B18 + rx_band*0x18]`）为 `0`，则同时将柱高与原始 RSSI 清零。VFO/CALL（模式 1）不经过该门控。其中单频段模式（PLUS `0x4BD6E`、1.27 `0x4BDFC` 非零）时 `rx_band = band ^ 1`，双频段时 `rx_band = band`。
2. **驻留时间查表**（PLUS `0xFFEC518A..0xFFEC519E` → `0xFFEBF68F`，1.27 接入点 `0xFFEB698C` → `0xFFE6F6CB`）：PLUS 在计算驻留时长时将“单频段或 Memory Scope”合并为同一快档判据；1.27 原函数 `0xFFE6F6CB` 返回值表完全一致（`0x0B / 0x33 / 0x1A / 0x10 / 0x07`），传入 `R2 = single_mode | is_memscope` 后与 PLUS 等价。
3. **下一槽驻留档位**（PLUS `0xFFEC5254..0xFFEC526E` → 1.27 接入点 `0xFFEB6A38`）：PLUS 在慢速分支写 `2`（32 ticks），否则在 Memory Scope 写 `1`（22 ticks）、VFO/CALL 写 `0`（13 ticks）；原版 1.27 仅在慢速分支写 `2`、其余写 `0`。

补齐上述三处逻辑后，以旧模型延迟 60 ticks 与 0 ticks 下所有画面的蓝色像素数与 `blue_sha256` 均与 PLUS 1.13 完全一致（含 41 槽 `fix` / `fix_dial` 均为 `0`）：

| 画面 | PLUS 旧模型 60 ticks | 1.27 修正前（60 ticks） | 1.27 修正后（60 ticks） | 延迟 0 时两边相同 |
|---|---:|---:|---:|---:|
| VFO | 912 | 912 | 912 | 912 |
| MR | 0 | 288 | 0 | 288 |
| DIAL +1 | 0 | 288 | 0 | 288 |
| 单次 | 72 | 264 | 72 | 264 |
| 连续 | 0 | 288 | 0 | 288 |
| 41 槽 FIX / DIAL +1 | 0 / 0 | 192 / 168 | 0 / 0 | — |

旧模型 60 ticks 下单次扫描出现 72 像素的原因也已确认：按 ENT 前设备已静置在 MR 00-00（146.010 MHz），`ANOISE` 静噪已开启，首槽 15 未触发重新调谐故通过门控；槽 16（440.000 MHz）触发重新调谐并关闭静噪 60 ticks，连续扫描折返后两槽均触发重新调谐，因而柱高为 0。模拟器默认延迟仍未经 PLUS 实机标定，且本对照尚未覆盖 DR 列表或真实射频信号。

### 板级 RF 注入与单频段瀑布图

上面的 `--extended` 命令还会恢复启动快照，长按 MAIN 1300 ticks 切至单频段，按 M_CALL 进入 MR，注入 146.010 MHz、带宽 4 kHz、强度 100 的单个信号。MENU、DOWN、ENT 后再运行 2200 ticks，保存 `single_band_mr.png`，清空注入后 1200 ticks 保存 `single_band_clear.png`。另加 `--squelch-ticks 60` 可复现旧行为，使用不同输出目录。

1.27 单频段 A 守候，B 轮扫。60 ticks 时 S 表有读数，但频谱没有蓝柱。把[板级静噪延迟](../hardware/subcpu.md)缩短到 5 ticks 后，单频段与双频段中心蓝柱均从 0 增至 192 像素（单频段取 y=144…189）。清空信号后均归零，单频段瀑布图仍保留历史点。四信号对照中 PLUS 和 1.27 的 VFO、MR、旋钮、单次和连续分别为 912、288、288、264、288 像素。

## 早期双模块实验记录

产物及截图位于 `build/probes/127/memory-scope/`。探针从 `memory-scope.dat` 回读启动，使用 `52_JPN_250909.icf` 生成的 EEPROM，6500 ticks 后保存快照。各组恢复同一起点，按键持续 100 ticks。用 `0xFFF009AB` 的 R1 记录固件交给接收路径的频率，R8 为 band，`byte[0x40118 + 76*band + 2]` 为槽号。探针不改信道数据。

- VFO 对照按 MENU、DOWN、ENT 打开 SCOPE。
- MR 先按 M_CALL，再执行相同操作，随后 DIAL +1。
- MR 也可按 QUICK，选 Memory Scope，进入 Single Sweep 或 Continuous Sweep。切换扫描方式前恢复同一菜单快照。

## 与 PLUS 地址的对应

[PLUS 静态分析](plus-screensaver-memoryscope.md) 的字段名需结合运行状态解释。1.27 中 `0xFFE98693` 按 `0x3BBD4 + 7016 + band` 解码。当前夹具按 M_CALL 后首频段字节从 23 变为 03，函数返回 **2**，进入分组步进分支。不能按静态分析的 MR 函数名直接选模式 0。1.27 的使能位在 `(0x3D738+band).bit2`，较 PLUS 的相对偏移小 1。

| 用途 | PLUS | 1.27 |
|---|---|---|
| 使能、槽数 | FFEC57D3、FFEC3F44 | FFEB593C、FFEB5830 |
| 活动组和信道 | FFE971FB、FFE971A3 | FFE98D1B、FFE98CC3 |
| 分组步进、无效判定 | FFE9CEB9、FFE9D2E2 | FFE9E8DF、FFE9EC65 |
| 分组频率、调制 | FFE9984B、FFE99854 | FFE9B300、FFE9B309 |
| 线性列表总数、搜索 | FFEFC72C、FFEF9E88 | FFEECFED、FFEEE23B |
| 线性列表频率、调制索引 | FFEFC8E0、FFEFCA4D | FFEED1A1、FFEED30E |

复用原来的逐槽调度、信号强度采样和 LCD。补丁在 `0xFFEB5BFF` 按当前槽返回频率，在 `0xFFF009A7` 和 `0xFFF009D8` 接入调制选择。中心槽读取当前频率，其他槽查表。无效槽返回 0，原固件校验后跳过。未开启或不支持的模式走原频率算法。保留每个频段的原厂 76 字节结构，独立为两个频段各分配 248 字节，堆起点推进到 `0x5F500`。新表从 `0x5F310 + band*248 + 22` 开始，每槽四字节。中心组号或信道、模式、槽数变化或扫描折返时重建。

QUICK 图层在 `0xFFF2A0E4` 按当前频段的模式选择 Band Scope 或 Memory Scope。仅在 Scope Mode 自身的可见性检查点 `0xFFE952B8` 隐藏不适用的选项。不能直接改写 `0xFFE95300`，Continuous Sweep 和 Stop Sweeping 共用该分支。SET 中 Scope Mode 的标题修改在迁移后的第 14 号描述符，保留原有编辑器。

## 观测与边界

原厂 MR 用 5 kHz 固定间隔扫频。补丁下 VFO 仍从 145.935 MHz 至 146.085 MHz 扫满 31 槽。MR 对照如下，其他槽均未进入接收频率分发点。

| 选中信道 | 槽 14 | 槽 15 | 槽 16 |
|---|---|---|---|
| 00-00 | 空 | 146.010 MHz | 440.000 MHz |
| 00-01 | 146.010 MHz | 440.000 MHz | 空 |

单测用合成 RAM 验证第二频段 41 槽、无效项跳过、不同调制以及模式 0 的线性列表。默认夹具的线性列表计数为 0，尚未验证真实 DR 数据。

已全固件对比核查 PLUS 的 DR 缓存排序列表机制，确认 **1.27 不存在该缓存结构**，无需为 1.27 移植 `memscope_fill_cached_list`：

- `MUL #0x38`（PLUS `DR_META_BASE = 0x000415E0` 步长）在 1.27 DR 模块 `0xFFEEC000..0xFFEEF800` 内命中 **0 处**。
- `MUL #0x124`（PLUS `DR_LIST_BASE = 0x07164CA0` 步长）在 1.27 全固件命中 **0 处**。
- `dr_decode_ch`（`0xFFEED360`，引用 `0x45FDC` 与 `0x3BBD4`）在 1.27 中存在同构代码，但有 **0 个调用点**；`dr_get_bank`（`0xFFEED395`，引用 `0x45FDC`）有 13 个调用点。
- `use_cached_list`（PLUS `0xFFEED756` 检查 `DR_META_BASE[band*0x38+52].bit7`）在 1.27 中无对应实现；1.27 仅存在线性列表路径（`0xFFEECFED` / `0xFFEEE23B` / `0xFFEED1A1` / `0xFFEED30E`）。

当前验证已通过 [rf.py](../../emu/hardware/board/rf.py) 在模拟器内实测 ARSSI 频谱柱高（`0..8` 档，`≤237` 为 0 档、`241` 起 1 档、`≥325` 满 8 档），未验证实机射频调谐。

本次回读的 DAT SHA-256 为 `b043a4cab9818db901cff6a8bd5d90975f8d377b32a4f80d77fc24ce20c12bca`。从 QUICK 子菜单同一快照选择两种扫描，按 ENT 后 1600 ticks 均命中两条存储频率。再观察 2000 ticks，单次无新增命中，连续仍命中两条。对应 `0x3D738` 分别为 5C、5F。
