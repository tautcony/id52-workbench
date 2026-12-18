# ID-50 日本版 1.05 DAT

在根目录查看头部并解包（也支持只含一个 DAT 的 ZIP）：

```sh
uv run --locked id52 dat info 50J105.dat
uv run --locked id52 unpack 50J105.dat build/probes/50J105/unpack
uv run --locked id52 dat verify 50J105.dat
```

`id52 unpack` 输出 `component1.elf`、`component1.bin`、`component2.bin`、`component2_boot.json` 和 `manifest.json`；`id52 dat unpack` 仅提取裸组件与 `manifest.json`。请使用独立目录，避免混入其他机型的文件。清单中的 `header_hex`、每段的 `extra_hex` 和 `trailer_hex` 保留未解码的容器字段。SHA-256 用于比对，未验证原厂附加区的密码学签名。

复核样本时执行 `uv run --locked python -m tools.analysis.probe_id50`。只读原厂
`50J105.dat`（SHA-256 `6fdc9f7c3c0b2e972664d205fa97ffc5bd47ec2fb44e3321a06a9ea108f91956`），无需 EEPROM 或启动。仅验证此样本。

文件开头为 `44 33 88 99`。从 0x04 开始有两个 8 字节版本字段，从 0x14 开始有两对大端 uint32 长度。

|版本|流起点|存储长度|解码长度|初值|流后未解释区域长度|
|---|---|---|---|---|---|
|3.41（补四个空格）|0x24|0x14FB17|0x1F8000|0x46|0x100|
|3.01-000|0x14FC3B|0xD8E7|0x30000|0x7F|0x200|

最后另有 `49 7D`。两段各自按版本字段的字节和模 256 初始化，沿用
[ID-52 自反馈算法](../manual.md)，计数器起点改为 0x59。探针检查原压缩流回编码、
LZSS 精确消费和首次解码记录的 SHA-256。未验证附加区用途、重压缩或设备接受条件。

第一段含 `1.05-000`、`DX4389 V3.41` 与 `Smalight OS for RX600(BIG) Ver3.10`。按末端对齐 `0x100000000 - 0x1F8000`，基址为 `0xFFE08000`，复位向量 `0xFFFFE7E1`（RX 变长指令可奇地址对齐）。`id52 disasm --rom component1.bin 0xFFFFE7E1 0xFFFFE855` 解出标准 RX 启动序列（`MVTC #0x404, CR10`、`MVTC R14, CR12`、`BSR.A 0xFFE08430`）。Display 和 PTT Lock 的段内偏移为 `0x4D656` 和 `0x50781`。

第二段（196608 字节）为 TI C55x DSP `0x09AA` 引导镜像（`3.01-000`），与 ID-52 的 `component3.bin` 同格式，含两段引导头（`0x0000` 入口 `0x00f34e`、`0x10000` 入口 `0x00a8ac`）。

当前边界：ID-50 无 STM32 Sub-CPU 与 16 MiB 并行 NOR（`component4.bin`），且使用单色点阵屏，因此 `id52 runtime`、`emu`、`catalog` 与 `build` 仍仅面向 ID-52；因 `extra_hex`（`0x100` / `0x200` 字节签名区）与 `trailer_hex` 未破解签发密钥，暂不开放修改后重封装（`id52 pack`）。
