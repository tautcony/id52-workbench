# ID-52 固件汉化与虚拟机 · 可复现操作手册

示例和地址以 ICOM ID-52E 1.27 的 `52E127.dat` 为准。日版 1.27 见[日版操作](#日版-127)。
本手册只保留工具用法与数据结构细节，用于两件事：把界面文案换成简体中文，以及用虚拟机跑起同一份固件来核对结果。架构概览见 [README](../README.md) 与 [虚拟机硬件架构](architecture.md)。汉化版已验证实机刷写，但不保证在所有设备上正常运作。

在仓库根目录用 `uv run --locked id52` 运行工具。静态分析使用 `id52 unpack` 生成的组件目录（如 `build/127/`）。需要保存固件升级、EEPROM 或开机图修改时，另建[运行目录](hardware/storage.md)：

```sh
uv run --locked id52 runtime 52E127.dat build/radio --icf 52_JPN_250909.icf
./emu.sh --dir build/radio
```

第一条仅在初始化新目录时执行。以后直接执行第二条。挂载外部 SD 镜像时，固件会写回该文件，实验请使用副本。

## 1. 输入与基准数据

```
文件    : 52E127.dat
大小    : 8,875,891 字节 (0x876F73)
SHA-256 : e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce
```

该哈希与公开的 ID52Mod 开源项目记录的官方 1.27 固件哈希**完全一致**，说明手上的文件是未改动的官方版本。后续所有偏移都可与之对照。

版本字段（头部 ASCII）实测值：

```
4.01     3.02-E00  3.61-000  1.80     3.31     1.00     1.00
```

### 日版 1.27

`52J127.dat` 的 SHA-256 为 `71e687641ce217711c93b8f6689c1b2cbc00e0e2bd1ec325a806cf9a1506eb11`。副控槽位的两项长度、8 字节版本和 16 字节附加域均为零。解包保留空的 `component2.bin`，不生成 `component2.elf`。请按底包分开存放解包文件，避免混入其他版本的 ELF。

```sh
uv run --locked id52 unpack 52J127.dat build/52J127
uv run --locked id52 build --dat 52J127.dat --verify
uv run --locked id52 bundle --base 52J127.dat --all
uv run --locked id52 bundle --inspect build/bundles/52J127-bundle.dat
uv run --locked id52 runtime build/bundles/52J127-bundle.dat build/radio-52j127 --icf 52_JPN_250909.icf
./emu.sh --dir build/radio-52j127
```

纯汉化包为 `build/translations/52J127/52J127ZH.DAT`。也可用原厂包或纯汉化包创建独立运行目录。模拟器使用上述 ICF 冷启动 7000 ticks 后，按 MENU、右、右、下、下、ENT、ENT，两个汉化包的页面标题均应显示「频差/亚音设置」。[日版词条定位与指令引用](evidence/menu-catalog.md#日版-127)列出构建差异。此流程只验证模拟器，未验证日版实机刷写。

---

## 2. 环境与目录

```
id-52-firmware/
├── 52E127.dat              # 官方固件（勿改动）
├── tools/                  # 目录分工见 tools/README.md
│   ├── id52.py             # CLI 入口
│   ├── _id52/              # CLI 子命令实现与固件格式库（含 build.py 兼容层）
│   ├── apps/               # App Hub 与模块化应用/补丁包（含 zh_cn/）
│   └── analysis/           # 调查、探测、性能分析与研究辅助脚本
├── build/
│   ├── 127/                # 显式解包到此目录的 1.27 示例
│   │   ├── component1.elf          # 主控 RX，含载入地址/入口点，分析环境可直接打开
│   │   ├── component1.bin          # 同一镜像裸字节（字符串可读，适合直接改写）
│   │   ├── component2.elf          # 副控 Cortex-M（Thumb 入口、初始 SP）
│   │   ├── component2.bin
│   │   ├── component3.bin          # DSP 裸镜像
│   │   ├── component3_boot.json    # 两段 0x09AA 引导镜像的入口/初始化计数
│   │   ├── component4.bin          # 16 MiB 外部 NOR
│   │   ├── component4_map.json     # 四个 bank 的标记与用量
│   │   └── manifest.json           # 整包指纹 + 每组件元信息
│   ├── toolchain/          # 本机工具链：rx-elf binutils 与翻转镜像（不入库）
│   │   ├── binutils-2.43.1.tar.xz
│   │   ├── binutils-2.43.1/            # 源码，重编时用
│   │   ├── rx-build/binutils/objdump   # 基准指令解码器
│   │   └── c1_rx.bin                   # component1 的 4 字节翻转线性镜像
│   ├── ghidra_proj/        # 分析环境工程（不入库，可选）
│   └── scratch/            # 一次性输出：fb.bin、rt.dat 等
├── emu/                    # Python RX 固件虚拟机（CLI: id52-emu）
└── docs/
    ├── manual.md           # 本文件
    ├── architecture.md  # 虚拟机启动流程与硬件抽象
    ├── hardware/           # 硬件与外设分析结论
    └── evidence/           # 逆向分析与校验审计证据
```

### 输出目录

从仓库根目录执行命令。下表的“底包名”指输入文件去掉最后一个扩展名，例如 `release/52E126.dat` 得到 `52E126`。文件名只用于区分产物，支持的固件仍由具体模块决定。同名底包、同一底包的多种配置和并行实验应显式指定不同路径。工具不会搬迁或清空旧目录。旧的 `build/zh/menu/` 产物可以继续显式使用。旧的 `build/zh/` 单页预览和 `build/p1_render/` 参考帧应使用相同的词表重新生成，避免混用不同译文。

| 命令或用途 | 默认位置 | 修改方式 |
|---|---|---|
| `id52 bundle` | `build/bundles/<底包名>-bundle.dat` | `--base`、`--out`。TUI 更换底包会重算默认名，手动设置后保留 |
| `id52 sd-app` 及各独立应用 | `build/sd_apps/` | 批量用 `--out-dir`，独立应用用 `--out` 或 `--output`。TUI 可选镜像跟随目录，也可用 `--fat16-img` |
| `id52 build` | `build/translations/<底包名>/` | `--out` 指定整套汉化产物的目录 |
| `id52 catalog` | `build/catalog/<底包名>-menu.json` | `--out` 指定文件，`--bitmap-dir` 另导出图集 |
| `id52 preview`、`preview verify` | `build/preview/`，原厂组件放在其 `components/` 下 | `--out` 指定工作目录，单步命令的显式输入优先 |
| `id52 text` 渲染、`screenshot check`、`update check` | 共用预览目录，字形清单和帧在 `p1_render/`，整行输出在 `p1_loop/` | `--work-dir` 指向同一次预览。模拟器的 `--out` 只指定帧文件 |
| `tools.analysis.extract_font_baseline` | `build/fonts/<底包名>/` | `--images-dir` 指定样张目录，`--json` 指定报告 |
| 应用图标、屏保和频谱素材生成脚本 | `build/assets/<模块名>/` | `--out` 指定目录。合包仍读取仓库内的 `tools/apps/<模块名>/assets/`，核对后再显式更新 |
| `tools.analysis.export_pseudoc_skeleton` | `build/pseudoc/<镜像名>/`，常见的 `component1.bin`、`CODE_HI.BIN` 使用父目录名 | `--rom`、`--out` |
| 诊断探针 | `build/probes/<版本>/<实验名>/` | 专项探针用 `--out`，`probe_hw` 用 `--save-dir`，`profile_emu` 用 `--output` |
| 自动化输入 | `build/tests/fixtures/` | 由 `tools.analysis.prepare_fixtures` 创建。测试和探针只读 |
| 运行设备、解包、重打包和 SD 镜像 | 命令指定的目录或文件 | 显式传入目标。模拟器会写回挂载的设备和 SD 卡，实验要使用独立副本 |

`id52 disasm --fw 126` 从夹具目录读取 1.26，也可传 `--rom` 指定镜像。省略镜像和版本参数时，反汇编和伪 C 工具使用 1.27 夹具。向量 144、侧键、录音、SD 状态和原厂屏保专项使用固定的 1.27 地址或镜像。它们保留版本目录，`--out` 只改变写入位置。历史证据中的路径保持当次实验记录。

下面的命令可把同一组预览和验证结果保存在指定目录，避免混用其他实验的组件、字形清单和参考帧。

```sh
work=build/preview-review
uv run --locked id52 preview --no-open --out "$work"
uv run --locked id52 text render-glyphs --backend ghidra --work-dir "$work"
uv run --locked id52 text render-glyphs --backend emu --work-dir "$work"
```

`preview verify --out "$work"` 还会打包、刷新共享测试夹具并运行测试。不要与使用同一套夹具的测试并行执行。只做图片对比时使用以上三条命令即可。

**本地工具与临时产物一律放 `build/` 下，不要用 `/tmp`。** `build/` 已被 `.gitignore` 忽略，
重启或系统清理不会把它带走，文档里的命令可以隔天原样复现；`/tmp` 会被 macOS 定期清理，
路径写进文档后下次就失效。分流约定：

| 内容 | 位置 |
|---|---|
| 交叉工具链、源码包、翻转镜像 | `build/toolchain/` |
| 分析环境工程、脚本输出 | `build/ghidra_proj/` |
| 一次性中间文件（帧缓冲、重打包 DAT） | `build/scratch/` |
| 解包产物 | 由 `id52 unpack` 的第二个位置参数指定，例如 `build/127/` |

Python 工具使用 Python 3.10 或更新版本。第 8 节的可选分析环境需要 Ghidra 12.0、RX 处理器模块和 JDK 21，并通过 PATH 或环境变量 `GHIDRA` 定位 `analyzeHeadless`；汉化、打包和 Python 虚拟机本身只需要 Python。

> 关键点：整套拆包/装包**没有任何第三方依赖**，不需要 sq6emm 或 ID52Mod 的源码即可运行。

### 拆包与装包

| 子命令 | 输入 | 输出 |
|---|---|---|
| `unpack` | DAT 或仅含一个 DAT 的 ZIP | ELF、裸组件和 JSON 清单 |
| `pack` | 基准 DAT、ELF 或裸组件目录 | 重算校验值、保留 trailer 的 DAT |

拆包后原样装回应逐字节还原原包。`pack` 每次运行都会回读自检。

---

## 3. 容器格式（实测）

ID-52 的 `.dat` 不是可执行文件，而是一个「四组件容器」。全部整数为**大端**。

| 偏移 | 长度 | 内容 |
|---|---|---|
| `0x00` | 4 | magic `33 88 66 77` |
| `0x04` | 56 | 7 个 8 字节 ASCII 版本字段（空格右填），即 `0x04..0x3B` |
| `0x3C` | 32 | 4 组 `(stored_size, decoded_size)`，各 BE uint32 |
| `0x5C` | — | 4 段「存储流」，每段后紧跟 16 字节 MD5 |
| `EOF-2` | 2 | trailer `38 67` |

实测表（与 ID52Mod 记录一致）：

| 组件 | 偏移 | 存储字节 | 解码字节 | Autokey feedback | 解码后 SHA-256（前 16） |
|---|---:|---:|---:|---:|---|
| 1 | `0x5c` | 1,410,172 | 2,097,152 | 67 (`0x43`) | `75bee0f8cd4ee512` |
| 2 | `0x1584e8` | 19,814 | 32,768 | 149 (`0x95`) | `c405174d5613c042` |
| 3 | `0x15d25e` | 145,891 | 262,144 | 133 (`0x85`) | `f082883682bc881a` |
| 4 | `0x180c51` | 7,299,856 | 16,777,216 | 10 (`0x0a`) | `ab2e0c1535faffc2` |

各组件身份（已核实）：

- **component1** → 主控 **Renesas RX**（大端数据、指令按字交换取指），映射 `0xffe00000–0xffffffff`，2 MiB。内含菜单字符串、字库目录、字模指针、UI 逻辑。文件内 `0x464` 处有自身声明：`Smalight OS for RX600(BIG) Ver3.10`，是 RX 大端的直接证据。
- **component2** → 副控 **ARM Cortex-M**（小端，向量表 `0x20002000 / 0x08001019`），尾部字符串 `1.01-E00` `3.02-E00`。
- **component3** → **TI TMS320C55x** DSP，两段 `0x09AA` 引导镜像（偏移 `0`、`0x10000`）。
- **component4** → 16 MiB 外部 NOR，映射 `0x05000000`，装图片与**全部字模点阵**。

`38 67` 不是校验和：它是机型标识 `3867`（对应 `DX3867`）。四种常见校验算法（字节和、CRC-16/XMODEM、CCITT-FALSE）都与它不符。

上面是 1.27 的标准布局。ID-52 PLUS 在 `38 67` 后追加 256 字节的全局 RSA-2048/SHA-256 签名；ID-50 在每个组件存储流后各放 256 字节组件签名，再在机型 trailer `43 89` 后放 256 字节全局签名。签名的公钥以 ASCII 十六进制字符串存放在 `component1` 内，验证范围和两个样本的实测摘要见 [DAT 尾部 RSA 签名](evidence/dat-signatures.md)。

---

## 4. 拆包：`.dat` → 主控、副控、DSP 和外部资源

```bash
# 在仓库根目录执行

# 看头部（诊断用）
uv run --locked id52 dat info 52E127.dat

# ★ 拆包：产出 ELF + 裸镜像 + JSON
uv run --locked id52 unpack 52E127.dat build/127
```

`info` 命令输出：

```
文件     : 52E127.dat  (8875891 字节)
SHA-256  : e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce
版本字段 : ['4.01', '3.02-E00', '3.61-000', '1.80', '3.31', '1.00', '1.00']
trailer  : 3867
组件      偏移  存储字节  解码字节  Feedback  硬件               用途
   1      0x5c   1410172   2097152        67  Renesas RX 主控    菜单、语言选择、文本与字库目录
   2  0x1584e8     19814     32768       149  ARM Cortex-M 副控  设备辅助控制，菜单汉化保留原块
   3  0x15d25e    145891    262144       133  TI C55x DSP        数字信号处理，菜单汉化保留原块
   4  0x180c51   7299856  16777216        10  外部 NOR 资源      界面图像、字形描述符与点阵等，补字位于 Bank 1
尾部剩余 : 2 字节 (trailer)
```

实际输出：

```
源文件   : 52E127.dat  (8875891 字节)
SHA-256  : e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce
版本字段 : ['4.01', '3.02-E00', '3.61-000', '1.80', '3.31', '1.00', '1.00']

component1.bin   存储   1410172 -> 解码   2097152  feedback= 67  sha256=75bee0f8cd4e…
component2.bin   存储     19814 -> 解码     32768  feedback=149  sha256=c405174d5613…
component3.bin   存储    145891 -> 解码    262144  feedback=133  sha256=f082883682bc…
component4.bin   存储   7299856 -> 解码  16777216  feedback= 10  sha256=ab2e0c1535fa…

component1.elf   : base=0xffe00000 entry=0xffffe281  mode=le-swapped
component2.elf   : base=0x08000000 entry=0x08001019  (Thumb, initial SP=0x20002000)
component3 DSP   : 262144 字节, 2 段 0x09AA 引导镜像
component4 NOR   : 16777216 字节, 4 个 bank 标记已解析
```

### 4.1 每个组件解成什么

| 组件 | 产物 | 机器码 | 载入地址 | 入口点来源 |
|---|---|---|---|---|
| 1 主控 | `component1.elf` + `.bin` | `EM_RX = 173` | `0xffe00000` | 复位向量 `0x1ffffc` = `0xffffe281` |
| 2 副控 | `component2.elf` + `.bin` | `EM_ARM = 40`（EABI v5） | `0x08000000` | 向量表 `[1]` = `0x08001019`（保留 Thumb 位） |
| 3 DSP | `component3.bin` + `component3_boot.json` | TMS320C55x | — | 两段 `0x09AA` 引导镜像（入口 `0x00f1ee` / `0x00a8ac`） |
| 4 NOR | `component4.bin` + `component4_map.json` | — | `0x05000000` | 四 bank 标记 `DX3867 V1.80 / 3.31 / 1.00 / 1.00` |

C55x 没有通用 ELF 工具链，所以 DSP 只给裸镜像加引导段描述；主控与副控都给 ELF，`readelf` 可直接识别：

```
Machine:  Renesas RX          Type: EXEC
Entry point address: 0xffffe281
LOAD  0x001000 0xffe00000 0xffe00000 0x200000 0x200000 RWE
```

### 4.2 `--rx-mode`：为什么默认是「翻转」形态

主控镜像的原始字节是**大端数据、指令按字交换存放**。分析环境的 RX 模块在 12.0 版里「大端取指变换」初始化失效（解出 `?? E2h`），因此默认把镜像按 4 字节整体翻转、以**小端** ELF 输出，载入后即可得到正确指令：

```bash
uv run --locked id52 unpack 52E127.dat build/127                  # 默认 le-swapped，分析环境直接可用
uv run --locked id52 unpack 52E127.dat build/127_be --rx-mode be   # 原始字节，字符串可读但指令解码失效
```

ELF 的 `.id52.meta` 节记录了 `rx_word_swap` 标志，**打包时会自动翻回来**，所以两种形态都不会破坏往返一致性。做字符串/字库改写请直接改 `component1.bin`（未翻转，文本可读）。

### 4.3 编解码算法（已实测复现）

**第一层：Autokey 自反馈异或**

```
plain[i] = cipher[i] ^ ((prev + 0x43 + i) & 0xff)
prev     = plain[i]        # 逐字节前推
```

初始 `prev`（即 feedback）**不是固定常数**，而是由该组件对应的头部版本字段推出：

| 组件 | feedback 来源 | 1.27 取值 |
|---|---|---|
| 1 | `sum(field1) & 0xff`（字段 "4.01    "） | `0x43` = 67 |
| 2 | `sum(field2)`（"3.02-E00"） | `0x95` = 149 |
| 3 | `sum(field3)`（"3.61-000"） | `0x85` = 133 |
| 4 | `sum(field4+5+6+7)` | `0x0a` = 10 |

源文档另有「假设首个 LZSS flag 为 0xFF 反推 feedback」的写法，两种结果一致；本脚本直接用字段求和，并在解压前断言 `compressed[0] == 0xFF`，不一致立即报错。

**第二层：Okumura LZSS**

| 参数 | 值 |
|---|---|
| 环形窗口 | 4096 B |
| 游标初值 | `0xFEE` |
| flag 位序 | LSB first（bit=1 → 字面量） |
| 匹配对 | 2 字节：`off = lo \| ((hi & 0xF0) << 4)`，`len = (hi & 0x0F) + 3` |
| 匹配长度 | 3 ~ 18 |

解码结束后必须**恰好消费完**所有压缩字节，否则说明参数不对——本脚本把这一点当硬断言。

纯 Python 编码器每处理约 64 KiB 重建一次三字节前缀索引，保留前 4078 字节的有效历史。仍按最近优先检查最多 48 个候选，首组固定为字面量。解码时用前置 4096 个零字节模拟初始窗口，重叠引用按距离重复复制。装包后统一回读完整 DAT，校验各段 MD5、四个组件内容、版本字段和 trailer，复用的原始存储流也参与校验。

### 4.4 装包：ELF / .bin → 合规 `.dat`

```bash
# 基本用法：改好的东西放在 src 目录，基准包提供头部与未改动组件
uv run --locked id52 pack --base 52E127.dat --src build/127 --out out/52E127mod.dat
```

实际输出（模拟改了一处字符串）：

```
基准 : 52E127.dat  (8875891 字节, e89a917dc934fcb9…)
版本 : ['4.01', '3.02-E00', '3.61-000', '1.80', '3.31', '1.00', '1.00']   trailer=3867

component1: 已改   来源=component1.elf   机器=RX   翻转=True  0x0535db-0x0535e1 (7 B)
             合计 7 字节不同
component2: 未改   来源=component2.elf   机器=ARM  翻转=False 无差异
component3: 未改   来源=component3.bin   机器=raw  翻转=False 无差异
component4: 未改   来源=component4.bin   机器=raw  翻转=False 无差异

输出 : out/52E127mod.dat  (8877781 字节, +1890)
回读 : 通过（四组件内容与输入完全一致，头部与 trailer 合规）
```

装包脚本做了五件事，缺一不可：

1. 从 ELF 的 `PT_LOAD` 取出镜像；若 `.id52.meta` 标记 `rx_word_swap=true` 就翻回原始字节序。
2. **冲突检测**：同一组件同时有 `.elf` 和 `.bin` 且内容不同时，**拒绝猜测**并报错，要求 `--prefer elf` 或 `--prefer bin`。这条防止「改了 `.bin` 却被打进未改的 ELF」。
3. 只重压缩**改动过**的组件；未改动的复用原始存储段 → 比特级不变。
4. 重算每段 MD5、重写尺寸表、保留 `38 67`。
5. **强制回读**：重新解包刚生成的包，逐组件比 SHA-256，再校验头部字段与 trailer，不一致直接非零退出。

**尺寸守卫**：组件解码长度与基准不符时默认报错（主控必须是 2 MiB，否则暂存区行为不可预期），确认无碍才加 `--allow-size-change`。

实测「完全不改动」的往返：

```
uv run --locked id52 pack --base 52E127.dat --src build/127 --out build/scratch/rt.dat
→ 8875891 字节，SHA-256 = e89a917d…67c9ce
→ 回读 : 通过    结论 : 未做任何改动，输出与官方原包逐字节相同
```

即：**改一个组件，其余三个保持比特级一致**；体积变化只来自被改动的那个组件。固件更新程序只按头部长度流式读取并校验「存储字节的 MD5」，不要求存储流与原厂一致。

实测「改一处字符串」的完整数据：

```
原始 52E127.dat                      8,875,891 B
把 comp1 的 "Firmware Update" 改成 FIRMWARE
重封装后                             8,877,781 B  (+1,890)
回读：comp2 / comp3 / comp4 逐字节一致 ✅，comp1 出现新字符串 ✅
bin-only 路径与 elf 路径产出完全相同 ✅
```

---

## 5. 封装验证的边界

装包器检查存储段 MD5 和解包结果。设备另按版本判断哪些分区需要更新。若修改包保留 Bank 1 的 `3.31` 标记，同版本设备会跳过新字形（早期静态模拟见[Bank 1 更新模拟](archive/bank1-update-check.md)）。

## 6. 字库结构（汉化的地基）

### 6.1 字库目录

`component1` 偏移 `0x4d010` 起，**9 条 24 字节记录**（大端）：

```
struct >BBBB HHHH III
  line_height, mode, lo_single, hi_single,
  lo_db1, lo_db2, hi_db1, hi_db2,      # 双字节区间下/上界（SJIS 原始 16 位码）
  ptr_single, ptr_db1, ptr_db2         # 指向 component4 的字形描述符数组
```

实测 9 条：

| Font | 行高 | 格式 | 单字节区 | 双字节区 1 | 双字节区 2 |
|---:|---:|---|---|---|---|
| 0 | 34 | 2bpp | `0x20-0xDF` | `0x8140-0x9FFC` | `0xE040-0xEAA4` |
| 1 | 14 | 4bpp | `0x20-0x3A` | — | — |
| 2 | 18 | 4bpp | `0x20-0xA0` | `0x817E` 单点 | — |
| 3 | 21 | 4bpp | `0x20-0xDF` | `0x8140-0x9FFC` | `0xE040-0xEAA4` |
| 4 | 27 | 4bpp | `0x20-0xDF` | `0x8140-0x9FFC` | `0xE040-0xEAA4` |
| 5 | 34 | 4bpp | `0x20-0x3A` | — | — |
| 6 | 50 | 2bpp | `0x20-0xDF` | `0x8140-0x9FFC` | `0xE040-0xEAA4` |
| 7 | 68 | 2bpp | `0x20-0xDF` | `0x8140-0x9FFC` | `0xE040-0xEAA4` |
| 8 | 18 | 4bpp | `0x45-0x57` | — | — |

菜单正文用 **Font 3 (21px)** 与 **Font 4 (27px)**；Font 0/6/7 是大字号。

### 6.2 字形寻址

```
描述符地址 = ptr - 0x05000000 + 8 * (code - 区间下界)
描述符     = >BBBBI : advance, pad_top, pad_bottom, height, bitmap_ptr
点阵偏移   = bitmap_ptr - 0x05000000
行字节数   = ceil(width * bits / 8)      # 4bpp: (w+1)>>1，2bpp: (w+3)>>2
```

约束：`pad_top + height + pad_bottom == line_height`，可用来校验描述符是否合法（本脚本用它做过全量合理性检查）。

### 6.3 实测：汉字本来就能显示

`uv run --locked id52 dat glyphs build/127 --font 3 --text "日中设電" --ascii`

`日` `中` `電` 在 Font 3 中均能正确渲染为 16×16 点阵。缺失的简体字需另行映射。

### 6.4 但简体字覆盖只有约一半

实测（`coverage` 子命令，对 GB2312 全部 6763 汉字逐个试编码 + 试取字形）：

```
GB2312 汉字 6763 个
→ 可用 Shift-JIS 编码的 3331 个（49.3%）
→ 其中 100% 都有现成字形
→ 另外 3432 个简体字（设/电/频/显/单/录/扫/继/蓝…）在 JIS X 0208 里没有对应码位
```

菜单抽样（25 个常用词字）：16 个可直接显示，缺 `单录扫显电继蓝设频`。

**这是汉化的真正瓶颈**：不是能不能画汉字，而是「简体字形 + 码位」不够用。必须自己补字。

### 6.5 补字验证

先按[测试说明](../AGENTS.md#复用探测工具)准备独立输入，再运行 `uv run --locked python -m unittest discover -s tests -t .` 复核两套字体的候选码位交集。实际补字还需检查字形描述符、点阵写入范围与菜单控制字符，见 [全量清单](evidence/menu-catalog.md)。

## 7. 字符串表定位（汉化落点）

菜单文本在 `component1` 中以**指针表 + NUL 结尾字符串**组织（页面表 `0x26d50`、条目表 `0x2af84`、选项表、快速菜单 `0x1c200`）。三张表的逐字节结构与条目统计见[全量清单](evidence/menu-catalog.md)，可用 `uv run --locked id52 dat strings build/127/component1.bin` 检索具体偏移。

**四条写回硬约束**（否则会白屏、乱码或把英文界面一起改掉）：

1. **不要动首字节 `0x01..0x1f`**：那是图标索引，不是文本。
2. **字节预算**：新串 `len(编码后) + 1 <= 原槽位长度`（去掉图标字节）。中文通常比英文短（`Backlight`=10 B → `背光`=4 B），空间充足；超长只能重定位。全量清单里有 4 条因此缩短译文（见证据文档）。
3. **引用必须全部指向串首**：改前统计该地址在全文作为 32 位字出现的次数。同一字符串被多处复用是正常的（`コメント` 有 13 处），可以改；但如果存在**落在字符边界上的中段指针**（代码段以「共用后缀」方式引用该串，例如指向第 2 个字符），原地改写会破坏那条引用，必须整条跳过。
4. **英文与日文共用同一指针的条目不要碰**：条目表里 311 条有 36 条的 `+0x00 == +0x0C`，改写会让英文界面一起变中文。

约束 3 的判定要点：先算该串的所有 32 位字引用，允许「图标前缀起点」和「文本起点」两种；其余引用按双字节字符宽度逐字节推进，只有恰好落在字符边界上的才算「共享后缀」。不这样过滤会把代码段常数（落在双字节字符中间的值，如 `ffe54b09`）误判为文本引用，把 157 条正常条目标记为不可写。全量 425 个目标里真实命中该情况的只有 2 条。

---

## 8. 静态分析环境（可选，用于取数核对）

汉化和虚拟机都不依赖这一节：本工程自带的 RX 虚拟机已经能跑固件并输出帧缓冲。只有在需要**独立核对某个地址、某个常量、某条调用**时，才用这套可选环境交叉验证一遍。它需要额外的图形界面或命令行工具，配置步骤记在这里以免下次重踩。

### 8.1 装好 RX 处理器扩展（关键坑）

本机 Ghidra 12.0 自带的 `rx-proc-ghidra-0.1.0` **只有** `rx62t:LE:32:default`（小端），**没有** ID-52 需要的大端语言。直接指定 `RX:BE:32:RXv2` 会报：

```
InvalidInputException: Unsupported language: RX:BE:32:RXv2
```

解决办法：装 0.2.1 版（选择与 Ghidra 12 兼容的构件）：

```bash
mkdir -p build/toolchain/rxext && cd build/toolchain/rxext
curl -sLO https://github.com/redballoonsecurity/rx-proc-ghidra/releases/download/v0.2.1/ghidra_12.2_PUBLIC_20261210_rx-proc-ghidra.zip
unzip -q ghidra_12.2_PUBLIC_20261210_rx-proc-ghidra.zip
mkdir -p ~/Library/ghidra/ghidra_12.0_PUBLIC/Extensions
cp -R rx-proc-ghidra ~/Library/ghidra/ghidra_12.0_PUBLIC/Extensions/
```

下载解压放在 `build/toolchain/rxext`，不要用 `/tmp`（会被系统定期清理，下次命令失效）。装到**用户级**目录，不动 `Tools/ghidra_12.0_PUBLIC` 本体，便于回退。

### 8.2 直接打开 ELF（已实测，零配置）

`unpack` 产出的 `component1.elf` 已带载入地址、入口点，并且是翻转形态的小端 ELF —— 分析环境会自动识别语言并**正确解码指令**，不需要手填 base、也不需要指定 `-processor`：

```bash
JAVA_HOME=/Library/Java/JavaVirtualMachines/zulu-21.jdk/Contents/Home \
analyzeHeadless \
  build/ghidra_proj id52-c1 \
  -import build/127/component1.elf -noanalysis
```

实测导入日志：

```
language = RX:LE:32:RXv3
reset vector @0xfffffffc = ffffe281
--- disasm @0xffffe281 (resident boot) ---
  ffffe281  MVTC #0x404,ISP
  ffffe288  MOV.L #0xfffffb00,R14
  ffffe28e  MVTC R14,INTB
  ...
--- disasm @0xffe00430 (application start) ---
  ffe00430  CLRPSW I
  ffe00432  MVFC PSW,R14
  ffe00435  BTST #0x10,R14
  ffe00437  BNE.B 0xffe00432
```

GUI 用法：`File → Import File → build/127/component1.elf`，语言保持自动识别的 `RX:LE:32:RXv3`，直接 `Auto Analyze`。

两点说明：
- Ghidra 会挑 **RXv3**（同族的超集）。本机实测指令语义正确；若需要严格 RXv2，加 `-processor RX:LE:32:RXv2` 强制指定。
- 万一你用的是 `--rx-mode be` 产出的 ELF，Ghidra 会选 `RX:BE:32:RXv3`，但大端取指会失效并出现 `?? E2h`。**默认的 le-swapped 不会遇到这个问题。**

### 8.3 用三个锚点确认指令解码正确

这是本手册最有价值的一步：**先确认解码无误，再相信后面的取数结果**。

| 地址 | 期望指令 | 实测 |
|---|---|---|
| `0xffffe281`（复位入口） | `MVTC #0x404,ISP` → `MOV.L #0xfffffb00`→`MVTC R14,INTB` → `EXTB=0xffffff00` → `FPSW=0x100` → `BSR.A 0xffffe3be` | ✅ 逐条一致 |
| `0xffe00430`（应用启动） | `CLRPSW I` → `MVFC PSW,R14` → `BTST #0x10,R14` → `BNE.B` 自循环 → `MOV.L #0xffe00030,R14` → `MVTC R14,INTB` | ✅ 逐条一致 |
| `0xffffe89f`（暂存区检查） | 用 `0xff` 填 16 字节，再与 `0xffdffff0` 比较（`MOV.L #-0x200010,R1`） | ✅ 一致 |

`0xffffe2ed: BSR.A 0xffe00430` + `0xffffe2f1: BRA.B` 自循环也原样复现，与「复位 → 应用」跳转的公开记录完全吻合。

> 说明：该约定下指令地址会出现「奇数地址」现象（例如 `0xffffe2ed`），这是按字交换取指的固有结果，公开研究的地址表也是同一套坐标，可直接对照，不必纠结对齐。

### 8.4 载入其他组件

```bash
# 副控 Cortex-M：ELF 已带 0x08000000 基址与 Thumb 入口
JAVA_HOME=... analyzeHeadless build/ghidra_proj id52-c2 -import build/127/component2.elf -noanalysis

# DSP：C55x 无通用 Ghidra 处理器，用二进制视图看 0x09AA 引导块；
#      入口与初始化计数见 build/127/component3_boot.json
```

注意：`component1.elf` 里 ASCII 字符串呈「每 4 字节倒序」（翻转形态的副作用）。读字符串请用**未翻转**的 `component1.bin`：

```bash
uv run --locked id52 dat strings build/127/component1.bin --filter "display" --limit 10
```

### 8.5 用 PCode 解释器执行固件代码（不靠重画猜渲染）

静态分析只能告诉你「它大概怎么算」。要拿**它实际算出来的像素**，用分析环境自带的 PCode 解释器把函数真跑一遍。这是离线验证渲染的硬证据之一，本工程的 Python 虚拟机走的是同一条思路。

**为什么不用整机模拟**：QEMU 主线 `rx-softmmu` 只有 RXv1，RXv2/RXv3 支持未上游；Renesas 官方 RX Simulator 在 Linux/macOS 基本不可用。函数级模拟绕开了这两个问题。

#### 关键坑：4 字节翻转会把 16 位表项两两换位

`component1.elf` 是按 4 字节整体翻转的镜像，指令因此可被 `RX:LE` 正确解码，但**数据表会错**：

```
原厂: 1082 2104   (ramp[1], ramp[2])
翻转: 0421 8210   ← 两个 16 位项换了位置
```

LE 指令读 `0421` 得到 `0x2104`（值对），但**读到的是 ramp[2]，不是 ramp[1]**。后果是颜色整体偏移一格，且 `nibble=0` 会落到表外读到垃圾（本次实测读到 `0xf81f`）。

修法：模拟前把数据表按 4 字节块 `[a b c d] → [c d a b]` 还原，结果是「字序正确 + 每字字节交换」，LE 读即得原值。

#### 步骤

```bash
# ① 导出任意区间的指令（确认入参、确认常量）
analyzeHeadless \
  build/ghidra_proj id52 -process component1.elf -noanalysis \
  -scriptPath tools/analysis/disassembly -postScript DumpRange.java 0xfff11063 0xfff11140 pixel_writer

# ② 查谁调它（定位参数构造点）
... -scriptPath tools/analysis/disassembly -postScript FindRefs.java

# ③ 真跑：画一个字形
... -scriptPath tools/analysis/pcode -postScript PcodeRunLine.java 0 build/scratch/fb.bin "3797193,16,16,8,0,0"
#   参数： <ramp> <输出> "off,w,h,stride,top,x[;...]"

# ④ 帧缓冲转图
uv run --locked id52 frame-png build/scratch/fb.bin build/scratch/line_fw.png
```

`PcodeRunLine.java` 的调用约定（本轮实测）：

| 项 | 值 |
|---|---|
| 入口 | `0xfff11063` |
| `R1` | 位图指针 = `0x05000000 + c4 内偏移` |
| `R2` | 调色板 ramp `0..3` |
| `R3` | `1` = 4 bpp（其它值走 2 bpp 路径） |
| `R4` | 运行时结构 `{u16 x; u16 top;}`（**不是**字库的 `>BBBBI` 记录） |
| 栈 | `width`、`height`、`stride` 依次 3 个 `u16` |
| 全局 | `0xffa7c3` = theme 索引 |
| 帧缓冲 | `0xb8dc`，行步进 `0x280`，RGB565，320×280 |

#### 本轮验证结果

| 检查 | 结果 |
|---|---|
| 单字形 256 像素 | mismatch 0 |
| 整行 7 字形 1,648 像素 | mismatch 0 |
| 掩码 | `only_model=0, only_firmware=0` |

同时推翻了两条旧结论：着色是**查表整体替换**（不是混合）、`0xfff090bc` 是 **ramp 选择器**（不是 240 px 预算函数）。

---

## 9. 离线汉化与验证

构建和启动步骤见 [README](../README.md#固件汉化)。维护译文时请参阅[词表与字形注入](evidence/menu-catalog.md#3-词表)。

### 构建产物

构建流程会自动从原厂 1.27 固件提取文案清单并与 `wordlists/id52e_127_menu_catalog.json` 核对，随后按偏移写回中文译文、重绘全部译文汉字、重绘九宫格主菜单标签，并执行回读测宽校验。

构建进度写入标准错误，摘要写入标准输出。终端按字形数量和组件压缩字节数刷新进度条，重定向时按约 25% 的间隔记录。加 `--no-progress` 可关闭进度，保留摘要及错误信息。

以 `firmware.dat` 为例，汉化包为 `firmwareZH.DAT`。下表路径均相对于 `build/translations/firmware/`。

| 产物路径 | 说明 |
|---|---|
| `menu_catalog.json` | 当次构建提取的原厂文案与偏移清单 |
| `component1.patched.bin` | 写入中文文案后的主控 ROM 补丁镜像 |
| `menu_tiles.png` | 九宫格位图核对图，含两种主题和选中状态 |
| `bitmaps/index.html` | 全部位图左右对照，可搜索、放大和筛选改动 |
| `bitmaps/changes.png` | 本次变更的全部位图，左原厂、右汉化 |
| `bitmaps/{before,after}/` | 两套同版式总览及 `images/000.png` 至 `images/841.png` 原尺寸单图 |
| `bitmap_labels.png` | 写入目标和 FM 收音机位图，左原图、右构建结果 |
| `component4.patched.bin` | 写入字形与位图后的外部资源镜像 |
| `wordlist.md` | 逐条对照固件地址、日文原文、中文译文与写回状态 |
| `build.json` / `verify.json` | 槽位写回明细、跳过原因及回读测宽校验报告 |
| `glyphs.json` | 全部重绘汉字的码位与点阵记录（`mapping`、`records`），其中沿用原码位的汉字列于 `redrawn_native` |
| `firmwareZH.DAT` | 汉化构建生成的 DAT 固件包 |

### 9.1 全量包的 Display 首屏预览

全量构建的 `pack_input/` 已按组件命名，可直接用于单页渲染：

```sh
uv run --locked id52 preview render-real \
  --patched-dir build/translations/firmware/pack_input \
  --mapping build/translations/firmware/glyphs.json \
  --out build/translations/firmware/render
```

预览从改后的槽位读取实际字节；[zh_cn_display.json](../wordlists/zh_cn_display.json) 提供 Display 首屏的槽位定位与译文复核基准，全量写回结果以 `build/translations/firmware/wordlist.md` 为准。

运行 `uv run --locked id52 preview` 可生成并打开三语对照图，加 `--no-open` 仅生成图片。运行 `uv run --locked id52 preview verify` 可完成单页验证、打包与测试。该流程需要 Ghidra RX 处理器模块、JDK 21 和 `analyzeHeadless`（加入 `PATH` 或通过 `GHIDRA` 指定可执行文件）。

官方截图核对和字体匹配分别使用 `id52 screenshot check` 和 `id52 screenshot match-font`。[time_set_reference.json](../wordlists/time_set_reference.json) 提供 TIME SET 截图比对基准。两版共用 Display 和 TIME SET 的指针槽位，预览与截图校验从所选固件读取实际文本地址。要核对日版，请先将日版原厂组件解包到独立预览目录，避免默认加载欧版。

```sh
work=build/probes/52J127/preview
uv run --locked id52 unpack 52J127.dat "$work/components"
uv run --locked id52 preview --no-open --out "$work"
uv run --locked id52 screenshot check --work-dir "$work" --comparison-image "$work/time-set.png"
```

### 9.2 文本测宽与双后端渲染复核

运行 `uv run --locked id52 preview --no-open` 后，可单独复跑固件测宽与字形绘制校验（`--backend ghidra` 走可选分析环境 PCode，`--backend emu` 走内置 Python 虚拟机）：

```sh
uv run --locked id52 text measure-width
uv run --locked id52 text render-glyphs --backend emu
uv run --locked id52 text render-glyphs --backend ghidra
uv run --locked id52 text render-lines
```

模拟器输出大端帧 `build/preview/p1_render/emu_text.bin`，Ghidra 输出小端参考帧 `build/preview/p1_render/text.bin`。参考帧存在时，重新运行 `emu` 后端会自动转换字节序并比对结果。

相关坐标与更新限制见 [菜单文字调用链](evidence/menu-text-callchain.md)、[设置行坐标](archive/display-coordinates.md) 与 [Bank 1 更新模拟](archive/bank1-update-check.md)。

## 附录 A：命令帮助

```sh
uv run --locked id52 --help
uv run --locked id52 unpack --help
uv run --locked id52 pack --help
uv run --locked id52 dat --help
```

`unpack` 同时提取 ELF 和裸组件。只需裸组件时可用 `dat unpack`。一般用 `pack` 装包，支持明确选择 ELF 或裸组件。容器往返验证和原厂字库查询放在 `dat` 下。

## 附录 B：参考来源

本手册的偏移、哈希与编解码口径均与下列公开资料交叉核对；这些资料也是本工程「汉化 + 虚拟机」两条线的出处。

- `grayhex/ID52Mod`（MIT）——同一份 `52E127.dat` 的容器结构、更新流程、字库与本地化研究。
- `sq6emm/ic705-ic9700-ic905-bring-your-own-firmware`（MIT）——ICOM Autokey + LZSS 编解码的原始公开成果。
- `redballoonsecurity/rx-proc-ghidra` v0.2.1 —— Renesas RX 处理器模块，用于可选的分析环境。
- ICOM 官方固件页 4273（1.27）——输入来源。
