# ID-52 原厂存储布局与实机全存储转储（`Dump/`、`Dump2/`）核查记录

本文件以原厂 `52E127.dat`（`header_versions=['4.01', '3.02-E00', '3.61-000', '1.80', '3.31', '1.00', '1.00']`）与日版 ICF 夹具（`52_JPN_250909.icf` → `build/tests/fixtures/eeprom.bin`）为基准，结合首次 `Dump/`（v1.0，8 份 NVM）与最新 `Dump2/`（v1.3.0 NVM+RAM + v1.3.2 NVM 复测，13 份文件）实机转储及原厂 1.27 启动探针，整理 ID-52 各存储器的原厂分区、完整空白擦除块、运行时映射、RAM 快照与关键数据语义。

## 当前转储工具与历史证据边界

本文件中的分区基线统计沿用首次 8 文件转储（`Dump/`，v1.0），并在各节同步纳入 `Dump2/` 全面复核结果。五次实机采集脉络如下：

1. **`Dump/`（v1.0，8 份 NVM）**：首次全非易失转储（38,600,768 B），`SPI_NOR.BIN` 未校验 `R1` 返回码而落盘 512 KiB 全 `0xFF`。
2. **v1.2.0 实机测试**：在 `SPI_NOR.BIN` 触发 `ERR: SPI READ TIMEOUT`（`OP=00000001`）中止，证实运行期 DSP 总线竞争。
3. **`Dump2/` 首轮（v1.3.0 NVM+RAM 模式，2026-12-22 22:38）**：完成全部 13 项采集，产出 3 份运行期 RAM 快照（`RX_RAM.BIN`、`ECCRAM.BIN`、`EXT_SRAM.BIN`）。
4. **`Dump2/` 二轮（v1.3.1 NVM 模式，2026-12-22 22:53–22:55）**：验证 `SPI_NOR.BIN` 超时删除与 `SPI_NOR.ERR` 落盘，定位 Data Flash 缺少 `0xB3` Forced Stop 复位导致 `DF=03`。
5. **`Dump2/` 最新复测（v1.3.2 NVM 模式）**：覆盖更新 9 份非易失镜像与诊断文件（`DIAG.BIN` 版本 `0x00010302`），**Data Flash 硬件 Blank Check 首次在真机全部通过（`DF_RC=0`、`NONBLANK=0`、`BLK=1024`、`FASTAT=0x00`、`FSTATR=0x00008000`、`FPCKAR=0x003C`）**，未生成 `DF_DIAG.ERR`；`SPI_NOR.BIN` 预期跳过并落盘 `SPI_NOR.ERR`（`DF=00`）。当前 `Dump2/` 中 9 份 NVM + `SPI_NOR.ERR` 来自 v1.3.2，3 份 RAM 快照保留自同机 v1.3.0 采集。

`SD_DUMP.APP` **v1.3.2** 延续安全队列顺序——先转储快速诊断与无总线竞争区域，将 `SPI_NOR.BIN` 置于 NVM 队列末尾：依次为 `DIAG.BIN`（192 B）、`OPT_MEM.BIN`、`FCU_FW.BIN`（4 KiB）、`DATAFLSH.BIN`、`EEPROM.BIN`、`CODE_LO.BIN`、`CODE_HI.BIN`、`NOR_P0.BIN`、`NOR_P1.BIN`、`SPI_NOR.BIN`，共 38,605,056 B；确认页 [UP/DN] 可额外选择 `RX_RAM.BIN`（512 KiB）、`ECCRAM.BIN`（32 KiB）、`EXT_SRAM.BIN`（2 MiB），合计 41,259,264 B。RAM 是运行中采样，不能视作同一时刻的完整快照。

`DIAG.BIN` 由当前程序生成，包含 `ID52DIAG` 标识、应用版本、SPCC、两页 NOR Autoselect ID、SPI JEDEC ID、Data Flash Blank Check 返回状态与非空块数、FACI 寄存器快照（`FSTATR`/`FASTAT`/`FENTRYR`/`FPCKAR`/`BLK`）及 128 B 位图。位图每位对应一个 64 B 块，置位表示硬件判为非空。v1.3.2 对齐原厂 1.27 FACI 初始化流程（`FCURAME` 拷贝后进入 P/E 模式、清 `FASTAT` 并发送 `0xB3` Forced Stop 等待 `FRDY`），在真机取得 `DF_RC=0`、1,024 / 1,024 块全空实证；仅当 `DF_RC != 0` 时才会额外生成 `DF_DIAG.ERR`。

自 v1.3.1 起，转储 `SPI_NOR.BIN` 若原生接口报告[忙轮询超时](../sd-app-dev-guide.md)（如运行期 DSP 占用共享 SPI 总线返回 `R1=1`），程序会关闭并删除不完整的 `SPI_NOR.BIN`，在同目录生成 `SPI_NOR.ERR` 写入可读错误原因、返回码、偏移、`JEDEC` 3 字节与状态、`SD`/`DF` 状态码，随后继续完成剩余目标；完成页不再刷出十六进制 `WARN:` 行，有跳过区块时仅显示 `DONE (WITH SKIPS)` 与 `SKIPPED: <区块名>`（如 `SKIPPED: SPI_NOR`）。EEPROM 读取、文件打开/写入/关闭失败仍会中止并显示返回码；写入返回成功但实际字节数与请求不符时显示 `ERR: SD WRITE FAILED` 和 `OP=FFFFFFFF`。

从仓库根目录构建测试卡上的应用。

```sh
uv run --locked python -m tools.apps.storage_dump
```

