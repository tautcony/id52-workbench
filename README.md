# Icom ID-52E 固件模拟器

在电脑上运行 Icom ID-52E 原厂固件，通过浏览器操作电台面板、查看 LCD 画面、播放开机音和语音提示。模拟器从复位向量开始执行 Renesas RX 主控指令，由固件完成设备初始化、处理按键并绘制界面。

![ID-52E 模拟器运行中的双频主屏、操作面板和运行总览](docs/images/console.png)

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

模拟器执行 [RX 主控指令](docs/hardware/rx-cpu.md)，并模拟[中断、定时器、GPIO 和 ADC](docs/hardware/onchip-peripherals.md) 等片内外设。固件通过[按键和板级接口](docs/hardware/external-peripherals.md)读取输入，向 [LCD 控制器](docs/hardware/lcd-controller.md)写入画面，并可读写 EEPROM 和 [SD 卡镜像](docs/hardware/sd-card.md)。

各外设支持的功能与已知限制见[外设覆盖清单](docs/hardware/peripheral-audit.md)。实现细节见[模拟器架构](docs/architecture.md)和[文档索引](docs/README.md)。

---

## 固件汉化

ID-52E 1.27 汉化版将原厂日文界面替换为简体中文，涵盖九宫格主菜单、设置项和弹窗。汉化后的「显示语言」仅提供英语和中文两种选项。

| 原厂日文 | 简体中文 |
|:---:|:---:|
| ![日文九宫格主菜单](docs/images/main-ja.png) | ![中文九宫格主菜单](docs/images/main-zh.png) |
| ![日文显示设置](docs/images/language-ja.png) | ![中文显示设置](docs/images/language-zh.png) |
| ![日文时间设置](docs/images/time-ja.png) | ![中文时间设置](docs/images/time-zh.png) |

> [!WARNING]
> 汉化版已验证实机刷写，但并不保证能在所有设备上正常运作。

### 构建与运行

将 `firmware.dat` 和 `settings.icf` 替换为原厂 1.27 固件和配置文件的实际路径。第二条命令中的汉化包文件名也要随原文件名调整，构建目录使用底包文件名去掉扩展名，汉化包名在这个名称后加 `ZH.DAT`。

```sh
uv run --locked id52 build --dat firmware.dat --verify
uv run --locked id52 runtime build/translations/firmware/firmwareZH.DAT build/radio-zh --icf settings.icf
./emu.sh --dir build/radio-zh
```

再次启动时只需运行最后一条命令。打开[控制台](http://127.0.0.1:8520)，点击「连续运行」。汉化版使用独立目录 `build/radio-zh`，与原厂设备分别保存设置。

[默认输出目录](docs/manual.md#输出目录) · [构建产物与进阶验证](docs/manual.md#9-离线汉化与验证) · [译文与字形维护](docs/evidence/menu-catalog.md#3-词表)
