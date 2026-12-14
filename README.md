# ID-52E 1.27 简体中文汉化与固件虚拟机

本工程做两件事，前者是目的，后者是验证手段：

1. **界面汉化**——使用仓库内的官方 `52E127.dat`，在日文显示分支原位写入简体中文，产出可离线回读的 `verify-only` 包。菜单词表覆盖 440 个文本槽，独立菜单与弹窗另有 711 个文本槽，默认构建共写入 1151 处，并对写入结果逐条解码、测宽和检查字形。
2. **固件虚拟机**——用纯 Python 复现主控 RX 的取指、内存与外设行为，把官方固件当被测程序跑起来，在没有实机的情况下核对汉化后的菜单渲染、文字测宽、字形和按键流程。

静态分析只用于理解固件的数据结构（容器、文本表、字库目录），服务于上面两件事：确定文案写在哪里、字形放在哪里、渲染是否一致。

> **适用范围**：面向本人持有设备的官方固件做界面本地化与离线验证。仓库内 `52E127.dat` 保持原样不动；所有产物均为离线回读包，尚未做实机安装验证。

## 汉化：修改译文并构建

全量汉化使用两个 JSON 文件。

| 文件 | 如何维护 |
|---|---|
| [原厂文案与地址清单](wordlists/id52e_127_menu_catalog.json) | 运行 `uv run --locked id52 catalog`，直接从 `52E127.dat` 重建。`japanese_texts` 按日文原文索引每个已提取的用处，记录菜单位置、指针在 `component1` 中的偏移、原文偏移、运行地址和槽位字节数。 |
| [简体中文译文](wordlists/zh_cn_menu.json) | 手动编辑 `translations`。从清单的日文分支索引复制原文作为键，保留原有空格和标点，值填写中文。相同原文共用一条译文。空值或缺项会保留原文。 |

默认构建还读取 [独立菜单与弹窗词表](wordlists/zh_cn_ui.json)。键为 component1 偏移，每项保存日文原文和中文译文。分行提示可能共用句尾，请保留缩进和占位符。自定义 `--words` 文件只处理菜单清单。九宫格标签位于 component4 的 RGB565 位图中，由 [menu_tiles.py](tools/_id52/menu_tiles.py) 生成浅色、深色主题的普通及选中状态。字库优先复用三套字体都有的原厂汉字，`glyphs.json` 分别记录 `stock_mapping` 和新增字形的 `mapping`。

例如在 `japanese_texts` 中查找 `ディスプレイ設定`，可看到页头 `0xffe5508c` 和入口 `0xffe5509e`，两处共用「显示设置」这条译文。`slot_bytes` 包含结尾的 NUL，菜单正文区的宽度上限为 296 px。

清单用 `ascii_only` 标记原文是否只含 ASCII，用 `shared_with_english` 标记槽位是否与英文分支共用。翻译取舍由词表决定，共用槽位保留原文以免改动英文界面。

从仓库根目录执行。uv 管理项目环境，[uv.lock](uv.lock) 锁定 Pillow 12.3.0。

```sh
uv sync --locked
uv run --locked id52 build --verify
```

用日文 EEPROM 在模拟器中查看完整中文菜单。ROM 和外部字库要同时选用 `build/zh/menu/` 下的产物。

```sh
./emu.sh --eeprom 52_JPN_250909.icf \
  --rom build/zh/menu/component1.patched.bin \
  --ext build/zh/menu/component4.patched.bin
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
uv run --locked id52 update package
uv run --locked id52 update audit build/zh/menu/52E127-zh-bank1-update-candidate.dat
```

`update package` 生成候选 DAT 和同名 JSON 报告。`update audit` 检查现有候选 DAT 的安装与原厂回滚。候选包的比对基准是原厂 `52E127.dat`，Bank 1 版本为 `3.32`。这两步只在内存模型里推演设备更新程序的选择逻辑，实机更新、显示和恢复待验证。

## 渲染校验：单页预览与对照

单页预览会生成英、日、中文对照图 `build/zh/page_en-jp-zh_splice.png`，并把固件的文字绘制路径跑一遍，与实际像素比对。完整的单页预览流程使用 Ghidra PCode，需要 RX 处理器模块、 `analyzeHeadless`（在 PATH 中，或用 `GHIDRA` 指定路径）与 JDK 21。

