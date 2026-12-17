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

构建流程会自动从 `52E127.dat` 提取原厂文案清单并与 `wordlists/id52e_127_menu_catalog.json` 核对，随后按偏移写回中文译文、注入缺失汉字字形、重绘九宫格主菜单标签，并执行回读测宽校验。

构建产物默认输出至 `build/zh/`：

| 产物路径 | 说明 |
|---|---|
| `menu_catalog.json` | 当次构建提取的原厂文案与偏移清单 |
| `menu/component1.patched.bin` | 写入中文文案后的主控 ROM 补丁镜像 |
| `menu/component4.patched.bin` | 注入新增汉字字形与九宫格位图后的外部资源镜像 |
| `menu/wordlist.md` | 逐条对照固件地址、日文原文、中文译文与写回状态 |
| `menu/build.json` / `menu/verify.json` | 槽位写回明细、跳过原因及回读测宽校验报告 |
| `menu/glyphs.json` | 复用的原厂汉字（`stock_mapping`）与新增光栅化字形（`mapping`）映射 |
| `menu/52E127-zh-full-verify-only.dat` | 离线回读验证用 DAT 固件包（保留原厂 Bank 1 版本 `3.31`） |

### 2. 在虚拟机中运行汉化界面

指定日文 EEPROM 镜像，并将 ROM 与外部资源同时指向 `build/zh/menu/` 下的补丁产物：

```sh
./emu.sh --icf 52_JPN_250909.icf \
  --rom build/zh/menu/component1.patched.bin \
  --dsp build/zh/menu/component3.bin \
  --ext build/zh/menu/component4.patched.bin
```

如果只想体验或调试**原厂固件**，可先解包固件镜像再显式指定 `--rom`、`--dsp`、`--ext` 启动模拟器：

```sh
uv run --locked id52 unpack 52E127.dat build/127
./emu.sh --icf 52_JPN_250909.icf \
  --rom build/127/component1.bin \
  --dsp build/127/component3.bin \
  --ext build/127/component4.bin
```

虚拟机仅使用纯硬件模式，`--rom`、`--dsp`、`--ext` 均为必传参数，分别指向对应版本的 `component1.bin`、`component3.bin`、`component4.bin`。详见[启动及外设接线](docs/hardware/hardware-boot.md)。

`--icf` 和 `--eeprom` 二选一。`--icf` 的修改在模拟器复位后保留，退出进程后丢弃。`--eeprom` 会把固件写入直接保存到指定的已有 BIN 文件。

```sh
uv run --locked id52 icf 52_JPN_250909.icf build/eeprom.bin
./emu.sh --eeprom build/eeprom.bin \
  --rom build/127/component1.bin \
  --dsp build/127/component3.bin \
  --ext build/127/component4.bin
uv run --locked id52 icf build/eeprom.bin build/export.icf
```

转换命令按扩展名判断方向，拒绝覆盖已有文件。BIN 为 256 KiB，空缺处填充 `0xFF`。导出使重新计算 `#CD`，不保留自定义注释。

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
- **字库复用与动态注入**：菜单正文区最大显示宽度为 `296 px`。构建时优先复用字体 0、3、4 共有的原厂汉字（`stock_mapping`），缺失汉字通过 `NotoSansSC-Regular.otf` 光栅化后追加写入 `component4`（`mapping`）。
- **九宫格主菜单重绘**：由 [menu_tiles.py](tools/_id52/menu_tiles.py) 生成浅色与深色主题下的普通/选中态 RGB565 位图，直接替换 `component4` 中对应的图像资源槽位。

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
| 启动交互式固件虚拟机 | `id52-emu`（或 `./emu.sh`） |

### 进阶验证与测试

- **Display 单页与截图基准**：[zh_cn_display.json](wordlists/zh_cn_display.json) 与 [time_set_reference.json](wordlists/time_set_reference.json) 分别用于 Display 首屏写回测试与 TIME SET 官方截图比对。运行完整验证 `id52 preview verify`（Ghidra PCode 路径）需预先配置 RX 处理器模块、`analyzeHeadless`（位于 `PATH` 中或通过 `GHIDRA` 环境变量指定）及 JDK 21。
- **双后端字形渲染对照**：`id52 text render-glyphs --backend emu` 可直接调用内置虚拟机生成大端帧 `build/p1_render/emu_text.bin`（无需依赖 Ghidra）；`--backend ghidra` 则生成小端参考帧 `build/p1_render/text.bin`。当参考帧存在时，`emu` 后端会自动执行字节序转换并比对一致性。
- **指令解码交叉校验**：`build/verify-disasm.py` 支持调用 `rx-elf-objdump` 逐条核对虚拟机执行过的指令长度与助记符，详细审计记录见 [docs/evidence/rx-decode-audit.md](docs/evidence/rx-decode-audit.md)。
- **运行测试套件**：
  ```sh
  uv run --locked python -m unittest discover -s tests
  ```
  *注：部分依赖单页预览产物（如 `build/zh/component4.patched.bin`）或官方手册截图的测试用例，在缺少对应前置文件时会自动跳过。*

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
