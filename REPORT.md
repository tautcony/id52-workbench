# ID-52 简体中文菜单 · 第一轮离线原型报告

**范围**：`SET > Display` 单页，从菜单项到屏幕字形的完整链路。
**性质**：离线验证。未刷入实机，未做整机翻译。产物是脚本、词表、截图、证据与本文。

---

## 0. 一句话结论

**简体字能走通绘制链路。** 固件的字符解码器只校验前导字节（`0x81–0x9F` / `0xE0–0xEF`）、**完全不校验尾字节**，因此可以把简体字形塞进 JIS 外字区的空槽并用非标准码位驱动；`设置 > 显示` 这一页的 7 条中文**全部能装进原厂槽位，不需要任何重定位**；英文分支渲染结果与原厂**逐字节相同**。

阻塞点不在固件机制，而在字体覆盖率与实机确认：本页 17 个汉字里 6 个（设、显、对、语、统、频）在 Shift-JIS 里根本没有码位，必须自造字形。已用 Noto Sans SC（OFL 1.1）补上，代价 **1,860 字节**。

---

## 1. 基线锁定

### 1.1 输入与版本

| 项目 | 值 |
|---|---|
| 原厂固件 | `52E127.dat`，ID-52A/E **1.27** |
| 大小 / SHA-256 | 8,875,891 B / `e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce` |
| component1（主控 RX，2 MiB） | `75bee0f8cd4ee512d83a22c27ad9d9881ac40e5c4abab40137bcb2902783a1ad` |
| component4（NOR，16 MiB） | `ab2e0c1535faffc23d36bc49a85c07a7a96ad037ead93fbffe2b9fb5f754ff94` |
| 解包工具 | `tools/id52_unpack.py`（本仓库），产物 `build/127/` |

`52E127.dat` 全程只读，未修改。

### 1.2 参考项目

| 项目 | 锁定值 |
|---|---|
| ID52Mod | commit `a7803967f0d613e22f176d7c25ae0ab36b7714e1`（2026-12-08，merge PR #70） |
| 其离线测试 | `python3 -m unittest discover -s tests` → **169 passed, 3 skipped**（跳过项均因未装 CairoSVG，与固件无关） |
| 其俄文 proof | `tools/id52_research.py menu-proof` 在 1.27 上跑通，产物 `build/zh/ref_id52mod/menu.png` |
| 其语言选择器原型 | `language-menu` 跑通，产物 `build/zh/ref_langmenu/`（含 `index.html` 与 4 张 PNG） |

补充：ID52Mod 的 `read_fonts()` 用 component1 的 SHA-256 硬校验 1.26/1.27，本机这份 1.27 直接通过，说明输入与其研究记录是同一个文件，不是近似件。

> 日版与 PLUS 未评估。本轮只覆盖 `52E127.dat`（ID-52E 1.27）。

### 1.3 「设置 → 显示」的测试入口选择

参考项目**没有**现成的 `SET > Display` 页面回归测试——它的 UI 测试是数据层（`LABEL_POINTERS` 指针所有权、字节预算）和组件层（patch 可逆、回归门槛），不含逐页渲染。它的 `menu-proof` 是通用渲染器，靠一份 JSON 指定标题与行，**只要提供固件里真实存在的英文串偏移即可复用**。

因此本轮选择：**沿用 `menu-proof` 的渲染思路，但自己实现页面驱动器**（`tools/id52_zh_proto.py`），理由有三：

1. `menu-proof` 强制 `source` 必须是 ASCII 且必须在指定偏移逐字节匹配，无法表达「同一行的英文分支 + 日文分支 + 中文分支」三态对照；
2. 它把缺字形当作整行失败（`if None in glyphs: return`），而固件真实行为是**逐字符 0 宽度**；用它会得出错误结论；
3. 它按 21 px 字体自定行高 30 px，无法体现固件记录的 240 px 文本预算与右裁切。

