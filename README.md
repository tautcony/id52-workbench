# Icom ID-52 固件模拟器

在电脑上运行 Icom ID-52 原厂固件，通过浏览器操作电台面板、查看 LCD 画面、播放开机音和语音提示。模拟器从复位向量开始执行 Renesas RX 主控指令，由固件完成设备初始化、处理按键并绘制界面。

![ID-52 模拟器运行中的双频主屏、操作面板和运行总览](docs/images/console.png)

## 模拟器功能

- **面板交互**。支持按键、旋钮和 LCD 实时显示，菜单切换、选中状态和弹窗均由固件绘制。
- **音频播放**。浏览器通过 Web Audio 实时播放固件输出的 8 kHz 音频，包括开机音、按键提示音和语音。快进时静音。
- **时间控制**。支持实时运行、快进、暂停和单步推进，最小步长为 1 ms。控制台同步显示仿真时间、实际用时和运行倍率。
- **硬件监控**。可调整电池电压和外部供电，查看 CPU、中断、GPIO、ADC 和内存状态。
- **快照与自动化**。可保存和恢复运行现场，通过 MCP 重复执行按键和旋钮操作。浏览器与 MCP 共用同一个仿真时钟。

详细操作和客户端配置见[仿真控制台与 MCP](docs/emu-console.md)。

## 快速开始

从 Icom 官网下载对应机型的固件（`.dat`）和配置文件（`.icf`）。配置文件也可以使用自己从电台备份的 ICF 文件。

