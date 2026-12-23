# ID-52A/E 防刷死（Anti-Bricking）可行性分析与实施方案

> 适用范围：**ID-52A/E**（无 DAT 尾部 RSA 签名）。ID-52A/E PLUS 与 ID-50 因包含组件级/全局 RSA-2048 验签（见 [DAT 尾部 RSA 签名](../evidence/dat-signatures.md)），无法刷入未签名自制包，不在本方案范围内。

## 1. 结论与物理边界

在 ID-52A/E 上可以实现**软件级防软砖能力**（覆盖自制固件启动崩溃、死循环、无法进入升级菜单及刷写中途断电），但存在两项纯软件无法消除的物理边界：

1. **首次写入自定义 Bootloader 的断电窗口**：原厂 RAM 刷写器按块比对后原地擦写，未启用 RX71M 启动区原子切换（`BTFLG`）。首次刷入含自定义 Bootloader 的包时，擦写顶部 8 KiB（`0xFFFFE000..0xFFFFFFFF`）的几十毫秒内必须保证不断电；装好并锁定保护区后，后续刷机不再触碰启动块。
2. **协处理器边界**：本方案仅保护主控 `IC1`（RX71M Code Flash）及外挂并行 NOR `IC27` 的可恢复性，不触碰 Sub-CPU（`component2`）与 DSP（`component3`），自定义包必须继续原样保留这两个组件。

## 2. 原厂启动与刷写机制实证（1.22–1.27）

基于 `build/tests/fixtures/{122,123,125,126,127}/component1.bin` 比对与 `1.27` 反汇编确认：

- **顶部 64 KiB 五版本完全一致**：RX71M Code Flash 顶部 64 KiB（`0xFFFF0000..0xFFFFFFFF`）由 8 个独立 8 KiB 块组成，五版逐字节相同。其中 `0xFFFF0000..0xFFFFBFFF`（48 KiB）全部为 `0xFF`，`0xFFFFC000..0xFFFFDFFF` 含 7,374 B `0xFF`，`0xFFFFE000..0xFFFFFFFF` 含 860 B 连续 `0xFF`（`0xFFFFF794..0xFFFFFAF0`）。
- **原厂双阶段刷写与掉电续传**：
  1. 正常固件运行于高 2 MiB（`0xFFE00000..0xFFFFFFFF`），复位向量 `0xFFFFFFFC = 0xFFFFE281`。
  2. 升级时，运行中固件将新 2 MiB `component1` 暂存到**低 2 MiB**（`0xFFC00000..0xFFDFFFFF`），并在末块 `0xFFDFFFF0` 写入 16 字节非 `0xFF` 触发标记。
  3. 固件将 `0xFFFFF3E0..0xFFFFF794`（948 B）拷贝到 RAM `0x0007D300` 执行拷贝循环（`0xFFFFF493`）：以 32 KiB 步进拷贝 `0xFFE00000..0xFFFEFFFF`，到达 `0xFFFF0000` 切换为 8 KiB 块；逐块调用 `0xFFFFF463` 与低 2 MiB 比对，**内容相同直接跳过擦写**；全部成功后在 `0xFFFFF50B` 擦除 `0xFFDF8000`（清除 `0xFFDFFFF0` 标记），写 `SWRR`（`0x000800C2 = 0xA501`）软件复位。
  4. 每次冷/热复位，`0xFFFFE2E9` 调用 `0xFFFFE89F` 比较 `0xFFDFFFF0` 起 16 字节是否全为 `0xFF`：全 `0xFF` 则跳往主程序 `0xFFE00430`；非 `0xFF` 则拷贝 RAM 刷写器并调用 `0x0007D348`（对应 ROM `0xFFFFF428`）自动续传。

### 原厂机制的 3 个变砖盲区

