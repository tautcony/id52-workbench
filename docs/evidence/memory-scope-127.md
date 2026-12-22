# 1.27 Memory Scope 模拟器实验

## scope-rx-v4 接收保护与显示修正

六模块 1.27 产物 `build/probes/127/scope-rx-v4/id52-bundle.dat`，SHA-256 `fc4efc35015d10365c7599a5fcff3be9502a61c8f1b23eecf0f0705c95a6205c`。后文 v3、guard 与 raw-display 为历史对照。

- 移除调谐锁存、硬件音调及三个软件静噪挂钩。回读 DAT 后核对原厂 `FFEFAAD9..FFEFB034`、`FFEFC84C..FFEFC884`、`FFEFE08C..FFEFE214`、`FFF009F8..FFF00CDC`、`FFF01702..FFF0182A` 和 `FFF6FD6A..FFF6FDE8` 六段字节一致。范围不含终点。保留扫描槽位调谐、空中心 RF 分发和 B 段 MR/DR 联合校验，VFO/CALL 和 A 段保留原校验路径。
- MR/DR 槽位经原厂换算已有非零柱高时保留柱高与 ARSSI。零格且静噪关闭时清除瀑布图底噪，无效槽沿用原厂清零路径。与 PLUS 有意不同，低于静噪门限的信号也可能显示。探针的 1.27 sweeping 字段取逻辑频段使能及扫描位，PLUS 仍取接收状态偏移 46。
- 默认 5 ticks 与人为延迟 60 ticks 两组，三轮的 146.010 MHz 和 440 MHz 均保留 4、8 格。60 ticks 组中六次有效采样有五次 +0x464 为 0。两组 MR、旋钮移动、连续扫描均为 288 个蓝像素，VFO 为 912。默认扩展探针通过单频段有信号与撤信号、冷启动脏 RAM、FIX 标记和旋钮清屏检查。
- 接收录音探针检查 A 段 +0x464、+0x466、+0x467。原厂与合包在普通 VFO 注入载波时均为 1/1/1，撤去后均为 0/0/0。合包另测 MR 扫描 → QUICK OFF → 回 VFO → REC Start/Stop，生成 23440 帧 WAV。射频模型仅提供载波，原厂和合包 PCM 均静音。双频 MR 扫描中有效槽位 +0x467 为 0，未证明扫描期间可以同时录音。真实听音、录音内容、DR 和弱信号仍待实机核对。

```sh
dir=build/probes/127/scope-rx-v4
run_scope_probe() {
  uv run --locked --isolated --python pypy3.11 python -m "$@"
}
run_scope_probe tools.apps.app_hub --all --out "$dir/id52-bundle.dat"
run_scope_probe tools.analysis.probe_memory_scope --bundle 127 --dat "$dir/id52-bundle.dat" --out "$dir/rf" --extended
run_scope_probe tools.analysis.probe_memory_scope --bundle 127 --dat "$dir/id52-bundle.dat" --out "$dir/delay" --squelch-ticks 60 --check-bars
run_scope_probe tools.analysis.probe_voice_recorder --qso-dat 52E127.dat --out "$dir/qso-stock"
run_scope_probe tools.analysis.probe_voice_recorder --qso-dat "$dir/id52-bundle.dat" --out "$dir/qso-bundle"
run_scope_probe tools.analysis.probe_voice_recorder --qso-dat "$dir/id52-bundle.dat" --out "$dir/qso-after" --after-scope
```

## PLUS 1.13 与 1.27 五模块包对照

从仓库根目录运行，首次运行先按仓库指南准备夹具。

