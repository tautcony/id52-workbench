# 1.27 Memory Scope 模拟器实验

构建器从原厂 `52E127.dat` 生成同时包含 [Screen Saver](screensaver-127.md) 和 Memory Scope 的独立 DAT。只读 `52PLUSE113.dat` 提供屏保素材及四段 RX 例程。两份输入均核对 SHA-256。原厂 component2、3、4 的压缩块保持不变。仅在模拟器验证。

## 复现

首次运行按仓库指南准备夹具。以下命令从仓库根目录执行。

```sh
uv run --locked python -m tools.analysis.memory_scope
uv run --locked python -m unittest tests.test_memory_scope
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope
```

产物及截图位于 `build/probes/127/memory-scope/`。探针从 `memory-scope.dat` 回读启动，使用 `52_JPN_250909.icf` 生成的 EEPROM，6500 ticks 后保存快照。各组恢复同一起点，按键持续 100 ticks。用 `0xFFF009AB` 的 R1 记录固件交给接收路径的频率，R8 为 band，`byte[0x40118 + 76*band + 2]` 为槽号。探针不改信道数据。

- VFO 对照按 MENU、DOWN、ENT 打开 SCOPE。
- MR 先按 M_CALL，再执行相同操作，随后 DIAL +1。
- MR 也可按 QUICK，选 Memory Scope，进入 Single Sweep 或 Continuous Sweep。切换扫描方式前恢复同一菜单快照。

## 与 PLUS 地址的对应

[PLUS 静态分析](plus-screensaver-memoryscope.md) 的字段名需结合运行状态解释。1.27 中 `0xFFE98693` 按 `0x3BBD4 + 7016 + band` 解码。当前夹具按 M_CALL 后首频段字节从 23 变为 03，函数返回 **2**，进入分组步进分支。不能按静态分析的 MR 函数名直接选模式 0。1.27 的使能位在 `(0x3D738+band).bit2`，较 PLUS 的相对偏移小 1。

| 用途 | PLUS | 1.27 |
|---|---|---|
| 使能、槽数 | FFEC57D3、FFEC3F44 | FFEB593C、FFEB5830 |
| 活动组和信道 | FFE971FB、FFE971A3 | FFE98D1B、FFE98CC3 |
| 分组步进、无效判定 | FFE9CEB9、FFE9D2E2 | FFE9E8DF、FFE9EC65 |
| 分组频率、调制 | FFE9984B、FFE99854 | FFE9B300、FFE9B309 |
| 线性列表总数、搜索 | FFEFC72C、FFEF9E88 | FFEECFED、FFEEE23B |
| 线性列表频率、调制索引 | FFEFC8E0、FFEFCA4D | FFEED1A1、FFEED30E |

复用原来的逐槽调度、信号强度采样和 LCD。补丁在 `0xFFEB5BFF` 按当前槽返回频率，在 `0xFFF009A7` 和 `0xFFF009D8` 接入调制选择。中心槽读取当前频率，其他槽查表。无效槽返回 0，原固件校验后跳过。未开启或不支持的模式走原频率算法。保留每个频段的原厂 76 字节结构，独立为两个频段各分配 248 字节，堆起点推进到 `0x5F500`。新表从 `0x5F310 + band*248 + 22` 开始，每槽四字节。中心组号或信道、模式、槽数变化或扫描折返时重建。

QUICK 图层在 `0xFFF2A0E4` 按当前频段的模式选择 Band Scope 或 Memory Scope。仅在 Scope Mode 自身的可见性检查点 `0xFFE952B8` 隐藏不适用的选项。不能直接改写 `0xFFE95300`，Continuous Sweep 和 Stop Sweeping 共用该分支。SET 中 Scope Mode 的标题修改在迁移后的第 14 号描述符，保留原有编辑器。

## 观测与边界

原厂 MR 用 5 kHz 固定间隔扫频。补丁下 VFO 仍从 145.935 MHz 至 146.085 MHz 扫满 31 槽。MR 对照如下，其他槽均未进入接收频率分发点。

| 选中信道 | 槽 14 | 槽 15 | 槽 16 |
|---|---|---|---|
| 00-00 | 空 | 146.010 MHz | 440.000 MHz |
| 00-01 | 146.010 MHz | 440.000 MHz | 空 |

单测用合成 RAM 验证第二频段 41 槽、无效项跳过、不同调制以及模式 0 的线性列表。默认夹具的线性列表计数为 0，尚未验证真实 DR 列表和 PLUS 的缓存排序分支。未把 PLUS 的 `0x415E0` 和 `0x07164CA0` 当作 1.27 的缓存地址。后续应先跟踪有中继数据的 1.27 设备选择邻近列表时的索引与排序。当前验证到接收参数分发，未验证实机射频调谐和不同信道的实际信号强度。

本次回读的 DAT SHA-256 为 `b043a4cab9818db901cff6a8bd5d90975f8d377b32a4f80d77fc24ce20c12bca`。从 QUICK 子菜单同一快照选择两种扫描，按 ENT 后 1600 ticks 均命中两条存储频率。再观察 2000 ticks，单次无新增命中，连续仍命中两条。对应 `0x3D738` 分别为 5C、5F。