1. **新固件启动后崩溃无法回滚**：拷贝完成并擦除 `0xFFDF8000` 后，低 2 MiB 剩余区域（`0xFFC00000..0xFFDF7FFF`）存放的是**新固件**而非旧固件。若新固件在 `0xFFE00430` 后崩溃或死循环，无法到达 `SET → SD Card → Firmware Update`，机器直接软砖。
2. **无开机救砖入口，也无看门狗**：`0xFFFFE281..0xFFFFE2ED` 不检测任何按键；全固件对 `WDT`（`0x00088020`）与 `IWDT`（`0x00088030`）零引用。
3. **启动块本身无写保护**：一旦自定义包改动 `0xFFFFE000..0xFFFFFFFF`，原厂刷写器会直接擦写该块，无硬件原子切换保护。

## 3. 可利用的硬件资源

| 资源 | 地址 / 引脚 | 现状与用途 |
| --- | --- | --- |
| 顶部空白 8 KiB 块 | `0xFFFF0000..0xFFFFBFFF`（48 KiB） | 五版全 `0xFF`，适合作为锁定保护的 Recovery Bootloader 区 |
| 独立侧键与绿灯 | `PORT3.PIDR`（`0x8C043`）bit5=`SQL`、bit1=`POWER`；`PORTF.PODR`（`0x8C02F`）bit5=绿灯 | 直连主控 GPIO，不依赖 Sub-CPU 或 LCD，复位后微秒级可读/可控 |
| 片内看门狗 | `WDT`（`0x00088020`）/ `IWDT`（`0x00088030`） | 原厂未使用，可用于 Trial Boot 自动回滚 |
| 片内 Data Flash | `0x00100000..0x0010FFFF`（64 KiB） | **A 级实证全片物理空白（1,024 × 64 B）**（`Dump2/DIAG.BIN` v1.3.2 FACI Blank Check：`DF_RC=0`、`NONBLANK=0`、`BLK=1024`、`FASTAT=0x00`、`FSTATR=0x00008000`），可用于 `TRIAL_PENDING` 状态机（写入前建议做单块擦写回读核验） |
| 外挂并行 NOR 第 1 页 | `IC27 IS29GL256`，`PG4=1` 映射 `0x05000000..0x05FFFFFF`（16 MiB） | **A 级实证物理全 `0xFF`**（`Dump2/DIAG.BIN` v1.3.2 确认 P0/P1 ID 均为 `009D 227E 2222 2201`）；写入黄金备份前建议做单扇区擦写回读核验 |

## 4. 三档实施方案对比

| 方案 | 核心机制 | 防护覆盖面 | 工程复杂度 | 前置验证 |
| --- | --- | --- | --- | --- |
| **方案 A（推荐）：黄金备份 + 按键/WDT 回滚** | 锁定顶部 64 KiB Bootloader；在 `IC27` 第 1 页保存原厂 2 MiB 黄金备份（+ Bank 1 差异扇区）；开机按住 `SQL` 或 WDT 连续超时 2 次自动回滚 | 防崩溃、死循环、菜单不可达、刷写断电 | **中**（复用原厂 FACI 刷写例程，补充 NOR 读、CRC32、GPIO 和 WDT） | 实机 Dump 确认 `IC27` 第 1 页空闲且可擦写 |
| **方案 B：Bootloader 内置极简 SD 直刷** | 在 48 KiB 保护区内集成裸机 `SDHI + 只读 FAT32 + Autokey 解码 + FACI`，按住侧键直接刷根目录 `RECOVERY.DAT` | 覆盖方案 A 全部场景，且可一步同步恢复 `component1` + `component4` | **高**（裸机 SDHI + FAT32 驱动开发与实机时序验证） | 实机验证裸机 SDHI 初始化与 DMA |
| **方案 C：硬件 Boot Mode 兜底** | 拆机拉低 RX71M `MD` 引脚进 SCI/USB Boot Mode 或通过 FINE 单线调试口重刷 | 彻底救砖（含启动块擦坏） | **低（软件）/ 高（物理）** | 核实主板测试点与 Option-Setting Memory ID Code 锁状态 |