将 `build/sd_apps/SD_DUMP.APP` 复制到测试卡的 `ID-52/Apps/`。从 `SET → Others → Information → App Hub → SD App Loader` 选择 `SD_DUMP.APP`，确认页按 [MENU] 切换 OSIS 显示，按 [ENT] 开始，运行中按 [VFO/MHz] 请求中止。文件写入 `C:\ID-52\Dump\`。请使用独立测试卡并核对可用空间，避免覆盖已有备份。诊断含敏感设备信息，分享前检查并脱敏。

## 1. 核心结论与证据等级

### 证据等级口径

全文表格统一标注证据等级，区分已实证结论与待验证边界：

| 等级 | 含义 | 判定依据 |
| --- | --- | --- |
| **A 级** | 固件代码或探针直接实证 | 原厂 1.27 反汇编指令链、模拟冷启动探针（`probe_dump_layout` / `probe_calibration`）实测命中 |
| **B 级** | 原厂镜像与多版本/ICF 二进制比对确认 | 原厂 `52E127.dat`、五版（1.22–1.27）`component4` 或日版 ICF 夹具逐字节比对 |
| **C 级** | 单机 Dump 结构统计与候选推导 | 记录步长、位图零位数、编码规则或自相关统计推导，尚无固件读写入口直接命中 |
| **D 级** | 仅观测到转储读出值，待实机硬件命令验证 | 缺少硬件 Blank Check、器件 ID 或片选时序验证，不能直接据此判定物理空闲 |

### 本轮关键结论

- **原厂可利用完整空白擦除块集中在 Code Flash 高区与 NOR Page 0 Bank 1**：按硬件擦除粒度统计，原厂 1.27 镜像在 Code Flash 高区拥有 **432 KiB**（12 × 32 KiB + 6 × 8 KiB）完整空白块，在 NOR Page 0 Bank 1 拥有 **1,664 KiB**（13 × 128 KiB）完整空白扇区；`Dump/` 实机剩余完整空白块分别为 **336 KiB** 与 **1,024 KiB**，`Dump2/`（`DX3867 V3.31.5b6`）剩余分别为 **336 KiB** 与 **1,280 KiB**（Bank 1 释放 2 个 128 KiB 扇区）。完整空白块仅表示数据与擦除边界满足条件，不代表固件升级后能够永久保留。
- **副控辅助代码传输路径已闭环（A 级）**：`CODE_HI.BIN` 尾部的 `0xFFFFD800..0xFFFFDB57`（856 B ARM Thumb-2 片段）已在主控 1.27 固件中定位到完整发送链（`0xFFE658DB` 设长度 `0x358` → `0xFFE65603` 载入 `0xFFFFD800` → `0xFFE65AF6` → `0xFFE96EC3` 通过副控 GPIO 握手发送）。
- **EEPROM 运行时 RAM 镜像与校准表已在真机 RAM 零差异实证（A 级）**：模拟冷启动预测的 `EEPROM 0x3AF40..0x3E4B2`（13,683 B）→ `RAM 0x3BBD4..0x3F146` 镜像（`RAM = EEPROM + 0xC94`）、射频校准工作表（`0x41BF0..0x41F6B`，892 B）、校准缓存（`0x42810..0x42B8B`，892 B）以及 Bootloader RAM 自刷写器（`0x7D300..0x7D6B3`，948 B）均与 `Dump2/RX_RAM.BIN` **0 B 差异**逐字节吻合。
- **EEPROM 全片 256 KiB 已完成分区拆解**：结合原厂 ROM 克隆范围表（`0xFFE25860..0xFFE258C0`）、ICF 对照与记录步长分析，补齐了呼叫频道、频道状态位图、25 对程序扫描边界、26 组存储库、50 槽接收历史、300 条 GPS 记忆、VFO 波段与活动呼号区、以及 187 项射频校准表（`0x3FA80..0x3FDFB`）的精确边界；`Dump2/EEPROM.BIN` 相对 `Dump/` 仅变动 113 B（全部位于运行设置、VFO/DV 状态与非克隆机内状态区），校准表与设备标识区完全不变。
- **`NOR_P1.BIN`（16 MiB）与片内 `Data Flash`（64 KiB）物理空白、以及 `SPI_NOR.BIN` 总线竞争已全部 A 级实证闭环**：`Dump2/DIAG.BIN`（v1.3.2，`ver = 0x00010302`）测得 NOR Page 0/Page 1 Autoselect ID 均为 `009D 227E 2222 2201`（ISSI `IS29GL256`，32 MiB），实证 `NOR_P1.BIN` 全部 16 MiB 物理空白；补齐原厂 `0xB3` Forced Stop 初始化后，Data Flash FACI Blank Check 扫完全部 **1,024 × 64 B 块零错误通过**（`DF_RC=0`、`NONBLANK=0`、`BLK=1024`、`FASTAT=0x00`、`FSTATR=0x00008000`、`FPCKAR=0x003C`、位图 `0 / 1,024`），彻底证实 64 KiB Data Flash 全片物理空白（五次普通读取互异系未编程浮栅亚稳态特征）；`SPI_NOR.ERR` 实机验证超时跳过生效（`RC=00000001 OFF=00000000 JEDEC=FF FF FF ST=00 SD=04 DF=00`）。

### 复现与口径

从仓库根目录执行。脚本只读本地 `Dump/` 与独立测试夹具，不访问活动设备目录，不输出个人联系人、序列号或认证密钥明文。

```sh
uv run --locked python -m tools.analysis.prepare_fixtures
uv run --locked python -m tools.analysis.analyze_real_dump
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_dump_layout
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_calibration
uv run --locked python -m tools.analysis.calibration_fields | diff -u docs/evidence/calibration-fields.md -
```

[统计脚本](../../tools/analysis/analyze_real_dump.py)按左闭右开 `[start, end)` 输出区间，正文中的 `..` 均包含两端。Code Flash 与并行 NOR Page 0 对照原厂 1.27 `component1.bin`、`component4.bin`；EEPROM 对照 `52_JPN_250909.icf` 转换的 `build/tests/fixtures/eeprom.bin`，按[逻辑地址](../hardware/storage.md)统计，不拆分两颗物理芯片。

## 2. 转储文件与空余空间总览

### 2.1 实机 8 份转储文件校验

| 文件名 | 大小 | 非 `0xFF` 字节（占比） | 非 `0x00` 字节 | SHA-256 |
| --- | ---: | ---: | ---: | --- |
| `CODE_HI.BIN` | 2,097,152 B (`0x200000`) | 1,653,394 B (78.8%) | 1,904,487 B | `76a5e8fce53f60141df9d94eff928e778fa57eaeff008fc3556d676178803bb2` |
| `CODE_LO.BIN` | 2,097,152 B (`0x200000`) | 1,646,028 B (78.5%) | 1,904,755 B | `28a9beb7d5106574aa916d8ae455c0fe3dd85fe0dea6cc6598bffaa7ab540cbf` |
| `DATAFLSH.BIN` | 65,536 B (`0x010000`) | 35,981 B (54.9%) | 38,999 B | `877d58f47d27a320193f376d5fad613df4bb5f4d94d56c81cfb5a95271e55631` |
| `EEPROM.BIN` | 262,144 B (`0x040000`) | 190,179 B (72.5%) | 251,935 B | `71d6b617401b26daec20d0482a1d043c57c427e0fb90d0883e98cb9e94f12a51` |
| `NOR_P0.BIN` | 16,777,216 B (`0x1000000`) | 11,556,908 B (68.9%) | 14,091,201 B | `06ca19927313e9be5a1922efa80684709306fa43a2ca4ba90f9e05d6a2e52deb` |
| `NOR_P1.BIN` | 16,777,216 B (`0x1000000`) | 0 B (0.0%) | 16,777,216 B | `dffab0dd410657cb30c7b2fd7f2586a4792e8472e58882b3532581f8111a646d` |
| `OPT_MEM.BIN` | 64 B (`0x000040`) | 10 B (15.6%) | 64 B | `73b96b0e2b6b1956f451d856b4d9b4b460410943bc2b7491f5db8accee414f18` |
| `SPI_NOR.BIN` | 524,288 B (`0x080000`) | 0 B (0.0%) | 524,288 B | `043e238a765f7cfbc62596a50e53c8ffb6b188a99357b0ebede251725d67589f` |

总大小：38,600,768 B（36.81 MiB）。

### 2.2 `Dump2/` 13 份转储文件完整校验与变更对照

| 文件名 | 大小 | 采集版本 | 非 `0xFF` 字节（占比） | 非 `0x00` 字节 | 相对 `Dump/` 差异 | SHA-256 |
| --- | ---: | --- | ---: | ---: | --- | --- |
| `DIAG.BIN` | 192 B | v1.3.2 | 186 B (96.9%) | 36 B | 新增（`DF_RC=0`） | `840c7a3e0362bfe2dcc28da43162ecd3b2630057bcd2d1e853152f56fb4828b5` |
| `OPT_MEM.BIN` | 64 B | v1.3.2 | 10 B (15.6%) | 64 B | 0 B（一致） | `73b96b0e2b6b1956f451d856b4d9b4b460410943bc2b7491f5db8accee414f18` |
| `FCU_FW.BIN` | 4,096 B | v1.3.2 | 1,645 B (40.2%) | 4,068 B | 新增 | `29811f19ac277a147f04c6aeb1eb41543da37876146200a4a83458bb0e63b676` |
| `DATAFLSH.BIN` | 65,536 B | v1.3.2 | 36,050 B (55.0%) | 39,079 B | 2,264 B / 2,446 bit | `0da3d54dcc0ef0bfaeb7a0498a6c18fd9620bd86300d6c29b92e21d0b0ddb3eb` |
| `EEPROM.BIN` | 262,144 B | v1.3.2 | 190,178 B (72.5%) | 251,929 B | 113 B / 313 bit | `39a99c318d058f02db2ff84c72d2f7e34796e7d419d2605e66c7a417ed1d9849` |
| `CODE_LO.BIN` | 2,097,152 B | v1.3.2 | 1,644,355 B (78.4%) | 1,905,904 B | 26,977 B（固件更新） | `255c2ec997267cd4b119485c1147a4bf5a3ef1798df701e7905f95f64dce4f8b` |
| `CODE_HI.BIN` | 2,097,152 B | v1.3.2 | 1,651,721 B (78.8%) | 1,905,636 B | 26,977 B（固件更新） | `328156ac21fbf8184d1d745881476cbb0d27a045ea7292ba4a8b9b1c3dd7c953` |
| `NOR_P0.BIN` | 16,777,216 B | v1.3.2 | 11,403,349 B (68.0%) | 14,133,208 B | 467,178 B（`V3.31.5b6`） | `ec8f51eba06059d027edeb322d6afb49262167af090fd26a69a97f1f2abffb6c` |
| `NOR_P1.BIN` | 16,777,216 B | v1.3.2 | 0 B (0.0%) | 16,777,216 B | 0 B（一致） | `dffab0dd410657cb30c7b2fd7f2586a4792e8472e58882b3532581f8111a646d` |
| `SPI_NOR.ERR` | 128 B | v1.3.2 | 128 B (100.0%) | 128 B | 替代 `SPI_NOR.BIN` | `6cdabd1af65e585cd41a0a28c8fc4e824de9963b093041ec1a50c9abf623450d` |
| `RX_RAM.BIN` | 524,288 B | v1.3.0 | 497,324 B (94.9%) | 400,873 B | 新增（运行期快照） | `0f91f63e1746c46e7e5f43bb6796670b5d8a520958ece008196fa426008a3504` |
| `ECCRAM.BIN` | 32,768 B | v1.3.0 | 32,666 B (99.7%) | 22,631 B | 新增（运行期快照） | `86d92c40e0282700d75006cda8a9e1f7019881a82e7a42f435c1e99dd4fd5f98` |
| `EXT_SRAM.BIN` | 2,097,152 B | v1.3.0 | 1,899,104 B (90.6%) | 1,719,771 B | 新增（运行期快照） | `2a44ac3cc73d48225ec2791372c00319895557cccd78101d082cd32b16ad28d7` |

总大小：40,735,104 B（38.85 MiB，不含被跳过删除的 512 KiB `SPI_NOR.BIN`）。

### 2.3 各存储器空余空间总表

| 存储器 | 容量 | 擦除/写入粒度 | 原生用途 | 原厂 1.27 完整空白块 | 当前实机完整空白块 | 证据等级 |
| --- | ---: | --- | --- | ---: | ---: | --- |
| Code Flash 高区 | 2 MiB | 32 KiB / 末 64 KiB 为 8 KiB | 主固件、常量、副控载荷、Bootloader | **432 KiB** | **336 KiB**（`Dump/` 与 `Dump2/` 一致） | A / B |
| Code Flash 低区 | 2 MiB | 32 KiB | 固件升级暂存区 | — | 升级流程占用 | A / B |
| Data Flash | 64 KiB | 64 B 擦 / 4 B 写 | 未发现原厂业务读写 | — | **64 KiB**（1,024 × 64 B，FACI Blank Check 全空实证） | A |
| NOR Page 0 Bank 0 | 128 KiB | 128 KiB 扇区 | 界面及频率字形 | 0 | 0 | B |
| NOR Page 0 Bank 1 | 14.875 MiB | 128 KiB 扇区 | 图像、字库、菜单资源 | **1,664 KiB** | **1,024 KiB**（`Dump/`）/ **1,280 KiB**（`Dump2/`） | B |
| NOR Page 0 Bank 2 | 640 KiB | 128 KiB 扇区 | ADPCM 语音 | 0 | 0 | B |
| NOR Page 0 Bank 3 | 128 KiB | 128 KiB 扇区 | 仅末尾 16 B 版本标记 | 0 | 0 | B |
| NOR Page 0 尾部 | 256 KiB | 128 KiB 扇区 | 用户开机图（更换时整区擦除） | 原厂全 FF（256 KiB） | 已使用（剩 82,928 B 尾部 FF） | A / B |
| NOR Page 1 | 16 MiB | 128 KiB 扇区 | 尚未发现原厂用途 | — | **16 MiB**（全 FF，Autoselect ID 实证） | A |
| SPI NOR | 512 KiB | 4 KiB / 64 KiB | DSP 引导及固件（`component3` 占低 256 KiB） | 见注 | 运行期 DSP 占线不可读（需离线/复位窗口） | A / B |
| EEPROM | 256 KiB | 字节写（64 B 页交织） | 频道、台站、设置、校准、设备标识 | — | 有大量空槽与 3,840 B 连续全 FF | A / B / C |
| Option Memory | 64 B | 芯片配置区 | 端序、串行保护与认证 ID | 不适用 | 不适用 | B |

> 注：原厂 1.27 `component3.bin`（256 KiB，烧录至 SPI NOR 低 256 KiB）内部在 `0x01440..0x0FFFF`（60,352 B）与 `0x3A64C..0x3FFED`（22,946 B）存在连续全 FF，但实机 `SPI_NOR.BIN` 读出全 FF，需实机核实读取路径后才能判定在片空余。

## 3. 片内 Code Flash（`CODE_HI.BIN` 与 `CODE_LO.BIN`）

### 3.1 高区布局与分区表

```text
Code Flash 高区 (2 MiB, VA 0xFFE00000..0xFFFFFFFF, 文件偏移 0x000000..0x1FFFFF)
[头/向量 0x0000..0x042F | 主固件与常量 0x000430..0x18FDCB | 原厂连续空白 0x18FDCC..0x1FD7FF (449,076 B) | 副控载荷 2 KiB | Bootloader 8 KiB]
                                                           |<- 32 KiB 整块: 0x190000..0x1EFFFF (384 KiB) ->|<- 8 KiB 整块: 0x1F0000..0x1FBFFF (48 KiB) ->|
