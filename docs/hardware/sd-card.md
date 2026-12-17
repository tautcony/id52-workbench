# TF（microSD）卡仿真设计

目标是让原厂固件从一张虚拟卡读出容量、保存设置，再从同一张卡加载。第一版只做开机前装卡和读取「SD Card Info」。默认无卡，沿用现有启动行为。以下接口均为提案。

## 先定位读卡路径

1.27 的本地 component1 有以下静态线索。地址按 ROM 基址 `0xFFE00000` 计算，动态验证见下方 P0 记录。

```sh
strings -t x build/127/component1.bin | grep -E 'SD Card Info|Mounting SD Card|FAT32'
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

复现（`52_eeprom.bin` 复制到 `build/scratch/` 后用 `--eeprom`，避免服务回写原文件）：

```sh
cp 52_eeprom.bin build/scratch/eeprom-p0.bin
# 终端 1（保持运行）：
uv run --locked --isolated --python pypy3.11 id52-emu --dir build/127 --eeprom build/scratch/eeprom-p0.bin --port 8520
# 触发冷启动到 6500 tick：POST /api/action {"type":"tick","count":600} × 11
# 菜单：MENU → ENT → DOWN → ENT → DOWN × 5 → ENT
# 每步后 POST /api/action {"type":"tick","count":600} 再用 GET /api/frame.png 截图
```

上述按键序列每步之间需至少留 400 ms 让界面重绘，直接连续发键会读到过渡帧。保存的截图与诊断在 `build/p0-sd-detect/`（`mcp_04_sd_page.png` 页面、`s3_sdininfo2.png` 提示、`trace_start.png` 菜单快照）。

补充冷启动扫描覆盖 7 个读取端口上的 31 个输入候选。28 个提示画面一致，另 3 个在按 ENT 前已有差异（EEPROM SDA、SQL、Sub-CPU ACK）。这一结果仅限上述采样条件。

### P0 缓存写入与控制器对照（1.27）

[专项探针](../../tools/analysis/probe_sd_card.py) 使用根目录 EEPROM，仅读入内存。component1 与解包清单一致，SHA-256 前缀为 `75bee0f8cd4ee512`，EEPROM 为 `e80726e899d0082c`。日志按阶段、PC、操作、地址和值聚合，记录首次 tick 和次数。截图与日志在同一目录。

```sh
mkdir -p build/127/sd-status
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_sd_card > build/127/sd-status/trace.txt
uv run --locked id52 disasm --rom build/127/component1.bin 0xFFF68DAC 0xFFF68F07
uv run --locked id52 disasm --rom build/127/component1.bin 0xFFEAAFFD 0xFFEAB098
uv run --locked id52 disasm --rom build/127/component1.bin 0xFFF79D61 0xFFF79E41
```

**无卡基线**。冷启动 6500 ticks，依次 MENU、ENT、UP、ENT、DOWN × 5。tick 12580 首次停在 SD Card Info，保存快照。分别空闲 720 ticks 或按 ENT 100、松键 120、再等 500 ticks。两组在 tick 13300 采样。避免复用已经弹过提示的快照。

| 写入位置 | 实测结果 |
| --- | --- |
| `0x4F9CC` | tick 1458 由 `0xFFF68FEE` 清零，1459 起由 `0xFFF68EB9` 周期写零，导航和首次 ENT 期间持续 |
| `0x4F9CB` | 初始化 PC 为 `0xFFF68FF6 / 9000 / 9002 / 9005`（后 3 个共用前缀 `0xFFF6`）。周期路径 `0xFFF68EB4` 清 bit3，`0xFFF68F01 / 0xFFF68F04` 分别写入与 0x3F、0x1F 相与的结果 |
| `0x3F4BC`（32 位）、`0xFF8942`（16 位） | 按键前和空闲均为 0。首次 ENT 后 `0xFFE821DD` 写描述符 26，`0xFFE824DA` 写索引 22。大端低字节分别在 `0x3F4BF` 和 `0xFF8943` |

`0xFFEAAFFD` 在 CC 为 0 时返回 0，CC 为 1 时返回 CB.bit3 的反值，CC 为 2 时返回 3，CC 为 3 或 4 时返回 2。`0xFFEAB052` 将返回值 0、1、3 分别映射为描述符 26、27、28。实测无卡路径确认 26 → 22，尚未在界面验证另外两个提示。

**控制器实验**。每组独立启动，在会话构造后、首个 tick 前绑定 32 位寄存器，运行至 tick 1500。只改变寄存器应答，不改 ROM 或缓存 RAM。

| `0x8AC38` | `0x8AC3C` | 固件行为 |
| --- | --- | --- |
| 0 | 0x2000 | `0x4FAD3=1`，CC 保持 0，未发命令 |
| 0x20 | 0 | `0x4FAD3=2`，CC 变 1，`0xFFF79BCD` 轮询第二寄存器 bit13，未发命令 |
| 0x20 | 0x2000 | tick 1469，`0xFFF79DE9` 向 `0x8AC08` 写参数 0，`0xFFF79E17` 向 `0x8AC00` 写 0x300（CMD0） |
| 0x20，首条命令后置 bit0 | 0x2000 | `0xFFF79DA1` 读到 0x21，`0xFFF79DC5` 写回 0x20。随后写参数 0x1AA 和命令 0x408（CMD8），等待第二次完成 |

**状态链**。tick 1458，`0xFFF68DAE` 读取 `0x8AC38`，随后检查 bit5，`0xFFF68DD8` 更新 `0x4FAD3`。两组置位且固定应答的实验均在 tick 1460 由 `0xFFF79917` 将 `0x07087F24` 写成 0x40。`0xFFEF0E82` 读取该字节并提取 bit6。就绪组在 tick 1462 由 `0xFFF68E4B` 写 CC=1，`0xFFF68F1F` 写 CB=0xA0。由此确认 bit5 在当前启动条件下能触发插卡路径，bit13 允许推进至首条命令。

下一步在 CMD8 完成后跟踪响应寄存器的读取，对照回显与不匹配值，确认固件进入下一条初始化命令的条件。尚未验证热插拔、真实时序、数据传输或文件系统挂载。

## 模型边界

| 拟放置位置 | 职责 |
| --- | --- |
| `emu/runtime/session.py` | 接收可选 `--sd-image` 路径，构造介质，在 `_reset` 装配检测信号和总线。复位清协议状态，保留已写扇区 |
| `emu/hardware/onchip/sdhi.py` | 只实现实测路径。处理访问宽度、状态清除、数据就绪和完成事件，按虚拟时间推进，按需接 ICU 或 DMA |
| `emu/hardware/board/sdcard.py` | 管理在位状态、初始化、卡身份、容量、命令响应、当前传输及错误。将总线参数换算成逻辑扇区号 |
| `emu/hardware/board/sdimage.py` | 提供 `read_sector(lba)`、`write_sector(lba, data)`，隔离宿主文件操作与协议 |

介质采用普通文件保存整卡原始镜像，包含分区表（如有）。以 512 字节为逻辑扇区，拒绝空文件、长度未对齐、越界和所选卡型无法准确表达的容量。按需读取，保持原始字节顺序。用递增字节模式核对大端 CPU 经数据口读到的 RAM，避免整扇区误换序。分区解析、FAT 和文件操作交给固件。

先用已知内容的 FAT32 测试镜像。按轨迹补齐复位、就绪、容量查询和读块。容量响应与镜像长度共用一个来源。用非零扇区验证字节寻址或块寻址。读完最后一个数据单元才结束传输。未知命令记录 PC 和参数，走对应协议的错误或超时路径。若挂载时已发出写请求，提前实现下述写入层。

## 写入与快照

- 原图始终只读。写入先收满一个扇区，再提交到会话内以 LBA 为键的覆盖层。读取优先查覆盖层。多块写中断只保留已提交块。退出时丢弃未导出的更改，控制台显示脏块数，提供显式导出到新镜像的操作。
- 在 `emu/runtime/snapshot.py` 沿用镜像长度与 SHA-256 校验，挂卡时计算并缓存摘要，要求会话期间底图不变。快照只保存底图标识、覆盖层、检测状态、卡和控制器状态、部分扇区、游标、待完成事件及中断状态。恢复前校验底图、块范围和长度，失败时保持当前会话不变。
- 现有加载器严格检查版本。无卡继续写 v1，有卡写 v2，加载器兼容两版。v1 仅恢复到无卡会话，避免旧加载器静默丢弃卡状态。恢复时整体替换覆盖层，保证同一快照的多次探测互不污染。

## 交付与验收

1. **检测与总线**。提交可复现的探测参数、检测分支 PC、输入极性、首条命令和等待条件。无卡启动与现有测试一致。
2. **读卡**。核对扇区 0、分区起始扇区及最后一块，越界访问返回错误。固件卡信息与镜像的容量、文件系统信息相符。用损坏引导扇区的副本区分无卡与挂载失败。
3. **保存与加载**。保存设置、导出、重新启动后加载并核对一个已改变的设置。验证原图摘要不变。在半块读写和完成事件前各做快照，比较恢复前后的数据与中断顺序。
4. **热插拔**。最后接入会话动作队列。测试传输中拔卡、清除待处理事件、重插和重新挂载。录音吞吐、格式化和真机时序另行验证。

新增介质和协议单测，扩展 `tests/test_snapshot.py`、`tests/test_hardware_boot.py`。修改共享总线或调度后运行全套测试。

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest discover -s tests
```