### 方案 A 详细设计要点

1. **保护区锁定**：将 Recovery 逻辑放入 `0xFFFF0000..0xFFFFBFFF`，仅在 `0xFFFFE2E9`（原 `05 b6 05 00: BSR.A 0xFFFFE89F`）插入跳板，并在新例程内保留原 `0xFFFFE89F` 的 `0xFFDFFFF0` 升级标记检查。收紧 RAM 刷写器时必须同时改两处：
   - **`0xFFFFF4F8`（主循环终点）**：原版是 `CMP #0xFFE00000, R8; BGEU.B 0xFFFFF4B2`（靠 32 位回绕到 `0` 退出），**不能只改立即数**，否则首轮即退出；须同时将立即数改为 `0xFFFF0000` 且将 `BGEU`（`22 b3`）改为 `BLTU`（`23 b3`）。
   - **`0xFFFFF529`（擦除边界检查）**：原版是 `ADD #0x400000, R1, R14; CMP #0x3FE000, R14; BGTU`（允许擦到 `0xFFFFE000`）；须将 `#0x3FE000` 收紧到 `#0x3E8000`（32 KiB 块首 `0xFFFE8000`）或 `#0x3EFFFF`，确保 `0xFFFF0000..0xFFFFFFFF` 全段不可擦。
2. **双触发恢复**：
   - **手动触发**：复位早期检测 `PORT3.PIDR.bit5 == 0`（按住 `SQL` 持续 ~2 s，绿灯 `PF5` 快闪提示），校验 `IC27` 第 1 页黄金备份 CRC32 通过后，直接复用 RAM 刷写器回写 `0xFFE00000..0xFFFEFFFF` 并复位。
   - **自动回滚（Trial Boot）**：`Dump2/DIAG.BIN`（v1.3.2）已通过 FACI Blank Check **A 级实证片内 64 KiB Data Flash 全部 1,024 × 64 B 块物理空白**，可直接作为 `TRIAL_PENDING` 轻量状态机存储（64 B 擦 / 4 B 写，写入前建议先做单块擦写回读验证）；亦可与外部 NOR Page 1 备份元数据联动。
3. **Bank 1 一致性**：若自定义包修改了 `component4` Bank 1 版本（如 `3.31.xxx`），仅回滚 `component1` 到原厂 `3.31` 会触发启动审计进入页面 182。回滚流程需同步还原 Bank 1 改动扇区及 `0xEFFFF0` 版本标记（或先验证页面 182 下是否仍可直接进 SD 升级）。

## 5. Phase 0 前置工具：TF 卡全量存储 Dump vs. PC 侧 ADB 式 Dump

在改动 Bootloader 或向 `IC27` 第 1 页写入黄金备份前，**必须先从实机只读导出全部物理存储**，核实以下四项关键事实：

1. `IC27` 第 1 页（`PG4=1`，16 MiB）在实机上是否全为 `0xFF`，还是存有出厂数据；
2. RX71M Option-Setting Memory（`0x00120040..0x0012007F`）中 `OFS0`/`OFS1`/`MDE`/`FSPR`/ID Code 的真实出厂值（决定硬件 Boot Mode 与 `BTFLG` 启动区切换是否可用）；
3. RX71M Data Flash（`0x00100000..0x0010FFFF`，64 KiB）与 Code Flash 低 2 MiB（`0xFFC00000..0xFFDFFFFF`）的实机内容；
4. 外部 SPI Flash `IC20`（512 KiB）与 I2C EEPROM `IC31/IC32`（256 KiB）的实机完整镜像。

### 导出方式选型对比

