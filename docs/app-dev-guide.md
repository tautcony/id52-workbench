# ID-52E (v1.27) 多应用二次开发与架构规划指南

本文档基于 `52E127.dat` 上完成 **Screen Saver → Memory Scope → 双主题主菜单 2048 游戏** 的实测经验，面向**后续持续、增量添加多个原生 RX71M 应用**的长期演进目标，完整定义：**空间容量账本（能用多少/会用多少）、内存与资源分层规划、应用间区隔机制、自描述识别规范、增量更新流程**，以及标准开发实施步骤与避坑清单。

---

## 1. 空间容量账本：能用多少 & 会用多少

### 1.1 物理存储与当前实测占用（ID-52E v1.27）

基于 `52E127.dat`（`component1.bin` VA 基址 `0xFFE00000`，2 MiB；`component4.bin` 外部 16 MiB 并行 NOR Flash，总线直映 `0x05000000..0x05FFFFFF`），当前 App Hub 统一对齐分区账本（v1.22–v1.27 通用）如下：

| 存储介质 | 物理范围（偏移 / VA） | 分区总容量 | 布局角色与典型占用 | 长期规划角色 |
| :--- | :--- | :--- | :--- | :--- |
| **`component1.bin` 尾部**（片内 Code Flash） | `0x1A0000..0x1FC000`<br>(`0xFFFA0000..0xFFFFC000`) | 376,832 B<br>(368.00 KiB) | `0x18FE00..0x19FFFF` 原厂增长缓冲 (64.50 KiB)<br>`0x1A0000..0x1A0FFF` App Table (4 KiB)<br>`0x1A1000..0x1A1FFF` Hub 数据与分发预留 (4 KiB)<br>`0x1A2000..0x1AFFFF` Screen Saver / Memory Scope 固定区 (56 KiB)<br>`0x1B0000..0x1BFFFF` **Data Pool** (64 KiB)<br>`0x1C0000..0x1FBFFF` **Code Pool** (240 KiB) | **仅放可执行代码 + 底座 Hub + 重定位常量/字符串**（大图形资源一律放 `component4`） |
| **`component4.bin` Bank 1 尾部**（外部 NOR） | `0xD40000..0xEFFFF0`<br>(`0x05D40000..0x05EFFFF0`) | 1,834,992 B<br>(1.75 MiB) | `0xD3808C..0xD3FFFF` 原厂增长缓冲 (31.86 KiB)<br>`0xD40000..0xEFFFF0` **统一 NOR Pool**（含 `zh_cn` 字库、屏保 Logo、2048 图集与 `sd_loader` 图标）<br>`0xEFFFF0..0xEFFFFF` Bank 1 启动版本标记（禁写） | **多应用图形、图标、音视频、字库主仓库**（`0xFFF1023D` 零拷贝直绘） |
| **`component4.bin` 其余空洞**（外部 NOR） | `0x003CD8..0x01FFF0` (112.77 KiB)<br>`0xF8A5AE..0xF9FFF0` (86.56 KiB)<br>`0xFA0000..0xFBFFF0` (127.98 KiB)<br>`0xFC0000..0xFFFFF0` (255.98 KiB) | 597,306 B<br>(583.31 KiB) | 未使用（`0xFFFFF0..0x1000000` 为 `"ICOM INC 2020.07"` 标记，禁写） | 扩展资源池（需跨 Bank/区段管理） |
| **片内 Heap RAM**（RX71M SRAM） | `0x5F300..0x7D300`<br>（堆起点指针 `0x51FF0 -> 0x76000`） | 122,880 B<br>(120.00 KiB) | `0x5F300..0x63FFF` 原厂增长缓冲 (19.25 KiB)<br>`0x64000..0x6BFFF` **Zone 3** 共享草稿区 (32 KiB)<br>`0x6C000..0x73FFF` **SD App Arena** (`APP_LOAD_BASE`, 32 KiB)<br>`0x74000..0x740FF` **Zone 1** Hub 控制块 (256 B)<br>`0x74100..0x75FFF` **Zone 2** **State RAM 池** (7.75 KiB)<br>`0x76000..0x7D2FF` 原厂弹性动态堆 (28.75 KiB) | Hub 控制块 + 各应用常驻状态 + **前台互斥共享工作区 + SD `.APP` 执行区** |
| **外部 PSRAM (IC28)** | `0x07000000..0x071FFFFF` | 2 MiB | 固件音频/缓冲共用 | 按需实测 |
| **EEPROM 设置槽** | `0x3D71C..0x3D723` | 8 B | `0x3D71C` Screen Saver (1 B) | 1 字节开关类配置；多应用大数据需扩展专用保留页 |

### 1.2 核心教训与容量预算模型（会用多少？）

