---
name: id52-sd-app-builder
description: Build, package, and verify dynamically loaded microSD .APP binaries (frozen ABI v1) for the Icom ID-52E sd_loader in the id-52-firmware repository. Use when the user asks to create, port, assemble, pack, debug, or test a new SD card .APP program, generate HELLO.APP/SD_FILES.APP/SD_DUMP.APP or custom RX71M RAM apps, or build a test firmware .dat with sd_loader.
---

# id52-sd-app-builder

Create, package, and verify native RX71M `.APP` binaries (**frozen ABI v1**, magic `ID52SD1\0`) that load from `C:\ID-52\Apps\` into internal SRAM (`0x0005FD40`) via `sd_loader` in the `id-52-firmware` repository.

## When to Use

- The user wants to write or port a new microSD dynamically loaded `.APP` for ID-52E (`sd_loader` frozen ABI v1).
- The user wants to assemble RX71M code with `RxAsm`, pack it with `pack_sd_app`, or inspect/fix a `.APP` header, capability mask, or CRC32 error.
- The user wants to verify a `.APP` with unit tests (`SdLoaderHarness`), offline/device parity checks, disassembly checks, or full-firmware `EmuSession` end-to-end tests.
- The user wants to build a test `.dat` containing `sd_loader` without touching production build directories.

## Key Constraints and Memory Map

- Arena: `0x0005FD40..0x00063D3F` (`APP_LOAD_BASE = 0x0005FD40`, `APP_ARENA_SIZE = 0x4000`, 16 KiB total).
- Footprint limit: `code_size + bss_size <= 0x4000`, where `code_size = len(word_swap(_pad4(rx_code))) + len(_pad4(rodata))`.
- `LCD_BUF` (`0x00063D40..0x0006653F`, 320×16×2 B RGB565): May be borrowed **only during `on_render`** (e.g. for custom strip rendering or progress bars); never assume contents persist across frames and never write outside `on_render`.
- Loader private buffers (`0x00066600..0x000669FF`): `HDR_BUF`, `PATH_BUF`, `LINE_BUF`, GRP_FS buffers. Strictly off-limits to apps.
- Managed resource limits: Up to **4 open file handles** (`MAX_OPEN_FILES = 4`) and **2 open directory handles** (`MAX_OPEN_DIRS = 2`) per running app via managed `API_FN_FS_*` wrappers; exceeding returns `FS_ERR_HANDLE_FULL`, closing an unknown/already-closed handle returns `FS_ERR_BAD_HANDLE`.
- Isolation: Keep all generated probe outputs under `build/probes/127/` or a temporary directory. Never overwrite `build/radio`, `build/<ver>`, `build/zh`, or root `52_eeprom.bin`.

## Steps

### 1. Inspect Reference Implementation and Frozen ABI Spec

Read these files first to stay aligned with the single source of truth:

- `tools/apps/sd_loader/abi_spec.py` & `format.py` (80 B `SdAppHeader` with `app_ver` at `0x48` and `crc32` at `0x4C`, magic `ID52SD1\0`, 34-slot 136 B `HostApiTable` v1, capability flags, `pack_sd_app`, `unpack_sd_app`, `validate_app_for_host`)
- `tools/apps/sd_loader/demo_app.py` (minimal `HELLO.APP` template with `on_exit` and two-pass linking)
- `tools/apps/sd_files/__init__.py` & `tools/apps/storage_dump/__init__.py` (full managed FS, `request_tick`, and `on_exit` hardware cleanup examples)
- `docs/sd-app-dev-guide.md` (full memory map, error codes `ERR_NO_SD..ERR_CLEANUP_FAIL`, and lifecycle rules)

### 2. Design State Layout and Four Entry Points

Define `.bss` offsets (4-byte aligned, zeroed automatically by `sd_loader` before `on_enter`) and `rodata` strings (NUL-terminated ASCII, padded to 4 bytes).

Implement all **four** required RX71M entry points (save/restore `R6..R13` with `pushm`/`popm` whenever modified):

- `on_enter(R1 = &HostApiTable) -> R1`: Save `R1` to `.bss`, initialize state, return `0` on success. Non-zero triggers unified cleanup (`on_exit` with `EXIT_REASON_ENTER_FAIL = 3`), preserves original `R1` in `S_RC`, and shows `ERR_ENTER_FAIL`.
- `on_key(R1 = row0_edge, R2 = row1_edge, R3 = row2_edge) -> R1`: Return `0` (no redraw), `1` (redraw), or `2` (request normal exit `EXIT_REASON_NORMAL = 1`). Key bits: `row0` bit0=MODE, bit1=LEFT, bit2=MENU; `row1` bit0=DOWN, bit1=ENT, bit2=UP; `row2` bit0=M_CALL, bit1=RIGHT, bit2=V_MHZ. Holding `[MENU]+[VFO]` triggers emergency exit (`EXIT_REASON_CHORD = 2`).
- `on_render(R1 = &HostApiTable) -> void`: Draw UI by loading function pointers from `HostApiTable` into `R5` and calling `c.jsr(R5)`. Call `API_FN_REQUEST_TICK` only when another frame is needed (accepted only in `ST_RUNNING`, auto-cleared on exit).
- `on_exit(R1 = &HostApiTable, R2 = reason) -> void`: Guaranteed to run at most once whenever `on_enter` was invoked (never called on rejected packages). Close open handles, tear down peripherals (e.g. SPI, LEDs), and return cleanly.

Frozen `HostApiTable` v1 offsets (`0x00..0x84`, 34 × big-endian `u32` = `0x88` B):

- Metadata (`0x00..0x20`): `API_ABI_MAJOR` (`0x00`), `API_SIZE` (`0x04`), `API_CAPS` (`0x08`), `API_LOADER_VERSION` (`0x0C`), `API_LOAD_BASE` (`0x10`), `API_ARENA_SIZE` (`0x14`), `API_THEME_ADDR` (`0x18`), `API_LCD_BUF_ADDR` (`0x1C`), `API_SD_STATE_ADDR` (`0x20`).
- UI & Tick (`0x24..0x40`): `API_FN_LCD_BLIT` (`0x24`), `API_FN_LCD_FILL` (`0x28`), `API_FN_LCD_REFRESH` (`0x2C`), `API_FN_BACKLIGHT` (`0x30`), `API_FN_DRAW_TEXT` (`0x34`), `API_FN_FILL_STRIP` (`0x38`), `API_FN_BLIT_STRIP` (`0x3C`), `API_FN_REQUEST_TICK` (`0x40`).
- Managed FS (`0x44..0x6C`, synchronous submit+wait + handle tracking): `API_FN_FS_OPEN` (`0x44`), `READ` (`0x48`), `WRITE` (`0x4C`), `LSEEK` (`0x50`), `CLOSE` (`0x54`), `MKDIR` (`0x58`), `RMDIR` (`0x5C`), `OPENDIR` (`0x60`), `READDIR` (`0x64`), `CLOSEDIR` (`0x68`), `UNLINK` (`0x6C`). Raw `*_submit`/`fs_wait` are intentionally hidden.
- Hardware (`0x70..0x84`): `API_FN_EEPROM_READ` (`0x70`), `API_FN_SPI_INIT` (`0x74`), `RESET` (`0x78`), `READ` (`0x7C`), `PIN_A` (`0x80`), `PIN_B` (`0x84`).

### 3. Assemble with Two-Pass Linking and Pack `.APP`

Use two-pass assembly with `RxAsm` so 32-bit immediate lengths stay identical between passes:

1. Pass 1: Assemble with placeholder RAM addresses (`APP_LOAD_BASE + 0x200`, `APP_LOAD_BASE + 0x400`) to measure `code_padded_len = (len(probe_code) + 3) & ~3`.
2. Compute `rodata_va = APP_LOAD_BASE + code_padded_len` and `bss_va = rodata_va + len(rodata)`.
3. Pass 2: Assemble with exact `rodata_va` and `bss_va`, asserting `((len(final_code) + 3) & ~3) == code_padded_len`.
4. Call `pack_sd_app(title=..., rx_code=final_code, off_on_enter=..., off_on_key=..., off_on_render=..., off_on_exit=..., rodata=bytes(rodata), bss_size=..., required_caps=..., assets=..., app_ver=0x00MMmmpp)` (defaults to `0x00010000` / `v1.0.0`; `sd_loader` peeks `app_ver` at offset `0x48` to render `vM.m.p` in the browser list).

Do not manually `word_swap` `rx_code` before calling `pack_sd_app`, because `pack_sd_app` swaps `rx_code`, keeps `rodata` unswapped, computes `min_api_size` from `required_caps`, and fills both header CRC32 (at `0x4C`, covering `header[0x00:0x4C] + payload`) and `asset_crc32`.

### 4. Validate Statically and with Unit Tests

Run all checks:

1. Validate container, offline parity, and zero unknown opcodes:
   - Confirm `validate_app_for_host(app_bytes) == ERR_NONE` and parse with `unpack_sd_app(app_bytes)`.
   - Load `payload` at `APP_LOAD_BASE` in `MemoryBus` and disassemble `code_len` bytes with `RxDisassembler`, asserting zero `???` or `.byte` entries.

2. Run unit and `RxCpu` execution tests:

```bash
python3 -m unittest tests.tools.apps.test_sd_loader tests.tools.apps.test_sd_files tests.tools.apps.test_sd_app_tui -v
```

3. Build all bundled `.APP`s and inspect the test `.dat`:

```bash
python3 -m tools.apps.sd_loader.sd_app_tui --all --out-dir build/probes/127/sd_apps --plain
python3 -m tools.apps.app_hub --with sd_loader --out build/probes/127/bundle/id52-sd-loader.dat --base 52E127.dat --plain
python3 -m tools.apps.app_hub --inspect build/probes/127/bundle/id52-sd-loader.dat --plain
```

### 5. Run Full-Firmware `EmuSession` End-to-End Verification

When verifying a new `.APP` end-to-end:

1. Pack a FAT16 SD image via `make_fat16_image` containing `ID-52/Apps/<NAME>.APP`.
2. Boot `build/probes/127/bundle/id52-sd-loader.dat` in `EmuSession` to standby.
3. Launch from Main MENU Page 2 (`SD Apps`) or `SET -> Others -> Information -> App Hub -> SD App Loader`, run the `.APP`, send test keys, verify `.bss` state and LCD framebuffer (`lcd_gen` / `frame_raw`) changes, and verify clean exit via `[V_MHZ]` or `[MENU]+[VFO]` with zero leaked handles.
4. Resolve firmware profile symbols against stock `build/tests/fixtures/127/component1.bin` (not the already-patched `comp1`, because `app_info` relocates `menu_info_idx`).

## Gotchas

- Legacy dev packages (`ID52APP\0`) are rejected outright with `ERR_BAD_MAGIC`; always pack with frozen ABI v1 (`ID52SD1\0`).
- Mixing strings into `rx_code` instead of `rodata`: `pack_sd_app` applies 32-bit `word_swap` to `rx_code`, which scrambles ASCII text if placed in `rx_code`.
- Clobbering `R6..R13`: Failing to `pushm`/`popm` callee-saved registers in any of the 4 entry points corrupts `sd_loader` state.
- Double-closing handles: Track open FDs with a `.bss` flag so `on_exit` does not re-close an already-closed handle (`FS_ERR_BAD_HANDLE`).
- Pass 1 placeholder address too small: Always use placeholder addresses in the `APP_LOAD_BASE` range so 32-bit immediate widths match Pass 2.
- Missing `pymbelib` in managed `python3`: `EmuSession` imports `emu/hardware/board/ambe.py`; if `pymbelib` is absent in an isolated test script, stub `pymbelib.Ambe2400Decoder` in-memory without editing repository files.
- Real hardware boundary: Unit tests and emulator E2E do not substitute for real-hardware verification of physical RX71M SRAM fetch/prefetch and physical microSD SDHI timing.