```

| 文件偏移（含两端） | RX 虚拟地址 | 大小 | 原厂 1.27 非 FF | 实机相对原厂差异 | 原生用途 | 证据等级 |
| --- | --- | ---: | ---: | ---: | --- | --- |
| `0x000000..0x00002F` | `0xFFE00000..0xFFE0002F` | 48 B | 45 B | 0 B | 固件头与入口区 | B |
| `0x000030..0x00042F` | `0xFFE00030..0xFFE0042F` | 1,024 B | 763 B | 0 B | 主固件 256 项中断向量表（232 项指向默认入口 `0xFFEA0F23`） | B |
| `0x000430..0x18FDCB` | `0xFFE00430..0xFFF8FDCB` | 1,636,764 B | 1,596,749 B | 18,713 B | 主固件代码与只读常量（实机此段含非原厂修改） | B |
| `0x18FDCC..0x1FD7FF` | `0xFFF8FDCC..0xFFFFD7FF` | 449,076 B | 0 B | 48,471 B | 原厂连续全 FF 空白区（实机占用部分区间，保留 336 KiB 整块空白） | B |
| `0x1FD800..0x1FDFFF` | `0xFFFFD800..0xFFFFDFFF` | 2,048 B | 818 B | 0 B | STM32 副控 ARM Thumb-2 辅助载荷（`0x1FD800..0x1FDB57`，856 B）与尾部 FF | A / B |
| `0x1FE000..0x1FFAFF` | `0xFFFFE000..0xFFFFFAFF` | 6,912 B | 6,014 B | 0 B | 原厂 Bootloader 代码与 RAM 自刷写器 | A / B |
| `0x1FFB00..0x1FFFFF` | `0xFFFFFB00..0xFFFFFFFF` | 1,280 B | 534 B | 0 B | Bootloader 256 项中断向量表与固定向量表（含 `0xFFFFFFFC` 复位向量） | A / B |

### 3.2 高区精确可利用空间与低区对照

| 镜像 | 偏移范围（含两端） | 大小 | 擦除块结构与说明 |
| --- | --- | ---: | --- |
| 原厂 1.27 连续全 FF | `0x18FDCC..0x1FD7FF` | 449,076 B | 连续空白总跨度（含两端非对齐余量） |
| 原厂 1.27 完整空白块 | `0x190000..0x1EFFFF` | 384 KiB | 12 个完整 32 KiB 擦除块 |
| 原厂 1.27 完整空白块 | `0x1F0000..0x1FBFFF` | 48 KiB | 6 个完整 8 KiB 擦除块（五版 1.22–1.27 均全 FF） |
| 当前实机完整空白块 | `0x1A0000..0x1A7FFF` | 32 KiB | 1 个完整 32 KiB 擦除块 |
| 当前实机完整空白块 | `0x1B0000..0x1EFFFF` | 256 KiB | 8 个完整 32 KiB 擦除块 |
| 当前实机完整空白块 | `0x1F0000..0x1FBFFF` | 48 KiB | 6 个完整 8 KiB 擦除块 |

- **最后两个 8 KiB 块必须保留**：`0x1FC000..0x1FDFFF`（尾部含副控辅助代码）与 `0x1FE000..0x1FFFFF`（原厂 Bootloader）在 `Dump/` 与 `Dump2/` 中均与原厂 1.27 逐字节一致。
- **低区（`CODE_LO.BIN`）**：在 `Dump/` 与 `Dump2/` 中均于 `0x000000..0x1FD7FF` 与对应 `CODE_HI.BIN` 完全一致，末 10,240 B（`0x1FD800..0x1FFFFF`）全 FF，符合原厂升级完成后擦除 `0xFFDF8000` 清除升级标记且不复制尾段的行为。
- **`Dump2/` 固件更新复核**：`Dump2/CODE_HI.BIN`（配套 Bank 1 版本 `DX3867 V3.31.5b6`）相对原厂 1.27 在主代码段差 18,539 B、在原厂空白段占 46,800 B（相对 `Dump/` 共变动 26,977 B，主要集中在 `0x190000..0x19FFFF` 与 `0x1A8000..0x1AFFFF`），完整空白块位置与总容量保持 **336 KiB** 不变。

### 3.3 副控辅助代码（`0xFFFFD800`）传输路径（A 级）

`CODE_HI.BIN` `0x1FD800..0x1FDB57`（跨度 `0x358 = 856 B`，818 B 非 FF）与原厂 1.27 完全一致。字节特征为 ARM Thumb-2 小端指令（起始 `fd 02 00 20` 后接 `f1 b5` = `PUSH {r0, r4-r7, lr}`、`82 b0` = `SUB sp, #8`），字面量池含 STM32 外设与 SRAM 地址（`0x40022004`、`0x40013000`、`0x20000889`）。

原厂 1.27 反汇编已定位主控向副控发送该载荷的完整路径：

```text
0xFFE658DB   MOV.W #0x358, 38[R0]      设置传输长度 0x358（856 B），与片段实际跨度完全一致
0xFFE658E5   MOV.L #0x358, R10         载入总字节数上限
0xFFE65603   MOV.L #0xFFFFD800, R1     加载源地址 0xFFFFD800
0xFFE65624   MOV.B [R9], 27[R0]        逐字节读取载荷数据
0xFFE65AF6   BSR.W 0xFFE65AF6          批量发送函数（循环调用 0xFFE96EC3）
0xFFE96EC3   BSR.A 0xFFE96EC3          通过副控 GPIO 握手发送单字节
```

复核命令：`uv run --locked id52 disasm --rom build/tests/fixtures/127/component1.bin 0xFFE65600 0xFFE65634`、`0xFFE658D4 0xFFE658EA`、`0xFFE65AF6 0xFFE65B10`。

## 4. 外部并行 NOR Flash（`NOR_P0.BIN` 与 `NOR_P1.BIN`）

### 4.1 `NOR_P0.BIN`（Page 0，16 MiB）完整分区表

```text
NOR Page 0 (16 MiB, VA 0x05000000..0x05FFFFFF, 128 × 128 KiB 扇区)
[Bank 0: 128 KiB | Bank 1 资源 0x020000..0xD3808B | 原厂 Bank 1 空白 0xD3808C..0xEFFFEF (1,867,620 B) | Bank 2 语音: 640 KiB | Bank 3: 128 KiB | 尾部开机图: 256 KiB]
                                                   |<- 13 × 128 KiB 整扇区: 0xD40000..0xEDFFFF (1,664 KiB) ->|
```

