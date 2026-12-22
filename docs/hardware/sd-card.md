# TF（microSD）卡仿真与验证

默认无卡。启动时可挂载整卡镜像，固件和网页都会直接写回挂载的文件。**实验请使用镜像副本，恢复快照不会撤销介质写入。** 当前实现见[模型边界](#模型边界)，下文先记录各阶段的定位实验。

## 先定位读卡路径

1.27 的本地 component1 有以下静态线索。地址按 ROM 基址 `0xFFE00000` 计算，动态验证见下方 P0 记录。

```sh
strings -t x build/tests/fixtures/127/component1.bin | grep -E 'SD Card Info|Mounting SD Card|FAT32'
uv run --locked python -m tools.analysis.probe_hw find-ref --fw 127 0xFFE5BDB3 0xFFE55356 0xFFE4406C
```

| 文本 | 文本地址 | 大端指针位置 |
| --- | --- | --- |
| SD Card Info | 0xFFE55356 | 0xFFE279D8 |
| Mounting SD Card. | 0xFFE5BDB3 | 0xFFE4406C |

直接搜索 `0xFFE4406C` 无命中。通过追踪菜单状态和缓存写入已定位片内 SD 主机路径。已有 [SCIFA10](external-peripherals.md) 连接 SPI NOR。

### P0 实测（1.27，无卡路径）

已确认选中 `SET > SD Card > SD Card Info` 后弹出 `No SD Card is found.`，相对等时长空闲未新增未处理的 MMIO 地址。该提示不是现场探测控制器寄存器得到的结果。

| 观察项 | 结果 |
| --- | --- |
| 提示消息 | `SET > SD Card > SD Card Info` 按 `ENT` 后弹窗 `No SD Card is found.`，约 300–700 ms 间显示后自动消失 |
| 消息表 | 基址 `0xFFE4353C`，步长 `0x7C`：索引 22（`0xFFE43FE4`）的 `+0xC` 存 `0xFFE5BD86`（`No SD Card is`）与 `0xFFE5BCA5`（`found.`）；索引 23（`0xFFE44060`）的 `+0xC` 存 `0xFFE5BDB3`（`Mounting SD Card.`）与 `0xFFE5BDC5`（`Please wait...`）。绘制路径 `0xFFF2F4A0` 从记录取字段，`0xFFF2E828`/`0xFFF2E86F` 读取记录 22 |
| 未实现 MMIO | 按 `ENT` 前后未新增未实现地址；按键期间相对空闲基线新增的 MMIO 仅为按键扫描输出 `0x8C02C`、`0x8C032`（另见 3 次既有系统/定时器寄存器读取 `0x88044`、`0x8201C`、`0x82010`），无 SD 控制器访问 |
| GPIO 扫描 | 快照中 87 个输入型引脚（`PDR=0, PMR=0`）逐个翻转，50 ms 后按 `ENT`，提示画面对照 87 个全部不变；对周期轮询端口（1、3、4、6、12、16，37 个引脚）改用 600 ms 等待后，只有 `PORT3.1`（POWER）与 `PORT3.5`（SQL）改变画面，均属侧键效果 |
| Sub-CPU 状态帧 | 翻转载荷偏移 12..52 的单个 bit，等待 200 ms 后按 `ENT`；只有偏移 51 的 bit0/bit1 改变画面（文档已记录的 PTT 与输入状态位），其余 bit 全部不变 |

复现前按[测试说明](../../README.md#进阶验证与测试)准备输入。服务使用独立副本。

```sh
mkdir -p build/probes/127/sd-status
cp build/tests/fixtures/eeprom.bin build/probes/127/sd-status/eeprom-p0.bin
# 终端 1（保持运行）：
uv run --locked --isolated --python pypy3.11 id52-emu --dir build/tests/fixtures/127 --eeprom build/probes/127/sd-status/eeprom-p0.bin --port 8520
# 触发冷启动到 6500 tick：POST /api/action {"type":"tick","count":600} × 11
# ICF 初始菜单：MENU → DOWN × 2 → RIGHT × 2 → ENT → DOWN × 13 → ENT → DOWN × 5 → ENT
# 每步后 POST /api/action {"type":"tick","count":600} 再用 GET /api/frame.png 截图
```

上述按键序列每步之间需至少留 400 ms 让界面重绘，直接连续发键会读到过渡帧。保存的截图与诊断在 `build/p0-sd-detect/`（`mcp_04_sd_page.png` 页面、`s3_sdininfo2.png` 提示、`trace_start.png` 菜单快照）。

补充冷启动扫描覆盖 7 个读取端口上的 31 个输入候选。28 个提示画面一致，另 3 个在按 ENT 前已有差异（EEPROM SDA、SQL、Sub-CPU ACK）。这一结果仅限上述采样条件。

### P0 缓存写入与控制器对照（1.27）

[专项探针](../../tools/analysis/probe_sd_card.py) 默认读取 ICF 转换的测试 EEPROM（SHA-256 前缀 `6b704fbf0d6bc09b`）。历史记录的 component1 与解包清单一致，SHA-256 前缀为 `75bee0f8cd4ee512`，EEPROM 为 `e80726e899d0082c`。日志按阶段、PC、操作、地址和值聚合，记录首次 tick 和次数。截图与日志在同一目录。

```sh
mkdir -p build/probes/127/sd-status
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_sd_card > build/probes/127/sd-status/trace.txt
uv run --locked id52 disasm --rom build/tests/fixtures/127/component1.bin 0xFFF68DAC 0xFFF68F07
uv run --locked id52 disasm --rom build/tests/fixtures/127/component1.bin 0xFFEAAFFD 0xFFEAB098
uv run --locked id52 disasm --rom build/tests/fixtures/127/component1.bin 0xFFF79D61 0xFFF79E41
```

**独立 ICF 无卡基线**。启动 6500 ticks 后从 VOICE 移至 SET，再从 DUP/TONE 移至 SD Card。按键序列见上方，每键按住 100 ticks，松开后另等 500 ticks。tick 24500 截图确认选中 SD Card Info。恢复快照后分别空闲 720 ticks 或按 ENT 并等时采样，tick 25220 的描述符和索引分别为 0/0、26/22。仅凭弹窗无法确认菜单路径，VOICE 菜单也会触发相同提示。

**旧 EEPROM 无卡基线**。冷启动 6500 ticks，依次 MENU、ENT、UP、ENT、DOWN × 5。tick 12580 首次停在 SD Card Info，保存快照。分别空闲 720 ticks 或按 ENT 100、松键 120、再等 500 ticks。两组在 tick 13300 采样。避免复用已经弹过提示的快照。

| 写入位置 | 实测结果 |
| --- | --- |
| `0x4F9CC` | tick 1458 由 `0xFFF68FEE` 清零，1459 起由 `0xFFF68EB9` 周期写零，导航和首次 ENT 期间持续 |
| `0x4F9CB` | 初始化 PC 为 `0xFFF68FF6 / 9000 / 9002 / 9005`（后 3 个共用前缀 `0xFFF6`）。周期路径 `0xFFF68EB4` 清 bit3，`0xFFF68F01 / 0xFFF68F04` 分别写入与 0x3F、0x1F 相与的结果 |
| `0x3F4BC`（32 位）、`0xFF8942`（16 位） | 按键前和空闲均为 0。首次 ENT 后 `0xFFE821DD` 写描述符 26，`0xFFE824DA` 写索引 22。大端低字节分别在 `0x3F4BF` 和 `0xFF8943` |

`0xFFEAAFFD` 在 CC 为 0 时返回 0，CC 为 1 时返回 CB.bit3 的反值，CC 为 2 时返回 3，CC 为 3 或 4 时返回 2。`0xFFEAB052` 将返回值 0、1、3 分别映射为描述符 26、27、28。实测无卡路径确认 26 → 22，尚未在界面验证另外两个提示。

**控制器实验**。原 EEPROM 下的历史采样窗口为 1500 ticks。独立 ICF 样本首次写 CMD0 在 tick 5060，现行脚本采样至 tick 5500。以下为合成寄存器应答实验，探针在该实验中跳过 SDHI 寄存器绑定并注入应答，不能用于验证真实 SDHI 模型。每组独立启动，在会话构造后、首个 tick 前绑定 32 位寄存器。只改变寄存器应答，不改 ROM 或缓存 RAM。

| `0x8AC38` | `0x8AC3C` | 固件行为 |
| --- | --- | --- |
| 0 | 0x2000 | `0x4FAD3=1`，CC 保持 0，未发命令 |
| 0x20 | 0 | `0x4FAD3=2`，CC 变 1，`0xFFF79BCD` 轮询第二寄存器 bit13，未发命令 |
| 0x20 | 0x2000 | tick 1469，`0xFFF79DE9` 向 `0x8AC08` 写参数 0，`0xFFF79E17` 向 `0x8AC00` 写 0x300（CMD0） |
| 0x20，首条命令后置 bit0 | 0x2000 | `0xFFF79DA1` 读到 0x21，`0xFFF79DC5` 写回 0x20。随后写参数 0x1AA 和命令 0x408（CMD8），等待第二次完成 |

**状态链**。tick 1458，`0xFFF68DAE` 读取 `0x8AC38`，随后检查 bit5，`0xFFF68DD8` 更新 `0x4FAD3`。两组置位且固定应答的实验均在 tick 1460 由 `0xFFF79917` 将 `0x07087F24` 写成 0x40。`0xFFEF0E82` 读取该字节并提取 bit6。就绪组在 tick 1462 由 `0xFFF68E4B` 写 CC=1，`0xFFF68F1F` 写 CB=0xA0。由此确认 bit5 在当前启动条件下能触发插卡路径，bit13 允许推进至首条命令。

### P1：CMD8 响应寄存器与回显验证（1.27）

沿用 P0 镜像与 EEPROM。此处仍使用合成寄存器应答，验证固件分支。历史实验每组独立冷启动至 tick 1500，固定插卡和就绪位，完成 CMD0。CMD8 之后的命令均保持未完成，以第三条命令区分分支。探针检查命令顺序、参数、响应寄存器和 RAM 传值，任一不符会报错退出。

```sh
mkdir -p build/probes/127/sd-status
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_sd_card --cmd8 > build/probes/127/sd-status/cmd8.txt
grep commands build/probes/127/sd-status/cmd8.txt
uv run --locked id52 disasm --rom build/tests/fixtures/127/component1.bin 0xFFF79CCA 0xFFF79CF5
uv run --locked id52 disasm --rom build/tests/fixtures/127/component1.bin 0xFFF7898C 0xFFF78A08
```

tick 1469，固件写参数 `0x1AA`、命令 `0x408`。完成组由探针置 `0x8AC38.bit0`，固件清位后在 `0xFFF79CF1` 从 **`0x8AC18` 读取 32 位响应**，复制到 `688[R2]`（本次为 `0x070881D8`）。`0xFFF789B1` 从同一地址取回，`0xFFF789B4` 直接比较整字与 `0x000001AA`，未屏蔽高位。

| CMD8 条件 | 第三条命令（参数均为 0） | 判断 |
| --- | --- | --- |
| 未置完成位 | 截至 tick 1500 未发出 | 未读响应，仍在轮询 |
| 完成，返回 `0` | `0x437`（CMD55） | 零响应也会继续发命令 |
| 完成，返回 `0x1AB` | `0x437`（CMD55） | 低位不匹配 |
| 完成，返回 `0x101AA` | `0x437`（CMD55） | 低 16 位相同仍不匹配 |
| 完成，返回 `0x1AA` | `0x705`（CMD5） | 精确回显通过 |

比较失败时 `0xFFF789B8` 跳到 `0xFFF7899F`，该函数经 `0xFFF78AC3` 返回 −9。匹配时从 `0xFFF789BA` 继续，调用 CMD5。判断 CMD8 成功应检查 CMD5，单看后续有命令会误判。

### P2：SDHI 控制器、DMAC2 传输与镜像挂载实测（1.27）

已在 [sdhi.py](../../emu/hardware/onchip/sdhi.py) 实现片内 SDHI（`0x0008AC00..0x0008ADFF`）、SD 2.0 SDHC 虚拟卡状态机及 DMAC 通道 2（`0x00082080`，ICU 向量 44/122），并接入 [machine.py](../../emu/runtime/machine.py)、[snapshot.py](../../emu/runtime/snapshot.py) 与 [ui_server.py](../../emu/ui_server.py)（`--sd` 参数）：

- **数据搬运与时序**：固件读写扇区时将 `DMA_MODE`（`+0x1B0`）置 `0x02`，由 DMAC2 以块模式搬运 `BUF0`（`+0x60`）。`SdhiController` 在 `tick()` 边界推进 DMA，确保固件轮询 `SD_INFO2`（`RXRDY`/`TXRQ`）时能先观测到状态位再完成搬运。
- **分区与格式边界**：
  - 有效 FAT32 需要 `>= 65,525` 个簇（LBA 2048 起始、`spc=1` 下至少 34 MiB）；FAT16 需 `4,085..65,524` 个簇。
  - 设备菜单 `SD CARD → Format`（`0xFFF77240`）会先经 `0xFFEF14B9` 检查 LBA 0 的 `0x55AA` 签名，全零镜像会在 `0xFFF77354` 中止；带最小 MBR 的镜像中，`<= 64 MiB` 会被固件格式化为不可挂载的 FAT12（`0x4F9CB/0x4F9CC = 2002`），`>= 128 MiB` 会格式化为 FAT16（`0x06`）并立即完成挂载（`4004`）。
  - [sd_image.py](../../tools/analysis/sd_image.py) 提供 `--fs {auto,fat16,fat32,unformatted}`（默认 `auto`、`--size-mb 128`），在构造与 CLI 层拦截不可用的格式/容量组合。
- **落盘与网页文件访问**：
  - `SdCard.write_sector()` 在固件 `CMD24`/`CMD25` 写扇区时即时写回 `--sd` 镜像文件；[fatfs.py](../../emu/utils/fatfs.py) 与 [StoragePanel.vue](../../emu/web/src/components/StoragePanel.vue) 提供独立的“SD 卡文件”标签页，支持 FAT16/FAT32 目录浏览、下载、8.3 短文件名上传与删除（操作后即时同步写回镜像文件）。
  - 已在 [test_sdhi.py](../../tests/emu/hardware/onchip/test_sdhi.py) 覆盖无卡超时、初始化与 DMAC2 扇区读写、格式/容量校验、HTTP 文件接口落盘与快照往返。

```sh
# 生成 128 MiB 镜像（支持直接挂载及设备内 Format）
uv run --locked python -m tools.analysis.sd_image build/probes/127/sd-status/sd-128m.img --size-mb 128
# 运行模拟器
uv run --locked --isolated --python pypy3.11 id52-emu --dir build/tests/fixtures/127 --sd build/probes/127/sd-status/sd-128m.img
# 运行 SDHI 单测
uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.hardware.onchip.test_sdhi tests.emu.runtime.test_snapshot
```

### Opening Picture

1.27 原厂 ROM，128 MiB FAT16 卡。固件会写回 EEPROM 和卡，以下使用专项副本。

```sh
cp build/tests/fixtures/eeprom.bin build/probes/127/sd-status/opening.bin
./emu.sh --dir build/tests/fixtures/127 --eeprom build/probes/127/sd-status/opening.bin --sd build/probes/127/sd-status/sd-128m.img --nor build/probes/127/sd-status/opening.nor.bin
# 在 SET → SD Card → Opening Picture 选择图片，预览后按 ENT，选 YES，等写入完成后退出。
./emu.sh --dir build/tests/fixtures/127 --eeprom build/probes/127/sd-status/opening.bin --nor build/probes/127/sd-status/opening.nor.bin
```

- 卡从复位开始在位，约 tick 1400 开始读扇区。仅在 `/ID-52/OpeningPicture/` 放置 `EXUSIAI.BMP`（320×280、24 位）时，启动仍显示 ICOM。实测 tick 18000 后进入菜单，预览成功，确认时固件向 IC27 发出 16 位命令。原先总线将这些写入记为未映射。
- 解锁序列为 `0x05000AAA ← AA`、`0x05000554 ← 55`。擦除用 `80`、再次解锁、扇区地址写 `30`，依次擦除 `0x05FE0000` 和 `0x05FC0000`。缓冲编程用 `25`、`1F`、32 个连续半字、`29`。末 16 字节变为 `ICOM INC 2020.07`。使用写出的尾区，无卡重新创建会话，在 tick 3700 显示自定义图片。标记仅供诊断，图片绘制由固件执行。
- `--dir` 自动选择的 component4（或 `--ext`）提供并行 NOR 基础数据，原文件不改动。前四个 bank 的布局见解包生成的 `component4_map.json`。Bank 0 存界面图与频率字形，Bank 1 存图像、数字掩码与菜单字库，Bank 2 是索引资源，Bank 3 用途待确认。原包的 `0xFC0000..0xFFFFFF` 全为 FF。
- `--nor` 只保存最后 256 KiB，首次擦写时创建。省略时若传入 `--eeprom`，默认在该文件名后追加 `.nor.bin`，否则仅会话内保留。网页“存储 → 存储拓扑”导出完整 32 MiB 芯片。快照保存尾区和未完成的命令，恢复快照本身不会改写磁盘。旧快照缺少该区时使用基础镜像内容。
- 上述历史复现命令使用旧解包目录。新[运行目录](storage.md)使用整片 parallel.bin，图片区在第 0 页内。未验证整片擦除、其他 bank 的升级流程、忙状态时序或实机断电行为。回归测试见 [test_picture_nor.py](../../tests/emu/core/test_picture_nor.py)。

## 模型边界

- [sdhi.py](../../emu/hardware/onchip/sdhi.py) 同时包含 SDHI、DMAC2 和 SD 2.0 SDHC 块寻址卡模型。会话从 `sd_image` 构造卡，复位重置协议状态，保留介质数据。未提供镜像时无卡。
- 镜像是整卡原始数据，长度须为 512 字节的倍数且至少 512 KiB。文件系统解析由固件执行，网页另用 FAT 工具访问镜像。
- `probe_sd_card` 的默认基线使用无卡会话，控制器实验和 `--cmd8` 使用合成寄存器应答。它们验证固件读写和分支。验证实际卡模型应使用 `tests.emu.hardware.onchip.test_sdhi` 或挂载镜像运行模拟器。

## 写入与快照

- 固件写入完成后更新内存镜像，设置了镜像路径时同步写回该文件。网页文件操作也会写回。实验请使用镜像副本。
- [snapshot.py](../../emu/runtime/snapshot.py) 的当前快照版本为 1，保存 SDHI 协议状态、传输缓冲区及卡协议状态。恢复不会回滚已写入的介质文件。使用同一镜像恢复时须自行保留对应的介质副本。

## 验证范围

1. 无卡提示、检测分支及 CMD8 回显由上述 P0/P1 记录覆盖。
2. SDHI 初始化、DMAC2 读写、格式容量和文件接口见 [test_sdhi.py](../../tests/emu/hardware/onchip/test_sdhi.py)，快照往返见 [test_snapshot.py](../../tests/emu/runtime/test_snapshot.py)。实际固件挂载与格式化记录见 P2。
3. Opening Picture 的 NOR 擦写和无卡重启见上方记录及 [test_picture_nor.py](../../tests/emu/core/test_picture_nor.py)。
4. 设置保存后重新加载、传输中热拔插、真机时序及录音吞吐仍需单独验证。

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest discover -s tests -t .
```
