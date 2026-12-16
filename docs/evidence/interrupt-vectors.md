# 五版本中断向量表与 IPL 核对（Phase 0）

对象：`build/122`、`build/123`、`build/125`、`build/126`、`build/127` 的
`component1.bin`，以及冷启动期间对 ICU 寄存器（`0x00087000..0x000875FF`）的写入轨迹。

## 1. 向量表入口

向量表位于 ROM 偏移 `0x30`（运行期 `INTB = 0xFFE00030`），每个向量 4 字节大端。
直接读取五份原始镜像并与运行期 `EmuSession` 冷启动后的 `cpu.intb` 读数交叉核对，
结果与方案 1.2 节一致：

| build | 64 | 138 | 139 | 144 | 164 |
| --- | --- | --- | --- | --- | --- |
| 122 | `FFECA49D` | `FFE9EE4F` | `FFE9EE4F` | `FFEA49E3` | `FFE01C14` |
| 123 | `FFECA606` | `FFE9EFAA` | `FFE9EFAA` | `FFEA4B3E` | `FFE01C14` |
| 125 | `FFECAB73` | `FFE9F370` | `FFE9F370` | `FFEA4F35` | `FFE01C14` |
| 126 | `FFECABDB` | `FFE9F3A3` | `FFE9F3A3` | `FFEA4F70` | `FFE01C14` |
| 127 | `FFECABDB` | `FFE9F3A3` | `FFE9F3A3` | `FFEA4F70` | `FFE01C14` |

该结果已固化为 `tests/test_emu_rx.py::InterruptVectorTests`（镜像缺项时自动跳过）。
138 与 139 共用同一入口，只能证明表项相同，不能据此认定固件同时启用两个 IRQ；是否启用应在
Phase 1 的 ICU 模型中按 IER/IR 访问轨迹继续核对。

## 2. IPL / IPR 轨迹

RX ICU 的 `IR[n]` 位于 `0x00087000 + n`、`IER[n]` 位于 `0x00087200 + n`，`IPR[n]`
（8 位、低 4 位为优先级）位于 `0x00087300 + n`。冷启动期间观测到的关键写入：

| 版本 | IPR[144] (`0x87390`) | IPR[164] (`0x873a4`) | IPR[64] (`0x87340`) | IPR[138/139] (`0x8738a/b`) |
| --- | --- | --- | --- | --- |
| 122 | 3 | 未写入（停在 Sub-CPU 轮询前） | 未写入，默认 0 | 未写入，默认 0 |
| 123 | 3 | 未写入（停在 Sub-CPU 轮询前） | 未写入，默认 0 | 未写入，默认 0 |
| 125 | 3 | 未写入（当前 HLE 路径提前 Trap） | 未写入，默认 0 | 未写入，默认 0 |
| 126 | 3 | 1（进入 RTOS 初始化后） | 未写入，默认 0 | 未写入，默认 0 |
| 127 | 3 | 1（进入 RTOS 初始化后） | 未写入，默认 0 | 未写入，默认 0 |

- 五版共同观测到 `0x87387 = 3`（IPR[135]）与 `0x87390 = 3`（IPR[144]）；
  因此过渡 HLE 调度器原先使用的向量 144 `IPL=2` 属模拟占位值，已按实测改为 `IPL=3`。
- 向量 164 的 `IPR[164]=1` 只在推进到 RTOS 初始化的 `126`/`127` 中观测到，与现有 `IPL=1` 一致；
  `122`/`123` 在 Sub-CPU 握手轮询处停住，尚未执行到该初始化。
- `IPR[64]`、`IPR[138]`、`IPR[139]` 在现有五版短轨迹内均未被写入（保持复位值 0）；
  它们的使能位和实际中断仲裁留待 Phase 1 ICU 建模后按真实读写轨迹验证。
- 现有 HLE 路径的 `CalendarClock` 仅锁存 `IR[64]` 标志，IPL 尚未参与交付，改动不影响本阶段。

## 3. 复现

```python
from pathlib import Path
for version in (122, 123, 125, 126, 127):
    rom = Path(f"build/{version}/component1.bin").read_bytes()
    print(version, [hex(int.from_bytes(rom[0x30 + 4 * n:0x34 + 4 * n], "big"))
                    for n in (64, 138, 139, 144, 164)])
```

冷启动 IPR 轨迹可用内存总线/ICU 写入回调包装 `MemoryBus.write_u8` 后，构造
`EmuSession` 并推进少量 tick 重采。采样只用于确认初始化和使能顺序，不代表实机中断频率。