| 文件偏移（含两端） | 所属分区 | 大小 | 原厂非 FF | 实机相对原厂差异 | 内容说明 | 证据等级 |
| --- | --- | ---: | ---: | ---: | --- | --- |
| `0x000000..0x003CD7` | Bank 0 | 15,576 B | 13,604 B | 0 B | 界面及频率字形数据 | B |
| `0x003CD8..0x01FFEF` | Bank 0 | 115,480 B | 0 B | 0 B | Bank 0 尾部空白（未满 128 KiB 整扇区） | B |
| `0x01FFF0..0x01FFFF` | Bank 0 | 16 B | 16 B | 0 B | Bank 0 版本标记 | B |
| `0x020000..0x34059B` | Bank 1 | 3,278,236 B | 2,357,145 B | 66,872 B | 图像与菜单资源段 1（实机含原地重绘差异） | B |
| `0x34059C..0xCCD292` | Bank 1 | 10,013,943 B | 7,626,780 B | 0 B | 图像与字库资源段 2 | B |
| `0xCCD293..0xCCD5C3` | Bank 1 | 817 B | 814 B | 0 B | 资源索引过渡段 | B |
| `0xCCD5C4..0xD3676B` | Bank 1 | 430,504 B | 430,284 B | 8,254 B | 菜单与字库资源段 3（实机含原地差异） | B |
| `0xD3676C..0xD3808B` | Bank 1 | 6,432 B | 6,429 B | 0 B | Bank 1 末尾资源段 | B |
| `0xD3808C..0xEFFFEF` | Bank 1 | 1,867,620 B | 0 B | 388,167 B | 原厂 Bank 1 尾部连续全 FF（实机占用部分区域） | B |
| `0xEFFFF0..0xEFFFFF` | Bank 1 | 16 B | 16 B | 3 B | Bank 1 版本标记（原厂 `DX3867 V3.31    `） | A / B |
| `0xF00000..0xF8A5AD` | Bank 2 | 566,702 B | 566,445 B | 0 B | ADPCM 语音数据 | B |
| `0xF8A5AE..0xF9FFEF` | Bank 2 | 88,642 B | 0 B | 0 B | 语音区尾部空白（未满 128 KiB 整扇区） | B |
| `0xF9FFF0..0xF9FFFF` | Bank 2 | 16 B | 16 B | 0 B | Bank 2 版本标记 | B |
| `0xFA0000..0xFBFFEF` | Bank 3 | 131,056 B | 0 B | 0 B | 原厂 1.22/1.23/1.25/1.26/1.27 五版及实机均全 FF | B |
| `0xFBFFF0..0xFBFFFF` | Bank 3 | 16 B | 16 B | 0 B | Bank 3 版本标记（`DX3867 V1.00    `） | B |
| `0xFC0000..0xFEBBFF` | 尾部开机图 | 179,200 B | 0 B | 167,160 B | 用户开机图（`320 × 280 × 2` 大端 RGB565） | A / B |
| `0xFEBC00..0xFFFFEF` | 尾部开机图 | 82,928 B | 0 B | 0 B | 开机图剩余空间，更换开机图时整区擦除 | A / B |
| `0xFFFFF0..0xFFFFFF` | 尾部开机图 | 16 B | 0 B | 16 B | 实机尾部标记 `ICOM INC 2020.07`（匹配 `component1` `0x53CF5..0x53D04`） | B |

全片与原厂 `component4.bin` 相比：16,146,744 B 一致，630,472 B 存在差异（`66,872 + 8,254 + 388,167 + 3 + 167,160 + 16 = 630,472`）。

### 4.2 NOR Page 0 精确可利用空间与 Bank 3 核查

| 镜像 | 偏移范围（含两端） | 大小 | 说明 |
| --- | --- | ---: | --- |
| 原厂 1.27 Bank 1 完整空白扇区 | `0xD40000..0xEDFFFF` | 1,664 KiB | 13 个完整 128 KiB 擦除扇区 |
| 当前实机 Bank 1 完整空白扇区 | `0xD80000..0xDBFFFF` | 256 KiB | 2 个完整 128 KiB 擦除扇区 |
| `Dump/` 实机 Bank 1 完整空白扇区 | `0xE20000..0xEDFFFF` | 768 KiB | 6 个完整 128 KiB 擦除扇区（合计 1,024 KiB） |
| `Dump2/` 实机 Bank 1 完整空白扇区 | `0xD80000..0xDBFFFF`、`0xDE0000..0xEDFFFF` | 256 + 1,024 KiB | 10 个完整 128 KiB 擦除扇区（合计 **1,280 KiB**，`DX3867 V3.31.5b6`，相对原厂总差异 476,994 B） |
| Bank 0 / 2 / 3 尾部空白 | `0x003CD8..0x01FFEF`、`0xF8A5AE..0xF9FFEF`、`0xFA0000..0xFBFFEF` | 115,480 / 88,642 / 131,056 B | 末尾 16 B 均存有版本标记，不含完整 128 KiB 空白扇区 |

- **Bank 3 五版核查（B 级）**：在原厂 **1.22、1.23、1.25、1.26、1.27** 五个版本的 `component4.bin` 中，`0xFA0000..0xFBFFEF` 均全为 `0xFF`，仅末 16 B 存有 `DX3867 V1.00    `。
- **尾部开机图（`0xFC0000..0xFEBBFF`，A / B 级）**：长度 `0x2BC00 = 179,200 B`（`320 × 280 × 2`）。相邻像素三通道绝对差均值在步长 319、320、321 下，大端 RGB565 为 `5.880 / 4.639 / 6.181`，小端为 `13.895 / 12.503 / 14.341`，确认大端行宽 320。[probe_dump_layout.py](../../tools/analysis/probe_dump_layout.py) 将 `NOR_P0.BIN` 尾 256 KiB 挂载至原厂 1.27 模拟器后，冷启动在 `0xFFF2D0E2` 将该区域完整拷入显示缓冲 `0xB8DC` 并在 LCD 上输出一致帧。

### 4.3 `NOR_P1.BIN`（Page 1，16 MiB）与 `SPI_NOR.ERR`（`IC20` 总线竞争实证）

- **`NOR_P1.BIN`（16 MiB，A 级物理空片已实证）**：五次实机转储（`Dump/` v1.0、v1.2.0、`Dump2/` v1.3.0、v1.3.1 与 v1.3.2）均全为 `0xFF`（SHA-256 同为 `dffab0dd410657cb…`）。`Dump2/DIAG.BIN`（v1.3.2，`magic = ID52DIAG`，`ver = 0x00010302`）对 Page 0 与 Page 1 分别执行 CFI/Autoselect 命令后均返回完全一致的 4 字芯片 ID **`009D 227E 2222 2201`**（ISSI **`IS29GL256`**，256 Mbit = 32 MiB），直接证明 `PG4=1` 切页与外部总线选通完全有效，且 `IC27` 高 16 MiB 当前整片处于物理擦除空白态。
- **`SPI_NOR.ERR`（128 B，A 级根因双重实证）**：`Dump2/DIAG.BIN`（v1.3.2）中 `SPI JEDEC` 读回 **`FF FF FF`**（`st = 00`，表示 `SCIFA10` 同步移位未超时，但 MISO 线上未收到有效器件应答），随后 `fn_spi_read`（`0xFFE8F452`）在偏移 `0x00000000` 即因状态寄存器 `0x05`（RDSR）返回 `0xFF`（WIP=1）超过 5 轮而超时（`RC=00000001`）。v1.3.2 在真机上按预期自动删除不完整的 `SPI_NOR.BIN` 并落盘 `SPI_NOR.ERR`（`TARGET: SPI_NOR.BIN / ERROR: SPI READ TIMEOUT (DSP BUS CONTENTION) / RC=00000001 OFF=00000000 / JEDEC=FF FF FF ST=00 / SD=04 DF=00`）。结合原厂 1.27 反汇编（仅在冷启动 DSP 上电前 `0xFFEB80AC → 0xFFE8F565` 与固件升级 DSP 复位窗口 `0xFFEAD325 → 0xFFE8F60B` 访问 `IC20`），双重证实运行期 DSP 占线导致 `IC20` 不可直读；若需真实 `IC20` 镜像须在 DSP 复位窗口或离线夹具采集。

## 5. 外部 I²C EEPROM（`EEPROM.BIN`，256 KiB）

### 5.1 完整逻辑地址分区表（`0x00000..0x3FFFF`）

原厂 1.27 ROM 在 `0xFFE25860..0xFFE258C0` 内置三张克隆/重置范围表，直接锚定了多处分区边界：
- **全量克隆范围（`0xFFE25860`）**：`0x00000..0x3EA3F`（至 `IcomCloneFormat3` 签名结束）。
- **排除个人呼号与短消息（`0xFFE25870`）**：`0x00000..0x34843`、`0x3488C..0x38549`、`0x385C0..0x3CA8F`、`0x3CA91..0x3EA3F`（明确跳过 `0x34844..0x3488B` 本机呼号、`0x3854A..0x385BF` 发射短消息及单字节 `0x3CA90`）。
- **仅中继列表（`0xFFE25898`）**：`0x11880..0x34843`、`0x3AF40..0x3C32B`、`0x3C871..0x3C9A9`。

