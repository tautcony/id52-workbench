# ID-52 原厂存储布局与实机全存储转储分析

本文档记录当前实机全存储转储（`Dump2/`，13 份文件）与原厂 `52E127.dat`（`header_versions=['4.01', '3.02-E00', '3.61-000', '1.80', '3.31', '1.00', '1.00']`）、日版 ICF 夹具（`52_JPN_250909.icf` → `build/tests/fixtures/eeprom.bin`）的对照分析现状，覆盖各存储器原厂分区、完整空白擦除块、运行时映射、RAM 快照与关键数据语义。

## 1. 转储工具与证据口径

`SD_DUMP.APP` v1.4.0 支持按目标选择。默认 NVM 预设按固定顺序输出 10 项诊断与非易失目标（38,605,056 B）：`DIAG.BIN`（192 B）、`OPT_MEM.BIN`、`FCU_FW.BIN`（4 KiB）、`DATAFLSH.BIN`、`EEPROM.BIN`、`CODE_LO.BIN`、`CODE_HI.BIN`、`NOR_P0.BIN`、`NOR_P1.BIN`、`SPI_NOR.BIN`；可选附加 3 份运行期 RAM 采样（`RX_RAM.BIN` 512 KiB、`ECCRAM.BIN` 32 KiB、`EXT_SRAM.BIN` 2 MiB，非同一时刻原子快照）。

- **`DIAG.BIN`**：含 `ID52DIAG` 标识、采集程序版本（本文样本为 `0x00010302`）、`SPCC`、两页 NOR Autoselect ID、SPI JEDEC ID、Data Flash Blank Check 结果（`DF_RC`、`NONBLANK`、`BLK`、`FSTATR`/`FASTAT`/`FENTRYR`/`FPCKAR`）与 128 B 块位图。
- **`SPI_NOR.ERR`**：运行期 DSP 占用共享 SPI 总线超时时，程序自动删除不完整的 `SPI_NOR.BIN` 并写出可读诊断原因、`RC`、`OFF`、`JEDEC` 与状态码。

构建与运行命令：

```sh
uv run --locked python -m tools.apps.storage_dump
```

