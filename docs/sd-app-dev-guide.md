# ID-52E microSD 动态应用（`.APP` / ABI v1）开发与打包指导手册

本文档面向 **ID-52E `sd_loader`（ABI v1）**，完整说明如何开发、打包、验证并部署运行在片内 SRAM 中的 microSD 动态应用（`.APP`）。与传统直接打入 `component1.bin` / `component4.bin` 的静态 App Hub 模块不同，只要固件刷入一次 `sd_loader`，后续新增或迭代 `.APP` **无需再次刷机、不占用 Flash/NOR 空间**，且加载前由 Loader 自动执行魔数、ABI、尺寸与 IEEE CRC32 校验，坏包会被安全拦截。

## 1. 架构概览与内存布局

### 1.1 运行期内存分区（Zone 3 Scratchpad 二分）

`sd_loader` 独占 App Hub 分配的 32 KiB 前台共享草稿区（`0x0005FD40..0x00067D3F`），将其严格切分为上下两半：

| 地址区间 | 大小 | 用途 | 访问约束 |
| :--- | :--- | :--- | :--- |
| `0x0005FD40..0x00063D3F` | 16 KiB (`0x4000`) | **App Execution Arena**（`APP_LOAD_BASE`） | 浏览态暂存 `ENTRY_TABLE`；运行态由 `.APP` 独占，依次存放 `[code(swapped) \| rodata(raw) \| .bss(zeroed)]` |
| `0x00063D40..0x0006653F` | 10 KiB | `LCD_BUF`（320×16 RGB565 条带缓冲） | Loader 与 `HostApiTable` 渲染辅助共用，应用严禁直接覆写 |
| `0x00066600..0x000669FF` | 1 KiB | `HDR_BUF` / `PATH_BUF` / `LINE_BUF` / GRP_FS 缓冲 | Loader 内部使用，应用严禁越界写入 |
| Zone 2 RAM（动态分配） | 64 B | Loader 状态机（`SL_STATE_SIZE`） | 保存状态、错误码及当前应用 `on_enter/on_key/on_render` 入口地址 |

> 关键约束：`code_size + bss_size <= 0x4000`（16,384 字节）。超过 16 KiB 的图形、音频或查表数据应作为可选尾部 `assets` 打包进 `.APP`，运行时通过 `HostApiTable` 中的 `fs_open` / `fs_lseek` / `fs_read` 按需流式读取。

### 1.2 加载器状态机与安全退出