| 逻辑地址（含两端） | 大小 | 实机非 FF | 相对 ICF 差异 | 结构与用途 | 证据等级 |
| --- | ---: | ---: | ---: | --- | --- |
| `0x00000..0x0C935` | 51,510 B | 3,997 B | 24,176 B | 1,010 × 51 B 常规频道槽（实机前 79 槽占用，后 931 完整槽全 FF；最长连续 FF `0x00FAD..0x0C935` = 47,497 B） | B |
| `0x0C936..0x0DD21` | 5,100 B | 3,500 B | 3,500 B | 100 × 51 B 相同频道模板（ICF 此段全 FF） | B |
| `0x0DD22..0x0DDED` | 204 B | 172 B | 28 B | 4 × 51 B 呼叫频道（144 / 430 MHz 的 `FM Call CH`、`DV Call CH`） | B |
| `0x0DDEE..0x0DDFF` | 18 B | 0 B | 0 B | 全 FF 对齐间隙 | B |
| `0x0DE00..0x0DFA3` | 420 B | 60 B | 271 B | 频道状态位图：前 3 × 125 B（每张 1,000 bit 对应 CH 000–999，实机 3 张均为 79 个 0 位、ICF 为 773/787/788 个 0 位）+ 末 45 B 扩展位图 | B / C |
| `0x0DFA4..0x0DFBF` | 28 B | 1 B | 0 B | 仅首字节 `0xF0` 非 FF，其余全 FF | C |
| `0x0DFC0..0x0E06F` | 176 B | 176 B | 0 B | 11 × 16 B 全空格填充区（候选名称槽） | C |
| `0x0E070..0x0E207` | 408 B | 0 B | 0 B | 实机与 ICF 均全 FF（宽度等于 8 × 51 B） | C |
| `0x0E208..0x0E23F` | 56 B | 0 B | 0 B | 实机与 ICF 均全 FF | C |
| `0x0E240..0x0E4FB` | 700 B | 650 B | 41 B | 25 × 28 B 程序扫描边界（P00–P24：4 B 起始 Hz + 4 B 终止 Hz + 4 B 标志 + 16 B 名称，如 `ALL`、`144MHz`、`430MHz`、`AirBand`） | B |
| `0x0E4FC..0x0E4FF` | 4 B | 1 B | 1 B | 仅首字节 `0xF0` 非 FF，后 3 B 全 FF | C |
| `0x0E500..0x10C0F` | 10,000 B | 7,939 B | 7,709 B | 500 × 20 B 广播频道槽（4 B 大端 Hz + 16 B 名称；实机占 397 槽、后 103 槽全 FF；ICF 占 483 槽、空 17 槽） | B |
| `0x10C10..0x10C4E` | 63 B | 63 B | 4 B | 广播频道管理/位图数据（63 B = 504 bit，对应 500 槽） | C |
| `0x10C4F..0x11676` | 2,600 B | 58 B | 923 B | 26 × 100 B 存储库（Memory Bank A–Z）分组数据 | B / C |
| `0x11677..0x11816` | 416 B | 416 B | 78 B | 26 × 16 B 存储库名称（CP932，ICF 含「信越」「関東」「東海」等） | B |
| `0x11817..0x1184A` | 52 B | 0 B | 0 B | 26 × 2 B 存储库附加字段（实机与 ICF 均全 FF） | C |
| `0x1184B..0x1187F` | 53 B | 0 B | 0 B | 全 FF 对齐间隙 | B |
| `0x11880..0x300C7` | 125,000 B | 123,836 B | 82,789 B | 2,500 × 50 B 中继台站记录（详见 §5.3） | A / B |
| `0x300C8..0x34523` | 17,500 B | 17,500 B | 12,922 B | 2,500 × 7 B 压缩网关呼号（7 位打包） | A / B |
| `0x34524..0x34843` | 800 B | 800 B | 93 B | 50 × 16 B 中继分组名称（CP932） | A / B |
| `0x34844..0x3488B` | 72 B | 72 B | 6 B | 6 × 12 B 本机呼号记录（My Callsign，克隆表 `0xFFE25870` 跳过） | A / B |
| `0x3488C..0x351EB` | 2,400 B | 2,400 B | 23 B | 300 × 8 B 目标呼号槽（Your Callsign，实机 300 槽均为模板 `CALLSIGN`） | A / B |
| `0x351EC..0x364AB` | 4,800 B | 4,800 B | 35 B | 300 × 16 B 呼号对应名称（实机全空格） | B |
| `0x364AC..0x38521` | 8,310 B | 6,082 B | 6,082 B | 运行期通话/接收历史区（ICF 全 FF；含 `0x364AC..0x364DD` 50 B 索引头、`0x364DE..0x371C1` 3,300 B 与 `0x371C2..0x383B9` 50 × 92 B 重复槽，末段含 256 B 全 FF） | C |
| `0x38522..0x38549` | 40 B | 24 B | 24 B | 历史区尾部附加字段（ICF 全 FF，与上段同属克隆表 `0xFFE25870` 第二段） | C |
| `0x3854A..0x385BF` | 118 B | 102 B | 0 B | 发射短消息区（TX Message：100 B 空格填充 + 2 B 状态 + 16 B FF，克隆表 `0xFFE25870` 跳过） | A / B |
| `0x385C0..0x3AD97` | 10,200 B | 4,156 B | 2,224 B | 300 × 34 B GPS 记忆（4 B 纬度 + 4 B 经度 + 10 B 分组/日期/海拔 + 16 B CP932 名称） | A / B |
| `0x3AD98..0x3AF3F` | 424 B | 416 B | 187 B | 26 × 16 B GPS 记忆分组名称（A–Z，CP932）+ 8 B 尾部 | B |
| `0x3AF40..0x3C2C7` | 5,000 B | 4,713 B | 2,478 B | 2,500 × 2 B 大端中继台站索引（实机 2,361 项有效、139 槽全 FF；开机镜像至 RAM） | A / B |
| `0x3C2C8..0x3C32B` | 100 B | 61 B | 42 B | 50 × 2 B 中继分组起始索引候选（实机 19 槽全 FF；开机镜像至 RAM） | A / B |
| `0x3C32C..0x3E4B2` | 8,583 B | 5,727 B | 1,397 B | 主系统设置与运行配置区（开机镜像至 RAM；含中继克隆段 `0x3C871..0x3C9A9` 313 B 2,500-bit 位图、跳过字节 `0x3CA90`、`0x3CAD6` `API52,DSTAR*` D-PRS 路径等） | A / B |
| `0x3E4B3..0x3E4BF` | 13 B | 0 B | 0 B | 全 FF 间隙 | B |
| `0x3E4C0..0x3E9A5` | 1,254 B | 1,200 B | 334 B | VFO 波段状态与 DV/DR 活动呼号区（起始为 Band A/B 各 9 × 18 B 波段 VFO 频率，后接 `CQCQCQ` / `REF000AL` 槽） | B / C |
| `0x3E9A6..0x3EA3F` | 154 B | 18 B | 0 B | 克隆尾区，末 16 B（`0x3EA30..0x3EA3F`）为 `IcomCloneFormat3` 签名，对应克隆终点 `0x3EA3F` | A / B |
| `0x3EA40..0x3F93F` | 3,840 B | 0 B | 0 B | 连续全 FF（位于 ICF 克隆区之外、校准区之前） | B |
| `0x3F940..0x3F9FF` | 192 B | 107 B | 107 B | 非克隆机内状态/出厂配置区（ICF 全 FF，含独立模式字节 `0x3F943`） | B / C |
| `0x3FA00..0x3FA7F` | 128 B | 128 B | 128 B | 校准前置标记（与 ROM `0xFFE03372` 起 128 B 完全一致） | A |
| `0x3FA80..0x3FDFB` | 892 B | 844 B | 844 B | 原厂射频/外设校准表（`0x37C` B，187 项，详见 §5.4） | A |
| `0x3FDFC..0x3FE7F` | 132 B | 0 B | 0 B | 全 FF 间隙 | B |
| `0x3FE80..0x3FEFF` | 128 B | 128 B | 128 B | 原厂初始化数据（ICF 全 FF，尾部 96 B 为空格） | B / C |
| `0x3FF00..0x3FF1F` | 32 B | 32 B | 32 B | 设备标识区（ICF 全 FF，前 14 B 为 ASCII 机型/序列号格式，不公开明文） | B / C |
| `0x3FF20..0x3FFFF` | 224 B | 0 B | 0 B | 全 FF 尾部 | B |

### 5.2 EEPROM 与运行时 RAM 地址映射（A 级）

[probe_dump_layout.py](../../tools/analysis/probe_dump_layout.py) 使用实机 `Dump/EEPROM.BIN` 与日版 ICF 夹具分别执行原厂 1.27 冷启动，均在启动阶段观测到 `0xFFF01A80` 发起的连续 **428 次**读取（每次 32 B，末次 19 B），合计 **13,683 B**：

```text
EEPROM  0x3AF40..0x3E4B2   (13,683 B：中继索引 + 分组索引 + 主系统设置区)
              ↓
RAM     0x3BBD4..0x3F146
```

换算关系：

```text
RAM 地址 = EEPROM 地址 + 0xC94
```

该映射覆盖全部主系统设置区，后续核对配置字节时须区分 EEPROM 逻辑偏移与 RAM 运行地址，不能混用。**真机 RAM 核验**：将 `Dump2/EEPROM.BIN` `0x3AF40..0x3E4B2`（13,683 B）与 `Dump2/RX_RAM.BIN` `0x3BBD4..0x3F146` 逐字节比对，差异为 **0 B**，在真机运行态直接闭环该映射。