```sh
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_bundle --fw 127 --out build/probes/127/hub-usage-v2
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --plus --extended --out build/probes/plus113/scope-final
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --bundle 127 --dat build/probes/127/hub-usage-v2/id52-bundle.dat --extended --out build/probes/127/scope-final
uv run --locked python -m unittest tests.tools.apps.test_memory_scope tests.emu.hardware.board.test_rf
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

### MR 旋钮切换信道移位与防清屏修正

早期版本在 MR 模式下转动 DIAL 切换信道会触发 4 次清屏（`0xFFEB5C51` / `0xFFEB5C69`）而非移位；旧探针在 `DIAL +1` 后等待了 `1400 + 2200 = 3600` ticks，连续扫描在清屏后重新扫完两个 MR 信道掩盖了该问题。已按 PLUS 1.13 补齐以下逻辑（`122 / 123 / 125 / 126 / 127` 全版本动态解析）：

1. **按信道序号移位**（`scope_shift_entry` `0xFFEB62B0` → `scope_shift_apply` `0xFFEB63A9`）：MR/DR 模式不再按 `|Δf| / step_hz` 换算移位量（跨段跳频 `≥ 100` 步必清屏），改为在已缓存槽表 `STATE + band*STRIDE + SLOTS` 中匹配新的 `CENTER(band)`（屏蔽字节 1 填充位 `& 0xFF00FFFF`），计算相对中心槽的偏移与方向 `(R10, R8)`，同步刷新槽表后直接复用原厂柱状/瀑布图移位与重绘路径；单次/停止扫描下也允许在频谱可见时移位（`scope_shift_gate` `0xFFEB6183`）。
2. **四处防清屏保护**：在 MR/DR 模式下跳过跨频段边界清屏（`scope_band_chk` `0xFFEB6679`）、初始化与主循环步进变化清屏（`scope_step_init` `0xFFEB601E`、`scope_step_loop` `0xFFEB67B8`）以及单频段切换清屏（`scope_sb_clear` `0xFFEB672F`，仍保留 `R14` 模式切换清屏）。
3. **强制居中模式**：MR/DR 下将 `scope_is_fix_ui` / `scope_is_scroll_ui` / `scope_is_fix` / `scope_is_scroll`（`0xFFEB58E4 / 0xFFEB58FC / 0xFFEB6134 / 0xFFEB614C`）统一返回 `0`，避免 VFO/CALL 设为 FIX 或 Scroll (FIX) 时破坏 MR 移位。

修正后，`probe_memory_scope.py` 新增了 MR `DIAL +1` 零清屏断言（`mr_dial_clears == 0`）和单次扫描停止后的 `single_dial` 移位留存断言。5 ticks 默认延迟下，PLUS 1.13 与 1.27 在 `vfo`（912）、`mr`（288）、`dial`（288）、`single`（264）、`continuous`（288）及全部菜单裁剪哈希完全一致，且 `mr_dial_clears` 均为 `0`（单次停止态 `single_dial` 两者均为 240 蓝像素：PLUS 移动光标、1.27 固定中心光标左移频谱柱）。

### 实机冷启动瀑布图花屏定位与修正

实机在 MR 模式下带“频谱已开启”状态冷启动时，瀑布图顶部数行为黑，其余行布满随机彩色花屏。原因有两层：

1. **固件补丁根因**：RX71M 启动段 `_INITSCT` 不会清零扩展 RAM 中的瀑布图缓冲区（`0x00FF9471`，`0x1338` 字节 = 40×123）。冷启动时 `0xFFEB5D03` 先写哨兵 `17[scope] = 0xFF`，若 EEPROM 已记录频谱开启（`7012[0x3BBD4+band].bit2 == 1`），`0xFFEB5ED6` 会直接跳过 `0xFFEB5CA5` 清屏，完全依赖 `0xFFEB5FF0` 在 `scope_step_init`（`0xFFEB6018..0xFFEB6020`）发现 `17[scope] == 0xFF` 时调用 `scope_clear_all`（`0xFFEB5C69` → `waterfall_clear` `0xFFEB5A6C`）完成首次清零。前一版 `sinit_pc` 在 MR/DR 模式下无条件跳过了该调用，导致冷启动时 `0x00FF9471` 从未清零，上电 SRAM 脏数据直接显示为花屏。
2. **模拟器漏检原因**：`emu/core/memory.py` 将 `ram_high`（`0x00FF0000..0x00FFFFFF`）初始化为全 `0`，且原探针仅测“关闭 → 打开”，未测“EEPROM 已开启频谱 + 脏扩展 RAM”冷启动。

修复方式：将 `sinit_pc` 挂钩前移 2 字节至 `scope_step_init - 2`（`0xFFEB601C`，五个支持版本 `122 / 123 / 125 / 126 / 127` 均为 `MOV.B R1, [R15]` `c3 f1`），先读取旧值 `MOVU.B [R15], R14` 再写入新步进；若旧值为 `0xFF`（冷启动未初始化哨兵），即使在 MR/DR 模式下也照常执行 `scope_clear_all` 清零瀑布图与峰值缓冲；仅在已初始化（`!= 0xFF`）后才屏蔽 MR/DR 步进变化清屏。同时在 `probe_memory_scope.py`（`--extended`）和 `tests/tools/apps/test_memory_scope.py` 中补充了预污染 `ram_high` 的 MR 冷启动清零回归校验，新包 `build/probes/127/hub-usage-v2/id52-bundle.dat` 在脏扩展 RAM 冷启动下于 tick 369 触发 `waterfall_clear`，瀑布图残留脏字节为 `0`，且随后 MR `DIAL +1` 清屏次数仍为 `0`。

### 旧包 hub-usage-v2 的显示与静噪修正（后续修正见文末）

按 PLUS 1.13 进一步核对并补齐了剩余 9 处挂钩（`122 / 123 / 125 / 126 / 127` 全版本动态解析，新增辅助代码位于 `UPDATE` 之后的空闲洞 `0x1A828C..0x1A8387`，共 251 字节）：

1. **补全 4 处直读 Scope Mode 位点强制 Center（`0`）**：挂钩 `scope_mode_ui_line`（`0xFFEB591A`，LCD 中心灰线/绿色 FIX 标记线）、`scope_mode_cursor_src`（`0xFFE89D32`，LCD 光标来源选择）、`scope_mode_band_clr`（`0xFFEB64E7`，切段清屏）与 `scope_mode_cursor_wr`（`0xFFEB6BB8`，光标槽位写回），消除 VFO 设为 `FIX / Scroll (FIX)` 时进入 MR 导致中心灰线消失并错画绿色 FIX 标记线的问题。
2. **补全 5 处扫频期静噪、音调与空信道路径**：
   - `scope_empty_rf_guard`（`0xFFF00933`）与 `scope_sq_empty_ch`（`0xFFEFAEC2`）：MR/DR 扫描中若当前中心信道为空（`freq == 0`），允许按实际调谐的槽位继续 RF 分发与静噪判定（对照 PLUS `0xFFF198F6` / `0xFFF13B44`）。
   - `scope_tone_hw_bypass`（`0xFFF00B7D`）与 `scope_sq_tone_bypass`（`0xFFEFAF03`）：扫频接收通道跳过 TSQL/DTCS 音调静噪限制，避免前景信道开了音调静噪导致邻近 FM 信道柱高恒为 0；单频段双接收机互换（`ram_sb_swap != 0`）时通过 `is_rx_ms_sweeping` 区分前景听音接收机（`rx_band == main_band`，保持原有音调与模式逻辑）和后台扫频接收机（`rx_band != main_band`，启用绕过）。
   - `scope_sq_mode_chk`（`0xFFEFAF12`）：扫频接收通道的静噪模式判断改为读取当前调谐槽位调制 `9[ram_rx_base + rx_band*0x30]`，而非前景频段调制 `fn_fc84c`，避免前景信道为 DV 模式时误按 DV 静噪逻辑吞掉邻近 FM/AM 槽位柱高（对照 PLUS `0xFFF13BD2`）。

重打五合一合包 `build/probes/127/hub-usage-v2/id52-bundle.dat`（SHA-256 `cad32aa83d9bf52a9ff0b100eddc7fc21675f32678938a276ddf3436a4ad31e8`），`tests/tools/apps/test_memory_scope.py`（15 项单测）、`probe_bundle` 全套烟雾测试及 `probe_memory_scope --bundle 127 --extended`（含 `fix_mr_green_marker_pixels == 0`、`mr_dial_clears == 0`、`cold_boot_wf_dirty_bytes == 0`）均通过。

## 早期双模块实验记录

产物及截图位于 `build/probes/127/memory-scope/`。探针从 `memory-scope.dat` 回读启动，使用 `52_JPN_250909.icf` 生成的 EEPROM，6500 ticks 后保存快照。各组恢复同一起点，按键持续 100 ticks。用 `0xFFF009AB` 的 R1 记录固件交给接收路径的频率，R8 为 band，`byte[0x40118 + 76*band + 2]` 为槽号。探针不改信道数据。

- VFO 对照按 MENU、DOWN、ENT 打开 SCOPE。
- MR 先按 M_CALL，再执行相同操作，随后 DIAL +1。
- MR 也可按 QUICK，选 Memory Scope，进入 Single Sweep 或 Continuous Sweep。切换扫描方式前恢复同一菜单快照。

## 与 PLUS 地址的对应

[PLUS 静态分析](id52plus-screensaver-scope.md) 的字段名需结合运行状态解释。1.27 中 `0xFFE98693` 按 `0x3BBD4 + 7016 + band` 解码。当前夹具按 M_CALL 后首频段字节从 23 变为 03，函数返回 **2**，进入分组步进分支。不能按静态分析的 MR 函数名直接选模式 0。1.27 的使能位在 `(0x3D738+band).bit2`，较 PLUS 的相对偏移小 1。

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

## PLUS 1.13 与 1.27 旧包 hub-usage-v2 的 B 段校验反例

使用上文 SHA-256 为 `cad32aa8…31e8` 的合包。单独调用 RX 校验函数，初始 RAM 为模拟器默认值，不启动、不加载 EEPROM。PLUS 在 `FFEC412A` 取槽位模式后调用 `FFEAD2EF(1, mode, freq)`，1.27 在 `FFEB5FC5` 只调用 `FFE6D673(freq, 1, 0, 0)`。两处调用者均以返回值等于 0 为通过。

```sh
uv run --locked python - <<'PY'
from pathlib import Path
from tools._id52.dat import unpack
from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus

