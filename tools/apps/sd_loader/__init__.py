"""ID-52E microSD Dynamic App Loader (ABI v1) App Hub module.

Scans ``C:\\ID-52\\Apps\\`` for ``.APP`` binaries, validates header/ABI/size/IEEE CRC32,
loads pre-word-swapped RX71M machine code into the lower 16 KiB of Zone 3 SRAM
(``0x0005FD40..0x00063D3F``), zeros ``.bss``, and executes the app via ``HostApiTable``.

Launch path on the radio:
    SET -> Others -> Information -> App Hub -> SD App Loader -> [ENT]

Controls:
    Browser:
      [UP/DOWN]    Select .APP file
      [ENT/RIGHT]  Load, verify CRC32, and run selected .APP
      [VFO]        Exit to App Hub menu

    Running App:
      Forwarded to app's ``on_key(row0, row1, row2)``; ``[MENU]+[VFO]`` chord forces exit.
"""

from __future__ import annotations

from struct import pack_into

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
    APP_ABI_VERSION,
    APP_ARENA_SIZE,
    APP_FLAG_PRESWAPPED,
    APP_HEADER_SIZE,
    APP_LOAD_BASE,
    HOST_API_COUNT,
    HOST_API_SIZE,
)
from tools.apps.storage_dump.font8x8 import build_font_blob

APP_VER = 0x00010000  # v1.0.0
RES_VER = 1
CODE_RESERVE = 0x1800  # 6 KiB slot in component1 Code Pool

# Zone 3 Scratchpad Split (32 KiB: 0x5FD40..0x67D3F)
# Lower 16 KiB: App Execution Arena (shared with ENTRY_TABLE during browse)
ENTRY_TABLE = APP_LOAD_BASE                   # 32 * 64 B = 2,048 B during browse
MAX_APPS = 32
ENTRY_STRIDE = 64                             # +0: file_size (u32), +4: name (60 B)
ENTRY_NAME_MAX = 59

# Upper 16 KiB: Loader Runtime Buffers (never overwritten by running .app!)
LCD_BUF = hub.SCRATCHPAD_ADDR + 0x4000        # 0x63D40..0x6653F (10,240 B: 320x16 RGB565)
HDR_BUF = hub.SCRATCHPAD_ADDR + 0x68C0        # 0x66600 (64 B: .app header)
PATH_BUF = hub.SCRATCHPAD_ADDR + 0x69C0       # 0x66700 (256 B: "C:\ID-52\Apps\<name>")
LINE_BUF = hub.SCRATCHPAD_ADDR + 0x6AC0       # 0x66800 (128 B: formatted ASCII line)
FS_ATTR_BUF = hub.SCRATCHPAD_ADDR + 0x6B40    # 0x66880 (64 B: zeroed grp_fs_attr_t)
FS_DIRENT_BUF = hub.SCRATCHPAD_ADDR + 0x6B80  # 0x668C0 (64 B: grp_fs_dirent_t)
FS_NAME_BUF = hub.SCRATCHPAD_ADDR + 0x6BC0    # 0x66900 (128 B: readdir name buf)
LFN_BUF = hub.SCRATCHPAD_ADDR + 0x6C40        # 0x66980 (128 B: pending LFN)

DIRENT_NAME_CAP = 70
VISIBLE_ROWS = 11
LIST_Y0 = 36
LIST_ROW_H = 19

# State machine values
ST_IDLE = 0
ST_LOAD_DIR = 1
ST_BROWSE = 2
ST_LOAD_APP = 3
ST_RUNNING = 4
ST_ERR = 5

# Error kinds
ERR_NONE = 0
ERR_NO_SD = 1
ERR_OPENDIR = 2
ERR_OPENFILE = 3
ERR_BAD_MAGIC = 4
ERR_BAD_ABI = 5
ERR_TOO_LARGE = 6
ERR_BAD_CRC = 7
ERR_ENTER_FAIL = 8

# Zone 2 RAM state layout (64 bytes)
SL_STATE_SIZE = 64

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


