# 冷启动流程与关键硬件链路

主控 `IC1`（RX71M）默认从复位向量原生冷启动。模拟器不注册任何固件函数地址 Hook，所有外设仅绑定引脚、寄存器和中断；原有等待和比较循环优化按指令序列定位，MMIO 轮询与 LCD 写入逐条执行。CLI 保留 `--hardware`、Python 入口保留 `legacy_hle` 兼容参数，均仅运行硬件模式。

## 1. 早启动与代码 Flash 空白检查

- **实机**：Code Flash 为 4 MiB（`0xFFC00000..0xFFFFFFFF`），升级包仅包含高 2 MiB（`0xFFE00000..0xFFFFFFFF`）。复位向量指向 `0xFFFFE281`。启动程序在 `0xFFFFE2E9` 调用 `0xFFFFE89F`（1.22 与 1.27 字节一致），检查 `0xFFDFFFF0` 起 16 字节是否为全 `0xFF`。若全 `0xFF` 则继续启动；否则复制 `0xFFFFF3E0..0xFFFFF794` 到 `0x0007D300` 并调用 RAM 例程，最终写 `SWRR`（`0x000800C2 = 0xA501`）软件复位。
- **当前模拟**：运行目录保存完整 4 MiB `rx-code.bin`，离线初始化时低 2 MiB 填 `0xFF`（见 [storage.md](storage.md)），FACI 可正常擦写该区域。RAM 刷写器通过 `0x007FE082.bit7`（大端 `FSTATR.bit15`）轮询状态并在结束后写 `SWRR` 触发复位，会话在指令结束后重新从复位向量取指。
- **简化 / 未实现**：低 2 MiB 的 `0xFF` 仅为离线初始化初值，不等同于实机内容；未模拟跨版本擦写中断、掉电恢复及实机 Flash 擦写耗时。

## 2. 两条关键串行接收链路

### Sub-CPU 链路（`PORT6` / `PORTG`）
- **实机**：`PORT6` 发起请求，`PORTG.6` 拉低通知主控接收。主控处理 RX 后更新状态缓冲（`0x44E82/83` 待处理位 → `0x44E84/85` 完成位），按键和旋钮状态请求走同一通道。完整协议见 [subcpu.md](subcpu.md)。
- **当前模拟**：通过 GPIO 边沿回调完成 5 线同步串口双向通信，返回 53 字节状态帧（含按键列值、偏移 48/49 旋钮计数、偏移 51 `PTT`/输入字及偏移 52 `PLL` 锁定标志 `0x0C`）。
- **简化 / 未实现**：状态帧中 `PLL` 锁定等稳态标志固定返回有效值，未模拟锁相环失锁瞬态。

### DSP 启动与命令链路（`SCI1` + `PORT2.5` / `PORT3.4`）
- **实机**：DSP（`IC18`）通过 `PORT3.4` 请求传输，主控拉低 `PORT2.5`，经 `SCI1`（基址 `0x8A020`，向量 60）交换字节。启动应答帧格式为 `16 00 [20 bytes] FF`（首字节表示后续 22 字节），主控验证长度后置 `0x45B1C.bit7` 与初始化完成标志 `0x4D8E8`。
- **当前模拟**：`SCI1` 按 TDR 写入即时交换字节，启动帧携带 `component3.bin` 镜像版本的 ASCII 字节（其余补零），发完后返回空闲值。
- **简化 / 未实现**：仅按接收端长度与启动行为构造应答，未逐字节核对实机 DSP 抓包中的所有字段，也未模拟真实 C55x DSP 指令执行。

## 3. 面板扫描与输入分发

- **实机**：`PORT3.5`（`SQL`）和 `PORT3.1`（`POWER`）为低有效直连输入；前面板矩阵由 `PORTC.6`（数据）、`PORTC.5`（时钟上升沿）、`PORTJ.3`（锁存上升沿）经 `IC37/IC38` 选行（`0x1E` 掩码下第 1–4 行为 `0E / 16 / 1A / 1C`，全行为 `00`），列电平通过 Sub-CPU 偏移 50 回传。
- **当前模拟**：所有按键（含 `BACK`、`MENU`、`PTT`）与旋钮均走对应 GPIO/Sub-CPU 硬件路径，由原厂固件自行完成消抖、长按判定与提示分发，会话不改写 EEPROM 校准字节。
- **简化 / 未实现**：无触点抖动与电压分压模拟。

## 4. CMT1 / DMAC0 / DAC 提示音链路

- **实机**：`CMT1`（向量 29，`DMRSR0 = 29`）配合 `DMAC0` 以重复传输方式向 `DAC`（`0x88040`）送入样本，排空切换回普通传输后才由 CPU 中断收尾并停止 `CMT1`。
- **当前模拟**：`Icu` 优先将匹配请求交给已启用的 DMA 通道；重复传输期间 `DMAC0` 驱动 `DAC`，排空后再交回 CPU 处理。宿主机提示音按定时器频率合成，语音从 `SSI` + `DMAC4` 提取 PCM。
- **简化 / 未实现**：未模拟模拟输出级滤波与扬声器频响。

## 5. CPU 除零与块写入语义边界

- **除零语义**：[RXv2 手册](https://www.renesas.com/en/document/mas/rx-family-rxv2-instruction-set-architecture-users-manual-software?r=1531576#page=78) 规定 `DIVU` 除零置 `O` 标志、目的寄存器值未定义。模拟器统一清零目的寄存器，避免未定义残留值导致固件插值循环死锁；实机具体返回值未测。
- **块写入监控**：`SSTR` / `SMOVF` 经 `MemoryBus._resolve` 批量写入，监控逻辑须覆盖 `_resolve` 而非仅拦截 `write_u8`。

## 验证命令

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest discover -s tests -t . -p 'test_hardware_boot.py'
uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.core.test_chip_storage tests.emu.core.test_cpu_decode.TestRxDecodeFixes
```
