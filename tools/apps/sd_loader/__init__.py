"""ID-52E microSD Dynamic App Loader (frozen ABI v1) App Hub module.

Scans ``C:\\ID-52\\Apps\\`` for ``.APP`` binaries, validates the frozen 80-byte
header (magic ``ID52SD1\\0``, ``abi_major=1``, ``header_size=80``, ``min_api_size``,
``required_caps``, bounds, asset layout, and IEEE CRC32), loads pre-word-swapped
RX71M machine code into the dedicated 32 KiB SRAM Arena (``0x0006C000..0x00073FFF``),
zeros ``.bss``, tracks managed file/dir handles and in-flight I/O, and executes the
app through a unified lifecycle (``on_enter``, ``on_key``, ``on_render``, ``on_exit``).

Launch path on the radio:
    Main MENU Page 2 -> SD Apps -> [ENT]
    SET -> Others -> Information -> App Hub -> SD App Loader -> [ENT]

Controls:
    Browser:
      [UP/DOWN]    Select .APP file
      [ENT/RIGHT]  Load, verify CRC32, and run selected .APP
      [VFO]        Exit to App Hub menu

    Running App:
      Forwarded to app's ``on_key(row0, row1, row2)``; ``[MENU]+[VFO]`` chord requests
      unified exit & cleanup (``EXIT_REASON_CHORD``).
"""

from __future__ import annotations

from struct import pack_into, unpack_from

from tools._id52 import dat
from tools.apps import app_hub as hub
from tools.apps import fw_resolve
from tools.apps.rx_asm import (
    BASE,
    R0,
    R1,
    R2,
    R3,
    R4,
    R5,
    R6,
    R7,
    R8,
    R9,
    R10,
    R11,
    R12,
    R13,
    R14,
    R15,
    RxAsm,
    branch,
    disp,
    idx,
    ind,
    postinc,
)
from tools.apps.sd_loader import menu_assets
from tools.apps.sd_loader.format import (
    APP_ABI_MAJOR,
    APP_ARENA_SIZE,
    APP_CRC_PREFIX_SIZE,
    APP_FLAG_PRESWAPPED,
    APP_FLAGS_KNOWN,
    APP_HEADER_SIZE,
    APP_LOAD_BASE,
    APP_MAGIC,
    ERR_BAD_ABI,
    ERR_BAD_CRC,
    ERR_BAD_MAGIC,
    ERR_CLEANUP_FAIL,
    ERR_ENTER_FAIL,
    ERR_MISSING_CAPS,
    ERR_NO_SD,
    ERR_NONE,
    ERR_OPENDIR,
    ERR_OPENFILE,
    ERR_READDIR,
    ERR_TOO_LARGE,
    EXIT_REASON_CHORD,
    EXIT_REASON_ENTER_FAIL,
    EXIT_REASON_NORMAL,
    FD_INVALID,
    FS_ERR_BAD_HANDLE,
    FS_ERR_HANDLE_FULL,
    GRP_FS_EOF,
    HEADER_OFFSETS,
    HOST_API_COUNT,
    HOST_API_MIN_HEADER_SIZE,
    HOST_API_SIZE,
    HOST_CAPS_V1,
    MAX_OPEN_DIRS,
    MAX_OPEN_FILES,
)
from tools.apps.sd_loader.font6x12 import (
    FONT_ADVANCE,
    FONT_GLYPH_H,
    FONT_GLYPH_W,
    FONT_MAX_CHARS,
    FONT_STRIP_Y_OFF,
    build_font_blob,
)

APP_VER = 0x00010100  # v1.1.0 (ABI v1.1 + CAP_FS_EXT)
RES_VER = 1
CODE_RESERVE = 0x1800  # 6 KiB slot in component1 Code Pool

# Zone 3 Scratchpad (32 KiB: 0x64000..0x6BFFF) — Loader Runtime Buffers (isolated from App Arena)
ENTRY_TABLE = hub.SCRATCHPAD_ADDR             # 0x64000..0x64A7F (32 * 84 B = 2,688 B during browse)
MAX_APPS = 32
ENTRY_STRIDE = 84                             # +0: file_size (u32), +4: app_ver (u32), +8: name (76 B)
ENTRY_NAME_MAX = 75                           # max ASCII bytes stored per entry (excl. NUL)

# Dedicated App Execution Arena: 0x6C000..0x73FFF (32 KiB, APP_LOAD_BASE)
LCD_BUF = hub.SCRATCHPAD_ADDR + 0x5000        # 0x69000..0x6B7FF (10,240 B: 320x16 RGB565, borrowed in on_render)
HDR_BUF = hub.SCRATCHPAD_ADDR + 0x78C0        # 0x6B8C0 (256 B slot; holds 80 B .app header)
PATH_BUF = hub.SCRATCHPAD_ADDR + 0x79C0       # 0x6B9C0 (256 B: "C:\ID-52\Apps\<name>")
LINE_BUF = hub.SCRATCHPAD_ADDR + 0x7AC0       # 0x6BAC0 (128 B: formatted ASCII line)
FS_ATTR_BUF = hub.SCRATCHPAD_ADDR + 0x7B40    # 0x6BB40 (64 B: zeroed grp_fs_attr_t)
FS_DIRENT_BUF = hub.SCRATCHPAD_ADDR + 0x7B80  # 0x6BB80 (64 B: grp_fs_dirent_t)
FS_NAME_BUF = hub.SCRATCHPAD_ADDR + 0x7BC0    # 0x6BBC0 (128 B: readdir name buf)
LFN_BUF = hub.SCRATCHPAD_ADDR + 0x7C40        # 0x6BC40 (128 B: pending LFN; 0xFF sentinel = truncated)

DIRENT_NAME_CAP = 76                          # matches ENTRY_NAME_MAX + 1; >=76 indicates truncation
VISIBLE_ROWS = 11
LIST_Y0 = 36
LIST_ROW_H = 19

# Directory scan flags (S_DIR_FLAGS)
DIR_FLAG_OVERFLOW = 1 << 0                    # > 32 .APP files found
DIR_FLAG_SKIPPED_LONG = 1 << 1                # >= 1 file skipped due to name length > 75 or truncation

# State machine values
ST_IDLE = 0
ST_LOAD_DIR = 1
ST_BROWSE = 2
ST_LOAD_APP = 3
ST_RUNNING = 4
ST_EXIT_REQUESTED = 5
ST_CLEANUP = 6
ST_ERR = 7
ST_CLEANUP_FAILED = 8

# Zone 2 RAM state layout (128 bytes)
SL_STATE_SIZE = 128

OFF_S_STATE = 0x00
OFF_S_LAST = 0x01
OFF_S_SEQ = 0x02
OFF_S_DSEQ = 0x03
OFF_S_ERR_KIND = 0x04
OFF_S_DIR_FLAGS = 0x05
OFF_S_COUNT = 0x06
OFF_S_SEL = 0x08
OFF_S_TOP = 0x0A
OFF_S_FD = 0x0C
OFF_S_OUT = 0x10
OFF_S_RC = 0x14
OFF_S_PKEYS = 0x18
OFF_S_APP_ENTER = 0x1C
OFF_S_APP_KEY = 0x20
OFF_S_APP_RENDER = 0x24
OFF_S_APP_EXIT = 0x28
OFF_S_APP_CODE_SZ = 0x2C
OFF_S_APP_BSS_SZ = 0x30
OFF_S_APP_CRC = 0x34
OFF_S_TICK_REQ = 0x38
OFF_S_FRAME_SEQ = 0x39
OFF_S_APP_ENTERED = 0x3A
OFF_S_EXIT_CALLED = 0x3B
OFF_S_EXIT_REASON = 0x3C
OFF_S_INFLIGHT = 0x3D
OFF_S_ACTIVE_FILES = 0x3E
OFF_S_ACTIVE_DIRS = 0x3F
OFF_S_CLEANUP_CLOSED = 0x40
OFF_S_EXIT_COUNT = 0x42
OFF_S_FILE_HANDLES = 0x44   # 4 * u32 (0x44..0x53)
OFF_S_DIR_HANDLES = 0x54    # 2 * u32 (0x54..0x5B)
OFF_S_ENTER_COUNT = 0x5C    # u16

# Colors (RGB565)
COL_BG = 0x1082
COL_HDR_BG = 0x1928
COL_SUB_BG = 0x2104
COL_SEL_BG = 0x296B
COL_WHITE = 0xFFFF
COL_CYAN = 0x5EBF
COL_GREEN = 0x07E0
COL_YELLOW = 0xFFE0
COL_RED = 0xF800
COL_MUTED = 0xAD55

_MAGIC_W0, _MAGIC_W1 = unpack_from(">II", APP_MAGIC, 0)


def _build_data_blob(data_va: int) -> tuple[bytes, dict[str, int]]:
    """Build DATA_POOL blob: trigger_sid/idx (4 B) + HostApiTable (136 B) + strings + 6x12 font."""
    blob = bytearray(4 + HOST_API_SIZE)
    blob[0:4] = b"\xff\xff\xff\xff"
    sym: dict[str, int] = {
        "trigger_sid": data_va,
        "trigger_idx": data_va + 2,
        "host_api": data_va + 4,
        "host_api_rel": 4,
    }

    def add_cstr(key: str, text: str) -> int:
        va = data_va + len(blob)
        blob.extend(text.encode("ascii") + b"\x00")
        sym[key] = va
        return va

    add_cstr("apps_dir", "C:\\ID-52\\Apps")
    add_cstr("hdr_title", "SD APP LOADER  C:\\ID-52\\Apps")
    add_cstr("empty_apps", "(NO .APP FILES IN C:\\ID-52\\Apps)")
    add_cstr("hint_browse", "[UP/DN]SEL  [ENT]RUN  [VFO]EXIT")
    add_cstr("hint_err", "[ENT] RETRY          [VFO] BACK")
    add_cstr("hint_reboot", "CLEANUP BLOCKED - REBOOT RADIO")
    add_cstr("err_no_sd", "ERR: NO SD CARD DETECTED")
    add_cstr("err_opendir", "ERR: CANNOT OPEN C:\\ID-52\\Apps")
    add_cstr("err_readdir", "ERR: DIRECTORY READ FAILED")
    add_cstr("err_openfile", "ERR: CANNOT OPEN .APP FILE")
    add_cstr("err_bad_magic", "ERR: INVALID .APP HEADER")
    add_cstr("err_bad_abi", "ERR: UNSUPPORTED ABI VERSION")
    add_cstr("err_missing_caps", "ERR: MISSING HOST CAPABILITY")
    add_cstr("err_too_large", "ERR: APP EXCEEDS 32KB ARENA")
    add_cstr("err_bad_crc", "ERR: CRC32 CHECKSUM MISMATCH")
    add_cstr("err_enter_fail", "ERR: APP ON_ENTER FAILED")
    add_cstr("err_cleanup_fail", "ERR: CLEANUP FAILED - REBOOT")

    while len(blob) & 3:
        blob.append(0)
    sym["font"] = data_va + len(blob)
    blob.extend(build_font_blob())

    return bytes(blob), sym


