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
| 片内 Data Flash | `0x00100000..0x0010FFFF`（64 KiB） | 可存放启动状态机（`TRIAL_PENDING`、尝试计数、黄金备份 CRC32） |
| 外挂并行 NOR 第 1 页 | `IC27 IS29GL256`，`PG4=1` 映射 `0x05000000..0x05FFFFFF`（16 MiB） | 模拟器未见使用，**需先通过实机 Dump 确认是否全为空白** |

## 4. 三档实施方案对比

| 方案 | 核心机制 | 防护覆盖面 | 工程复杂度 | 前置验证 |
| --- | --- | --- | --- | --- |
| **方案 A（推荐）：黄金备份 + 按键/WDT 回滚** | 锁定顶部 64 KiB Bootloader；在 `IC27` 第 1 页保存原厂 2 MiB 黄金备份（+ Bank 1 差异扇区）；开机按住 `SQL` 或 WDT 连续超时 2 次自动回滚 | 防崩溃、死循环、菜单不可达、刷写断电 | **中**（复用原厂 FACI 刷写例程，补充 NOR 读、CRC32、GPIO 和 WDT） | 实机 Dump 确认 `IC27` 第 1 页空闲且可擦写 |
| **方案 B：Bootloader 内置极简 SD 直刷** | 在 48 KiB 保护区内集成裸机 `SDHI + 只读 FAT32 + Autokey 解码 + FACI`，按住侧键直接刷根目录 `RECOVERY.DAT` | 覆盖方案 A 全部场景，且可一步同步恢复 `component1` + `component4` | **高**（裸机 SDHI + FAT32 驱动开发与实机时序验证） | 实机验证裸机 SDHI 初始化与 DMA |
| **方案 C：硬件 Boot Mode 兜底** | 拆机拉低 RX71M `MD` 引脚进 SCI/USB Boot Mode 或通过 FINE 单线调试口重刷 | 彻底救砖（含启动块擦坏） | **低（软件）/ 高（物理）** | 核实主板测试点与 Option-Setting Memory ID Code 锁状态 |

### 方案 A 详细设计要点

1. **保护区锁定**：将 Recovery 逻辑放入 `0xFFFF0000..0xFFFFBFFF`，仅在 `0xFFFFE2E9` 处插入跳板；将 RAM 刷写器（`0xFFFFF4F8` / `0xFFFFF522`）的擦写上限从 `0xFFFFFFFF` 收紧到 `0xFFFEFFFF`（即遇到 `0xFFFF0000` 停止），确保后续任何普通 DAT 升级都无法擦写 Bootloader。
2. **双触发恢复**：
   - **手动触发**：复位早期检测 `PORT3.PIDR.bit5 == 0`（按住 `SQL` 持续 ~2 s，绿灯 `PF5` 快闪提示），校验 `IC27` 第 1 页黄金备份 CRC32 通过后，直接复用 RAM 刷写器回写 `0xFFE00000..0xFFFEFFFF` 并复位。
   - **自动回滚（Trial Boot）**：刷入新自制固件前，在 Data Flash 写入 `TRIAL_PENDING = 2`。Bootloader 每次跳入 `0xFFE00430` 前递减计数并启动 `WDT`；主固件正常进入主界面循环并稳定运行数秒后，由 App Hub 钩子清除 `TRIAL_PENDING` 并停狗/交接喂狗。若新固件启动崩溃或看门狗超时，重启 2 次后自动执行黄金备份回滚。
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

因此 Phase 0 优先实现 App Hub 模块 **`sd_dump`**（位于 `tools/apps/storage_dump/`），将主控 RX71M 可访问的全部 **8 项非易失存储**导出至 TF 卡 `C:\ID-52\Dump\` 目录（共 `38,600,768 B` ≈ `36.81 MiB`，不包含任何易失性 RAM）；PC 侧类 ADB 调试通道留待后续按需叠加，用于实时 RAM/寄存器观测。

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

打包命令与机上入口：

```bash
PYTHONPATH=. python3 -m tools.apps.app_hub --base 52E127.dat --out build/id52-sd-dump.dat --with sd_dump
```

刷入后进入 `MENU → SET → Others → Information → App Hub → Dump: ON → Start Dump → [ENT]` 开始转储，过程中按 `[VFO/MHz]` 可安全中止。

## 6. 分阶段推进路线

- **Phase 0（当前）**：实现 `storage_dump` App Hub 模块并在模拟器端到端验证，随后在实机导出全量存储镜像，核对 `IC27` 第 1 页、Option-Setting Memory 与 Data Flash 现状。
- **Phase 1**：在模拟器补充 `WDT`/`IWDT` 与 Bootloader 保护边界测试，实现方案 A 的 48 KiB Recovery Bootloader 与 Data Flash 状态机原型。
- **Phase 2**：验证 `component1` + `component4` Bank 1 联动回滚流程，完成一次性 Bootloader 实机安装与故障注入回滚测试。
