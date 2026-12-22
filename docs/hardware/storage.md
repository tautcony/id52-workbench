# ID-52 运行目录与物理存储

## 从 DAT 到模拟器

从仓库根目录执行。第一次创建目录，以后直接执行第二条命令。目录名可自选。

```sh
uv run --locked id52 runtime 52E127.dat build/radio --icf 52_JPN_250909.icf
./emu.sh --dir build/radio
```

- 转换工具接受 DAT 或只含一个 DAT 的 ZIP。它使用与 `id52 unpack` 一致的校验和解码流程，将四个更新组件放入完整芯片镜像。其余 Flash 和 EEPROM 字节填 FF。这个填充值是模拟初值，不能据此判断实机内容。
- 转换时可将 `--icf` 换为 `--eeprom path/to/settings.bin`，输入文件只读。两者都省略时生成空白 EEPROM。可选 `--sd path/to/card.img` 会复制整卡。目标必须是新目录或空目录，以免覆盖运行中保存的内容。
- 启动时可用 `./emu.sh --dir build/radio --eeprom path/to/working.bin`，固件将直接写回外部 BIN，目录里的 EEPROM 保留。启动时 `--icf` 仅用于本次会话。显式 `--sd` 也优先于目录的 `sd.img`，固件和网页会直接修改该文件。
- 从现有目录启动不会重新应用 DAT。另建目录可并行保存多台设备。不要让两个实例同时写入同一套文件。升级包转换是离线初始化，不执行电台升级程序。
- 兼容旧解包目录的 `--dir`，可自动选用 patched 组件和旧式 `--nor` 开机图文件。发现运行目录标记或任一固定芯片文件时，按完整运行目录加载，缺件或长度错误会报错。

## App Hub 的 Bank 1 启动校验

ID-52E 1.22、1.23、1.25、1.26、1.27 的原厂 component1 都有多份 `DX3867 V3.31`。启动检查使用夹在 `1.00` 与 `1.80` 之间的 16 字节标记。其文件偏移在 1.22 为 `0x54377`，在 1.23 为 `0x543AB`，在 1.25、1.26 和 1.27 为 `0x5444F`。写包和检查都按上下文定位，并将这个值与 DAT 头和 component4 的 `0xEFFFF0` 比对。

1.22 使用旧偏移写入 `3.31.01` 会覆盖 `PLAYER SET` 文本，启动标记仍是 `3.31`。同一份 ICF 转换的 EEPROM、对应版本的 DSP、冷启动 6500 ticks，原厂包停在主界面，错误包进入页面 182，提示重新更新固件。App 表和 NOR 资源 CRC 均可通过。修正后四模块包可正常启动。另一个独立问题是 1.22 的 `0xFFEA4402` 写 R1，随后 `MOV.B R6,[R14]` 仍需原始 R14。启动链必须保存它。用 `uv run --locked python -m unittest tests.tools.apps.test_app_startup tests.tools.id52.test_update_check` 对照原厂指令和标记。

在仓库根目录运行以下命令复测 1.22，将两处版本号换为 123、125、126 或 127 可复测对应版本。第一条命令生成四模块 DAT（1.27 还包含 `zh_cn`） 并验证屏保、2048 和 App Hub。第二条从同一包冷启动，对比 VFO 与 MR，检查旋钮移动、单次与连续扫描。截图保存在 `build/probes/<版本>/bundle/`。模拟器直接加载组件，未覆盖实机升级和掉电恢复。

```sh
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_bundle --fw 122
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --bundle 122
```

五版均通过了相同的 Memory Scope 对照。在 `scope_disp1 + 4` 采集返回值，VFO 模式从 145.935 MHz 起按 5 kHz 步进，覆盖槽位 0 至 30。MR 模式返回 146.010 MHz 和 440.000 MHz，DIAL +1 后从槽位 15、16 移到 14、15。启动扫描后再观察 2000 ticks，单次模式没有新采样，连续模式仍返回这两个频道。若第一条命令用 `--out` 指定了独立目录，第二条命令要同时传入 `--dat 目录/id52-bundle.dat`。

## 在 App Hub 查看空间使用

安装 `app_info` 后，在 `SET → Others → Information → App Hub → Pool Usage`（中文界面为「本机信息 → 扩展模块 → 空间使用」）按 ENT。第 1 页列出已用字节，第 2 页列出剩余字节。按上下键翻页，按左键返回。选中任一已安装模块按 ENT 可查看版本，以及该模块在片内 Flash、外部 NOR 和 RAM 中的预留字节数。未安装的模块只有状态行。

数据取自打包时的分配记录，包含对齐空间。Code 和 Data 分别对应动态代码池和数据池，数据池含重定位表和统计界面本身。NOR 仅统计外部资源池。模块 RAM 是 2 KiB 状态池，固定 RAM 是屏保与存储频谱共用的 512 B 预留区。32 KiB 共享工作区、固件堆和运行时 CPU 负载不在统计范围内。

模块详情按分配归属统计，含池外固定区。例如中文字体在 NOR 池外，屏保占用的片内固定区包含重定位设置表。公共节点表、屏幕表由 Hub 分配，未重复分摊到各模块。因此各模块的数字之和可能与池用量不同。可用 `uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_bundle --fw 127 --out build/probes/127/hub-usage` 对照中英文完整包和双模块包。探针仅在模拟器内同时设置系统与显示语言字节来验证中文分支。

## 文件和芯片