将 `build/sd_apps/SD_DUMP.APP` 放入测试卡 `ID-52/Apps/`，经 `SET → Others → Information → App Hub → SD App Loader` 启动。上下键选择目标，右键切换勾选，左键轮换 NVM、ALL 和 NONE，ENT 启动所选任务。输出位于 `C:\ID-52\Dump\`。诊断含敏感设备信息，分享前须检查并脱敏。

### 证据等级

| 等级 | 含义 | 判定依据 |
| --- | --- | --- |
| **A 级** | 固件代码或探针直接实证 | 原厂 1.27 反汇编指令链、硬件诊断命令或冷启动探针实测命中 |
| **B 级** | 原厂镜像与多版本/ICF 比对确认 | 原厂 `52E127.dat`、五版（1.22–1.27）`component4` 或日版 ICF 逐字节比对 |
| **C 级** | 单机结构统计与候选推导 | 记录步长、位图零位数、编码规则或自相关统计推导 |

### 关键结论

- **完整空白擦除块**：原厂 1.27 在 Code Flash 高区有 **432 KiB**（12 × 32 KiB + 6 × 8 KiB），在 NOR Page 0 Bank 1 有 **1,664 KiB**（13 × 128 KiB）；当前实机（`DX3867 V3.31.5b6`）剩余分别为 **336 KiB** 与 **1,280 KiB**（10 × 128 KiB）。完整空白块仅表示数据与擦除边界满足条件，不代表升级后能够永久保留。
- **副控辅助代码路径（A 级）**：`CODE_HI.BIN` 尾部 `0xFFFFD800..0xFFFFDB57`（856 B ARM Thumb-2 片段）由主控经 `0xFFE658DB → 0xFFE65603 → 0xFFE65AF6 → 0xFFE96EC3` 通过副控 GPIO 握手发送。
- **运行时 RAM 映射（A 级）**：`EEPROM 0x3AF40..0x3E4B2`（13,683 B）→ `RAM 0x3BBD4..0x3F146`（`RAM = EEPROM + 0xC94`）、射频校准工作表（`0x41BF0..0x41F6B`，892 B）、校准缓存（`0x42810..0x42B8B`，892 B）及 Bootloader RAM 自刷写器（`0x7D300..0x7D6B3`，948 B）均与实机 `RX_RAM.BIN` **0 B 差异**。
- **物理全空白实证（A 级）**：
  - `NOR_P1.BIN`（16 MiB）全 `0xFF`，Page 0/Page 1 Autoselect ID 均为 `009D 227E 2222 2201`（ISSI `IS29GL256`）。
  - 片内 Data Flash（64 KiB）经 FACI Blank Check 扫完全部 `1,024 × 64 B` 块全空（`DF_RC=0`、`NONBLANK=0`、`BLK=1024`、`FASTAT=0x00`、`FSTATR=0x00008000`、`FPCKAR=0x003C`、位图 `0 / 1,024`）。
- **`SPI_NOR.BIN` 不可直读（A 级）**：运行期 DSP 占线导致 `SPI JEDEC = FF FF FF`，读取在偏移 `0x0` 超时跳过并落盘 `SPI_NOR.ERR`。

### 复现与统计口径

```sh
uv run --locked python -m tools.analysis.prepare_fixtures
uv run --locked python -m tools.analysis.analyze_real_dump
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_dump_layout
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_calibration
uv run --locked python -m tools.analysis.calibration_fields | diff -u docs/evidence/calibration-fields.md -
```

[统计脚本](../../tools/analysis/analyze_real_dump.py)按左闭右开 `[start, end)` 输出区间，正文中的 `..` 均包含两端；EEPROM 按[逻辑地址](../hardware/storage.md)统计，不拆分两颗物理芯片。

## 2. 当前转储文件校验与空余空间总览

### 2.1 实机 13 份转储文件清单

| 文件名 | 大小 | 非 `0xFF` 字节（占比） | 非 `0x00` 字节 | SHA-256 |
| --- | ---: | ---: | ---: | --- |
| `DIAG.BIN` | 192 B | 186 B (96.9%) | 36 B | `840c7a3e0362bfe2dcc28da43162ecd3b2630057bcd2d1e853152f56fb4828b5` |
| `OPT_MEM.BIN` | 64 B | 10 B (15.6%) | 64 B | `73b96b0e2b6b1956f451d856b4d9b4b460410943bc2b7491f5db8accee414f18` |
| `FCU_FW.BIN` | 4,096 B | 1,645 B (40.2%) | 4,068 B | `29811f19ac277a147f04c6aeb1eb41543da37876146200a4a83458bb0e63b676` |
| `DATAFLSH.BIN` | 65,536 B | 36,050 B (55.0%) | 39,079 B | `0da3d54dcc0ef0bfaeb7a0498a6c18fd9620bd86300d6c29b92e21d0b0ddb3eb` |
| `EEPROM.BIN` | 262,144 B | 190,178 B (72.5%) | 251,929 B | `39a99c318d058f02db2ff84c72d2f7e34796e7d419d2605e66c7a417ed1d9849` |
| `CODE_LO.BIN` | 2,097,152 B | 1,644,355 B (78.4%) | 1,905,904 B | `255c2ec997267cd4b119485c1147a4bf5a3ef1798df701e7905f95f64dce4f8b` |
| `CODE_HI.BIN` | 2,097,152 B | 1,651,721 B (78.8%) | 1,905,636 B | `328156ac21fbf8184d1d745881476cbb0d27a045ea7292ba4a8b9b1c3dd7c953` |
| `NOR_P0.BIN` | 16,777,216 B | 11,403,349 B (68.0%) | 14,133,208 B | `ec8f51eba06059d027edeb322d6afb49262167af090fd26a69a97f1f2abffb6c` |
| `NOR_P1.BIN` | 16,777,216 B | 0 B (0.0%) | 16,777,216 B | `dffab0dd410657cb30c7b2fd7f2586a4792e8472e58882b3532581f8111a646d` |
| `SPI_NOR.ERR` | 128 B | 128 B (100.0%) | 128 B | `6cdabd1af65e585cd41a0a28c8fc4e824de9963b093041ec1a50c9abf623450d` |
| `RX_RAM.BIN` | 524,288 B | 497,324 B (94.9%) | 400,873 B | `0f91f63e1746c46e7e5f43bb6796670b5d8a520958ece008196fa426008a3504` |
| `ECCRAM.BIN` | 32,768 B | 32,666 B (99.7%) | 22,631 B | `86d92c40e0282700d75006cda8a9e1f7019881a82e7a42f435c1e99dd4fd5f98` |
| `EXT_SRAM.BIN` | 2,097,152 B | 1,899,104 B (90.6%) | 1,719,771 B | `2a44ac3cc73d48225ec2791372c00319895557cccd78101d082cd32b16ad28d7` |

总大小：40,735,104 B（38.85 MiB，不含被跳过删除的 512 KiB `SPI_NOR.BIN`）。

### 2.2 各存储器空余空间总表

| 存储器 | 容量 | 擦除/写入粒度 | 原生用途 | 原厂 1.27 完整空白块 | 当前实机完整空白块 | 证据等级 |
| --- | ---: | --- | --- | ---: | ---: | --- |
| Code Flash 高区 | 2 MiB | 32 KiB / 末 64 KiB 为 8 KiB | 主固件、常量、副控载荷、Bootloader | **432 KiB** | **336 KiB** | A / B |
| Code Flash 低区 | 2 MiB | 32 KiB | 固件升级暂存区 | — | 升级流程占用 | A / B |
| Data Flash | 64 KiB | 64 B 擦 / 4 B 写 | 未发现原厂业务读写 | — | **64 KiB**（1,024 × 64 B，Blank Check 全空） | A |
| NOR Page 0 Bank 0 | 128 KiB | 128 KiB 扇区 | 界面及频率字形 | 0 | 0 | B |
| NOR Page 0 Bank 1 | 14.875 MiB | 128 KiB 扇区 | 图像、字库、菜单资源 | **1,664 KiB** | **1,280 KiB** | B |
| NOR Page 0 Bank 2 | 640 KiB | 128 KiB 扇区 | ADPCM 语音 | 0 | 0 | B |
| NOR Page 0 Bank 3 | 128 KiB | 128 KiB 扇区 | 仅末尾 16 B 版本标记 | 0 | 0 | B |
| NOR Page 0 尾部 | 256 KiB | 128 KiB 扇区 | 用户开机图（更换时整区擦除） | 原厂全 FF（256 KiB） | 已使用（剩 82,928 B 尾部 FF） | A / B |
| NOR Page 1 | 16 MiB | 128 KiB 扇区 | 尚未发现原厂用途 | — | **16 MiB**（全 FF，Autoselect ID 实证） | A |
| SPI NOR | 512 KiB | 4 KiB / 64 KiB | DSP 引导及固件（`component3` 占低 256 KiB） | 见注 | 运行期 DSP 占线不可读 | A / B |
| EEPROM | 256 KiB | 字节写（64 B 页交织） | 频道、台站、设置、校准、设备标识 | — | 大量空槽 + 3,840 B 连续全 FF | A / B / C |
| Option Memory | 64 B | 芯片配置区 | 端序、串行保护与认证 ID | 不适用 | 不适用 | B |

> 注：原厂 1.27 `component3.bin`（256 KiB）在 `0x01440..0x0FFFF`（60,352 B）与 `0x3A64C..0x3FFED`（22,946 B）存在连续全 FF，但运行期 `IC20` 被 DSP 占用，需离线或复位窗口读取验证。

## 3. 片内 Code Flash（`CODE_HI.BIN` 与 `CODE_LO.BIN`）

### 3.1 高区布局与分区表

```text
Code Flash 高区 (2 MiB, VA 0xFFE00000..0xFFFFFFFF, 文件偏移 0x000000..0x1FFFFF)
[头/向量 0x0000..0x042F | 主固件与常量 0x000430..0x18FDCB | 原厂连续空白 0x18FDCC..0x1FD7FF (449,076 B) | 副控载荷 2 KiB | Bootloader 8 KiB]
                                                           |<- 32 KiB 整块: 0x190000..0x1EFFFF (384 KiB) ->|<- 8 KiB 整块: 0x1F0000..0x1FBFFF (48 KiB) ->|