页面本身是**有测试覆盖的真实菜单页**：`set.display.hdr` / `set.display.item` 在 `ui_labels.LABEL_POINTERS` 里，且被 `tests/test_ui_inventory.py`、`test_ui_regression.py` 的 97 条标签门槛覆盖。所以不是自选页面，而是俄文化已经验证过的同一批槽位。

---

## 2. 关键发现

### 2.1 解码器不校验尾字节——这是简体字能上屏的前提

`0xffe98051` 只有三段判断：

```
ffe98051  MOVU.B [R1],R14
ffe98053  CMP #0x81,R14 ; BLT  goto e0-test
ffe98058  CMP #0x9f,R14 ; BGT  goto e0-test
ffe9805d  MOV.L #0x1,R1 ; RTS            ← 0x81..0x9F 是前导
ffe98060  CMP #0xe0,R14 ; BLT  return 0
ffe98065  CMP #0xf0,R14 ; SCLT.L R1 ; RTS ← 0xE0..0xEF 是前导，其余 0
```

而双字节分支（`0xfff10f9e`）只有 `SHLL #0x8` + `OR 0x1[R10].UB`，**没有对 trail 做任何区间检查**。结论：`0xE0–0xEF` 开头的任意两字节都会被当作一个字符码送给字形查表。JIS 外字区 `0xE040–0xEAA4` 正好整个落在这个区间内。

这条结论把「汉化必须改渲染引擎」这个假设直接否掉了。

### 2.2 缺字形不是报错，是「0 宽度、不留空隙」

测量循环 `0xfff122a3`：查表 → `CMP #0x0,R1` → `BEQ` 跳过 → 否则 `ADD [R1].UB,R8`（累加描述符首字节＝字宽）。

所以缺字形的后果是**字符静默消失、后面的文字整体左移**，既不报错也不留空格。`build/zh/page_zh_stock.png` 就是这个状态的实拍：`设置 > 显示` 变成 `置 > 示`，`对比度` 变成 `比度`。

这是汉化最危险的失效模式：**漏一个字不会让页面变丑，会让页面读起来是另一句话**。

### 2.3 这一页不需要重定位

7 条中文字符串全部 ≤ 原厂日文槽位（中文 2 字节/字，比片假名短）：

| 项 | 中文 | 占用/槽位 | 余量 |
|---|---|---:|---:|
| 页头 | 设置 > 显示 | 12 / 17 | 5 |
| SET 列表项 | 显示 | 5 / 17 | 12 |
| Backlight | 背光 | 5 / 13 | 8 |
| Background Color | 背景色 | 7 / 7 | **0** |
| Contrast | 对比度 | 7 / 13 | 6 |
| Display Language | 显示语言 | 9 / 9 | **0** |
| System Language | 系统语言 | 9 / 13 | 4 |

且每条槽位都只有 **1 个对齐指针**指向它（脚本逐条扫描全文件确认），没有指针指向字符串内部。`背景色` 三个字与日文原串**完全同码**，连字节都不用改。

### 2.4 外字区的「常规槽位」已被厂商用满

0xE040 区共 2661 个槽位：**1980 个非空、681 个空**。非空的 1980 个几何全部合法（`top+height+bottom == 行高`），是厂商预置的真实字形，**不能覆盖**。

剩下的 681 个空槽全部位于**非 SJIS 常规尾字节**位置（`0x00–0x3F`、`0xFD–0xFF`）。换句话说：厂商把 `0x40–0xFC` 的常规码位用完了，留给第三方的是「编码器永远产不出来」的那批码位。

这反而更安全——任何合法 Shift-JIS 编码器都不会生成这些码，固件既有字符串和用户输入都不可能撞上。实测这 6 个码在 UI 字符串区（`0x4F000–0x65000`）只有 2 处字节对命中，逐处检查均为数据表中的指针字（`0xFFE63DE1` 后接 `0x03`）与高熵代码，**没有任何字符串引用它们**。

### 2.5 英文分支与字形注入完全解耦