网页进入「存储 → 存储拓扑」。色块表示固件或资源在完整镜像内的范围，文件名表示当前挂载。导出得到当前会话的整片数据，并行 NOR 按完整 32 MiB 展示，切换 PG4 不改变拓扑或导出范围。`runtime.json` 记录初始化来源、版本、组件偏移和长度，启动时不从清单解析外部路径。

| 固定文件名 | 器件与容量 | 初始内容与运行方式 |
|---|---|---|
| `rx-code.bin` | IC1 RX71M Code Flash，4 MiB | 主控固件放在偏移 `0x200000`，RX 地址 `0xFFE00000`。FACI 擦写后刷新取指缓存，持久化 |
| `rx-data.bin` | IC1 Data Flash，64 KiB | RX 地址 `0x00100000`，初始 FF，FACI 写回 |
| `sub-code.bin` | IC2 STM32L051R8，64 KiB | 副控固件放在低 32 KiB，副控地址 `0x08000000`，仅挂载镜像 |
| `sub-eeprom.bin` | IC2 内部 EEPROM，2 KiB | 初始 FF，仅挂载镜像 |
| `spi.bin` | IC20 EN25Q40B，512 KiB | DSP 固件放在低 256 KiB。RX SCIFA10 与 DSP 引导共享，支持页编程、4 KiB 和 64 KiB 擦除 |
| `parallel.bin` | IC27 IS29GL256，32 MiB | 界面资源与字库放在第 0 页。包含四个资源 Bank 和[开机图](sd-card.md#opening-picture)。支持按扇区擦除和缓冲编程 |
| `eeprom.bin` | IC31、IC32 各 128 KiB | 256 KiB 逻辑镜像，按 64 B 交织，I²C 写回。可用 `ic31.bin`、`ic32.bin` 两个物理文件替代合并文件 |
| `sd.img` | microSD，可选 | SDHI 读写的整卡镜像，未提供时无卡 |

易失 RAM 默认由会话分配，无需创建文件。可选 `rx-ram.bin`（512 KiB）、`rx-high.bin`（64 KiB [模拟窗口](rx-cpu.md#21-地址空间映射)，文件偏移 `0x8000` 起为 32 KiB ECCRAM）、`sram.bin`（2 MiB）提供复位初值，模拟器不把 RAM 修改写回文件。LCD GRAM 单独导出 320×280 的 RGB565 显示区。副控和 DSP 仍按通信协议模拟，`sub-ram.bin`（8 KiB）、`dsp-rom.bin`（128 KiB）、`dsp-ram.bin`（320 KiB）可供挂载和导出，不实际执行对应处理器指令。DSP 内置 ROM 和 IC20 的引导镜像是不同的存储。

## 接线与验证边界

依据《ID-52A/ID-52E Service Manual》PDF 第 49、50、52 页。第 49 页 IC28 型号为 IS66WVE1M16EBLL，主控 A1–A20 接芯片 A0–A19，16 位数据宽度对应 2 MiB。只映射 `0x07000000..0x071FFFFF`，未验证片选范围外的地址镜像。旧快照的 8 MiB 缓冲只在多余部分全零时允许缩小。

IC27 的 A0–A22 接主控 A1–A23。最高位 A23（C8）通过 YOBI1 接主控 PG4（F13）。模型在同一 `0x05000000..0x05FFFFFF` 窗口按 PG4 电平切换两页。原厂 1.27 从复位至 tick 6000 每 1000 ticks 采样，PG4 均为输出低电平。第 1 页实机内容与固件使用条件未确认。

Code Flash、Data Flash、IC27 和 IC20 的面板统计统一取自 `Chip.reads` 和 `Chip.written`，单位为字节。读取累计模拟器执行的取指、总线数据读取和 SPI READ 数据，未展开的批量执行路径不折算为实机总线周期。写入累计成功提交的编程数据和擦除范围。SPI 页编程只统计本次提交的有效数据，最多一页（256 字节）。导出镜像和保存快照不增加读写量。软件复位保留两项计数，加载快照恢复保存时的值，缺少 `chip_reads` 的旧快照从零开始累计读取。

升级计数实测（1.22 → 1.23）：设备初始化清单对应 52E122.dat，升级后从 `/api/storage/rx-code` 导出的高 2 MiB 等于 1.23 component1。IC27 第 0 页与 1.22、1.23、1.25、1.26、1.27 的 component4 均逐字节相同。可在已有解包目录运行 `for v in 122 123 125 126 127; do cmp build/122/component4.bin "build/$v/component4.bin"; done`。此次 IC27 已写 0 B 与资源未变化一致，无法据此确定固件按版本还是内容决定更新，也不能排除未提交的总线命令。

[RX64M/RX71M Flash 接口手册](https://www.renesas.com/en/document/mah/rx64m-group-rx71m-group-flash-memory-users-manual-hardware-interface-rev121) 的第 3 至 5 章给出 FACI 命令地址、寄存器和访问单位。模型同步处理 FWEPROR、FENTRYR、FSADDR、编程、块擦除、Data Flash 空白检查及部分状态。未完整模拟 FCU 固件装载、配置区、锁定位、忙时序、中断、掉电恢复。上述升级实测仅覆盖 1.22 → 1.23，其他升级组合及中断后的恢复仍待验证。两页容量不构成双固件切换的证据。

快照保存挂载的芯片、命令状态和 RAM。恢复快照本身不会回写宿主镜像，后续提交的擦写才会更新相应文件区间。整卡镜像仍由外部文件提供。回归用空白 EEPROM 或测试自行构造的数据，手工调试的活动 BIN 不参与自动化测试。