```

| 文件偏移（含两端） | RX 虚拟地址 | 大小 | 原厂 1.27 非 FF | 原生用途 | 证据等级 |
| --- | --- | ---: | ---: | --- | --- |
| `0x000000..0x00002F` | `0xFFE00000..0xFFE0002F` | 48 B | 45 B | 固件头与入口区 | B |
| `0x000030..0x00042F` | `0xFFE00030..0xFFE0042F` | 1,024 B | 763 B | 主固件 256 项中断向量表（232 项指向默认入口 `0xFFEA0F23`） | B |
| `0x000430..0x18FDCB` | `0xFFE00430..0xFFF8FDCB` | 1,636,764 B | 1,596,749 B | 主固件代码与只读常量（当前实机相对原厂 1.27 差 18,539 B） | B |
| `0x18FDCC..0x1FD7FF` | `0xFFF8FDCC..0xFFFFD7FF` | 449,076 B | 0 B | 原厂连续全 FF 空白区（当前实机占 46,800 B，余 336 KiB 整块空白） | B |
| `0x1FD800..0x1FDFFF` | `0xFFFFD800..0xFFFFDFFF` | 2,048 B | 818 B | STM32 副控 ARM Thumb-2 辅助载荷（`0x1FD800..0x1FDB57`，856 B）与尾部 FF | A / B |
| `0x1FE000..0x1FFAFF` | `0xFFFFE000..0xFFFFFAFF` | 6,912 B | 6,014 B | 原厂 Bootloader 代码与 RAM 自刷写器 | A / B |
| `0x1FFB00..0x1FFFFF` | `0xFFFFFB00..0xFFFFFFFF` | 1,280 B | 534 B | Bootloader 256 项中断向量表与固定向量表（含 `0xFFFFFFFC` 复位向量） | A / B |

### 3.2 高区完整空白块与低区特征

| 镜像 | 偏移范围（含两端） | 大小 | 擦除块结构与说明 |
| --- | --- | ---: | --- |
| 原厂 1.27 连续全 FF | `0x18FDCC..0x1FD7FF` | 449,076 B | 连续空白总跨度（含两端非对齐余量） |
| 原厂 1.27 完整空白块 | `0x190000..0x1EFFFF` | 384 KiB | 12 个完整 32 KiB 擦除块 |
| 原厂 1.27 完整空白块 | `0x1F0000..0x1FBFFF` | 48 KiB | 6 个完整 8 KiB 擦除块（五版 1.22–1.27 均全 FF） |
| 当前实机完整空白块 | `0x1A0000..0x1A7FFF` | 32 KiB | 1 个完整 32 KiB 擦除块 |
| 当前实机完整空白块 | `0x1B0000..0x1EFFFF` | 256 KiB | 8 个完整 32 KiB 擦除块 |
| 当前实机完整空白块 | `0x1F0000..0x1FBFFF` | 48 KiB | 6 个完整 8 KiB 擦除块 |

- **最后两个 8 KiB 块须保留**：`0x1FC000..0x1FDFFF`（尾部含副控辅助代码）与 `0x1FE000..0x1FFFFF`（原厂 Bootloader）与原厂 1.27 逐字节一致。
- **低区（`CODE_LO.BIN`）**：`0x000000..0x1FD7FF` 与 `CODE_HI.BIN` 完全一致，末 10,240 B（`0x1FD800..0x1FFFFF`）全 FF，符合原厂升级完成后擦除 `0xFFDF8000` 清除升级标记且不复制尾段的行为。

### 3.3 副控辅助代码（`0xFFFFD800`）传输路径（A 级）

`CODE_HI.BIN` `0x1FD800..0x1FDB57`（跨度 `0x358 = 856 B`，818 B 非 FF）为 ARM Thumb-2 小端指令（起始 `fd 02 00 20` 后接 `f1 b5` = `PUSH {r0, r4-r7, lr}`、`82 b0` = `SUB sp, #8`），字面量池含 STM32 外设与 SRAM 地址（`0x40022004`、`0x40013000`、`0x20000889`）。

```text
0xFFE658DB   MOV.W #0x358, 38[R0]      设置传输长度 0x358（856 B）
0xFFE658E5   MOV.L #0x358, R10         载入总字节数上限
0xFFE65603   MOV.L #0xFFFFD800, R1     加载源地址 0xFFFFD800
0xFFE65624   MOV.B [R9], 27[R0]        逐字节读取载荷数据
0xFFE65AF6   BSR.W 0xFFE65AF6          批量发送函数（循环调用 0xFFE96EC3）
0xFFE96EC3   BSR.A 0xFFE96EC3          通过副控 GPIO 握手发送单字节
```

