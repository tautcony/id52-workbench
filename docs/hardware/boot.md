# 原生冷启动与外设接线

主控默认从复位向量启动。CLI 保留 `--hardware`，Python 入口保留 `legacy_hle` 兼容参数，两者都只运行硬件模式。CPU 仍提供调试器可用的 HookManager，设备不注册函数地址。原有等待和比较循环优化按指令序列定位，MMIO 轮询和 LCD 写入逐条执行。

## 早启动（代码 Flash 空白检查）

更新包只提供代码 Flash 上半区（`0xFFE00000–0xFFFFFFFF`，2 MiB）。运行目录保存完整 4 MiB，转换时低 2 MiB 初始填 `0xFF`，FACI 可擦写该区域。以下记录说明空白初值对启动检查的影响，升级后的内容可能改变。见[运行目录与物理存储](storage.md)。

- 复位入口 `0xFFFFE2E9` 调用 `0xFFFFE89F`（`1.22` 与 `1.27` 在 `0xFFFFE873..0xFFFFE902` 字节完全一致），在栈上构造 16 个 `0xFF` 与 `0xFFDFFFF0` 起始的 16 字节逐字节比较；
- 擦除态全为 `0xFF` 时，经 `0xFFFFE8C4` 正常返回 `0xFFFFE2ED` 继续启动；若返回非 `0xFF`（未映射宽松总线曾返回 `0x00`），固件会将 `0xFFFFF3E0..0xFFFFF794` 复制到 `0x0007D300` 并调用 RAM 例程 `0x0007D348`，最终写 `SWRR`（`0x000800C2 = 0xA501`）触发软件复位。

## 两条接收链路

以下地址用于复核 1.27 的反汇编。生产设备只绑定引脚、寄存器和中断。

| 线上的事件 | 固件端的证据 |
|---|---|
| PORT6 发出 Sub-CPU 请求，PORTG.6 拉低通知应答 | `0xFFE9704A` 处理 RX。接收完成后，固件将 `0x44E82/83` 的待处理位转到 `0x44E84/85`。与 `0xFFE97095` 相关的 bit0 通过正常收包完成。 |
| 按键和编码器的状态请求 | `0xFFEAFE63` 调用 `0xFFE97A19` 请求更新，经 `0xFFE972F5`、`0xFFE97353` 发出。随后 `0xFFE9755C` 与 `0xFFE975CA` 分别读取 bit2 的待处理和完成状态。 |
| DSP 通过 PORT3.4 请求传输，主控拉低 PORT2.5，以 SCI1 交换字节 | `0xFFED9D4A` 调用 `0xFFE8DC09`。SCI1 基址为 `0x8A020`，向量 60 的接收处理读取 RDR。`0xFFED961D` 收长度和帧体，`0xFFED95B9` 检查命令对应的长度。 |
| SCI1 返回 `16 00 [20 bytes] FF` | 首字节表示其后 22 字节。命令 0 经 `0xFFED9756` 复制 20 字节并置 `0x45B1C.bit7`。`0xFFED9D86` 消费该位并置 `0x4D8E8`，使 `0xFFEB6DEF` 的查询返回成功，无需在 `0xFFEB6DF7` 清零超时计数。 |

仅发送命令、数据和终止字节时，虽有 22 次 RXI，初始化标志仍为零。补上长度后，1.27 在 4500 ticks 已置位。DSP 启动信息采用镜像版本的 ASCII 字节，其余补零。这是根据接收端长度与行为构造的应答，尚未用实机抓包核实全部字段。SCI1 按 TDR 写入立即交换一个字节，启动帧发完后返回空闲值。

## 面板与状态字

- PORT3.5 与 PORT3.1 分别接 SQL 和 POWER，均为低有效。`0xFFEBB2D9` 由固件自行采样。`0xFFEBB695` 负责启动扫描。K1_4 是 MENU，冷启动无需按键。详见[侧键验证](side-keys.md)。
- PORTC.6 提供数据，PORTC.5 上升沿移入位，PORTJ.3 上升沿锁存。取锁存值与 `0x1E` 的按位与，行 1 至 4 依次为 `0E / 16 / 1A / 1C`。全行检测为 `00`。固件通过 `0xFFEBB30C` 与 `0xFFEBB402` 读取状态包第 50 字节的 bit2 至 bit4。MENU 按下时为 `EF`，释放为 `FF`。旋钮计数通过偏移 48、49 传递。
- `0xFFEAF749` 起的三个查询读取偏移 51，bit0 低有效，bit1、bit2 高有效。空闲值为 `01`。误置为零时，`0xFFE7520F` 将首路激活，随后 `0x47665/66` 为 `80 40`，`0x4BA82.bit7` 阻止旋钮操作。该现象与 `0xFFE6D40A` 读取的锁键位无关。
- 偏移 52 的 bit3、bit2 分别由 `0xFFE97E73`、`0xFFE97E65` 读取。模型以 `0C` 表示两路均已锁定，清零会出现 UNLOCK。该模型只报告稳定状态。
- BACK、MENU 和旋钮均交由固件消抖与分发，包括提示框和语音停止逻辑。会话不再改写 EEPROM 校准字节。

