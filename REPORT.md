# ID-52E 1.27 简体中文菜单计划

**单页中文的固件测宽和整串绘制已离线验证；真实菜单状态切换仍未执行。** 原型沿用 3.31 会被更新器跳过 Bank 1，联动 3.32 候选已通过离线安装与恢复模拟。首版建议保留英文，复用日文显示分支。**当前 `verify-only.dat` 只供回读，不用于刷机。**

范围限定为仓库的 `52E127.dat`，SHA-256 为 `e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce`。未评估日版、PLUS 或其他版本。目标是菜单、选项和提示文字，保留原语音、输入法和用户数据格式。

## 语言选择

| 方案 | 做法与代价 | 决策 |
|---|---|---|
| 英文和简中 | 沿用双字节系统模式，替换日文显示文本。已改条目失去日文，未改条目仍显示日文。 | 首版推荐，已有原型 |
| 英文、日文、简中并存 | 保留原文，另建中文文本索引。扩展显示选项、取值校验、保存和恢复逻辑，逐类接入标题、列表、选项、弹窗与动态文本。 | 可研究，尚未证明全链路可行。若必须保留日文，先在同一页试验三语，再扩页 |

原包的语音、显示、系统语言记录分别在主控 `0x2BD6C / 0x2E6DC / 0x2E720`。三处 `+0x40` 都指向 `0x29D70`，依次为 English、Japanese、英語、日本語，后面紧接 Date 和 GPS Information。**原表只有两个选择、两套标签。** 原地追加会覆盖其他选项，改共享名称会误标语音语言。