双主题 2048 的数据直接揭示了多应用扩展的最大瓶颈：
- **代码极小**：2048 全套逻辑 + 双主题渲染 + 菜单/按键钩子仅 **1,638 B（1.60 KiB）**。
- **未压缩位图极大**：双主题 RGB565 图集占了 **304,320 B（297.19 KiB，占 99.46%）**，直接把 `component1.bin` 尾部吃掉 70%，只剩 30 KiB。

**结论：只要执行「代码留 `component1`，资源进 `component4`」分离策略，空间就不再是瓶颈。** 按单个典型应用的真实消耗估算：

| 应用类型 | `component1` 代码消耗 | `component4` 资源消耗（双主题） | 片内常驻 RAM | 前台共享 RAM | 可容纳规模（估算） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **纯工具类**（摩斯练习、亚音/频偏计算、网格坐标转换） | 1.5 – 4 KiB | 16 – 34 KiB（仅主菜单双主题图标） | 16 – 64 B | 1 – 4 KiB | **50+ 个** |
| **轻量棋牌/益智**（2048、贪吃蛇、俄罗斯方块、扫雷） | 2 – 6 KiB | 60 – 300 KiB（RGB565）或 15 – 60 KiB（调色板压缩） | 32 – 128 B | 2 – 16 KiB | **15 – 40 个** |
| **重图形/交互工具**（频谱瀑布图、地图/指南针、多页仪表） | 6 – 16 KiB | 150 – 400 KiB | 64 – 256 B | 16 – 32 KiB | **5 – 10 个** |

> 将双主题 2048 的 304 KiB 图集迁往 `component4.bin` 后，`component1.bin` 尾部可用空间会立刻从 **30 KiB 恢复到 ~334 KiB**，同时 `component4.bin` 还有 **1.80 MiB+** 可供后续 10–20 个重图形应用使用。

---

## 2. 内存与资源的四层规划方案

### 2.1 `component1.bin`（Code Flash）：Code-First 线性布局

严格禁止再向 `component1.bin` 塞入大体积 RGB565 图集。建议按下表划定长期分区：

```text
0x18FE00 .. 0x19FFFF  (64.50 KiB) : 原厂增长安全缓冲（保持 0xFF）
0x1A0000 .. 0x1A0FFF  (  4 KiB)   : AppTableHeader (32 B) + 最多 31 个 AppDescriptor (64 B/项，64 KiB 对齐)
0x1A1000 .. 0x1A17FF  (  2 KiB)   : Hub 共享数据（重定位主菜单表、方向表等）
0x1A1800 .. 0x1A1FFF  (  2 KiB)   : Hub 分发代码预留
0x1A2000 .. 0x1AFFFF  ( 56 KiB)   : Screen Saver (0x1A2000..0x1A9FFF)、Memory Scope (0x1AA000..0x1AAFFF) 与重定位设置表
0x1B0000 .. 0x1BFFFF  ( 64 KiB)   : 统一 Data / String Pool（64 KiB 对齐，按 16 B 分配对齐）
0x1C0000 .. 0x1FBFFF  (240 KiB)   : 统一 RX Code Pool（256 KiB 对齐，按 256 B 线性追加）
0x1FC000 .. 0x1FFFFF  ( 16 KiB)   : 原厂 Bootloader（禁写）
```

- **对齐规则**：每个应用代码段按 `0x100`（256 B）对齐，便于 `objdump` 反汇编定位与独立校验。
- **端序铁律**：所有指针/常量表在未 swap 的 `image`（Big-Endian）写入；所有 RX 机器码在 `dat.word_swap(image)` 后的 `rx` 写入。

### 2.2 `component4.bin`（外部 NOR Flash，`0x05000000`）：资源主仓库

ID-52E 的 `component4.bin` 是**内存映射的并行 NOR Flash（`0x05000000..0x05FFFFFF`）**，CPU 可像读普通 ROM 一样直接按指针读取，甚至可直接把 `0x05xxxxxx` 地址传给原生位图函数 `0xFFF1023D(h, w, Point*, pixels)` 实现**零拷贝绘制**。

建议将 `component4.bin` Bank 1 尾部（扣除中文汉化字库后的安全区间）划为统一 **Resource Pool**：

```text
0xD3808C .. 0xD3FFFF  (31.86 KiB) : 原厂增长安全缓冲（保持 0xFF）
0xD40000 .. 0xEFFFEF  ( 1.75 MiB) : 统一 NOR Resource Pool（64 KiB 对齐，按 4 KiB 扇区分配；含 zh_cn 字库、各模块资源包）
0xEFFFF0 .. 0xEFFFFF  (     16 B) : Bank 1 启动版本标记（禁写）
0xFA0000 .. 0xFBFFF0  (  128 KiB) : 扩展资源池 B（Bank 3）
0xFC0000 .. 0xFFEFFF  (  252 KiB) : 扩展资源池 C（避开末尾 0xFFFFF0 原厂标记）
```

