# ID-52E 1.27 简体中文汉化与固件虚拟机

本工程做两件事，前者是目的，后者是验证手段：

1. **界面汉化**——使用仓库内的官方 `52E127.dat`，在日文显示分支原位写入简体中文，产出可离线回读的 `verify-only` 包。当前词表 409 条译文，构建写入 423 个文本槽，并对写入结果逐条解码、测宽和检查字形。
2. **固件虚拟机**——用纯 Python 复现主控 RX 的取指、内存与外设行为，把官方固件当被测程序跑起来，在没有实机的情况下核对汉化后的菜单渲染、文字测宽、字形和按键流程。

静态分析只用于理解固件的数据结构（容器、文本表、字库目录），服务于上面两件事：确定文案写在哪里、字形放在哪里、渲染是否一致。

> **适用范围**：面向本人持有设备的官方固件做界面本地化与离线验证。仓库内 `52E127.dat` 保持原样不动；所有产物均为离线回读包，尚未做实机安装验证。

## 汉化：修改译文并构建

全量汉化使用两个 JSON 文件。

| 文件 | 如何维护 |
|---|---|
| [原厂文案与地址清单](wordlists/id52e_127_menu_catalog.json) | 运行 `uv run --locked id52 catalog`，直接从 `52E127.dat` 重建。`japanese_texts` 按日文原文索引每个已提取的用处，记录菜单位置、指针在 `component1` 中的偏移、原文偏移、运行地址和槽位字节数。 |
| [简体中文译文](wordlists/zh_cn_menu.json) | 手动编辑 `translations`。从清单的日文分支索引复制原文作为键，保留原有空格和标点，值填写中文。相同原文共用一条译文。空值或缺项会保留原文。 |

例如在 `japanese_texts` 中查找 `ディスプレイ設定`，可看到页头 `0xffe5508c` 和入口 `0xffe5509e`，两处共用「显示设置」这条译文。`slot_bytes` 包含结尾的 NUL，菜单正文区的宽度上限为 296 px。

清单用 `ascii_only` 标记原文是否只含 ASCII，用 `shared_with_english` 标记槽位是否与英文分支共用。翻译取舍由词表决定，共用槽位保留原文以免改动英文界面。

从仓库根目录执行。uv 管理项目环境，[uv.lock](uv.lock) 锁定 Pillow 12.3.0。

```sh
uv sync --locked
uv run --locked id52 build --verify
```

构建从原厂 DAT 重新提取清单并核对仓库中的版本，然后按日文键关联译文。重复键和清单未收录的键会报错。日常改译文只需重跑构建。

| 产物 | 用途 |
|---|---|
| `build/zh/menu_catalog.json` | 当次构建提取的原厂清单 |
| `build/zh/menu/wordlist.md` | 逐条复核固件地址、原文、译文和写回状态 |
| `build/zh/menu/build.json`、`verify.json` | 写回槽位、跳过原因、回读与测宽明细 |
| `build/zh/menu/glyphs.json` | 汉字码位及字体 0、3、4 的字形记录 |
| `build/zh/menu/52E127-zh-full-verify-only.dat` | 离线回读包 |

## 更新路径的离线模拟

```sh
uv run --locked id52 update-package
uv run --locked id52 update-audit build/zh/menu/52E127-zh-bank1-update-candidate.dat
```

`update-package` 生成候选 DAT 和同名 JSON 报告。`update-audit` 检查现有候选 DAT 的安装与原厂回滚。候选包的比对基准是原厂 `52E127.dat`，Bank 1 版本为 `3.32`。这两步只在内存模型里推演设备更新程序的选择逻辑，实机更新、显示和恢复待验证。

## 渲染校验：单页预览与对照

单页预览会生成英、日、中文对照图 `build/zh/page_en-jp-zh_splice.png`，并把固件的文字绘制路径跑一遍，与实际像素比对。用本工程的虚拟机执行即可，只需 Pillow；如果同时想用分析环境的 PCode 解释器再核对一遍，则需要 `analyzeHeadless`（在 PATH 中，或用 `GHIDRA` 指定路径）与 JDK 21。

- `zh_cn_display.json` 是 Display 首屏的固定验证样本，记录页头、父菜单入口和六个条目的指针位置，以及用于写回与测宽测试的期望译文。[Display 单页验证样本](wordlists/zh_cn_display.json)
- `time_set_reference.json` 是 TIME SET 原厂截图的比对基准，记录截图来源、原厂文本指针、行位置和选中区域。`screen-check` 用这些信息验证共用菜单渲染的布局和像素。[TIME SET 截图基准](wordlists/time_set_reference.json)

日常全量翻译通过 `zh_cn_menu.json` 维护。上述两个文件供单页预览和回归测试使用。

```sh
uv run --locked id52 preview
```

`pyproject.toml` 注册了统一入口 `id52` 和独立命令 `id52-<子命令>`。`tools/id52.py` 保留兼容。运行 `uv run --locked id52 --help` 查看全部命令，用 `命令 --help` 查看参数。固件工具位于 `tools/_id52/`，虚拟机位于 `emu/`，静态分析环境加载的 Java 辅助脚本位于 `tools/analysis/`（仅用于取数核对，可选）。

离线测试入口是 `uv run --locked python -m unittest discover -s tests`。依赖单页产物或官方截图的用例在相应输入缺失时跳过。

当前结果见[验证报告](REPORT.md)。解包、打包与补充复现命令见[汉化与虚拟机操作手册](docs/ID52-固件汉化与虚拟机-操作手册.md)。

## 虚拟机：RX 指令执行与界面模拟

界面相关的结果最终都落到「固件到底算了什么」，因此本工程自带一套 RX 虚拟机：`emu/` 提供 CPU、内存总线、函数级 Hook 和实时 UI 控制台，默认从复位入口跑官方固件，跳过外设等待后进入菜单主循环。

```sh
./emu.sh --eeprom 52_JPN_250909.icf           # 默认使用 PyPy 3.11 启动 UI
./emu.sh --python 3.12 ui --no-browser        # 选择 CPython，关闭自动打开浏览器
./emu.sh p1                                  # 无头运行首屏绘制
./emu.sh disasm 0xFFE00A84 0xFFE00B25         # 查看指定范围的指令
./emu.sh ui --help                           # 查看 UI 参数
```

`emu.sh` 通过 uv 在隔离环境中运行所选命令，首次使用可能需要下载解释器和依赖。PyPy 启动 UI 时先用一次性会话运行 600 tick 预热 JIT，再用原始 EEPROM 新建正式会话。每 tick 的指令预算为 10,000 步。控制台的模拟时间与执行耗时之比达到 1 即表示解释器跟得上实时。浏览器渲染和请求间隔也会影响界面实际速度。

`build/verify-disasm.py` 用 binutils `rx-elf` 的 `objdump` 作为外部基准，逐条比对虚拟机实际执行过的指令（长度 + 助记符）。基准工具怎么编、比对口径与据此修正的 5 处解码错误见
[RX 解码器对照校验](docs/evidence/rx-decode-audit.md)。

虚拟机侧的任务表布局、调度扫描范围与开机轮询阻塞点见 [RTOS 任务模型](docs/evidence/rtos-task-model.md)，整体方案见 [UI 虚拟机设计方案](docs/ui-emulator-plan.md)。
