# ID-52 App Hub 构建与原生模块开发

App Hub 将内置模块和原厂固件一起打包为 DAT。需要独立更新的应用可通过 `sd_loader` 从 microSD 运行，接口见 [SD 应用开发手册](sd-app-dev-guide.md)。以下地址以 52E 1.27 为准，模块组合和固件版本会影响实际布局。

## 构建与检查

从未修改的原厂 DAT 构建。`--base` 默认值为 `52E127.dat`。`zh_cn` 支持原厂 `52E127.dat` 与 `52J127.dat`，通过 SHA-256 确认底包。仅 52E 有实机刷写记录。

```sh
uv run --locked id52 bundle --list --plain
uv run --locked id52 bundle --base 52E127.dat --with zh_cn,app_info,sd_loader,game_2048
uv run --locked id52 bundle --inspect build/bundles/52E127-bundle.dat
uv run --locked id52 dat verify build/bundles/52E127-bundle.dat
```

- `--with` 列出所需模块，构建器补齐依赖。`app_info` 必装，至少再选一个模块。
- `--all` 选择全部模块。`--skip` 排除指定模块，隐式选择中依赖它的模块也会排除。显式选择与排除项冲突时构建失败。
- 输出默认为 `build/bundles/<底包名>-bundle.dat`。比较同一底包的不同组合时，用 `--out` 分开保存。增删模块均从原厂 DAT 重建。
- `--inspect` 核对 Bank 1 标记、模块表 CRC32、NOR 资源范围与资源头。`dat verify` 校验 DAT 解包和重封装后的组件内容。两者都不验证实机升级过程。

## 模块与入口

| 模块 slug | 入口与位置 | 核心逻辑与作用 | 资源占用类型 |
| :--- | :--- | :--- | :--- |
| `zh_cn` | 系统层 Hook（52E / 52J 1.27） | 简体中文界面与字库替换，重定位字符串入 Data Pool，字库入 NOR Pool（`0xD40000+`） | Data Pool + NOR Pool |
| `screensaver` | `SET -> Display` | PLUS 屏幕保护（空闲计时、亮屏/唤醒钩子、Logo 迁入 NOR） | 固定 Flash (`0x1A2000..`) + NOR + State RAM (16 B) |
| `mem_scope` | 存储频道频谱快捷键 | PLUS 存储频道频谱（VFO/MR 扫描、单次/连续模式） | 固定 Flash (`0x1AA000..`) + State RAM (496 B) |
| `sd_loader` | 主菜单第 2 页 `SD Apps` / `App Hub -> SD App Loader` | 扫描 `C:\ID-52\Apps\*.APP`，校验 80 B 头（`ID52SD1\0`、ABI v1、能力掩码、CRC32），加载到 32 KiB SRAM Arena（`0x6C000..0x73FFF`），管理文件/目录句柄（最多 4 文件 + 2 目录）及统一生命周期回调 | Code Pool (6 KiB 预留) + Data Pool (`HostApiTable` 160 B + 8x8 字体) + NOR (PackBits16 图标) + State RAM (128 B) |
| `game_2048` | 主菜单第 2 页 `2048` | 双主题 2048 益智游戏（跟随 `0xFFA7C3` 切换亮/暗主题，PackBits16 图集在 NOR） | Code Pool + NOR + State RAM (36 B) |
| `app_info` | `SET -> Others -> Information -> App Hub` | 原生菜单状态页，动态显示 4 个统一池（`Code`/`Data`/`NOR`/`State RAM`）已用/剩余及各模块 `Flash`/`NOR`/`RAM` 归属 | Data Pool（必装） |

`sd_loader` 只占用宿主自身的代码、状态和图标资源。卡上的应用清单见 [README](../README.md)，加载、退出和资源归还规则见[加载器验证](sd-loader-freeze.md)。

## 空间分配

[BundleContext](../tools/apps/app_hub.py) 维护 component1、component4 和片内 RAM 的分配记录，区间采用左闭右开形式。下表的 Flash 和 NOR 地址为文件偏移，RAM 地址为运行地址。