## 4. 外部并行 NOR Flash（`NOR_P0.BIN` 与 `NOR_P1.BIN`）

### 4.1 `NOR_P0.BIN`（Page 0，16 MiB）完整分区表

```text
NOR Page 0 (16 MiB, VA 0x05000000..0x05FFFFFF, 128 × 128 KiB 扇区)
[Bank 0: 128 KiB | Bank 1 资源 0x020000..0xD3808B | 原厂 Bank 1 空白 0xD3808C..0xEFFFEF (1,867,620 B) | Bank 2 语音: 640 KiB | Bank 3: 128 KiB | 尾部开机图: 256 KiB]
                                                   |<- 13 × 128 KiB 整扇区: 0xD40000..0xEDFFFF (1,664 KiB) ->|
```

| 文件偏移（含两端） | 所属分区 | 大小 | 原厂非 FF | 内容说明 | 证据等级 |
| --- | --- | ---: | ---: | --- | --- |
| `0x000000..0x003CD7` | Bank 0 | 15,576 B | 13,604 B | 界面及频率字形数据 | B |
| `0x003CD8..0x01FFEF` | Bank 0 | 115,480 B | 0 B | Bank 0 尾部空白（未满 128 KiB 整扇区） | B |
| `0x01FFF0..0x01FFFF` | Bank 0 | 16 B | 16 B | Bank 0 版本标记 | B |
| `0x020000..0x34059B` | Bank 1 | 3,278,236 B | 2,357,145 B | 图像与菜单资源段 1 | B |
| `0x34059C..0xCCD292` | Bank 1 | 10,013,943 B | 7,626,780 B | 图像与字库资源段 2 | B |
| `0xCCD293..0xCCD5C3` | Bank 1 | 817 B | 814 B | 资源索引过渡段 | B |
| `0xCCD5C4..0xD3676B` | Bank 1 | 430,504 B | 430,284 B | 菜单与字库资源段 3 | B |
| `0xD3676C..0xD3808B` | Bank 1 | 6,432 B | 6,429 B | Bank 1 末尾资源段 | B |
| `0xD3808C..0xEFFFEF` | Bank 1 | 1,867,620 B | 0 B | 原厂 Bank 1 尾部连续全 FF（实机 `DX3867 V3.31.5b6` 占用部分区域） | B |
| `0xEFFFF0..0xEFFFFF` | Bank 1 | 16 B | 16 B | Bank 1 版本标记（原厂 `DX3867 V3.31    `） | A / B |
| `0xF00000..0xF8A5AD` | Bank 2 | 566,702 B | 566,445 B | ADPCM 语音数据 | B |
| `0xF8A5AE..0xF9FFEF` | Bank 2 | 88,642 B | 0 B | 语音区尾部空白（未满 128 KiB 整扇区） | B |
| `0xF9FFF0..0xF9FFFF` | Bank 2 | 16 B | 16 B | Bank 2 版本标记 | B |
| `0xFA0000..0xFBFFEF` | Bank 3 | 131,056 B | 0 B | 原厂 1.22–1.27 五版及实机均全 FF | B |
| `0xFBFFF0..0xFBFFFF` | Bank 3 | 16 B | 16 B | Bank 3 版本标记（`DX3867 V1.00    `） | B |
| `0xFC0000..0xFEBBFF` | 尾部开机图 | 179,200 B | 0 B | 用户开机图（`320 × 280 × 2` 大端 RGB565） | A / B |
| `0xFEBC00..0xFFFFEF` | 尾部开机图 | 82,928 B | 0 B | 开机图剩余空间，更换开机图时整区擦除 | A / B |
| `0xFFFFF0..0xFFFFFF` | 尾部开机图 | 16 B | 0 B | 实机尾部标记 `ICOM INC 2020.07`（匹配 `component1` `0x53CF5..0x53D04`） | B |

当前实机 `NOR_P0.BIN` 相对原厂 `component4.bin` 总差异为 476,994 B。

### 4.2 NOR Page 0 完整空白扇区与 Bank 3 / 开机图

| 镜像 | 偏移范围（含两端） | 大小 | 说明 |
| --- | --- | ---: | --- |
| 原厂 1.27 Bank 1 完整空白扇区 | `0xD40000..0xEDFFFF` | 1,664 KiB | 13 个完整 128 KiB 擦除扇区 |
| 当前实机 Bank 1 完整空白扇区 | `0xD80000..0xDBFFFF`、`0xDE0000..0xEDFFFF` | 256 + 1,024 KiB | 10 个完整 128 KiB 擦除扇区（合计 **1,280 KiB**） |
| Bank 0 / 2 / 3 尾部空白 | `0x003CD8..0x01FFEF`、`0xF8A5AE..0xF9FFEF`、`0xFA0000..0xFBFFEF` | 115,480 / 88,642 / 131,056 B | 末尾 16 B 均存有版本标记，不含完整 128 KiB 空白扇区 |

- **Bank 3 五版核查（B 级）**：原厂 1.22–1.27 的 `0xFA0000..0xFBFFEF` 均全 `0xFF`，仅末 16 B 为 `DX3867 V1.00    `。
- **尾部开机图（`0xFC0000..0xFEBBFF`，A / B 级）**：长度 `0x2BC00 = 179,200 B`（`320 × 280 × 2` 大端 RGB565，冷启动在 `0xFFF2D0E2` 拷入显示缓冲 `0xB8DC`）。