**资源瘦身建议（当应用数量增多时）**：
1. **默认方案（最快、代码最省）**：直接存 Big-Endian RGB565 到 `component4.bin`，按 `4 KiB` 对齐，调用 `0xFFF1023D` 零拷贝渲染。
2. **中度压缩（体积降 50%–75%）**：使用 **4bpp（16 色）或 8bpp（256 色）调色板索引 + 简易 RLE** 存放在 `component4.bin`，由 App Hub 提供一个 80 字节的公共解码函数，按行/按块解到前台共享 RAM 后再调用 `0xFFF1023D`。例如双主题 2048 图集（304 KiB）用 8bpp+RLE 可压缩至 ~45 KiB。
3. **动态着色（体积减半）**：纯色块/文字类 UI 仅存 1 套灰度 Alpha 模板，运行时按 `0xFFA7C3` 主题标志查亮/暗色表渲染。

### 2.3 片内 Heap RAM（`0x5F300..0x7D300`）：三区隔离 + 前台互斥复用

不要让每个应用各自申请几 KiB 永久常驻 RAM。由于手持机同一时间**只会运行 1 个前台 Homebrew 应用**，RAM 划分为 3 个明确区域，并由构建器统一将 `0x51FF0`（原厂堆起点）推到三区之后：

```text
0x5F300 .. 0x63FFF  (19.25 KiB) : 原厂增长安全缓冲（对齐至 16 KiB 边界 0x64000）
0x64000 .. 0x6BFFF  (   32 KiB) : [区 3] Foreground Shared Scratchpad（16 KiB 对齐；前台互斥共享工作区 / sd_loader 缓冲）
0x6C000 .. 0x73FFF  (   32 KiB) : SD App Execution Arena（APP_LOAD_BASE，16 KiB 对齐；sd_loader 加载 .APP 代码与 .bss）
0x74000 .. 0x740FF  (    256 B) : [区 1] App Hub 控制块（16 KiB 对齐）
0x74100 .. 0x75FFF  ( 7.75 KiB) : [区 2] Per-App 常驻状态池（256 B 对齐，按 4 B 分配）
                                  Screen Saver @ 0x74100 (16 B), Memory Scope @ 0x74110 (496 B),
                                  sd_loader @ 0x74300 (128 B), 2048 @ 0x74380 (48 B)
0x76000 .. 0x7D2FF  (28.75 KiB) : 交还原厂固件动态堆（4 KiB 对齐，ROM 0x51FF0 -> 0x76000）
```

**收益**：
- 所有内置模块常驻状态统一收口进 7.75 KiB **State RAM 池**，不再单独占用 `Fixed RAM`；
- 前台共享工作区（32 KiB）与 `sd_loader` 动态应用 Arena（32 KiB）物理隔离，运行时互不踩踏；
- 为原厂固件保留 19.25 KiB 静态缓冲与 28.75 KiB 动态堆余量。

### 2.4 EEPROM 持久化规划

- **轻量配置（1 字节开关）**：可继续使用原厂未用设置区 `0x3D71D..0x3D723`（剩 7 B）。
- **多应用持久化数据（最高分、用户偏好、校准参数）**：先在模拟器中验证 EEPROM 末尾未触碰页（确保冷重启及全菜单操作均不覆盖），划分一块 **256–512 B** 的定长槽位表（每槽 16 B 或 32 B），**禁止裸写偏移**，必须带 Header 与 CRC16（见第 4.3 节）。

---

## 3. 应用间怎么区隔（防冲突架构）

随着应用从 1 个增加到 N 个，**不能再让每个应用各自去 Patch 原厂地址**（例如各自去改 `0xFFEAFE2A`、`0x12B951`、`0x12B732`、`0x12E162`、`0x789FB`）。应升级为 **「底座 Hub + 应用插件」** 两层解耦架构：

### 3.1 运行时解耦：App Hub 底座（原厂固件只 Hook 一次）

底座补丁（`tools/apps/app_hub.py`）独占所有原厂 Hook 点，外部应用**严禁直接修改任何原厂指令**：

| 原厂 Hook 点 | 底座 Hub 的唯一职责 | 应用插件需要做什么 |
| :--- | :--- | :--- |
| `0x1A2000`（冷启动） | 清零 Hub 控制块 + 遍历 `AppDescriptor` 依次清零各应用常驻状态区 | 只在清单中声明 `state_size` |
| `0xFFE7898F / 9FB`、`0xFFE9F741 / 4F`、`0xFFF2E162`（主菜单） | 根据注册应用数量自动扩充主菜单项、映射图标 ID、按 `0xFFA7C3` 主题绘制图标 | 只提供 `icon_light/dark` 与 `label_light/dark` 指针 |
| `0xFFEAFE2A`（按键扫描） | 未激活时检测主菜单选中项 + `ENT` 上升沿 → 置 `ACTIVE_APP_ID`、清空 32 KiB 共享工作区、调 `app.on_enter()`；激活时统一做边沿检测 `cur & ~prev`，传位掩码给 `app.on_key(edge_mask)`，统一重置屏保 `ss_backlight`（`screensaver` `0x1A2000..0x1A9FFF`）并吞掉按键 | 只实现纯函数 `on_key(edge_mask)`；返回退出码即自动退出 |
| `0x12B951 / 0x12B732`（LCD 刷新） | 当 `ACTIVE_APP_ID != 0` 且脏标志置位时调用 `app.on_render(theme)`；退出边沿 `N -> 0` 时统一调 `0xFFF2D808(0xFFFF)` 恢复电台原画面 | 只实现 `on_render(theme)` |

