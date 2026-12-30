# Sub-CPU 协处理器与同步串行总线（IC2）

对应模块：`emu/hardware/board/subcpu.py`（`SubCpuDevice`）。

## 1. 实机情况

ID-52 主控 `IC1`（Renesas `R5F571MLDDBG`）与副控 `IC2`（`STM32L051R8H6`，Cortex-M0+，固件 `3.02-E00`）通过 5 线 GPIO 同步串行总线通信，所有引脚空闲为高电平（`1`），位序统一为 **LSB-first**。五版固件（1.22–1.27）引脚分配一致：

| 信号 | 方向 | 引脚 | 寄存器 / 掩码 | 说明 |
| --- | --- | --- | --- | --- |
| `CLK` | Master → Slave | `PORT6.bit4` | `0x0008C026` (`0x10`) | 串行时钟；TX 上升沿采样，RX 下降沿输出 |
| `MOSI` | Master → Slave | `PORT6.bit6` | `0x0008C026` (`0x40`) | 主机数据线；`REQ == 1` 时兼作 Slave RX-ACK（拉低开始接收） |
| `REQ` | Master → Slave | `PORT6.bit7` | `0x0008C026` (`0x80`) | 低有效，主机发起 TX 请求 |
| `ACK` | Slave → Master | `PORTG.bit1` | `0x0008C050` (`0x02`) | 低有效，从机应答 TX 请求；断连保持高电平触发 `TPU2` 超时 |
| `MISO` | Slave → Master | `PORTG.bit6` | `0x0008C050` (`0x40`) | 从机数据线；有待发帧时拉低发出 RX-REQ |

### 帧格式与转义

```text
[start (0xFC | 0xFD)] [offset] [escaped payload...] [end (0xFE)]
```

载荷中 `>= 0xFB` 的字节（`0xFB..0xFF`）转义为 `[0xFF, b & 0x0F]`；无校验和。

### 53 字节状态帧布局（主控写入 `0x4B21A + offset`，置 `[0x4B29E] = 1`）

| 偏移 | 长度 | 默认值 | 含义 |
| --- | ---: | --- | --- |
| `0..5` | 6 | `"302E00"` | Sub-CPU 固件版本（`3.02-E00`） |
| `6..11` | 6 | `"010000"` | 副控子状态标识 |
| `32..33` | 2 | `0C 00` | `TEMP`（`IC2.PA0` 环境温度 NTC） |
| `34..35` | 2 | `0C 00` | `TTEMP`（`IC2.PA1` 功放温度 NTC） |
| `36..37` | 2 | `04 78` | DC IN 电压采样（`IC2.PA4/PC4`） |
| `38..39` | 2 | `06 58` | 电池检测（`IC2.PA5 BTKENSA`） |
| `40..41` | 2 | `06 37` | 电池电压采样（`IC2.PA2 BTSENC`） |
| `42..43` | 2 | `0C 00` | `TXI-V`（发射电流采样） |
| `44..45` | 2 | `0C 00` | `VOX`（`IC2.PC1` 麦克风 VOX 电平） |
| `46..47` | 2 | `0C 00` | 其余模拟采样（对应 `IC2.PC0 REMOTE` 等） |
| `48..49` | 2 | `encoders[0..1]` | `S12 [DIAL]` / `[VOL]` 8-bit 编码器计数 |
| `50` | 1 | `0x1F` | 前面板按键矩阵（`S1..S11`）当前行选列电平，低有效。STM32L051 在 `0x08003D78` 只保留低 5 位。MENU 位于 KS0 的 bit4。 |
| `51` | 1 | `0x01` | 输入状态字：`bit0` 低有效 = `S15 [PTT]`；`bit1` 高有效；`bit2` 高有效 |
| `52` | 1 | `0x0C` | A/B 接收机 PLL 锁定标志（`bit3` 主、`bit2` 副，高有效） |

### 电源与射频控制通道

- **电压换算**：偏移 36/38/40 的两字节按 `(hi << 7) + lo` 重组。`TMR0/1` 约每 100 ms 触发采样，约 20 次后更新主控内存 `0x403DC`（电池）与 `0x403DE`（外部电源）。电池类型由 `P4.0` 与检测采样协同判定（锂电池 `P4.0` 低、干电池 `P4.0` 高）。
- **双路 PLL 控制**：`IC2` 经 `PLLCK` / `PLLDATA` / `STB` 控制 `LMX2571`（`IC206` = A 路、`IC205` = B 路）。主控 TX 帧偏移 `8..11` / `12..15` 为 A/B 路大端频率（Hz），偏移 `20` / `21` 为使能控制字（`00` 工作、`02` 停用）。

## 2. 当前模拟

- **协议状态机**：`SubCpuDevice.install(gpio)` 监听 `PORT6` 的 `REQ`/`CLK`/`MOSI` 边沿，完成 TX 收包与 RX 发包。队列中若已有待发的偏移 0 完整状态帧，则原地替换为最新状态，避免主控切行后读到旧列值。
- **旋钮增量**：`adjust_encoder(idx, delta)` 累加 8-bit 计数器，仅发送偏移 `48` 起的 2 字节增量帧。
- **电源建模**：默认连接 12.0 V 外部电源并装有 7.4 V 锂电池（干电池预设 7.5 V）。支持 `{"type":"power","battery_mv":...,"external_mv":...,"external_connected":...}` 动态调整；按固件显示公式反推采样值（DC：`4 × round(mV × 0x43BC / (10 × 0x2010C))`，电池：`round(mV × 0x8BDD0 / (10 × 0x7DAF0))`）。
- **射频与扫频**：解析 TX 帧中的 A/B 路频率与控制字驱动模拟 RSSI 与静噪（命中信号保持 5 ticks 后拉低 `ANOISE`/`BNOISE`，离频立即恢复高电平）。面板按物理路径区分关闭、扫描、调谐、守候与收听。

## 3. 简化 / 未实现

- 不执行 `STM32L051` 原厂二进制固件（`sub-code.bin` 仅挂载与导出），协议层直接生成应答。
- `TEMP`/`TTEMP`/`TXI-V`/`VOX`/`REMOTE` 等模拟量固定返回稳态默认值；未校准真实电池放电曲线、充电控制与欠压保护阈值。
- 5 ticks 静噪响应与 60 ticks 面板状态判定为模拟参数，未用实机仪器标定；未验证广播 FM 与多种调制的滤波/静噪曲线。
- ID-52 PLUS 复用同一 Sub-CPU 接口，未独立标定；ID-50 无 Sub-CPU，走直连 PLL。

## 4. 验证命令

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.hardware.board.test_bitbang
uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.hardware.board.test_peripherals.EndToEndHardwareDspTests.test_power_action_drives_firmware_and_dc_backlight tests.emu.hardware.board.test_peripherals.EndToEndHardwareDspTests.test_voltage_samples_refresh_without_source_change
for fw in 127 122; do
  uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_rf "$fw"
done
```