| 区域 | 范围 | 分配方式 |
|---|---|---|
| App 表与共享区 | `[0x1A0000, 0x1A2000)` | 前 4 KiB 为模块表，其余用于共享表与分发代码 |
| 固定区 | `[0x1A2000, 0x1B0000)` | 重定位设置表、屏保和存储频谱等固定区域 |
| Data | `[0x1B0000, 0x1C0000)` | `alloc_data`，默认 16 B 对齐，含字符串和表 |
| Code | `[0x1C0000, 0x1FC000)` | `alloc_code`，256 B 对齐，写入 RX 指令 |
| NOR | `[0xD40000, 0xEFFFF0)` | `alloc_nor`，4 KiB 对齐，放置字库和图像资源 |
| 前台草稿区 | `[0x64000, 0x6C000)` | 同时只有一个前台应用使用 |
| SD 应用区 | `[0x6C000, 0x74000)` | `.APP` 的代码、只读数据和 BSS |
| Hub 控制块 | `[0x74000, 0x74100)` | 256 B |
| State RAM | `[0x74100, 0x76000)` | `alloc_ram_state`，4 B 对齐 |

动态分配器检查边界，写入 Flash 和 NOR 前检查空闲区。固定范围通过 `reserve_comp1`、`reserve_comp4`、`reserve_ram` 登记。同一介质上的登记范围不能重叠。固件堆从 `0x76000` 开始，物理芯片与保留区见[存储布局](hardware/storage.md)。

`eeprom_slot` 默认为 `0xFFFF`。模块表不提供通用 EEPROM 分配或自动迁移。需要持久化时应核对[原厂设置与校准区](evidence/real-dump.md)，区分 RAM 工作副本和物理 EEPROM 地址。

## 菜单与调用链

- [固件定位器](../tools/apps/fw_resolve.py) 从主控镜像生成 `FirmwareProfile`。各模块通过 `BundleContext` 连接启动、按键、菜单和 LCD 处理函数，未处理的事件交给链上的下一项。
- `alloc_main_menu_slot` 从原厂 10 项开始追加，每项 3 B。当前上限 15 项，最多增加 5 项。槽位索引从 10 开始，图标 ID 为索引加 1。`patch_main_menu_count` 同步菜单总数、方向键上限和回绕位置。
- `alloc_app_screen_id` 从扩展屏幕表高端分配，和从低端分配的设置页面共用容量。菜单表和屏幕表任一达到上限都会终止构建。
- `alloc_app_id` 按本次安装顺序从 0 编号。跨组合识别模块使用 `slug`，界面选择编号与镜像中的 `app_id` 各有用途。

## 镜像元数据

### 模块表

位于 `component1.bin` 固定偏移 `0x1A0000`（VA `0xFFFA0000`），大端序（Big-Endian）：

```c
struct AppTableHeader {          // 32 bytes
    char     magic[8];           // "ID52APPS"
    uint16_t table_ver;          // 0x0001
    uint16_t app_count;          // 已安装应用总数 N
    uint32_t hub_ver;            // 底座版本 (major<<16 | minor<<8 | patch)
    uint32_t build_timestamp;    // Unix timestamp
    uint32_t code_pool_end;      // 已用代码池末尾 VA（方便工具直接读取余量）
    uint32_t nor_pool_end;       // 已用 NOR 资源池末尾 VA
    uint32_t table_crc32;        // 覆盖 Header + N 个 AppDescriptor 的 CRC32
};

struct AppDescriptor {           // 64 bytes / 应用
    uint16_t app_id;             // 当前包内的安装序号
    uint16_t flags;              // bit0=主菜单显示, bit1=支持双主题, bit2=使用EEPROM, bit3=使用Scratchpad，bit4=系统层，bit5=裸 NOR
    uint32_t app_ver;            // SemVer: (major<<16 | minor<<8 | patch)
    char     slug[12];           // ASCII 短标识，如 "game_2048\0"
    uint32_t code_start;         // 代码段起止 VA
    uint32_t code_size;
    uint32_t nor_res_addr;       // component4 中资源包 VA（0 表示无外部资源）
    uint32_t nor_res_size;
    uint32_t ram_state_addr;     // 常驻状态 RAM 地址
    uint16_t ram_state_size;     // 常驻状态字节数
    uint16_t eeprom_slot;        // EEPROM 槽位号（0xFFFF 表示不使用）
    uint32_t fn_on_enter;        // void on_enter(void)
    uint32_t fn_on_key;          // int  on_key(uint32_t edge_mask) -> 1 表示请求退出
    uint32_t fn_on_render;       // void on_render(uint8_t theme)
    uint32_t icon_table_addr;
    uint32_t reserved;           // 置零
};
```

