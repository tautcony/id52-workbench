# microSD 卡与 SDHI 控制器

对应模块：`emu/hardware/onchip/sdhi.py`（`SdhiController`、`SdCard`）、`emu/utils/fatfs.py`、`tools/analysis/sd_image.py`。

## 1. 实机情况

- **片内控制器**：RX71M `SDHI` 位于 `0x0008AC00..0x0008ADFF`，配合 `DMAC2`（`0x00082080`，ICU 向量 `44`/`122`）完成块读写。
- **关键寄存器与状态位**：
  - `SD_CMD`（`0x8AC00`）、`SD_ARG`（`0x8AC08`）、`SD_RSP`（`0x8AC18`，如 `CMD8` 整字比较 `0x000001AA`）。
  - `SD_INFO1`（`0x8AC38`）：`bit5` 表示插卡在位，`bit0` 表示命令完成。
  - `SD_INFO2`（`0x8AC3C`）：`bit13` 为就绪位，`RXRDY`/`TXRQ` 驱动数据搬运。
  - `BUF0`（`+0x60`）与 `DMA_MODE`（`+0x1B0`，写 `0x02` 启用 DMAC2 块搬运）。
- **文件系统与格式化边界**：支持 FAT16（`4,085..65,524` 簇）与 FAT32（`>= 65,525` 簇）。机内 `SD CARD → Format` 要求 LBA 0 带 `0x55AA` 签名；`<= 64 MiB` 会被格式化为不可挂载的 FAT12，`>= 128 MiB` 格式化为 FAT16 并正常挂载。

<a id="opening-picture"></a>

### 开机图与并行 NOR

确认选择 BMP 后，主控直接向并行 NOR `IC27`（`0x05000000`）发送 16-bit 解锁/扇区擦除（`0x05FE0000`、`0x05FC0000`）/缓冲编程命令（`25` / `1F` / `29`），写入自定义开机图及尾标 `ICOM INC 2020.07`。

## 2. 当前模拟

- **虚拟卡与介质**：`SdhiController` 集成 SD 2.0 SDHC 块寻址卡状态机与 DMAC2 搬运（在 `tick()` 边界推进 DMA，确保固件能先轮询到 `RXRDY`/`TXRQ`）。默认无卡；挂载原始整卡镜像（512 B 倍数且 `>= 512 KiB`）后，固件 `CMD24`/`CMD25` 写入会即时落盘写回镜像文件。
- **运行目录与网页访问**：运行目录模式下默认挂载目录内 `sd.img`，显式 `--sd` 优先级更高。网页端「存储 → SD 卡文件」提供独立 FAT16/FAT32 浏览器，支持目录查看、下载、8.3 短文件名上传与删除，并即时写回镜像。
- **镜像生成工具**：`tools/analysis/sd_image.py` 支持 `--fs {auto,fat16,fat32,unformatted}`（默认 `auto`、`--size-mb 128`），在构造与 CLI 层拦截不可用的格式/容量组合。
- **快照行为**：快照保存 SDHI 协议状态、传输缓冲与卡协议状态；**恢复快照不会撤销已写入宿主镜像文件的数据**，实验请使用副本。

## 3. 简化 / 未实现

- 不模拟 SD 命令应答延迟、电压切换、高速总线时钟切换、坏块管理与磨损均衡。
- 不模拟传输过程中的热拔插电气瞬态。
- 文件系统由原厂固件自行解析，网页端使用内置 FAT 工具直接读写同一镜像，不支持并发双端同时写操作。

## 4. 验证命令

```sh
# 生成 128 MiB 测试镜像
uv run --locked python -m tools.analysis.sd_image build/probes/127/sd-status/sd-128m.img --size-mb 128
# 运行 SDHI 与快照单测
uv run --locked --isolated --python pypy3.11 python -m unittest tests.emu.hardware.onchip.test_sdhi tests.emu.runtime.test_snapshot tests.emu.core.test_picture_nor
```
