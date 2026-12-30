# ID-52 microSD 应用开发与打包

`sd_loader` v1.1.0 使用 ABI 主版本 1。`.APP` 包含 80 字节文件头、可执行载荷和可选资源。宿主提供 160 字节接口表，应用按使用的能力声明最低表长。在宿主满足要求的设备上，更新应用只需替换卡上的文件。

[ABI 定义](../tools/apps/sd_loader/abi_spec.py)给出字段和调用约定，[加载器验证](sd-loader-freeze.md)列出测试条件与硬件边界。应用以原生 RX 代码运行，CRC32 只能检查数据完整性。

## 1. 架构概览与内存布局

### 1.1 运行期内存分区（Zone 3 缓冲 + 独立 32 KiB App Arena）

App Hub 将原厂动态堆起点（`STOCK_HEAP_START`）推至 `0x00076000`（给原厂 `sbrk` 保留 `0x00076000..0x0007D2FF` = 28.75 KiB），把 **`0x0006C000..0x00073FFF`（32 KiB，16 KiB 对齐）** 划为 `sd_loader` / `.APP` 独占的 **App Execution Arena**，与 Zone 3（`0x00064000..0x0006BFFF`）物理隔离：

| 地址区间 | 大小 | 用途 | 访问约束 |
| :--- | :--- | :--- | :--- |
| `0x0006C000..0x00073FFF` | 32 KiB (`0x8000`) | **App Execution Arena**（`APP_LOAD_BASE`） | 运行态由 `.APP` 独占，依次存放 `[code(swapped) \| rodata(raw) \| .bss(zeroed)]` |
| `0x00064000..0x00064A7F` | 2,688 B | `ENTRY_TABLE`（32 × 84 B） | 浏览态由 Loader 存放目录项，与应用 Arena 物理隔离 |
| `0x00064A80..0x00068FFF` | 17,792 B | 前台共享草稿区中目录表与 LCD 之间的空隙 | 当前加载器布局下供 [NES](evidence/nes.md) 从进入到退出独占。未清零，不属于冻结 ABI 的通用保证，调整缓冲布局时需同步检查 |
| `0x00069000..0x0006B7FF` | 10 KiB (`320×16×2`) | `LCD_BUF`（RGB565 条带缓冲） | **仅允许在 `on_render` 执行期间按条带借用**（供 `fill_strip`/`blit_strip` 或进度条等自绘条带使用）；不得假定跨帧保留内容，且禁止在 `on_render` 之外或越界写入 |
| `0x0006B8C0..0x0006BCBF` | 1 KiB | `HDR_BUF` / `PATH_BUF` / `LINE_BUF` / GRP_FS 缓冲 | Loader 内部使用，应用严禁读写 |
| Zone 2 RAM（动态分配） | 128 B | Loader 状态机与托管句柄表（`SL_STATE_SIZE`） | 保存状态、错误码、4 个文件槽、2 个目录槽、`S_INFLIGHT` 计数与 4 个应用入口地址 |

> 关键约束：`code_size + bss_size <= 0x8000`（32,768 字节）。超过 32 KiB 的图形、音频或查表数据应作为可选尾部 `assets` 打包进 `.APP`（在头部显式声明 `asset_offset`、`asset_size` 与 `asset_crc32`），运行时通过托管的 `API_FN_FS_*` 接口按需流式读取。

### 1.2 加载器状态机、统一生命周期与资源回收

- **启动路径**：
  - `Main MENU 第 2 页 -> SD Apps -> [ENT]`
  - `SET -> Others -> Information -> App Hub -> SD App Loader -> [ENT]`
- **状态流转**：
  `ST_IDLE(0)` -> `ST_LOAD_DIR(1)` -> `ST_BROWSE(2)` -> `ST_LOAD_APP(3)` -> `ST_RUNNING(4)` -> `ST_EXIT_REQUESTED(5)` -> `ST_CLEANUP(6)` -> `ST_LOAD_DIR(1)`（校验、IO 或 `on_enter` 失败进入 `ST_ERR(7)`；若退出清理时仍有未完成 I/O 则进入 `ST_CLEANUP_FAILED(8)` 并禁止复用 Arena）。