`table_crc32` 覆盖校验字段置零的表头和全部描述符。`build_timestamp` 参与计算，相同底包和模块的两次构建可以有不同的 DAT 哈希。

### NOR 资源头

带头资源的 `app_id` 与所属描述符一致。`data_crc32` 只覆盖资源体。标记为 `FLAG_RAW_NOR_RANGE` 的字库等裸资源没有以下头部，检查器核对范围重叠和内容非空。

```c
struct NorResHeader {            // 32 bytes
    char     magic[8];           // "ID52RES\0"
    uint16_t app_id;             // 必须与 AppDescriptor.app_id 一致
    uint16_t res_ver;            // 资源格式/图集版本号
    uint32_t total_size;         // 资源总字节数（含 Header）
    uint32_t theme_stride;       // 单套主题步长（0 表示单主题）
    uint32_t flags;              // bit0=RGB565直绘, bit1=调色板RLE, bit2=PackBits16
    uint32_t reserved;
    uint32_t data_crc32;         // 资源体 CRC32
};
```

## Bank 1 启动校验

[更新模型](../tools/_id52/update.py)按版本决定资源区是否写入。Bank 1 载荷改变时，默认版本由原厂版本和载荷 SHA-256 的截短前缀组成。`--bank1-version` 可显式指定版本。版本字段最多 8 个 ASCII 字符。资源版本相同会跳过写入，完整性检查仍需核对资源内容。

ID-52E 1.22、1.23、1.25、1.26、1.27 的原厂 component1 都有多份 `DX3867 V3.31`。启动检查使用夹在 `1.00` 与 `1.80` 之间的 16 字节标记。其文件偏移在 1.22 为 `0x54377`，在 1.23 为 `0x543AB`，在 1.25、1.26 和 1.27 为 `0x5444F`。写包和检查都按上下文定位，并将这个值与 DAT 头和 component4 的 `0xEFFFF0` 比对。

启动标记不一致时，1.22 模拟器会进入页面 182 提示重新更新固件。1.22 的 `0xFFEA4402` 写 R1，后续 `MOV.B R6,[R14]` 依赖原 R14，启动链需保存它。对应回归测试为 `uv run --locked python -m unittest tests.tools.apps.test_app_startup tests.tools.id52.test_update_check`。

在仓库根目录运行以下命令复测 1.22，将两处版本号换为 123、125、126 或 127 可复测对应版本。第一条命令生成四模块 DAT（1.27 还包含 `zh_cn`） 并验证屏保、2048 和 App Hub。第二条从同一包冷启动，对比 VFO 与 MR，检查旋钮移动、单次与连续扫描。截图保存在 `build/probes/<版本>/bundle/`。模拟器直接加载组件，未覆盖实机升级和掉电恢复。

```sh
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_bundle --fw 122
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --bundle 122
```

五版均通过了相同的 Memory Scope 对照。在 `scope_disp1 + 4` 采集返回值，VFO 模式从 145.935 MHz 起按 5 kHz 步进，覆盖槽位 0 至 30。MR 模式返回 146.010 MHz 和 440.000 MHz，DIAL +1 后从槽位 15、16 移到 14、15。启动扫描后再观察 2000 ticks，单次模式没有新采样，连续模式仍返回这两个频道。若第一条命令用 `--out` 指定了独立目录，第二条命令要同时传入 `--dat 目录/id52-bundle.dat`。

## 在 App Hub 查看空间使用

安装 `app_info` 后，在 `SET → Others → Information → App Hub → Pool Usage`（中文界面为「本机信息 → 扩展模块 → 空间使用」）按 ENT。第 1 页列出已用字节，第 2 页列出剩余字节。按上下键翻页，按左键返回。选中任一已安装模块按 ENT 可查看版本，以及该模块在片内 Flash、外部 NOR 和 RAM 中的预留字节数。未安装的模块只有状态行。