### 4.3 `NOR_P1.BIN`（Page 1，16 MiB）与 `SPI_NOR.ERR`（`IC20` 总线竞争）

- **`NOR_P1.BIN`（A 级）**：16 MiB 全 `0xFF`。`DIAG.BIN` 对 Page 0 与 Page 1 执行 CFI/Autoselect 均返回 `009D 227E 2222 2201`（ISSI **`IS29GL256`**，32 MiB），实证 `PG4=1` 切页有效且高 16 MiB 物理空白。
- **`SPI_NOR.ERR`（128 B，A 级）**：`DIAG.BIN` 读回 `SPI JEDEC = FF FF FF`（`st = 00`），`fn_spi_read`（`0xFFE8F452`）在偏移 `0x00000000` 因 `0x05`（RDSR）返回 `0xFF`（WIP=1）超时（`RC=00000001 OFF=00000000 JEDEC=FF FF FF ST=00 SD=04 DF=00`）。主控仅在冷启动 DSP 上电前（`0xFFEB80AC → 0xFFE8F565`）与升级 DSP 复位窗口（`0xFFEAD325 → 0xFFE8F60B`）访问 `IC20`；运行期需在 DSP 复位窗口或离线夹具读取。

## 5. 外部 I²C EEPROM（`EEPROM.BIN`，256 KiB）

### 5.1 完整逻辑地址分区表（`0x00000..0x3FFFF`）

原厂 1.27 ROM 在 `0xFFE25860..0xFFE258C0` 内置三张克隆/重置范围表：
- **全量克隆范围（`0xFFE25860`）**：`0x00000..0x3EA3F`（至 `IcomCloneFormat3` 签名结束）。
- **排除个人呼号与短消息（`0xFFE25870`）**：`0x00000..0x34843`、`0x3488C..0x38549`、`0x385C0..0x3CA8F`、`0x3CA91..0x3EA3F`（跳过 `0x34844..0x3488B` 本机呼号、`0x3854A..0x385BF` 发射短消息及 `0x3CA90`）。
- **仅中继列表（`0xFFE25898`）**：`0x11880..0x34843`、`0x3AF40..0x3C32B`、`0x3C871..0x3C9A9`。