- **启动路径**：`SET -> Others -> Information -> App Hub -> SD App Loader -> [ENT]`
- **状态流转**：`ST_IDLE(0)` -> `ST_LOAD_DIR(1)` -> `ST_BROWSE(2)` -> `ST_LOAD_APP(3)` -> `ST_RUNNING(4)`（任一步骤校验或 IO 失败进入 `ST_ERR(5)`）
- **文件扫描规则**：扫描 `C:\ID-52\Apps\`（PC 上对应 SD 卡根目录 `ID-52/Apps/`），仅收集扩展名为 `.APP`（不区分大小写，支持 FAT 长文件名 LFN）的普通文件，最多 32 个。
- **紧急退出热键**：无论应用是否响应按键，同时按住 **`[MENU] + [VFO]`** 均由 `sd_loader` 的按键钩子直接拦截并强制退回目录浏览态。

## 2. `.APP` 二进制容器规范（ABI v1）

容器定义见 `tools/apps/sd_loader/format.py`，全部头部字段采用 **Big-Endian** 编码。

### 2.1 文件总体布局

```text
[0x00 .. 0x3F]                       64 B  SdAppHeader (Big-Endian)
[0x40 .. 0x40 + code_size - 1]  code_size  Payload = word_swap(_pad4(rx_code)) + _pad4(rodata)
[asset_offset .. EOF]          asset_size  可选尾部静态资源（不加载进 SRAM，不参与头部 CRC32）
```

### 2.2 64 字节 `SdAppHeader` 字段表

| 偏移 | 类型 | 字段名 | 约束与说明 |
| :--- | :--- | :--- | :--- |
| `0x00` | `char[8]` | `magic` | 固定 `"ID52APP\0"`（`0x49443532 0x41505000`） |
| `0x08` | `u16` | `abi_ver` | 固定 `1`（`APP_ABI_VERSION`） |
| `0x0A` | `u16` | `flags` | 必须置位 `bit0 = 1`（`APP_FLAG_PRESWAPPED`，标识代码段已预做 32-bit word-swap） |
| `0x0C` | `u32` | `code_size` | Payload 总长度（含 4 字节对齐的 `rx_code` 与 `rodata`），须 `> 0` 且为 4 的倍数 |
| `0x10` | `u32` | `bss_size` | 紧随 Payload 之后的 `.bss` 字节数，加载时由 Loader 自动清零；须 `code_size + bss_size <= 0x4000` |
| `0x14` | `u32` | `off_on_enter` | `on_enter` 相对 `APP_LOAD_BASE` 的字节偏移（须 `< code_size`） |
| `0x18` | `u32` | `off_on_key` | `on_key` 相对 `APP_LOAD_BASE` 的字节偏移（须 `< code_size`） |
| `0x1C` | `u32` | `off_on_render` | `on_render` 相对 `APP_LOAD_BASE` 的字节偏移（须 `< code_size`） |
| `0x20` | `u32` | `asset_offset` | 可选资源在 `.APP` 文件内的起始偏移；无资源时为 `0` |
| `0x24` | `u32` | `asset_size` | 可选资源字节数；无资源时为 `0` |
| `0x28` | `char[16]` | `title` | ASCII 标题（不足 16 B 补 `\0`） |
| `0x38` | `u32` | `crc32` | 标准 IEEE 802.3 CRC32（`zlib.crc32`），覆盖 `header[0x00:0x38] + payload` |
| `0x3C` | `u32` | `reserved` | 保留字段，置 `0` |

### 2.3 加载错误码对照（`ST_ERR`）

| 错误码 | 常量名 | 屏幕提示 | 常见原因 |
| :--- | :--- | :--- | :--- |
| `1` | `ERR_NO_SD` | `ERR: NO SD CARD DETECTED` | 未插卡或 SDHI 未就绪 |
| `2` | `ERR_OPENDIR` | `ERR: CANNOT OPEN C:\ID-52\Apps` | SD 卡缺少 `ID-52/Apps` 目录 |
| `3` | `ERR_OPENFILE` | `ERR: CANNOT OPEN .APP FILE` | 文件句柄打开失败 |
| `4` | `ERR_BAD_MAGIC` | `ERR: INVALID .APP HEADER` | 魔数不符、文件截断或入口偏移越界 |
| `5` | `ERR_BAD_ABI` | `ERR: UNSUPPORTED ABI VERSION` | `abi_ver != 1` 或未置 `APP_FLAG_PRESWAPPED` |
| `6` | `ERR_TOO_LARGE` | `ERR: APP EXCEEDS 16KB ARENA` | `code_size` 非 4 对齐或 `code_size + bss_size > 16384` |
| `7` | `ERR_BAD_CRC` | `ERR: CRC32 CHECKSUM MISMATCH` | 文件损坏或未按规范计算 CRC32（屏幕 `RC=` 显示实算 CRC） |
| `8` | `ERR_ENTER_FAIL` | `ERR: APP ON_ENTER FAILED` | 应用 `on_enter` 返回了非 `0` 状态码 |

## 3. 应用 ABI 契约与 `HostApiTable` v1

### 3.1 三个必须实现的入口点

所有入口均在 `APP_LOAD_BASE + off_*` 处通过 RX71M `JSR` 调用，遵循 RX ABI：**`R1..R5`、`R14..R15` 为 caller-saved（可自由使用）；`R6..R13` 为 callee-saved，函数修改前必须 `pushm`/`popm` 保护**。

| 入口函数 | 入参寄存器 | 返回值（`R1`） | 调用时机 |
| :--- | :--- | :--- | :--- |
| `on_enter` | `R1 = &HostApiTable` | `0` = 成功进入运行态；非 `0` = 失败并显示 `ERR_ENTER_FAIL` | 校验通过、`.bss` 清零后调用一次；应将 `R1` 保存至 `.bss` |
| `on_key` | `R1 = row0`, `R2 = row1`, `R3 = row2`（均为上升沿位掩码） | `0` = 无变化；`1` = 触发重绘；`2` = 正常退出应用回目录 | 运行态每次检测到按键上升沿时调用 |
| `on_render` | `R1 = &HostApiTable` | 无（`void`） | 进入运行态首帧，以及 `on_key` 返回 `1` 后由 LCD 渲染钩子调用 |

**按键上升沿位掩码速查**：

- `R1 (row0)`：`bit0` = `MODE`，`bit1` = `LEFT`，`bit2` = `MENU`
- `R2 (row1)`：`bit0` = `DOWN`，`bit1` = `ENT`，`bit2` = `UP`
- `R3 (row2)`：`bit0` = `M_CALL`，`bit1` = `RIGHT`，`bit2` = `V_MHZ (VFO)`

### 3.2 `HostApiTable` v1 结构体偏移表

`sd_loader` 将 144 字节（36 个 Big-Endian `u32`，向后兼容前 16 项 `0x00..0x3C`）的 `HostApiTable` 置于 ROM Data Pool，通过 `R1` 传给 `on_enter` 与 `on_render`：

| 偏移 | 常量名（`format.py`） | 内容 / 函数签名 |
| :--- | :--- | :--- |
| `0x00` | `API_ABI_VER` | `u32` ABI 版本（`1`） |
| `0x04` | `API_LOAD_BASE` | `u32` 加载基址（`0x0005FD40`） |
| `0x08` | `API_ARENA_SIZE` | `u32` 竞技场容量（`0x00004000`） |
| `0x0C` | `API_THEME_ADDR` | `u32` 指向 `u8` 实时主题标志的地址（`0` = 亮色白底，`1` = 暗色黑底） |
| `0x10` | `API_FN_LCD_BLIT` | 原生 `lcd_blit(R1=h, R2=w, R3=&{u16 x, u16 y}, R4=rgb565_be_ptr)` |
| `0x14` | `API_FN_LCD_FILL` | 原生 `lcd_fill(R1=color_id, R2=rect_ptr)` |
| `0x18` | `API_FN_LCD_REFRESH` | 原生 `lcd_refresh()`，唤醒 LCD 刷新任务 |
| `0x1C` | `API_FN_BACKLIGHT` | 重置背光与屏保空闲计时器 |
| `0x20` | `API_FN_DRAW_TEXT` | Loader 提供：`draw_text(R1=cstr, R2=y, R3=fg_rgb565, R4=bg_rgb565)`（绘制 320×16 整行 ASCII 文本） |
| `0x24` | `API_FN_FILL_STRIP` | Loader 提供：`fill_strip(R1=rgb565)`（用单色填满 320×16 条带缓冲 `LCD_BUF`） |
| `0x28` | `API_FN_BLIT_STRIP` | Loader 提供：`blit_strip(R1=y)`（将 `LCD_BUF` 刷至屏幕 `(0, y)`） |
| `0x2C` | `API_FN_FS_OPEN` | 原生同步 `fs_open`（用于按需读取 `assets` 或 SD 数据文件） |
| `0x30` | `API_FN_FS_READ` | 原生同步 `fs_read` |
| `0x34` | `API_FN_FS_WRITE` | 原生同步 `fs_write` |
| `0x38` | `API_FN_FS_LSEEK` | 原生同步 `fs_lseek` |
| `0x3C` | `API_FN_FS_CLOSE` | 原生同步 `fs_close` |
| `0x40` | `API_FN_FS_WAIT` | GRP_FS 异步等待 `fs_wait(R1=req_id) -> R1=rc` |
| `0x44` | `API_FN_FS_OPEN_SUBMIT` | GRP_FS 异步 `fs_open_submit(R1=path, R2=mode, R3=&fd)` |
| `0x48` | `API_FN_FS_READ_SUBMIT` | GRP_FS 异步 `fs_read_submit(R1=fd, R2=buf, R3=len, R4=&out)` |
| `0x4C` | `API_FN_FS_WRITE_SUBMIT` | GRP_FS 异步 `fs_write_submit(R1=fd, R2=buf, R3=len, R4=&out)` |
| `0x50` | `API_FN_FS_LSEEK_SUBMIT` | GRP_FS 异步 `fs_lseek_submit(R1=fd, R2=off, R3=whence, R4=&pos)` |
| `0x54` | `API_FN_FS_MKDIR_SUBMIT` | GRP_FS 异步 `fs_mkdir_submit(R1=path)` |
| `0x58` | `API_FN_FS_RMDIR_SUBMIT` | GRP_FS 异步 `fs_rmdir_submit(R1=path)` |
| `0x5C` | `API_FN_FS_OPENDIR_SUBMIT` | GRP_FS 异步 `fs_opendir_submit(R1=path, R2=&dir_fd)` |
| `0x60` | `API_FN_FS_CLOSEDIR_SUBMIT` | GRP_FS 异步 `fs_closedir_submit(R1=dir_fd)` |
| `0x64` | `API_FN_FS_READDIR_SUBMIT` | GRP_FS 异步 `fs_readdir_submit(R1=dir_fd, R2=&dirent)` |
| `0x68` | `API_FN_FS_UNLINK_SUBMIT` | GRP_FS 异步 `fs_unlink_submit(R1=path)` |
| `0x6C` | `API_SD_STATE_ADDR` | `u32` 指向 `u8` SD 挂载状态字节地址（`ram_sd_state`，已挂载通常为 `4`） |
| `0x70` | `API_FN_EEPROM_READ` | 原生 `eeprom_read(R1=dst, R2=addr, R3=len)` |
| `0x74` | `API_FN_SPI_INIT` | 原生外置 SPI Flash（SCIFA10）初始化 |
| `0x78` | `API_FN_SPI_RESET` | 原生外置 SPI Flash 复位 |
| `0x7C` | `API_FN_SPI_READ` | 原生外置 SPI Flash 读取 |
| `0x80` | `API_FN_SPI_PIN_A` | 原生 SPI 片选/引脚控制 A |
| `0x84` | `API_FN_SPI_PIN_B` | 原生 SPI 片选/引脚控制 B |
| `0x88` | `API_LCD_BUF_ADDR` | `u32` 条带缓冲区 `LCD_BUF` 基址（`0x00063D40`，供进度条/自绘条带使用） |
| `0x8C` | `API_FN_REQUEST_TICK` | Loader 提供：`request_tick()`，请求在下一 LCD 帧自动再次回调 `on_render`（用于 `SD_DUMP.APP` 等多帧协作式任务，退出应用时 Loader 自动清零） |

## 4. 开发、打包与验证全流程（5 步法）

参考完整示例：`tools/apps/sd_loader/demo_app.py`。

### Step 1：规划 `.bss` 布局与 `rodata`

将运行期可变状态集中规划到 `.bss` 相对偏移（4 字节对齐），只读 ASCII 字符串或常量表写入 `rodata`（末尾 4 字节对齐）。在 Python `RxAsm` 中采用**两遍装配（Two-Pass Assembly）**计算精确虚拟地址：

```python
# Pass 1：使用 RAM 区间占位地址（确保 32-bit 立即数编码长度与终版一致）测算代码长度
probe_code, _ = _assemble_app(APP_LOAD_BASE + 0x200, APP_LOAD_BASE + 0x400, str_offs)
code_padded_len = (len(probe_code) + 3) & ~3