- **统一退出与清理语义**：
  - 正常退出（`on_key` 返回 `2`，`EXIT_REASON_NORMAL = 1`）、紧急热键 `[MENU]+[VFO]`（`EXIT_REASON_CHORD = 2`）以及 `on_enter` 失败（`EXIT_REASON_ENTER_FAIL = 3`）全部经由统一清理逻辑 `cleanup_app()`：
    1. 立即清零 `S_TICK_REQ`。
    2. 若且仅若 `on_enter` 曾被调用，保证按 **至多一次** 调用 `on_exit(R1=&HostApiTable, R2=reason)`（被拒绝的坏包永远不会调用 `on_enter` 或 `on_exit`）。
    3. 自动关闭应用遗留的托管文件句柄（最多 4 个）与目录句柄（最多 2 个）。
    4. 若 `S_INFLIGHT != 0`，拒绝释放 Arena 并进入 `ST_CLEANUP_FAILED` 提示重启电台；否则清空入口指针并恢复目录浏览（或在 `on_enter` 失败时保留原始 `S_RC` 进入 `ST_ERR`）。
- **目录扫描规则**：
  - 扫描 `C:\ID-52\Apps\`（PC 上对应 SD 卡根目录 `ID-52/Apps/`），仅收集扩展名为 `.APP`（不区分大小写，支持 FAT 长文件名 LFN）的普通文件。
  - 单条目录项步长 84 字节（`file_size` + `app_ver` + 最大文件名 75 字节 ASCII），最多 32 个；扫描结束后自动预读各 `.APP` 的 80 B 头部并在浏览列表中展示 `vM.m.p`（无效或不可读显示 `---`）；超出 32 个在副标题显示 `+MORE`，文件名超过 75 字节或被截断则跳过并显示 `!LONG`（绝不拿截断名去打开文件）。
  - 仅将确认的 `GRP_FS_EOF`（`0xFFFFB97E`）视为目录结束，其它负返回码保留原始 `S_RC` 并上报 `ERR_READDIR`。

## 2. `.APP` 二进制容器规范（冻结 ABI v1）

单一事实源定义见 `tools/apps/sd_loader/abi_spec.py`（并由 `tools/apps/sd_loader/format.py` 导出），全部头部字段采用 **Big-Endian** 编码。

### 2.1 文件总体布局

```text
[0x00 .. 0x4F]                       80 B  SdAppHeader (Big-Endian)
[0x50 .. 0x50 + code_size - 1]  code_size  Payload = word_swap(_pad4(rx_code)) + _pad4(rodata)
[asset_offset .. EOF]          asset_size  可选尾部静态资源（不加载进 SRAM，由 asset_crc32 单独校验）
```

### 2.2 80 字节 `SdAppHeader` 字段表

| 偏移 | 类型 | 字段名 | 约束与说明 |
| :--- | :--- | :--- | :--- |
| `0x00` | `char[8]` | `magic` | 固定 `"ID52SD1\0"`（`0x49443532 0x53443100`）；旧开发版 `"ID52APP\0"` 一律拒绝 |
| `0x08` | `u16` | `abi_major` | 固定 `1`（`APP_ABI_MAJOR`） |
| `0x0A` | `u16` | `header_size` | 固定 `80`（`APP_HEADER_SIZE`） |
| `0x0C` | `u16` | `flags` | 必须置位 `bit0 = 1`（`APP_FLAG_PRESWAPPED`），未知位必须为 `0` |
| `0x0E` | `u16` | `min_api_size` | 应用所需的最小 `HostApiTable` 字节数（4 字节对齐，范围 `0x18..0xA0`） |
| `0x10` | `u32` | `required_caps` | 所需宿主能力位掩码（`CAP_CORE_UI..CAP_FS_EXT`），必须是 `HOST_CAPS_V1` 子集 |
| `0x14` | `u32` | `code_size` | Payload 总长度（含 4 字节对齐的 `rx_code` 与 `rodata`），须 `> 0` 且为 4 的倍数 |
| `0x18` | `u32` | `bss_size` | 紧随 Payload 之后的 `.bss` 字节数，加载时由 Loader 自动清零；须 `code_size + bss_size <= 0x8000` |
| `0x1C` | `u32` | `off_on_enter` | `on_enter` 相对 `APP_LOAD_BASE` 的字节偏移（须 `< code_size`） |
| `0x20` | `u32` | `off_on_key` | `on_key` 相对 `APP_LOAD_BASE` 的字节偏移（须 `< code_size`） |
| `0x24` | `u32` | `off_on_render` | `on_render` 相对 `APP_LOAD_BASE` 的字节偏移（须 `< code_size`） |
| `0x28` | `u32` | `off_on_exit` | `on_exit` 相对 `APP_LOAD_BASE` 的字节偏移（须 `< code_size`） |
| `0x2C` | `u32` | `asset_offset` | 可选资源在 `.APP` 文件内的起始偏移（无资源时必须为 `0`，有资源时须 `>= header_size + code_size`） |
| `0x30` | `u32` | `asset_size` | 可选资源字节数（无资源时为 `0`） |
| `0x34` | `u32` | `asset_crc32` | 可选资源的 IEEE 802.3 CRC32（无资源时必须为 `0`） |
| `0x38` | `char[16]` | `title` | ASCII 标题（不足 16 B 补 `\0`） |
| `0x48` | `u32` | `app_ver` | 应用版本号（`0x00MMmmpp` = `major<<16 \| minor<<8 \| patch`，默认 `0x00010000` 即 `v1.0.0`），供浏览列表与工具链展示 |
| `0x4C` | `u32` | `crc32` | 标准 IEEE 802.3 CRC32（`zlib.crc32`），覆盖 `header[0x00:0x4C] + payload` |

### 2.3 加载与运行错误码对照（`ST_ERR` / `ST_CLEANUP_FAILED`）

| 错误码 | 常量名 | 屏幕提示 | 常见原因 |
| :--- | :--- | :--- | :--- |
| `1` | `ERR_NO_SD` | `ERR: NO SD CARD DETECTED` | 未插卡或 SDHI 未就绪 |
| `2` | `ERR_OPENDIR` | `ERR: CANNOT OPEN C:\ID-52\Apps` | SD 卡缺少 `ID-52/Apps` 目录 |
| `3` | `ERR_READDIR` | `ERR: DIRECTORY READ FAILED` | 读取目录时返回非 `GRP_FS_EOF` 的负错误码（`RC=` 保留原值） |
| `4` | `ERR_OPENFILE` | `ERR: CANNOT OPEN .APP FILE` | 打开 `.APP` 文件失败 |
| `5` | `ERR_BAD_MAGIC` | `ERR: INVALID .APP HEADER` | 魔数非 `ID52SD1\0`（含旧开发包）、`header_size != 80`、入口偏移或资源元数据非法 |
| `6` | `ERR_BAD_ABI` | `ERR: UNSUPPORTED ABI VERSION` | `abi_major != 1`、非法 `flags` 或 `min_api_size` 超出宿主范围 |
| `7` | `ERR_MISSING_CAPS` | `ERR: MISSING HOST CAPABILITY` | `required_caps` 包含宿主不支持的能力位（`RC=` 显示缺失位掩码） |
| `8` | `ERR_TOO_LARGE` | `ERR: APP EXCEEDS 32KB ARENA` | `code_size` 为 0、非 4 对齐或 `code_size + bss_size > 32768` |
| `9` | `ERR_BAD_CRC` | `ERR: CRC32 CHECKSUM MISMATCH` | 文件损坏或 CRC32 不匹配（`RC=` 显示实算 CRC） |
| `10` | `ERR_ENTER_FAIL` | `ERR: APP ON_ENTER FAILED` | 应用 `on_enter` 返回非 `0` 状态码（`RC=` 保留原值，且已执行 `on_exit` 与清理） |
| `11` | `ERR_CLEANUP_FAIL` | `ERR: CLEANUP FAILED - REBOOT` | 退出清理时仍有未完成 I/O（`S_INFLIGHT != 0`），已锁定 Arena 防止内存破坏 |

## 3. 应用 ABI 契约与 `HostApiTable` v1

### 3.1 四个必须实现的入口点

所有入口均在 `APP_LOAD_BASE + off_*` 处通过 RX71M `JSR` 调用，遵循 RX ABI：**`R1..R5`、`R14..R15` 为 caller-saved；`R6..R13` 为 callee-saved，函数修改前必须 `pushm`/`popm` 保护**。

| 入口函数 | 入参寄存器 | 返回值（`R1`） | 调用时机 |
| :--- | :--- | :--- | :--- |
| `on_enter` | `R1 = &HostApiTable` | `0` = 成功；非 `0` = 失败（触发清理并显示 `ERR_ENTER_FAIL`） | 校验通过、`.bss` 清零后调用一次；应将 `R1` 保存至 `.bss` |
| `on_key` | `R1 = row0`, `R2 = row1`, `R3 = row2`（上升沿位掩码） | `0` = 无变化；`1` = 触发重绘；`2` = 正常退出应用回目录 | 运行态每次检测到按键上升沿时调用 |
| `on_render` | `R1 = &HostApiTable` | 无（`void`） | 进入运行态首帧、按键触发重绘，或上一帧调用 `request_tick` 后调用 |
| `on_exit` | `R1 = &HostApiTable`, `R2 = reason` | 无（`void`） | 退出前保证至多调用一次（`1`=正常、`2`=热键、`3`=`on_enter` 失败）；应释放外设/LED/句柄 |

**按键上升沿位掩码速查**：

- `R1 (row0)`：`bit0` = `MODE`，`bit1` = `LEFT`，`bit2` = `MENU`
- `R2 (row1)`：`bit0` = `DOWN`，`bit1` = `ENT`，`bit2` = `UP`
- `R3 (row2)`：`bit0` = `M_CALL`，`bit1` = `RIGHT`，`bit2` = `V_MHZ (VFO)`

### 3.2 `HostApiTable` v1 结构体偏移表（160 B / 40 槽）

`sd_loader` 将 160 字节（40 个 Big-Endian `u32`）的 `HostApiTable` 置于 ROM Data Pool，通过 `R1` 传给 `on_enter`、`on_render` 与 `on_exit`。所有文件系统接口均为 **Loader 托管同步封装**（内部完成 submit + wait、登记/注销句柄与 `S_INFLIGHT` 计数）：

| 偏移 | 常量名（`abi_spec.py` / `format.py`） | 内容 / 函数签名 |
| :--- | :--- | :--- |
| `0x00` | `API_ABI_MAJOR` | `u32` 主版本号（`1`） |
| `0x04` | `API_SIZE` | `u32` 表总字节数（`0xA0` = 160 B） |
| `0x08` | `API_CAPS` | `u32` 宿主能力位掩码（`HOST_CAPS_V1 = 0x7F`） |
| `0x0C` | `API_LOADER_VERSION` | `u32` 加载器版本（仅诊断展示，不作兼容性判断） |
| `0x10` | `API_LOAD_BASE` | `u32` 加载基址（`0x0006C000`） |
| `0x14` | `API_ARENA_SIZE` | `u32` 应用区容量（`0x00008000`） |
| `0x18` | `API_THEME_ADDR` | `u32` 指向 `u8` 实时主题标志的地址（`0` = 亮色，`1` = 暗色） |
| `0x1C` | `API_LCD_BUF_ADDR` | `u32` 条带缓冲区 `LCD_BUF` 基址（`0x00069000`，仅 `on_render` 期间借用） |
| `0x20` | `API_SD_STATE_ADDR` | `u32` 指向 `u8` SD 挂载状态字节地址（`ram_sd_state`，已挂载通常为 `4`） |
| `0x24` | `API_FN_LCD_BLIT` | 原生 `lcd_blit(R1=h, R2=w, R3=&{u16 x, u16 y}, R4=rgb565_be_ptr)` |
| `0x28` | `API_FN_LCD_FILL` | 原生 `lcd_fill(R1=color_id, R2=rect_ptr)` |
| `0x2C` | `API_FN_LCD_REFRESH` | 原生 `lcd_refresh()`，唤醒 LCD 刷新任务 |
| `0x30` | `API_FN_BACKLIGHT` | 重置背光与屏保空闲计时器 |
| `0x34` | `API_FN_DRAW_TEXT` | Loader 提供：`draw_text(R1=cstr, R2=y, R3=fg_rgb565, R4=bg_rgb565)` |
| `0x38` | `API_FN_FILL_STRIP` | Loader 提供：`fill_strip(R1=rgb565)` |
| `0x3C` | `API_FN_BLIT_STRIP` | Loader 提供：`blit_strip(R1=y)` |
| `0x40` | `API_FN_REQUEST_TICK` | Loader 提供：`request_tick()`（仅在 `ST_RUNNING` 生效，每帧幂等，退出自动清零） |
| `0x44` | `API_FN_FS_OPEN` | 托管 `fs_open(R1=path, R2=mode, R3=&fd, R4=attr) -> R1=rc`（满 4 槽返回 `FS_ERR_HANDLE_FULL`） |
| `0x48` | `API_FN_FS_READ` | 托管 `fs_read(R1=fd, R2=buf, R3=len, R4=&out) -> R1=rc`，`out` 为实际读取字节数 |
| `0x4C` | `API_FN_FS_WRITE` | 托管 `fs_write(R1=fd, R2=buf, R3=len, R4=&out) -> R1=rc`，`out` 为实际写入字节数，`rc=0` 时仍须检查是否等于 `len` |
| `0x50` | `API_FN_FS_LSEEK` | 托管 `fs_lseek(R1=fd, R2=off, R3=whence, R4=&pos) -> R1=rc` |
| `0x54` | `API_FN_FS_CLOSE` | 托管 `fs_close(R1=fd) -> R1=rc`（未知或重复关闭返回 `FS_ERR_BAD_HANDLE`） |
| `0x58` | `API_FN_FS_MKDIR` | 托管 `fs_mkdir(R1=path, R2=attr) -> R1=rc` |
| `0x5C` | `API_FN_FS_RMDIR` | 托管 `fs_rmdir(R1=path) -> R1=rc` |
| `0x60` | `API_FN_FS_OPENDIR` | 托管 `fs_opendir(R1=path, R2=&dir_fd, R3=attr) -> R1=rc`（满 2 槽返回 `FS_ERR_HANDLE_FULL`） |
| `0x64` | `API_FN_FS_READDIR` | 托管 `fs_readdir(R1=dir_fd, R2=&dirent) -> R1=rc`（结束返回 `GRP_FS_EOF = 0xFFFFB97E`） |
| `0x68` | `API_FN_FS_CLOSEDIR` | 托管 `fs_closedir(R1=dir_fd) -> R1=rc`（未知或重复关闭返回 `FS_ERR_BAD_HANDLE`） |
| `0x6C` | `API_FN_FS_UNLINK` | 托管 `fs_unlink(R1=path) -> R1=rc` |
| `0x70` | `API_FN_EEPROM_READ` | 原生 `eeprom_read(R1=addr, R2=dst, R3=len) -> R1=状态字节`，零表示成功，非零表示底层错误（需 `CAP_EEPROM`） |
| `0x74` | `API_FN_SPI_INIT` | 原生外置 SPI Flash（SCIFA10）初始化（需 `CAP_SPI_FLASH`） |
| `0x78` | `API_FN_SPI_RESET` | 原生外置 SPI Flash 复位（需 `CAP_SPI_FLASH`） |
| `0x7C` | `API_FN_SPI_READ` | 原生外置 SPI Flash 读取 `spi_read(R1=off, R2=len, R3=dst) -> R1=忙轮询超时标志`，0 表示未超时，1 表示超时（需 `CAP_SPI_FLASH`） |
| `0x80` | `API_FN_SPI_PIN_A` | 原生 SPI 片选/引脚控制 A（需 `CAP_SPI_FLASH`） |
| `0x84` | `API_FN_SPI_PIN_B` | 原生 SPI 片选/引脚控制 B（需 `CAP_SPI_FLASH`） |

`0x88..0x9C` 由 `CAP_FS_EXT` 控制。五个文件函数允许在 `on_enter`、`on_render` 和 `on_exit` 中调用，R1 返回状态码。

| 偏移 | 常量名 | 参数或读值 |
|---|---|---|
| `0x88` | `API_FN_FS_MEDIA_INFO` | R1 最大项数，R2 缓冲区（每项 128 B），R3 输出数量地址 |
| `0x8C` | `API_FN_FS_STAT` | R1 路径，R2 输出属性结构（52 B） |
| `0x90` | `API_FN_FS_RENAME` | R1 原路径，R2 目标路径 |
| `0x94` | `API_FN_FS_SETATTR` | R1 路径，R2 属性结构（52 B） |
| `0x98` | `API_FN_FS_SYNC` | R1 设备或路径，R2 标志 |
| `0x9C` | `API_UTC_OFFSET_ADDR` | 电台 UTC 偏移设置的只读 RAM 地址 |

1.27 原厂同步写入函数 `0xFFF353C8` 在等待成功后，于 `0xFFF353E3` 比较请求和实际写入长度。Loader 直接调用提交和等待函数，应用需自行做这项检查。

五版原厂 SPI 读取在忙状态轮询计数超过 5 时设置返回值 1，随后仍执行读取流程。调用方应检查返回值，超时后不可将目标缓冲区视为有效数据。该计数仅约束忙状态轮询，底层 SPI 收发等待没有由此获得超时保证。EEPROM 读取返回低层状态字节，长度为零时直接返回 0。上述约定适用于 1.22、1.23、1.25、1.26、1.27 的原生入口。

**能力位掩码（`required_caps`）**：

- `CAP_CORE_UI = 1 << 0`：LCD / 文本 / 条带 / 背光
- `CAP_TICK = 1 << 1`：`request_tick` 多帧协作调度
- `CAP_FS_READ = 1 << 2`：托管只读文件与目录遍历
- `CAP_FS_WRITE = 1 << 3`：托管写入、建目录与删除
- `CAP_EEPROM = 1 << 4`：EEPROM 读取
- `CAP_SPI_FLASH = 1 << 5`：外置 SPI NOR Flash 读取
- `CAP_FS_EXT = 1 << 6`：介质信息、文件属性、重命名、同步与 UTC 偏移。`SD_FILES.APP` 依赖此能力

## 4. 开发、打包与验证全流程（5 步法）

参考完整示例：`tools/apps/sd_loader/demo_app.py`（`HELLO.APP`）、`tools/apps/sd_files/__init__.py`（`SD_FILES.APP`）与 `tools/apps/storage_dump/__init__.py`（`SD_DUMP.APP`）。

### Step 1：规划 `.bss` 布局与 `rodata`

将运行期可变状态集中规划到 `.bss` 相对偏移（4 字节对齐），只读 ASCII 字符串或常量表写入 `rodata`（末尾 4 字节对齐）。在 Python `RxAsm` 中采用**两遍装配（Two-Pass Assembly）**计算精确虚拟地址。

### Step 2：编写四个入口并通过 `HostApiTable` 调用托管服务

实现 `on_enter`、`on_key`、`on_render` 与 `on_exit`。文件系统操作直接调用 `API_FN_FS_*` 托管封装，不再手动拼装 `*_submit` 与 `fs_wait`；在 `on_exit` 中释放未关闭的句柄、SPI 状态及 LED 等硬件状态。

### Step 3：调用 `pack_sd_app()` 生成 `.APP`

`pack_sd_app()` 自动完成 `rx_code` 4 字节补齐与 32-bit `word_swap`、自动推导 `min_api_size`、校验 32 KiB Arena 上限、拼接 80 字节冻结头部并计算主 CRC32 与 `asset_crc32`：

```python
app_bytes = pack_sd_app(
    title="My SD App",
    rx_code=final_code,
    off_on_enter=offs["off_on_enter"],
    off_on_key=offs["off_on_key"],
    off_on_render=offs["off_on_render"],
    off_on_exit=offs["off_on_exit"],
    rodata=bytes(rodata),
    bss_size=MY_BSS_SIZE,
    required_caps=CAP_CORE_UI | CAP_FS_READ,
    assets=optional_assets_bytes,
    app_ver=0x00010000,  # v1.0.0
)
```

独立构建、批量构建和合包界面同步导出的 `.APP` 默认放入 `build/sd_apps/`。批量构建可用 `--out-dir` 改目录。交互界面的 FAT16 镜像默认跟随应用目录，指定 `--fat16-img` 后使用指定路径。

```bash
uv run --locked id52 sd-app --all --plain
```

### Step 4：自动化验证

1. **静态容器、离线校验一致性与反汇编门禁**
   - 调用 `validate_app_for_host(app_bytes)` 与 `unpack_sd_app(app_bytes)` 校验。
   - 反汇编 `APP_LOAD_BASE` 处全部指令，确认 **0 条 `???` 或 `.byte` 未知指令**。
2. **单元测试与仿真回归**
   ```bash
   uv run --locked python -m unittest tests.tools.apps.test_sd_loader tests.tools.apps.test_sd_files tests.tools.apps.test_sd_app_tui -v
   ```
3. **带 `sd_loader` 的测试固件构建与检查**
   ```bash
   uv run --locked id52 bundle --with sd_loader --out build/bundles/52E127-sd-loader.dat --base 52E127.dat --plain
   uv run --locked id52 bundle --inspect build/bundles/52E127-sd-loader.dat --plain
   ```

### Step 5：部署到 microSD 卡与电台运行

1. 刷入包含冻结 ABI v1 `sd_loader` 的固件（旧开发版 `ID52APP\0` `.APP` 需重新构建）。
2. 在 microSD 卡根目录创建 `ID-52/Apps/`，拷入所需的 `.APP` 文件。应用清单见 [README](../README.md#sd_loader-与-microsd-动态应用app--abi-v1)。
3. 插入 ID-52E，通过 Main MENU 第 2 页 `SD Apps` 或 `App Hub -> SD App Loader` 启动。

## 5. 编码与运行约束

1. **不要手工对 `rx_code` 做 `word_swap`**：`pack_sd_app()` 内部已对 `rx_code` 执行 `dat.word_swap`，字符串等常量必须放入 `rodata` 参数。
2. **保护 callee-saved 寄存器**：四个入口中若修改 `R6..R13`，必须成对 `pushm`/`popm`。
3. **严格遵守 `LCD_BUF` 借用边界**：仅在 `on_render` 执行期间读写 `0x00069000..0x0006B7FF`，禁止越界触碰 `0x0006B8C0+` 的 Loader 缓冲区。
4. **托管句柄配额与防重复关闭**：单应用最多同时打开 4 个文件句柄与 2 个目录句柄；请用标志位跟踪已开句柄并在 `on_exit` 中主动清理，避免重复关闭返回 `FS_ERR_BAD_HANDLE`。
5. **保持仓库测试隔离**：默认将独立应用放入 `build/sd_apps/`、合包放入 `build/bundles/`。专项实验使用 `build/probes/<fw>/` 或临时目录，不覆盖 `build/radio`、`build/<ver>`、`build/zh` 或根目录 `52_eeprom.bin`。
6. **真机硬件验证边界**：当前冻结 ABI v1 `sd_loader` 及全部 3 个存量 `.APP` 已在单元测试与 RxCpu 仿真环境中完成全量验证，**真机 RX71M 物理硅片的 SRAM 取指/预取特性、物理 microSD 卡 SDHI 时序与实机刷写行为仍需在真机上最终确认**。
