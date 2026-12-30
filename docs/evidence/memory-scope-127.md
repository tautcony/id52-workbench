# 52E 1.27 存储频道频谱

[`mem_scope`](../../tools/apps/memory_scope/__init__.py)在 MR/DR 中按信道列表扫描，在 VFO/CALL 中沿用原厂频率步进。频谱柱高、静噪状态和 QSO 录音各有独立判据。模拟器已验证 MR 调谐、显示与退出后的录音控制。实机弱信号、听音、录音内容和真实 DR 列表仍缺独立验证。

## 菜单与模式

在主频段按 MENU、DOWN、ENT 进入频谱。橙框选中频谱时按 QUICK。普通 QUICK 中 VFO 对应 Band Scope，MR 对应 Memory Scope。

| 主频段与状态 | 可见选项 |
|---|---|
| MR 扫描中 | 关闭频谱、单次扫描、停止扫描 |
| MR 选择停止扫描，再按 QUICK | 关闭频谱、单次扫描、连续扫描 |
| VFO 或 CALL 扫描中 | 关闭频谱、频谱模式、单次扫描、停止扫描 |

VFO 进入“频谱模式”可选居中、固定、滚动（固定）。按 PLUS 手册第 15-2 页，Memory Scope 只使用居中模式。`SET → Scope → Displayed Steps` 决定槽数。VFO/CALL 选 FIX 后切到 MR，MR 仍居中。安装汉化时，普通 QUICK 的“记忆频谱”和 SET 中的“频谱模式(VFO/CALL)”使用打包时的中文字库映射。

`0xFFF2A0E4` 根据当前频段选择 QUICK 标签。`0xFFE952B8` 控制 Scope Mode 可见性。`0xFFE95300` 由 Continuous Sweep 和 Stop Sweeping 共用。设置表第 14 号描述符保留原厂编辑器。

## 扫描与调谐

`0xFFE98693` 读取 `0x3BBD4 + 7016 + band`。默认 ICF 按 M_CALL 后首频段字节从 `0x23` 变为 `0x03`，函数返回 2，使用分组列表。模式 0 使用线性列表。使能位为 `(0x3D738 + band).bit2`。

- 原厂结构每频段 76 B，槽号在 `0x40118 + 76 × band + 2`。缓存每频段 248 B，槽表从 `0x74110 + 248 × band + 0x16` 开始，每槽 4 B。中心组号、信道、模式、槽数变化或扫描折返时重建。
- `0xFFEB5BFF` 返回当前槽频率，`0xFFF009A7`、`0xFFF009D8` 选择调制。中心槽使用当前频率，其余查表。无效槽返回 0，原厂校验后跳过。观察 `0xFFF009AB` 的 R1 和 R8 可得到频率与频段。
- B 段 MR/DR 在 `0xFFEB5FAB` 取同一槽的频率和模式，调用 `0xFFEB1D8E(1, mode, freq)`。返回 0 表示通过。145、146.010、433 MHz 在模式 0 至 5 的结果均为 `[0,0,1,1,1,0]`。A 段和 VFO/CALL 使用原校验。
- `0xFFEB698C` 调用 `0xFFE6F6CB`，单频段或存储频谱使用快档。`0xFFEB6A38` 的慢速、存储和 VFO/CALL 档位分别为 2、1、0，对应 32、22、13 ticks。

### 频率与槽位

VFO 以 5 kHz 步进覆盖 145.935 至 146.085 MHz。默认分组的 31 槽 MR 只有以下两条频率进入接收分发点。

| 选中信道 | 槽 14 | 槽 15 | 槽 16 |
|---|---|---|---|
| 00-00 | 空 | 146.010 MHz | 440.000 MHz |
| 00-01 | 146.010 MHz | 440.000 MHz | 空 |

切到 ±20 后共 41 槽，DIAL +1 使两信道由 20、21 移到 19、20。单次和连续扫描均命中两信道，再观察 2000 ticks 只有连续模式重复命中。Stop 保留显示使能位，OFF 关闭显示。

### 与 PLUS 1.13 的函数对应