注入只写 component4（描述符 + 点阵），字符串只写 component1 的日文槽位。英文串一个字节未动，实测改后固件渲染的英文页与原厂 **PNG 逐字节相同**。

---

## 3. 链路追踪：菜单项 → 语言分支 → 编码 → 字形 → 绘制

> 本节地址分两类来源：标注「本轮反汇编」的是我自己在 `component1.elf` 上跑出来的（证据见 `docs/evidence/ghidra-text-chain-1.27.txt`）；标注「参考项目记录」的引自 ID52Mod `docs/reverse-engineering/`（其 Ghidra 版本与地址已在彼处验证，本轮未重新复核）。

### 3.1 菜单项与语言分支

| 环节 | 位置 | 内容 |
|---|---|---|
| 菜单节点记录 | component1 `0x27574`（VA `0xffe27574`） | `+0x00` EN 页头 `"DISPLAY"`、`+0x04` EN 列表项 `"\x0bDisplay"`、`+0x0c` JP 页头、`+0x10` JP 列表项 |
| 设置项记录 | `0x2e13c`（Background Color）等 | `+0x00` EN 指针、`+0x0c` JP 指针，stride `0x44` |
| 语言分支选择（参考项目记录） | `0xffe77343` / `0xffe7738a` | `System Language != 0` 才解锁 `Display Language`；两者都置 1 才走本地化分支，无需重启 |
| 列表行绘制（参考项目记录） | `0xfff1e231..0xfff1e27d` | 画图标（`icon+0x100` 常态 / `+0x11a` 选中）后调 `0xfff090bc` 选行文本样式；**240 px 预算 + 36 px 图标 + 12 px chevron 出自 ID52Mod 记录，本轮未在反汇编中定位到该常量，见 3.4** |
| 行样式选择器（本轮反汇编） | `0xfff090bc` | **不是**预算函数：入参 `R1`=索引、`R2`=选中态，返回调色板 ramp 索引 `0..3`（`R1<2` 走 `SCEQ`，否则 `R2==1 ? 3 : 2`）。与 `0xfff11063` 的 `R2`（ramp）直接相接 |
| 源码对照 | ID52Mod `src/id52mod/ui_labels.py` `resolve_label()` | 保留 `0x01–0x1f` 图标前缀字节不动，`start += 1` |

本轮沿用**俄文化使用的日文显示分支**：只改 JP 指针指向的串，英文分支原样保留。这与 `docs/reverse-engineering/language-selector.md` 记录的「用户把 System/Display Language 都选到本地化分支」是同一路径。

### 3.2 字符编码

| 环节 | 位置 | 说明 |
|---|---|---|
| 前导判定（本轮反汇编） | `0xffe98051` | 见 2.1 |
| 字符解码（本轮反汇编） | `0xfff10f3a` | 双字节直通：`(lead<<8)｜trail`；mode==0 时双字节统一折成 `0x81AC`，单字节做 `A1–DF→5F`、`5C→A0` |
| 编码器（本轮） | `tools/id52_zh_proto.py: encode_zh()` | 有映射用私有码位，否则走 `shift_jis`；两条都走不通就报缺字 |

### 3.3 字形索引与字库

| 环节 | 位置 | 说明 |
|---|---|---|
| 字形查表（本轮反汇编） | `0xfff120a8` | `0xffe4d010 + font*0x18`，依次比较 `+0x2/+0x3`（单字节区间）、`+0x4/+0x8`（双字节区间 1）、`+0xa`（区间 2）；命中后取 `+0xc` / `+0x10` / `+0x14` 指针，加 `8*(code-lo)` |
| 字库目录 | component1 `0x4d010` | 9 条 24 字节记录；`Font 3` 行高 21、4 bpp；`Font 4` 行高 27、4 bpp |
| 字形描述符 | component4 | `>BBBBI`：字宽 / 上留白 / 下留白 / 位图高 / 像素指针（`指针-0x05000000` = 文件偏移） |
| 点阵存储 | component4 `0x33F8F8–0xCCD294` | 4 bpp 半字节打包，**0 = 墨、15 = 底**，行宽 `(width*4+7)//8` |