数据取自打包时的分配记录（动态读取 `hub.*_POOL_START/END` 与 `hub.RAM_STATE_START/END`），包含对齐空间。统计 4 个统一资源池：`Code`（240 KiB 动态代码池）、`Data`（64 KiB 数据池，含重定位表与统计界面自身）、`NOR`（1.75 MiB 外部资源池，含 `zh_cn` 字库）和 `State RAM`（7.75 KiB 统一常驻状态池）。32 KiB 共享草稿区、32 KiB SD App Arena、固件堆和运行时 CPU 负载不在池统计范围内。

模块详情按 `ctx.allocations` 归属汇总（`Flash` / `NOR` / `RAM`），包含池外固定区（例如屏保和存储频谱的 `component1` 固定代码区）。公共节点表、屏幕表由 Hub 分配，未重复分摊到各模块，因此各模块的数字之和可能与池用量不同。可用 `uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_bundle --fw 127 --out build/probes/127/hub-usage` 对照中英文完整包和双模块包。探针仅在模拟器内同时设置系统与显示语言字节来验证中文分支。

## 原生模块开发

1. 在 [模块注册表](../tools/apps/app_hub.py)定义 `ModuleSpec`、依赖和安装顺序，提供 `install_bundle(ctx)`。通过 `ctx` 申请资源并登记 `AppDescriptor`。
2. 表、字符串和 RGB565 数据按大端写入。RX 指令按 `dat.word_swap` 处理，每个 32 位字反序。通过[反汇编校验](evidence/rx-decode-audit.md)检查指令边界和跳转。
3. 主菜单入口参考 `sd_loader` 和 `game_2048`，设置项参考 `screensaver`。菜单文字通过[词表](evidence/menu-catalog.md#3-词表)的 `app_translations` 提供。
4. 分别验证模块单独安装、组合安装、重启、两种主题下的进入和退出。对照 `--inspect` 的地址与实际分配，确认退出后原厂页面可继续操作。

### 图形资源

ID-52E LCD 分辨率为 **320×280**，原生位图函数 `0xFFF1023D(h, w, Point*, pixels)` 接受 **Big-Endian RGB565**：
```python
v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
out[j], out[j + 1] = v >> 8, v & 0xFF
```
- **抗锯齿规范**：所有图标、圆角卡片与数字均在 **4× 分辨率**下用 PIL 绘制，再用 `Image.Resampling.LANCZOS` 下采样到目标尺寸，消除锯齿。
- **双主题自动跟随**：运行时读取 **`byte[0xFFA7C3]`（`ss.THEME`：`0 = 亮色白底`，`1 = 暗色黑底`）**，通过 `theme_base + offset` 一套代码无缝切换浅色与深色两套图集。
- **主菜单图标规格**（严格匹配 `0xFFE430D4 -> 0xFFE159A8` 槽位矩形）：
  - 上半图标区：**106×55**（11,660 B）；下半文字区：**106×24**（5,088 B）。
  - 正常态 + 选中态各一套；浅色底为 `(255,255,255)`，深色底为 `(0,0,0)`；上下两部分选中框的圆角矩形坐标需上下无缝衔接。

### 启动、输入与重绘

以下是 52E 1.27 前台应用的典型处理路径。移植时按 `FirmwareProfile` 核对实际位置。

1. **启动清零（`screensaver` 启动链，`0x1A2000+`）**：冷启动清零应用常驻状态，避免脏 RAM 误触发。
2. **按键扫描（`0xFFEAFE2A`）**：未激活态检测入口上升沿；激活态对 `0x4BE1F..0x4BE22` 做边沿检测 `cur & ~prev`，调用 `ss_backlight` 重置屏保计时器，并同步覆盖 `0x4BD73..0x4BD76` 后 `POPM R6-R10; RTS` 吞掉按键。
3. **LCD 脏检查（`0x12B951` 链）**：当 `ACTIVE != LAST_ACTIVE` 或 `SEQ != DRAWN_SEQ` 时返回 `1`。
4. **LCD 渲染（`0x12B732` 链）**：激活态绘制后跳 `0x12B91B`；退出边沿 `1 -> 0` 时清零 `LAST_ACTIVE` 并调用 `0xFFF2D808(0xFFFF)` 全屏脏恢复。

### 验证入口

```sh
uv run --locked --isolated --python pypy3.11 python -m unittest tests.tools.apps.test_app_startup tests.tools.apps.test_app_info tests.tools.apps.test_memory_scope tests.tools.apps.test_sd_loader
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_bundle --fw 127
```

检查冷启动时的状态初始化、主菜单方向键与回绕、按键释放、LCD 重绘、应用退出与重入。屏保和存储频谱分别见[屏保计时](evidence/screensaver-127.md)与[频谱采样](evidence/memory-scope-127.md)。

## 52E 1.27 固件地址速查

| 类别 | 地址（VA / 偏移） | 含义 / 签名 |
| :--- | :--- | :--- |
| **系统状态** | `0x3D932` (`0x3BBD4 + 7518`) | `u16` 当前界面/菜单 ID（`1` = 主菜单九宫格） |
| **系统状态** | `0xFFA7C3`（`ss.THEME`，推荐） | `u8` LCD 实时主题标志（`0` = 亮色白底，`1` = 暗色黑底） |
| **系统状态** | `0x3D686` | `u8` Display 菜单背景色设置（`0` = Black 暗色，`1` = White 亮色，与上者相反） |
| **系统状态** | `0x51FF0`（ROM 偏移） | `u32` 运行时 Heap RAM 起点指针（原始 `0x5F300`） |
| **外部总线** | `0x05000000..0x05FFFFFF` | `component4.bin` 外部 16 MiB 并行 NOR Flash 直映区间（`0x05D40000` 起推荐作资源池） |
| **主菜单** | `0x01FD38`（ROM 偏移） | `menu[0]` 描述符 `{u8 cnt, 3x pad, u32 items_ptr, u32 flags}` |
| **主菜单** | `0x44300` / `0x44304` / `0x44308` | `u16` 当前光标索引 / 最大索引 (`cnt-1`) / 总项数 (`cnt`) |
| **主菜单** | `0x47691` | 运行时已过滤的菜单条目数组（3 B/项：`{u8 type, u16 id}`） |
| **主菜单** | `0xFF800A` / `0xFF800C` / `0xFF800D..15` | 当前页码 (`0/1`) / 页内选中槽位 (`0..8`) / 9 槽位图标 ID |
| **主菜单代码** | `0xFFE78975` / `0xFFE7898F` / `0xFFE789FB` | 主菜单分页构建器 / 总数立即数 / 图标 ID 写入点 |
| **主菜单代码** | `0xFFE9F713` / `0xFFE9F741` / `0xFFE9F74F` | 九宫格方向键处理器 / `RIGHT` 上限 / `LEFT` 反向回绕目标 |
| **主菜单代码** | `0xFFF2E0D6` / `0xFFF2E162` | 主菜单 LCD 渲染循环 / 单槽位绘制分发点（`R14`=图标 ID） |
| **按键矩阵** | `0x4BE1F` (KS0) | `bit0(1)=MODE`, `bit1(2)=LEFT`, `bit2(4)=MENU` |
| **按键矩阵** | `0x4BE20` (KS1) | `bit0(1)=DOWN`, `bit1(2)=ENT`, `bit2(4)=UP` |
| **按键矩阵** | `0x4BE21` (KS2) | `bit0(1)=M_CALL`, `bit1(2)=RIGHT`, `bit2(4)=V_MHZ` |
| **按键矩阵** | `0x4BE22` (KS3) | `bit0(1)=QUICK`, `bit2(4)=MAIN` |
| **按键 Hook** | `0xFFEAFE2A` / `0x4BD73..0x4BD76` | 按键扫描主循环入口（6 B）/ 固件上一帧按键防抖缓冲 |
| **LCD API** | `0xFFF1023D(h, w, Point*, rgb565_ptr)` | 原生 RGB565 位图绘制（`Point = {u16 x, u16 y}`，支持直读 `0x05xxxxxx`） |
| **LCD API** | `0xFFF11CB9(color_id, rect_ptr)` | 矩形填充/清屏（`0x22, 0xFFE159A8` 为全屏背景） |
| **LCD API** | `0xFFE89B03()` / `0xFFF2D808(0xFFFF)` | 请求 LCD 刷新 / 标记全屏脏强制重绘 |
| **LCD Hook** | `0x12B951` / `0x12B732` / `0x12B91B` | LCD 脏检查 / LCD 渲染分发 / 渲染完成跳出点 |
| **屏保辅助** | `screensaver`（`0x1A2000..0x1A9FFF`） | 启动初始化清零链入口 / `ss_backlight` 重置 Screen Saver 空闲计时器 |