| 用途 | PLUS | 1.27 |
|---|---|---|
| 使能、槽数 | FFEC57D3、FFEC3F44 | FFEB593C、FFEB5830 |
| 活动组和信道 | FFE971FB、FFE971A3 | FFE98D1B、FFE98CC3 |
| 分组步进、无效判定 | FFE9CEB9、FFE9D2E2 | FFE9E8DF、FFE9EC65 |
| 分组频率、调制 | FFE9984B、FFE99854 | FFE9B300、FFE9B309 |
| 线性列表总数、搜索 | FFEFC72C、FFEF9E88 | FFEECFED、FFEEE23B |
| 线性列表频率、调制索引 | FFEFC8E0、FFEFCA4D | FFEED1A1、FFEED30E |

[PLUS 静态分析](id52plus-screensaver-scope.md)中的 DR 排序缓存不适用于 1.27。默认夹具的线性列表为空，模式 0 的覆盖来自合成 RAM。静态依据如下。

- `MUL #0x38`（PLUS `DR_META_BASE = 0x000415E0` 步长）在 1.27 DR 模块 `0xFFEEC000..0xFFEEF800` 内命中 **0 处**。
- `MUL #0x124`（PLUS `DR_LIST_BASE = 0x07164CA0` 步长）在 1.27 全固件命中 **0 处**。
- `dr_decode_ch`（`0xFFEED360`，引用 `0x45FDC` 与 `0x3BBD4`）在 1.27 中存在同构代码，但有 **0 个调用点**；`dr_get_bank`（`0xFFEED395`，引用 `0x45FDC`）有 13 个调用点。
- `use_cached_list`（PLUS `0xFFEED756` 检查 `DR_META_BASE[band*0x38+52].bit7`）在 1.27 中无对应实现；1.27 仅存在线性列表路径（`0xFFEECFED` / `0xFFEEE23B` / `0xFFEED1A1` / `0xFFEED30E`）。

## 显示与接收状态

1.27 从 `S = 0x41B18 + rx × 0x18` 的 `+0x46C` 取 ARSSI。单频段扫描时 `rx = band ^ 1`，双频段时 `rx = band`。原厂换算为 0 至 8 格，实测 ARSSI ≤237 为 0 格、241 起为 1 格、≥325 为满格。

`0xFFEB69EF` 保留已测得的非零柱高和 ARSSI。柱高为零且静噪关闭时清除瀑布图底噪，无效槽按原厂路径清零。PLUS 的 `0xFFEC51F4..0xFFEC5213` 在静噪关闭时也清除非零柱高，两机在静噪滞后时可能显示不同结果。

### 旋钮、居中与首次清屏

- `0xFFEB62B0` 在缓存槽表中匹配新中心，按 `0xFF00FFFF` 屏蔽填充字节，计算相对中心的信道位移。`0xFFEB63A9` 执行原厂柱状图与瀑布图移位。`0xFFEB6183` 也允许停止扫描时移动可见频谱。
- MR/DR 使用居中模式。模式判定位于 `0xFFEB58E4`、`0xFFEB58FC`、`0xFFEB6134`、`0xFFEB614C`。中心线、光标来源、切段清屏和光标回写分别位于 `0xFFEB591A`、`0xFFE89D32`、`0xFFEB64E7`、`0xFFEB6BB8`。
- 瀑布图缓冲区从 `0x00FF9471` 开始，大小 `0x1338`（40 × 123 B）。启动时 `0xFFEB5D03` 写入 `17[scope] = 0xFF`。`0xFFEB601C` 在更新步进前检查该哨兵，首次初始化经 `0xFFEB5C69 → 0xFFEB5A6C` 清空瀑布图与峰值。此规则也适用于 EEPROM 记录频谱已开启的冷启动。
- 初始化完成后，MR/DR 抑制跨段、步进变化与单频段切换引起的清屏。对应检查点为 `0xFFEB6679`、`0xFFEB601E`、`0xFFEB67B8`、`0xFFEB672F`。模式切换仍可触发清屏。

### 接收与录音

频谱模块保留原厂调谐锁存、音调和软件静噪处理。空中心信道允许有效槽进入 RF 分发。令 `F = 0x4F0B9 + rx`，`0xFFEFE08C` 写入的快照字段用途如下。