字形几何的自校验条件是 `上留白 + 位图高 + 下留白 == 行高`。注入沿用该字体里现成汉字（日/設/背/光）的取值为单元格，因此基线与原厂字形天然对齐。

### 3.4 绘制与裁切

| 环节 | 位置 | 说明 |
|---|---|---|
| 宽度累加（本轮反汇编） | `0xfff122a3` / `0xfff122dc` | `advance += 描述符首字节` |
| 4 bpp 着色（本轮反汇编 + PCode 模拟） | `0xfff11063` | `帧缓冲[0xb8dc + x*2 + (row+top)*0x280]` 写 RGB565，色值取自 `0xffe41790 + theme*0xbbc + ramp*0x20 + 0x6a + nibble*2`。**半字节 15 整像素跳过（保留底图），0–14 查表直接替换，不做任何混合** |
| 帧缓冲布局（本轮反汇编） | `0xfff109ae` / `0xfff11063` | 基址 `0xb8dc`、行步进 `0x280`=640 B、RGB565 → 320×280×2 B；`0xfff109ae` 独立复现同一公式 |
| 水平裁切（**未证实**） | 无 | 本轮反汇编的 `0xfff11063` 路径**不做水平裁切**，写满 `width` 即止。240 px 预算来自 ID52Mod 记录，应在调用者一侧，未定位 |
| 垂直裁切 | 行矩形 | 上留白先定位行原点，下留白用于行末 |

Python 渲染器（`draw_run()`）按**尚未完全证实的模型**实现：逐字形贴图 → 超 240 px 逐像素裁 → 超行底截断。PCode 模拟（第 9 节）证明它在**字形定位、宽度推进、半字节 15 透明、缺字 0 宽**上与固件逐像素一致，但**颜色模型是错的**：Python 用 RGB24 前景/背景混合，固件是调色板查表整体替换。

### 3.5 俄文化可复用的部分 / 简体需要补的部分

| 类别 | 内容 |
|---|---|
| **可直接复用** | ① 日文显示分支（改 JP 串、保 EN 串）；② 槽位所有权扫描与字节预算门槛；③ 描述符 `>BBBBI` 结构与 4 bpp 解码；④ 「同字体现成汉字当对齐基准」的做法；⑤ `resolve_label()` 的图标前缀保护；⑥ 240 px 预算作验收门槛 |
| **必须新增** | ① 字库覆盖率分析（哪些简体字在 SJIS 里根本没有码位）；② 私有码位分配（`0xE0FD` 这类非常规 trail）；③ 中文字形栅格化与笔画粗细匹配（西文字体天然偏细）；④ 中文词表与术语表；⑤ 缺字形的「静默消失」防护（译前先跑覆盖检查） |
| **不适用** | 俄文用现成西里尔字形（JIS 里有 `0x8440` 起 66 个字母），零注入；简体必须自造字形，这是本轮工作量主体 |

---

## 4. 单页实验

### 4.1 词表

`wordlists/zh_cn_display.json`。5 行取自固件真实菜单项（指针字偏移来自 `ui_labels.LABEL_POINTERS`，英文指针 = JP 指针 − `0x0c`，脚本运行时逐条校验英文串），第 6 行 `频率 145.500 MHz` 明确标记 `synthetic: true`——它不对应任何原厂字符串，只用于验证「汉字 + 数字 + 单位」混排与宽度预算。

一键分析结果：17 个汉字中 **11 个原生、6 个需注入**（对、显、统、设、语、频）。要求验证的「设」「显」「频」全在需注入一侧——这正是本轮要证明的点。

### 4.2 字形来源与开销