**`Dump2/EEPROM.BIN` 相对 `Dump/` 变动核查**：两次实机转储仅相差 **113 B（313 bit）**，全部集中在主系统运行设置（`0x3C9F9..0x3CF11`，48 B）、VFO/DV/DR 活动状态（`0x3E4C1..0x3E9A5`，39 B）及非克隆机内状态区（`0x3F95F..0x3F981`，26 B）；全部频道表、广播表、2,500 条中继台站、射频校准表（`0x3FA00..0x3FDFB`）及设备标识区（`0x3FF00..0x3FF1F`）均为 **0 B 差异**。

### 5.3 频道、广播与台站记录解码

**常规频道表（`0x00000..0x0C935`）**。第 $i$ 槽从 `51 × i` 开始。前两个大端 32 位数为 Hz 频率与频差（首槽 145,000,000 / 600,000 Hz）；`+12..+27` 为 16 B 名称位。实机前 79 槽中 53 条在 100–199 MHz、26 条在 400–499 MHz。第 78 槽（`0xF8A` 起）末 16 B 已为 FF，故连续全 FF 延伸至 `0xC935`（47,497 B），但完整空槽自 `0xFBD` 起共 931 槽，不能将整段当作独立空闲分区。紧随的 100 个 51 B 模板前 8 B 为零、名称全空格、末 16 B 全 FF。

**广播表（`0x0E500..0x10C0F`）**。共 500 个 20 B 槽（大端 32 位 Hz + 16 B 名称）。实机前 397 槽非全 FF，其中槽 29–31 为零频率加空格，其余 394 条分布在 76.1–107.9 MHz（175 种频率，70/80/90/100 MHz 区间依次有 65、244、70、15 条），390 槽有名称；后 103 槽全 FF。ICF 占 483 槽（最高 94.9 MHz）、空 17 槽。

**台站记录（`0x11880..0x300C7`）**。以零起始槽号 $i$ 计算 `p = 0x11880 + 50 × i`，连续 2,500 条方向字符均落在同一位置：

| 相对 `p` | 解释与验证 |
| --- | --- |
| `+0..2` | 大端 24 位，高两位仅见 `00`（1,986 条）和 `11`（514 条）。低 22 位分别按 5,000 / 6,250 Hz 换算，得 100 / 400 / 1,200 MHz 区间各 413 / 1,966 / 35 条，另 86 条为零（6,250 Hz 倍率仍需交叉核实） |
| `+3..8` | 候选频差、索引与模式位。`+5..6` 有 509 条为 `FFFF`，不能直接作为有效性判断 |
| `+9..15` | 7 B 按最高位先行拆成 8 个 7 位字符，尾部保留模块字母 |
| `+16..31`、`+32..39` | 16 B 台站名与 8 B 地区短名（CP932，右侧空格填充），实机 2,417 条台站名非空 |
| `+40..43`、`+44..47` | 纬度与经度（度、大端 2 B 千分之一分、方向字符）。全部 2,500 条满足 `度 <= 90/180`、`分 < 60,000`；2,409 条至少一个坐标非零 |
| `+48..49` | 候选 UTC 分钟偏移（有符号大端），常见 +540（703 条）、+60（621 条）、−300（396 条）、−360（201 条） |

- **抽样验算**：槽 0 的 `01 56 36`（87,606 × 5,000 = 438.030 MHz）与名称频率一致；槽 427 的 `95 41 8D 99 35 50 41` 解为 `JP1YIU A`，名称“浜町430”、地区“東京都”，坐标 `23 A0 EF 4E 8B B9 6B 45` 得北纬 35°41.199′、东经 139°47.467′，末尾 `02 1C` 为 +540。方向组合 NE/NW/SE/SW 依次为 1,477 / 942 / 51 / 30 条。
- **网关呼号与排序索引**：`0x300C8..0x34523` 使用相同 7 位打包编码（`40 81 02 04 08 10 20` 为 8 个空格），实机 2,109 个非空槽中 2,081 个以 `G` 结尾（ICF 为 1,772 / 1,771）。索引区 `0x3AF40..0x3C2C7` 共 2,500 槽：ICF 为 `0..2416` 递增序列加 83 个 `0xFFFF`；实机将 `2360`（`0x0938`）移至槽 5，形成 `0,1,2,3,4,2360,5,…,2359` 加 139 个 `0xFFFF`。两份台站表同槽逐条比较完全相同为 0 条，忽略顺序做多重集交集有 533 条共同记录。

### 5.4 原厂射频与外设校准表（`0x3FA00..0x3FDFB`，A 级）

#### 定位、两颗芯片交织与加载路径

| 对象 | 范围（含两端） | 用途 |
| --- | --- | --- |
| EEPROM 前置标记 | `0x3FA00..0x3FA7F` | 实机与 ROM `0xFFE03372` 起 128 B 完全相同，含 `DX3867`、`Chip1`、`Chip2` 文本 |
| EEPROM 表体 | `0x3FA80..0x3FDFB` | `0x37C`（892）B。与 ROM 默认表相比 229 B 不同，663 B 相同 |
| ROM 默认表 | `0xFFE38D18..0xFFE39093` | 失配初始化源，取 `component1` 原始数据序 |
| RAM 缓存 | `0x42810..0x42B8B` | 读入与调整项编辑目标 |
| RAM 工作表 | `0x41BF0..0x41F6B` | 运行时插值读取目标（`0x41B18 + 0xD8` 起 892 B） |

- **双片交织**：`0xFFF01A80` 读、`0xFFF019ED` 写（R1 逻辑地址、R2 缓冲、R3 长度），经 `0xFFF01951` 计算物理偏移 `P = ((L >> 1) & 0x1FFC0) | (L & 0x3F) | ((L & 0x40) << 11)`。按[仓库物理映射](../../emu/core/storage.py)，表体偶数页在 `IC31` `0x1FD40..0x1FEFF`（448 B），奇数页在 `IC32` `0x1FD40..0x1FEFB`（444 B）。
- **加载与复制**：`0xFFEB7CBE → 0xFFF07C99` 首次读取；`0xFFE6CB1B` 在标记校验后重读；`0xFFF00D43` 检测到 RAM `0x4F131.bit7` 置位后经 `0xFFF00D5D` `SMOVF` 同步至工作表。
- **单字节链路验证**：`0xFFF07932` 按 16 B 步长索引 ROM `0xFFE391E8`（187 项，序号上界 `0xBA`）。以第 154 项首指针 `0x42A80`（表内 `+0x270`）为例：`EEPROM 0x3FCF0 (IC32 0x1FE70) → 缓存 0x42A80 → 工作表 0x41E60 → 0xFFEFDD95 读取并 XOR 0x80`，在实机冷启动 tick 4321 命中 `0xFFEFDF57 → 0xFFEFDD7B` 与 `0xFFEFE00C → 0xFFEBF0BA` 插值。

#### 写回路径与备份要求

1. **整表初始化**：`0xFFE6CAD9 → 0xFFE6C7F8` 读 `0x3FA00` 起 128 B 与 ROM 标记比对；一致则重读表体，失配则经 `0xFFE6CAE0 → 0xFFF0791F → 0xFFF019ED` 用 ROM 默认表覆写 EEPROM。该比对不校验表体内容。
2. **按差异保存**：`0xFFE6AAE1` 与 `0xFFF08E3F` 调用 `0xFFE6CB3A`，以 16 B 为块（末块 12 B，`55 × 16 + 12 = 892 B`）逐字节比对缓存与 EEPROM，仅写回差异块。
3. **备份要求**：至少同时保留前置标记与表体，优先保留同机完整 `EEPROM.BIN`。日版 ICF 该段全 FF，无法还原实机的 229 个差异字节。

#### 冷启动对照（`probe_calibration.py`，1.27 原厂 ROM，6,500 ticks）

| 输入变化 | 表体 I/O（tick） | 工作表复制 | 系数原值 → R5 | 首次 `0xFFEFE00C` 时 `0x2416` 三个大端字 |
| --- | --- | ---: | --- | --- |
| 实机两份 BIN | 219、358 读 | 4255 | 80 → 0 | `0044 004C 0060` |
| 仅 Data Flash 换为全 FF | 同上 | 4255 | 80 → 0 | `0044 004C 0060` |
| 仅 EEPROM `0x3FC03` 加 1 | 同上 | 4255 | 80 → 0 | `0044 004D 0060` |
| 仅 EEPROM `0x3FCF0` 异或 1 | 同上 | 4255 | 81 → 1 | `0044 004C 0060` |
| 仅 EEPROM `0x3FA00` 异或 1 | 219 读，358 写默认表，376 重读 | 4256 | 80 → 0 | `003E 0043 0053` |

前四组结束时表体、缓存与工作表均与输入逐字节一致；第五组全部恢复为 ROM 默认表。五组 `rx-data` 读写计数均为 0，未命中 `0xFFECA29A`。

#### 229 个差异字节与 187 项电路语义

[187 项逐字段对照表](calibration-fields.md)列出全部调整项的地址、默认值、实机值与硬件通路。187 项中 104 项存在差异（102 主值 + 46 副值 + 4 附加采样 + 27 频点共 77 B = 229 B）；ROM 指针覆盖 590 B，未覆盖的 302 B 逐字节相同。