按[语言选择逻辑分析](https://github.com/grayhex/ID52Mod/blob/a7803967f0d613e22f176d7c25ae0ab36b7714e1/docs/reverse-engineering/language-selector.md)，系统语言设为 Japanese 才出现显示语言，再将显示语言设为 Japanese 才进入原型所在分支。当前选择器仍显示原名。首版应为 Display Language 单独复制选项表并改指针，显示 English / 简体中文，保留 System 与 SPEECH 的实际含义。未在本机验证切换或重启保存。

## 分块归属与修改范围

下表偏移是 DAT 内存储流起点，尺寸是解包后大小。头部 7 个字段对应 3 个程序和 4 个资源分区。字段 1 的 4.01 与主控开头的发行标识 1.27-000 分开记录。

| 文件 | DAT 偏移 / 大小 | 字段及版本 | 功能与本次处理 |
|---|---|---|---|
| component1.bin | 0x5C / 2 MiB | 1 · 4.01 | Renesas RX 主控，基址 0xFFE00000。菜单、语言判断、解码绘制、字库目录 0x4D010。原型只改日文文本 |
| component2.bin | 0x1584E8 / 32 KiB | 2 · 3.02-E00 | ARM Cortex-M 副控，复位向量 0x08001019，版本在 0x7FF0。辅助控制，原样保留 |
| component3.bin | 0x15D25E / 256 KiB | 3 · 3.61-000 | TI C55x DSP，数字信号处理。0 和 0x10000 两处引导头，版本在 0x10020。原样保留 |
| component4.bin | 0x180C51 / 16 MiB | 4–7 · 见下表 | 外部 NOR，映射基址 0x05000000。原型只改 Bank 1 |

资源范围采用 component4 文件偏移，包含首尾。具体副控外设分工、DSP 两段各自任务尚未逐项确认。

| 分区 | 范围 | 字段及版本 | 内容 |
|---|---|---|---|
| Bank 0 | 000000–01FFFF | 4 · 1.80 | 界面图片、频率字形 |
| Bank 1 | 020000–EFFFFF | 5 · 3.31 | 图片、数字掩码、菜单字库。原型写入字形描述符，新增点阵起于 D3808C |
| Bank 2 | F00000–F9FFFF | 6 · 1.00 | 主控 0x23CD4 起有 512 条资源索引，[资源分析](https://github.com/grayhex/ID52Mod/blob/a7803967f0d613e22f176d7c25ae0ab36b7714e1/docs/reverse-engineering/palettes-and-component4-map.md)推测为语音，内容未独立解码 |
| Bank 3 | FA0000–FBFFFF | 7 · 1.00 | 除末尾版本标记外全 FF，实际用途待确认 |
| 尾区 | FC0000–FFFFFF | 无独立字段 | 全 FF，不计入可分配空间 |

## 单页实测与统一字形

- [显示页词表](wordlists/zh_cn_display.json)包含页头、入口和 5 项设置。7 个文本槽都能原位容纳。原厂可编码的“背景色”也改为中文专用码位，避免同一行混用两种字形。
- 真实文本含 15 个不同汉字，混排测试“频率 145.500 MHz”另外使用“频、率”。这 17 个汉字统一由 **Noto Sans SC Regular** 生成。字体 3、4 使用 4 bpp，字体 0 使用 2 bpp，共 51 份点阵。只写入空槽，原厂汉字、ASCII 和图标前缀保持不变。[字库测试](tests/test_font0.py)
- [菜单调用链](docs/evidence/p1-menu-callchain-1.27.md)确认 SET 图标列表的普通项与当前项都用字体 0，解码模式来自系统语言。其他菜单和页头的实际字号仍需逐项确认。
- [测宽实验](docs/evidence/p1-measure-summary.txt)使用字体 4 测标题，宽 104 px。整串绘制实验将 7 条文本都设为字体 0，标题宽 131 px。测试程序预设双字节模式、行位置和底色，固件代码执行解码、查表和绘制。输出见 `build/p1_loop/font0.png`。[字体 3、4 的像素核对](docs/evidence/p1-render.txt)单独验证底层绘制。
- 扩页时按全部译文的**不同汉字总数**估算码位需求。三套字号有 630 个共用候选空槽，需继续筛查控制码和既有引用。映射不足时应停止构建，不能混入原厂汉字。

## 后续顺序与验收条件

| 顺序 | 要完成的工作 | 通过条件 |
|---|---|---|
| 1 · 单页显示 | 已对七条修改槽位完成测宽 PCode；Font 0 双字节模式下 7 条整串均已绘制。SET 图标前缀列表普通项与当前项路径均用 Font 0，模式来自系统语言 getter 写入的 RAM `0xFF8002`。 | 页头绘制调用点和真实设备普通/当前项显示仍待验证；当前离线 PCode 证明文字、字模及绘制链可工作，尚不等于菜单现场验收。 |
| 2 · 更新与恢复 | 离线模型确认原型虽改了 Bank 1 数据，但字段和标记仍为 3.31，同版本规则会跳过该 Bank。联动 3.32 的内存候选及新字体 0 资源覆盖结果见 [P2 更新证据](docs/evidence/p2-update-bank1.md) | 四块原厂数据恢复逐字节一致，安装和恢复模拟通过；未模拟掉电过程，也未做实机写入。 |
| 3 · 语言与实机 | 独立显示选项表，验证系统和语音选项未变。前两项通过后再用测试机检查切换、重启和恢复 | 英文能切回，简中能保存，原语音选项有效，恢复后无残留。若选择三语路线，另验日文和旧设置兼容 |
| 4 · 扩展菜单 | 从 SET 一级开始，依次覆盖子菜单、选项值、快捷菜单、弹窗和动态提示。登记指针归属、共享引用、原槽字节、像素宽度、字号、缺字与术语 | 每页统计已译、未译、缺字、溢出。超长先缩译，仍超限再迁移并验证所有引用。图片内文字另列 |
| 5 · 批量补字 | 固定字符到码位的映射，按实际字号求交集，检查控制码、既有引用、全部描述符和点阵范围。容量不足先评估扩表或独立中文字库 | 每个目标字号均能显示，旧映射稳定，未覆盖已有资源。每批重复中英文页面、更新和恢复验证 |

## 复核入口

```sh
python3 tools/id52_dat.py info 52E127.dat
python3 tools/id52_unpack.py 52E127.dat build/127
PY=python3 bash tools/run_zh_proto.sh
```

第三步需要 Pillow。[原包核验测试](tests/test_id52_127.py)直接读取 DAT。分块清单见 `build/127/manifest.json` 和 `component4_map.json`，原型结果见 `build/zh/` 下的 `patch.json`、`glyphs.json`、`page_zh_real.png` 和 `regress.json`。工具细节见[操作手册](docs/ID52-固件逆向-操作手册.md)。

P1 字体 0 和整串绘制复核需安装 Ghidra 12 与 Pillow：

```sh
python3 tools/id52_zh_proto.py inject --fonts 3 4 0 --mapping build/zh/glyphs.json --out build/p1_font0
python3 tools/measure_p1.py --row-font 0 --c4 build/p1_font0/component4.patched.bin
python3 tools/p1_loop.py
PY=python3 bash tools/p1_render.sh
```

`p1_loop.py` 默认从 `build/zh/component1.patched.bin` 读取七条修改文本，用 Font 0、双字节模式逐条绘制到 PCode 帧缓冲；标题宽 131 px。`measure_p1.py` 的标题测宽采用 Font 4，宽 104 px。

P2 更新与恢复模型可复核：

```sh
python3 tools/id52_update_check.py
python3 tools/id52_update_check.py --resources build/p1_font0/component4.patched.bin --glyph-map build/p1_font0/glyphs.json
python3 -m unittest discover -s tests -p 'test_update_check.py' -v
```

模型依赖本地 `52E127.dat`、verify-only 原型和字体 0 构建产物。详细数值及限制见 [P2 更新证据](docs/evidence/p2-update-bank1.md)；结果只说明离线静态选择和内存状态迁移，不代表硬件实测。