def install(
    rx: bytearray,
    *,
    code_off: int,
    data_va: int,
    sym: dict[str, int],
    ram_base: int,
    profile: fw_resolve.FirmwareProfile,
    sprite_va: int | None = None,
    menu_slot: int | None = None,
    menu_icon_id: int | None = None,
    main_menu_count: int | None = None,
    menu_id_next: int | None = None,
    menu_ico_next: int | None = None,
    localized: bool = False,
    startup_next: int | None = None,
    lcd_cmp_next: int | None = None,
    lcd_draw_next: int | None = None,
    key_hook_next: int | None = None,
    launch_sid: int | None = None,
    menu_ent_next: int | None = None,
    on_activity_fns: list[int] | None = None,
) -> dict[str, int]:
    """Emit RX71M SD App Loader (frozen ABI v1, managed FS, unified lifecycle)."""
    p = profile
    if lcd_cmp_next is None:
        lcd_cmp_next = p.ss_lcd_cmp_target

    key_scan_base = p.g2048_key_ram + (0x4BE1F - 0x4BD67)
    key_prev_base = p.g2048_key_ram + (0x4BD73 - 0x4BD67)

    # Zone 2 RAM state addresses (128 bytes)
    S_STATE = ram_base + OFF_S_STATE
    S_LAST = ram_base + OFF_S_LAST
    S_SEQ = ram_base + OFF_S_SEQ
    S_DSEQ = ram_base + OFF_S_DSEQ
    S_ERR_KIND = ram_base + OFF_S_ERR_KIND
    S_DIR_FLAGS = ram_base + OFF_S_DIR_FLAGS
    S_COUNT = ram_base + OFF_S_COUNT
    S_SEL = ram_base + OFF_S_SEL
    S_TOP = ram_base + OFF_S_TOP
    S_FD = ram_base + OFF_S_FD
    S_OUT = ram_base + OFF_S_OUT
    S_RC = ram_base + OFF_S_RC
    S_PKEYS = ram_base + OFF_S_PKEYS
    S_APP_ENTER = ram_base + OFF_S_APP_ENTER
    S_APP_KEY = ram_base + OFF_S_APP_KEY
    S_APP_RENDER = ram_base + OFF_S_APP_RENDER
    S_APP_EXIT = ram_base + OFF_S_APP_EXIT
    S_APP_CODE_SZ = ram_base + OFF_S_APP_CODE_SZ
    S_APP_BSS_SZ = ram_base + OFF_S_APP_BSS_SZ
    S_APP_CRC = ram_base + OFF_S_APP_CRC
    S_TICK_REQ = ram_base + OFF_S_TICK_REQ
    S_FRAME_SEQ = ram_base + OFF_S_FRAME_SEQ
    S_APP_ENTERED = ram_base + OFF_S_APP_ENTERED
    S_EXIT_CALLED = ram_base + OFF_S_EXIT_CALLED
    S_EXIT_REASON = ram_base + OFF_S_EXIT_REASON
    S_INFLIGHT = ram_base + OFF_S_INFLIGHT
    S_ACTIVE_FILES = ram_base + OFF_S_ACTIVE_FILES
    S_ACTIVE_DIRS = ram_base + OFF_S_ACTIVE_DIRS
    S_CLEANUP_CLOSED = ram_base + OFF_S_CLEANUP_CLOSED
    S_EXIT_COUNT = ram_base + OFF_S_EXIT_COUNT
    S_FILE_HANDLES = ram_base + OFF_S_FILE_HANDLES
    S_DIR_HANDLES = ram_base + OFF_S_DIR_HANDLES
    S_ENTER_COUNT = ram_base + OFF_S_ENTER_COUNT

    c = RxAsm(rx, code_off)

    # =========================================================================
    # 1. Low-level LCD strip & tick helpers (exported via HostApiTable)
    # =========================================================================
    # request_tick(): accepted ONLY while S_STATE == ST_RUNNING; idempotent per frame.
    c.label("request_tick")
    req_tick_pc = c.pc
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R14)
    c.cmp(ST_RUNNING, R14)
    c.bne("rt_ignore")
    c.mov_l(S_TICK_REQ, R14)
    c.mov_b(1, ind(R14))
    c.label("rt_ignore")
    c.rts()

    c.label("blit_strip")
    blit_pc = c.pc
    c.sub(4, R0)
    c.mov_l(0, R2)
    c.mov_w(R2, ind(R0))
    c.mov_w(R1, disp(R0, 2))
    c.mov_l(16, R1)
    c.mov_l(320, R2)
    c.mov_l(R0, R3)
    c.mov_l(LCD_BUF, R4)
    c.call(p.fn_11023d)
    c.add(4, R0)
    c.rts()

    c.label("fill_strip")
    fill_pc = c.pc
    c.mov_l(R1, R2)
    c.mov_l(LCD_BUF, R1)
    c.mov_l(320 * 16, R3)
    c.sstr_w()
    c.rts()

    # draw_text(R1 = cstr, R2 = y, R3 = fg_rgb565, R4 = bg_rgb565)
    # Renders 6x12 Ark Pixel ASCII glyphs 1:1 (y_off=+2 inside 320x16 strip, up to 50 chars).
    c.label("draw_text")
    text_pc = c.pc
    c.pushm(R6, R13)
    c.mov_l(R1, R6)
    c.mov_l(R2, R7)
    c.mov_l(R3, R8)
    c.mov_l(R4, R1)
    c.call(fill_pc)
    c.mov_l(8, R9)
    c.label("dt_ch")
    c.movu_b(postinc(R6), R10)
    c.cmp(0, R10)
    c.beq("dt_blit", wide=True)
    c.mov_l(8 + FONT_MAX_CHARS * FONT_ADVANCE, R1)
    c.cmp(R1, R9)
    c.beq("dt_blit", wide=True)
    c.cmp(0x20, R10)
    c.bltu("dt_sp")
    c.cmp(0x80, R10)
    c.bltu("dt_ok")
    c.label("dt_sp")
    c.mov_l(0x20, R10)
    c.label("dt_ok")
    c.sub(0x20, R10)
    c.mul(FONT_GLYPH_H, R10)
    c.mov_l(sym["font"], R1)
    c.add(R1, R10)
    c.mov_l(0, R11)
    c.label("dt_row")
    c.movu_b(idx(R11, R10), R5)
    c.mov_l(R11, R1)
    c.mul(640, R1)
    c.mov_l(LCD_BUF + FONT_STRIP_Y_OFF * 640, R2)
    c.add(R2, R1)
    c.mov_l(R9, R2)
    c.shll(1, R2)
    c.add(R2, R1)
    c.mov_l(0, R12)
    c.label("dt_col")
    c.mov_l(R5, R2)
    c.shlr(R12, R2)
    c.and_(1, R2)
    c.cmp(0, R2)
    c.beq("dt_nopix")
    c.mov_w(R8, ind(R1))
    c.label("dt_nopix")
    c.add(2, R1)
    c.add(1, R12)
    c.cmp(FONT_GLYPH_W, R12)
    c.bltu("dt_col")
    c.add(1, R11)
    c.cmp(FONT_GLYPH_H, R11)
    c.bltu("dt_row")
    c.add(FONT_ADVANCE, R9)
    c.bra("dt_ch", wide=True)
    c.label("dt_blit")
    c.mov_l(R7, R1)
    c.call(blit_pc)
    c.popm(R6, R13)
    c.rts()

    # =========================================================================
    # 1b. Managed FS Wrappers (exported via HostApiTable; tracks handles & S_INFLIGHT)
    # =========================================================================
    def _inc_inflight() -> None:
        c.mov_l(S_INFLIGHT, R14)
        c.movu_b(ind(R14), R5)
        c.add(1, R5)
        c.mov_b(R5, ind(R14))

    def _dec_inflight(lbl_done: str) -> None:
        c.mov_l(S_INFLIGHT, R14)
        c.movu_b(ind(R14), R5)
        c.cmp(0, R5)
        c.beq(lbl_done)
        c.sub(1, R5)
        c.mov_b(R5, ind(R14))
        c.label(lbl_done)

    # Shared zero-buffer helper for GRP_FS ops that reject NULL attr pointers
    # Preserves R1..R3 so callers can simply assign FS_ATTR_BUF to their attr reg.
    c.label("zero_fs_attr_buf")
    zero_fs_attr_pc = c.pc
    c.pushm(R1, R3)
    c.mov_l(FS_ATTR_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(64, R3)
    c.sstr_b()
    c.popm(R1, R3)
    c.rts()

    # Shared wait + inflight decrement tail for submit-and-wait wrappers
    c.label("fs_wait_inflight")
    c.mov_l(0x46, R2)
    c.label("fs_wait_inflight_r2")
    c.call(p.fn_fs_wait)
    _dec_inflight("fwi_ret")
    c.rts()

    # wrap_fs_open(R1=path, R2=mode, R3=&fd_out, R4=attr) -> R1=rc
    c.label("wrap_fs_open")
    wrap_fs_open_pc = c.pc
    c.pushm(R6, R9)
    c.mov_l(S_FILE_HANDLES, R6)
    c.mov_l(MAX_OPEN_FILES, R8)
    c.mov_l(FD_INVALID, R9)
    c.label("wfo_find")
    c.mov_l(ind(R6), R14)
    c.cmp(R9, R14)
    c.beq("wfo_slot_ok")
    c.add(4, R6)
    c.sub(1, R8)
    c.bne("wfo_find")
    c.mov_l(FS_ERR_HANDLE_FULL, R1)
    c.popm(R6, R9)
    c.rts()
    c.label("wfo_slot_ok")
    c.mov_l(R3, R7)                          # R7 = &fd_out
    _inc_inflight()
    c.call(p.fn_fs_open_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    _dec_inflight("wfo_dec_done")
    c.cmp(0, R1)
    c.bne("wfo_ret")
    c.mov_l(ind(R7), R2)
    c.mov_l(R2, ind(R6))
    c.mov_l(S_ACTIVE_FILES, R14)
    c.movu_b(ind(R14), R2)
    c.add(1, R2)
    c.mov_b(R2, ind(R14))
    c.label("wfo_ret")
    c.popm(R6, R9)
    c.rts()

    # wrap_fs_close(R1=fd) -> R1=rc (rejects unknown / already-closed handles)
    c.label("wrap_fs_close")
    wrap_fs_close_pc = c.pc
    c.pushm(R6, R8)
    c.mov_l(S_FILE_HANDLES, R6)
    c.mov_l(MAX_OPEN_FILES, R7)
    c.label("wfc_find")
    c.mov_l(ind(R6), R8)
    c.cmp(R1, R8)
    c.beq("wfc_found")
    c.add(4, R6)
    c.sub(1, R7)
    c.bne("wfc_find")
    c.mov_l(FS_ERR_BAD_HANDLE, R1)
    c.popm(R6, R8)
    c.rts()
    c.label("wfc_found")
    c.mov_l(FD_INVALID, R8)
    c.mov_l(R8, ind(R6))
    c.mov_l(S_ACTIVE_FILES, R14)
    c.movu_b(ind(R14), R8)
    c.cmp(0, R8)
    c.beq("wfc_call")
    c.sub(1, R8)
    c.mov_b(R8, ind(R14))
    c.label("wfc_call")
    _inc_inflight()
    c.call(p.fn_fs_close)
    _dec_inflight("wfc_ret")
    c.popm(R6, R8)
    c.rts()

    # wrap_fs_opendir(R1=path, R2=&dir_fd_out, R3=attr) -> R1=rc
    c.label("wrap_fs_opendir")
    wrap_fs_opendir_pc = c.pc
    c.pushm(R6, R9)
    c.mov_l(S_DIR_HANDLES, R6)
    c.mov_l(MAX_OPEN_DIRS, R8)
    c.mov_l(FD_INVALID, R9)
    c.label("wfod_find")
    c.mov_l(ind(R6), R14)
    c.cmp(R9, R14)
    c.beq("wfod_slot_ok")
    c.add(4, R6)
    c.sub(1, R8)
    c.bne("wfod_find")
    c.mov_l(FS_ERR_HANDLE_FULL, R1)
    c.popm(R6, R9)
    c.rts()
    c.label("wfod_slot_ok")
    c.mov_l(R2, R7)                          # R7 = &dir_fd_out
    c.cmp(0, R3)
    c.bne("wfod_attr_ok")
    c.call(zero_fs_attr_pc)
    c.mov_l(FS_ATTR_BUF, R3)
    c.label("wfod_attr_ok")
    _inc_inflight()
    c.call(p.fn_fs_opendir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    _dec_inflight("wfod_dec_done")
    c.cmp(0, R1)
    c.bne("wfod_ret")
    c.mov_l(ind(R7), R2)
    c.mov_l(R2, ind(R6))
    c.mov_l(S_ACTIVE_DIRS, R14)
    c.movu_b(ind(R14), R2)
    c.add(1, R2)
    c.mov_b(R2, ind(R14))
    c.label("wfod_ret")
    c.popm(R6, R9)
    c.rts()

    # wrap_fs_closedir(R1=dir_fd) -> R1=rc (rejects unknown / already-closed handles)
    c.label("wrap_fs_closedir")
    wrap_fs_closedir_pc = c.pc
    c.pushm(R6, R8)
    c.mov_l(S_DIR_HANDLES, R6)
    c.mov_l(MAX_OPEN_DIRS, R7)
    c.label("wfcd_find")
    c.mov_l(ind(R6), R8)
    c.cmp(R1, R8)
    c.beq("wfcd_found")
    c.add(4, R6)
    c.sub(1, R7)
    c.bne("wfcd_find")
    c.mov_l(FS_ERR_BAD_HANDLE, R1)
    c.popm(R6, R8)
    c.rts()
    c.label("wfcd_found")
    c.mov_l(FD_INVALID, R8)
    c.mov_l(R8, ind(R6))
    c.mov_l(S_ACTIVE_DIRS, R14)
    c.movu_b(ind(R14), R8)
    c.cmp(0, R8)
    c.beq("wfcd_call")
    c.sub(1, R8)
    c.mov_b(R8, ind(R14))
    c.label("wfcd_call")
    _inc_inflight()
    c.call(p.fn_fs_closedir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    _dec_inflight("wfcd_ret")
    c.popm(R6, R8)
    c.rts()

    # Submit-and-wait managed FS wrappers
    def _emit_submit_wrapper(lbl: str, target_pc: int) -> int:
        c.label(lbl)
        pc = c.pc
        _inc_inflight()
        c.call(target_pc)
        c.bra("fs_wait_inflight", wide=True)
        return pc

    wrap_fs_read_pc = _emit_submit_wrapper("wrap_fs_read", p.fn_fs_read_submit)
    wrap_fs_write_pc = _emit_submit_wrapper("wrap_fs_write", p.fn_fs_write_submit)
    wrap_fs_lseek_pc = _emit_submit_wrapper("wrap_fs_lseek", p.fn_fs_lseek_submit)

    # Stock fn_fs_mkdir_submit / fn_fs_rmdir_submit do NOT accept NULL attr pointers;
    # supply a zeroed 64-byte FS_ATTR_BUF when the app passes NULL.
    c.label("wrap_fs_mkdir")
    wrap_fs_mkdir_pc = c.pc
    c.cmp(0, R3)
    c.bne("wfmk_call")
    c.call(zero_fs_attr_pc)
    c.mov_l(FS_ATTR_BUF, R3)
    c.label("wfmk_call")
    _inc_inflight()
    c.call(p.fn_fs_mkdir_submit)
    c.bra("fs_wait_inflight", wide=True)

    c.label("wrap_fs_rmdir")
    wrap_fs_rmdir_pc = c.pc
    c.cmp(0, R2)
    c.bne("wfrd_call")
    c.call(zero_fs_attr_pc)
    c.mov_l(FS_ATTR_BUF, R2)
    c.label("wfrd_call")
    _inc_inflight()
    c.call(p.fn_fs_rmdir_submit)
    c.bra("fs_wait_inflight", wide=True)

    wrap_fs_readdir_pc = _emit_submit_wrapper("wrap_fs_readdir", p.fn_fs_readdir_submit)
    wrap_fs_unlink_pc = _emit_submit_wrapper("wrap_fs_unlink", p.fn_fs_unlink_submit)

    # Extended FS wrappers (CAP_FS_EXT, ABI v1.1): media_info waits on flag 0x44!
    c.label("wrap_fs_media_info")
    wrap_fs_media_info_pc = c.pc
    _inc_inflight()
    c.call(p.fn_fs_media_info_submit)
    c.mov_l(0x44, R2)
    c.bra("fs_wait_inflight_r2", wide=True)

    wrap_fs_stat_pc = _emit_submit_wrapper("wrap_fs_stat", p.fn_fs_stat_submit)
    wrap_fs_rename_pc = _emit_submit_wrapper("wrap_fs_rename", p.fn_fs_rename_submit)
    wrap_fs_setattr_pc = _emit_submit_wrapper("wrap_fs_setattr", p.fn_fs_setattr_submit)
    wrap_fs_sync_pc = _emit_submit_wrapper("wrap_fs_sync", p.fn_fs_sync_submit)

    # =========================================================================
    # 1c. Unified App Cleanup: cleanup_app() -> R1 = 0 (clean) / 1 (blocked: inflight > 0)
    # =========================================================================
    c.label("cleanup_app")
    cleanup_pc = c.pc
    c.pushm(R6, R9)
    # Always stop tick requests immediately
    c.mov_l(S_TICK_REQ, R14)
    c.mov_b(0, ind(R14))

    # Call on_exit(R1 = &HostApiTable, R2 = reason) exactly once if on_enter was invoked
    c.mov_l(S_APP_ENTERED, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("ca_sweep_files")
    c.mov_l(S_EXIT_CALLED, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.bne("ca_sweep_files")
    c.mov_b(1, ind(R14))
    c.mov_l(S_EXIT_COUNT, R14)
    c.movu_w(ind(R14), R1)
    c.add(1, R1)
    c.mov_w(R1, ind(R14))
    c.mov_l(S_APP_EXIT, R14)
    c.mov_l(ind(R14), R5)
    c.cmp(0, R5)
    c.beq("ca_sweep_files")
    c.mov_l(sym["host_api"], R1)
    c.mov_l(S_EXIT_REASON, R14)
    c.movu_b(ind(R14), R2)
    c.jsr(R5)

    # Close any leaked file handles still open after on_exit
    c.label("ca_sweep_files")
    c.mov_l(S_FILE_HANDLES, R6)
    c.mov_l(MAX_OPEN_FILES, R7)
    c.mov_l(FD_INVALID, R8)
    c.label("ca_f_loop")
    c.mov_l(ind(R6), R1)
    c.cmp(R8, R1)
    c.beq("ca_f_next")
    c.mov_l(R8, ind(R6))
    c.call(p.fn_fs_close)
    c.mov_l(S_CLEANUP_CLOSED, R14)
    c.movu_b(ind(R14), R2)
    c.add(1, R2)
    c.mov_b(R2, ind(R14))
    c.label("ca_f_next")
    c.add(4, R6)
    c.sub(1, R7)
    c.bne("ca_f_loop")
    c.mov_l(S_ACTIVE_FILES, R14)
    c.mov_b(0, ind(R14))

    # Close any leaked directory handles still open after on_exit
    c.mov_l(S_DIR_HANDLES, R6)
    c.mov_l(MAX_OPEN_DIRS, R7)
    c.label("ca_d_loop")
    c.mov_l(ind(R6), R1)
    c.cmp(R8, R1)
    c.beq("ca_d_next")
    c.mov_l(R8, ind(R6))
    c.call(p.fn_fs_closedir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.mov_l(S_CLEANUP_CLOSED, R14)
    c.movu_b(ind(R14), R2)
    c.add(1, R2)
    c.mov_b(R2, ind(R14))
    c.label("ca_d_next")
    c.add(4, R6)
    c.sub(1, R7)
    c.bne("ca_d_loop")
    c.mov_l(S_ACTIVE_DIRS, R14)
    c.mov_b(0, ind(R14))

    # Refuse to reuse arena if any managed I/O is still in flight
    c.mov_l(S_INFLIGHT, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("ca_clear_ptrs")
    c.mov_l(1, R1)
    c.popm(R6, R9)
    c.rts()

    c.label("ca_clear_ptrs")
    c.mov_l(0, R1)
    for addr in (S_APP_ENTER, S_APP_KEY, S_APP_RENDER, S_APP_EXIT):
        c.mov_l(addr, R14)
        c.mov_l(R1, ind(R14))
    c.mov_l(S_APP_ENTERED, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(0, R1)
    c.popm(R6, R9)
    c.rts()

    # =========================================================================
    # 2. Formatting helpers & IEEE 802.3 CRC32
    # =========================================================================
    c.label("fmt_hex8")
    hex8_pc = c.pc
    c.shll(24, R2)
    c.mov_l(2, R3)
    c.bra("fh_loop")

    c.label("fmt_hex32")
    hex32_pc = c.pc
    c.mov_l(8, R3)
    c.label("fh_loop")
    c.mov_l(R2, R4)
    c.shlr(28, R4)
    c.cmp(10, R4)
    c.bltu("fh_dig")
    c.add(7, R4)
    c.label("fh_dig")
    c.add(ord("0"), R4)
    c.mov_b(R4, postinc(R1))
    c.shll(4, R2)
    c.sub(1, R3)
    c.bne("fh_loop")
    c.rts()

    c.label("fmt_u32_dec")
    dec_pc = c.pc
    c.pushm(R6, R8)
    c.sub(16, R0)
    c.mov_l(0, R6)
    c.cmp(0, R2)
    c.bne("fd_loop")
    c.mov_l(ord("0"), R3)
    c.mov_b(R3, postinc(R1))
    c.bra("fd_done")
    c.label("fd_loop")
    c.mov_l(R2, R7)
    c.mov_l(10, R8)
    c.divu(R8, R2)
    c.mov_l(R2, R3)
    c.mul(10, R3)
    c.sub(R3, R7)
    c.add(ord("0"), R7)
    c.mov_b(R7, idx(R6, R0))
    c.add(1, R6)
    c.cmp(0, R2)
    c.bne("fd_loop")
    c.label("fd_rev")
    c.sub(1, R6)
    c.movu_b(idx(R6, R0), R3)
    c.mov_b(R3, postinc(R1))
    c.cmp(0, R6)
    c.bne("fd_rev")
    c.label("fd_done")
    c.add(16, R0)
    c.popm(R6, R8)
    c.rts()

    # crc32_update(R1 = crc, R2 = buf, R3 = len) -> R1 = updated crc
    c.label("crc32_update")
    crc_pc = c.pc
    c.pushm(R6, R7)
    c.cmp(0, R3)
    c.beq("cu_done")
    c.label("cu_byte")
    c.movu_b(postinc(R2), R6)
    c.xor(R6, R1)
    c.mov_l(8, R7)
    c.label("cu_bit")
    c.mov_l(R1, R6)
    c.and_(1, R6)
    c.shlr(1, R1)
    c.cmp(0, R6)
    c.beq("cu_nopoly")
    c.xor(0xEDB88320, R1)
    c.label("cu_nopoly")
    c.sub(1, R7)
    c.bne("cu_bit")
    c.sub(1, R3)
    c.bne("cu_byte")
    c.label("cu_done")
    c.popm(R6, R7)
    c.rts()

    # =========================================================================
    # 3. Entry & path helpers (84 B stride: +0 size, +4 app_ver, +8 name[76])
    # =========================================================================
    c.label("entry_ptr")
    entry_ptr_pc = c.pc
    c.mul(ENTRY_STRIDE, R1)                  # * 84
    c.mov_l(ENTRY_TABLE, R2)
    c.add(R2, R1)
    c.rts()

    # build_selected_path(): PATH_BUF = "C:\ID-52\Apps\" + ENTRY[S_SEL].name
    c.label("build_selected_path")
    build_path_pc = c.pc
    c.mov_l(S_SEL, R1)
    c.movu_w(ind(R1), R1)
    # fall through into build_entry_path(R1 = entry index)
    c.label("build_entry_path")
    build_entry_path_pc = c.pc
    c.pushm(R6, R7)
    c.call(entry_ptr_pc)
    c.add(8, R1, R6)                         # &entry.name[0]
    c.mov_l(sym["apps_dir"], R2)
    c.mov_l(PATH_BUF, R7)
    c.label("bp_dir")
    c.movu_b(postinc(R2), R1)
    c.cmp(0, R1)
    c.beq("bp_sep")
    c.mov_b(R1, postinc(R7))
    c.bra("bp_dir")
    c.label("bp_sep")
    c.mov_l(ord("\\"), R1)
    c.mov_b(R1, postinc(R7))
    c.label("bp_nm")
    c.movu_b(postinc(R6), R1)
    c.mov_b(R1, postinc(R7))
    c.cmp(0, R1)
    c.bne("bp_nm")
    c.popm(R6, R7)
    c.rts()

    # =========================================================================
    # 4. load_dir() -- scans C:\ID-52\Apps\ for *.APP files (case-insensitive)
    #    Distinguishes confirmed GRP_FS_EOF (0xFFFFB97E) from real read errors,
    #    flags >32 apps (DIR_FLAG_OVERFLOW), and skips truncated/overlong names.
    # =========================================================================
    c.label("load_dir")
    load_dir_pc = c.pc
    c.pushm(R6, R12)
    c.call(p.ss_backlight)

    c.mov_l(S_DIR_FLAGS, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(FS_ATTR_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(64, R3)
    c.sstr_b()
    c.mov_l(LFN_BUF, R14)
    c.mov_b(0, ind(R14))

    # opendir("C:\ID-52\Apps", &S_FD, FS_ATTR_BUF)
    c.mov_l(sym["apps_dir"], R1)
    c.mov_l(S_FD, R2)
    c.mov_l(FS_ATTR_BUF, R3)
    c.call(p.fn_fs_opendir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))
    c.cmp(0, R1)
    c.beq("ld_open_ok")

    c.mov_l(p.ram_sd_state, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.bne("ld_err_dir")
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(ERR_NO_SD, ind(R14))
    c.bra("ld_err_set")
    c.label("ld_err_dir")
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(ERR_OPENDIR, ind(R14))
    c.label("ld_err_set")
    c.mov_l(S_COUNT, R14)
    c.mov_w(0, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_ERR, ind(R14))
    c.popm(R6, R12)
    c.rts()

    c.label("ld_open_ok")
    c.mov_l(0, R6)                           # app count
    c.mov_l(0, R8)                           # dirent in_offset

    c.label("ld_loop")
    c.mov_l(FS_DIRENT_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(64, R3)
    c.sstr_b()
    c.mov_l(FS_DIRENT_BUF, R9)
    c.mov_l(FS_NAME_BUF, R1)
    c.mov_l(R1, disp(R9, 0x08))
    c.mov_l(DIRENT_NAME_CAP, R1)
    c.mov_w(R1, disp(R9, 0x0C))
    c.mov_l(R8, disp(R9, 0x2C))
    c.mov_l(FS_NAME_BUF, R14)
    c.mov_b(0, ind(R14))

    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(FS_DIRENT_BUF, R2)
    c.call(p.fn_fs_readdir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.cmp(0, R1)
    c.beq("ld_got_dirent")
    # Only confirmed GRP_FS_EOF (0xFFFFB97E) is normal end-of-directory
    c.mov_l(GRP_FS_EOF, R2)
    c.cmp(R2, R1)
    c.beq("ld_close", wide=True)

    # Real readdir error: save original RC, close dir, enter ST_ERR
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.call(p.fn_fs_closedir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.mov_l(p.ram_sd_state, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.bne("ld_err_rd")
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(ERR_NO_SD, ind(R14))
    c.bra("ld_err_set", wide=True)
    c.label("ld_err_rd")
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(ERR_READDIR, ind(R14))
    c.bra("ld_err_set", wide=True)

    c.label("ld_got_dirent")
    c.mov_l(FS_DIRENT_BUF, R9)
    c.mov_l(disp(R9, 0x30), R8)              # next_offset

    c.movu_w(disp(R9, 0x0C), R10)            # name_len
    # Dirent type: 3=LFN, 1=FILE
    c.movu_b(disp(R9, 0x0E), R11)
    c.cmp(3, R11)
    c.bne("ld_not_lfn")
    # If LFN name_len >= DIRENT_NAME_CAP (76), mark truncated sentinel 0xFF
    c.cmp(DIRENT_NAME_CAP, R10)
    c.bltu("ld_lfn_fit")
    c.mov_l(LFN_BUF, R14)
    c.mov_b(0xFF, ind(R14))
    c.bra("ld_loop", wide=True)
    c.label("ld_lfn_fit")
    c.mov_l(FS_NAME_BUF, R1)
    c.mov_l(0, R2)
    c.mov_b(R2, idx(R10, R1))
    c.mov_l(LFN_BUF, R1)
    c.mov_l(FS_NAME_BUF, R2)
    c.mov_l(R10, R3)
    c.add(1, R3)
    c.smovf()
    c.bra("ld_loop", wide=True)

    c.label("ld_not_lfn")
    c.cmp(1, R11)
    c.beq("ld_is_file")
    c.mov_l(LFN_BUF, R14)
    c.mov_b(0, ind(R14))
    c.bra("ld_loop", wide=True)

    c.label("ld_is_file")
    # Check if pending LFN was marked truncated (0xFF)
    c.mov_l(LFN_BUF, R12)
    c.movu_b(ind(R12), R1)
    c.cmp(0xFF, R1)
    c.beq("ld_mark_long", wide=True)
    c.cmp(0, R1)
    c.bne("ld_have_name")
    # Using short name from FS_NAME_BUF: check truncation too
    c.cmp(DIRENT_NAME_CAP, R10)
    c.bltu("ld_short_fit")
    c.bra("ld_mark_long", wide=True)
    c.label("ld_short_fit")
    c.mov_l(FS_NAME_BUF, R1)
    c.mov_l(0, R2)
    c.mov_b(R2, idx(R10, R1))
    c.mov_l(FS_NAME_BUF, R12)
    c.label("ld_have_name")

    # Measure name length (R7); skip & flag if > ENTRY_NAME_MAX (75)
    c.mov_l(0, R7)
    c.label("ld_slen")
    c.movu_b(idx(R7, R12), R1)
    c.cmp(0, R1)
    c.beq("ld_slen_done")
    c.add(1, R7)
    c.bra("ld_slen")
    c.label("ld_slen_done")
    c.cmp(ENTRY_NAME_MAX, R7)
    c.bleu("ld_len_ok")
    c.bra("ld_mark_long", wide=True)
    c.label("ld_len_ok")
    c.cmp(5, R7)
    c.bgeu("ld_chk_ext")
    c.bra("ld_skip_file", wide=True)
    c.label("ld_chk_ext")
    c.mov_l(R7, R10)
    c.sub(4, R10)
    c.movu_b(idx(R10, R12), R1)
    c.cmp(ord("."), R1)
    c.bne("ld_skip_file", wide=True)
    c.add(1, R10)
    c.movu_b(idx(R10, R12), R1)
    c.and_(0xDF, R1)
    c.cmp(ord("A"), R1)
    c.bne("ld_skip_file", wide=True)
    c.add(1, R10)
    c.movu_b(idx(R10, R12), R1)
    c.and_(0xDF, R1)
    c.cmp(ord("P"), R1)
    c.bne("ld_skip_file", wide=True)
    c.add(1, R10)
    c.movu_b(idx(R10, R12), R1)
    c.and_(0xDF, R1)
    c.cmp(ord("P"), R1)
    c.bne("ld_skip_file", wide=True)

    # If already at MAX_APPS (32), flag DIR_FLAG_OVERFLOW and skip storing
    c.cmp(MAX_APPS, R6)
    c.bltu("ld_store_entry")
    c.mov_l(S_DIR_FLAGS, R14)
    c.movu_b(ind(R14), R1)
    c.or_(DIR_FLAG_OVERFLOW, R1)
    c.mov_b(R1, ind(R14))
    c.bra("ld_skip_file")

    c.label("ld_store_entry")
    # Store ENTRY_TABLE[R6]: +0 = file_size, +4 = app_ver (0), +8 = full name (<= 75 B + NUL)
    c.mov_l(R6, R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R10)
    c.mov_l(FS_DIRENT_BUF, R9)
    c.mov_l(disp(R9, 0x14), R1)
    c.mov_l(R1, ind(R10))
    c.mov_l(0, R1)
    c.mov_l(R1, disp(R10, 4))
    c.add(8, R10, R1)
    c.mov_l(0, R3)
    c.label("ld_cp_nm")
    c.movu_b(postinc(R12), R4)
    c.cmp(0, R4)
    c.beq("ld_cp_done")
    c.mov_b(R4, postinc(R1))
    c.add(1, R3)
    c.cmp(ENTRY_NAME_MAX, R3)
    c.bltu("ld_cp_nm")
    c.label("ld_cp_done")
    c.mov_l(0, R4)
    c.mov_b(R4, ind(R1))
    c.add(1, R6)
    c.bra("ld_skip_file")

    c.label("ld_mark_long")
    c.mov_l(S_DIR_FLAGS, R14)
    c.movu_b(ind(R14), R1)
    c.or_(DIR_FLAG_SKIPPED_LONG, R1)
    c.mov_b(R1, ind(R14))

    c.label("ld_skip_file")
    c.mov_l(LFN_BUF, R14)
    c.mov_b(0, ind(R14))
    c.bra("ld_loop", wide=True)

    c.label("ld_close")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.call(p.fn_fs_closedir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)

    # Peek 80-byte SdAppHeader for each scanned .APP to cache app_ver (0x48)
    c.mov_l(0, R7)
    c.label("ld_peek_loop")
    c.cmp(R6, R7)
    c.bltu("ld_peek_body")
    c.bra("ld_peek_done", wide=True)
    c.label("ld_peek_body")
    c.mov_l(R7, R1)
    c.call(build_entry_path_pc)
    c.mov_l(PATH_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(S_FD, R3)
    c.mov_l(0, R4)
    c.call(p.fn_fs_open_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.cmp(0, R1)
    c.bne("ld_peek_next")
    c.mov_l(S_OUT, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(HDR_BUF, R2)
    c.mov_l(APP_HEADER_SIZE, R3)
    c.mov_l(S_OUT, R4)
    c.call(p.fn_fs_read_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.call(p.fn_fs_close)
    c.mov_l(S_OUT, R14)
    c.mov_l(ind(R14), R1)
    c.cmp(APP_HEADER_SIZE, R1)
    c.bne("ld_peek_next")
    c.mov_l(HDR_BUF, R9)
    c.mov_l(ind(R9), R1)
    c.mov_l(_MAGIC_W0, R2)
    c.cmp(R2, R1)
    c.bne("ld_peek_next")
    c.mov_l(disp(R9, 4), R1)
    c.mov_l(_MAGIC_W1, R2)
    c.cmp(R2, R1)
    c.bne("ld_peek_next")
    c.movu_w(disp(R9, HEADER_OFFSETS["header_size"]), R1)
    c.cmp(APP_HEADER_SIZE, R1)
    c.bne("ld_peek_next")
    c.mov_l(R7, R1)
    c.call(entry_ptr_pc)
    c.mov_l(disp(R9, HEADER_OFFSETS["app_ver"]), R2)
    c.mov_l(R2, disp(R1, 4))
    c.label("ld_peek_next")
    c.add(1, R7)
    c.bra("ld_peek_loop", wide=True)
    c.label("ld_peek_done")

    c.mov_l(S_COUNT, R14)
    c.mov_w(R6, ind(R14))
    c.cmp(0, R6)
    c.bne("ld_clamp")
    c.mov_l(S_SEL, R14)
    c.mov_w(0, ind(R14))
    c.mov_l(S_TOP, R14)
    c.mov_w(0, ind(R14))
    c.bra("ld_done_ok")
    c.label("ld_clamp")
    c.mov_l(S_SEL, R14)
    c.movu_w(ind(R14), R1)
    c.cmp(R6, R1)
    c.bltu("ld_sel_ok")
    c.mov_l(R6, R1)
    c.sub(1, R1)
    c.mov_w(R1, ind(R14))
    c.label("ld_sel_ok")
    c.mov_l(S_TOP, R14)
    c.movu_w(ind(R14), R2)
    c.cmp(R1, R2)
    c.bleu("ld_done_ok")
    c.mov_w(R1, ind(R14))
    c.label("ld_done_ok")
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_BROWSE, ind(R14))
    c.popm(R6, R12)
    c.rts()

    # =========================================================================
    # 5. load_app() -- validates frozen 80 B header, loads code, zeros .bss,
    #    resets handle tables, calls on_enter(host_api). On enter failure,
    #    runs unified cleanup_app() while preserving original ERR_ENTER_FAIL + RC.
    # =========================================================================
    c.label("load_app")
    load_app_pc = c.pc
    c.pushm(R6, R13)
    c.call(p.ss_backlight)

    # Clear lifecycle flags before validation (rejected packages never invoke on_exit)
    c.mov_l(S_APP_ENTERED, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(S_EXIT_CALLED, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(S_TICK_REQ, R14)
    c.mov_b(0, ind(R14))

    # Open PATH_BUF read-only
    c.mov_l(PATH_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(S_FD, R3)
    c.mov_l(0, R4)
    c.call(p.fn_fs_open_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))
    c.cmp(0, R1)
    c.beq("la_open_ok")
    c.mov_l(ERR_OPENFILE, R1)
    c.bra("la_fail_noclose", wide=True)

    # Read 80-byte SdAppHeader into HDR_BUF
    c.label("la_open_ok")
    c.mov_l(S_OUT, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(HDR_BUF, R2)
    c.mov_l(APP_HEADER_SIZE, R3)
    c.mov_l(S_OUT, R4)
    c.call(p.fn_fs_read_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.mov_l(S_OUT, R14)
    c.mov_l(ind(R14), R1)
    c.cmp(APP_HEADER_SIZE, R1)
    c.beq("la_chk_magic")
    c.mov_l(ERR_BAD_MAGIC, R1)
    c.bra("la_fail_close", wide=True)

    # Check magic "ID52SD1\0" and header_size == 80
    c.label("la_chk_magic")
    c.mov_l(HDR_BUF, R6)
    c.mov_l(ind(R6), R1)
    c.mov_l(_MAGIC_W0, R2)
    c.cmp(R2, R1)
    c.bne("la_bad_magic")
    c.mov_l(disp(R6, 4), R1)
    c.mov_l(_MAGIC_W1, R2)
    c.cmp(R2, R1)
    c.bne("la_bad_magic")
    c.movu_w(disp(R6, HEADER_OFFSETS["header_size"]), R1)
    c.cmp(APP_HEADER_SIZE, R1)
    c.beq("la_chk_abi")
    c.label("la_bad_magic")
    c.mov_l(ERR_BAD_MAGIC, R1)
    c.bra("la_fail_close", wide=True)

    # Check abi_major == 1, flags == APP_FLAG_PRESWAPPED, and min_api_size
    c.label("la_chk_abi")
    c.movu_w(disp(R6, HEADER_OFFSETS["abi_major"]), R1)
    c.cmp(APP_ABI_MAJOR, R1)
    c.bne("la_bad_abi")
    c.movu_w(disp(R6, HEADER_OFFSETS["flags"]), R1)
    c.mov_l(R1, R2)
    c.and_(APP_FLAG_PRESWAPPED, R2)
    c.cmp(0, R2)
    c.beq("la_bad_abi")
    c.and_(~APP_FLAGS_KNOWN & 0xFFFF, R1)
    c.cmp(0, R1)
    c.bne("la_bad_abi")
    c.movu_w(disp(R6, HEADER_OFFSETS["min_api_size"]), R1)
    c.cmp(HOST_API_MIN_HEADER_SIZE, R1)
    c.bltu("la_bad_abi")
    c.mov_l(R1, R2)
    c.and_(3, R2)
    c.cmp(0, R2)
    c.bne("la_bad_abi")
    c.mov_l(HOST_API_SIZE, R2)
    c.cmp(R2, R1)
    c.bleu("la_chk_caps")
    c.label("la_bad_abi")
    c.mov_l(ERR_BAD_ABI, R1)
    c.bra("la_fail_close", wide=True)

    # Check required_caps subset of HOST_CAPS_V1
    c.label("la_chk_caps")
    c.mov_l(disp(R6, HEADER_OFFSETS["required_caps"]), R1)
    c.mov_l(~HOST_CAPS_V1 & 0xFFFFFFFF, R2)
    c.and_(R2, R1)
    c.cmp(0, R1)
    c.beq("la_chk_size")
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))                    # expose missing cap bits in RC=
    c.mov_l(ERR_MISSING_CAPS, R1)
    c.bra("la_fail_close", wide=True)

    # Check code_size (R7) & bss_size (R8) fit in 32 KiB APP_ARENA_SIZE
    c.label("la_chk_size")
    c.mov_l(disp(R6, HEADER_OFFSETS["code_size"]), R7)
    c.mov_l(disp(R6, HEADER_OFFSETS["bss_size"]), R8)
    c.cmp(0, R7)
    c.beq("la_too_large")
    c.mov_l(R7, R1)
    c.and_(3, R1)
    c.cmp(0, R1)
    c.bne("la_too_large")
    c.mov_l(APP_ARENA_SIZE, R2)
    c.cmp(R2, R7)
    c.bgtu("la_too_large")
    c.cmp(R2, R8)
    c.bgtu("la_too_large")
    c.add(R7, R8, R1)
    c.cmp(R2, R1)
    c.bleu("la_chk_offs")
    c.label("la_too_large")
    c.mov_l(ERR_TOO_LARGE, R1)
    c.bra("la_fail_close", wide=True)

    # Verify all 4 entry offsets < code_size
    c.label("la_chk_offs")
    c.mov_l(disp(R6, HEADER_OFFSETS["off_on_enter"]), R9)
    c.mov_l(disp(R6, HEADER_OFFSETS["off_on_key"]), R10)
    c.mov_l(disp(R6, HEADER_OFFSETS["off_on_render"]), R11)
    c.mov_l(disp(R6, HEADER_OFFSETS["off_on_exit"]), R12)
    c.cmp(R7, R9)
    c.bgeu("la_bad_hdr_far")
    c.cmp(R7, R10)
    c.bgeu("la_bad_hdr_far")
    c.cmp(R7, R11)
    c.bgeu("la_bad_hdr_far")
    c.cmp(R7, R12)
    c.bltu("la_chk_asset")
    c.label("la_bad_hdr_far")
    c.bra("la_bad_magic", wide=True)

    # Verify trailing asset layout consistency
    c.label("la_chk_asset")
    c.mov_l(disp(R6, HEADER_OFFSETS["asset_size"]), R1)
    c.mov_l(disp(R6, HEADER_OFFSETS["asset_offset"]), R2)
    c.cmp(0, R1)
    c.bne("la_chk_asset_pos")
    c.cmp(0, R2)
    c.bne("la_bad_hdr_far")
    c.mov_l(disp(R6, HEADER_OFFSETS["asset_crc32"]), R3)
    c.cmp(0, R3)
    c.bne("la_bad_hdr_far")
    c.bra("la_read_payload")
    c.label("la_chk_asset_pos")
    c.mov_l(APP_HEADER_SIZE, R3)
    c.add(R7, R3)
    c.cmp(R3, R2)
    c.bltu("la_bad_hdr_far")

    # Read code_size bytes directly into APP_LOAD_BASE (0x0006C000)
    c.label("la_read_payload")
    c.mov_l(S_OUT, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(APP_LOAD_BASE, R2)
    c.mov_l(R7, R3)
    c.mov_l(S_OUT, R4)
    c.call(p.fn_fs_read_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.call(p.fn_fs_close)

    c.mov_l(S_OUT, R14)
    c.mov_l(ind(R14), R1)
    c.cmp(R7, R1)
    c.beq("la_crc")
    c.mov_l(ERR_BAD_MAGIC, R1)
    c.bra("la_fail_noclose", wide=True)

    # Verify IEEE CRC32 over HDR_BUF[0..71] + APP_LOAD_BASE[0..code_size-1]
    c.label("la_crc")
    c.mov_l(0xFFFFFFFF, R1)
    c.mov_l(HDR_BUF, R2)
    c.mov_l(APP_CRC_PREFIX_SIZE, R3)
    c.call(crc_pc)
    c.mov_l(APP_LOAD_BASE, R2)
    c.mov_l(R7, R3)
    c.call(crc_pc)
    c.not_(R1)
    c.mov_l(S_APP_CRC, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(disp(R6, HEADER_OFFSETS["crc32"]), R2)
    c.cmp(R2, R1)
    c.beq("la_zero_bss")
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))                    # expose actual CRC in RC= for diagnostics
    c.mov_l(ERR_BAD_CRC, R1)
    c.bra("la_fail_noclose", wide=True)

    # Zero .bss at APP_LOAD_BASE + code_size
    c.label("la_zero_bss")
    c.cmp(0, R8)
    c.beq("la_save_ptrs")
    c.mov_l(APP_LOAD_BASE, R1)
    c.add(R7, R1)
    c.mov_l(0, R2)
    c.mov_l(R8, R3)
    c.sstr_b()

    # Save resolved entry addresses and reset handle tables
    c.label("la_save_ptrs")
    c.mov_l(APP_LOAD_BASE, R13)
    c.add(R13, R9)
    c.add(R13, R10)
    c.add(R13, R11)
    c.add(R13, R12)
    c.mov_l(S_APP_ENTER, R14)
    c.mov_l(R9, ind(R14))
    c.mov_l(S_APP_KEY, R14)
    c.mov_l(R10, ind(R14))
    c.mov_l(S_APP_RENDER, R14)
    c.mov_l(R11, ind(R14))
    c.mov_l(S_APP_EXIT, R14)
    c.mov_l(R12, ind(R14))
    c.mov_l(S_APP_CODE_SZ, R14)
    c.mov_l(R7, ind(R14))
    c.mov_l(S_APP_BSS_SZ, R14)
    c.mov_l(R8, ind(R14))

    # Reset managed handle tables & counters
    c.mov_l(FD_INVALID, R1)
    c.mov_l(S_FILE_HANDLES, R14)
    for i in range(MAX_OPEN_FILES):
        c.mov_l(R1, disp(R14, i * 4))
    c.mov_l(S_DIR_HANDLES, R14)
    for i in range(MAX_OPEN_DIRS):
        c.mov_l(R1, disp(R14, i * 4))
    for addr in (S_INFLIGHT, S_ACTIVE_FILES, S_ACTIVE_DIRS, S_CLEANUP_CLOSED, S_EXIT_REASON):
        c.mov_l(addr, R14)
        c.mov_b(0, ind(R14))

    # Mark entered and call app's on_enter(R1 = &HostApiTable)
    c.mov_l(S_APP_ENTERED, R14)
    c.mov_b(1, ind(R14))
    c.mov_l(S_ENTER_COUNT, R14)
    c.movu_w(ind(R14), R1)
    c.add(1, R1)
    c.mov_w(R1, ind(R14))

    c.mov_l(sym["host_api"], R1)
    c.jsr(R9)
    c.cmp(0, R1)
    c.beq("la_running")

    # on_enter failed: preserve original RC + ERR_ENTER_FAIL, run unified cleanup
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_EXIT_REASON, R14)
    c.mov_b(EXIT_REASON_ENTER_FAIL, ind(R14))
    c.call(cleanup_pc)
    c.cmp(0, R1)
    c.beq("la_enter_err")
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(ERR_CLEANUP_FAIL, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_CLEANUP_FAILED, ind(R14))
    c.popm(R6, R13)
    c.rts()

    c.label("la_enter_err")
    c.mov_l(ERR_ENTER_FAIL, R1)
    c.bra("la_fail_noclose")

    c.label("la_running")
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_RUNNING, ind(R14))
    c.popm(R6, R13)
    c.rts()

    c.label("la_fail_close")
    c.push_l(R1)
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.call(p.fn_fs_close)
    c.pop(R1)
    c.label("la_fail_noclose")
    c.mov_l(S_TICK_REQ, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(R1, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_ERR, ind(R14))
    c.popm(R6, R13)
    c.rts()

    # =========================================================================
    # 6. render_ui() -- draws Loader browser or error UI (ST_BROWSE / ST_ERR / ST_CLEANUP_FAILED)
    # =========================================================================
    c.label("render_ui")
    render_pc = c.pc
    c.pushm(R6, R13)

    # Clear 320x280 screen with COL_BG
    c.mov_l(COL_BG, R1)
    c.call(fill_pc)
    c.mov_l(0, R6)
    c.label("ru_clr")
    c.mov_l(R6, R1)
    c.call(blit_pc)
    c.add(16, R6)
    c.mov_l(272, R1)
    c.cmp(R1, R6)
    c.bltu("ru_clr")
    c.mov_l(264, R1)
    c.call(blit_pc)

    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R6)
    c.cmp(ST_ERR, R6)
    c.beq("ru_err", wide=True)
    c.cmp(ST_CLEANUP_FAILED, R6)
    c.beq("ru_err", wide=True)

    # Header (y=0)
    c.mov_l(sym["hdr_title"], R1)
    c.mov_l(0, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)

    # Sub-header (y=18): "<N> APPS   SEL <S>/<N>[ +MORE][ !LONG]"
    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_COUNT, R14)
    c.movu_w(ind(R14), R7)
    c.mov_l(R7, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " APPS")
    c.cmp(0, R7)
    c.beq("rb_sub_flags")
    c.store_ascii(R1, R4, " SEL ")
    c.mov_l(S_SEL, R14)
    c.movu_w(ind(R14), R2)
    c.add(1, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, "/")
    c.mov_l(R7, R2)
    c.call(dec_pc)
    c.label("rb_sub_flags")
    c.mov_l(S_DIR_FLAGS, R14)
    c.movu_b(ind(R14), R8)
    c.btst(0, R8)
    c.beq("rb_chk_flong")
    c.store_ascii(R1, R4, " +MORE")
    c.label("rb_chk_flong")
    c.btst(1, R8)
    c.beq("rb_sub_end")
    c.store_ascii(R1, R4, " !LONG")
    c.label("rb_sub_end")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(LINE_BUF, R1)
    c.mov_l(18, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_SUB_BG, R4)
    c.call(text_pc)

    c.cmp(0, R7)
    c.bne("rb_list")
    c.mov_l(sym["empty_apps"], R1)
    c.mov_l(LIST_Y0 + 38, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.bra("rb_footer", wide=True)

    c.label("rb_list")
    c.mov_l(0, R8)
    c.label("rb_row")
    c.mov_l(S_TOP, R14)
    c.movu_w(ind(R14), R9)
    c.add(R8, R9)
    c.cmp(R7, R9)
    c.bltu("rb_has")
    c.bra("rb_footer", wide=True)
    c.label("rb_has")

    c.mov_l(R9, R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R10)

    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_SEL, R14)
    c.movu_w(ind(R14), R11)
    c.cmp(R11, R9)
    c.bne("rb_unsel")
    c.store_ascii(R1, R4, "> ")
    c.bra("rb_cp")
    c.label("rb_unsel")
    c.store_ascii(R1, R4, "  ")
    c.label("rb_cp")
    c.add(8, R10, R12)
    c.mov_l(0, R13)
    c.label("rb_ch")
    c.cmp(29, R13)
    c.beq("rb_pad")
    c.movu_b(postinc(R12), R4)
    c.cmp(0, R4)
    c.beq("rb_pad")
    c.mov_b(R4, postinc(R1))
    c.add(1, R13)
    c.bra("rb_ch")
    c.label("rb_pad")
    c.mov_l(30, R2)
    c.mov_l(ord(" "), R4)
    c.label("rb_sp")
    c.cmp(R2, R13)
    c.bgeu("rb_ver")
    c.mov_b(R4, postinc(R1))
    c.add(1, R13)
    c.bra("rb_sp")
    c.label("rb_ver")
    c.mov_l(R1, R12)                         # version column start
    c.mov_l(disp(R10, 4), R13)               # entry.app_ver (0x00MMmmpp)
    c.cmp(0, R13)
    c.bne("rb_ver_fmt")
    c.store_ascii(R1, R4, "---")
    c.bra("rb_vpad")
    c.label("rb_ver_fmt")
    c.mov_l(ord("v"), R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(R13, R2)
    c.shlr(16, R2)
    c.and_(0xFF, R2)
    c.call(dec_pc)
    c.mov_l(ord("."), R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(R13, R2)
    c.shlr(8, R2)
    c.and_(0xFF, R2)
    c.call(dec_pc)
    c.mov_l(ord("."), R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(R13, R2)
    c.and_(0xFF, R2)
    c.call(dec_pc)
    c.label("rb_vpad")
    c.mov_l(ord(" "), R4)
    c.mov_b(R4, postinc(R1))                 # at least 1 space separator
    c.add(9, R12, R2)                        # version column width = 9
    c.label("rb_vsp")
    c.cmp(R2, R1)
    c.bgeu("rb_sz")
    c.mov_b(R4, postinc(R1))
    c.bra("rb_vsp")
    c.label("rb_sz")
    c.mov_l(ind(R10), R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " B")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))

    c.mov_l(COL_GREEN, R3)
    c.cmp(R11, R9)
    c.bne("rb_bg_n")
    c.mov_l(COL_SEL_BG, R4)
    c.bra("rb_draw")
    c.label("rb_bg_n")
    c.mov_l(COL_BG, R4)
    c.label("rb_draw")
    c.mov_l(R8, R2)
    c.mul(LIST_ROW_H, R2)
    c.add(LIST_Y0, R2)
    c.mov_l(LINE_BUF, R1)
    c.call(text_pc)

    c.add(1, R8)
    c.cmp(VISIBLE_ROWS, R8)
    c.bgeu("rb_footer")
    c.bra("rb_row", wide=True)

    c.label("rb_footer")
    c.mov_l(sym["hint_browse"], R1)
    c.mov_l(260, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)
    c.bra("ru_ret", wide=True)

    # Error UI (ST_ERR / ST_CLEANUP_FAILED)
    c.label("ru_err")
    c.mov_l(sym["hdr_title"], R1)
    c.mov_l(0, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)

    c.mov_l(S_ERR_KIND, R14)
    c.movu_b(ind(R14), R7)
    err_cases = (
        (ERR_NO_SD, "re_nosd", "err_no_sd"),
        (ERR_OPENDIR, "re_odir", "err_opendir"),
        (ERR_READDIR, "re_rdir", "err_readdir"),
        (ERR_OPENFILE, "re_ofile", "err_openfile"),
        (ERR_BAD_MAGIC, "re_magic", "err_bad_magic"),
        (ERR_BAD_ABI, "re_abi", "err_bad_abi"),
        (ERR_MISSING_CAPS, "re_caps", "err_missing_caps"),
        (ERR_TOO_LARGE, "re_large", "err_too_large"),
        (ERR_BAD_CRC, "re_crc", "err_bad_crc"),
        (ERR_CLEANUP_FAIL, "re_clean", "err_cleanup_fail"),
    )
    for code, lbl, _ in err_cases:
        c.cmp(code, R7)
        c.beq(lbl)
    c.mov_l(sym["err_enter_fail"], R1)
    c.bra("re_show", wide=True)
    for _, lbl, key in err_cases:
        c.label(lbl)
        c.mov_l(sym[key], R1)
        c.bra("re_show", wide=True)

    c.label("re_show")
    c.mov_l(72, R2)
    c.mov_l(COL_RED, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)

    c.mov_l(LINE_BUF, R1)
    c.store_ascii(R1, R4, "RC=")
    c.mov_l(S_RC, R14)
    c.mov_l(ind(R14), R2)
    c.call(hex32_pc)
    c.store_ascii(R1, R4, "  SD=")
    c.mov_l(p.ram_sd_state, R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(LINE_BUF, R1)
    c.mov_l(104, R2)
    c.mov_l(COL_YELLOW, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)

    c.cmp(ST_CLEANUP_FAILED, R6)
    c.bne("re_hint_norm")
    c.mov_l(sym["hint_reboot"], R1)
    c.bra("re_hint_draw")
    c.label("re_hint_norm")
    c.mov_l(sym["hint_err"], R1)
    c.label("re_hint_draw")
    c.mov_l(260, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)

    c.label("ru_ret")
    c.popm(R6, R13)
    c.rts()

    # =========================================================================
    # 7. Native menu [ENT] launch hook + active-only keypad hook
    # =========================================================================
    menu_ent_pc = 0
    if launch_sid is not None:
        ent_next = menu_ent_next if menu_ent_next is not None else p.menu_ent_target
        c.label("menu_ent_hook")
        menu_ent_pc = c.pc
        rx[p.menu_ent_hook : p.menu_ent_hook + 4] = branch(p.menu_ent_hook, menu_ent_pc, 5)
        c.cmp(launch_sid, R1)
        c.beq("meh_launch")
        c.bra_a(ent_next)
        c.label("meh_launch")
        c.mov_l(S_STATE, R14)
        c.mov_w(0, disp(R14, OFF_S_SEL))
        c.mov_w(0, disp(R14, OFF_S_TOP))
        c.mov_b(ERR_NONE, disp(R14, OFF_S_ERR_KIND))
        c.mov_b(0, disp(R14, OFF_S_TICK_REQ))
        c.mov_b(ST_LOAD_DIR, disp(R14, OFF_S_STATE))
        c.movu_b(disp(R14, OFF_S_SEQ), R15)
        c.add(1, R15)
        c.mov_b(R15, disp(R14, OFF_S_SEQ))
        c.mov_l(key_scan_base, R15)
        c.mov_l(ind(R15), R15)
        c.mov_l(R15, disp(R14, OFF_S_PKEYS))
        c.call(p.fn_89b03)
        c.call(p.ss_backlight)
        c.rts()

    c.label("key_hook")
    key_hook_pc = c.pc
    c.hook(p.g2048_key_hook)
    c.mov_l(S_STATE, R6)
    c.movu_b(ind(R6), R14)
    c.cmp(ST_IDLE, R14)
    c.bne("kh_active", wide=True)
    c.label("kh_chain")
    if key_hook_next is not None:
        c.bra_a(key_hook_next)
    else:
        c.mov_l(p.g2048_key_ram, R6)
        c.bra_a(p.g2048_key_hook + 6)

    c.label("kh_active")
    c.pushm(R1, R5)
    c.mov_l(key_scan_base, R6)
    c.mov_l(S_PKEYS, R7)
    c.mov_l(ind(R6), R1)
    c.mov_l(ind(R7), R2)
    c.not_(R2)
    c.and_(R2, R1)
    c.cmp(0, R1)
    c.beq("kh_no_bl")
    c.call(p.ss_backlight)
    c.label("kh_no_bl")

    # Compute rising edges: R4=row0, R1=row1, R3=row2
    c.movu_b(ind(R6), R4)
    c.movu_b(ind(R7), R2)
    c.mov_b(R4, ind(R7))
    c.not_(R2)
    c.and_(R2, R4)
    c.movu_b(disp(R6, 1), R1)
    c.movu_b(disp(R7, 1), R2)
    c.mov_b(R1, disp(R7, 1))
    c.not_(R2)
    c.and_(R2, R1)
    c.movu_b(disp(R6, 2), R3)
    c.movu_b(disp(R7, 2), R2)
    c.mov_b(R3, disp(R7, 2))
    c.not_(R2)
    c.and_(R2, R3)
    c.movu_b(disp(R6, 3), R2)
    c.mov_b(R2, disp(R7, 3))

    c.mov_l(S_STATE, R5)
    c.movu_b(ind(R5), R5)
    c.cmp(ST_BROWSE, R5)
    c.beq("kh_browse", wide=True)
    c.cmp(ST_RUNNING, R5)
    c.beq("kh_running", wide=True)
    c.cmp(ST_ERR, R5)
    c.beq("kh_err", wide=True)
    # ST_LOAD_DIR, ST_LOAD_APP, ST_EXIT_REQUESTED, ST_CLEANUP, ST_CLEANUP_FAILED: ignore keys
    c.bra("kh_done", wide=True)

    # --- ST_BROWSE ---
    c.label("kh_browse")
    c.btst(2, R3)                            # [VFO] -> exit to App Hub
    c.beq("kb_chk_cnt")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_IDLE, ind(R5))
    c.call(p.fn_89b03)
    c.bra("kh_done", wide=True)

    c.label("kb_chk_cnt")
    c.mov_l(S_COUNT, R5)
    c.movu_w(ind(R5), R2)
    c.cmp(0, R2)
    c.beq("kh_done", wide=True)

    c.btst(2, R1)                            # [UP]
    c.beq("kb_chk_dn")
    c.mov_l(S_SEL, R5)
    c.movu_w(ind(R5), R2)
    c.cmp(0, R2)
    c.beq("kh_done", wide=True)
    c.sub(1, R2)
    c.mov_w(R2, ind(R5))
    c.mov_l(S_TOP, R5)
    c.movu_w(ind(R5), R3)
    c.cmp(R3, R2)
    c.bgeu("kb_up_ok")
    c.mov_w(R2, ind(R5))
    c.label("kb_up_ok")
    c.bra("kh_bump", wide=True)

    c.label("kb_chk_dn")
    c.btst(0, R1)                            # [DOWN]
    c.beq("kb_chk_run")
    c.mov_l(S_SEL, R5)
    c.movu_w(ind(R5), R3)
    c.add(1, R3)
    c.cmp(R2, R3)
    c.bltu("kb_dn_ok")
    c.bra("kh_done", wide=True)
    c.label("kb_dn_ok")
    c.mov_w(R3, ind(R5))
    c.mov_l(S_TOP, R5)
    c.movu_w(ind(R5), R2)
    c.add(VISIBLE_ROWS, R2, R4)
    c.cmp(R4, R3)
    c.bltu("kb_dn_done")
    c.mov_l(R3, R2)
    c.sub(VISIBLE_ROWS - 1, R2)
    c.mov_w(R2, ind(R5))
    c.label("kb_dn_done")
    c.bra("kh_bump", wide=True)

    c.label("kb_chk_run")
    c.btst(1, R1)                            # [ENT]
    c.bne("kb_do_run")
    c.btst(1, R3)                            # [RIGHT]
    c.beq("kh_done", wide=True)
    c.label("kb_do_run")
    c.call(build_path_pc)
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_APP, ind(R5))
    c.bra("kh_bump", wide=True)

    # --- ST_RUNNING ---
    c.label("kh_running")
    # Emergency exit chord: [MENU] (row0 bit 2) + [VFO] (row2 bit 2) held simultaneously
    c.movu_b(ind(R6), R2)
    c.btst(2, R2)
    c.beq("kr_dispatch")
    c.movu_b(disp(R6, 2), R2)
    c.btst(2, R2)
    c.beq("kr_dispatch")
    c.mov_l(S_TICK_REQ, R5)
    c.mov_b(0, ind(R5))
    c.mov_l(S_EXIT_REASON, R5)
    c.mov_b(EXIT_REASON_CHORD, ind(R5))
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_EXIT_REQUESTED, ind(R5))
    c.bra("kh_bump", wide=True)

    c.label("kr_dispatch")
    c.mov_l(R4, R2)
    c.or_(R1, R2)
    c.or_(R3, R2)
    c.cmp(0, R2)
    c.beq("kh_done", wide=True)

    # Call app's on_key(R1=row0, R2=row1, R3=row2)
    c.mov_l(R1, R2)
    c.mov_l(R4, R1)
    c.mov_l(S_APP_KEY, R5)
    c.mov_l(ind(R5), R5)
    c.jsr(R5)
    c.cmp(2, R1)
    c.beq("kr_exit")
    c.cmp(1, R1)
    c.beq("kh_bump")
    c.bra("kh_done", wide=True)
    c.label("kr_exit")
    c.mov_l(S_TICK_REQ, R5)
    c.mov_b(0, ind(R5))
    c.mov_l(S_EXIT_REASON, R5)
    c.mov_b(EXIT_REASON_NORMAL, ind(R5))
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_EXIT_REQUESTED, ind(R5))
    c.bra("kh_bump", wide=True)

    # --- ST_ERR ---
    c.label("kh_err")
    c.btst(1, R1)                            # [ENT] -> retry load_dir
    c.beq("ke_chk_vfo")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_DIR, ind(R5))
    c.bra("kh_bump", wide=True)
    c.label("ke_chk_vfo")
    c.btst(2, R3)                            # [VFO] -> back to browse or exit
    c.beq("kh_done", wide=True)
    c.mov_l(S_ERR_KIND, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(ERR_OPENFILE, R2)
    c.bgeu("ke_back_dir")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_IDLE, ind(R5))
    c.call(p.fn_89b03)
    c.bra("kh_done", wide=True)
    c.label("ke_back_dir")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_DIR, ind(R5))

    c.label("kh_bump")
    c.mov_l(S_SEQ, R5)
    c.movu_b(ind(R5), R2)
    c.add(1, R2)
    c.mov_b(R2, ind(R5))
    c.call(p.fn_89b03)

    c.label("kh_done")
    for fn_pc in on_activity_fns or ():
        c.call(fn_pc)
    c.popm(R1, R5)

    c.label("kh_swallow")
    c.mov_l(key_prev_base, R7)
    c.mov_l(S_STATE, R6)
    c.movu_b(ind(R6), R14)
    c.cmp(ST_IDLE, R14)
    c.beq("ks_sync_exit")
    c.mov_l(0, R14)
    c.bra("ks_store")
    c.label("ks_sync_exit")
    c.mov_l(key_scan_base, R6)
    c.mov_l(ind(R6), R14)
    c.label("ks_store")
    c.mov_l(R14, ind(R7))
    c.mov_l(0, R1)
    c.popm(R6, R10)
    c.rts()

    # =========================================================================
    # 8. LCD compare & draw hooks (chained cleanly)
    # =========================================================================
    c.label("lcd_cmp_hook")
    lcd_cmp_pc = c.pc
    rx[p.ss_lcd_cmp : p.ss_lcd_cmp + 4] = branch(p.ss_lcd_cmp, lcd_cmp_pc, 5)
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R15)
    c.cmp(ST_IDLE, R15)
    c.bne("lc_active")
    c.movu_b(disp(R14, OFF_S_LAST), R5)
    c.cmp(0, R5)
    c.bne("lc_dirty")
    c.bra_a(lcd_cmp_next)

    c.label("lc_active")
    c.cmp(ST_LOAD_DIR, R15)
    c.beq("lc_dirty")
    c.cmp(ST_LOAD_APP, R15)
    c.beq("lc_dirty")
    c.cmp(ST_EXIT_REQUESTED, R15)
    c.beq("lc_dirty")
    c.cmp(ST_CLEANUP, R15)
    c.beq("lc_dirty")
    c.movu_b(disp(R14, OFF_S_LAST), R5)
    c.cmp(0, R5)
    c.beq("lc_dirty")
    # S_TICK_REQ is honored ONLY in ST_RUNNING
    c.cmp(ST_RUNNING, R15)
    c.bne("lc_chk_seq")
    c.movu_b(disp(R14, OFF_S_TICK_REQ), R5)
    c.cmp(0, R5)
    c.bne("lc_dirty")
    c.label("lc_chk_seq")
    c.movu_b(disp(R14, OFF_S_SEQ), R15)
    c.movu_b(disp(R14, OFF_S_DSEQ), R5)
    c.cmp(R5, R15)
    c.bne("lc_dirty")
    c.bra_a(lcd_cmp_next)
    c.label("lc_dirty")
    c.mov_l(1, R1)
    c.rts()

    c.label("lcd_draw_hook")
    lcd_draw_pc = c.pc
    c.hook(p.ss_lcd_draw)
    c.mov_l(S_STATE, R15)
    c.movu_b(ind(R15), R15)
    c.cmp(ST_IDLE, R15)
    c.bne("ld_active")
    c.mov_l(S_LAST, R1)
    c.movu_b(ind(R1), R2)
    c.cmp(0, R2)
    c.beq("ld_chain_next")
    c.mov_b(0, ind(R1))
    c.mov_l(0xFFFF, R8)
    c.mov_l(R8, R1)
    c.call(p.fn_12d808)
    c.movu_b(R7, R14)
    c.label("ld_chain_next")
    if lcd_draw_next is not None:
        c.bra_a(lcd_draw_next)
    else:
        c.mov_l(p.ss_lcd_draw_imm, R15)
        c.bra_a(p.ss_lcd_draw + 6)

    c.label("ld_active")
    # Snapshot S_SEQ at the start of the frame so newer key events aren't dropped
    c.mov_l(S_SEQ, R14)
    c.movu_b(ind(R14), R1)
    c.mov_l(S_FRAME_SEQ, R14)
    c.mov_b(R1, ind(R14))

    c.mov_l(S_LAST, R1)
    c.mov_b(1, ind(R1))
    c.mov_l(0xFFFF, R1)
    c.call(p.fn_12d808)

    c.mov_l(S_STATE, R15)
    c.movu_b(ind(R15), R15)
    c.cmp(ST_EXIT_REQUESTED, R15)
    c.beq("ld_do_cleanup")
    c.cmp(ST_CLEANUP, R15)
    c.bne("ld_chk_dir")

    c.label("ld_do_cleanup")
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_CLEANUP, ind(R14))
    c.call(cleanup_pc)
    c.cmp(0, R1)
    c.beq("ld_clean_ok")
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(ERR_CLEANUP_FAIL, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_CLEANUP_FAILED, ind(R14))
    c.bra("ld_dispatch_render")
    c.label("ld_clean_ok")
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_LOAD_DIR, ind(R14))
    c.call(load_dir_pc)
    c.bra("ld_dispatch_render")

    c.label("ld_chk_dir")
    c.cmp(ST_LOAD_DIR, R15)
    c.bne("ld_chk_app")
    c.call(load_dir_pc)
    c.bra("ld_dispatch_render")
    c.label("ld_chk_app")
    c.cmp(ST_LOAD_APP, R15)
    c.bne("ld_dispatch_render")
    c.call(load_app_pc)

    c.label("ld_dispatch_render")
    c.mov_l(S_STATE, R15)
    c.movu_b(ind(R15), R15)
    c.cmp(ST_RUNNING, R15)
    c.bne("ld_loader_ui")
    # Clear S_TICK_REQ before on_render; app calls API_FN_REQUEST_TICK if it wants another frame.
    c.mov_l(S_TICK_REQ, R14)
    c.mov_b(0, ind(R14))
    # Call RAM app's on_render(R1 = &HostApiTable)
    c.mov_l(sym["host_api"], R1)
    c.mov_l(S_APP_RENDER, R5)
    c.mov_l(ind(R5), R5)
    c.jsr(R5)
    c.bra("ld_finish")

    c.label("ld_loader_ui")
    c.call(render_pc)

    c.label("ld_finish")
    # Acknowledge only the frame-start sequence snapshot
    c.mov_l(S_FRAME_SEQ, R2)
    c.movu_b(ind(R2), R2)
    c.mov_l(S_DSEQ, R1)
    c.mov_b(R2, ind(R1))
    # Wake next frame ONLY if still ST_RUNNING and app requested a tick
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(ST_RUNNING, R1)
    c.bne("ld_no_tick")
    c.mov_l(S_TICK_REQ, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("ld_no_tick")
    c.call(p.fn_89b03)
    c.label("ld_no_tick")
    c.bra_a(p.fn_12b91b)

    # =========================================================================
    # 9. Main MENU Page 2 hooks (Light/Dark icon + label + 2px blue border)
    # =========================================================================
    menu_id_check_pc = 0
    menu_ico_pc = 0
    if sprite_va is not None and menu_slot is not None and menu_icon_id is not None:
        cnt = main_menu_count if main_menu_count is not None else (menu_slot + 1)
        rx[p.g2048_menu_cnt : p.g2048_menu_cnt + 2] = bytes([0x66, (cnt << 4) | 0x0F])
        rx[p.g2048_menu_rwrap : p.g2048_menu_rwrap + 2] = bytes([0x61, ((cnt - 1) << 4) | 0x03])
        rx[p.g2048_menu_lwrap : p.g2048_menu_lwrap + 2] = bytes([0x66, ((cnt - 1) << 4) | 0x04])

        c.label("sl_decode_pb16")
        c.pushm(R4, R5)
        c.label("spb_loop")
        c.cmp(0, R3)
        c.beq("spb_done", wide=True)
        c.movu_b(postinc(R1), R4)
        c.btst(7, R4)
        c.bne("spb_rep", wide=True)
        c.add(1, R4)
        c.sub(R4, R3)
        c.label("spb_lit")
        c.movu_b(postinc(R1), R5)
        c.shll(8, R5)
        c.movu_b(postinc(R1), R14)
        c.or_(R14, R5)
        c.mov_w(R5, postinc(R2))
        c.sub(1, R4)
        c.bne("spb_lit")
        c.bra("spb_loop")
        c.label("spb_rep")
        c.and_(0x7F, R4)
        c.add(1, R4)
        c.sub(R4, R3)
        c.movu_b(postinc(R1), R5)
        c.shll(8, R5)
        c.movu_b(postinc(R1), R14)
        c.or_(R14, R5)
        c.label("spb_repl")
        c.mov_w(R5, postinc(R2))
        c.sub(1, R4)
        c.bne("spb_repl")
        c.bra("spb_loop")
        c.label("spb_done")
        c.popm(R4, R5)
        c.rts()

        c.label("sl_decode_idx")
        sl_decode_idx_pc = c.pc
        c.mul(R1, R2)
        c.mov_l(R2, R3)
        c.mov_l(sprite_va, R14)
        c.mov_l(R4, R1)
        c.shll(2, R1)
        c.add(R14, R1)
        c.mov_l(ind(R1), R1)
        c.add(R14, R1)
        c.mov_l(hub.SCRATCHPAD_ADDR, R2)
        c.bra("sl_decode_pb16", wide=True)

        c.label("sl_draw_border")
        sl_border_pc = hub.emit_menu_border(c, "sdmb", hub.SCRATCHPAD_ADDR)

        c.label("menu_id_hook")
        rx[p.g2048_menu_id_hook : p.g2048_menu_id_hook + 8] = (
            branch(p.g2048_menu_id_hook, c.pc) + b"\x03\x03\x03\x03"
        )
        c.mov_l(ind(R7), R8)
        c.add(1, R14)
        c.add(1, R5)
        c.movu_b(ind(R8), R8)
        c.label("menu_id_check")
        menu_id_check_pc = c.pc
        c.cmp(menu_icon_id, R14)
        c.bne("smih_next")
        c.mov_l(menu_icon_id, R8)
        c.bra_a(p.g2048_menu_id_hook + 8)
        c.label("smih_next")
        if menu_id_next is not None:
            c.bra_a(menu_id_next)
        else:
            c.bra_a(p.g2048_menu_id_hook + 8)

        c.label("menu_icon_hook")
        menu_ico_pc = c.pc
        c.hook(p.g2048_menu_ico_hook)
        c.cmp(menu_icon_id, R14)
        c.beq("smico_draw")
        if menu_ico_next is not None:
            c.bra_a(menu_ico_next)
        else:
            c.mov_l(ind(R6), R15)
            c.mov_b(R14, R7)
            c.mov_l(ind(R0), R2)
            c.bra_a(p.g2048_menu_ico_hook + 6)

        c.label("smico_draw")
        c.mov_l(ind(R0), R2)
        c.cmp(R2, R10)
        c.sceq_l(R9)
        c.mov_l(p.theme_ram, R1)
        c.movu_b(ind(R1), R7)

        # 1) 106x55 icon at [R6] rect
        c.mov_l(ind(R6), R15)
        c.shll(3, R15)
        c.add(R13, R15)
        c.mov_w(ind(R15), R1)
        c.mov_w(R1, disp(R0, 16))
        c.mov_w(disp(R15, 2), disp(R0, 18))
        c.mov_l(menu_assets.MENU_ICO_H, R1)
        c.mov_l(menu_assets.MENU_ICO_W, R2)
        c.mov_l(menu_assets.IDX_ICO_LIGHT, R4)
        c.cmp(0, R7)
        c.beq("smico_ico_th")
        c.mov_l(menu_assets.IDX_ICO_DARK, R4)
        c.label("smico_ico_th")
        c.call(sl_decode_idx_pc)
        c.cmp(0, R9)
        c.beq("smico_ico_blit")
        c.mov_l(0, R1)
        c.mov_l(hub.MENU_SEL_CORE_LIGHT, R2)
        c.mov_l(hub.MENU_SEL_AA_LIGHT, R3)
        c.cmp(0, R7)
        c.beq("smico_ico_bc")
        c.mov_l(hub.MENU_SEL_CORE_DARK, R2)
        c.mov_l(hub.MENU_SEL_AA_DARK, R3)
        c.label("smico_ico_bc")
        c.call(sl_border_pc)
        c.label("smico_ico_blit")
        c.mov_l(menu_assets.MENU_ICO_H, R1)
        c.mov_l(menu_assets.MENU_ICO_W, R2)
        c.add(16, R0, R3)
        c.mov_l(hub.SCRATCHPAD_ADDR, R4)
        c.call(p.fn_11023d)

        # 2) 106x24 label at 4[R6] rect (switches to ZH when localized & lang != 0)
        c.mov_l(disp(R6, 4), R15)
        c.shll(3, R15)
        c.add(R13, R15)
        c.mov_w(ind(R15), R1)
        c.mov_w(R1, disp(R0, 16))
        c.mov_w(disp(R15, 2), disp(R0, 18))
        c.mov_l(menu_assets.MENU_LBL_H, R1)
        c.mov_l(menu_assets.MENU_LBL_W, R2)
        c.mov_l(menu_assets.IDX_LBL_LIGHT, R4)
        c.cmp(0, R7)
        c.beq("smico_lbl_th")
        c.mov_l(menu_assets.IDX_LBL_DARK, R4)
        c.label("smico_lbl_th")
        if localized:
            c.mov_l(p.settings_base + 0x1AAF, R15)
            c.movu_b(ind(R15), R15)
            c.cmp(0, R15)
            c.beq("smico_lbl_dec")
            c.mov_l(menu_assets.IDX_LBL_LIGHT_ZH, R4)
            c.cmp(0, R7)
            c.beq("smico_lbl_dec")
            c.mov_l(menu_assets.IDX_LBL_DARK_ZH, R4)
            c.label("smico_lbl_dec")
        c.call(sl_decode_idx_pc)
        c.cmp(0, R9)
        c.beq("smico_lbl_blit")
        c.mov_l(1, R1)
        c.mov_l(hub.MENU_SEL_CORE_LIGHT, R2)
        c.mov_l(hub.MENU_SEL_AA_LIGHT, R3)
        c.cmp(0, R7)
        c.beq("smico_lbl_bc")
        c.mov_l(hub.MENU_SEL_CORE_DARK, R2)
        c.mov_l(hub.MENU_SEL_AA_DARK, R3)
        c.label("smico_lbl_bc")
        c.call(sl_border_pc)
        c.label("smico_lbl_blit")
        c.mov_l(menu_assets.MENU_LBL_H, R1)
        c.mov_l(menu_assets.MENU_LBL_W, R2)
        c.add(16, R0, R3)
        c.mov_l(hub.SCRATCHPAD_ADDR, R4)
        c.call(p.fn_11023d)
        c.bra_a(p.fn_12e1b9)

    # =========================================================================
    # 10. Startup state clear (128 bytes at ram_base + FD_INVALID handle slots)
    # =========================================================================
    c.label("startup_clr")
    startup_pc = c.pc

    def _clear_state() -> None:
        c.mov_l(ram_base, R14)
        c.mov_l(0, R15)
        for off in range(0, SL_STATE_SIZE, 4):
            c.mov_l(R15, disp(R14, off))
        c.mov_l(FD_INVALID, R15)
        for i in range(MAX_OPEN_FILES):
            c.mov_l(R15, disp(R14, OFF_S_FILE_HANDLES + i * 4))
        for i in range(MAX_OPEN_DIRS):
            c.mov_l(R15, disp(R14, OFF_S_DIR_HANDLES + i * 4))

    c.startup(p, startup_next, _clear_state)

    c.finish()
    code_size = c.pc - code_off
    if code_size > CODE_RESERVE:
        raise ValueError(f"sd_loader code overflowed reserved slot: {code_size} B > {CODE_RESERVE} B")
    return {
        "code_bytes": code_size,
        "req_tick_pc": req_tick_pc,
        "blit_pc": blit_pc,
        "fill_pc": fill_pc,
        "text_pc": text_pc,
        "crc_pc": crc_pc,
        "cleanup_pc": cleanup_pc,
        "wrap_fs_open_pc": wrap_fs_open_pc,
        "wrap_fs_read_pc": wrap_fs_read_pc,
        "wrap_fs_write_pc": wrap_fs_write_pc,
        "wrap_fs_lseek_pc": wrap_fs_lseek_pc,
        "wrap_fs_close_pc": wrap_fs_close_pc,
        "wrap_fs_mkdir_pc": wrap_fs_mkdir_pc,
        "wrap_fs_rmdir_pc": wrap_fs_rmdir_pc,
        "wrap_fs_opendir_pc": wrap_fs_opendir_pc,
        "wrap_fs_readdir_pc": wrap_fs_readdir_pc,
        "wrap_fs_closedir_pc": wrap_fs_closedir_pc,
        "wrap_fs_unlink_pc": wrap_fs_unlink_pc,
        "wrap_fs_media_info_pc": wrap_fs_media_info_pc,
        "wrap_fs_stat_pc": wrap_fs_stat_pc,
        "wrap_fs_rename_pc": wrap_fs_rename_pc,
        "wrap_fs_setattr_pc": wrap_fs_setattr_pc,
        "wrap_fs_sync_pc": wrap_fs_sync_pc,
        "build_path_pc": build_path_pc,
        "load_dir_pc": load_dir_pc,
        "load_app_pc": load_app_pc,
        "render_pc": render_pc,
        "key_hook_pc": key_hook_pc,
        "menu_ent_pc": menu_ent_pc,
        "lcd_cmp_pc": lcd_cmp_pc,
        "lcd_draw_pc": lcd_draw_pc,
        "startup_pc": startup_pc,
        "menu_id_check_pc": menu_id_check_pc,
        "menu_ico_pc": menu_ico_pc,
    }


def populate_host_api_table(
    buf: bytearray,
    api_off: int,
    profile: fw_resolve.FirmwareProfile,
    info: dict[str, int],
) -> None:
    """Write the 34-word big-endian frozen HostApiTable v1 (0x00..0x84) into ``buf`` at ``api_off``."""
    p = profile
    entries = (
        APP_ABI_MAJOR,                      # 0x00 API_ABI_MAJOR
        HOST_API_SIZE,                      # 0x04 API_SIZE
        HOST_CAPS_V1,                       # 0x08 API_CAPS
        APP_VER,                            # 0x0C API_LOADER_VERSION
        APP_LOAD_BASE,                      # 0x10 API_LOAD_BASE
        APP_ARENA_SIZE,                     # 0x14 API_ARENA_SIZE
        p.theme_ram,                        # 0x18 API_THEME_ADDR
        LCD_BUF,                            # 0x1C API_LCD_BUF_ADDR
        p.ram_sd_state,                     # 0x20 API_SD_STATE_ADDR
        BASE + p.fn_11023d,                 # 0x24 API_FN_LCD_BLIT
        BASE + p.fn_111cb9,                 # 0x28 API_FN_LCD_FILL
        BASE + p.fn_89b03,                  # 0x2C API_FN_LCD_REFRESH
        BASE + p.ss_backlight,              # 0x30 API_FN_BACKLIGHT
        BASE + info["text_pc"],             # 0x34 API_FN_DRAW_TEXT
        BASE + info["fill_pc"],             # 0x38 API_FN_FILL_STRIP
        BASE + info["blit_pc"],             # 0x3C API_FN_BLIT_STRIP
        BASE + info["req_tick_pc"],         # 0x40 API_FN_REQUEST_TICK
        BASE + info["wrap_fs_open_pc"],     # 0x44 API_FN_FS_OPEN
        BASE + info["wrap_fs_read_pc"],     # 0x48 API_FN_FS_READ
        BASE + info["wrap_fs_write_pc"],    # 0x4C API_FN_FS_WRITE
        BASE + info["wrap_fs_lseek_pc"],    # 0x50 API_FN_FS_LSEEK
        BASE + info["wrap_fs_close_pc"],    # 0x54 API_FN_FS_CLOSE
        BASE + info["wrap_fs_mkdir_pc"],    # 0x58 API_FN_FS_MKDIR
        BASE + info["wrap_fs_rmdir_pc"],    # 0x5C API_FN_FS_RMDIR
        BASE + info["wrap_fs_opendir_pc"],  # 0x60 API_FN_FS_OPENDIR
        BASE + info["wrap_fs_readdir_pc"],  # 0x64 API_FN_FS_READDIR
        BASE + info["wrap_fs_closedir_pc"], # 0x68 API_FN_FS_CLOSEDIR
        BASE + info["wrap_fs_unlink_pc"],   # 0x6C API_FN_FS_UNLINK
        BASE + p.fn_eeprom_read,            # 0x70 API_FN_EEPROM_READ
        BASE + p.fn_spi_init,               # 0x74 API_FN_SPI_INIT
        BASE + p.fn_spi_reset,              # 0x78 API_FN_SPI_RESET
        BASE + p.fn_spi_read,               # 0x7C API_FN_SPI_READ
        BASE + p.fn_spi_pin_a,              # 0x80 API_FN_SPI_PIN_A
        BASE + p.fn_spi_pin_b,              # 0x84 API_FN_SPI_PIN_B
        BASE + info["wrap_fs_media_info_pc"],  # 0x88 API_FN_FS_MEDIA_INFO
        BASE + info["wrap_fs_stat_pc"],     # 0x8C API_FN_FS_STAT
        BASE + info["wrap_fs_rename_pc"],   # 0x90 API_FN_FS_RENAME
        BASE + info["wrap_fs_setattr_pc"],  # 0x94 API_FN_FS_SETATTR
        BASE + info["wrap_fs_sync_pc"],     # 0x98 API_FN_FS_SYNC
        p.ram_utc_offset,                   # 0x9C API_UTC_OFFSET_ADDR
    )
    assert len(entries) == HOST_API_COUNT
    pack_into(f">{HOST_API_COUNT}I", buf, api_off, *entries)


def install_bundle(ctx: hub.BundleContext) -> None:
    """Install SD App Loader via App Hub + Main MENU Page 2 slot (left of 2048)."""
    p = ctx.profile
    app_id = ctx.alloc_app_id()
    code_off = ctx.alloc_code(CODE_RESERVE, "sd_loader")
    ram_addr = ctx.alloc_ram_state(SL_STATE_SIZE, "sd_loader")

    # Pack PackBits16 Main MENU sprites (Light/Dark icon + EN/optional ZH label) into comp4 NOR
    localized = bool(ctx.zh_mapping)
    sd_labels = ctx.app_labels.get("sd_loader") or {}
    zh_label = "SD应用"
    if localized and b"SD APPS" in sd_labels:
        from tools._id52 import text as firmware_text

        zh_label = firmware_text.decode_text(sd_labels[b"SD APPS"], ctx.zh_mapping)
    sprites = menu_assets.build_menu_sprites(
        localized=localized,
        comp1=bytes(ctx.comp1),
        comp4=bytes(ctx.comp4),
        zh_mapping=ctx.zh_mapping,
        zh_label=zh_label,
    )
    nor_blob = hub.pack_nor_resource(
        app_id,
        RES_VER,
        sprites,
        theme_stride=0,
        flags=hub.NOR_FLAG_PACKBITS16,
    )
    nor_va, nor_size = ctx.alloc_nor(nor_blob, "sd_loader")
    sprite_va = nor_va + hub.NOR_RES_HDR_SIZE

    # Allocate dedicated screen ID + Main MENU (menu[0]) Page 2 slot (slot 10 = Page 2, 2nd icon)
    launch_sid = ctx.alloc_app_screen_id()
    ctx.sd_loader_sid = launch_sid
    menu_slot, menu_icon_id = ctx.alloc_main_menu_slot("sd_loader", screen_id=launch_sid)

    probe_blob, _ = _build_data_blob(0)
    data_off = ctx.alloc_data(len(probe_blob), "sd_loader", align=16)
    data_va = BASE + data_off
    data_blob, sym = _build_data_blob(data_va)
    assert len(data_blob) == len(probe_blob)
    ctx.comp1[data_off : data_off + len(data_blob)] = data_blob
    ctx.sd_loader_sid_patch_off = data_off

    rx = bytearray(dat.word_swap(ctx.comp1))
    info = install(
        rx,
        code_off=code_off,
        data_va=data_va,
        sym=sym,
        ram_base=ram_addr,
        profile=p,
        sprite_va=sprite_va,
        menu_slot=menu_slot,
        menu_icon_id=menu_icon_id,
        main_menu_count=ctx.main_menu_count,
        menu_id_next=ctx.main_menu_id_next,
        menu_ico_next=ctx.main_menu_ico_next,
        localized=localized,
        startup_next=ctx.startup_next,
        lcd_cmp_next=ctx.lcd_cmp_next,
        lcd_draw_next=ctx.lcd_draw_next,
        key_hook_next=ctx.key_hook_next,
        launch_sid=launch_sid,
        menu_ent_next=ctx.menu_ent_next,
        on_activity_fns=ctx.on_activity_fns,
    )
    ctx.startup_next = info["startup_pc"]
    ctx.lcd_cmp_next = info["lcd_cmp_pc"]
    ctx.lcd_draw_next = info["lcd_draw_pc"]
    ctx.key_hook_next = info["key_hook_pc"]
    ctx.menu_ent_next = info["menu_ent_pc"]
    ctx.main_menu_id_next = info["menu_id_check_pc"]
    ctx.main_menu_ico_next = info["menu_ico_pc"]
    ctx.comp1[:] = dat.word_swap(rx)

    # Populate frozen HostApiTable v1 (34 big-endian u32s) in comp1 Data Pool
    api_off = data_off + sym["host_api_rel"]
    populate_host_api_table(ctx.comp1, api_off, p, info)

    ctx.register_app(
        hub.AppDescriptor(
            app_id=app_id,
            flags=hub.FLAG_MAIN_MENU | hub.FLAG_DUAL_THEME | hub.FLAG_USES_SCRATCHPAD,
            app_ver=APP_VER,
            slug="sd_loader",
            code_start=BASE + code_off,
            code_size=info["code_bytes"],
            nor_res_addr=nor_va,
            nor_res_size=nor_size,
            ram_state_addr=ram_addr,
            ram_state_size=SL_STATE_SIZE,
            fn_on_key=BASE + info["key_hook_pc"],
            fn_on_render=BASE + info["render_pc"],
        )
    )
    print(
        f"SD App Loader (App Hub): comp1 code={info['code_bytes']} B @ {BASE + code_off:#010x}, "
        f"data={len(data_blob)} B @ {data_va:#010x}, comp4 NOR={nor_size} B @ {nor_va:#010x}, "
        f"Main MENU slot={menu_slot} (icon_id={menu_icon_id}), RAM state={SL_STATE_SIZE} B @ {ram_addr:#x}"
    )
