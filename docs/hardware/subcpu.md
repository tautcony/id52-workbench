# Sub-CPU 协处理器与同步串行总线

对象：`emu/hardware/board/subcpu.py`（`SubCpuDevice`），对应 ID-52 主控（`IC1: Renesas R5F571MLDDBG`）与副控（`IC2: STM32L051R8H6`，Cortex-M0+，`3.02-E00`）之间的 5 线 GPIO Bit-Bang 同步串行接口。

## 1. 物理引脚映射（`PORT6` / `PORTG`）

五版固件（`1.22`–`1.27`）寄存器与位掩码完全一致，所有引脚空闲电平均为高电平（`1`）：

| 信号 | 方向 | 端口与引脚 | 寄存器 / 掩码 | 说明 |
| --- | --- | --- | --- | --- |
| `CLK` | Master → Slave | `PORT6.bit4` | `0x0008C026` (`0x10`) | 串行时钟，主机驱动；TX 在上升沿采样，RX 在下降沿输出 |
| `MOSI` | Master → Slave | `PORT6.bit6` | `0x0008C026` (`0x40`) | 主机数据线；在 `REQ == 1` 时兼作 Slave RX-ACK（拉低表示开始接收） |
| `REQ` | Master → Slave | `PORT6.bit7` | `0x0008C026` (`0x80`) | 低有效，主机发起 TX 事务请求 |
| `ACK` | Slave → Master | `PORTG.bit1` | `0x0008C050` (`0x02`) | 低有效，从机应答主机 TX 请求；断连时保持高电平触发 `TPU2` 超时 |
| `MISO` | Slave → Master | `PORTG.bit6` | `0x0008C050` (`0x40`) | 从机数据线；空闲高电平，队列有待发帧时拉低通知主机（RX-REQ） |

## 2. 双向传输状态机

`SubCpuDevice.install(gpio)` 在 `PORT6` 的 `REQ`、`CLK`、`MOSI` 上注册引脚边沿回调，传输位序统一为 **LSB-first**：

1. **Master → Slave（TX）**：
   - `REQ` 下降沿且 `connected == True` 时，从机拉低 `ACK` 并激活接收状态 `_tx_active`；
   - `REQ == 0 && ACK == 0` 期间，每个 `CLK` 上升沿采样 `MOSI` 拼装字节；
   - `REQ` 上升沿拉高 `ACK` 并结束帧；若首字节为 `0xFB`（SYNC）或符合 `0xFC ... 0xFE` 帧格式，则调用 `queue_status_frame()` 提交偏移为 0 的 53 字节完整状态帧。若队列中已有待发的完整状态帧，就在原位置替换成最新状态，避免主控切换键盘扫描行后仍读到上一行的列值。正在发送的帧和其他偏移的增量帧保持不变。见[矩阵列值回归测试](../../tests/emu/hardware/board/test_bitbang.py)。
2. **Slave → Master（RX）**：
   - `_rx_queue` 非空且当前不在接收中时，从机主动拉低 `MISO` 向主机发出 RX-REQ；
   - 当 `REQ == 1` 且主机拉低 `MOSI`（下降沿）表示确认接收时，弹出队首帧进入 `_rx_active`；
   - 每个 `CLK` 下降沿向 `MISO` 输出下一位（LSB-first），帧字节发完后恢复 `MISO = 1`；
   - `MOSI` 上升沿结束当前 RX 帧，若 `_rx_queue` 仍有待发帧则继续拉低 `MISO` 发起下一帧，否则释放 `MISO = 1`。

## 3. 帧格式与字节转义

线上传输帧格式为：

```text
[start (0xFC | 0xFD)] [offset] [escaped payload...] [end (0xFE)]
```

- **转义规则（`escape_payload` / `unescape_payload`）**：载荷中凡 `>= 0xFB` 的字节（`0xFB..0xFF`）均转义为两字节 `[0xFF, b & 0x0F]`，避免与帧边界同步字（`0xFB`/`0xFC`/`0xFE`/`0xFF`）冲突；协议无校验和。
- **增量更新**：旋钮（`0=DIAL`, `1=VOL`）旋转时，`adjust_encoder(idx, delta)` 对 8-bit 计数器累加（`& 0xFF`）并仅发送偏移 `48` 起的 2 字节增量帧 `encode_frame(48, bytes(self.encoders))`，无需重传整帧。

## 4. 53 字节状态帧布局

主控接收后由 `0xFFE974FA` 写入内存 `0x4B21A + offset` 并置 `[0x4B29E] = 1`：