| 维度 | TF 卡 Dump App（App Hub 模块，优先实现） | PC 侧 ADB 式命令行工具（USB / CI-V） |
| --- | --- | --- |
| **传输带宽与耗时** | SDHI 4-bit + DMA，~37 MiB 预计数十秒完成 | 115,200 bps 串口/CI-V 理论上限 ~11 KiB/s，37 MiB 需 **~55 分钟**；高速 USB CDC 需完整逆向/扩展 USB 协议栈 |
| **实现风险** | 复用固件原生 `GRP_FS` 文件写入与存储读取接口，零新外设驱动 | 需 Hook USB/CI-V 接收分发与流控，中断与缓冲区风险高 |
| **可测试性** | 可直接在模拟器挂载 `--sd` 镜像完成端到端回环校验 | 模拟器当前未完整建模 USB CDC 主机交互 |
| **适用场景** | 一次性全片冷备份、离线分析全存储布局 | 后续用于小块实时 RAM 窥探、寄存器读写与在线调试 |

Phase 0 当前使用独立动态应用 `SD_DUMP.APP`（源码 `tools/apps/storage_dump/`），经 SD App Loader 加载。默认导出下表 8 项存储镜像（共 `38,600,768 B`），另导出 `DIAG.BIN`（192 B）和 `FCU_FW.BIN`（4 KiB），合计 10 个文件、38,605,056 B。可在确认页用 [UP/DN] 启用另外 3 个易失性 RAM 镜像。历史实机 Dump 只包含前 8 项，见[证据记录](../evidence/real-dump.md)。

| 序号 | 输出文件 | 大小 | 物理器件与地址 | 说明 |
| --- | --- | --- | --- | --- |
| 1 | `CODE_LO.BIN` | 2 MiB | `IC1` RX71M Code Flash `0xFFC00000..0xFFDFFFFF` | 低 2 MiB（含原厂升级暂存区） |
| 2 | `CODE_HI.BIN` | 2 MiB | `IC1` RX71M Code Flash `0xFFE00000..0xFFFFFFFF` | 高 2 MiB（运行固件 + 启动块） |
| 3 | `DATAFLSH.BIN` | 64 KiB | `IC1` RX71M Data Flash `0x00100000..0x0010FFFF` | 置位 `DFLCTL.DFLEN=1` 后读取 |
| 4 | `OPT_MEM.BIN` | 64 B | `IC1` RX71M Option-Setting Memory `0x00120040..0x0012007F` | `OFS0`/`OFS1`/`MDE`/`FSPR`/ID Code |
| 5 | `NOR_P0.BIN` | 16 MiB | `IC27` IS29GL256 Page 0（`PG4=0`，`0x05000000..0x05FFFFFF`） | 界面资源、字库与语音区 |
| 6 | `NOR_P1.BIN` | 16 MiB | `IC27` IS29GL256 Page 1（`PG4=1`，`0x05000000..0x05FFFFFF`） | 关中断拷贝 16 KiB 后立即切回 `PG4=0` |
| 7 | `SPI_NOR.BIN` | 512 KiB | `IC20` EN25Q40B（SCIFA10） | DSP 固件与引导数据，读完释放 SCIFA10 与引脚 |
| 8 | `EEPROM.BIN` | 256 KiB | `IC31` + `IC32` GT24C1024（I²C） | 逻辑拼接完整用户配置与校准参数 |

> 注：板载其余两颗非易失芯片——副控 `IC2`（STM32L051R8 64 KiB Flash + 2 KiB EEPROM）与 DSP `IC18`（TMS320C5517 128 KiB 内部掩膜 ROM）——未映射到 RX71M 总线且无原生读出接口，无法由主控软件直接导出。