| 快照 | 来源及消费者 |
| --- | --- |
| S+0x464 | FFEFAAED 取 F.bit7。FFF01703 在 FFF01813 经 FFEFAAD9 更新它，FFEFAFB9 的禁用路径也可将其清零。零格时的底噪判定读取此字节。PLUS 对应 FFF16ECC 从 FFF13732 取 bit7 写 +0x468，FFEC5208 读取。 |
| S+0x466 | FFEFAB74 取 F.bit5，正常启用分支经 FFEFAE7D、FFEFAB5C 更新。 |
| S+0x467 | FFEFAEF8 评估音调和 DV，FFEFAB83 写 F.bit4。FFEFABAA 综合 bit4、+0x466 和其他条件得到此字节。QSO 路径 FFF6DA64 → FFF6FD6A → FFEFAAC9 读取它。 |

原厂 FFEB6EDB 路径先执行 FFEFE1C9 更新快照，再经 FFEFB8BF、FFEFB889 调用 FFEFAFB9。不能假设同一轮后算出的 bit4 已反映到先前的快照。PLUS FFEC51B9 校验失败也会直接跳到 FFEC520F 清零，跳过 ARSSI 和静噪门控。

普通 VFO 注入载波时，原厂与合包 A 段三个字段均为 1/1/1，撤去载波后为 0/0/0。双频 MR 扫描有效槽的 `+0x467` 为 0。仅在原厂 `0xFFF6FD72` 将录音路径的读取结果置零时，信号表仍满格，录音暂停且没有建档。这项对照只说明该读值影响建档。

## 验证条件与结果

52E 1.27 使用 `52_JPN_250909.icf`，PLUS 1.13 使用 `52P_USA_240527.icf`。启动 6500 ticks 后从同一快照分组测试，短按 100 ticks。`sweeps.json` 记录槽位与频率集合、时刻、标志和 LCD 哈希。`mr_samples.json` 记录逐槽采样。集合相同无法证明时序相同。

| 项目 | 模拟器结果 |
|---|---|
| 5 ticks 与 60 ticks 静噪延迟 | 三轮 146.010 MHz、440 MHz 分别保持 4 格、8 格。60 ticks 组中六次有效采样有五次 `+0x464` 为 0 |
| 双频显示 | 统计 LCD x=18…314、y=144…181 的 RGB(57,109,148) 像素，两组 VFO 均为 912，MR、DIAL +1 和连续扫描均为 288 |
| 单频显示 | 长按 MAIN 1300 ticks，进入 MR，注入 146.010 MHz、4 kHz、强度 100 的载波。撤去信号后中心柱归零，瀑布保留历史点 |
| 画面状态 | 预填脏 RAM 后冷启动，残留脏字节为 0。MR 旋钮清屏次数与绿色 FIX 标记像素均为 0 |
| QSO 控制 | MR 扫描 → QUICK OFF → VFO → REC Start/Stop，生成 23,440 帧 WAV。模型仅注入载波，原厂与合包 PCM 均静音 |

60 ticks 是人为延迟。上述结果无法推断实机的静噪时延、弱信号表现、录音音质或扫描期间能否同时录音。

```sh
dir=build/probes/127/memory-scope-check
run_scope_probe() {
  uv run --locked --isolated --python pypy3.11 python -m "$@"
}
run_scope_probe tools.apps.app_hub --base 52E127.dat --with screensaver,mem_scope,game_2048,app_info,zh_cn,sd_loader --out "$dir/id52-bundle.dat"
run_scope_probe tools.analysis.probe_memory_scope --bundle 127 --dat "$dir/id52-bundle.dat" --out "$dir/rf" --extended
run_scope_probe tools.analysis.probe_memory_scope --bundle 127 --dat "$dir/id52-bundle.dat" --out "$dir/delay" --squelch-ticks 60 --check-bars
run_scope_probe tools.analysis.probe_voice_recorder --qso-dat 52E127.dat --out "$dir/qso-stock"
run_scope_probe tools.analysis.probe_voice_recorder --qso-dat "$dir/id52-bundle.dat" --out "$dir/qso-bundle"
run_scope_probe tools.analysis.probe_voice_recorder --qso-dat "$dir/id52-bundle.dat" --out "$dir/qso-after" --after-scope
```

单元测试使用 `uv run --locked python -m unittest tests.tools.apps.test_memory_scope tests.emu.hardware.board.test_rf`。PLUS 对照命令为 `uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --plus --extended --out build/probes/plus113/scope-check`。