# 计算真实的 rodata 与 .bss 虚拟地址
rodata_va = APP_LOAD_BASE + code_padded_len
bss_va = rodata_va + len(rodata)

# Pass 2：使用精确地址重新装配，并断言代码长度未漂移
final_code, offs = _assemble_app(rodata_va, bss_va, str_offs)
assert ((len(final_code) + 3) & ~3) == code_padded_len
```

### Step 2：编写三个入口并通过 `HostApiTable` 渲染

通过 `RxAsm` 实现 `on_enter`、`on_key`、`on_render`。调用 `HostApiTable` 函数时，从表基址按偏移取出函数指针到 `R5`，再用 `c.jsr(R5)` 间接跳转：

```python
# 示例：在 on_render 中调用 draw_text(cstr, y=0, fg=0xFFFF, bg=0x1928)
c.mov_l(rodata_va + str_offs["title"], R1)
c.mov_l(0, R2)
c.mov_l(0xFFFF, R3)
c.mov_l(0x1928, R4)
c.mov_l(disp(R6, API_FN_DRAW_TEXT), R5)  # R6 保存了 &HostApiTable
c.jsr(R5)
```

> 若逻辑复杂（> 3 KiB）打算用 C 语言编写，可使用 `rx-elf-gcc` 配合自定义链接脚本将 `.text` 定位至 `0x0005FD40`（`-mbig-endian-data`），用 `objcopy -O binary` 分别导出 `.text` 与 `.rodata` 后交给 `pack_sd_app()`。

### Step 3：调用 `pack_sd_app()` 生成 `.APP`

`pack_sd_app()` 会自动完成 `rx_code` 的 4 字节补齐与 32-bit `word_swap`、保留 `rodata` 原始字节序、校验 16 KiB Arena 上限、拼接 64 字节头部并写入 IEEE CRC32：

```python
app_bytes = pack_sd_app(
    title="My SD App",
    rx_code=final_code,
    off_on_enter=offs["off_on_enter"],
    off_on_key=offs["off_on_key"],
    off_on_render=offs["off_on_render"],
    rodata=bytes(rodata),
    bss_size=MY_BSS_SIZE,
    assets=optional_assets_bytes,
)
```

以自带示例 `HELLO.APP` 为例，直接运行 CLI 即可生成（产物放到隔离目录 `build/probes/127/`）：

```bash
python3 -m tools.apps.sd_loader.demo_app --out build/probes/127/sd_apps/HELLO.APP
```

### Step 4：三层自动化验证

1. **静态容器与反汇编门禁**
   - 调用 `unpack_sd_app(app_bytes)` 校验魔数、ABI、偏移与 CRC32。
   - 将 `payload` 载入 `MemoryBus` 的 `APP_LOAD_BASE` 处，用 `RxDisassembler` 逐条反汇编 `code_len` 字节，确认 **0 条 `???` 或 `.byte` 未知指令**。
2. **单元测试（`SdLoaderHarness`）**
   - 参考 `tests/tools/test_sd_loader.py`，测试 `on_enter` 后的 `.bss` 清零与状态初始化、`on_render` 输出文本/颜色、`on_key` 交互与 `[VFO]` / `[MENU]+[VFO]` 退出：
   ```bash
   python3 -m unittest tests/tools/test_sd_loader.py -v
   ```
3. **全固件 `EmuSession` 端到端验证**
   - 构建带 `sd_loader` 的测试固件并校验：
   ```bash
   python3 -m tools.apps.app_hub --with sd_loader --out build/probes/127/bundle/id52-sd-loader.dat --base 52E127.dat --plain
   python3 -m tools.apps.app_hub --inspect build/probes/127/bundle/id52-sd-loader.dat --plain
   ```
   - 在脚本中使用 `make_fat16_image` 创建包含 `ID-52/Apps/<YOUR>.APP` 的 FAT16 虚拟 SD 卡镜像，拉起 `EmuSession` 完整走通：开机待机 -> `SET -> Others -> Information -> App Hub -> SD App Loader` -> 选中启动 `.APP` -> 模拟按键验证 `lcd_gen` / 帧缓冲变化 -> 按 `[V_MHZ]` 退出回列表。

### Step 5：部署到 microSD 卡与电台运行

1. 刷入已包含 `sd_loader` 模块的固件（如 `id52-sd-loader.dat` 或带 `--all` 的完整 App Hub 固件）。
2. 在 microSD 卡根目录创建 `ID-52/Apps/` 目录，将生成的 `.APP` 文件（如 `HELLO.APP`）拷入该目录。
3. 将卡插入 ID-52E，开机后进入 **`SET -> Others -> Information -> App Hub -> SD App Loader`**，按 `[ENT]` 扫描列表，用 `[UP]/[DOWN]` 选择应用后按 `[ENT]` 运行。

## 5. 避坑清单与已知边界

1. **不要手工对 `rx_code` 做 `word_swap`**：`pack_sd_app()` 内部已对 `rx_code` 执行 `dat.word_swap`，调用方传入取指顺序（`RxAsm` 直接产出）的字节即可；同时确保字符串等数据放到 `rodata` 参数而非混入 `rx_code`，否则会被误 swap 导致乱码。
2. **两遍装配的地址位宽一致性**：Pass 1 占位地址必须落在 RAM 区间（例如 `APP_LOAD_BASE + 0x200`），避免 Pass 1 使用短立即数而 Pass 2 变成 32-bit 立即数导致指令变长、`assert` 失败。
3. **保护 callee-saved 寄存器**：`on_enter`、`on_key`、`on_render` 中凡是用到 `R6..R13`，开头必须 `pushm(R6, Rn)`、返回前 `popm(R6, Rn)`，否则会破坏 `sd_loader` 外层循环状态导致跑飞。
4. **严禁越界写 `0x00063D40` 及以上地址**：`0x00063D40` 起是 `LCD_BUF` 与 Loader 内部缓冲区，`.bss` 或指针越界会直接破坏显示与文件句柄。
5. **保持仓库测试隔离**：生成测试 `.APP` 和 `.dat` 时始终输出到 `build/probes/127/` 或临时目录，不要覆盖 `build/radio`、`build/<ver>`、`build/zh` 或根目录 `52_eeprom.bin`。
6. **真机硬件验证边界**：当前 `sd_loader` 与 `HELLO.APP` 已在模拟器内完整验证（RTOS + SDHI + FAT16 + GRP_FS + SRAM 执行 + ST7796S LCD + 按键），**真机 RX71M 物理硅片的 SRAM 取指/预取特性与物理 microSD 卡 SDHI 时序尚待实机刷写确认**。