[转储清单与操作步骤](../evidence/real-dump.md#当前转储工具与历史证据边界)列出了构建命令、机上入口、错误页和诊断告警的含义。完成提示只能确认程序完成写入，仍需检查诊断状态和镜像内容。

## 6. 分阶段推进路线

- **Phase 0（已完成转储）**：历史实机通过当时的转储程序导出 8 项存储镜像至 `Dump/`（见 [real-dump.md](../evidence/real-dump.md)）。
- **Phase 1**：完成下节所列未知项的实机/静态核查，然后在模拟器补充 `WDT`/`IWDT` 与修正后的 Bootloader 保护边界（`0xFFFFF4F8` `BLTU` + `0xFFFFF529` `#0x3E8000`）测试。
- **Phase 2**：验证 `component1` + `component4` Bank 1 联动回滚流程，完成一次性 Bootloader 实机安装与故障注入回滚测试。

## 7. 实机核验后的 7 项未知点逐项排查结果

以下 7 项已完成静态/文档核查；标为「待实机」的部分需在真机上做最小化测试闭环：

| 序号 | 项目 | 本次已确认事实 | 仍待验证（下一步） |
| --- | --- | --- | --- |
| 1 | `NOR_P1.BIN`（`IC27` 第 1 页，16 MiB）为何全 `0xFF` | **已闭环（A 级）**：`Dump2/DIAG.BIN`（v1.3.2）复测 Page 0 与 Page 1 Autoselect ID 均为 `009D 227E 2222 2201`（ISSI **`IS29GL256`** 256 Mbit = 32 MiB），证实 `PG4=1` 切页有效且高 16 MiB 为真实物理空白 | **已闭环**（写入黄金备份前建议做一次单扇区擦写回读验证） |
| 2 | `SPI_NOR.BIN`（`IC20 EN25Q40B`，512 KiB）为何全 `0xFF` | **已闭环（A 级）**：`Dump2/DIAG.BIN`（v1.3.2）与 `Dump2/SPI_NOR.ERR` 实机复测确认 `JEDEC=FF FF FF ST=00` 且 `fn_spi_read`（`0xFFE8F452`）RDSR 轮询超时（`RC=00000001 OFF=00000000`）。原厂仅在冷启动 DSP 上电前（`0xFFEB80AC`）与升级停机态（`0xFFEAD325`）访问 `IC20`，运行期 DSP 占用总线导致 v1.0 落盘全 `0xFF` | **已闭环**：超时自动删除残缺 `SPI_NOR.BIN` 并落盘 `SPI_NOR.ERR`；若需真机备份 `IC20`，须在 DSP 复位态或拆机编程器读取 |
| 3 | `DATAFLSH.BIN`（64 KiB）周期来源 | **已闭环（A 级）**：v1.3.2 补齐原厂 `0xB3`（Forced Stop）序列器复位后，实机 `Dump2/DIAG.BIN` FACI Blank Check 扫完全部 1,024 × 64 B 块零错误通过（`DF_RC=0`、`NONBLANK=0`、`BLK=1024`、`FASTAT=0x00`、`FSTATR=0x00008000`、`FPCKAR=0x003C`、位图 `0 / 1,024`，无 `DF_DIAG.ERR`），证实 64 KiB 全片物理空白；五次普通读取互异系擦除态浮栅亚稳态特征 | **已闭环**（写入 `TRIAL_PENDING` 前建议做一次单块 64 B 擦写回读验证） |
| 4 | `OPT_MEM.BIN`（64 B）出厂配置与锁 | **已查明**：`0x00120040`（`SPCC`）=`1e ff ff ff`（大端首字节 `0x1E`，`RDPR`/`WRPR`/`SEPR`/`IDE` 全清零启用保护）；`0x00120050..0x0012005F`（`OSIS` 16 B 认证 ID）已脱敏（见本地 `Dump/OPT_MEM.BIN` 偏移 `0x10..0x1F`）；`MDE`（`0x00120064`）=`0xFFFFFFF8`（Big Endian）；`OFS0`/`OFS1`=`0xFFFFFFFF`（IWDT/WDT/LVD0/HOCO 默认关闭） | **待实机**：确认 E2 / E2 Lite + RFP V3 使用 `OSIS` 通过认证后，`SPCC=0x1EFFFFFF` 对 Code Flash 擦写的实际放行行为与字节序（见第 8 节） |
| 5 | `CODE_HI.BIN` `0x1FD800..0x1FDB49`（818 B Thumb-2 片段） | **已查明与原厂 `52E127.dat` 完全一致**；字面量池含 STM32 外设/SRAM 地址：`0x40022004`（`FLASH_KEYR`）、`0x40013000/0x40013008`（`SPI1`）、`0x200002FD`/`0x20000889`/`0x2000D1F6`（SRAM） | **基本闭环**：系原厂自带的 ARM 副控（`IC2` STM32L051R8）RAM 编程/辅助片段，**保护区必须保留 `0xFFFFC000..0xFFFFDFFF` 不动** |
| 6 | 复位早期侧键与 `WDT`/`IWDT` | 原厂 `0xFFE00000..0xFFFEDFFF` 对 `WDT`（`0x88020`）与 `IWDT`（`0x88030`）无 3 字节直接引用；`PORT3.PIDR`/`PORTF.PODR`/`PORTG.PODR` 无 3 字节直接引用（原厂经基址+偏移访问） | **待实机**：验证 `0xFFFFE2E9` 处读 `PORT3.PIDR.bit5`（`SQL`）的上拉/消抖时间、`PF5` 闪烁及软件启用 `WDT` 后的超时复位 |
| 7 | Bank 1 页面 182 可恢复性 | `storage.md` 已在模拟器实证 `component1`（`3.31`）与 Bank 1（`3.31.01`）不匹配会进入页面 182，提示重新更新固件 | **待实机**：确认页面 182 下是否仍可直接进入 `SET → SD Card → Firmware Update` |

## 8. 硬件 Boot Mode / FINE / JTAG 救砖核查记录（方案 C）

基于 `ID-52A:ID-52E SERVICE MANUAL.pdf`（第 40 页 `7-3`、第 41 页 `7-4`、第 49 页 `9-6`）与实机 `Dump/OPT_MEM.BIN` 核实：

### 8.1 调试/烧录测试排针（`CP1..CP11`，`CP06S`）

维修手册第 49 页原理图确认主板已引出完整 11 脚调试/烧录接口，无需飞线 BGA 球：

| 焊盘 | 信号 | 电路偏置 / `IC1`（RX71M）引脚 | 用途 |
| --- | --- | --- | --- |
| `CP1` | `CPU3` | 3.3 V 逻辑电源 | 参考电压 |
| `CP2` | `GND` | 地 | 共地 |
| `CP3` | `EMLE` | `R502` 10 kΩ 下拉到地（`E2`） | 仿真器模式使能 |
| `CP4` | `UB` | `R502` 10 kΩ 上拉到 `CPU3`（`N10` / `PC7`） | User/USB Boot 模式选择 |
| `CP5` | **`MD/FINED`** | `R502` 10 kΩ 上拉到 `CPU3`（`G3`） | 模式选择 + **FINE 单线接口** |
| `CP6` | **`RESET`** | `RES#`（`H3`） | 复位控制 |
| `CP7` | `TDI` | `R525` 10 kΩ 上拉到 `CPU3`（`K3` / `PF2`） | JTAG |
| `CP8` | `TMS` | `R60` 10 kΩ 上拉到 `CPU3`（`J4` / `PF3`） | JTAG |
| `CP9` | `TDO` | `R526` 10 kΩ 上拉到 `CPU3` | JTAG |
| `CP10` | `TRST` | `R502` 10 kΩ 下拉到地（`G4` / `PF4`） | JTAG |
| `CP11` | `TCK` | `R524` 10 kΩ 上拉到 `CPU3` | JTAG |

### 8.2 USB0 悬空限制

- 原理图第 49 页 `IC1` 底部标注 **`USB0_DM`（`R5`）与 `USB0_DP`（`P5`）均打 `×` 悬空未连接**。
- 机身 Micro-USB 口实际连接到 `USBA_DM`（`P7` → `D-`）与 `USBA_DP`（`R7` → `D+`）。
- **结论**：不能通过拉低 `MD`/`UB` 直接插机身 Micro-USB 进入 RX71M 原生 `USB0` Boot Mode；硬件救砖需走 **FINE 单线模式**（`CP1`/`CP2`/`CP5`/`CP6`）或 **JTAG**（`CP1`/`CP2`/`CP6`/`CP7..CP11`），配合 Renesas E2 / E2 Lite + RFP V3。

### 8.3 出厂保护与认证 ID（`Dump/OPT_MEM.BIN`）

- **`SPCC`（`0x00120040..0x00120043`）**：`1e ff ff ff`。在 `MDE = 0xFFFFFFF8`（Big Endian）下首字节 `0x1E`（`0b0001_1110`）启用全部 4 项保护：`RDPR`（b31=0）、`WRPR`（b30=0）、`SEPR`（b29=0）、`IDE`（b24=0，启用 ID Code 认证）。
- **`OSIS`（`0x00120050..0x0012005F`，16 B）**：`<REDACTED — 请从本地未入库的 Dump/OPT_MEM.BIN 偏移 0x10..0x1F 读取>`（后 8 字节为 `0xFF`，勿写入仓库文档）。
- **红线**：硬件救砖只能擦写 `Code Flash`（`Dump/CODE_HI.BIN` 或损坏的启动块 `0xFFFFE000..0xFFFFFFFF`），**禁止清零或改写 `Option-Setting Memory`（`0x00120040..0x0012007F`）**。

### 8.4 板图物理参考与万用表盲测辨认步骤

- **已确认位置（第 41 页 `7-4` LOGIC 背面 `B9524A`）**：`H26..H29, V5`（紧挨 `D26` 与 `[PTT]` 侧键 `S15` 上方，`IC2` 屏蔽框正下方）从左到右依次为 **`R60`（`TMS`/`CP8`）、`R524`（`TCK`/`CP11`）、`R525`（`TDI`/`CP7`）、`R526`（`TDO`/`CP9`）**，各电阻下端均有过孔通向正面。
- **勘误**：第 41 页 PDF 文本检索命中的 `205R` 经放大图像核实为 **`R205`**，不是 `R502`。
- **丝印缺失与候选焊盘组（第 40 页 `7-3` LOGIC 正面 `B9524A`）**：板图未印 `CP1..CP11` 丝印；`DS12` LCD 虚线框下存在两组方形裸焊盘：上沿 `H12..H30, V7..V13`（`Q25` 右上方，上排 9 + 下排 5），下沿 `H20..H30, V46`（7 个，对应背面 `V5` 区域附近）。
- **接线前万用表核对顺序**：
  1. `CP2`（`GND`）：蜂鸣档直通屏蔽框/电池负极。
  2. `CP1`（`CPU3`）：上电测 3.3 V，且与 `R60`/`R524`/`R525`/`R526` 公共上拉端导通。
  3. `CP7`/`CP8`/`CP9`/`CP11`：分别与背面 `R525`/`R60`/`R526`/`R524` 下端过孔 0 Ω 导通。
  4. `CP3`（`EMLE`）与 `CP10`（`TRST`）：断电对 `GND` 阻值约 10 kΩ（经 `R502` 下拉）。
  5. `CP4`（`UB`）与 `CP5`（`MD/FINED`）：断电对 `CPU3` 阻值约 10 kΩ（经 `R502` 上拉）；剩余直连复位电路的焊盘为 `CP6`（`RESET`）。
- **前置验证**：在首次刷入自定义 Bootloader 之前，先用 E2 / E2 Lite + RFP V3 做一次只读连接与 `OSIS` 认证测试，确认 `SPCC = 0x1EFFFFFF` 与大端字节序下的实际放行行为。