| 字节偏移 | 长度 | 内容与模型默认值 | 用途 |
| --- | ---: | --- | --- |
| `0..5` | 6 | `"302E00"` | Sub-CPU 固件版本串（对应 `3.02-E00`） |
| `6..11` | 6 | `"010000"` | 副控子状态标识 |
| `32..33` | 2 | `0C 00` | `TEMP`（`IC2.PA0`，环境温度 NTC 采样，`0xFFE97D71`） |
| `34..35` | 2 | `0C 00` | `TTEMP`（`IC2.PA1`，功放温度 NTC 采样，`R80 NTCG10` + `R86 10 kΩ`，温度越高电压越高，`0xFFE97D82`） |
| `36..37` | 2 | `04 78` | DC IN（`IC2.PA4/PC4`，`0xFFE97D93`） |
| `38..39` | 2 | `06 58` | 电池检测（`IC2.PA5 BTKENSA`，`0xFFE97DA4`） |
| `40..41` | 2 | `06 37` | 电池电压采样（`IC2.PA2 BTSENC`，`0xFFE97DB5`） |
| `42..43` | 2 | `0C 00` | `TXI-V`（发射电流采样，`IC301 INA180A1IDBVR` 20 V/V 放大 `R1018//R1019//R1020` 三并联 `0.1 Ω` 检流电阻，`0xFFE97DC6`） |
| `44..45` | 2 | `0C 00` | `VOX`（`IC2.PC1`，麦克风 VOX 电平采样，`0xFFE97DD7`） |
| `46..47` | 2 | `0C 00` | 其余模拟采样（对应 `IC2.PC0 REMOTE` 等，待定性） |
| `48..49` | 2 | `encoders[0]`, `encoders[1]` | `S12 [DIAL]`、`[VOL]` 双联编码器（`F082EN7510W-1`）8-bit 计数（`ENCODER_OFFSET = 48`） |
| `50` | 1 | `key_columns`（默认 `0xFF`） | 前面板按键矩阵（`S1..S11`，`SKRBAAE010`）当前行选的列电平（低有效，由 `KeypadMatrix` 实时更新） |
| `51` | 1 | `0x01` | 输入状态字（`0xFFEAF749..0xFFEAF76D` 采样：`bit0` 低有效 = `S15 [PTT]` / `P-PTT`，经 `0xFFE97E3D`/`0xFFE7520F` 写入 `0x47665.bit7`；`bit1` 高有效 = `0x47665.bit6`；`bit2` 高有效 = 主频段条形表 8 格） |
| `52` | 1 | `0x0C` | 主/副接收机 PLL 锁定标志（bit3 主、bit2 副，高有效） |

## 5. 运行中切换电源（固件 1.27）

电池和 DC IN 独立输入。默认连接 12.0 V 外部电源并装有 7.4 V 锂电池，干电池预设 7.5 V。使用 `{"type":"power","battery_mv":7800,"external_mv":13800}` 分别更新两路，`external_connected=false` 断开外部输入并保留其设置。暂停时要先推进仿真时间，固件才会采样。

