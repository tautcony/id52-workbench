# ID-52 1.27 侧键验证

| 输入 | 按下时的硬件状态 | 固件采样结果 |
| --- | --- | --- |
| `S15 [PTT]` | Sub-CPU `payload[51].bit0` 清零 | `0x4B24D.bit0=0`，`0x47665.bit7=1` |
| `S13 [PWR]`（`POWER` / `K0_8`） | PORT3.1 拉低 | `0x4BE1E=0x08`，长按显示 POWER OFF... |
| `S14 [SQL]`（`SQL` / `MONI` / `K0_1`） | PORT3.5 拉低 | `0x4BE1E=0x01` |

## 如何确认 PTT

按键诊断界面的 `0xFFE8B5E5` 和检测逻辑 `0xFFE65072` 都读取索引 `0x4F2A7`。名称表 `0xFFE23C78` 第 0 项指向 P-PTT，函数表 `0xFFE1B8AC` 第 0 项指向 `0xFFE650B8`。该函数先要求 `0x4BE1E..0x4BE22` 全零，再于 `0xFFE650DC` 调用 `0xFFE97E3D`，读取 `0x4B21A + 51` 的 bit0，值为 0 时返回 1。只看后续 13 个键的掩码比较会漏掉这一项。

正常运行时 `0xFFEAF749` 调用同一读取函数，取反后经 `0xFFE7520F` 写入 `0x47665.bit7`。菜单描述符分别在 `0xFFE2B860` 和 `0xFFE2F39C` 保存 PTT Lock 和 One-Touch PTT 的设置地址 `0x3D644`、`0x3D6F5`，可从 `0xFFEB9448`、`0xFFEBCB40` 跟踪设置读取。切换到 MR 或表格变化本身无法判断输入身份。

## 复现

运行以下命令，从原厂 DAT 和 ICF 准备独立输入并验证侧键。

```sh
uv run --locked python -m tools.analysis.prepare_fixtures
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_side_keys
```

冷启动 6500 ticks 后保存快照，每组恢复同一快照，分别在 300 和 1200 ticks 后保存截图到 `build/probes/127/side-keys/`。日志中六位十六进制数依次为 `0x4BE1E`、`0x4B24D`、`0x47665`。脚本将采样值复制到独立 RX 实例执行诊断函数，同时检查运行中固件的 bit7 和松键复位。

在 146.010 / 440.000 MHz 双频 VFO 下，PTT 长按主频段显示 8 格。`S12AD0 ch6`（`ARSSI`）和 `ch7`（`BRSSI`）单独设为 `0x600` 时，分别影响上、下频段的条形表，电池图标不变，诊断函数均返回 0。此验证覆盖主 CPU（`IC1`）接收的 PTT 输入，未验证 Sub-CPU（`IC2`）封装引脚或射频输出。
