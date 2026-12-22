---
name: id52-sd-app-builder
description: Build, package, and verify dynamically loaded microSD .APP binaries (ABI v1) for the Icom ID-52E sd_loader in the id-52-firmware repository. Use when the user asks to create, port, assemble, pack, debug, or test a new SD card .APP program, generate HELLO.APP or custom RX71M RAM apps, or build a test firmware .dat with sd_loader.
---

# id52-sd-app-builder

Create, package, and verify native RX71M `.APP` binaries (ABI v1) that load from `C:\ID-52\Apps\` into internal SRAM (`0x0005FD40`) via `sd_loader` in the `id-52-firmware` repository.

## When to Use

- The user wants to write or port a new microSD dynamically loaded `.APP` for ID-52E (`sd_loader` ABI v1).
- The user wants to assemble RX71M code with `RxAsm`, pack it with `pack_sd_app`, or inspect/fix a `.APP` header or CRC32 error.
- The user wants to verify a `.APP` with unit tests (`SdLoaderHarness`), disassembly checks, or full-firmware `EmuSession` end-to-end tests.
- The user wants to build a test `.dat` containing `sd_loader` without touching production build directories.

## Key Constraints and Memory Map

- Arena: `0x0005FD40..0x00063D3F` (`APP_LOAD_BASE = 0x0005FD40`, `APP_ARENA_SIZE = 0x4000`, 16 KiB total).
- Footprint limit: `code_size + bss_size <= 0x4000`, where `code_size = len(word_swap(_pad4(rx_code))) + len(_pad4(rodata))`.
- Upper 16 KiB (`0x00063D40..0x00067D3F`) belongs to `sd_loader` (`LCD_BUF`, `HDR_BUF`, `PATH_BUF`, `LINE_BUF`, GRP_FS buffers). Never write at or above `0x00063D40`.
- Keep all generated probe artifacts under `build/probes/127/` or a temporary directory. Never overwrite `build/radio`, `build/<ver>`, `build/zh`, or root `52_eeprom.bin`.

## Steps

### 1. Inspect Reference Implementation and Format

Read these files first to stay aligned with the live ABI:

- `tools/apps/sd_loader/format.py` (64 B `SdAppHeader`, `HostApiTable` v1 offsets, `pack_sd_app`, `unpack_sd_app`)
- `tools/apps/sd_loader/demo_app.py` (working `HELLO.APP` template with two-pass linking and CLI)
- `docs/sd-app-dev-guide.md` (full memory map, error codes, and register conventions)

### 2. Design State Layout and Entry Points

Define `.bss` offsets (4-byte aligned, zeroed automatically by `sd_loader` before `on_enter`) and `rodata` strings (NUL-terminated ASCII, padded to 4 bytes).

Implement the three required RX71M entry points (save/restore `R6..R13` with `pushm`/`popm` whenever modified):

- `on_enter(R1 = &HostApiTable) -> R1`: Save `R1` to `.bss`, initialize state, return `0` on success (non-zero triggers `ERR_ENTER_FAIL`).
- `on_key(R1 = row0_edge, R2 = row1_edge, R3 = row2_edge) -> R1`: Return `0` (no redraw), `1` (redraw), or `2` (exit app back to browser). Key bits: `row0` bit0=MODE, bit1=LEFT, bit2=MENU; `row1` bit0=DOWN, bit1=ENT, bit2=UP; `row2` bit0=M_CALL, bit1=RIGHT, bit2=V_MHZ.
- `on_render(R1 = &HostApiTable) -> void`: Draw UI by loading function pointers from `HostApiTable` into `R5` and calling `c.jsr(R5)`.

Common `HostApiTable` v1 offsets:

- `0x0C`: `API_THEME_ADDR` (`u8*`: `0` = light, `1` = dark)
- `0x10`: `API_FN_LCD_BLIT(R1=h, R2=w, R3=&{u16 x, u16 y}, R4=rgb565_be_ptr)`
- `0x20`: `API_FN_DRAW_TEXT(R1=cstr, R2=y, R3=fg_rgb565, R4=bg_rgb565)`
- `0x24`: `API_FN_FILL_STRIP(R1=rgb565)`
- `0x28`: `API_FN_BLIT_STRIP(R1=y)`
- `0x2C..0x3C`: `API_FN_FS_OPEN`, `READ`, `WRITE`, `LSEEK`, `CLOSE` (use for streaming trailing `assets`)

### 3. Assemble with Two-Pass Linking and Pack `.APP`

Use two-pass assembly with `RxAsm` so 32-bit immediate lengths stay identical between passes:

1. Pass 1: Assemble with placeholder RAM addresses (`APP_LOAD_BASE + 0x200`, `APP_LOAD_BASE + 0x400`) to measure `code_padded_len = (len(probe_code) + 3) & ~3`.
2. Compute `rodata_va = APP_LOAD_BASE + code_padded_len` and `bss_va = rodata_va + len(rodata)`.
3. Pass 2: Assemble with exact `rodata_va` and `bss_va`, asserting `((len(final_code) + 3) & ~3) == code_padded_len`.
4. Call `pack_sd_app(title=..., rx_code=final_code, off_on_enter=..., off_on_key=..., off_on_render=..., rodata=bytes(rodata), bss_size=..., assets=...)`.

Do not manually `word_swap` `rx_code` before calling `pack_sd_app`, because `pack_sd_app` swaps `rx_code` and keeps `rodata` unswapped automatically.

### 4. Validate Statically and with Unit Tests

Run all three checks:

1. Validate container and zero unknown opcodes:
   - Parse with `unpack_sd_app(app_bytes)` to confirm header, ABI v1, bounds, and IEEE CRC32.
   - Load `payload` at `APP_LOAD_BASE` in `MemoryBus` and disassemble `code_len` bytes with `RxDisassembler`, asserting zero `???` or `.byte` entries.

2. Run unit and `RxCpu` execution tests:

```bash
python3 -m unittest tests/tools/test_sd_loader.py -v
```

3. Build and inspect the test `.dat` and sample `.APP`:

```bash
python3 -m tools.apps.sd_loader.demo_app --out build/probes/127/sd_apps/HELLO.APP
python3 -m tools.apps.app_hub --with sd_loader --out build/probes/127/bundle/id52-sd-loader.dat --base 52E127.dat --plain
python3 -m tools.apps.app_hub --inspect build/probes/127/bundle/id52-sd-loader.dat --plain
```

### 5. Run Full-Firmware `EmuSession` End-to-End Verification

When verifying a new `.APP` end-to-end:

1. Pack a FAT16 SD image via `make_fat16_image` containing `ID-52/Apps/<NAME>.APP`.
2. Boot `build/probes/127/bundle/id52-sd-loader.dat` in `EmuSession` to standby.
3. Navigate `SET -> Others -> Information -> App Hub -> SD App Loader`, launch the `.APP`, send test keys, verify `.bss` state and LCD framebuffer (`lcd_gen` / `frame_raw`) changes, and verify clean exit via `[V_MHZ]` or `[MENU]+[VFO]`.
4. Resolve firmware profile symbols against stock `build/tests/fixtures/127/component1.bin` (not the already-patched `comp1`, because `app_info` relocates `menu_info_idx`).

## Gotchas

- Mixing strings into `rx_code` instead of `rodata`: `pack_sd_app` applies 32-bit `word_swap` to `rx_code`, which scrambles ASCII text if placed in `rx_code`. Always put data in `rodata`.
- Clobbering `R6..R13`: Failing to `pushm`/`popm` callee-saved registers in `on_enter`, `on_key`, or `on_render` corrupts `sd_loader` caller state.
- Pass 1 placeholder address too small: Using `0` in Pass 1 can emit shorter immediates than `0x0005FD40+` in Pass 2 and break the padded-length assertion. Always use an address in the `APP_LOAD_BASE` range.
- Missing `pymbelib` in managed `python3`: `EmuSession` imports `emu/hardware/board/ambe.py`; if `pymbelib` is absent in an isolated test script, stub `pymbelib.Ambe2400Decoder` in-memory without editing repository files.
- Real hardware boundary: Emulator E2E proves RTOS, SDHI, FAT16, GRP_FS, SRAM execution, and ST7796S LCD behavior, but always note that physical RX71M SRAM instruction fetch/prefetch and physical microSD timing require real-hardware confirmation.