def _build_data_blob(data_va: int) -> tuple[bytes, dict[str, int]]:
    """Build DATA_POOL blob: trigger_sid/idx (4 B) + HostApiTable (144 B) + strings + 8x8 font."""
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
    add_cstr("err_no_sd", "ERR: NO SD CARD DETECTED")
    add_cstr("err_opendir", "ERR: CANNOT OPEN C:\\ID-52\\Apps")
    add_cstr("err_openfile", "ERR: CANNOT OPEN .APP FILE")
    add_cstr("err_bad_magic", "ERR: INVALID .APP HEADER")
    add_cstr("err_bad_abi", "ERR: UNSUPPORTED ABI VERSION")
    add_cstr("err_too_large", "ERR: APP EXCEEDS 16KB ARENA")
    add_cstr("err_bad_crc", "ERR: CRC32 CHECKSUM MISMATCH")
    add_cstr("err_enter_fail", "ERR: APP ON_ENTER FAILED")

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
    on_activity_fns: list[int] | None = None,
) -> dict[str, int]:
    """Emit RX71M SD App Loader (directory scanner, CRC32 verifier, RAM runner, hooks)."""
    p = profile
    if lcd_cmp_next is None:
        lcd_cmp_next = p.ss_lcd_cmp_target

    key_scan_base = p.g2048_key_ram + (0x4BE1F - 0x4BD67)
    key_scan_row1 = key_scan_base + 1
    key_prev_base = p.g2048_key_ram + (0x4BD73 - 0x4BD67)
    key_prev_row1 = key_prev_base + 1

    # Zone 2 RAM state addresses (64 bytes)
    S_STATE = ram_base + 0
    S_LAST = ram_base + 1
    S_SEQ = ram_base + 2
    S_DSEQ = ram_base + 3
    S_ERR_KIND = ram_base + 4
    S_COUNT = ram_base + 6
    S_SEL = ram_base + 8
    S_TOP = ram_base + 10
    S_FD = ram_base + 12
    S_OUT = ram_base + 16
    S_RC = ram_base + 20
    S_PKEYS = ram_base + 24
    S_APP_ENTER = ram_base + 28
    S_APP_KEY = ram_base + 32
    S_APP_RENDER = ram_base + 36
    S_APP_CODE_SZ = ram_base + 40
    S_APP_BSS_SZ = ram_base + 44
    S_APP_CRC = ram_base + 48
    S_TICK_REQ = ram_base + 52

    c = RxAsm(rx, code_off)

    # =========================================================================
    # 1. Low-level LCD strip & tick helpers (exported via HostApiTable)
    # =========================================================================
    c.label("request_tick")
    req_tick_pc = c.pc
    c.mov_l(S_TICK_REQ, R14)
    c.mov_b(1, ind(R14))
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
    c.mov_l(312, R1)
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
    c.shll(3, R10)
    c.mov_l(sym["font"], R1)
    c.add(R1, R10)
    c.mov_l(0, R11)
    c.label("dt_row")
    c.movu_b(idx(R11, R10), R5)
    c.mov_l(R11, R1)
    c.mul(1280, R1)
    c.mov_l(LCD_BUF, R2)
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
    c.add(640, R1, R2)
    c.mov_w(R8, ind(R2))
    c.label("dt_nopix")
    c.add(2, R1)
    c.add(1, R12)
    c.cmp(8, R12)
    c.bltu("dt_col")
    c.add(1, R11)
    c.cmp(8, R11)
    c.bltu("dt_row")
    c.add(8, R9)
    c.bra("dt_ch", wide=True)
    c.label("dt_blit")
    c.mov_l(R7, R1)
    c.call(blit_pc)
    c.popm(R6, R13)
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
    # 3. Entry & path helpers
    # =========================================================================
    c.label("entry_ptr")
    entry_ptr_pc = c.pc
    c.shll(6, R1)                            # * 64 (ENTRY_STRIDE)
    c.mov_l(ENTRY_TABLE, R2)
    c.add(R2, R1)
    c.rts()

    # build_selected_path(): PATH_BUF = "C:\ID-52\Apps\" + ENTRY[S_SEL].name
    c.label("build_selected_path")
    build_path_pc = c.pc
    c.pushm(R6, R7)
    c.mov_l(sym["apps_dir"], R6)
    c.mov_l(PATH_BUF, R7)
    c.label("bp_dir")
    c.movu_b(postinc(R6), R1)
    c.cmp(0, R1)
    c.beq("bp_sep")
    c.mov_b(R1, postinc(R7))
    c.bra("bp_dir")
    c.label("bp_sep")
    c.mov_l(ord("\\"), R1)
    c.mov_b(R1, postinc(R7))
    c.mov_l(S_SEL, R1)
    c.movu_w(ind(R1), R1)
    c.call(entry_ptr_pc)
    c.add(4, R1, R6)                         # &entry.name[0]
    c.label("bp_nm")
    c.movu_b(postinc(R6), R1)
    c.mov_b(R1, postinc(R7))
    c.cmp(0, R1)
    c.bne("bp_nm")
    c.popm(R6, R7)
    c.rts()

    # =========================================================================
    # 4. load_dir() -- scans C:\ID-52\Apps\ for *.APP files (case-insensitive)
    # =========================================================================
    c.label("load_dir")
    load_dir_pc = c.pc
    c.pushm(R6, R12)
    c.call(p.ss_backlight)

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
    c.btst(31, R1)
    c.bne("ld_close", wide=True)

    c.mov_l(FS_DIRENT_BUF, R9)
    c.mov_l(disp(R9, 0x30), R8)              # next_offset

    c.movu_w(disp(R9, 0x0C), R10)            # name_len
    c.cmp(DIRENT_NAME_CAP - 1, R10)
    c.bleu("ld_nlen_ok")
    c.mov_l(DIRENT_NAME_CAP - 1, R10)
    c.label("ld_nlen_ok")
    c.mov_l(FS_NAME_BUF, R1)
    c.mov_l(0, R2)
    c.mov_b(R2, idx(R10, R1))

    # Dirent type: 3=LFN, 1=FILE
    c.movu_b(disp(R9, 0x0E), R11)
    c.cmp(3, R11)
    c.bne("ld_not_lfn")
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
    c.mov_l(LFN_BUF, R12)
    c.movu_b(ind(R12), R1)
    c.cmp(0, R1)
    c.bne("ld_have_name")
    c.mov_l(FS_NAME_BUF, R12)
    c.label("ld_have_name")

    # Measure name length (R7) and verify ".APP" suffix (case-insensitive)
    c.mov_l(0, R7)
    c.label("ld_slen")
    c.movu_b(idx(R7, R12), R1)
    c.cmp(0, R1)
    c.beq("ld_slen_done")
    c.add(1, R7)
    c.bra("ld_slen")
    c.label("ld_slen_done")
    c.cmp(5, R7)
    c.bltu("ld_skip_file")
    c.mov_l(R7, R10)
    c.sub(4, R10)
    c.movu_b(idx(R10, R12), R1)
    c.cmp(ord("."), R1)
    c.bne("ld_skip_file")
    c.add(1, R10)
    c.movu_b(idx(R10, R12), R1)
    c.and_(0xDF, R1)
    c.cmp(ord("A"), R1)
    c.bne("ld_skip_file")
    c.add(1, R10)
    c.movu_b(idx(R10, R12), R1)
    c.and_(0xDF, R1)
    c.cmp(ord("P"), R1)
    c.bne("ld_skip_file")
    c.add(1, R10)
    c.movu_b(idx(R10, R12), R1)
    c.and_(0xDF, R1)
    c.cmp(ord("P"), R1)
    c.bne("ld_skip_file")

    c.cmp(MAX_APPS, R6)
    c.bgeu("ld_close")

    # Store ENTRY_TABLE[R6]: +0 = file_size, +4 = name
    c.mov_l(R6, R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R10)
    c.mov_l(FS_DIRENT_BUF, R9)
    c.mov_l(disp(R9, 0x14), R1)
    c.mov_l(R1, ind(R10))
    c.add(4, R10, R1)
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
    # 5. load_app() -- opens PATH_BUF, validates header/ABI/size/CRC32,
    #    loads code into APP_LOAD_BASE, zeros .bss, calls on_enter(host_api).
    # =========================================================================
    c.label("load_app")
    load_app_pc = c.pc
    c.pushm(R6, R12)
    c.call(p.ss_backlight)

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

    # Read 64-byte SdAppHeader into HDR_BUF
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

    # Check magic "ID52APP\0" (0x49443532, 0x41505000)
    c.label("la_chk_magic")
    c.mov_l(HDR_BUF, R6)
    c.mov_l(ind(R6), R1)
    c.mov_l(0x49443532, R2)
    c.cmp(R2, R1)
    c.bne("la_bad_magic")
    c.mov_l(disp(R6, 4), R1)
    c.mov_l(0x41505000, R2)
    c.cmp(R2, R1)
    c.beq("la_chk_abi")
    c.label("la_bad_magic")
    c.mov_l(ERR_BAD_MAGIC, R1)
    c.bra("la_fail_close", wide=True)

    # Check abi_ver == 1 and APP_FLAG_PRESWAPPED bit 0 set
    c.label("la_chk_abi")
    c.movu_w(disp(R6, 0x08), R1)
    c.cmp(APP_ABI_VERSION, R1)
    c.bne("la_bad_abi")
    c.movu_w(disp(R6, 0x0A), R1)
    c.and_(APP_FLAG_PRESWAPPED, R1)
    c.cmp(0, R1)
    c.bne("la_chk_size")
    c.label("la_bad_abi")
    c.mov_l(ERR_BAD_ABI, R1)
    c.bra("la_fail_close", wide=True)

    # Check code_size (R7) & bss_size (R8) fit in 16 KiB APP_ARENA_SIZE
    c.label("la_chk_size")
    c.mov_l(disp(R6, 0x0C), R7)              # code_size
    c.mov_l(disp(R6, 0x10), R8)              # bss_size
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

    # Verify entry offsets < code_size
    c.label("la_chk_offs")
    c.mov_l(disp(R6, 0x14), R9)              # off_on_enter
    c.mov_l(disp(R6, 0x18), R10)             # off_on_key
    c.mov_l(disp(R6, 0x1C), R11)             # off_on_render
    c.cmp(R7, R9)
    c.bgeu("la_bad_magic")
    c.cmp(R7, R10)
    c.bgeu("la_bad_magic")
    c.cmp(R7, R11)
    c.bgeu("la_bad_magic")

    # Read code_size bytes directly into APP_LOAD_BASE (0x0005FD40)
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

    # Verify IEEE CRC32 over HDR_BUF[0..55] + APP_LOAD_BASE[0..code_size-1]
    c.label("la_crc")
    c.mov_l(0xFFFFFFFF, R1)
    c.mov_l(HDR_BUF, R2)
    c.mov_l(56, R3)
    c.call(crc_pc)
    c.mov_l(APP_LOAD_BASE, R2)
    c.mov_l(R7, R3)
    c.call(crc_pc)
    c.not_(R1)
    c.mov_l(S_APP_CRC, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(disp(R6, 0x38), R2)              # expected header.crc32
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

    # Save resolved entry addresses in Zone 2 RAM state
    c.label("la_save_ptrs")
    c.mov_l(APP_LOAD_BASE, R12)
    c.add(R12, R9)
    c.add(R12, R10)
    c.add(R12, R11)
    c.mov_l(S_APP_ENTER, R14)
    c.mov_l(R9, ind(R14))
    c.mov_l(S_APP_KEY, R14)
    c.mov_l(R10, ind(R14))
    c.mov_l(S_APP_RENDER, R14)
    c.mov_l(R11, ind(R14))
    c.mov_l(S_APP_CODE_SZ, R14)
    c.mov_l(R7, ind(R14))
    c.mov_l(S_APP_BSS_SZ, R14)
    c.mov_l(R8, ind(R14))

    # Call app's on_enter(R1 = &HostApiTable)
    c.mov_l(sym["host_api"], R1)
    c.jsr(R9)
    c.cmp(0, R1)
    c.beq("la_running")
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(ERR_ENTER_FAIL, R1)
    c.bra("la_fail_noclose")

    c.label("la_running")
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_RUNNING, ind(R14))
    c.popm(R6, R12)
    c.rts()

    c.label("la_fail_close")
    c.push_l(R1)
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.call(p.fn_fs_close)
    c.pop(R1)
    c.label("la_fail_noclose")
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(R1, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_ERR, ind(R14))
    c.popm(R6, R12)
    c.rts()

    # =========================================================================
    # 6. render_ui() -- draws Loader browser or error UI (ST_BROWSE / ST_ERR)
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

    # Header (y=0)
    c.mov_l(sym["hdr_title"], R1)
    c.mov_l(0, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)

    # Sub-header (y=18): "<N> APPS   SEL <S>/<N>"
    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_COUNT, R14)
    c.movu_w(ind(R14), R7)
    c.mov_l(R7, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " APPS")
    c.cmp(0, R7)
    c.beq("rb_sub_end")
    c.store_ascii(R1, R4, "   SEL ")
    c.mov_l(S_SEL, R14)
    c.movu_w(ind(R14), R2)
    c.add(1, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, "/")
    c.mov_l(R7, R2)
    c.call(dec_pc)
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
    c.add(4, R10, R12)
    c.mov_l(0, R13)
    c.label("rb_ch")
    c.cmp(27, R13)
    c.beq("rb_pad")
    c.movu_b(postinc(R12), R4)
    c.cmp(0, R4)
    c.beq("rb_pad")
    c.mov_b(R4, postinc(R1))
    c.add(1, R13)
    c.bra("rb_ch")
    c.label("rb_pad")
    c.mov_l(28, R2)
    c.mov_l(ord(" "), R4)
    c.label("rb_sp")
    c.cmp(R2, R13)
    c.bgeu("rb_sz")
    c.mov_b(R4, postinc(R1))
    c.add(1, R13)
    c.bra("rb_sp")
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

    # Error UI (ST_ERR)
    c.label("ru_err")
    c.mov_l(sym["hdr_title"], R1)
    c.mov_l(0, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)

    c.mov_l(S_ERR_KIND, R14)
    c.movu_b(ind(R14), R7)
    c.cmp(ERR_NO_SD, R7)
    c.beq("re_nosd")
    c.cmp(ERR_OPENDIR, R7)
    c.beq("re_odir")
    c.cmp(ERR_OPENFILE, R7)
    c.beq("re_ofile")
    c.cmp(ERR_BAD_MAGIC, R7)
    c.beq("re_magic")
    c.cmp(ERR_BAD_ABI, R7)
    c.beq("re_abi")
    c.cmp(ERR_TOO_LARGE, R7)
    c.beq("re_large")
    c.cmp(ERR_BAD_CRC, R7)
    c.beq("re_crc")
    c.mov_l(sym["err_enter_fail"], R1)
    c.bra("re_show")
    c.label("re_nosd")
    c.mov_l(sym["err_no_sd"], R1)
    c.bra("re_show")
    c.label("re_odir")
    c.mov_l(sym["err_opendir"], R1)
    c.bra("re_show")
    c.label("re_ofile")
    c.mov_l(sym["err_openfile"], R1)
    c.bra("re_show")
    c.label("re_magic")
    c.mov_l(sym["err_bad_magic"], R1)
    c.bra("re_show")
    c.label("re_abi")
    c.mov_l(sym["err_bad_abi"], R1)
    c.bra("re_show")
    c.label("re_large")
    c.mov_l(sym["err_too_large"], R1)
    c.bra("re_show")
    c.label("re_crc")
    c.mov_l(sym["err_bad_crc"], R1)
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

    c.mov_l(sym["hint_err"], R1)
    c.mov_l(260, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)

    c.label("ru_ret")
    c.popm(R6, R13)
    c.rts()

    # =========================================================================
    # 7. Keypad hook (chained via key_hook_next)
    # =========================================================================
    c.label("key_hook")
    key_hook_pc = c.pc
    c.hook(p.g2048_key_hook)
    c.mov_l(S_STATE, R6)
    c.movu_b(ind(R6), R14)
    c.cmp(ST_IDLE, R14)
    c.bne("kh_active", wide=True)

    # Trigger: Main MENU (screen 1, menu_slot) OR App Hub (trigger_sid, trigger_idx), with ENT rising
    if menu_slot is not None:
        c.mov_l(p.ram_screen, R6)
        c.movu_w(ind(R6), R15)
        c.cmp(1, R15)
        c.bne("kh_chk_hub")
        c.mov_l(p.ram_menu_idx, R6)
        c.movu_w(ind(R6), R15)
        c.cmp(menu_slot, R15)
        c.beq("kh_chk_ent")
    c.label("kh_chk_hub")
    c.mov_l(sym["trigger_sid"], R6)
    c.movu_w(ind(R6), R14)
    c.mov_l(p.ram_screen, R6)
    c.movu_w(ind(R6), R15)
    c.cmp(R14, R15)
    c.bne("kh_chain", wide=True)
    c.mov_l(sym["trigger_idx"], R6)
    c.movu_w(ind(R6), R14)
    c.mov_l(p.ram_menu_idx, R6)
    c.movu_w(ind(R6), R15)
    c.cmp(R14, R15)
    c.bne("kh_chain", wide=True)
    c.label("kh_chk_ent")
    c.mov_l(key_scan_row1, R6)
    c.movu_b(ind(R6), R14)
    c.btst(1, R14)
    c.beq("kh_chain", wide=True)
    c.mov_l(key_prev_row1, R6)
    c.movu_b(ind(R6), R14)
    c.btst(1, R14)
    c.bne("kh_chain", wide=True)

    c.mov_l(S_SEL, R6)
    c.mov_w(0, ind(R6))
    c.mov_l(S_TOP, R6)
    c.mov_w(0, ind(R6))
    c.mov_l(S_ERR_KIND, R6)
    c.mov_b(ERR_NONE, ind(R6))
    c.mov_l(S_STATE, R6)
    c.mov_b(ST_LOAD_DIR, ind(R6))
    c.mov_l(S_SEQ, R6)
    c.movu_b(ind(R6), R14)
    c.add(1, R14)
    c.mov_b(R14, ind(R6))
    c.mov_l(key_scan_base, R6)
    c.mov_l(S_PKEYS, R7)
    c.mov_l(ind(R6), R14)
    c.mov_l(R14, ind(R7))
    c.pushm(R1, R5)
    c.call(p.fn_89b03)
    c.call(p.ss_backlight)
    c.popm(R1, R5)
    c.bra("kh_swallow", wide=True)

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
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_DIR, ind(R5))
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
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_DIR, ind(R5))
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
    c.mov_l(key_scan_base, R6)
    c.mov_l(key_prev_base, R7)
    c.mov_l(ind(R6), R14)
    c.mov_l(R14, ind(R7))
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
    c.movu_b(disp(R14, 1), R5)               # S_LAST
    c.cmp(0, R5)
    c.bne("lc_dirty")
    c.bra_a(lcd_cmp_next)

    c.label("lc_active")
    c.cmp(ST_LOAD_DIR, R15)
    c.beq("lc_dirty")
    c.cmp(ST_LOAD_APP, R15)
    c.beq("lc_dirty")
    c.movu_b(disp(R14, 1), R5)
    c.cmp(0, R5)
    c.beq("lc_dirty")
    c.movu_b(disp(R14, 52), R5)              # S_TICK_REQ (cooperative multi-frame tick)
    c.cmp(0, R5)
    c.bne("lc_dirty")
    c.movu_b(disp(R14, 2), R15)              # S_SEQ
    c.movu_b(disp(R14, 3), R5)               # S_DSEQ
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
    c.mov_l(S_LAST, R1)
    c.mov_b(1, ind(R1))
    c.mov_l(0xFFFF, R1)
    c.call(p.fn_12d808)

    c.mov_l(S_STATE, R15)
    c.movu_b(ind(R15), R15)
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
    c.mov_l(S_SEQ, R2)
    c.movu_b(ind(R2), R2)
    c.mov_l(S_DSEQ, R1)
    c.mov_b(R2, ind(R1))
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
        sl_border_pc = c.pc
        c.pushm(R1, R3)
        c.cmp(0, R1)
        c.bne("sdmb_lbl", wide=True)
        c.mov_l(hub.SCRATCHPAD_ADDR + 212 + 2, R1)
        c.mov_l(104, R3)
        c.sstr_w()
        c.mov_l(hub.SCRATCHPAD_ADDR + 424 + 2, R1)
        c.mov_l(104, R3)
        c.sstr_w()
        c.mov_l(hub.SCRATCHPAD_ADDR + 212, R4)
        c.mov_l(54, R5)
        c.bra("sdmb_sides", wide=True)
        c.label("sdmb_lbl")
        c.mov_l(hub.SCRATCHPAD_ADDR + 21 * 212 + 2, R1)
        c.mov_l(104, R3)
        c.sstr_w()
        c.mov_l(hub.SCRATCHPAD_ADDR + 22 * 212 + 2, R1)
        c.mov_l(104, R3)
        c.sstr_w()
        c.mov_l(hub.SCRATCHPAD_ADDR, R4)
        c.mov_l(23, R5)
        c.label("sdmb_sides")
        c.mov_w(R2, disp(R4, 2))
        c.mov_w(R2, disp(R4, 4))
        c.mov_w(R2, disp(R4, 206))
        c.mov_w(R2, disp(R4, 208))
        c.add(212, R4)
        c.sub(1, R5)
        c.bne("sdmb_sides")
        c.popm(R1, R3)
        c.rts()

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
        c.mov_l(menu_assets.MENU_SEL_BLUE_LIGHT, R2)
        c.cmp(0, R7)
        c.beq("smico_ico_bc")
        c.mov_l(menu_assets.MENU_SEL_BLUE_DARK, R2)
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
        c.mov_l(menu_assets.MENU_SEL_BLUE_LIGHT, R2)
        c.cmp(0, R7)
        c.beq("smico_lbl_bc")
        c.mov_l(menu_assets.MENU_SEL_BLUE_DARK, R2)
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
    # 10. Startup state clear (64 bytes at ram_base)
    # =========================================================================
    c.label("startup_clr")
    startup_pc = c.pc

    def _clear_state() -> None:
        c.mov_l(ram_base, R14)
        c.mov_l(0, R15)
        for off in range(0, SL_STATE_SIZE, 4):
            c.mov_l(R15, disp(R14, off))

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
        "load_dir_pc": load_dir_pc,
        "load_app_pc": load_app_pc,
        "render_pc": render_pc,
        "key_hook_pc": key_hook_pc,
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
    """Write the 36-word big-endian HostApiTable v1 (0x00..0x8C) into ``buf`` at ``api_off``."""
    p = profile
    entries = (
        APP_ABI_VERSION,                  # 0x00 API_ABI_VER
        APP_LOAD_BASE,                    # 0x04 API_LOAD_BASE
        APP_ARENA_SIZE,                   # 0x08 API_ARENA_SIZE
        p.theme_ram,                      # 0x0C API_THEME_ADDR
        BASE + p.fn_11023d,               # 0x10 API_FN_LCD_BLIT
        BASE + p.fn_111cb9,               # 0x14 API_FN_LCD_FILL
        BASE + p.fn_89b03,                # 0x18 API_FN_LCD_REFRESH
        BASE + p.ss_backlight,            # 0x1C API_FN_BACKLIGHT
        BASE + info["text_pc"],           # 0x20 API_FN_DRAW_TEXT
        BASE + info["fill_pc"],           # 0x24 API_FN_FILL_STRIP
        BASE + info["blit_pc"],           # 0x28 API_FN_BLIT_STRIP
        BASE + p.fn_fs_open,              # 0x2C API_FN_FS_OPEN
        BASE + p.fn_fs_read,              # 0x30 API_FN_FS_READ
        BASE + p.fn_fs_write,             # 0x34 API_FN_FS_WRITE
        BASE + p.fn_fs_lseek,             # 0x38 API_FN_FS_LSEEK
        BASE + p.fn_fs_close,             # 0x3C API_FN_FS_CLOSE
        BASE + p.fn_fs_wait,              # 0x40 API_FN_FS_WAIT
        BASE + p.fn_fs_open_submit,       # 0x44 API_FN_FS_OPEN_SUBMIT
        BASE + p.fn_fs_read_submit,       # 0x48 API_FN_FS_READ_SUBMIT
        BASE + p.fn_fs_write_submit,      # 0x4C API_FN_FS_WRITE_SUBMIT
        BASE + p.fn_fs_lseek_submit,      # 0x50 API_FN_FS_LSEEK_SUBMIT
        BASE + p.fn_fs_mkdir_submit,      # 0x54 API_FN_FS_MKDIR_SUBMIT
        BASE + p.fn_fs_rmdir_submit,      # 0x58 API_FN_FS_RMDIR_SUBMIT
        BASE + p.fn_fs_opendir_submit,    # 0x5C API_FN_FS_OPENDIR_SUBMIT
        BASE + p.fn_fs_closedir_submit,   # 0x60 API_FN_FS_CLOSEDIR_SUBMIT
        BASE + p.fn_fs_readdir_submit,    # 0x64 API_FN_FS_READDIR_SUBMIT
        BASE + p.fn_fs_unlink_submit,     # 0x68 API_FN_FS_UNLINK_SUBMIT
        p.ram_sd_state,                   # 0x6C API_SD_STATE_ADDR
        BASE + p.fn_eeprom_read,          # 0x70 API_FN_EEPROM_READ
        BASE + p.fn_spi_init,             # 0x74 API_FN_SPI_INIT
        BASE + p.fn_spi_reset,            # 0x78 API_FN_SPI_RESET
        BASE + p.fn_spi_read,             # 0x7C API_FN_SPI_READ
        BASE + p.fn_spi_pin_a,            # 0x80 API_FN_SPI_PIN_A
        BASE + p.fn_spi_pin_b,            # 0x84 API_FN_SPI_PIN_B
        LCD_BUF,                          # 0x88 API_LCD_BUF_ADDR
        BASE + info["req_tick_pc"],       # 0x8C API_FN_REQUEST_TICK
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
    sprites = menu_assets.build_menu_sprites(localized=localized)
    nor_blob = hub.pack_nor_resource(
        app_id,
        RES_VER,
        sprites,
        theme_stride=0,
        flags=hub.NOR_FLAG_PACKBITS16,
    )
    nor_va, nor_size = ctx.alloc_nor(nor_blob, "sd_loader")
    sprite_va = nor_va + hub.NOR_RES_HDR_SIZE

    # Allocate composable Main MENU (menu[0]) Page 2 slot (slot 10 = Page 2, 2nd icon)
    menu_slot, menu_icon_id = ctx.alloc_main_menu_slot("sd_loader")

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
        on_activity_fns=ctx.on_activity_fns,
    )
    ctx.startup_next = info["startup_pc"]
    ctx.lcd_cmp_next = info["lcd_cmp_pc"]
    ctx.lcd_draw_next = info["lcd_draw_pc"]
    ctx.key_hook_next = info["key_hook_pc"]
    ctx.main_menu_id_next = info["menu_id_check_pc"]
    ctx.main_menu_ico_next = info["menu_ico_pc"]
    ctx.comp1[:] = dat.word_swap(rx)

    # Populate HostApiTable v1 (36 big-endian u32s) in comp1 Data Pool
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
