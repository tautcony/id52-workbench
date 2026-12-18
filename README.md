# Icom ID-52E 固件汉化工具链与 RX 虚拟机

适用于 **Icom ID-52E（1.27 版官方固件）** 的简体中文界面本地化工具链，配套固件虚拟机进行界面渲染与交互验证。

> [!WARNING]
> **实机刷写提示**：当前汉化固件已在内置虚拟机中完成渲染与交互验证，但**尚未在真实对讲机硬件上测试刷写、显示及恢复流程**。实机操作请自行评估风险。

## 核心功能

- **固件界面汉化（`id52`）**：以原厂固件为输入，在日文显示分支原位写回简体中文译文与点阵字形，生成补丁镜像及离线回读校验包。内置词表覆盖 **1,377** 个可写文本槽，构建时自动执行字节回读、像素测宽与字形完整性校验。
- **固件虚拟机（`id52-emu`）**：软件模拟主控 Renesas RX 的指令执行、内存总线、RTC 及关键外设，配合实时 Web 界面直接运行原厂或汉化固件，用于交互式调试菜单布局、按键流程与字形渲染；同时按 8 kHz 输出固件生成的语音、提示音与开机音，浏览器通过 Web Audio 实时播放（快进时静音）。

---

## 快速开始

本项目使用 [`uv`](https://github.com/astral-sh/uv) 管理 Python 依赖。以下所有命令均在仓库根目录执行。

### 1. 安装依赖并构建汉化包

```sh
uv sync --locked
uv run --locked id52 build --verify
```

构建流程会自动从 `52E127.dat` 提取原厂文案清单并与 `wordlists/id52e_127_menu_catalog.json` 核对，随后按偏移写回中文译文、重绘全部译文汉字、重绘九宫格主菜单标签，并执行回读测宽校验。

构建进度写入标准错误，摘要写入标准输出。终端按字形数量和组件压缩字节数刷新进度条，重定向时按约 25% 的间隔记录。加 `--no-progress` 可关闭进度，保留摘要及错误信息。

构建产物默认输出至 `build/zh/`：

| 产物路径 | 说明 |
|---|---|
| `menu_catalog.json` | 当次构建提取的原厂文案与偏移清单 |
| `menu/component1.patched.bin` | 写入中文文案后的主控 ROM 补丁镜像 |
| `menu/menu_tiles.png` | 九宫格位图核对图，含两种主题和选中状态 |
| `menu/bitmaps/index.html` | 全部位图左右对照，可搜索、放大和筛选改动 |
| `menu/bitmaps/changes.png` | 本次变更的全部位图，左原厂、右汉化 |
| `menu/bitmaps/{before,after}/` | 两套同版式总览及 `images/000.png` 至 `images/841.png` 原尺寸单图 |
| `menu/bitmap_labels.png` | 写入目标和 FM 收音机位图，左原图、右构建结果 |
| `menu/component4.patched.bin` | 写入字形与位图后的外部资源镜像 |
| `menu/wordlist.md` | 逐条对照固件地址、日文原文、中文译文与写回状态 |
| `menu/build.json` / `menu/verify.json` | 槽位写回明细、跳过原因及回读测宽校验报告 |
| `menu/glyphs.json` | 全部重绘汉字的码位与点阵记录（`mapping`、`records`），其中沿用原码位的汉字列于 `redrawn_native` |
| `menu/52E127-zh-full-verify-only.dat` | 离线回读验证用 DAT 固件包（保留原厂 Bank 1 版本 `3.31`） |

### 2. 生成运行目录并启动

原厂固件只需要两条命令。首次从 DAT 创建独立的设备目录，之后直接启动即可。

```sh
uv run --locked id52 runtime 52E127.dat build/radio --icf 52_JPN_250909.icf
./emu.sh --dir build/radio
```

汉化版可将第一条命令中的 DAT 换为 `build/zh/menu/52E127-zh-full-verify-only.dat`，并为该设备选择另一个新目录。

转换时 `--icf` 会生成 `eeprom.bin`，也可使用 `--eeprom 文件.bin` 复制已有设置，省略则初始化空白 EEPROM。可追加 `--sd 文件.img` 复制 SD 卡。启动时 `--eeprom` 和 `--sd` 可分别指定外部文件，直接写回。详见[运行目录与物理存储](docs/hardware/storage.md)。

> **运行环境说明**：`./emu.sh` 默认调用 **PyPy 3.11** 运行 `id52-emu`。可通过 `--python 3.12` 切换为 CPython，更多参数见 `./emu.sh --help`。

---

## 汉化原理与译文维护

全量汉化由两份核心 JSON 文件协同控制：

- **[wordlists/id52e_127_menu_catalog.json](wordlists/id52e_127_menu_catalog.json)（自动提取）**  
  运行 `uv run --locked id52 catalog` 从 `52E127.dat` 生成。记录页面（`pages`）、设置项（`items`）、选项（`options`）及独立界面/弹窗文案（`ui_strings`），并在 `japanese_texts` 中索引每条日文原文的出现位置、指针偏移、`text_offset`、运行地址与可用字节数（`slot_bytes`，含结尾 `NUL`）。
- **[wordlists/zh_cn_menu.json](wordlists/zh_cn_menu.json)（人工维护）**  
  编辑 `translations` 字段（schema：`id52-zh-menu-v2`）。以 `component1` 的十六进制偏移为键、值为 `[原文, 译文]`，支持同一日文词在不同语境下独立翻译。译文留空或缺失时自动回退为日文原文；若存在重复键或未收录偏移，构建时会直接报错拦截。

### 关键约束与处理机制

- **英文分支隔离**：清单通过 `ascii_only` 与 `shared_with_english` 标记中英文共用槽位，构建时自动跳过这些槽位，确保英文界面保持字节级原样。
- **统一中文字体**。构建时用 `NotoSansSC-Regular.otf` 重绘全部译文汉字，覆盖字体 0、3、4 及九宫格中文标签。三套字库已有的汉字保留编码并替换点阵，其余汉字使用共用外字槽。菜单正文宽度预算为 `296 px`。
- **九宫格主菜单重绘**：由 [menu_tiles.py](tools/_id52/menu_tiles.py) 生成浅色与深色主题下的普通/选中态 RGB565 位图，直接替换 `component4` 中对应的图像资源槽位。标签和倒影在同一张图中，文字统一维护在 `zh_cn_menu.json` 的 `bitmap_translations` 中，另含写入目标和 FM 收音机标签。原厂清单的 `bitmaps` 覆盖 842 张图，`bitmap_texts` 按英日分支、主题和选中状态组织 12 组标签。详见[位图资源与倒影恢复](docs/evidence/menu-catalog.md#九宫格位图标签与倒影)。

---

## 项目结构

```text
.
├── emu/                        # Python RX 固件虚拟机（CLI: id52-emu）
│   ├── core/                   # RX 指令执行、内存总线与 Hook
│   ├── hardware/
│   │   ├── onchip/             # 片内寄存器、GPIO、ICU、定时器与 ADC
│   │   └── board/              # 板级设备与接口，包括 LCD、音频、EEPROM 与 Sub-CPU
│   ├── runtime/                # 会话装配、虚拟时间、监控与快照
│   ├── utils/                  # 固件镜像诊断、ICF 与 EEPROM 文件处理
│   ├── server/                 # WebSocket 推流与 MCP 桥接
│   ├── ui_server.py            # 命令行入口与 HTTP 服务
│   └── web/ & dist/            # Web 控制台前端源码与构建产物
├── tools/
│   ├── _id52/                  # 固件解包、汉化构建与校验工具集（CLI: id52）
│   │   ├── display/            # 菜单坐标布局（layout）与原厂 SET 菜单渲染模拟
│   │   └── research/           # 像素写入验证、PCode 渲染对照与手册截图比对
│   └── analysis/               # 可选的 Ghidra analyzeHeadless 离线分析脚本
├── wordlists/                  # 原厂文案清单、简体中文译文词表与截图比对基准
├── tests/                      # 单元测试与渲染回归测试
└── docs/                       # 文档目录（指南/架构/硬件结论 + 逆向证据）
    ├── manual.md               # 固件汉化与虚拟机操作手册
    ├── vm-architecture.md      # 虚拟机启动流程与硬件抽象架构
    ├── hardware/               # 硬件与外设分析结论（冷启动/片内外设/LCD/外部总线）
    └── evidence/               # 逆向取证、反汇编原始输出与校验审计证据
```

---

## CLI 常用命令与进阶验证

[pyproject.toml](pyproject.toml) 注册了 `id52` 与 `id52-emu` 两个入口命令，均可通过 `uv run --locked <命令> --help` 查看完整参数：

| 用途 | 命令 |
|---|---|
| 全量汉化构建与回读校验 | `id52 build --verify` |
| 从原厂固件提取文案与偏移清单 | `id52 catalog` |
| 固件解包 / 装包与 DAT 容器检查 | `id52 unpack` / `id52 pack` / `id52 dat` |
| 生成并打开 Display 三语对照图 | `id52 preview`（仅生成可加 `--no-open`） |
| Display 完整验证、打包与测试 | `id52 preview verify` |
| 官方手册截图核对与字体匹配 | `id52 screenshot check` / `id52 screenshot match-font` |
| 文字测宽、字形与行绘制验证 | `id52 text measure-width` / `render-glyphs` / `render-lines` |
| RX 固件反汇编 | `id52 disasm` |
| 模拟 Bank 1 更新选择与回滚 | `id52 update check` |
| 从 DAT 创建模拟器运行目录 | `id52 runtime` |
| 启动交互式固件虚拟机 | `id52-emu`（或 `./emu.sh`） |

### 进阶验证与测试

- **Display 单页与截图基准**：[zh_cn_display.json](wordlists/zh_cn_display.json) 与 [time_set_reference.json](wordlists/time_set_reference.json) 分别用于 Display 首屏写回测试与 TIME SET 官方截图比对。运行完整验证 `id52 preview verify`（Ghidra PCode 路径）需预先配置 RX 处理器模块、`analyzeHeadless`（位于 `PATH` 中或通过 `GHIDRA` 环境变量指定）及 JDK 21。
- **双后端字形渲染对照**：`id52 text render-glyphs --backend emu` 可直接调用内置虚拟机生成大端帧 `build/p1_render/emu_text.bin`（无需依赖 Ghidra）；`--backend ghidra` 则生成小端参考帧 `build/p1_render/text.bin`。当参考帧存在时，`emu` 后端会自动执行字节序转换并比对一致性。
- **指令解码交叉校验**：`build/verify-disasm.py` 支持调用 `rx-elf-objdump` 逐条核对虚拟机执行过的指令长度与助记符，详细审计记录见 [docs/evidence/rx-decode-audit.md](docs/evidence/rx-decode-audit.md)。
- **运行测试套件**：
  ```sh
  uv run --locked python -m tools.analysis.prepare_fixtures
  uv run --locked --isolated --python pypy3.11 python -m unittest discover -s tests
  ```
  首次运行、原厂 DAT、ICF 或词表变化时执行第一条。它在 `build/tests/fixtures/` 生成独立组件、汉化样本、校验 DAT 和 ICF 转换的 EEPROM。可加 `--inventory 路径` 显式导入官方手册截图 `basic-ui-001.png` 和 `ui-002.png`。可用 `--pcode-frame 路径` 导入独立 Ghidra 参考帧，保存到 `build/tests/fixtures/p1_render/text.bin`。缺少对应外部输入时，相关测试会跳过。

  探针默认只读上述输入，输出位于 `build/probes/<版本>/`，手工运行的 `build/radio` 和根目录 EEPROM 不参与自动化。用法见 [AGENTS.md](AGENTS.md)。

---

## 相关文档

完整目录索引见 [docs/README.md](docs/README.md)，目录按**文档类**（指南、架构与硬件分析结论）和**证据类**（逆向取证与校验审计）划分：

- **文档类（`docs/` 与 `docs/hardware/`）**
  - [汉化与虚拟机操作手册](docs/manual.md) — 完整操作流程与复现命令
  - [虚拟机架构：启动流程与硬件抽象](docs/vm-architecture.md) — 会话装配、冷启动时序与外设内部逻辑
  - [RX 主控 CPU 与内存总线](docs/hardware/rx-cpu.md) — `RxCpu` 指令执行、快路径与 `MemoryBus` 映射/诊断
  - [启动及外设接线](docs/hardware/hardware-boot.md) — 早启动空白检查与五版本原生冷启动核对
  - [片内外设](docs/hardware/onchip-peripherals.md) — `SYSTEM` / `ICU` / 定时器 / `GPIO` 与五版本向量表
  - [并行 LCD 控制器](docs/hardware/lcd-controller.md) — ST7796S 并行总线与五版本一致性
  - [Sub-CPU 协处理器](docs/hardware/subcpu.md) — 5 线同步串行协议与 53 字节状态帧
  - [外部外设与协议](docs/hardware/external-peripherals.md) — EEPROM / RTC / SPI / DSP / 按键 / ADC / 音频
- **证据类（`docs/evidence/`）**
  - [RX 解码器对照校验](docs/evidence/rx-decode-audit.md) — `rx-elf-objdump` 指令解码审计
  - [RTOS 任务模型](docs/evidence/rtos-task-model.md) — 固件任务调度逆向分析记录
  - [全量文案清单与写回](docs/evidence/menu-catalog.md) — 三层文案结构、词表与字形注入证据