| 项 | 值 |
|---|---|
| 字体 | Noto Sans SC Regular，SIL Open Font License 1.1 |
| SHA-256 | `faa6c9df652116dde789d351359f3d7e5d2285a2b2a1f04a2d7244df706d5ea9` |
| 取回 | `bash tools/fetch_font.sh`（含哈希校验） |
| 注入字体 | `Font 3`（16×15 @4bpp = 120 B/字）、`Font 4`（20×19 @4bpp = 190 B/字） |
| 总计 | 6 字 × (120 + 190) = **1,860 B** |
| 描述符 | 复用 0xE040 区空槽，**0 字节新增** |
| component4 体积 | **不变**（1,860 B 写入 `0xD3808C` 起的 0xFF 空洞） |

码位分配：对 `0xE0FD`、显 `0xE0FE`、统 `0xE101`、设 `0xE102`、语 `0xE103`、频 `0xE104`。

栅格化做了三件对齐（`rasterize()`）：以「国」的墨迹框为基准缩放（Noto 的 `ascent+descent` 远大于表意字面框，直接按行高裁会整体小 25%）、`fill=0.98` 填满单元格、`contrast=(0.30, 0.52)` 压掉中间灰以贴近原厂二值观感。实测注入字墨迹范围 `rows 0–14 / cols 1–14`，原厂 `設` 为 `rows 0–13 / cols 1–14`，基线一致。

### 4.3 结果

三条链路，逐级加强：

| # | 链路 | 做法 | 结果 |
|---|---|---|---|
| A | **桌面预览（字符串级）** | 用词表文本 + 私有映射，按固件规则渲染 | 6 行全部正确；英文/日文基线正常 |
| B | **固件字节级** | 把中文写入 component1 真实槽位，再从改后字节读回渲染 | 标题字节 `e102 9275 20 3e 20 e0fe 8ea6` = 设 置 ` > ` 显 示；页面与 A 一致 |
| C | **容器级** | 改后四组件重新封装成 `.dat` 并回读 | 8,949,714 B（+73,823，+0.83%）；回读四组件**内容完全一致**，头部与 trailer 合规 |

A 与 B 的产出 `page_zh.png` 与 `page_zh_real.png` **逐字节相同**——说明「按编码规则算出来的码位」与「固件字节里实际写着的码位」完全等价，中间没有任何手工对齐。

C 的产物 `build/zh/52E127-zh-proto-verify-only.dat` **只用于证明容器自洽，不是可刷写固件**——未做实机验证，且页面只在改后字节上离线渲染过。

字节级改动量：component1 **73 字节**（4 段，全部落在字符串槽位内）；component4 **1,136 字节**（2 段描述符 + 1 段点阵）。

---

## 5. 交叉验证：改后固件是否伤到别处

| 检查 | 方法 | 结果 |
|---|---|---|
| 英文分支 | 用改后 component1 渲染英文页，与原厂对比 | **PNG 逐字节相同** |
| 英文行度量 | 5 行 `advance` 前后对比 | 77/151/71/147/148 → 完全相同 |
| 原厂字形点阵 | 逐字节比对 日/設/背/光/周/波/数 | 全部未变 |
| 注入位图边界 | 指针 + 行宽×高 ≤ 组件长度 | 通过 |
| 描述符几何 | `top+height+bottom == 行高`（f3/f4 各 6 条） | 通过 |
| 组件长度 | component4 注入前后 | 不变（原地写入空洞） |
| 确定性 | 同一输入渲染两次 | PNG 字节相同 |

---

## 6. 缺字 / 裁切 / 英文回归

`build/zh/regress.json`，命令 `regress --patched-dir build/zh/pack_input`。

**缺字行为**：脚本动态挑一个仍为空的外字区码位（本轮为 `0xE0FF`）插进 `背光` 与 `試` 之间 → 该码位查表返回 0、贡献 **0 px**、不画任何像素。整行宽度 48 px = `背光`32 + `試`16，缺字既不占位也不留空。