### 3.2 入口槽位扩展：超过 8 个应用怎么办？

- **1 ~ 8 个应用（直挂模式）**：直接追加到主菜单第 2 页 `Slot 1..8`（图标 ID `11..18`，光标 `10..17`）。注意当总数 `> 15`（第 6 个新增应用起）时，`0xFFE7898F` / `0xFFE9F741` / `0xFFE9F74F` 的 4-bit 立即数上限（15）会溢出，需由 Hub 改为跳转到尾部执行 `mov.l #imm8` / `cmp #imm8`。
- **9+ 个应用（Launcher 折叠模式）**：主菜单第 2 页只保留常用前 7 个图标 + 第 8 格固定放一个 **`APPS` 应用抽屉图标**；点击 `APPS` 进入底座自带的滚动列表界面，可无限挂载任意数量的应用，不再受主菜单九宫格槽位限制。

### 3.3 构建期硬隔离：集中分配器 + 三重静态校验

所有应用通过统一声明（`AppSpec`）交给总构建器 `tools/apps/app_hub.py`，由构建器自动分配地址，**禁止手工硬编码相邻应用的绝对偏移**：
1. **区间重叠断言**：记录每一块 `(region, start, end, owner)`，任何两块区间交叉立即终止构建。
2. **原厂空洞断言**：写入前校验目标区间全为 `0xFF`（防止误踩原厂代码/数据或汉化字库）。
3. **机器码反汇编门禁**：自动调用 `build/toolchain/rx-build/binutils/objdump` 检查整个注入代码池，要求 `0` 条 `*unknown*` 指令。

---

## 4. 怎么去识别（三层自描述元数据规范）

为了让**固件运行时、PC 端构建/检查工具、以及未来升级脚本**都能准确识别“当前固件装了哪些应用、各自版本、占了哪些地址、资源是否匹配”，定义三层固定格式 Header：

### 4.1 ROM 端：App Table Header（固定置于 `0x1A0000`）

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
    uint16_t app_id;             // 全局唯一不可变 ID (1=ScreenSaver, 2=MemScope, 3=2048, 4=...)
    uint16_t flags;              // bit0=主菜单显示, bit1=支持双主题, bit2=使用EEPROM, bit3=使用Scratchpad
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
    uint32_t icon_table_addr;    // 指向 {ico_l, ico_l_sel, lbl_l, lbl_l_sel, ico_d, ...}
};
```

**识别能力**：
- **PC 端一键盘点**：工具只需读取 `component1[0x1A0000:]` 校验 `"ID52APPS"` + CRC32，即可输出任意 `.dat` 文件中所有已装应用的 ID、名称、版本、代码/NOR/RAM 占用与剩余空间。
- **电台端自检**：未来可在 `APPS` 抽屉或 `About` 界面直接遍历 `0xFFFA0000` 打印已装补丁清单与版本号。

### 4.2 NOR 端：Resource Pack Header（每个应用资源块开头 32 B）

```c
struct NorResHeader {            // 32 bytes
    char     magic[8];           // "ID52RES\0"
    uint16_t app_id;             // 必须与 AppDescriptor.app_id 一致
    uint16_t res_ver;            // 资源格式/图集版本号
    uint32_t total_size;         // 资源总字节数（含 Header）
    uint32_t theme_stride;       // 单套主题步长（0 表示单主题）
    uint32_t flags;              // bit0=RGB565直绘, bit1=8bpp+RLE
    uint32_t reserved;
    uint32_t data_crc32;         // 资源体 CRC32
};
```

运行时或刷机前可核对 `AppDescriptor.app_id == NorResHeader.app_id`，避免错配资源导致花屏。

### 4.3 EEPROM 端：持久化数据槽（防升级脏读）

```c
struct EepromAppSlot {           // 16 bytes（或 32 bytes）
    uint16_t magic;              // 0x52A5
    uint16_t app_id;             // 归属应用 ID
    uint8_t  schema_ver;         // 数据结构版本（结构体变更时递增）
    uint8_t  payload_len;        // 有效字节数
    uint8_t  payload[8];         // 实际数据（如 u32 best_score + u32 flags）
    uint16_t crc16;              // CRC16-CCITT
};
```

应用启动读取 EEPROM 槽时，若 `magic`、`app_id`、`schema_ver` 或 `crc16` 任一不匹配，自动按默认值初始化并回写，绝不会因为旧版或未初始化 EEPROM 造成崩溃。

---

## 5. 怎么去更新（补丁叠加、版本升级与跨固件迁移）

### 5.1 推荐主流程：统一 App Hub 底包重放（Rebuild-from-Base）

从未修改的原厂 DAT 重建所选模块。`--base` 指定底包，省略时使用 `52E127.dat`。输出默认取底包文件名去掉扩展名，写入 `build/bundles/<底包名>-bundle.dat`。相同底包的多种组合可用 `--out` 分开保存。汉化模块仅支持 1.27。统一安装入口已接入 `python3 tools/id52.py bundle`，内置依赖排序、防重叠记账、CRC32 生成、Bank 1 版本号按内容自动哈希（如 `3.31 -> 3.31.4b5`），并自带原生菜单状态页 `app_info`（`SET -> Others -> Information -> App Hub`）：

```bash
# 查看全部可选模块与依赖关系
python3 tools/id52.py bundle --list

