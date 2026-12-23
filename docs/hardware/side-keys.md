# 侧键与按键输入映射（PTT / POWER / SQL）

本文档说明 ID-52 三个侧键（`S15 [PTT]`、`S13 [PWR]`、`S14 [SQL]`）的实机硬件通路、模拟器实现与简化边界。

## 实机情况

| 按键 | 硬件通路 | 按下时物理状态 | 主控采样位置（1.27） |
| --- | --- | --- | --- |
| `S15 [PTT]`（`P-PTT`） | Sub-CPU（`IC2`）同步串口状态帧 | `payload[51].bit0` 清零（低有效） | `0x4B24D.bit0 = 0`，运行时置 `0x47665.bit7 = 1` |
| `S13 [PWR]`（`POWER` / `K0_8`） | 直连主控 `IC1` | `PORT3.1` 拉低（低有效） | `0x4BE1E = 0x08`；长按进入关机流程 |
| `S14 [SQL]`（`SQL` / `MONI` / `K0_1`） | 直连主控 `IC1` | `PORT3.5` 拉低（低有效） | `0x4BE1E = 0x01` |

- `PTT` 采样优先级：固件检测函数（`0xFFE650B8`）要求 `0x4BE1E..0x4BE22` 全零后，再经 `0xFFE97E3D` 读取 `0x4B21A + 51` 的 `bit0`（为 0 时返回按下）；运行时经 `0xFFE7520F` 写入 `0x47665.bit7`。
- `PTT Lock`（`0x3D644`）与 `One-Touch PTT`（`0x3D6F5`）由主控固件自行根据设置控制，不改变上述硬件采样位。
- 前面板矩阵键（`S1..S11`）经 `IC37/IC38` 移位寄存器选行、Sub-CPU 回传列电平，见 [subcpu.md](subcpu.md)。

## 当前模拟

- `S13 [PWR]` 与 `S14 [SQL]` 直接驱动 `GpioController` 的 `PORT3.1` / `PORT3.5`（默认上拉为 1，按下拉低为 0）。
- `S15 [PTT]` 修改 `SubCpuDevice` 的 53 字节状态帧 `payload[51].bit0`（空闲为 `0x01`，按下清零），由主控经同步串口正常读取。
- 消抖、长按关机以及 `PTT Lock` / `One-Touch PTT` 逻辑完全由原厂固件执行。

## 简化 / 未实现

- 未模拟机械微动开关的接触抖动（debounce）与引脚瞬态毛刺。
- 未覆盖 `IC2`（Sub-CPU）封装引脚级电平变化，也不建模真实射频发射功率输出（双频 VFO 下按住 PTT 会触发主频段 8 格表显示与 TX 指示，但无真实 RF 载波）。

## 验证命令

```sh
uv run --locked python -m tools.analysis.prepare_fixtures
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_side_keys
```