| EEPROM 地址（含两端） | 调整号 | 字段用途 | 不同字节 |
| --- | --- | --- | ---: |
| `0x3FA80..0x3FA81` | 0–1 | `REF1/2` 参考频率（55.95 / 57.6 MHz 晶振，实机 `129→126`、`124→125`） | 2 |
| `0x3FA82..0x3FAAD` | 2–25 | `ID`/`IP` 驱动级 `Q18` 与功放级 `Q22` 静流及电源采样 | 44 |
| `0x3FAAE..0x3FB35` | 26–49 | `PO` 发射功率、频点、供电电压采样与功放电流采样 `TXI-V` | 38 |
| `0x3FB36..0x3FB53` | 50–61 | `MFM`/`MDV`/`MDT`/`MCT`/`MDM`/`MET` 调制频偏 | 18 |
| `0x3FB54..0x3FBFB` | 62–78 | `BP` 接收灵敏度两级可调 BPF（主值前级 BPF1 → `DA1/DA3`，副值级间 BPF2 → `DA2/DA4`） | 68 |
| `0x3FBFC..0x3FC2B` | 79–94 | `SC0`/`SC3`/`SCF`/`S3` S 表刻度与参考频率 | 30 |
| `0x3FC2C..0x3FC9F` | 95–103 | `WSQ`/`NSQL` 静噪门限 | 27 |
| `0x3FCA0..0x3FCA7` | 121–123、104–108 | `NOFF`、`PT`/`PT2`/`PT3` 过温保护、`PIV`/`PIU` 过流裕量（仅末两项不同） | 2 |
| `0x3FCA8..0x3FDFB` | 109–120、124–186 及间隙 | 扩频功率/温补/频补、VOX、LMX2571 PLL、AK2365AM AGC、BQ25703A 最低系统电压与静噪滞回（340 B 全部相同） | 0 |