# 使用默认底包构建全部模块
uv run --locked id52 bundle --all

# 改用 1.26，输出 build/bundles/52E126-bundle.dat
uv run --locked id52 bundle --base 52E126.dat --with sd_loader

# 按需添加或跳过模块（自动补齐或级联跳过依赖）
uv run --locked id52 bundle --with zh_cn,game_2048,app_info --out build/scratch/custom.dat
uv run --locked id52 bundle --skip screensaver --out build/scratch/zh-info-only.dat

# 盘点与校验任意 .dat 中的所有模块、地址、NOR CRC32 与剩余空间
python3 tools/id52.py bundle --inspect build/bundles/52E127-bundle.dat

# 端到端模拟器回归验证（全量 + 跳过模块）
PYTHONPATH=. python3 tools/analysis/probe_bundle.py
```

**日常增/删/改操作方式**：
- **新增应用**：在 `tools/apps/app_xxx/` 编写独立包（不依赖其他应用地址）→ 在 `tools/apps/app_hub.py` 注册 → 运行构建器自动重新排布地址、校验反汇编、跑通模拟器回归测试并输出新 `.dat`。
- **升级单个应用**：只改该应用的代码或图片资源（递增 `app_ver`，若 EEPROM 结构有变则递增 `schema_ver`）→ 重新运行构建器，其他应用代码与逻辑零改动。
- **卸载单个应用**：在 `bundle.json` 中设 `"enabled": false` → 重建后该应用占用的 Code / NOR / RAM 自动回收，**不留空洞碎片**；该 `app_id` 在注册表中标记为 retired，永不复用，避免误读旧 EEPROM 数据。

### 5.2 局部热更新（In-Place Patch）的适用场景与边界

在开发调试或仅替换美术素材时，可支持对已生成 `.dat` 做**同槽位热替换**，但需满足严格前提：
- **允许热替换**：
  1. 仅修改 `component4.bin` 中的图形/主题资源，且新体积 `<= 原 nor_res_size`（按 `4 KiB` 扇区补 `0xFF`，同步更新 `NorResHeader.data_crc32`）。
  2. 仅修改单应用代码实现，且新代码长度 `<= 原 code_size`、函数入口表偏移不变（更新 `AppTableHeader.table_crc32` 后重新计算 `.dat` 校验和）。
- **必须走底包重放**：新增/删除应用、代码膨胀超出原分配槽、修改 `App Hub` 底座、增减主菜单槽位。

### 5.3 原厂固件升级迁移（如 v1.27 → 新版原厂固件）

为避免未来原厂发布新版固件时所有应用全部重写，把第 8 节中的所有原厂硬编码地址抽离到一个固件配置表（如 `fw_profiles/id52e_127.py`）：
- **应用层代码**只调用 Hub 暴露的统一接口（`on_enter / on_key / on_render`）和固件符号表（`LCD_BLIT`, `THEME_FLAG`, `LCD_REFRESH`）；
- 迁移新版本原厂固件时，**只需重新定位一份 `fw_profile` 符号表（约 20 个地址）**，即可让所有已开发的 Homebrew 应用一键重新编译并运行在新版固件上。

### 5.4 App Hub 的 Bank 1 启动校验

ID-52E 1.22、1.23、1.25、1.26、1.27 的原厂 component1 都有多份 `DX3867 V3.31`。启动检查使用夹在 `1.00` 与 `1.80` 之间的 16 字节标记。其文件偏移在 1.22 为 `0x54377`，在 1.23 为 `0x543AB`，在 1.25、1.26 和 1.27 为 `0x5444F`。写包和检查都按上下文定位，并将这个值与 DAT 头和 component4 的 `0xEFFFF0` 比对。

1.22 使用旧偏移写入 `3.31.01` 会覆盖 `PLAYER SET` 文本，启动标记仍是 `3.31`。同一份 ICF 转换的 EEPROM、对应版本的 DSP、冷启动 6500 ticks，原厂包停在主界面，错误包进入页面 182，提示重新更新固件。App 表和 NOR 资源 CRC 均可通过。修正后四模块包可正常启动。另一个独立问题是 1.22 的 `0xFFEA4402` 写 R1，随后 `MOV.B R6,[R14]` 仍需原始 R14。启动链必须保存它。用 `uv run --locked python -m unittest tests.tools.apps.test_app_startup tests.tools.id52.test_update_check` 对照原厂指令和标记。

在仓库根目录运行以下命令复测 1.22，将两处版本号换为 123、125、126 或 127 可复测对应版本。第一条命令生成四模块 DAT（1.27 还包含 `zh_cn`） 并验证屏保、2048 和 App Hub。第二条从同一包冷启动，对比 VFO 与 MR，检查旋钮移动、单次与连续扫描。截图保存在 `build/probes/<版本>/bundle/`。模拟器直接加载组件，未覆盖实机升级和掉电恢复。

```sh
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_bundle --fw 122
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_memory_scope --bundle 122
```

五版均通过了相同的 Memory Scope 对照。在 `scope_disp1 + 4` 采集返回值，VFO 模式从 145.935 MHz 起按 5 kHz 步进，覆盖槽位 0 至 30。MR 模式返回 146.010 MHz 和 440.000 MHz，DIAL +1 后从槽位 15、16 移到 14、15。启动扫描后再观察 2000 ticks，单次模式没有新采样，连续模式仍返回这两个频道。若第一条命令用 `--out` 指定了独立目录，第二条命令要同时传入 `--dat 目录/id52-bundle.dat`。

### 5.5 在 App Hub 查看空间使用

安装 `app_info` 后，在 `SET → Others → Information → App Hub → Pool Usage`（中文界面为「本机信息 → 扩展模块 → 空间使用」）按 ENT。第 1 页列出已用字节，第 2 页列出剩余字节。按上下键翻页，按左键返回。选中任一已安装模块按 ENT 可查看版本，以及该模块在片内 Flash、外部 NOR 和 RAM 中的预留字节数。未安装的模块只有状态行。

数据取自打包时的分配记录（动态读取 `hub.*_POOL_START/END` 与 `hub.RAM_STATE_START/END`），包含对齐空间。统计 4 个统一资源池：`Code`（240 KiB 动态代码池）、`Data`（64 KiB 数据池，含重定位表与统计界面自身）、`NOR`（1.75 MiB 外部资源池，现已包含 `zh_cn` 字库）和 `State RAM`（7.75 KiB 统一常驻状态池，已移除旧版 `Fixed RAM` 行）。32 KiB 共享草稿区、32 KiB SD App Arena、固件堆和运行时 CPU 负载不在池统计范围内。

模块详情按 `ctx.allocations` 归属汇总（`Flash` / `NOR` / `RAM`），包含池外固定区（例如屏保和存储频谱的 `component1` 固定代码区）。公共节点表、屏幕表由 Hub 分配，未重复分摊到各模块，因此各模块的数字之和可能与池用量不同。可用 `uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_bundle --fw 127 --out build/probes/127/hub-usage` 对照中英文完整包和双模块包。探针仅在模拟器内同时设置系统与显示语言字节来验证中文分支。

### 5.6 App Hub 模块、`sd_loader` 与 microSD `.APP` 应用逻辑总表

#### 内置 App Hub 模块（固件内打包）

| 模块 slug | 入口与位置 | 核心逻辑与作用 | 资源占用类型 |
| :--- | :--- | :--- | :--- |
| `zh_cn` | 系统层 Hook（仅 v1.27） | 简体中文界面与字库替换，重定位字符串入 Data Pool，字库入 NOR Pool（`0xD40000+`） | Data Pool + NOR Pool |
| `screensaver` | `SET -> Display` | PLUS 屏幕保护（空闲计时、亮屏/唤醒钩子、Logo 迁入 NOR） | 固定 Flash (`0x1A2000..`) + NOR + State RAM (16 B) |
| `mem_scope` | 存储频道频谱快捷键 | PLUS 存储频道频谱（VFO/MR 扫描、单次/连续模式） | 固定 Flash (`0x1AA000..`) + State RAM (496 B) |
| `sd_loader` | 主菜单第 2 页 `SD Apps` / `App Hub -> SD App Loader` | 扫描 `C:\ID-52\Apps\*.APP`，校验 80 B 头（`ID52SD1\0`、ABI v1、能力掩码、CRC32），加载到 32 KiB SRAM Arena（`0x6C000..0x73FFF`），管理文件/目录句柄（最多 4 文件 + 2 目录）及统一生命周期回调 | Code Pool (6 KiB 预留) + Data Pool (`HostApiTable` 136 B + 8x8 字体) + NOR (PackBits16 图标) + State RAM (128 B) |
| `game_2048` | 主菜单第 2 页 `2048` | 双主题 2048 益智游戏（跟随 `0xFFA7C3` 切换亮/暗主题，PackBits16 图集在 NOR） | Code Pool + NOR + State RAM (48 B) |
| `app_info` | `SET -> Others -> Information -> App Hub` | 原生菜单状态页，动态显示 4 个统一池（`Code`/`Data`/`NOR`/`State RAM`）已用/剩余及各模块 `Flash`/`NOR`/`RAM` 归属 | Data Pool（必装） |

#### microSD 动态应用（`sd_loader` ABI v1，`C:\ID-52\Apps\*.APP`）

所有 `.APP` 文件均通过 `id52 sd-app` 构建并打包至 `build/sd_apps/`（可同时生成测试 FAT16 镜像 `id52-sd-apps.img`），零 Flash/NOR 占用，运行时复用 `0x6C000..0x73FFF` 的 32 KiB SRAM Arena，并通过 `HostApiTable`（136 B，34 项）调用宿主 UI、协同 Tick、受管 FS、EEPROM 与 SPI Flash 接口。

| 应用文件 | 构建源码 | 所需能力 (`required_caps`) | 核心逻辑与交互 |
| :--- | :--- | :--- | :--- |
| `HELLO.APP` | `tools/apps/sd_loader/demo_app.py` | `CAP_CORE_UI` | ABI v1 参考示例：在 SRAM Arena 中运行并回调 `fill_strip`/`blit_strip`/`draw_text`，实现 `[UP/DN]` 计步、`[ENT]` 归零、`[L/R]` 切色、`[VFO]` 退出，并验证 `.bss` 清零与 `on_exit` 退出原因记录 |
| `SD_FILES.APP` | `tools/apps/sd_files/` | `CAP_CORE_UI \| CAP_FS_READ \| CAP_FS_WRITE` | SD 卡文件管理器（v2.0.0）：支持目录浏览（最多 128 项、16 层返回栈）、HEX/TEXT 双模式文件查看（`[MENU]` 切换，`[UP/DN]`/`[L/R]` 翻页/跳转）、以及带二次确认的文件/空目录删除 |
| `SD_DUMP.APP` | `tools/apps/storage_dump/` | 全部 6 项（`CORE_UI`/`TICK`/`FS_READ`/`FS_WRITE`/`EEPROM`/`SPI_FLASH`） | 全存储空间转储工具（v1.3.2）：转储至 `C:\ID-52\Dump\`；默认 **NVM 模式** 10 个文件（~36.82 MiB：`DIAG.BIN`、`OPT_MEM.BIN`、`FCU_FW.BIN`、`DATAFLSH.BIN`、`EEPROM.BIN`、`CODE_LO/HI.BIN`、`NOR_P0/P1.BIN`、`SPI_NOR.BIN`），`[UP/DN]` 可切 **NVM+RAM 模式** 13 个文件（增加 `RX_RAM.BIN`、`ECCRAM.BIN`、`EXT_SRAM.BIN`，~39.35 MiB）；界面显示 SPCC 状态与可显隐 OSIS ID（`[MENU]`），遇 SPI 总线超时或 Data Flash 校验错误非致命跳过并写 `.ERR` 日志 |

---

## 6. 新增一个原生应用的标准实施路径（6 步法）

参考实现：`tools/apps/game_2048/`（补丁构建）与 `tools/analysis/probe_2048.py`（端到端模拟器验证）。

### Step 1：分配空间并做空闲区断言
在应用清单/脚本顶部显式声明代码段、NOR 资源段、常驻 RAM 大小与 EEPROM 槽位；注入前**必须断言目标区域全为 `0xFF`**，并由构建器统一推进 `0x51FF0` 堆起点。

### Step 2：制作双主题图形资源（4× 超采样 RGB565 Big-Endian）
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

### Step 3：接入入口（主菜单第二页 / `APPS` 抽屉 / `SET -> Display`）
- **主菜单第二页**：在 `0x01FD38` 增量追加 `(1, 30)` 占位，更新 `0xFFE7898F`（总数）、`0xFFE9F741`（`RIGHT` 上限）、`0xFFE9F74F`（`LEFT` 回绕目标），并在 `0xFFE789FB`（图标 ID）与 `0xFFF2E162`（图标渲染）分发。
- **系统设置项**：参考 `tools/apps/screensaver/` 挂入 `SET -> Display`。

### Step 4：编写 RX71M 代码与反汇编门禁
- **≤ 3 KiB 轻量逻辑**：可用 Python `RxCode` 汇编器直接生成，零外部构建依赖。
- **> 3 KiB 复杂逻辑 / C 移植**：用 `rx-elf-gcc` + 链接脚本定位到分配的 `code_start`，`-mbig-endian-data` 编译后 `objcopy -O binary` 抽取写入 `rx`。
- **强制门禁**：每次修改机器码后必须对 32-bit swap 后的指令流跑全量反汇编，确保 **0 条 `*unknown*`**：
  ```bash
  build/toolchain/rx-build/binutils/objdump \
    -D -b binary -m rx --adjust-vma=0xFFFC0000 /tmp/app_code_swapped.bin
  ```

### Step 5：接入 4 条核心运行时 Hook（或挂入 App Hub）
1. **启动清零（`screensaver` 启动链，`0x1A2000+`）**：冷启动清零应用常驻状态，避免脏 RAM 误触发。
2. **按键扫描（`0xFFEAFE2A`）**：未激活态检测入口上升沿；激活态对 `0x4BE1F..0x4BE22` 做边沿检测 `cur & ~prev`，调用 `ss_backlight` 重置屏保计时器，并同步覆盖 `0x4BD73..0x4BD76` 后 `POPM R6-R10; RTS` 吞掉按键。
3. **LCD 脏检查（`0x12B951` 链）**：当 `ACTIVE != LAST_ACTIVE` 或 `SEQ != DRAWN_SEQ` 时返回 `1`。
4. **LCD 渲染（`0x12B732` 链）**：激活态绘制后跳 `0x12B91B`；退出边沿 `1 -> 0` 时清零 `LAST_ACTIVE` 并调用 `0xFFF2D808(0xFFFF)` 全屏脏恢复。

### Step 6：构建 `.dat` 与双主题模拟器端到端验证
```bash
python3 -m tools.analysis.probe_2048
```
验收必须同时覆盖：
1. 浅色与深色双主题（建议通过真实菜单 `SET > Display > Background Color > Black` 切换验证）。
2. 状态断言（菜单光标、页面图标数组、应用启动/交互/重开/`BEST` 持久保留/退出恢复）。
3. 导出关键帧 PNG 并逐张视觉检查，确认无错位、残影、前导零/排版瑕疵或主题错配。

---

## 7. 实战踩过的坑与避坑清单

1. **坑 1：`component1.bin` 的 32-bit Word-Swap 字节序**
   - 所有数据（表、字符串、RGB565、指针）写入未 swap 的 `image`（Big-Endian）；所有 RX 机器码写入 `dat.word_swap(image)` 后的 `rx`，最后 `return dat.word_swap(rx)`。
2. **坑 2：手写 RX 机器码隐蔽编码错误**
   - 例如 `a0 89` 实际是 `MOV.L R1, 12[R0]` 而非 `4[R0]`；`RTSD` 易与手写栈偏移冲突，优先用 `POPM + RTS`（`6f .. 02`）。**所有代码修改后必须全量 `objdump` 校验**。
3. **坑 3：主题标志位 `0x3D686` 与 `0xFFA7C3` 极性相反**
   - `0x3D686` 是 Display 菜单设置值（`0 = Black 暗色`，`1 = White 亮色`），而 **`0xFFA7C3`（`ss.THEME`）才是 LCD 渲染器的实时主题标志（`0 = 亮色白底`，`1 = 暗色黑底`）**。应用内判断主题请统一读取 `0xFFA7C3`！
4. **坑 4：主菜单第二页图标可见但光标移不上去**
   - 九宫格导航函数 `0xFFE9F713` 独立硬编码了 `RIGHT` 上限（`0xFFE9F741`）和 `LEFT` 回绕目标（`0xFFE9F74F`），必须与 `0xFFE7898F` 同步更新。遇到类似问题可在 `EmuSession` 对目标 RAM 挂 Python `write_u16` Watchpoint 秒定位 PC。
5. **坑 5：按键穿透与游玩中误触发屏保**
   - 启动瞬间与激活态每帧都必须把 `0x4BE1F..0x4BE22` 同步拷贝到 `PREV_KEYS` 和 `0x4BD73..0x4BD76`，并在按键处理末尾调用 `ss_backlight` 重置 Screen Saver 空闲计时器。
6. **坑 6：退出应用后屏幕残留最后一帧**
   - 必须维护 `LAST_ACTIVE`，在 `1 -> 0` 退出边沿调用 `0xFFF2D808(0xFFFF)` 强制底层电台全屏重绘。
7. **坑 7：把大体积双主题位图塞进 `component1.bin` 导致空间枯竭**
   - 双主题 2048 仅代码 1.6 KiB，图集却占 304 KiB。多应用时代必须把图形资源放入 `component4.bin`（`0x05D40000` 起，总计 1.75 MiB，支持 `0xFFF1023D` 零拷贝直绘）。
8. **坑 8：本地 Python 环境与 `PIL` C 扩展冲突**
   - 始终从仓库根目录运行 `python3 -m tools.analysis.probe_2048`，脚本内使用 `sys.path.append(".venv/lib/python3.12/site-packages")`（后置 `append`），优先加载托管 `python3` 原生 `PIL`。

---

## 8. ID-52E v1.27 常用固件地址速查表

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