**长文本裁切**：24 字 × 16 px = **352 px**，按 **240 px 预算**（来自 ID52Mod 记录，本轮未在反汇编中定位到该常量，见 3.4）→ 裁掉 **1,728 像素**，完整绘制 **15/22** 字，第 16 字被从中间切断（`build/zh/clip_long.png`）。结论仍是：中文按 16 px/字算，**240 px 只放得下 15 个汉字**；但裁切发生在调用者一侧，`0xfff11063` 本身不裁，所以这条结论等预算常量定位后再定稿。

**英文页回归**：见第 5 节，两条路径（组件级与真实字节级）都是逐字节相同。

---

## 7. 阻塞项与推进所需的最小输入

| # | 阻塞 | 影响 | 最小输入 |
|---|---|---|---|
| 1 | **调用点的 mode 未确认**。解码器 `mode==0` 会把双字节折成 `0x81AC`，`mode!=0` 才直通。日文/俄文显然走的是直通分支，但我没有逐页 trace 该页的调用点 | 若该页恰好用 mode==0，中文会整片变方块 | 在 Ghidra 里对 `0xfff122a3` 做一次调用者回溯，确认 `SET > Display` 列表绘制传入的 mode 参数 |
| 2 | **实机未验证** | 无法排除「解码规则对但显示层另有过滤」 | 一台 ID-52E（1.27）+ 可回滚的刷写手段；先只刷 `SET > Display` 单页 |
| 3 | **字重仍略偏细**。注入字与 Noto Regular，原厂更像中黑 | 观感差异，不影响可读性 | 一份 OFL 的 CJK Bold/Medium（Noto Sans SC Bold 或 Source Han Sans Bold）；本轮下载超时未取到 |
| 4 | **`0xE0FD` 这类码位无先例** | 理论上安全（编码器产不出来），但厂商工具链没这么用过 | 无；建议先用 1–2 个字实机确认 |
| 5 | **日版 / PLUS 未评估** | 本报告结论只对 `52E127.dat`（ID-52E 1.27）成立 | 对应机型的官方固件包 |

补充说明：第 1 项是唯一可能推翻结论的技术风险，其余都是工作量或观感问题。

---

## 8. 复现步骤

```bash
cd /Users/tautcony/Documents/repos/id-52-firmware

# 依赖：Python 3.9+；注入字形需要 Pillow（本机用独立 venv 装 12.3.0）
bash tools/fetch_font.sh                 # 取回并校验 Noto Sans SC

# 一键全流程（拆包 -> 分析 -> 基线 -> 注入 -> 渲染 -> 写回 -> 回归 -> 封装 -> 测试）
PY=/path/to/python-with-pillow bash tools/run_zh_proto.sh
```

单独跑某一步：

```bash
python3 tools/id52_zh_proto.py analyze        # 逐字编码可行性
python3 tools/id52_zh_proto.py baseline       # 原厂英文 / 日文页
python3 tools/id52_zh_proto.py inject         # 6 字写入 component4
python3 tools/id52_zh_proto.py render --variant zh_stock            # 不补字的效果
python3 tools/id52_zh_proto.py render --variant zh --injected \
    --patched build/zh/component4.patched.bin --mapping build/zh/glyphs.json
python3 tools/id52_zh_proto.py patch          # 中文写回 component1
python3 tools/id52_zh_proto.py render-real    # 从改后字节渲染
python3 tools/id52_zh_proto.py regress --patched-dir build/zh/pack_input
python3 tools/id52_pack.py --base 52E127.dat --src build/zh/pack_input \
    --out build/zh/52E127-zh-proto-verify-only.dat
python3 -m unittest discover -s tests -p "test_*.py"     # 20 项
```

Ghidra 证据（需要 `JAVA_HOME` 指向 JDK 21）：

```bash
JAVA_HOME=/Library/Java/JavaVirtualMachines/zulu-21.jdk/Contents/Home \
/Users/tautcony/Tools/ghidra_12.0_PUBLIC/support/analyzeHeadless /tmp/gzh zh \
  -import build/127/component1.elf -noanalysis \
  -scriptPath tools/ghidra -postScript InspectZhTextChain.java
```