- **27 个频点偏移成因**：对照《ID-52A/E Service Manual》（[在线镜像](https://device.report/m/fd5717f58ddc7ca802bb9ae1758fb05a54fd27cdf84d082fe669f8751e75937f)）§4-4、§4-5，ROM 预设与标准校准频点一致；实机 `MFM`/`MDV` 4 项统一 `+40 kHz`，接收侧 22 项统一 `+180 kHz`，贴近 375 MHz 段上沿的第 78 项改为 `−180 kHz`（`374.800 MHz`），系产线自动校准工装避开杂散频点写入的实际频点，并非晶振频偏。
- **关键硬件通路摘要**：
  - `IC7`（`BH2226FV`，`0xFFF0719D`）：`DA1..DA4` 收发复用（发：`Q18`/`Q22` 静流偏置与 APC 功率基准；收：A/B 支路两级 BPF 调谐），`DA5`/`DA6` 控制 `REF1C`/`REF2C`，`DA7`/`DA8` 切换 VHF/UHF 发射通路。
  - `TXI-V` 功放电流采样（`0x3FB28..0x3FB2B`）：经 `0.1 Ω × 3` 并联与 `IC301 (INA180A1IDBVR)` 折合 `≈ 19.34 mA/LSB`，实机 `PO7` High（5 W）记录 `79 / 75 / 90 / 90` 对应约 1.53 / 1.45 / 1.74 A；保存 `PO7` Low2 时 `0xFFF08DE8..0xFFF08E23` 同步复制至 `PIV`/`PIU`（`78`/`29`）。
  - 组 13–23 下游消费者：`PT`/`PT2`/`PT3`（`IC2.PA1 TTEMP` 三级过温降功/禁发）、`PIV`/`PIU`（过流回退 `DA3`）、`PP*`/`DT*`/`VO*`/`VB*`/`NOFF`/`TL..TH`/`ST*`/`NT*`/`SF*`/`NF*`（各类补偿与 VOX 曲线）、`PFL..RXOP`（`IC206/IC205 LMX2571` PLL）、`AGG1`/`AGG2`（`IC101/IC102 AK2365AM` 中频 AGC）、`MSVR`/`MSVT`/`MSVD`（`IC311 BQ25703A` I²C `0xD6` 寄存器 `0x0C` 最低系统电压，接收/发射/待机约 5.63 / 8.19 / 5.63 V）、`SQL`（静噪关闭滞回）。

## 6. 片内 Data Flash（`DATAFLSH.BIN`，64 KiB）

按 4 KiB 分组统计，16 组非 `0xFF` 字节均落在 2,219–2,322 B，`0x00` 字节落在 1,602–1,708 B。将全片重排为 1,024 × 64 B 行，呈现与硬件 64 B 擦除边界同步的 `FF / 00 / FF` 周期（总偏离 10,772 / 524,288 位，97.95% 吻合模板）：

| 行内偏移 | 模板 | 相同字节 / 总字节 | 偏离位数 / 总位数 |
| --- | --- | ---: | ---: |
| `0x00..0x0F` | `0xFF` | 14,766 / 16,384 | 1,961 / 131,072 |
| `0x10..0x2F` | `0x00` | 26,537 / 32,768 | 6,917 / 262,144 |
| `0x30..0x3F` | `0xFF` | 14,789 / 16,384 | 1,894 / 131,072 |

错开 32 B 比较有 502,939 / 524,032 位不同（95.97%），错开 64 B 降至 21,039 / 523,776（4.02%）；1,024 行含 1,022 种不同内容，四个 16 KiB 切片偏离位数依次为 2,639 / 2,680 / 2,797 / 2,656，排除简单重复拷贝。

- **硬件规范与驱动核查（A 级）**：[瑞萨 RX64M/RX71M Flash 手册](https://www.renesas.com/en/document/mah/rx64m-group-rx71m-group-flash-memory-users-manual-hardware-interface-rev121)第 4.5 节与第 6.3.14 节明确规定 Data Flash 擦除单位为 64 B，**擦除后未编程单元普通读值未定义，判空必须使用 Blank Check 命令**。原厂 1.27 的 FACI 底层库（`0xFFECA29A` 切换 `FENTRYR`、`0xFFEC9DA6/DA2` 参数检查、`0xFFECA359` 擦除循环、`0xFFECA45C` 编程循环）虽支持 Data Flash 地址段，但公开跳板的直接上层调用（`0xFFEADA2B`）仅指向低区 Code Flash（`0xFFC00000`）升级路径，未发现写 Data Flash 的原厂业务调用。
- **五次实机普通读取交叉验证（`Dump/` 至 `Dump2/` v1.3.2）**：五次独立实机转储在未发生任何 Data Flash 写操作的情况下均互不相同——首次 `Dump/`（SHA-256 `877d58f4…`，非 FF 35,981 B）、二次 v1.2.0（`aaec7163…`，非 FF 36,021 B，较首次差 2,285 B / 2,469 bit）、三次 v1.3.0（`ef3947c9…`，非 FF 35,986 B，较首次差 2,291 B / 2,454 bit）、四次 v1.3.1（`e265a332…`，非 FF 35,930 B，较首次差 2,239 B / 2,419 bit）、五次最新 `Dump2/` v1.3.2（`0da3d54d…`，非 FF 36,050 B，相对 64 B `FF/00/FF` 模板偏离 10,980 / 524,288 位即 97.91% 吻合，含 1,021 种唯一行，较首次差 **2,264 B / 2,446 bit**，分布在 **811 / 1,024 行**）。
- **FACI Blank Check 全片空白实证闭环（A 级，v1.3.2）**：v1.3.0/v1.3.1 因缺少原厂 `0xFFECA193..0xFFECA1BE` 在拷贝 `FCU_FW` 后向 `0x007E0000` 发送的 **`0xB3`（Forced Stop）** 序列器复位，导致首条命令触发 `DF=03`（`FASTAT.CMDLK`）。v1.3.2 补齐 `FASTAT = 0` + `0xB3` Forced Stop + 等待 `FRDY` 及寄存器快照后，实机 `Dump2/DIAG.BIN`（`ver = 0x00010302`）取得干净通过结果：**`DF_RC = 0`、`NONBLANK = 0`、`BLK = 1024`、`FASTAT = 0x00`、`FSTATR = 0x00008000`（仅 `FRDY = 1`，零错误位）、`FENTRYR = 0x0080`、`FPCKAR = 0x003C`（60 MHz FCLK），128 B 位图 `0 / 1,024` 置位**，且未生成 `DF_DIAG.ERR`。至此 **64 KiB 片内 Data Flash（1,024 × 64 B）已 A 级实证全片物理空白**，普通读取时的 `FF/00/FF` 周期与跨次位翻转完全由擦除态浮栅亚稳态读出解释。

## 7. Option-Setting Memory（`OPT_MEM.BIN`，64 B）

`OPT_MEM.BIN` 对应 RX71M `0x00120040..0x0012007F`，全段仅 4 个 32 位字非 `0xFFFFFFFF`（B 级）：

| 虚拟地址 | 文件偏移 | 寄存器 | 实机值与语义 |
| --- | --- | --- | --- |
| `0x00120040..0x00120043` | `0x00..0x03` | `SPCC` | 小端字 `0xffffff1e`（字节序 `1e ff ff ff`）：在 Big Endian 下首字节 `0x1E` 启用 `RDPR`/`WRPR`/`SEPR`/`IDE` 全部 4 项串行编程保护与 ID 认证 |
| `0x00120050..0x0012005F` | `0x10..0x1F` | `OSIS`（16 B 认证 ID） | `<REDACTED — 认证数据明文已脱敏，请从本地未入库的 Dump/OPT_MEM.BIN 偏移 0x10..0x1F 读取>`（前 8 B 非 FF，后 8 B 为 `0xFF`） |
| `0x00120064..0x00120067` | `0x24..0x27` | `MDE` | 小端字 `0xf8ffffff`（大端 `0xFFFFFFF8`）：选择 Big Endian 端序 |
| 其余偏移 | — | `OFS0`/`OFS1` 等 | 全 `0xFF`（IWDT/WDT/LVD0/HOCO 默认关闭） |

## 8. 原厂 RX71M Bootloader 逻辑解析（`0xFFFFE000..0xFFFFFFFC`，A 级）

> 字节序说明：`CODE_HI.BIN` 中 `0x1FE000..0x1FFFFF` 为 RX 取指顺序，但固定向量表末尾复位向量 `0x1FFFFC` 按大端字序存储（`ff ff e2 81`，对应 `0xFFFFE281`）。

### 8.1 向量表与复位启动流程（`0xFFFFE281..0xFFFFE2F1`）

- `0xFFFFFFFC`（Reset Vector）：`0xFFFFE281`；`0xFFFFFB00..0xFFFFFEFF` 为 256 个互异大端中断向量，除向量 16（`0xFFFFE020..0xFFFFE02D` 保存寄存器调用 `0xFFFFEA17` 后 `RTE`）外，其余 255 项均直接 `RTE`。
- 复位启动步骤：
  1. 初始化控制寄存器：`ISP = 0x404`、`INTB = 0xFFFFFB00`、`EXTB = 0xFFFFFF00`、`FPSW = 0x100`。
  2. 调用 `0xFFFFE3BE` 初始化 `0x8C100` 基址下的 MPC/GPIO，读取 `0x0008C280.bit6` 存至 `0x0007D6B4`（非零时调用 `0xFFFFE864 → 0xFFFFE76F`）。
  3. 调用 `0xFFFFE2F3` 解锁 `PRCR = 0xA50B`，配置 PLL 与 `SCKCR = 0x20C32233`、`SCKCR2 = 0x0041`、`SCKCR3 = 0x0400` 后重新上锁。
  4. 清零并初始化 `0x404`、`0x40C`、`0x7D6B8`、`0x7D9E0` 等 RAM 工作区，设 `PSW = 0x00010000`，收尾外设配置。
  5. 调用 `0xFFFFE89F` 检查固件升级续传标记；正常返回后 `BSR.A 0xFFE00430` 跳转主固件。

### 8.2 升级标记检查与 RAM 自刷写器（`0xFFFFE89F` & `0xFFFFF3E0..0xFFFFF793`）

- **`0xFFFFE89F` 检查逻辑**：比较 `0xFFDFFFF0..0xFFDFFFFF`（低区末 16 B）是否全为 `0xFF`。全 `0xFF` 直接返回正常启动；否则将 ROM `0xFFFFF3E0..0xFFFFF793`（948 B）拷入 RAM `0x0007D300..0x0007D6B3`，装载 FACI 固件（`0xFEFFF000` 起 `0x1000` B 至 `0x007F8000`），并跳转 RAM 入口 `0x0007D348`（对应 ROM `0xFFFFF428`）续传。
- **`0xFFFFF493` 核心搬运循环**：源 `R7 = 0xFFC00000`、目的 `R8 = 0xFFE00000`。`R8 < 0xFFFF0000` 步长 `0x8000`（32 KiB），`R8 >= 0xFFFF0000` 切换为 `0x2000`（8 KiB）；逐块比对 `0xFFFFF463`，仅存在差异时擦除（`0xFFFFF522`）并编程（`0xFFFFF557`），期间翻转绿灯 `0x8C02F.bit5`。
- **循环与擦除边界**：`0xFFFFF4F8` 比较 `R8` 与 `0xFFE00000` 并在 `BGEU` 下继续直至 32 位回绕退出（62 × 32 KiB + 8 × 8 KiB，末块覆盖 `0xFFFFE000`）；`0xFFFFF529` 检查 `R1 + 0x400000 > 0x3FE000`，等号仍允许擦除启动块。全部一致后调用 `0xFFFFF522(0xFFDF8000)` 擦除低区末 32 KiB 清除升级标记，并写 `SWRR`（`0x000800C2 = 0xA501`）软复位。
- **双入口**：ROM `0xFFFFF3E0`（RAM `0x0007D300`）供主固件主动发起升级调用；ROM `0xFFFFF428`（RAM `0x0007D348`）供 Bootloader 掉电续传调用。

## 9. `Dump2/` 新增 FCU 固件与运行期 RAM 快照分析

### 9.1 片内 FCU 固件（`FCU_FW.BIN`，4 KiB，v1.3.2）

置位 `FCURAME = 0xC403` 后自 `0xFEFFF000..0xFEFFFFFF` 读出 4,096 B（SHA-256 `29811f19…`，v1.3.0/v1.3.1/v1.3.2 逐字节一致），共 1,645 B 非 `0xFF`，由两段有效数据组成：`0x000..0x667`（1,640 B 瑞萨片内 FCU 固件主体与跳转表）与末尾 `0xFF8..0xFFF`（8 B 尾部元数据 `00 00 01 9a 01 85 e2 02`），中间 `0x668..0xFF7` 全为 `0xFF`。

### 9.2 片内主 SRAM 快照（`RX_RAM.BIN`，512 KiB，v1.3.0）

`RX_RAM.BIN` 对应 RX71M `0x00000000..0x0007FFFF`（运行期非原子采样），在真机上直接实证了六处关键运行态内存布局（A 级）：

| RX 地址范围（含两端） | 大小 | 实机观测与核验结果 |
| --- | ---: | --- |
| `0x00B8DC..0x0374DB` | 179,200 B | LCD 帧缓冲（`320 × 280 × 2` 大端 RGB565），高频色值精确命中 `SD_DUMP.APP` 界面色板（`0x1082` 背景 74,346 px、`0x1928` 顶栏 4,158 px、`0xAD55`/`0x07E0`/`0xFFFF`） |
| `0x03BBD4..0x03F146` | 13,683 B | EEPROM 主系统设置与中继索引镜像，与 `Dump2/EEPROM.BIN` `0x3AF40..0x3E4B2` **0 B 差异** |
| `0x041BF0..0x041F6B` | 892 B | 射频校准运行工作表，与 `Dump2/EEPROM.BIN` `0x3FA80..0x3FDFB` **0 B 差异** |
| `0x042810..0x042B8B` | 892 B | 射频校准读入/编辑缓存，与 `Dump2/EEPROM.BIN` `0x3FA80..0x3FDFB` **0 B 差异** |
| `0x05FD40..0x063D3F` | 16,384 B | SD App Loader 运行 Arena，内含运行中的 `ID-52 STORAGE DUMP v1.3` 代码、只读字符串与 BSS；`0x066600` 残留 `ID52SD1` 文件头与 `SD_DUMP` 加载缓冲 |
| `0x07D300..0x07D6B3` | 948 B | Bootloader RAM 自刷写器，与 `CODE_HI.BIN` `0x1FF3E0..0x1FF793`（`0xFFFFF3E0`）**0 B 差异**，证实常规运行期该段仍完整保留在 RAM 尾部 |

### 9.3 片内 ECCRAM 快照（`ECCRAM.BIN`，32 KiB，v1.3.0）

`ECCRAM.BIN` 对应 RX71M `0x00FF8000..0x00FFFFFF`，按内容可明确划分为三段：

- **`0x00FF8000..0x00FF946F`（5,232 B，双副本结构）**：由 `0x00FF8000..0x00FF8A37` 与 `0x00FF8A38..0x00FF946F` 两份 **2,616 B（`0xA38`）逐字节完全相同（0 B 差异）** 的结构体组成，偏移 `+0x230` / `+0xC68` 存有采样当日日期字节 `1a 0c 16`（2026-12-22）。
- **`0x00FF9470..0x00FFA7BF`（4,944 B）**：除首字节 `0x00FF9470 = 0x21` 外全零。
- **`0x00FFA7C0..0x00FFFFFF`（22,592 B）**：近均匀分布的高熵字节（最大单字节频次 115 / 22,592），符合未初始化 SRAM 或高熵缓冲区特征。

### 9.4 外部 SRAM 快照（`EXT_SRAM.BIN`，2 MiB，v1.3.0）

`EXT_SRAM.BIN` 对应 `IC28` 外部 SRAM `0x07000000..0x071FFFFF`：

- **空闲与上电底噪**：全片约 42.6% 字节呈典型上电未初始化 SRAM 交替态（`0x55` 占 27.0%、`0xAA` 占 15.6%），`0x07120000..0x0715FFFF`（256 KiB）近似清零（`0x07120000..0x0713FFFF` 100% 为 `0x00`）。
- **运行期外设缓存**：`0x07088615` 存在 microSD FAT32 卷引导扇区缓存（`NO NAME    FAT32   `）；`0x070C53E1` 存有蓝牙设备名缓冲（`ICOM BT(ID-52E)`）。
- **固件升级残留**：`0x071FEAC0..0x071FEFCF` 残留原厂 Bootloader 版本标记 `DX3867 V0.10-000` 及紧随其后的完整 1,280 B 中断/固定向量表（与 `CODE_HI.BIN` `0x1FFB00..0x1FFFFF` 逐字节一致），实证固件升级/解包流程使用外部 SRAM 尾部区域。