## CMT1、DMAC0 与 DAC

1.27 在 `0xFFEFA6EE` 配置 DMAC0。目的地址为 DAC 的 `0x88040`，DMCRA 为 `0x00080008`，DMTMD 为 `0x5101`，DMRSR0 选择向量 29。此前首次比较匹配就把中断交给 CPU，`0xFFE82098` 的中断处理立即停止 CMT1，提示音只持续约 512 条指令，短于一个 8 kHz 音频采样周期。

ICU 现在优先将匹配请求交给已启用的 DMA 通道。重复传输时 DMAC0 将数据送入 DAC；固件切换到普通传输并排空后，后续请求才由 CPU 处理。主机提示音仍根据定时器频率合成，语音则从 SSI 与 DMAC4 路径取得 PCM。

## 复核方式

在仓库根目录运行以下命令。测试从 `build/tests/fixtures/` 分版本加载组件 1、3、4，使用空白 EEPROM 和固定时钟，检查出厂初始化后的 440.000 MHz 区域。

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest discover -s tests -t . -p 'test_hardware_boot.py'
```

历史实验使用当时的 EEPROM 副本。五版在 7000 ticks 采样时，去掉顶部 24 行后的 RGB565 SHA-256 前缀均为 `e4d44dc54bbb`，DIAL +2 并再推进至 7550 ticks 后为 `0068e707b3c4`。两次分别显示 146.010 和 146.020 MHz。五版的 SWRR 计数及注册 Hook 数均为零。旧版菜单传输可能跨越多个采样点。诊断中应区分已实现的 ICU.IR[138]（`0x8708A`）等待与未实现 MMIO 轮询。

### 1.27 同版本升级的检查、编程和软件复位

用原厂 1.27 生成的设备目录副本、52_eeprom.bin 副本、带 52E127.dat 的 128 MiB SD 镜像副本启动。菜单依次选 SET → SD Card → Firmware Update，同意提示，备份选 NO，选择 52E127 并确认。仅在副本上复现，固件会实际擦写 Flash。可用 `curl -s localhost:8520/api/snapshot -o build/127/checkfile/live.id52snap` 取现场，检查 manifest.json 和 ram_low.bin。以下 tick 取自一次按键重放，随操作时机变化。

- 冷启动 tick 444 和升级 tick 45073 均执行 0xFFEFE499 的 SSTR.B，清空 0x41B18 起 0x4B0 字节。启动时 tick 1482 由 0xFFF00D5D 从 0x42810 复制 0x37C 字节到 0x41BF0。升级清零后 0x4F131.bit7 为零，0xFFF00D43 的 BTST 后走 0xFFF00D46，未复制。源表 0x4298F 仍有 39 3E 4E 重复三次。监测块写入需覆盖 MemoryBus._resolve，单看 write_u8 会漏掉 SSTR 和 SMOVF。
- 0xFFEFE00C 调用插值函数前，0xFFEFDF57 经 0xFFEFDD7B 调用 0xFFF8BD39 做长除法。0xFFF8BDC5、0xFFF8BDD6 和 0xFFF8BDE5 的 DIVU 除数 R3 为零。原模型保留目的寄存器，返回 R2:R1 = 00000004:5A018C00，0x2416 起三个大端断点都是 0x8C00。用 `uv run --locked id52 disasm --rom build/127/component1.bin 0xFFEBF0F3 0xFFEBF125` 查看循环。0xFFEBF108..110 比较 R7=0 和 R4=0x8C00，每轮减去 R15=0，无法退出。
- [RXv2 指令手册 DIVU](https://www.renesas.com/en/document/mas/rx-family-rxv2-instruction-set-architecture-users-manual-software?r=1531576#page=78) 规定除零置 O，目的值未定义。模拟器统一选零，实机结果未测。此时校准区仍为零，原厂代码自行进入 LOADING。不能从这项实验推断实机需要补写校准表。
- RAM 中的升级程序在 0x7D4FB 用 BTST 读 0x007FE082.bit7，即大端 FSTATR.bit15。只提供 32 位状态会导致字节轮询超时。0x7D500 是超时计数递减。0x7D342 和 0x7D37D 向 SWRR 写 0xA501，随后原地等待。会话在指令结束后处理复位，从现有 Flash 重新取复位向量。
- 从 tick 44700 的检查阶段快照恢复，不改 PC、RAM 或 ROM。观察到 RX Code 擦写累计 3375104 字节、一次软件复位、复位后 tick 12623 回到主屏。快照 chips/rx-code.bin 上半区等于原厂 component1.bin，下半区前 0x1F8000 字节与上半区相同，最后 0x8000 字节为 FF。另从冷启动按菜单重放，复位后 tick 11097 返回主屏，完整 4 MiB Code Flash 与快照重放结果逐字节一致。同版本会跳过相同块，未验证跨版本改写上半区、断电恢复或实机时序。

回归用 `uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.core.test_chip_storage tests.emu.core.test_cpu_decode.TestRxDecodeFixes`。
