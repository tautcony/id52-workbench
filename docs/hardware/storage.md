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

## 文件和芯片

网页进入「存储 → 存储拓扑」。色块表示固件或资源在完整镜像内的范围，文件名表示当前挂载。导出得到当前会话的整片数据，并行 NOR 按完整 32 MiB 展示，切换 PG4 不改变拓扑或导出范围。`runtime.json` 记录初始化来源、版本、组件偏移和长度，启动时不从清单解析外部路径。

| 固定文件名 | 器件与容量 | 初始内容与运行方式 |
|---|---|---|
| `rx-code.bin` | IC1 RX71M Code Flash，4 MiB | 主控固件放在偏移 `0x200000`，RX 地址 `0xFFE00000`。FACI 擦写后刷新取指缓存，持久化 |
| `rx-data.bin` | IC1 Data Flash，64 KiB | RX 地址 `0x00100000`，初始 FF，FACI 写回 |
| `sub-code.bin` | IC2 STM32L051R8，64 KiB | 副控固件放在低 32 KiB，副控地址 `0x08000000`，仅挂载镜像。[日版 1.27](../manual.md#日版-127) 的副控槽为空，新建镜像全为 FF，内存更新模型保留已有副控内容和版本 |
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

## 全设备 ROM / RAM 地址映射与资源规划

以下边界均基于 **ID-52E v1.22–v1.27** 固件静态分析、`tools/apps/app_hub.py` 分配器定义与 `Dump2/` 实机转储核对。

### 整体器件定位

| 类别 | 器件 | 逻辑容量 | RX 地址窗口 | 原厂分配机制 | 当前规划定位 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **ROM** | IC1 片内 Code Flash | 4 MiB | `0xFFC00000..0xFFFFFFFF` | 固定链接 + FACI 更新 | 高 2 MiB 尾段为 **App Hub 代码/数据池** |
| **ROM** | IC1 片内 Data Flash | 64 KiB | `0x00100000..0x0010FFFF` | 无（实机物理全空白） | 预留观察（暂不写入） |
| **ROM** | IC27 并行 NOR (`IS29GL256`) | 32 MiB | `0x05000000..0x05FFFFFF`（PG4 切页） | 固定 Bank 0–3 资源镜像 | Bank 1 尾部为 **中文字库 + NOR 资源池** |
| **ROM** | IC20 SPI NOR (`EN25Q40B`) | 512 KiB | 经 SCIFA10 访问 | 低 256 KiB 存放 DSP 固件 | **仅只读取证**，禁止覆盖 |
| **ROM** | IC31/IC32 EEPROM | 256 KiB | 经 I²C 交织访问 | 校准表 + 用户设置/频道 | **禁止写入应用数据** |
| **ROM** | microSD 卡 | 外置可插拔 | 经 SDHI / GRP_FS 访问 | FAT16/FAT32 文件系统 | **`.APP` 动态应用与尾部资源主载体** |
| **RAM** | IC1 片内主 SRAM | 512 KiB | `0x00000000..0x0007FFFF` | `_INITSCT` 静态段 + `sbrk` 堆 | **App Hub 3-Zone + 独立 32 KiB App Arena** |
| **RAM** | IC1 片内 ECCRAM | 32 KiB | `0x00FF8000..0x00FFFFFF` | 纯静态固定地址，无堆 | 尾部 **22 KiB** 候选高速数据扩展区 |
| **RAM** | IC28 外置 SRAM (`IS66WVE1M16EBLL`) | 2 MiB | `0x07000000..0x071FFFFF` | 纯静态链接分区，无堆 | 尾部 **216 KiB** 空洞候选低速大缓冲 |

> 副控 **IC2 (`STM32L051R8H6`)**（64 KiB Flash / 2 KiB EEPROM / 8 KiB SRAM）与 **DSP**（128 KiB ROM / 320 KiB RAM）不与 RX71M 地址空间直通，不在 App Hub 资源规划范围内。

### ROM 分区规划

以下为统一遵循“**原厂增长安全缓冲 + 2 的幂次大边界对齐 + 固定元数据在前 + 统一可扩展池在后**”原则的目标规划布局。

![ID-52E ROM 资源规划等比例条带状分布图](../images/rom-memory-map.svg)

#### IC1 片内 Code Flash（高 2 MiB `component1.bin`：`0xFFE00000..0xFFFFFFFF`）

原厂固件末尾有效字节：v1.22 `0x18F3D8` | v1.23 `0x18F69C` | v1.25 `0x18FBBC` | v1.26 `0x18FDD4` | v1.27 `0x18FDCC`。目标布局在原厂末尾留出 **64.50 KiB** 安全缓冲（约 25× 于 v1.22→1.26 增幅），从 **`0x1A0000`**（64 KiB 对齐）开始规划至 `0x1FBFFF`（共 **368 KiB**）：

| `component1.bin` 偏移 | RX 虚拟地址 | 容量 | 对齐 | 用途与扩容方式 |
| :--- | :--- | :--- | :--- | :--- |
| `0x000000..0x18FDFF` | `0xFFE00000..0xFFF8FDFF` | 1,599.50 KiB | — | 原厂主固件（仅做定点 hook 与 `heap_start_ptr` 修补：v1.22 `0x051F18`、v1.23 `0x051F4C`、v1.25–1.27 `0x051FF0`） |
| `0x18FE00..0x19FFFF` | `0xFFF8FE00..0xFFF9FFFF` | **64.50 KiB** | — | **原厂增长安全缓冲**（连续留白，不放应用数据） |
| `0x1A0000..0x1A0FFF` | `0xFFFA0000..0xFFFA0FFF` | 4 KiB | 64 KiB | **App Table**（32 B `AppTableHeader` + 最多 31 × 64 B `AppDescriptor`，固定元数据放最前） |
| `0x1A1000..0x1A1FFF` | `0xFFFA1000..0xFFFA1FFF` | 4 KiB | 4 KiB | Hub 共享数据（重定位 Main MENU 表，最多 15 项）+ 分发代码保留 |
| `0x1A2000..0x1AFFFF` | `0xFFFA2000..0xFFFAFFFF` | 56 KiB | 4 KiB | 重定位 `SETTINGS_TABLE`（311+ 项，当前 ~21 KiB）及系统固定表，留足扩展空间 |
| `0x1B0000..0x1BFFFF` | `0xFFFB0000..0xFFFBFFFF` | **64 KiB** | **64 KiB** | **Unified Data / String Pool**（16 B 对齐，统一纳管屏保/频谱/`zh_cn`/`sd_loader`/`app_info` 数据） |
| `0x1C0000..0x1FBFFF` | `0xFFFC0000..0xFFFFBFFF` | **240 KiB** | **256 KiB** | **Unified RX Code Pool**（256 B 对齐，全部常驻模块代码顺延分配，紧贴 Bootloader 前） |
| `0x1FC000..0x1FFFFF` | `0xFFFFC000..0xFFFFFFFF` | 16 KiB | — | 原厂 Bootloader（**严禁触碰**） |

> 注：低 2 MiB Code Flash（`0xFFC00000..0xFFDFFFFF`）与 Data Flash（64 KiB，`Dump2/` 实测 `NONBLANK=0, BLK=1024` 全空白）暂不规划写入；防砖边界见 [anti-brick.md](anti-brick.md)。代码与打包器已统一迁移至上述对齐布局。

#### IC27 并行 NOR Flash 第 0 页（`component4.bin`：`0x05000000..0x05FFFFFF`）

![component4.bin 等比例条带状空间分布图](../images/fonts/component4-memory-map.svg)

v1.22–v1.27 的 `component4.bin`（16 MiB）完全一致，原厂资源止于 `IMG_TABLE_HIGH` 结尾 **`0xD3808C`**。目标布局向上留出 **31.86 KiB** 原厂缓冲，从 **`0xD40000`**（64 KiB 对齐）起合并为**统一可扩展 NOR 资源池**（完整字库拆解见 [font-baseline.md](../evidence/font-baseline.md)）：

| `component4.bin` 偏移 | RX 虚拟地址 | 容量 | 对齐 | 状态与规划 |
| :--- | :--- | :--- | :--- | :--- |
| `0x0000000..0x0D3808B` | `0x05000000..0x05D3808B` | 13,536.14 KiB | — | 原厂资源（RGB565 图片、9 套字库点阵、描述符表） |
| `0x0D3808C..0x0D3FFFF` | `0x05D3808C..0x05D3FFFF` | **31.86 KiB** | — | **原厂增长安全缓冲**（连续留白） |
| `0x0D40000..0x0EFFFEF` | `0x05D40000..0x05EFFFEF` | **1.75 MiB** | **64 KiB** | **Unified App Hub NOR Resource Pool**（4 KiB 对齐，统一纳管 `zh_cn` 中文字库与全部模块资源，不再拆分死边界） |
| `0x0EFFFF0..0x0EFFFFF` | `0x05EFFFF0..0x05EFFFFF` | 16 B | — | Bank 1 启动版本校验标记（**严禁覆盖**） |
| `0x0F00000..0x0FFFFFF` | `0x05F00000..0x05FFFFFF` | 1,024 KiB | 1 MiB | Bank 尾部其余空白区，暂不动用 |

### RAM 分配机制与规划

![ID-52E RAM 等比例条带状空间分布图](../images/ram-memory-map.svg)

#### IC1 片内主 SRAM（512 KiB，`0x00000000..0x0007FFFF`）

- **静态段（`0x00000000..0x0005F2FF`）**：复位入口 `0xFFE00430` 调用 `0xFFF7E75B` / `0xFFF7E77C`（CC-RX `_INITSCT`）初始化并清零三段 `.bss`（止于 `0x05E7E8`）与系统/任务栈。
- **动态堆（原厂 `0x0005F300..0x0007D2FF`，120 KiB = `0x1E000`）**：标准 CC-RX 线性递增 `sbrk(size)`（`0xFFEC91F9`），游标存放在 `0x00009694`，上界硬编码为 `0x0007D300`。`Dump2/RX_RAM.BIN` 实测 `0x00009694` 等于当时堆起点（原厂运行时动态堆已用 **0 B**）。
- **顶部保留区（`0x0007D300..0x0007FFFF`）**：`0x7D300..0x7DFFF` 为 Bootloader RAM 自刷写代码与 FACI 工作区；`0x7E000..0x7FFFF` 为 DMAC1（`0x82100`）硬件 DMA 缓冲。

目标布局取消独立的 512 B 固定预留区死边界，按“**原厂增长缓冲 → 固定大块（Zone 3 / Arena）→ 固定控制块（Zone 1）→ 统一可扩展状态池（Zone 2）→ 弹性 `sbrk` 堆**”排布：

| 地址区间 | 容量 | 对齐 | 分区归属 | 访问约束与扩容方式 |
| :--- | :--- | :--- | :--- | :--- |
| `0x00000000..0x0005F2FF` | 380.75 KiB | — | 原厂静态段 / 栈 / RTOS | **严禁触碰** |
| `0x0005F300..0x00063FFF` | **19.25 KiB** | — | **原厂增长安全缓冲** | 连续留白（至 16 KiB 边界 `0x064000`） |
| `0x00064000..0x0006BFFF` | 32 KiB | **16 KiB** | **Zone 3**：前台共享草稿区 | 固定大小，供 `sd_loader` / `game_2048` 互斥复用 |
| `0x0006C000..0x00073FFF` | **32 KiB (`0x8000`)** | **16 KiB** | **`SD App Execution Arena`** | 固定大小，仅当前运行 `.APP` 独占 |
| `0x00074000..0x000740FF` | 256 B | **16 KiB** | **Zone 1**：App Hub 控制块 | 当前仅用 64 B，预留 4 倍 |
| `0x00074100..0x00075FFF` | **7.75 KiB** | 256 B | **Zone 2**：统一常驻模块状态池 | 含屏保（16 B）、频谱（496 B）、`sd_loader`（128 B）、`2048`（36 B）及未来新模块（当前共 676 B，池内余 **7,260 B**） |
| `0x00076000..0x0007D2FF` | **28.75 KiB** | **4 KiB** | 原厂 `sbrk` 弹性堆 | 实测已用 0 B；若 Zone 2 需超 7.75 KiB，仅需继续后移此起点 |
| `0x0007D300..0x0007FFFF` | 11.25 KiB | — | Bootloader / FACI + DMAC1 缓冲 | **严禁触碰** |

> 注：`tools/apps/app_hub.py` 与各模块代码已统一迁移至上述对齐布局（`Zone 3` `0x64000`、`Arena` `0x6C000`、`Zone 1` `0x74000`、`Zone 2` `0x74100..0x75FFF`、`STOCK_HEAP_START` `0x76000`）。

#### IC1 片内 ECCRAM（32 KiB，`0x00FF8000..0x00FFFFFF`）

纯静态固定地址，无动态分配器，`_INITSCT` 不清零。v1.22–v1.27 全固件最高引用地址一致为 **`0x00FFA7C3`**，`Dump2/ECCRAM.BIN` 从 `0x00FFA7C4` 起为上电随机噪声。

| 地址区间 | 容量 | 对齐 | 规划 |
| :--- | :--- | :--- | :--- |
| `0x00FF8000..0x00FFA7C3` | 9.94 KiB | — | 原厂双份 2,616 B 镜像结构体与状态（**严禁触碰**） |
| `0x00FFA7C4..0x00FFBFFF` | **6.06 KiB** | — | **原厂增长安全缓冲** |
| `0x00FFC000..0x00FFFFFF` | **16 KiB** | **16 KiB** | **候选高速扩展区**（带 ECC，适合只读查表或独立数据缓冲，暂未分配） |

#### IC28 外部 SRAM（2 MiB，`0x07000000..0x071FFFFF`，16 位总线）

纯静态链接分区，无动态堆；启动时由 `0xFFF7E76B` 整片清零 2 MiB。v1.22–v1.27 在高区 `0x071B0000..0x071FFFFF` 仅有 `0x071F69C0` 和 `0x071FFFF2` 两处固件升级相关引用。

| 地址区间 | 容量 | 对齐 | 原厂用途与规划 |
| :--- | :--- | :--- | :--- |
| `0x07000000..0x0711410F` | ~1.08 MiB | — | FAT32/SDHI、蓝牙/音频/通信、D-STAR 静态缓冲（**严禁触碰**） |
| `0x07114110..0x0715F10F` | 300 KiB | — | 2 块 `320×240×2` 离屏 RGB565 缓冲（**严禁触碰**） |
| `0x07163F46..0x071BB745` | 350 KiB | — | 2 块 `320×280×2` 全屏 RGB565 帧缓冲（**严禁触碰**） |
| `0x071BB746..0x071BFFFF` | **18.18 KiB** | — | **原厂增长安全缓冲** |
| `0x071C0000..0x071F5FFF` | **216 KiB** | **256 KiB** | **候选低速大缓冲**（五版 ROM 0 引用；16-bit 总线较慢，**仅放数据、不放高频代码**，与固件升级互斥，暂未分配） |
| `0x071F6000..0x071F69BF` | 2.44 KiB | — | 升级区前对齐缓冲 |
| `0x071F69C0..0x071FFFFF` | 37.56 KiB | — | 固件升级解包/校验暂存尾区（**严禁触碰**） |

### 总体资源使用原则

1. **先留原厂安全缓冲再大边界对齐**：ROM（Code Flash 64.5 KiB、NOR 31.86 KiB）与 RAM（主 SRAM 19.25 KiB、ECCRAM 6.06 KiB、EXT_SRAM 18.18 KiB）均在原厂末尾留足连续缓冲，再从标准 2 的幂次边界起排布应用空间。
2. **固定元数据在前，统一可扩展池在后**：不在两个固定块之间夹小口袋（如取消 512 B 固定 RAM 预留区、合并 NOR 中文字库与资源池），新增模块统一向高地址池尾顺延。
3. **核心常驻进 Flash/App Hub，业务应用进 microSD `.APP`**：大块非执行数据按速度分级扩展（高速优先 `ECCRAM` 16 KiB，大容量临时缓冲再考虑 `EXT_SRAM` 216 KiB）。
4. **基址同步要求**：执行迁移修改 `APP_LOAD_BASE` 后需同步重建 SD 卡 `.APP` 与测试固件 `.dat`。相关开发规范见 [app-dev-guide.md](../app-dev-guide.md) 与 [sd-app-dev-guide.md](../sd-app-dev-guide.md)。