for path, pc in [('52PLUSE113.dat', 0xFFEAD2EF),
                 ('build/probes/127/hub-usage-v2/id52-bundle.dat', 0xFFE6D673)]:
    rom = unpack(Path(path).read_bytes())[0][0][1].rjust(0x200000, b'\xff')
    mem = MemoryBus(rom, b'')
    cpu = RxCpu(mem)
    cpu.breakpoints.add(0x12340)
    for freq in (145000000, 146010000, 433000000):
        results = []
        for mode in range(6):
            cpu.pc = pc
            cpu.r[0] = 0x7effc
            mem.write_u32(cpu.r[0], 0x12340)
            args = (1, mode, freq, 0) if pc == 0xFFEAD2EF else (freq, 1, 0, 0)
            for i, value in enumerate(args, 1):
                cpu.r[i] = value
            assert cpu.run(50000) == 'breakpoint'
            results.append(cpu.r[1])
        print(path, freq, results)
PY
```

三组频率结果相同。按模式编号 0 到 5 排列，PLUS 返回 `[0,0,1,1,1,0]`，1.27 固定参数重复六次均返回 0。下文用分组 MR 列表验证修正后的校验入口。真实 DR 列表仍待实测。

## scope-parity-v3 的 B 段与静噪修正

1.27 五合一包为 `build/probes/127/scope-parity-v3/id52-bundle.dat`，SHA-256 为 `63a52d524790eec2fe661212457dfb029f33b6ba92731617fda01f440d0c1eed`。旧包保留用于对照。以下地址限 1.27。122、123、125、126 也已动态定位并通过四模块构建与回读检查。

- B 段从 `FFEB5FAB` 分流，同槽读取频率和模式，调用原厂 `FFEB1D8E(1, mode, freq)`，返回零表示通过。A 段仍走原厂路径。分组 MR 单测覆盖上文三个频率和六个模式，结果与 PLUS 一致。
- 调谐时在 `FFF00A39` 锁存物理接收机的扫描状态。PLUS 的接收状态偏移 45、46、36 分别对应 1.27 偏移 41、插件缓存 `0x5F318 + rx`、偏移 32。偏移 41 由原厂 `FFEB589D` 提供，偏移 32 由 `FFF00C3D` 调用 `FFE70B53` 读取设置字节 7012 的 bit7。锁存字节位于首个缓存头的空闲区，启动清零，不增加 RAM 分配。
- 软件音调旁路要求偏移 41 为零、锁存非零且偏移 32 为零。空中心信道时允许使用接收频率的条件是锁存非零、偏移 32 为零且实际频率非零。静噪评估按 PLUS `FFF13BD2` 始终读取接收状态偏移 9，包括非扫描期。
- 硬件音调分发按 PLUS `FFF19B65..FFF19B9C` 先排除单频段扫描互换，再按单双频和主频段映射检查扫描状态及 bit7。单测覆盖两种主频段、互换、STOP 后最后一槽和下一次调谐，以及前景与实际调制冲突。

从仓库根目录复现。两个机型均冷启动 6500 ticks，沿用各自的 ICF，使用探针默认 RF 信号和 5 tick 静噪延迟。

```sh
out=build/probes/127/scope-parity-v3
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_bundle --fw 127 --out "$out"
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --plus --out "$out/plus113"
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --bundle 127 --dat "$out/id52-bundle.dat" --out "$out/rf" --extended
uv run --locked python -m unittest tests.tools.apps.test_memory_scope tests.tools.apps.test_app_startup tests.tools.apps.test_app_info
```

在 PLUS `FFEC51F4/FFEC5213` 和 1.27 `FFEB69EF/FFEB69F3` 记录门控前后状态，见各探针输出的 `mr_samples.json`。三轮中槽 15（146.010 MHz）瀑布图输入字节为 125、柱高 4，槽 16（440 MHz）为 215、柱高 8。六次有效采样除 tick 外全部记录字段一致。PLUS 空槽跳过门控入口，1.27 另有 90 次空槽经过入口，输出均为零。扩展测试中 MR 旋钮清屏次数、FIX 绿色像素、冷启动瀑布图残留均为零。

上述逐槽对照仅覆盖默认双频 MR。实机音调解码、真实 DR 中继数据、不同接收机互换时序和非扫描 DV 听音仍需独立验证。

### 实机全黑反馈后的显示门控对照

实机反馈频谱全黑，尚未确认机型设置、实际刷入包、VFO 是否同样受影响或实机静噪时延。1.27 五合一 v3 和六模块 `build/probes/127/bundle/id52-bundle.dat`（SHA-256 前缀 `c58435e8`）的 Memory Scope 代码区和挂钩相同。旧版也有静噪显示门控，不能据此认定 v3 新增逻辑导致全黑。

仅为定位问题，`--raw-display` 从指定合包生成单独的 `scope-raw.dat`，将 `FFFA8B32` 的 BNE.B 改为 BRA.B（21 → 2E），跳过 R13/R12 清零。核对两包均只有这一字节变化，组件 2 至 4 不变。此选项允许显示静噪关闭时的底噪，偏离 PLUS 的门控规则，不修改默认构建。

```sh
out=build/probes/127/black-review
probe_scope_black() {
  uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --bundle 127 "$@"
}
src=build/probes/127/scope-parity-v3/id52-bundle.dat
probe_scope_black --dat "$src" --squelch-ticks 60 --out "$out/v3-delay"
probe_scope_black --dat "$src" --squelch-ticks 60 --raw-display --out "$out/raw-delay"
probe_scope_black --dat build/probes/127/bundle/id52-bundle.dat --raw-display --out "$out/six"
```

五合一延迟 60 ticks 对照中，两槽原始柱高均为 4、8。首轮首槽静噪已开，此后五个有效样本静噪均未开，原包把这五个样本清零。对照包保留了全部六次柱高。MR、DIAL、连续扫描蓝像素均由 0 恢复为 288，VFO 均为 912。六模块对照包通过默认 5 ticks 探针。延迟 60 ticks 是人为控制条件，不能反推实机时延。若对照包在相同已知信号下恢复，则追踪静噪与采样时序。若仍全黑或 VFO 也异常，则优先检查实际调谐、ARSSI 和 LCD 写入。

### 接收、听音与 QSO 录音回归

实机随后报告收听和接收录音也受影响。v3 和上述显示对照包在关闭频谱时也会从接收状态偏移 9 取调制，绕开原厂 `FFEFC84C` 的模式选择。人工构造前景 DV、接收状态 FM 时，v3 走 FM 分支，原厂返回 DV。该偏差已确认，尚不能据此认定实机音频故障的唯一原因。

当前源码要求受支持的 MR/DR、频谱开启、正在扫描、接收机调谐锁存均成立，才允许软件静噪用槽位状态。单频段扫描互换时排除前景接收机。STOP 后即使调谐锁存仍在，恢复原厂频率、音调与模式判定。这项接收保护优先于 v3 对 PLUS 状态机的逐指令模仿。

实机隔离优先用原厂 1.27，或从原厂重新生成移除整个 Memory Scope 的回退包。下列 six、five 代表原先的模块总数。回读核对两包的 `FFEFAE80..FFEFB000`、`FFEFC84C..FFEFC890`、`FFF008B1..FFF00D00`、`FFEB5800..FFEB6C00` 均与原厂相同。

```sh
dir=build/probes/127/rx-recovery
uv run --locked id52 bundle --skip mem_scope --out "$dir/six/id52-bundle.dat"
uv run --locked id52 bundle --skip mem_scope,sd_dump --out "$dir/five/id52-bundle.dat"
uv run --locked id52 bundle --all --out "$dir/guard/id52-bundle.dat"
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_voice_recorder --qso-dat "$dir/six/id52-bundle.dat" --out "$dir/qso-six"
```

1.27 默认 EEPROM，内存 FAT32 卡，11400 ticks 后向 146.010 MHz 注入强度 100 的载波。通过 QUICK 的 REC Start 和 REC Stop 录制接收音频。原厂、移除 Memory Scope 的 six、v3 和 guard 均可打开 BUSY 并生成 8 kHz 单声道 16 位 WAV。四者 PCM 均全零。射频探针只注入载波强度，未提供调制语音，此结果只能验证文件和录音控制流程。真实听音、静噪切换时录音分段及 WAV 内容均待实机对照。

### 伪 C 复核：频谱与接收录音使用不同状态

本节更正早期“音调或 DV 判定直接清零频谱”的推断。使用 `build/pseudoc/{127,plus113}` 原厂骨架定位调用者。骨架会将部分 MOV、SCxx 等指令变为注释，也会合并相邻函数（如 1.27 的 FFEFAB83），应以原始 RX 指令和执行结果为准。

1.27 令 `S = 0x41B18 + rx*0x18`、`F = 0x4F0B9 + rx`。FFEFE08C 在同一次调用中写入多个不同阶段的结果。

| 快照 | 来源及消费者 |
| --- | --- |
| S+0x464 | FFEFAAED 取 F.bit7。FFF01703 在 FFF01813 经 FFEFAAD9 更新它，FFEFAFB9 的禁用路径也可将其清零。补丁门控读此字节。PLUS 对应 FFF16ECC 从 FFF13732 取 bit7 写 +0x468，FFEC5208 读取。 |
| S+0x466 | FFEFAB74 取 F.bit5，正常启用分支经 FFEFAE7D、FFEFAB5C 更新。 |
| S+0x467 | FFEFAEF8 评估音调和 DV，FFEFAB83 写 F.bit4。FFEFABAA 综合 bit4、+0x466 和其他条件得到此字节。QSO 路径 FFF6DA64 → FFF6FD6A → FFEFAAC9 读取它。 |

原厂 FFEB6EDB 路径先执行 FFEFE1C9 更新快照，再经 FFEFB8BF、FFEFB889 调用 FFEFAFB9。不能假设同一轮后算出的 bit4 已反映到先前的快照。PLUS FFEC51B9 校验失败也会直接跳到 FFEC520F 清零，跳过 ARSSI 和静噪门控。

独立 RX CPU 复现，未启动，频谱关闭，固定 bit7 和 bit5 为 1，其他状态为初始值。依次执行模式评估、结果写入和快照更新。

```sh
uv run --locked python - <<'PY'
from pathlib import Path
from tests.tools.apps.test_memory_scope import MemoryScopeTests
from tools.apps import memory_scope as ms
for f in ('52E127.dat','build/probes/127/scope-parity-v3/id52-bundle.dat','build/probes/127/rx-recovery/guard/id52-bundle.dat'):
 t=MemoryScopeTests();t.rom=ms.dat.unpack(Path(f).read_bytes())[0][0][1]
 for front,tuned in [(0,5),(5,0),(0,0),(5,5)]:
  t.setUp();m=t.mem
  m.write_u8(0x4f0b9,0xa0)
  m.write_u8(0x4b524+775,front)
  m.write_u8(0x41b18+9,tuned)
  v=t.call(0xfaef8)
  t.cpu.r[2]=0;t.call(0xfab83,v)
  t.call(0xfe08c)
  print(f,front,tuned,v,hex(m.read_u8(0x4f0b9)),m.read_bytes(0x41b18+1124,4).hex())