- `zh_cn_display.json` 是 Display 首屏的固定验证样本，记录页头、父菜单入口和六个条目的指针位置，以及用于写回与测宽测试的期望译文。[Display 单页验证样本](wordlists/zh_cn_display.json)
- `time_set_reference.json` 是 TIME SET 原厂截图的比对基准，记录截图来源、原厂文本指针、行位置和选中区域。`screenshot check` 用这些信息验证共用菜单渲染的布局和像素。[TIME SET 截图基准](wordlists/time_set_reference.json)

日常全量翻译通过 `zh_cn_menu.json` 维护。上述两个文件供单页预览和回归测试使用。

```sh
uv run --locked id52 preview
```

`pyproject.toml` 只注册两个命令。用 `uv run id52 --help` 查看固件工具，用 `uv run id52-emu --help` 查看模拟器。子命令也支持 `--help`。

| 功能 | 命令 |
| --- | --- |
| 检查更新、生成候选包、复核安装和回滚 | `id52 update check`、`package`、`audit` |
| 截图核对、字体匹配 | `id52 screenshot check`、`match-font` |
| 测宽、绘制字形或整行文字 | `id52 text measure-width`、`render-glyphs`、`render-lines` |
| 反汇编 RX 固件 | `id52 disasm` |
| 启动交互式固件界面 | `id52-emu` |

固件工具位于 `tools/_id52/`，虚拟机位于 `emu/`，静态分析环境加载的 Java 辅助脚本位于 `tools/analysis/`（仅用于取数核对，可选）。

离线测试入口是 `uv run --locked python -m unittest discover -s tests`。依赖单页产物或官方截图的用例在相应输入缺失时跳过。

当前结果见[验证报告](REPORT.md)。解包、打包与补充复现命令见[汉化与虚拟机操作手册](docs/ID52-固件汉化与虚拟机-操作手册.md)。

## 虚拟机：RX 指令执行与界面模拟

界面相关的结果最终都落到「固件到底算了什么」，因此本工程自带一套 RX 虚拟机：`emu/` 提供 CPU、内存总线、函数级 Hook 和实时 UI 控制台，默认从复位入口跑官方固件，跳过外设等待后进入菜单主循环。

### 首次运行：生成 build/127/component1.bin

在仓库根目录执行以下命令，解包仓库自带的原厂固件 `52E127.dat`。只运行原厂固件时，无需先构建汉化包。

```sh
uv run --locked id52 unpack 52E127.dat build/127
```

命令会创建 `build/127/` 并生成模拟器默认加载的两个文件：

- `build/127/component1.bin`：RX 主控程序，供模拟器取指和反汇编使用。
- `build/127/component4.bin`：外部 Flash 镜像，包含字库等资源。

同一版本的固件只需解包一次。清理 `build/` 后，重新执行上述命令即可。

### 启动模拟器

```sh
./emu.sh --eeprom 52_JPN_250909.icf       # 默认使用 PyPy 3.11
./emu.sh --python 3.12 --no-browser       # 选择 CPython，关闭自动打开浏览器
./emu.sh --help                           # 查看界面参数
```

`emu.sh` 通过 uv 在隔离环境中运行所选命令，首次使用可能需要下载解释器和依赖。PyPy 启动 UI 时先用一次性会话运行 600 tick 预热 JIT，再用原始 EEPROM 新建正式会话。每 tick 的指令预算为 10,000 步。控制台的模拟时间与执行耗时之比达到 1 即表示解释器跟得上实时。浏览器渲染和请求间隔也会影响界面实际速度。

### 字形验证与反汇编

```sh
uv run id52 disasm 0xFFE00A84 0xFFE00B25
uv run id52 text render-glyphs --backend emu
uv run id52 text render-glyphs --backend ghidra
```

两种后端都可从中文组件和补丁记录生成字形清单。默认的 `ghidra` 后端验证像素后生成小端参考帧 `build/p1_render/text.bin`。选用 `emu` 可直接调用 RX 模拟器，无需 Ghidra。它输出大端帧 `build/p1_render/emu_text.bin`，发现参考帧时自动换序比对。可用 `--spec` 复用已有清单，用 `--compare` 指定参考帧。

`build/verify-disasm.py` 用 binutils `rx-elf` 的 `objdump` 作为外部基准，逐条比对虚拟机实际执行过的指令（长度 + 助记符）。基准工具怎么编、比对口径与据此修正的 5 处解码错误见
[RX 解码器对照校验](docs/evidence/rx-decode-audit.md)。

虚拟机侧的任务表布局、调度扫描范围与开机轮询阻塞点见 [RTOS 任务模型](docs/evidence/rtos-task-model.md)，整体方案见 [UI 虚拟机设计方案](docs/ui-emulator-plan.md)。