| 逻辑地址（含两端） | 大小 | 实机非 FF | 相对 ICF 差异 | 结构与用途 | 证据等级 |
| --- | ---: | ---: | ---: | --- | --- |
| `0x00000..0x0C935` | 51,510 B | 3,997 B | 24,176 B | 1,010 × 51 B 常规频道槽（实机前 79 槽占用，后 931 完整槽全 FF；最长连续 FF `0x00FAD..0x0C935` = 47,497 B） | B |
| `0x0C936..0x0DD21` | 5,100 B | 3,500 B | 3,500 B | 100 × 51 B 相同频道模板（ICF 此段全 FF） | B |
| `0x0DD22..0x0DDED` | 204 B | 172 B | 28 B | 4 × 51 B 呼叫频道（144 / 430 MHz 的 `FM Call CH`、`DV Call CH`） | B |
| `0x0DDEE..0x0DDFF` | 18 B | 0 B | 0 B | 全 FF 对齐间隙 | B |
| `0x0DE00..0x0DFA3` | 420 B | 60 B | 271 B | 频道状态位图：前 3 × 125 B（每张 1,000 bit 对应 CH 000–999）+ 末 45 B 扩展位图 | B / C |
| `0x0DFA4..0x0DFBF` | 28 B | 1 B | 0 B | 仅首字节 `0xF0` 非 FF，其余全 FF | C |
| `0x0DFC0..0x0E06F` | 176 B | 176 B | 0 B | 11 × 16 B 全空格填充区（候选名称槽） | C |
| `0x0E070..0x0E207` | 408 B | 0 B | 0 B | 实机与 ICF 均全 FF（宽度等于 8 × 51 B） | C |
| `0x0E208..0x0E23F` | 56 B | 0 B | 0 B | 实机与 ICF 均全 FF | C |
| `0x0E240..0x0E4FB` | 700 B | 650 B | 41 B | 25 × 28 B 程序扫描边界（P00–P24：4 B 起始 Hz + 4 B 终止 Hz + 4 B 标志 + 16 B 名称） | B |
| `0x0E4FC..0x0E4FF` | 4 B | 1 B | 1 B | 仅首字节 `0xF0` 非 FF，后 3 B 全 FF | C |
| `0x0E500..0x10C0F` | 10,000 B | 7,939 B | 7,709 B | 500 × 20 B 广播频道槽（4 B 大端 Hz + 16 B 名称；实机占 397 槽、后 103 槽全 FF） | B |
| `0x10C10..0x10C4E` | 63 B | 63 B | 4 B | 广播频道管理/位图数据（63 B = 504 bit，对应 500 槽） | C |
| `0x10C4F..0x11676` | 2,600 B | 58 B | 923 B | 26 × 100 B 存储库（Memory Bank A–Z）分组数据 | B / C |
| `0x11677..0x11816` | 416 B | 416 B | 78 B | 26 × 16 B 存储库名称（CP932） | B |
| `0x11817..0x1184A` | 52 B | 0 B | 0 B | 26 × 2 B 存储库附加字段（全 FF） | C |
| `0x1184B..0x1187F` | 53 B | 0 B | 0 B | 全 FF 对齐间隙 | B |
| `0x11880..0x300C7` | 125,000 B | 123,836 B | 82,789 B | 2,500 × 50 B 中继台站记录（详见 §5.3） | A / B |
| `0x300C8..0x34523` | 17,500 B | 17,500 B | 12,922 B | 2,500 × 7 B 压缩网关呼号（7 位打包） | A / B |
| `0x34524..0x34843` | 800 B | 800 B | 93 B | 50 × 16 B 中继分组名称（CP932） | A / B |
| `0x34844..0x3488B` | 72 B | 72 B | 6 B | 6 × 12 B 本机呼号记录（My Callsign） | A / B |
| `0x3488C..0x351EB` | 2,400 B | 2,400 B | 23 B | 300 × 8 B 目标呼号槽（Your Callsign，模板 `CALLSIGN`） | A / B |
| `0x351EC..0x364AB` | 4,800 B | 4,800 B | 35 B | 300 × 16 B 呼号对应名称 | B |
| `0x364AC..0x38521` | 8,310 B | 6,082 B | 6,082 B | 运行期通话/接收历史区（ICF 全 FF） | C |
| `0x38522..0x38549` | 40 B | 24 B | 24 B | 历史区尾部附加字段（ICF 全 FF） | C |
| `0x3854A..0x385BF` | 118 B | 102 B | 0 B | 发射短消息区（TX Message：100 B 空格 + 2 B 状态 + 16 B FF） | A / B |
| `0x385C0..0x3AD97` | 10,200 B | 4,156 B | 2,224 B | 300 × 34 B GPS 记忆（4 B 纬度 + 4 B 经度 + 10 B 分组/日期/海拔 + 16 B CP932 名称） | A / B |
| `0x3AD98..0x3AF3F` | 424 B | 416 B | 187 B | 26 × 16 B GPS 记忆分组名称（A–Z，CP932）+ 8 B 尾部 | B |
| `0x3AF40..0x3C2C7` | 5,000 B | 4,713 B | 2,478 B | 2,500 × 2 B 大端中继台站索引（实机 2,361 项有效、139 槽全 FF；开机镜像至 RAM） | A / B |
| `0x3C2C8..0x3C32B` | 100 B | 61 B | 42 B | 50 × 2 B 中继分组起始索引候选（19 槽全 FF；开机镜像至 RAM） | A / B |
| `0x3C32C..0x3E4B2` | 8,583 B | 5,727 B | 1,397 B | 主系统设置与运行配置区（开机镜像至 RAM；含中继位图 `0x3C871..0x3C9A9`、D-PRS `0x3CAD6` `API52,DSTAR*`） | A / B |
| `0x3E4B3..0x3E4BF` | 13 B | 0 B | 0 B | 全 FF 间隙 | B |
| `0x3E4C0..0x3E9A5` | 1,254 B | 1,200 B | 334 B | VFO 波段状态与 DV/DR 活动呼号区（Band A/B 各 9 × 18 B 波段 VFO 频率 + `CQCQCQ` / `REF000AL`） | B / C |
| `0x3E9A6..0x3EA3F` | 154 B | 18 B | 0 B | 克隆尾区，末 16 B（`0x3EA30..0x3EA3F`）为 `IcomCloneFormat3` 签名 | A / B |
| `0x3EA40..0x3F93F` | 3,840 B | 0 B | 0 B | 连续全 FF（ICF 克隆区之外、校准区之前） | B |
| `0x3F940..0x3F9FF` | 192 B | 107 B | 107 B | 非克隆机内状态/出厂配置区（含模式字节 `0x3F943`） | B / C |
| `0x3FA00..0x3FA7F` | 128 B | 128 B | 128 B | 校准前置标记（与 ROM `0xFFE03372` 起 128 B 一致） | A |
| `0x3FA80..0x3FDFB` | 892 B | 844 B | 844 B | 原厂射频/外设校准表（`0x37C` B，187 项，详见 §5.4） | A |
| `0x3FDFC..0x3FE7F` | 132 B | 0 B | 0 B | 全 FF 间隙 | B |
| `0x3FE80..0x3FEFF` | 128 B | 128 B | 128 B | 原厂初始化数据（尾部 96 B 为空格） | B / C |
| `0x3FF00..0x3FF1F` | 32 B | 32 B | 32 B | 设备标识区（前 14 B 为 ASCII 机型/序列号格式，不公开明文） | B / C |
| `0x3FF20..0x3FFFF` | 224 B | 0 B | 0 B | 全 FF 尾部 | B |

### 5.2 EEPROM 与运行时 RAM 地址映射（A 级）

原厂 1.27 冷启动时 `0xFFF01A80` 连续读取 428 次（共 13,683 B）并镜像至 RAM：

```text
EEPROM  0x3AF40..0x3E4B2   (13,683 B：中继索引 + 分组索引 + 主系统设置区)
              ↓  RAM = EEPROM + 0xC94
RAM     0x3BBD4..0x3F146
```

与实机 `Dump2/RX_RAM.BIN` 对应区间逐字节比对为 **0 B 差异**。

### 5.3 频道、广播与台站记录解码

- **常规频道表（`0x00000..0x0C935`）**：51 B/槽。前两个大端 32 位为 Hz 频率与频差，`+12..+27` 为 16 B 名称。实机前 79 槽占用（53 条 VHF、26 条 UHF），完整空槽自 `0xFBD` 起共 931 槽。
- **广播表（`0x0E500..0x10C0F`）**：20 B/槽（大端 32 位 Hz + 16 B 名称）。实机前 397 槽非全 FF（394 条位于 76.1–107.9 MHz），后 103 槽全 FF。
- **台站记录（`0x11880..0x300C7`）**：50 B/槽（`p = 0x11880 + 50 × i`）：