> `component1.elf` 由 `id52_unpack.py` 产出，已按 4 字节翻转成小端，Ghidra 12.0 直接可反汇编，虚拟地址与原厂映射一致。大端 `RX:BE:32` 在 12.0 下取指失效，这也是参考项目用 11.3.2 的原因。

---

## 9. 模拟器验证（Ghidra PCode）

不以「按规则重画」为终点，改为直接执行固件代码。方法是 `tools/ghidra/PcodeRunLine.java`：把 component4 按 `0x05000000` 铺入、component1 由 program 内存提供，构造调用帧后从 `0xfff11063` 起跑 `EmulatorHelper`，回收帧缓冲。

### 9.1 做法

| 项 | 取值 |
|---|---|
| 入口 | `0xfff11063`（4 bpp 写像素） |
| 入参 | `R1`=位图指针、`R2`=ramp、`R3`=1(4bpp)、`R4`=&`{u16 x; u16 top;}`，栈依次 `width / height / stride` |
| 全局 | `0xffa7c3` = theme 索引（写 0） |
| 哨兵 | 返回地址指向 RAM `0xb000`，该处置 `BRA $-2` 防止跑飞 |
| 回收 | `0xb8dc` 起 `0x280 × 280` = 179,200 B |

**必须修正的一处**：`component1.elf` 是 4 字节翻转镜像，16 位表项会被两两换位（dump 可见 `0421 8210` 即 `ramp[2], ramp[1]`）。模拟前要把调色板区按 4 字节块 `[a b c d] → [c d a b]` 还原，否则颜色整体错位。这也解释了为什么字符串/字库补丁必须走 `component1.bin`。

### 9.2 结果

| 检查 | 结果 |
|---|---|
| 单字形（`0x9477`，16×16） | 256 像素逐像素比对，**mismatch 0** |
| 整行 7 字形（`背景色` + `表示言語`） | 1,648 像素逐像素比对，**mismatch 0** |
| 掩码（哪些像素被写） | `both=875, only_model=0, only_firmware=0` |
| 输出 | `build/zh/sim/line_fw.png`、`glyph_emu.png` |

比对口径：对每个源半字节 `n`，`n==15` 期望像素保持 0（未写），否则期望 `== ramp[n]`（`0xffe41790+0x6a+n*2`）。

### 9.3 被这次模拟推翻/修正的说法

| 原说法 | 实际 |
|---|---|
| 着色是前景/背景按 `15-n` 混合 | **查表整体替换**，`n==15` 直接跳过；没有混合运算 |
| `0xfff090bc` 给出 240 px 预算 | 它是 **ramp 选择器**：`(R1<2) ? (R1==R2) : (R2==1 ? 3 : 2)`，输出 `0..3` |
| 240 px 是绘制层裁切 | `0xfff11063` **不裁**，写满 `width` 即止；预算应在调用者一侧，**未定位** |
| 颜色取 ID52Mod 俄文 proof 配色 | 固件调色板是 16 级灰阶 ramp：th0 `0000→ffff`，th1 反向，th0 r3 为暗半程 |

### 9.4 仍然没验证的

- **`mode` 分支**：`R3≠1` 走 2 bpp 路径（`0xfff11131` 之后未完整导出），`SET > Display` 实际传值仍未回溯。
- **行基线与截断**：本次固定 `x/top` 由外部给定，没有跑调用者 `0xfff10802`，所以「行怎么定位」仍是模型。
- **裁切常量**：240 px 未在反汇编中出现。
- **整机时序/图层次序**：未涉及。

---

## 10. 下一步最小实验

**按性价比排序，第一步只做一件事：**

