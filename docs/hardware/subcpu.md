# Sub-CPU 协处理器与同步串行总线

对象：`emu/subcpu.py`（`SubCpuDevice`），对应 ID-52 主控（Renesas RX）与副控（ARM Cortex-M, `3.02-E00`）之间的 5 线 GPIO Bit-Bang 同步串行接口。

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
   - `REQ` 上升沿拉高 `ACK` 并结束帧；若首字节为 `0xFB`（SYNC）或符合 `0xFC ... 0xFE` 帧格式，则调用 `queue_status_frame()` 将 53 字节完整状态帧入队。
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
| `32..47` | 16 | `\x0C\x00 * 8` | 频段/通道状态字 |
| `48..49` | 2 | `encoders[0]`, `encoders[1]` | `DIAL`、`VOL` 编码器 8-bit 计数（`ENCODER_OFFSET = 48`） |
| `50` | 1 | `key_columns`（默认 `0xFF`） | 前面板按键矩阵当前行选的列电平（低有效，由 `KeypadMatrix` 实时更新） |
| `51` | 1 | `0x01` | 输入状态字（`0xFFEAF749..0xFFEAF76D` 采样：`bit0` 低有效 = `P-PTT`，经 `0xFFE97E3D`/`0xFFE7520F` 写入 `0x47665.bit7`；`bit1` 高有效 = `0x47665.bit6`；`bit2` 高有效 = 主频段条形表 8 格） |
| `52` | 1 | `0x0C` | 主/副接收机 PLL 锁定标志（bit3 主、bit2 副，高有效） |