| 相对 `p` | 编码与说明 |
| --- | --- |
| `+0..2` | 大端 24 位，高两位见 `00`（1,986 条）和 `11`（514 条）；低 22 位按 5,000 / 6,250 Hz 换算 |
| `+3..8` | 候选频差、索引与模式位 |
| `+9..15` | 7 B 按最高位先行拆成 8 个 7 位呼号字符 |
| `+16..31` / `+32..39` | 16 B 台站名与 8 B 地区短名（CP932，空格填充） |
| `+40..43` / `+44..47` | 纬度与经度（度、大端 2 B 千分之一分、方向字符） |
| `+48..49` | 候选 UTC 分钟偏移（有符号大端） |

网关呼号（`0x300C8..0x34523`）使用相同 7 位打包编码（实机 2,109 非空槽中 2,081 个以 `G` 结尾）。

### 5.4 原厂射频与外设校准表（`0x3FA00..0x3FDFB`，A 级）

| 对象 | 范围（含两端） | 用途 |
| --- | --- | --- |
| EEPROM 前置标记 | `0x3FA00..0x3FA7F` | 与 ROM `0xFFE03372` 起 128 B 一致，含 `DX3867`、`Chip1`、`Chip2` |
| EEPROM 表体 | `0x3FA80..0x3FDFB` | `0x37C`（892）B，与 ROM 默认表相比 229 B 不同、663 B 相同 |
| ROM 默认表 | `0xFFE38D18..0xFFE39093` | 标记失配时的初始化源 |
| RAM 缓存 | `0x42810..0x42B8B` | 读入与调整项编辑目标（与实机 `RX_RAM.BIN` 0 B 差异） |
| RAM 工作表 | `0x41BF0..0x41F6B` | 运行时插值读取目标（与实机 `RX_RAM.BIN` 0 B 差异） |

- **双片交织**：经 `0xFFF01951` 计算物理偏移，表体偶数页在 `IC31` `0x1FD40..0x1FEFF`（448 B），奇数页在 `IC32` `0x1FD40..0x1FEFB`（444 B）。
- **校验与写回**：`0xFFE6CAD9 → 0xFFE6C7F8` 仅比对前置 128 B 标记；一致则重读表体，失配则用 ROM 默认表覆写 EEPROM。保存时 `0xFFE6CB3A` 以 16 B 为块（末块 12 B）仅写回差异块。备份须至少同时保留前置标记与表体。
- **187 项字段分布**：104 项与 ROM 默认值不同（共 229 B），未覆盖的 302 B 逐字节相同；逐字段明细见 [calibration-fields.md](calibration-fields.md)。

| EEPROM 地址（含两端） | 调整号 | 字段用途 | 不同字节 |
| --- | --- | --- | ---: |
| `0x3FA80..0x3FA81` | 0–1 | `REF1/2` 参考频率（55.95 / 57.6 MHz 晶振，实机 `129→126`、`124→125`） | 2 |
| `0x3FA82..0x3FAAD` | 2–25 | `ID`/`IP` 驱动级 `Q18` 与功放级 `Q22` 静流及电源采样 | 44 |
| `0x3FAAE..0x3FB35` | 26–49 | `PO` 发射功率、频点、供电电压采样与功放电流采样 `TXI-V` | 38 |
| `0x3FB36..0x3FB53` | 50–61 | `MFM`/`MDV`/`MDT`/`MCT`/`MDM`/`MET` 调制频偏 | 18 |
| `0x3FB54..0x3FBFB` | 62–78 | `BP` 接收灵敏度两级可调 BPF（`DA1..DA4`） | 68 |
| `0x3FBFC..0x3FC2B` | 79–94 | `SC0`/`SC3`/`SCF`/`S3` S 表刻度与参考频率 | 30 |
| `0x3FC2C..0x3FC9F` | 95–103 | `WSQ`/`NSQL` 静噪门限 | 27 |
| `0x3FCA0..0x3FCA7` | 121–123、104–108 | `NOFF`、`PT`/`PT2`/`PT3` 过温保护、`PIV`/`PIU` 过流裕量 | 2 |
| `0x3FCA8..0x3FDFB` | 109–120、124–186 | 扩频功率/温补/频补、VOX、LMX2571 PLL、AK2365AM AGC、BQ25703A 最低系统电压与静噪滞回 | 0 |

## 6. 片内 Data Flash（`DATAFLSH.BIN`，64 KiB）

