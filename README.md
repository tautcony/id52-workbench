# ID-52E 1.27 简体中文离线汉化

本项目使用仓库内的官方 `52E127.dat`，在日文显示分支写入简体中文。当前词表有 409 条译文，构建写入 423 个文本槽，并对写入结果逐条解码、测宽和检查字形。

默认构建的 `verify-only` DAT 仅用于离线回读。其 Bank 1 版本为原厂 `3.31`，同版本更新会跳过这一资源区。

## 修改译文并构建

全量汉化使用两个 JSON 文件。

| 文件 | 如何维护 |
|---|---|
| [原厂文案与地址清单](wordlists/id52e_127_menu_catalog.json) | 运行 `uv run --locked python tools/id52.py catalog`，直接从 `52E127.dat` 重建。`japanese_texts` 按日文原文索引每个已提取的用处，记录菜单位置、指针在 `component1` 中的偏移、原文偏移、运行地址和槽位字节数。 |
| [简体中文译文](wordlists/zh_cn_menu.json) | 手动编辑 `translations`。从清单的日文分支索引复制原文作为键，保留原有空格和标点，值填写中文。相同原文共用一条译文。空值或缺项会保留原文。 |

例如在 `japanese_texts` 中查找 `ディスプレイ設定`，可看到页头 `0xffe5508c` 和入口 `0xffe5509e`，两处共用「显示设置」这条译文。`slot_bytes` 包含结尾的 NUL，菜单正文区的宽度上限为 296 px。

清单用 `ascii_only` 标记原文是否只含 ASCII，用 `shared_with_english` 标记槽位是否与英文分支共用。翻译取舍由词表决定，共用槽位保留原文以免改动英文界面。

从仓库根目录执行。uv 管理项目环境，[uv.lock](uv.lock) 锁定 Pillow 12.3.0。

```sh
uv sync --locked
uv run --locked python tools/id52.py build --verify
```

构建从原厂 DAT 重新提取清单并核对仓库中的版本，然后按日文键关联译文。重复键和清单未收录的键会报错。日常改译文只需重跑构建。更新提取规则后，先用 `catalog` 重建清单，再查看 JSON 的差异。

| 产物 | 用途 |
|---|---|
| `build/zh/menu_catalog.json` | 当次构建提取的原厂清单 |
| `build/zh/menu/wordlist.md` | 逐条复核固件地址、原文、译文和写回状态 |
| `build/zh/menu/build.json`、`verify.json` | 写回槽位、跳过原因、回读与测宽明细 |
| `build/zh/menu/glyphs.json` | 汉字码位及字体 0、3、4 的字形记录 |
| `build/zh/menu/52E127-zh-full-verify-only.dat` | 离线回读包 |

## 构建更新候选包

```sh
uv run --locked python tools/id52.py update-package
uv run --locked python tools/id52.py update-audit build/zh/menu/52E127-zh-bank1-update-candidate.dat
```

`update-package` 生成候选 DAT 和同名 JSON 报告。`update-audit` 检查现有候选 DAT 的安装与原厂回滚。候选包的验证基准是原厂 `52E127.dat`，Bank 1 版本为 `3.32`。实机更新、显示和恢复待验证。

## 单页预览与逆向验证

单页复现会生成英、日、中文对照图 `build/zh/page_en-jp-zh_splice.png`，并用 Ghidra 执行固件的文字绘制路径。它使用 Pillow、Ghidra 12、RX 扩展与 JDK 21。将 `analyzeHeadless` 加入 PATH，或通过 `GHIDRA` 指定其路径。

- `zh_cn_display.json` 是 Display 首屏的固定验证样本，记录页头、父菜单入口和六个条目的指针位置，以及用于写回与测宽测试的期望译文。[Display 单页验证样本](wordlists/zh_cn_display.json)
- `time_set_reference.json` 是 TIME SET 原厂截图的比对基准，记录截图来源、原厂文本指针、行位置和选中区域。`screen-check` 用这些信息验证共用菜单渲染的布局和像素。[TIME SET 截图基准](wordlists/time_set_reference.json)

日常全量翻译通过 `zh_cn_menu.json` 维护。上述两个文件供单页预览和回归测试使用。

```sh
uv run --locked python tools/id52.py preview
```

`tools/id52.py` 是唯一的 Python 命令入口。运行 `uv run --locked python tools/id52.py --help` 查看全部命令，用 `命令 --help` 查看参数。实现位于 `tools/_id52/`，Ghidra 直接加载的 Java 脚本位于 `tools/ghidra/`。

离线测试入口是 `uv run --locked python -m unittest discover -s tests`。依赖单页产物或官方截图的用例在相应输入缺失时跳过。

当前结果见[验证报告](REPORT.md)。拆包、装包、反汇编与补充复现命令见[逆向操作手册](docs/ID52-固件逆向-操作手册.md)。

## 离线反汇编与 RX 模拟

`disasm` 用纯 Python 反汇编 `component1.bin`，编码与模拟器 `cpu.py` 同源，不依赖 Ghidra 或 RX 扩展。

```sh
uv run --locked python tools/id52.py disasm 0xFFE00A84 0xFFE00B25
```

`build/verify-disasm.py` 用 binutils `rx-elf` 的 `objdump` 做基准，逐条比对真实执行过的指令
（长度 + 助记符）。构建基准工具的命令、比对口径与据此修正的 5 处解码错误见
[RX 解码器对照校验](docs/evidence/rx-decode-audit.md)。

模拟器侧的任务表布局、调度扫描范围与开机轮询阻塞点见 [RTOS 任务模型](docs/evidence/rtos-task-model.md)。