安装 [uv](https://github.com/astral-sh/uv) 后，在仓库根目录执行以下命令。请将示例中的 `firmware.dat` 和 `settings.icf` 替换为实际文件路径。

```sh
uv sync --locked
uv run --locked id52 runtime firmware.dat build/radio --icf settings.icf
./emu.sh --dir build/radio
```

打开 [Web 控制台](http://127.0.0.1:8520)，点击 **连续运行**。模拟器默认暂停。等 LCD 显示主屏后，按下 **MENU**，转动旋钮观察菜单选中项的变化。

`id52 runtime` 只需在创建设备时执行一次。以后运行 `./emu.sh --dir build/radio` 即可使用同一设备。启动脚本默认用 PyPy 3.11 运行 `id52-emu`，可用 `./emu.sh --python 3.12 --dir build/radio` 切换到 CPython。

### 临时验证 DAT

```sh
./emu.sh firmware.dat
./emu.sh --dat firmware.dat --icf settings.icf
```

每次启动都会创建临时设备，正常退出后清理。默认使用空白 EEPROM。可用 `--icf` 或 `--eeprom` 导入设置，也可用 `--sd` 加载 SD 卡副本。写入只影响临时设备，原文件保持不变。

### 保存设备状态

每个运行目录对应一台独立设备。比较不同固件时，分别创建目录，使用同一份 ICF 初始化，便于从相同设置开始操作。

- 创建设备时，`--eeprom 文件.bin` 可代替 `--icf` 导入已有设置，`--sd 文件.img` 可复制 SD 卡镜像。
- 使用 `--dir` 启动时，`./emu.sh` 的 `--eeprom` 和 `--sd` 会直接使用并写回指定文件。需要保留原件时请使用副本。

芯片文件、Flash 擦写和持久化规则见[运行目录与物理存储](docs/hardware/storage.md)。

## 模拟范围

模拟器执行 [RX 主控指令](docs/hardware/rx-cpu.md)，并模拟[中断、定时器、GPIO 和 ADC](docs/hardware/onchip-peripherals.md) 等片内外设。固件通过[按键和板级接口](docs/hardware/id50-id52-boards.md)读取输入，向 [LCD 控制器](docs/hardware/lcd-controller.md)写入画面，并可读写 EEPROM 和 [SD 卡镜像](docs/hardware/sd-card.md)。

设备拓扑、各外设支持的功能与已知限制见[模拟器架构](docs/architecture.md)，其他专题见[文档索引](docs/README.md)。

---

## App Hub 扩展与固件汉化

**App Hub** 在 ID-52 原厂固件的对齐空白区上统一分配 Flash、外部 NOR 与 SRAM，支持将汉化模块与其他常驻扩展打包进同一个 `.dat` 升级包，并通过 `SET → Others → Information → App Hub`（中文界面为「本机信息 → 扩展模块」）管理与查看空间使用。

### 内置模块

| 模块 slug | 入口 | 核心逻辑 |
| :--- | :--- | :--- |
| **`zh_cn`** | 52E / 52J 1.27 | 简体中文界面与字库替换，涵盖九宫格主菜单、设置项和弹窗；汉化后「显示语言」仅提供英语和中文 |
| **`app_info`** | `SET → Others → Information → App Hub` | 必装状态页：查看 4 个统一池（`Code` / `Data` / `NOR` / `State RAM`）已用/剩余及各模块 `Flash` / `NOR` / `RAM` 归属 |
| **`sd_loader`** | 主菜单第 2 页 `SD Apps` / `App Hub` | microSD 动态应用加载器（ABI v1 宿主，详见下表） |
| **`game_2048`** | 主菜单第 2 页 `2048` | 双主题 2048 小游戏：跟随 `0xFFA7C3` 实时主题切换亮/暗图集 |
| **`screensaver`** | `SET → Display` | PLUS 自定义屏幕保护：空闲计时、亮屏/唤醒钩子，Logo 存放于外部 NOR |
| **`mem_scope`** | 存储频道频谱快捷键 | PLUS 存储频道频谱：VFO / MR 扫描显示，支持单次与连续模式 |

### `sd_loader` 与 microSD 动态应用（`.APP` / ABI v1）

`sd_loader` 从 microSD 卡根目录的 `ID-52/Apps/` 加载应用。固件只需包含加载器，应用文件可独立更新。加载器 v1.1.0 提供 7 组能力，兼容性由应用声明的 ABI 主版本、接口表长度和能力位决定。仅运行来源可信的原生应用。

| 文件 | 所需能力 | 用途 |
|---|---|---|
| [HELLO.APP](tools/apps/sd_loader/demo_app.py) | UI | 计数器和按键示例 |
| [SD_FILES.APP](tools/apps/sd_files/) | UI、文件读写、扩展文件接口 | 目录浏览、文件查看与管理 |
| [SD_DUMP.APP](tools/apps/storage_dump/) | UI、Tick、文件读写、EEPROM、SPI Flash | [存储转储与诊断](docs/evidence/real-dump.md)，支持按目标选择 |
| [NES.APP](docs/evidence/nes.md) | UI、Tick、文件读取 | 运行同目录下的 NROM 卡带 `GAME.NES` |

`uv run --locked id52 sd-app --list --plain` 列出可构建的应用。应用默认输出到 `build/sd_apps/`。

### 简体中文界面对照

| 原厂日文 | 简体中文（`zh_cn`） |
|:---:|:---:|
| ![日文九宫格主菜单](docs/images/main-ja.png) | ![中文九宫格主菜单](docs/images/main-zh.png) |
| ![日文显示设置](docs/images/language-ja.png) | ![中文显示设置](docs/images/language-zh.png) |
| ![日文时间设置](docs/images/time-ja.png) | ![中文时间设置](docs/images/time-zh.png) |

> [!WARNING]
> 仅 52E 有实机刷写记录。52J 已通过离线回读和模拟器验证，尚未实机刷写。请按机型选择对应的底包和固件。

### 构建与运行

将 `firmware.dat` 和 `settings.icf` 替换为原厂固件和配置文件的实际路径。以下四模块示例适用于原厂 `52E127.dat` 和 `52J127.dat`。

```sh
uv run --locked id52 bundle --base firmware.dat --with zh_cn,app_info,sd_loader,game_2048
uv run --locked id52 bundle --inspect build/bundles/firmware-bundle.dat
uv run --locked id52 runtime build/bundles/firmware-bundle.dat build/radio-hub --icf settings.icf
./emu.sh --dir build/radio-hub
```

如需单独构建纯汉化包，仍可使用：

```sh
uv run --locked id52 build --dat firmware.dat --verify
uv run --locked id52 runtime build/translations/firmware/firmwareZH.DAT build/radio-zh --icf settings.icf
./emu.sh --dir build/radio-zh
```

再次启动时只需运行最后一条 `./emu.sh` 命令。打开[控制台](http://127.0.0.1:8520)，点击「连续运行」。独立运行目录会分别保存各自的设置。

[App Hub 与扩展开发](docs/app-dev-guide.md) · [SD 卡 `.APP` 开发](docs/sd-app-dev-guide.md) · [ROM/RAM 分区](docs/hardware/storage.md) · [译文与字形维护](docs/evidence/menu-catalog.md#3-词表)