PY
```

前景/接收状态模式分别为 FM/DV、DV/FM 时，+0x467 在原厂和 guard 分别为 1、0，v3 分别为 0、1。两者均为 FM 或均为 DV 时三个版本一致。全部 12 组 +0x464 恒为 1。此实验只证明模式冲突的后果，未证明实机发生了这种冲突。

原厂 1.27 录音对照沿用上一节默认 ICF、载波和按键。无干预时生成 WAV。以下干预仅在 FFF6FD6E 调用返回处将 R1 清零，不改全局快照。A 段原返回值 1、B 段 0，各命中 787 次。画面仍有满格信号，录音指示变为暂停，停止时 /ID-52/Voice 为空，探针在期望唯一目录处报 ValueError。这只验证该配置下读值会影响录音建档，无法证明扬声器音频或录音内容。

```sh
uv run --locked --isolated --python pypy3.11 python - <<'PY'
from tools.analysis import probe_voice_recorder as q
from pathlib import Path
from collections import Counter
real=q.EmuSession
hits=Counter()
def make(*a,**kw):
 s=real(*a,**kw)
 def force(c,m):
  hits[(c.r[6], c.r[1])]+=1
  c.r[1]=0
  return False
 s.hooks.register(0xfff6fd72,force)
 return s
q.EmuSession=make
out=Path('build/probes/127/qso-audit/forced')
try: q.probe_qso(Path('52E127.dat'),out)
finally: print(hits)
PY
```