- **物理空白结论（A 级）**：实机 `DIAG.BIN` 通过 FACI 初始化（`FCURAME` 拷贝后执行 `FASTAT = 0` + `0xB3` Forced Stop 等待 `FRDY`）对全部 `1,024 × 64 B` 块执行硬件 Blank Check，结果为 **`DF_RC = 0`、`NONBLANK = 0`、`BLK = 1024`、`FASTAT = 0x00`、`FSTATR = 0x00008000`、`FENTRYR = 0x0080`、`FPCKAR = 0x003C`（60 MHz FCLK）、位图 `0 / 1,024`**。
- **普通读取特征**：未编程单元的普通读值呈与 64 B 硬件擦除边界同步的 `FF / 00 / FF` 周期（`0x00..0x0F` ≈ `FF`、`0x10..0x2F` ≈ `00`、`0x30..0x3F` ≈ `FF`，97.91% 吻合模板），属于[瑞萨 RX64M/RX71M Flash 手册](https://www.renesas.com/en/document/mah/rx64m-group-rx71m-group-flash-memory-users-manual-hardware-interface-rev121)所述的擦除态浮栅未定义读出，判空必须依赖 Blank Check。
- **原厂固件访问**：FACI 底层库支持 Data Flash 地址段，但原厂 1.27 未发现业务代码写入 Data Flash。

## 7. Option-Setting Memory（`OPT_MEM.BIN`，64 B）

对应 RX71M `0x00120040..0x0012007F`（B 级）：

| 虚拟地址 | 文件偏移 | 寄存器 | 实机值与语义 |
| --- | --- | --- | --- |
| `0x00120040..0x00120043` | `0x00..0x03` | `SPCC` | 小端字 `0xffffff1e`（大端首字节 `0x1E` 启用 `RDPR`/`WRPR`/`SEPR`/`IDE` 串行保护与 ID 认证） |
| `0x00120050..0x0012005F` | `0x10..0x1F` | `OSIS`（16 B 认证 ID） | `<REDACTED — 认证数据明文已脱敏>`（前 8 B 非 FF，后 8 B 为 `0xFF`） |
| `0x00120064..0x00120067` | `0x24..0x27` | `MDE` | 小端字 `0xf8ffffff`（选择 Big Endian 端序） |
| 其余偏移 | — | `OFS0`/`OFS1` 等 | 全 `0xFF`（IWDT/WDT/LVD0/HOCO 默认关闭） |

## 8. 原厂 RX71M Bootloader 逻辑（`0xFFFFE000..0xFFFFFFFC`，A 级）

- **向量表与复位**：复位向量 `0xFFFFFFFC` 为大端 `0xFFFFE281`；`0xFFFFFB00..0xFFFFFEFF` 为 256 项中断向量，仅向量 16 调用 `0xFFFFEA17`，其余直接 `RTE`。启动流程依次初始化 `ISP`/`INTB`/`EXTB`/`FPSW`、MPC/GPIO、PLL 与时钟、RAM 工作区，随后调用 `0xFFFFE89F` 检查升级续传标记，正常返回后跳往主固件 `0xFFE00430`。
- **升级续传与 RAM 自刷写器（`0xFFFFF3E0..0xFFFFF793`，948 B）**：`0xFFFFE89F` 检查 `0xFFDFFFF0..0xFFDFFFFF` 是否全 `0xFF`；否则拷入 RAM `0x0007D300..0x0007D6B3`、装载 FACI 固件（`0xFEFFF000` 起 `0x1000` B 至 `0x007F8000`）并跳转 `0x0007D348`。搬运循环源 `0xFFC00000`、目的 `0xFFE00000`（`0xFFFF0000` 前 32 KiB 步长，其后 8 KiB 步长，含末块 `0xFFFFE000`），仅擦写差异块，结束后擦除 `0xFFDF8000` 并写 `SWRR = 0xA501` 软复位。

## 9. 片内 FCU 固件与运行期 RAM 快照

### 9.1 片内 FCU 固件（`FCU_FW.BIN`，4 KiB）

置位 `FCURAME = 0xC403` 后自 `0xFEFFF000..0xFEFFFFFF` 读出 4,096 B（1,645 B 非 `0xFF`）：`0x000..0x667`（1,640 B 瑞萨 FCU 固件主体与跳转表）、末尾 `0xFF8..0xFFF`（8 B 元数据 `00 00 01 9a 01 85 e2 02`），中间 `0x668..0xFF7` 全 `0xFF`。

### 9.2 片内主 SRAM（`RX_RAM.BIN`，512 KiB）

对应 `0x00000000..0x0007FFFF`（运行期非原子采样，A 级）：

| RX 地址范围（含两端） | 大小 | 实机观测与核验结果 |
| --- | ---: | --- |
| `0x00B8DC..0x0374DB` | 179,200 B | LCD 帧缓冲（`320 × 280 × 2` 大端 RGB565） |
| `0x03BBD4..0x03F146` | 13,683 B | EEPROM 主系统设置与中继索引镜像，与 `EEPROM.BIN` `0x3AF40..0x3E4B2` **0 B 差异** |
| `0x041BF0..0x041F6B` | 892 B | 射频校准运行工作表，与 `EEPROM.BIN` `0x3FA80..0x3FDFB` **0 B 差异** |
| `0x042810..0x042B8B` | 892 B | 射频校准读入/编辑缓存，与 `EEPROM.BIN` `0x3FA80..0x3FDFB` **0 B 差异** |
| `0x05FD40..0x063D3F` | 16,384 B | 采样时运行中的 SD App Loader Arena（`SD_DUMP.APP` 代码、字符串与 BSS） |
| `0x07D300..0x07D6B3` | 948 B | Bootloader RAM 自刷写器，与 `CODE_HI.BIN` `0x1FF3E0..0x1FF793` **0 B 差异** |

### 9.3 片内 ECCRAM（`ECCRAM.BIN`，32 KiB）

对应 `0x00FF8000..0x00FFFFFF`：
- `0x00FF8000..0x00FF946F`（5,232 B）：两份完全相同的 `2,616 B`（`0xA38`）结构体副本（偏移 `+0x230`/`+0xC68` 存采样日期 `1a 0c 16`）。
- `0x00FF9470..0x00FFA7BF`（4,944 B）：除首字节 `0x00FF9470 = 0x21` 外全零。
- `0x00FFA7C0..0x00FFFFFF`（22,592 B）：未初始化高熵随机字节。

### 9.4 外部 SRAM（`EXT_SRAM.BIN`，2 MiB）

对应 `IC28` `0x07000000..0x071FFFFF`：
- 全片约 42.6% 为上电交替态底噪（`0x55` 27.0%、`0xAA` 15.6%）；`0x07120000..0x0713FFFF` 全零。
- 运行期缓存：`0x07088615` 含 microSD FAT32 卷引导扇区缓存，`0x070C53E1` 含蓝牙设备名缓冲（`ICOM BT(ID-52E)`）。
- 升级残留：`0x071FEAC0..0x071FEFCF` 残留原厂 Bootloader 标记 `DX3867 V0.10-000` 与 1,280 B 向量表。