- `0xFFE97D93 / 0xFFE97DA4 / 0xFFE97DB5` 分别读取偏移 36、38、40 开始的两个字节，按 `(hi << 7) + lo` 重组。按 `0xFFEC883F / 0xFFEC8865` 的显示换算反推采样。DC 取 `4 × round(mV × 0x43BC / (10 × 0x2010C))`，电池取 `round(mV × 0x8BDD0 / (10 × 0x7DAF0))`。旧采样把 12.0 V 和 7.4 V 显示成了 9.7 V 和 6.0 V。
- [TMR0/1](onchip-peripherals.md#tmr01-与电源采样) 周期中断驱动采样，约 20 次后经 `0xFFEC832B / 0xFFEC861F / 0xFFEC7E7A` 更新电池 `0x403DC` 和外部 `0x403DE`。从 1.27 的 VOLTAGE 页面快照连续观察，外部 12.0 V 调至 13.8 V 后原页更新。充电时固件可用 Charging... 替代电池读数。断开外部输入显示 ---V，电池从 7.8 V 调至 8.2 V 后原页更新。尚未校准实机电池包和充电行为。
- `0xFFEC7A80` 取 DC 采样右移两位，与 `0x4C` 等阈值比较。识别外接后 `0xFFEC7B4F` 写入状态 6，最终反映在 `0x41BE7`。详见[待机背光](lcd-controller.md#5-待机背光与供电127)。
- 干电池使用低检测采样并拉高 P4.0，锂电池恢复检测采样并拉低 P4.0。`0xFFEC7BD1` 检测引脚变化后请求刷新，`0xFFEC7BF5` 读取采样，`0x403BE` 随两种预设分别变为 0、1。该映射模拟检测输入，不能据此推断所有电池型号、充电行为或真实欠压阈值。

复现命令使用原厂组件和 `52_JPN_250909.icf`，启动 6500 ticks，缩短计时并关闭 Dim Screen 以隔离背光开关。

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.hardware.board.test_peripherals.EndToEndHardwareDspTests.test_power_action_drives_firmware_and_dc_backlight tests.emu.runtime.test_snapshot.SnapshotTests.test_power_roundtrip_and_reset
```

保持原始 `52_eeprom.bin` 设置（内存副本），tick 6500 从外部切到锂电池，tick 7300 时 `0x41BE7 = 0`，tick 78300 时 PG7 低、PF5 高。切回外部后 tick 79100 时状态恢复 6、PG7 高。

单独验证电压刷新时使用原厂 1.27 和 ICF，启动 6500 ticks，每次改压再推进 3200 ticks 后读取固件采样值。

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.hardware.board.test_peripherals.EndToEndHardwareDspTests.test_voltage_samples_refresh_without_source_change
```

## 6. A/B 接收机与 Band Scope

ID-52 的 IC2 通过 PLLCK、PLLDATA 和各路 STB 控制 LMX2571。IC206 对应 A 路，IC205 对应 B 路。模拟器拼接主控发给 IC2 的增量写入，按大端 Hz 读取 TX 偏移 8–11、12–15。20、21 分别控制两路。实测 00 工作、02 停用，其他值尚未定性，暂保留频率。TX 指总线发送方向。

从仓库根目录运行。探针使用原厂 component、ICF 夹具 EEPROM、6500 ticks 冷启动，各组从同一快照开始。结果在 `build/probes/<版本>/rf/`。

```sh
for fw in 127 122; do
  uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_rf "$fw"
  uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_rf "$fw" ptt
done
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_rf 127 receive
```

每个待机频点上方 25 kHz 放置带宽 4 kHz、强度 100 的信号。空闲 2000 ticks 后按 MENU、DOWN、ENT，每键后运行 650 ticks，最后再运行 2000 ticks。两版均得到以下结果。末列仅在 1.27 读取。

| 场景 | 待机控制字 A/B | 扫描时 A/B | 非零 ADC | 0x4BDFC |
|---|---|---|---|---|
| air 单 A 120.500 AM | 00/02 | 自扫 / 关闭 | AN006 350 | 0 |
| single 单 A 146.010 FM | 00/02 | 守候 / 扫描 | AN007 328 | 1 |
| single_b 单 B 440.000 FM | 02/00 | 扫描 / 守候 | AN006 328 | 1 |
| dual 双守候主 A | 00/00 | 自扫 / 守候 | AN006 328 | 0 |
| dual_b 双守候主 B | 00/00 | 守候 / 自扫 | AN007 328 | 0 |

每组扫描路有 31 个不同频点，另一路不变。相邻两次写入间均有对应 ADC 读取，首读延迟见探针 ADC delays。记录的是模拟器数据寄存器访问，无法据此断言硬件转换完成时刻。1.27 单 A 截图中航空峰在中心右一列，VHF 峰在右五列，瀑布亮点与峰对齐。双守候显示压缩频谱。

ID-52 和 PLUS 的模拟 RSSI 在换频时立即更新。命中信号并保持 5 ticks 后，对应 ANOISE/BNOISE 拉低，离频立即恢复高电平。面板的 60 ticks 状态判定独立于静噪。旧模型用 60 ticks 延迟抑制 BUSY 短亮，导致 [Memory Scope](../evidence/memory-scope-127.md) 每次换频都在静噪打开前结束采样，前台 S 表有信号而扫描柱为空。5 ticks 是模拟参数，未用实机标定。

单频段后台扫频时，偏频注入不应触发前台 BUSY。主接收机自扫经过注入频率时，固件会短暂拉高 PORTF.5，探针检查亮灯前是否调谐到注入信号。1.27 的 receive 对照在 146.010 MHz 同频注入 1200 ticks，A 路 S 表满格，BUSY 亮，B 路守候。PTT 对照中两版按住 300、1200 ticks 均亮 TX，控制字为 02/00，松开 600 ticks 后恢复 00/00。

面板按物理接收路径显示。频率为零显示关闭，连续三次间隔 1–50 ticks 的非零换频显示扫描，其他短驻留显示调谐。驻留满 60 ticks 后按 PORTC.0/1 低电平显示收听，高电平显示守候。收听表示静噪打开，未验证解调音频。快速连续转动 DIAL 可能短暂显示扫描。时间阈值是模拟参数。尚未核实广播 FM、其他扫速和不同调制的滤波与静噪曲线。PLUS 根据用户实测启用同一 Sub-CPU 接口，未独立标定。ID-50 走[直连 PLL](external-peripherals.md#id-50-j105-射频接收与扫频)。