1. **确认调用点 mode（半天，纯离线）** — 在 Ghidra 回溯 `0xfff122a3` 的调用者，确认 `SET > Display` 列表绘制传入的 mode ≠ 0。这一步不通过，后面全部作废；通过则整条链路的最后一个理论风险消除。
2. **单页实机（最小闭环）** — 用当前产物刷入，只看 `SET > Display` 一页：进入设置 → 中文页头 → 五行的字是否都在、位置是否对齐、`频率 145.500 MHz` 混排是否正常。同时确认英文页可切回。
3. **扩到全 SET 一级菜单** — 把 `ui04` 记录的 30 条 SET 根条目做覆盖扫描（先跑 `analyze` 得到需补字清单），再决定字形量级。预计仍需 200–400 个自造字。
4. **术语表** — 频率/信道/呼号/中继/扫描/声控 这类词在整机里反复出现，先冻结译法再扩页，否则后期返工。

不建议现在就做整机翻译：单页没上实机之前，任何批量汉化都是在赌第 1 项阻塞不成立。

---

## 附录 A：证据索引

| 类型 | 路径 |
|---|---|
| 反汇编证据 | `docs/evidence/ghidra-text-chain-1.27.txt`（4 段函数，含地址与机器码） |
| Ghidra 探针 | `tools/ghidra/InspectZhTextChain.java` |
| 编码可行性 | `build/zh/analysis.json` |
| 基线度量 | `build/zh/baseline.json` |
| 注入记录 | `build/zh/glyphs.json`（码位、描述符偏移、点阵偏移、墨迹量） |
| 字符串写回 | `build/zh/patch.json`（改前/改后十六进制、指针所有权、余量） |
| 回归结果 | `build/zh/regress.json` |
| 容器回读 | `tools/run_zh_proto.sh` 第 13 步输出（`build/zh/run.log`） |
| 参考项目俄文基线 | `build/zh/ref_id52mod/menu.png` + `report.json` |
| 参考项目语言选择器 | `build/zh/ref_langmenu/index.html` |

## 附录 B：截图清单

| 文件 | 内容 |
|---|---|
| `build/zh/page_en.png` | 原厂英文页（字节直接取自固件） |
| `build/zh/page_jp.png` | 原厂日文页（同上，走日文显示分支） |
| `build/zh/ref_id52mod/menu.png` | 参考项目俄文页（同一套配色，用于横向对照） |
| `build/zh/page_zh_stock.png` | **不补字形**：设/显/对/语/统/频 静默消失，文字左移 |
| `build/zh/page_zh.png` | 补字形后（字符串级） |
| `build/zh/page_zh_real.png` | 补字形后（**从改后固件字节渲染**） |
| `build/zh/glyph_compare.png` | 原厂 日設背光 vs 注入 设显频对语统，4× 放大 |
| `build/zh/clip_long.png` | 352 px 长文本在 240 px 预算处的裁切 |

## 附录 C：本轮新增/改动文件

```
tools/id52_zh_proto.py          单页原型：分析/基线/注入/渲染/写回/回归，8 个子命令
tools/run_zh_proto.sh           一键全流程（14 步，写 build/zh/run.log）
tools/fetch_font.sh             取回并校验 Noto Sans SC
tools/ghidra/InspectZhTextChain.java   文本链路反汇编探针
tools/ghidra/DumpRange.java     任意区间反汇编导出（带地址与机器码）
tools/ghidra/FindRefs.java      关键函数调用点查询
tools/ghidra/PcodeRunLine.java  执行固件 pixel_writer，回收真实帧缓冲
tools/id52_fb2png.py            帧缓冲(RGB565 320x280) → PNG
wordlists/zh_cn_display.json    单页中文词表（5 行真实 + 1 行合成）
tests/test_zh_proto.py          20 项离线测试
docs/evidence/ghidra-text-chain-1.27.txt
REPORT.md
```

`52E127.dat`、`build/127/`、`tools/id52_unpack.py`、`tools/id52_pack.py`、`tools/id52_dat.py` 为上一轮产物；`docs/ID52-固件逆向-操作手册.md` 本轮新增 8.5（PCode 模拟）。
