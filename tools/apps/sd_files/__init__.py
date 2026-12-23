"""ID-52E SD Card File Manager — dynamically loaded microSD ``.APP`` (ABI v1.1).

Interactive microSD card file browser, HEX/TEXT file viewer, and file/empty-directory
deleter built as a standalone ``SD_FILES.APP`` binary for ``sd_loader``. Runs inside
the 32 KiB SRAM App Arena (``0x0006C000..0x00073FFF``) using ``HostApiTable``
(zero Flash code or component4 NOR footprint).

Features (v2.1.0):
    - Full-width 50-char, 14-row layout on the 320x280 LCD (6x12 font)
    - Modified timestamp (``YY-MM-DD HH:MM`` in radio local time) for every entry
    - SD card filesystem format & free/total capacity readout via ``API_FN_FS_MEDIA_INFO``
    - Optimized 14x10 HEX preview (140 B/page, 24-bit offset) and 14x50 TEXT preview
    - Directory navigation cursor & scroll stack (up to 16 levels deep)

Deploy to microSD:
    ``C:\\ID-52\\Apps\\SD_FILES.APP``

Launch path on the radio:
    Main MENU Page 2 -> SD Apps -> SD_FILES.APP -> [ENT]
    SET -> Others -> Information -> App Hub -> SD App Loader -> SD_FILES.APP -> [ENT]

Controls:
    Browser:
      [UP/DOWN]    Move cursor
      [ENT/RIGHT]  Open directory or view file
      [LEFT]       Go to parent directory (restores cursor & scroll)
      [MENU]       Delete selected file or empty directory (with confirmation)
      [VFO]        Exit to SD App Loader

    File Viewer:
      [UP/DOWN]    Previous / next page (140 B in HEX mode, screenful in TEXT mode)
      [LEFT/RIGHT] Fast jump (-/+ 560 B in HEX mode, -/+ 512 B in TEXT mode)
      [MENU]       Toggle HEX / TEXT view mode
      [VFO]        Back to directory browser
"""

from __future__ import annotations

import argparse
from pathlib import Path

from tools.analysis.paths import SD_APPS
from tools.apps.rx_asm import (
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
    RxAsm,
    disp,
    idx,
    ind,
    postinc,
)
from tools.apps.sd_loader.format import (
    API_FN_BACKLIGHT,
    API_FN_BLIT_STRIP,
    API_FN_DRAW_TEXT,
    API_FN_FILL_STRIP,
    API_FN_FS_CLOSE,
    API_FN_FS_CLOSEDIR,
    API_FN_FS_LSEEK,
    API_FN_FS_MEDIA_INFO,
    API_FN_FS_OPEN,
    API_FN_FS_OPENDIR,
    API_FN_FS_READ,
    API_FN_FS_READDIR,
    API_FN_FS_RMDIR,
    API_FN_FS_UNLINK,
    API_SD_STATE_ADDR,
    API_UTC_OFFSET_ADDR,
    APP_LOAD_BASE,
    CAP_CORE_UI,
    CAP_FS_EXT,
    CAP_FS_READ,
    CAP_FS_WRITE,
    pack_sd_app,
)

APP_TITLE = "SD_FILES"
APP_VER = 0x00020100  # v2.1.0 (SD .APP, ABI v1.1 + CAP_FS_EXT)

MAX_ENTRIES = 128
MAX_NAV_DEPTH = 16       # max saved (sel, top) frames when navigating subdirectories
# Entry layout (80 B): +0 is_dir (u8), +1 name_len (u8), +2 pad (u16), +4 size (u32), +8 mtime (u32), +12 name (68 B)
ENTRY_STRIDE = 80
ENTRY_NAME_OFF = 12
ENTRY_NAME_MAX = 67      # max chars stored per entry name (excl. NUL)
DIRENT_NAME_CAP = 70     # 0x46: native GRP_FS dirent name buffer size

# grp_fs_media_info_t field offsets (128 B struct)
MI_OFF_FS_TYPE = 0x2C
MI_OFF_CLST_SIZE = 0x54
MI_OFF_TOTAL_CLST = 0x5C
MI_OFF_FREE_CLST = 0x60

# Full-width 320x280 layout (6x12 font inside 16px strips = 50 chars/line)
VISIBLE_ROWS = 14
LIST_Y0 = 34
LIST_ROW_H = 16
FOOTER_Y = 264

VIEW_HEX_COLS = 10
VIEW_PAGE_HEX = VISIBLE_ROWS * VIEW_HEX_COLS  # 140 B/page (14 rows * 10 B/row)
VIEW_BUF_SIZE = 1024
VIEW_PAGE_TXT = 700                           # 14 rows * 50 chars/row

# State machine values
ST_LOAD_DIR = 1
ST_BROWSE = 2
ST_LOAD_VIEW = 3
ST_VIEW = 4
ST_DEL_CONFIRM = 5
ST_DO_DELETE = 6
ST_ERR = 7

# Viewer modes
VMODE_HEX = 0
VMODE_TXT = 1

# Error kinds
ERR_NONE = 0
ERR_NO_SD = 1
ERR_OPENDIR = 2
ERR_OPENFILE = 3
ERR_DELETE = 4

# Colors (RGB565)
COL_BG = 0x1082       # dark slate
COL_HDR_BG = 0x1928   # navy header
COL_SUB_BG = 0x2104   # dark charcoal sub-header
COL_SEL_BG = 0x296B   # steel blue selection bar
COL_WHITE = 0xFFFF
COL_CYAN = 0x5EBF
COL_YELLOW = 0xFFE0
COL_RED = 0xF800
COL_MUTED = 0xAD55

# BSS layout relative to bss_base (total 12,608 B = 0x3140)
OFF_S_API = 0x0000
OFF_S_STATE = 0x0004
OFF_S_VMODE = 0x0005
OFF_S_ERR_KIND = 0x0006
OFF_S_MEDIA_OK = 0x0007
OFF_S_COUNT = 0x0008
OFF_S_SEL = 0x000A
OFF_S_TOP = 0x000C
OFF_S_VLEN = 0x000E
OFF_S_VOFF = 0x0010
OFF_S_VSIZE = 0x0014
OFF_S_FD = 0x0018
OFF_S_OUT = 0x001C
OFF_S_RC = 0x0020
OFF_S_DIR_CNT = 0x0024
OFF_S_VNEXT = 0x0026
OFF_S_DEPTH = 0x0028
OFF_S_VMTIME = 0x002C
OFF_S_FREE_KB = 0x0030
OFF_S_TOT_KB = 0x0034
OFF_S_MI_CNT = 0x0038

OFF_CUR_PATH = 0x0040       # 256 B
OFF_TMP_PATH = 0x0140       # 256 B
OFF_FS_ATTR_BUF = 0x0240    # 64 B
OFF_FS_DIRENT_BUF = 0x0280  # 64 B
OFF_FS_NAME_BUF = 0x02C0    # 128 B
OFF_LFN_BUF = 0x0340        # 128 B
OFF_LINE_BUF = 0x03C0       # 128 B
OFF_MEDIA_INFO = 0x0440     # 128 B
OFF_FS_TYPE_STR = 0x04C0    # 16 B
OFF_VIEW_BUF = 0x0500       # 1024 B
OFF_ENTRY_TABLE = 0x0900    # 128 * 80 B = 10,240 B (0x2800)
OFF_NAV_STACK = OFF_ENTRY_TABLE + MAX_ENTRIES * ENTRY_STRIDE  # 16 * 4 B = 64 B
BSS_SIZE = OFF_NAV_STACK + MAX_NAV_DEPTH * 4                  # 0x3140 (12,608 B)


def _pad4(n: int) -> int:
    return (n + 3) & ~3


def _build_rodata(rodata_base: int) -> tuple[bytes, dict[str, int]]:
    """Build unswapped rodata ASCII string and constant table."""
    blob = bytearray()
    sym: dict[str, int] = {}

    def add_cstr(key: str, text: str) -> None:
        sym[key] = rodata_base + len(blob)
        blob.extend(text.encode("ascii") + b"\x00")

    add_cstr("empty_dir", "(EMPTY DIRECTORY)")
    add_cstr("empty_file", "(EMPTY FILE)")
    add_cstr("hint_browse", "[ENT]OPEN [L]UP [MENU]DEL [VFO]EXIT")
    add_cstr("hint_view", "[UP/DN]PG [L/R]JMP [MENU]MODE [VFO]BK")
    add_cstr("hint_del", "[ENT] CONFIRM DEL    [VFO] CANCEL")
    add_cstr("hint_err", "[ENT] RETRY          [VFO] BACK")
    add_cstr("del_title_file", "DELETE FILE?")
    add_cstr("del_title_dir", "DELETE DIRECTORY?")
    add_cstr("del_dir_note", "NOTE: DIRECTORY MUST BE EMPTY")
    add_cstr("err_no_sd", "ERR: NO SD CARD DETECTED")
    add_cstr("err_opendir", "ERR: CANNOT OPEN DIRECTORY")
    add_cstr("err_openfile", "ERR: CANNOT OPEN FILE")
    add_cstr("err_delete", "ERR: DELETE FAILED")
    add_cstr("no_mtime", "--/--/-- --:--")

    # Days per month table (non-leap year; 12 bytes)
    sym["mdays"] = rodata_base + len(blob)
    blob.extend(bytes([31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]))

    while len(blob) & 3:
        blob.append(0)
    return bytes(blob), sym


def _assemble(rodata_base: int, bss_base: int) -> tuple[bytes, bytes, dict[str, int]]:
    """Assemble SD_FILES.APP RX71M fetch-order machine code for fixed ``rodata_base`` & ``bss_base``."""
    rodata, sym = _build_rodata(rodata_base)

    # Resolved BSS absolute addresses
    S_API = bss_base + OFF_S_API
    S_STATE = bss_base + OFF_S_STATE
    S_VMODE = bss_base + OFF_S_VMODE
    S_ERR_KIND = bss_base + OFF_S_ERR_KIND
    S_MEDIA_OK = bss_base + OFF_S_MEDIA_OK
    S_COUNT = bss_base + OFF_S_COUNT
    S_SEL = bss_base + OFF_S_SEL
    S_TOP = bss_base + OFF_S_TOP
    S_VLEN = bss_base + OFF_S_VLEN
    S_VOFF = bss_base + OFF_S_VOFF
    S_VSIZE = bss_base + OFF_S_VSIZE
    S_FD = bss_base + OFF_S_FD
    S_OUT = bss_base + OFF_S_OUT
    S_RC = bss_base + OFF_S_RC
    S_DIR_CNT = bss_base + OFF_S_DIR_CNT
    S_VNEXT = bss_base + OFF_S_VNEXT
    S_DEPTH = bss_base + OFF_S_DEPTH
    S_VMTIME = bss_base + OFF_S_VMTIME
    S_FREE_KB = bss_base + OFF_S_FREE_KB
    S_TOT_KB = bss_base + OFF_S_TOT_KB
    S_MI_CNT = bss_base + OFF_S_MI_CNT

    CUR_PATH = bss_base + OFF_CUR_PATH
    TMP_PATH = bss_base + OFF_TMP_PATH
    FS_ATTR_BUF = bss_base + OFF_FS_ATTR_BUF
    FS_DIRENT_BUF = bss_base + OFF_FS_DIRENT_BUF
    FS_NAME_BUF = bss_base + OFF_FS_NAME_BUF
    LFN_BUF = bss_base + OFF_LFN_BUF
    LINE_BUF = bss_base + OFF_LINE_BUF
    MEDIA_INFO = bss_base + OFF_MEDIA_INFO
    FS_TYPE_STR = bss_base + OFF_FS_TYPE_STR
    VIEW_BUF = bss_base + OFF_VIEW_BUF
    ENTRY_TABLE = bss_base + OFF_ENTRY_TABLE
    NAV_STACK = bss_base + OFF_NAV_STACK

    buf = bytearray(0x2800)
    c = RxAsm(buf, 0)

    def call_api(api_off: int) -> None:
        """Indirect call through HostApiTable[api_off], clobbering only R14."""
        c.mov_l(S_API, R14)
        c.mov_l(ind(R14), R14)
        c.mov_l(disp(R14, api_off), R14)
        c.jsr(R14)

    # =========================================================================
    # 1. ABI v1 Entry Point: on_enter(R1 = &HostApiTable) -> R1 = 0
    # =========================================================================
    c.label("on_enter")
    off_on_enter = c.pc
    c.mov_l(S_API, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(CUR_PATH, R14)
    c.mov_b(ord("C"), ind(R14))
    c.mov_b(ord(":"), disp(R14, 1))
    c.mov_b(ord("\\"), disp(R14, 2))
    c.mov_b(0, disp(R14, 3))
    c.mov_l(S_VMODE, R14)
    c.mov_b(VMODE_HEX, ind(R14))
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(ERR_NONE, ind(R14))
    c.mov_l(S_MEDIA_OK, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(S_DEPTH, R14)
    c.mov_w(0, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_LOAD_DIR, ind(R14))
    c.mov_l(0, R1)
    c.rts()

    # =========================================================================
    # 2. Formatting helpers: hex8/hex24/hex32, dec, dec2, size_r8, kb_compact, mtime
    # =========================================================================
    c.label("fmt_hex8")
    hex8_pc = c.pc
    c.shll(24, R2)
    c.mov_l(2, R3)
    c.bra("fh_loop")

    c.label("fmt_hex24")
    hex24_pc = c.pc
    c.shll(8, R2)
    c.mov_l(6, R3)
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

    # fmt_dec2(R1 = dst, R2 = 0..99) -> advances R1 by 2
    c.label("fmt_dec2")
    dec2_pc = c.pc
    c.mov_l(R2, R3)
    c.mov_l(10, R4)
    c.divu(R4, R2)
    c.mov_l(R2, R4)
    c.mul(10, R4)
    c.sub(R4, R3)
    c.add(ord("0"), R2)
    c.mov_b(R2, postinc(R1))
    c.add(ord("0"), R3)
    c.mov_b(R3, postinc(R1))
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

    # fmt_size_r8(R1 = dst, R2 = size_bytes) -> writes 8-char right-aligned size
    c.label("fmt_size_r8")
    size_r8_pc = c.pc
    c.pushm(R6, R9)
    c.mov_l(R1, R6)
    c.sub(16, R0)
    c.mov_l(R0, R1)
    c.mov_l(1024, R7)
    c.cmp(R7, R2)
    c.bgeu("fsz_kb")
    c.call(dec_pc)
    c.store_ascii(R1, R4, " B")
    c.bra("fsz_pad")
    c.label("fsz_kb")
    c.mov_l(1024 * 1024, R7)
    c.cmp(R7, R2)
    c.bgeu("fsz_mb")
    c.shlr(10, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " K")
    c.bra("fsz_pad")
    c.label("fsz_mb")
    c.shlr(20, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " M")
    c.label("fsz_pad")
    c.sub(R0, R1, R7)
    c.mov_l(8, R8)
    c.sub(R7, R8)
    c.mov_l(0, R9)
    c.cmp(R9, R8)
    c.ble("fsz_copy")
    c.mov_l(ord(" "), R4)
    c.label("fsz_sp")
    c.mov_b(R4, postinc(R6))
    c.sub(1, R8)
    c.bne("fsz_sp")
    c.label("fsz_copy")
    c.mov_l(R0, R2)
    c.label("fsz_cp")
    c.cmp(0, R7)
    c.beq("fsz_ret")
    c.movu_b(postinc(R2), R4)
    c.mov_b(R4, postinc(R6))
    c.sub(1, R7)
    c.bra("fsz_cp")
    c.label("fsz_ret")
    c.add(16, R0)
    c.mov_l(R6, R1)
    c.popm(R6, R9)
    c.rts()

    # fmt_kb_compact(R1 = dst, R2 = kib) -> "<N>K" / "<M>.<T>M" / "<G>.<T>G"
    c.label("fmt_kb_compact")
    kb_compact_pc = c.pc
    c.pushm(R6, R7)
    c.mov_l(R2, R6)
    c.mov_l(1024, R7)
    c.cmp(R7, R6)
    c.bgeu("fkc_mb")
    c.call(dec_pc)
    c.store_ascii(R1, R4, "K")
    c.popm(R6, R7)
    c.rts()
    c.label("fkc_mb")
    c.mov_l(1024 * 1024, R7)
    c.cmp(R7, R6)
    c.bgeu("fkc_gb")
    c.mov_l(R6, R2)
    c.shlr(10, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, ".")
    c.mov_l(R6, R2)
    c.and_(1023, R2)
    c.mul(10, R2)
    c.shlr(10, R2)
    c.add(ord("0"), R2)
    c.mov_b(R2, postinc(R1))
    c.store_ascii(R1, R4, "M")
    c.popm(R6, R7)
    c.rts()
    c.label("fkc_gb")
    c.mov_l(R6, R2)
    c.shlr(20, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, ".")
    c.mov_l(R6, R2)
    c.shlr(10, R2)
    c.and_(1023, R2)
    c.mul(10, R2)
    c.shlr(10, R2)
    c.add(ord("0"), R2)
    c.mov_b(R2, postinc(R1))
    c.store_ascii(R1, R4, "G")
    c.popm(R6, R7)
    c.rts()

    # fmt_mtime(R1 = dst, R2 = unix_epoch_u32) -> writes 14 chars "YY-MM-DD HH:MM" (or "--/--/-- --:--")
    c.label("fmt_mtime")
    mtime_pc = c.pc
    c.pushm(R6, R10)
    c.cmp(0, R2)
    c.bne("fm_valid")
    c.mov_l(sym["no_mtime"], R6)
    c.label("fm_none_cp")
    c.movu_b(postinc(R6), R4)
    c.cmp(0, R4)
    c.beq("fm_ret_early")
    c.mov_b(R4, postinc(R1))
    c.bra("fm_none_cp")
    c.label("fm_ret_early")
    c.popm(R6, R10)
    c.rts()

    c.label("fm_valid")
    # Apply radio local UTC offset from *HostApiTable[API_UTC_OFFSET_ADDR]
    # Signed 15-minute units (-56..+56 => -14:00..+14:00); ignore out-of-range values
    c.mov_l(S_API, R14)
    c.mov_l(ind(R14), R14)
    c.mov_l(disp(R14, API_UTC_OFFSET_ADDR), R14)
    c.cmp(0, R14)
    c.beq("fm_tz_done")
    c.movu_b(ind(R14), R6)
    c.cmp(128, R6)
    c.bltu("fm_tz_pos")
    # Negative signed byte: mag = 256 - R6
    c.mov_l(256, R7)
    c.sub(R6, R7)
    c.cmp(56, R7)
    c.bgtu("fm_tz_done")
    c.mul(900, R7)
    c.cmp(R7, R2)
    c.bltu("fm_tz_done")
    c.sub(R7, R2)
    c.bra("fm_tz_done")
    c.label("fm_tz_pos")
    c.cmp(56, R6)
    c.bgtu("fm_tz_done")
    c.mul(900, R6)
    c.add(R6, R2)
    c.label("fm_tz_done")

    # days = epoch // 86400 (R6), rem = epoch % 86400 (R7)
    c.mov_l(R2, R6)
    c.mov_l(86400, R8)
    c.divu(R8, R6)
    c.mov_l(R6, R7)
    c.mul(86400, R7)
    c.sub(R7, R2, R7)                        # R7 = seconds within day

    # Year loop (1970..2099: leap iff (year & 3) == 0)
    c.mov_l(1970, R8)
    c.label("fm_yr_loop")
    c.mov_l(365, R9)
    c.mov_l(R8, R10)
    c.and_(3, R10)
    c.cmp(0, R10)
    c.bne("fm_yr_chk")
    c.mov_l(366, R9)
    c.label("fm_yr_chk")
    c.cmp(R9, R6)
    c.bltu("fm_yr_done")
    c.sub(R9, R6)
    c.add(1, R8)
    c.bra("fm_yr_loop")
    c.label("fm_yr_done")

    # Month loop: R10 = 0 if leap else non-zero; R9 = month idx (0..11)
    c.mov_l(0, R9)
    c.label("fm_mo_loop")
    c.mov_l(sym["mdays"], R14)
    c.movu_b(idx(R9, R14), R4)
    c.cmp(1, R9)
    c.bne("fm_mo_chk")
    c.cmp(0, R10)
    c.bne("fm_mo_chk")
    c.add(1, R4)                             # Feb = 29 in leap year
    c.label("fm_mo_chk")
    c.cmp(R4, R6)
    c.bltu("fm_mo_done")
    c.sub(R4, R6)
    c.add(1, R9)
    c.cmp(11, R9)
    c.bltu("fm_mo_loop")
    c.label("fm_mo_done")
    c.add(1, R9)                             # month 1..12
    c.add(1, R6)                             # day 1..31

    # YY = year % 100
    c.mov_l(R8, R2)
    c.mov_l(100, R4)
    c.divu(R4, R2)
    c.mul(100, R2)
    c.sub(R2, R8, R2)
    c.call(dec2_pc)
    c.store_ascii(R1, R4, "-")
    c.mov_l(R9, R2)
    c.call(dec2_pc)
    c.store_ascii(R1, R4, "-")
    c.mov_l(R6, R2)
    c.call(dec2_pc)
    c.store_ascii(R1, R4, " ")

    # HH = rem // 3600, MM = (rem % 3600) // 60
    c.mov_l(R7, R2)
    c.mov_l(3600, R4)
    c.divu(R4, R2)
    c.mov_l(R2, R8)                          # save HH
    c.call(dec2_pc)
    c.store_ascii(R1, R4, ":")
    c.mul(3600, R8)
    c.sub(R8, R7, R2)
    c.mov_l(60, R4)
    c.divu(R4, R2)
    c.call(dec2_pc)

    c.popm(R6, R10)
    c.rts()

    # =========================================================================
    # 3. Path & Media Info helpers
    # =========================================================================
    c.label("entry_ptr")
    entry_ptr_pc = c.pc
    c.mul(ENTRY_STRIDE, R1)
    c.mov_l(ENTRY_TABLE, R2)
    c.add(R2, R1)
    c.rts()

    c.label("build_selected_path")
    build_path_pc = c.pc
    c.pushm(R6, R8)
    c.mov_l(CUR_PATH, R6)
    c.mov_l(TMP_PATH, R7)
    c.mov_l(0, R8)
    c.label("bp_cur")
    c.movu_b(postinc(R6), R1)
    c.cmp(0, R1)
    c.beq("bp_sep")
    c.mov_b(R1, postinc(R7))
    c.mov_l(R1, R8)
    c.bra("bp_cur")
    c.label("bp_sep")
    c.cmp(ord("\\"), R8)
    c.beq("bp_name")
    c.mov_l(ord("\\"), R1)
    c.mov_b(R1, postinc(R7))
    c.label("bp_name")
    c.mov_l(S_SEL, R1)
    c.movu_w(ind(R1), R1)
    c.call(entry_ptr_pc)
    c.add(ENTRY_NAME_OFF, R1, R6)
    c.label("bp_nm_loop")
    c.movu_b(postinc(R6), R1)
    c.mov_b(R1, postinc(R7))
    c.cmp(0, R1)
    c.bne("bp_nm_loop")
    c.popm(R6, R8)
    c.rts()

    c.label("go_parent_dir")
    parent_pc = c.pc
    c.pushm(R6, R7)
    c.mov_l(CUR_PATH, R6)
    c.mov_l(0, R7)
    c.label("gp_len")
    c.movu_b(idx(R7, R6), R1)
    c.cmp(0, R1)
    c.beq("gp_chk")
    c.add(1, R7)
    c.bra("gp_len")
    c.label("gp_chk")
    c.cmp(3, R7)
    c.bleu("gp_root")
    c.sub(1, R7)
    c.label("gp_scan")
    c.movu_b(idx(R7, R6), R1)
    c.cmp(ord("\\"), R1)
    c.beq("gp_found")
    c.sub(1, R7)
    c.cmp(2, R7)
    c.bgtu("gp_scan")
    c.label("gp_found")
    c.cmp(2, R7)
    c.bne("gp_cut")
    c.add(1, R7)
    c.label("gp_cut")
    c.mov_l(0, R1)
    c.mov_b(R1, idx(R7, R6))
    c.mov_l(1, R1)
    c.popm(R6, R7)
    c.rts()
    c.label("gp_root")
    c.mov_l(0, R1)
    c.popm(R6, R7)
    c.rts()

    # load_media_info(): queries API_FN_FS_MEDIA_INFO(1, MEDIA_INFO, &S_MI_CNT)
    c.label("load_media_info")
    media_info_pc = c.pc
    c.pushm(R6, R8)
    c.mov_l(S_MEDIA_OK, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(MEDIA_INFO, R1)
    c.mov_l(0, R2)
    c.mov_l(128, R3)
    c.sstr_b()
    c.mov_l(S_MI_CNT, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))

    c.mov_l(1, R1)
    c.mov_l(MEDIA_INFO, R2)
    c.mov_l(S_MI_CNT, R3)
    call_api(API_FN_FS_MEDIA_INFO)
    c.cmp(0, R1)
    c.bne("lmi_done", wide=True)
    c.mov_l(S_MI_CNT, R14)
    c.mov_l(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("lmi_done", wide=True)

    # Copy uppercase FS type string (MEDIA_INFO + MI_OFF_FS_TYPE, up to 7 chars)
    c.mov_l(MEDIA_INFO + MI_OFF_FS_TYPE, R6)
    c.mov_l(FS_TYPE_STR, R7)
    c.mov_l(0, R8)
    c.label("lmi_fs_cp")
    c.cmp(7, R8)
    c.beq("lmi_fs_end")
    c.movu_b(postinc(R6), R4)
    c.cmp(0, R4)
    c.beq("lmi_fs_end")
    c.cmp(ord("a"), R4)
    c.bltu("lmi_fs_put")
    c.cmp(ord("z") + 1, R4)
    c.bgeu("lmi_fs_put")
    c.sub(0x20, R4)
    c.label("lmi_fs_put")
    c.mov_b(R4, postinc(R7))
    c.add(1, R8)
    c.bra("lmi_fs_cp")
    c.label("lmi_fs_end")
    c.cmp(0, R8)
    c.bne("lmi_fs_nul")
    c.store_ascii(R7, R4, "FAT")
    c.label("lmi_fs_nul")
    c.mov_l(0, R4)
    c.mov_b(R4, ind(R7))

    # Compute total_kb and free_kb from clst_size, total_clst, free_clst
    # Supports both clst_size >= 1024 (mul by clst_size >> 10) and 512B clusters (>> 1)
    c.mov_l(MEDIA_INFO, R6)
    c.mov_l(disp(R6, MI_OFF_CLST_SIZE), R7)
    c.cmp(0, R7)
    c.beq("lmi_done")
    c.shlr(10, R7)                           # clst_kb = clst_size >> 10
    c.cmp(0, R7)
    c.beq("lmi_half_kb")
    c.mov_l(disp(R6, MI_OFF_TOTAL_CLST), R1)
    c.mul(R7, R1)
    c.mov_l(S_TOT_KB, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(disp(R6, MI_OFF_FREE_CLST), R1)
    c.mul(R7, R1)
    c.mov_l(S_FREE_KB, R14)
    c.mov_l(R1, ind(R14))
    c.bra("lmi_set_ok")
    c.label("lmi_half_kb")
    c.mov_l(disp(R6, MI_OFF_TOTAL_CLST), R1)
    c.shlr(1, R1)
    c.mov_l(S_TOT_KB, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(disp(R6, MI_OFF_FREE_CLST), R1)
    c.shlr(1, R1)
    c.mov_l(S_FREE_KB, R14)
    c.mov_l(R1, ind(R14))
    c.label("lmi_set_ok")
    c.mov_l(S_MEDIA_OK, R14)
    c.mov_b(1, ind(R14))

    c.label("lmi_done")
    c.popm(R6, R8)
    c.rts()

    # =========================================================================
    # 4. load_dir() -- enumerates CUR_PATH + caches SD media_info
    # =========================================================================
    c.label("load_dir")
    load_dir_pc = c.pc
    c.pushm(R6, R12)
    call_api(API_FN_BACKLIGHT)

    c.mov_l(FS_ATTR_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(64, R3)
    c.sstr_b()
    c.mov_l(LFN_BUF, R14)
    c.mov_b(0, ind(R14))

    c.mov_l(CUR_PATH, R1)
    c.mov_l(S_FD, R2)
    c.mov_l(FS_ATTR_BUF, R3)
    call_api(API_FN_FS_OPENDIR)
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))
    c.cmp(0, R1)
    c.beq("ld_open_ok")

    c.mov_l(S_API, R14)
    c.mov_l(ind(R14), R14)
    c.mov_l(disp(R14, API_SD_STATE_ADDR), R14)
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
    c.mov_l(0, R6)                           # R6 = entry count
    c.mov_l(0, R7)                           # R7 = dir count
    c.mov_l(0, R8)                           # R8 = dirent in_offset

    c.label("ld_read_loop")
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
    call_api(API_FN_FS_READDIR)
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

    # Dirent type (+0x0E): 3 = LFN, 2 = DIR, 1 = FILE
    c.movu_b(disp(R9, 0x0E), R11)
    c.cmp(3, R11)
    c.bne("ld_not_lfn")
    c.mov_l(LFN_BUF, R1)
    c.mov_l(FS_NAME_BUF, R2)
    c.mov_l(R10, R3)
    c.add(1, R3)
    c.smovf()
    c.bra("ld_read_loop", wide=True)

    c.label("ld_not_lfn")
    c.cmp(1, R11)
    c.beq("ld_valid_type")
    c.cmp(2, R11)
    c.beq("ld_valid_type")
    c.mov_l(LFN_BUF, R14)
    c.mov_b(0, ind(R14))
    c.bra("ld_read_loop", wide=True)

    c.label("ld_valid_type")
    c.mov_l(FS_NAME_BUF, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(ord("."), R1)
    c.bne("ld_not_dot")
    c.movu_b(disp(R14, 1), R1)
    c.cmp(0, R1)
    c.beq("ld_skip_dot")
    c.cmp(ord("."), R1)
    c.bne("ld_not_dot")
    c.movu_b(disp(R14, 2), R1)
    c.cmp(0, R1)
    c.bne("ld_not_dot")
    c.label("ld_skip_dot")
    c.mov_l(LFN_BUF, R14)
    c.mov_b(0, ind(R14))
    c.bra("ld_read_loop", wide=True)

    c.label("ld_not_dot")
    c.mov_l(MAX_ENTRIES, R1)
    c.cmp(R1, R6)
    c.bltu("ld_cap_ok")
    c.bra("ld_close", wide=True)
    c.label("ld_cap_ok")

    c.mov_l(LFN_BUF, R12)
    c.movu_b(ind(R12), R1)
    c.cmp(0, R1)
    c.bne("ld_use_lfn")
    c.mov_l(FS_NAME_BUF, R12)
    c.label("ld_use_lfn")

    c.mov_l(R6, R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R10)
    c.mov_l(0, R2)
    c.cmp(2, R11)
    c.bne("ld_is_file")
    c.mov_l(1, R2)
    c.label("ld_is_file")
    c.mov_b(R2, ind(R10))
    c.mov_l(0, R1)
    c.mov_w(R1, disp(R10, 2))
    c.mov_l(FS_DIRENT_BUF, R9)
    c.mov_l(disp(R9, 0x14), R1)              # size
    c.mov_l(R1, disp(R10, 4))
    c.mov_l(disp(R9, 0x1C), R1)              # mtime (UTC UNIX epoch seconds)
    c.mov_l(R1, disp(R10, 8))

    c.add(ENTRY_NAME_OFF, R10, R1)
    c.mov_l(0, R3)
    c.label("ld_cp_name")
    c.movu_b(postinc(R12), R4)
    c.cmp(0, R4)
    c.beq("ld_cp_end")
    c.mov_b(R4, postinc(R1))
    c.add(1, R3)
    c.cmp(ENTRY_NAME_MAX, R3)
    c.bltu("ld_cp_name")
    c.label("ld_cp_end")
    c.mov_l(0, R4)
    c.mov_b(R4, ind(R1))
    c.mov_b(R3, disp(R10, 1))

    c.mov_l(LFN_BUF, R14)
    c.mov_b(0, ind(R14))

    # Partition dirs before files
    c.cmp(2, R11)
    c.bne("ld_inc_cnt")
    c.cmp(R7, R6)
    c.beq("ld_inc_dir")
    c.mov_l(R7, R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R11)
    c.mov_l(LINE_BUF, R1)
    c.mov_l(R11, R2)
    c.mov_l(ENTRY_STRIDE, R3)
    c.smovf()
    c.mov_l(R11, R1)
    c.mov_l(R10, R2)
    c.mov_l(ENTRY_STRIDE, R3)
    c.smovf()
    c.mov_l(R10, R1)
    c.mov_l(LINE_BUF, R2)
    c.mov_l(ENTRY_STRIDE, R3)
    c.smovf()
    c.label("ld_inc_dir")
    c.add(1, R7)
    c.label("ld_inc_cnt")
    c.add(1, R6)
    c.bra("ld_read_loop", wide=True)

    c.label("ld_close")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    call_api(API_FN_FS_CLOSEDIR)

    # Refresh SD card filesystem format & capacity info
    c.call(media_info_pc)

    c.mov_l(S_COUNT, R14)
    c.mov_w(R6, ind(R14))
    c.mov_l(S_DIR_CNT, R14)
    c.mov_w(R7, ind(R14))
    c.cmp(0, R6)
    c.bne("ld_clamp_sel")
    c.mov_l(S_SEL, R14)
    c.mov_w(0, ind(R14))
    c.mov_l(S_TOP, R14)
    c.mov_w(0, ind(R14))
    c.bra("ld_go_browse")
    c.label("ld_clamp_sel")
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
    c.bleu("ld_go_browse")
    c.mov_w(R1, ind(R14))
    c.label("ld_go_browse")
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_BROWSE, ind(R14))
    c.popm(R6, R12)
    c.rts()

    # =========================================================================
    # 5. load_view() -- opens TMP_PATH (O_RDONLY), seeks to S_VOFF, reads chunk
    # =========================================================================
    c.label("load_view")
    load_view_pc = c.pc
    c.pushm(R6, R8)
    call_api(API_FN_BACKLIGHT)
    c.mov_l(TMP_PATH, R1)
    c.mov_l(0, R2)
    c.mov_l(S_FD, R3)
    c.mov_l(0, R4)
    call_api(API_FN_FS_OPEN)
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))
    c.cmp(0, R1)
    c.beq("lv_open_ok")
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(ERR_OPENFILE, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_ERR, ind(R14))
    c.popm(R6, R8)
    c.rts()

    c.label("lv_open_ok")
    c.mov_l(S_VOFF, R14)
    c.mov_l(ind(R14), R2)
    c.cmp(0, R2)
    c.beq("lv_do_read")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(0, R3)
    c.mov_l(S_OUT, R4)
    call_api(API_FN_FS_LSEEK)

    c.label("lv_do_read")
    c.mov_l(S_OUT, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_VMODE, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(VMODE_HEX, R1)
    c.bne("lv_len_txt")
    c.mov_l(VIEW_PAGE_HEX, R3)
    c.bra("lv_read_call")
    c.label("lv_len_txt")
    c.mov_l(VIEW_PAGE_TXT, R3)
    c.label("lv_read_call")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(VIEW_BUF, R2)
    c.mov_l(S_OUT, R4)
    call_api(API_FN_FS_READ)
    c.mov_l(S_OUT, R14)
    c.mov_l(ind(R14), R6)
    c.mov_l(VIEW_PAGE_TXT, R2)
    c.cmp(R2, R6)
    c.bleu("lv_len_ok")
    c.mov_l(R2, R6)
    c.label("lv_len_ok")
    c.mov_l(S_VLEN, R14)
    c.mov_w(R6, ind(R14))

    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    call_api(API_FN_FS_CLOSE)
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_VIEW, ind(R14))
    c.popm(R6, R8)
    c.rts()

    # =========================================================================
    # 6. do_delete() -- deletes selected file (unlink) or empty dir (rmdir)
    # =========================================================================
    c.label("do_delete")
    del_pc = c.pc
    c.pushm(R6, R7)
    call_api(API_FN_BACKLIGHT)
    c.call(build_path_pc)
    c.mov_l(S_SEL, R1)
    c.movu_w(ind(R1), R1)
    c.call(entry_ptr_pc)
    c.movu_b(ind(R1), R6)                    # is_dir
    c.cmp(0, R6)
    c.bne("dd_rmdir")
    c.mov_l(TMP_PATH, R1)
    c.mov_l(0, R2)
    call_api(API_FN_FS_UNLINK)
    c.bra("dd_after")
    c.label("dd_rmdir")
    c.mov_l(FS_ATTR_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(64, R3)
    c.sstr_b()
    c.mov_l(TMP_PATH, R1)
    c.mov_l(FS_ATTR_BUF, R2)
    call_api(API_FN_FS_RMDIR)
    c.label("dd_after")
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))
    c.cmp(0, R1)
    c.beq("dd_ok")
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(ERR_DELETE, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_ERR, ind(R14))
    c.popm(R6, R7)
    c.rts()
    c.label("dd_ok")
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_LOAD_DIR, ind(R14))
    c.popm(R6, R7)
    c.rts()

    # =========================================================================
    # 7. ABI v1 Entry Point: on_render(R1 = &HostApiTable)
    # =========================================================================
    c.label("on_render")
    off_on_render = c.pc
    c.pushm(R6, R13)
    c.mov_l(S_API, R14)
    c.mov_l(R1, ind(R14))

    # Execute pending synchronous GRP_FS work
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R6)
    c.cmp(ST_DO_DELETE, R6)
    c.bne("or_chk_dir")
    c.call(del_pc)
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R6)
    c.label("or_chk_dir")
    c.cmp(ST_LOAD_DIR, R6)
    c.bne("or_chk_view")
    c.call(load_dir_pc)
    c.bra("or_draw")
    c.label("or_chk_view")
    c.cmp(ST_LOAD_VIEW, R6)
    c.bne("or_draw")
    c.call(load_view_pc)

    c.label("or_draw")
    # Clear entire 320x280 screen with COL_BG
    c.mov_l(COL_BG, R1)
    call_api(API_FN_FILL_STRIP)
    c.mov_l(0, R6)
    c.label("ru_clr")
    c.mov_l(R6, R1)
    call_api(API_FN_BLIT_STRIP)
    c.add(16, R6)
    c.mov_l(272, R1)
    c.cmp(R1, R6)
    c.bltu("ru_clr")
    c.mov_l(FOOTER_Y, R1)
    call_api(API_FN_BLIT_STRIP)

    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R6)
    c.cmp(ST_VIEW, R6)
    c.beq("ru_view", wide=True)
    c.cmp(ST_DEL_CONFIRM, R6)
    c.beq("ru_del_confirm", wide=True)
    c.cmp(ST_ERR, R6)
    c.beq("ru_err", wide=True)

    # --- 7a. Browser UI (ST_BROWSE) ---
    # Header (y=0)
    c.mov_l(CUR_PATH, R7)
    c.mov_l(0, R8)
    c.label("rb_plen")
    c.movu_b(idx(R8, R7), R1)
    c.cmp(0, R1)
    c.beq("rb_plen_done")
    c.add(1, R8)
    c.bra("rb_plen")
    c.label("rb_plen_done")
    c.mov_l(LINE_BUF, R1)
    c.store_ascii(R1, R4, "SD: ")
    c.cmp(46, R8)
    c.bleu("rb_pfull")
    c.store_ascii(R1, R4, "...")
    c.mov_l(R8, R2)
    c.sub(43, R2)
    c.add(R2, R7)
    c.label("rb_pfull")
    c.label("rb_pcp")
    c.movu_b(postinc(R7), R4)
    c.mov_b(R4, postinc(R1))
    c.cmp(0, R4)
    c.bne("rb_pcp")
    c.mov_l(LINE_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    # Sub-header (y=16): "<FS> <FREE>/<TOT>  <N> ITM <SEL>/<N>" (or fallback without media_info)
    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_COUNT, R14)
    c.movu_w(ind(R14), R7)
    c.mov_l(S_MEDIA_OK, R14)
    c.movu_b(ind(R14), R8)
    c.cmp(0, R8)
    c.beq("rb_sub_nomedia", wide=True)
    c.mov_l(FS_TYPE_STR, R8)
    c.label("rb_sub_fscp")
    c.movu_b(postinc(R8), R4)
    c.cmp(0, R4)
    c.beq("rb_sub_fsdone")
    c.mov_b(R4, postinc(R1))
    c.bra("rb_sub_fscp")
    c.label("rb_sub_fsdone")
    c.store_ascii(R1, R4, " ")
    c.mov_l(S_FREE_KB, R14)
    c.mov_l(ind(R14), R2)
    c.call(kb_compact_pc)
    c.store_ascii(R1, R4, "/")
    c.mov_l(S_TOT_KB, R14)
    c.mov_l(ind(R14), R2)
    c.call(kb_compact_pc)
    c.store_ascii(R1, R4, "  ")
    c.mov_l(R7, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " ITM")
    c.cmp(0, R7)
    c.beq("rb_sub_end", wide=True)
    c.store_ascii(R1, R4, " ")
    c.mov_l(S_SEL, R14)
    c.movu_w(ind(R14), R2)
    c.add(1, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, "/")
    c.mov_l(R7, R2)
    c.call(dec_pc)
    c.bra("rb_sub_end", wide=True)

    c.label("rb_sub_nomedia")
    c.mov_l(R7, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " ITEMS")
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
    c.mov_l(16, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_SUB_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.cmp(0, R7)
    c.bne("rb_list")
    c.mov_l(sym["empty_dir"], R1)
    c.mov_l(LIST_Y0 + 38, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.bra("rb_footer", wide=True)

    # Browser list: 14 rows x 50 chars: "> "(2) + name(24, padded to 25) + "YY-MM-DD HH:MM "(15) + size(8)
    c.label("rb_list")
    c.mov_l(0, R8)
    c.label("rb_row_loop")
    c.mov_l(S_TOP, R14)
    c.movu_w(ind(R14), R9)
    c.add(R8, R9)
    c.cmp(R7, R9)
    c.bltu("rb_row_has")
    c.bra("rb_footer", wide=True)
    c.label("rb_row_has")

    c.mov_l(R9, R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R10)

    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_SEL, R14)
    c.movu_w(ind(R14), R11)
    c.cmp(R11, R9)
    c.bne("rb_unsel_pfx")
    c.store_ascii(R1, R4, "> ")
    c.bra("rb_name_cp")
    c.label("rb_unsel_pfx")
    c.store_ascii(R1, R4, "  ")

    c.label("rb_name_cp")
    c.add(ENTRY_NAME_OFF, R10, R12)
    c.mov_l(0, R13)
    c.label("rb_nm_ch")
    c.cmp(24, R13)
    c.beq("rb_nm_pad")
    c.movu_b(postinc(R12), R4)
    c.cmp(0, R4)
    c.beq("rb_nm_pad")
    c.mov_b(R4, postinc(R1))
    c.add(1, R13)
    c.bra("rb_nm_ch")
    c.label("rb_nm_pad")
    c.mov_l(25, R2)
    c.mov_l(ord(" "), R4)
    c.label("rb_pad_loop")
    c.cmp(R2, R13)
    c.bgeu("rb_mtime_col")
    c.mov_b(R4, postinc(R1))
    c.add(1, R13)
    c.bra("rb_pad_loop")

    # Modified time column: "YY-MM-DD HH:MM " (15 chars)
    c.label("rb_mtime_col")
    c.mov_l(disp(R10, 8), R2)
    c.call(mtime_pc)
    c.store_ascii(R1, R4, " ")

    # Size / <DIR> column (8 chars right-aligned)
    c.movu_b(ind(R10), R12)
    c.cmp(0, R12)
    c.beq("rb_file_sz")
    c.store_ascii(R1, R4, "   <DIR>")
    c.bra("rb_row_nul")
    c.label("rb_file_sz")
    c.mov_l(disp(R10, 4), R2)
    c.call(size_r8_pc)
    c.label("rb_row_nul")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))

    c.cmp(0, R12)
    c.bne("rb_fg_dir")
    c.mov_l(COL_WHITE, R3)
    c.bra("rb_bg_pick")
    c.label("rb_fg_dir")
    c.mov_l(COL_YELLOW, R3)
    c.label("rb_bg_pick")
    c.cmp(R11, R9)
    c.bne("rb_bg_norm")
    c.mov_l(COL_SEL_BG, R4)
    c.bra("rb_draw_row")
    c.label("rb_bg_norm")
    c.mov_l(COL_BG, R4)
    c.label("rb_draw_row")
    c.mov_l(R8, R2)
    c.mul(LIST_ROW_H, R2)
    c.add(LIST_Y0, R2)
    c.mov_l(LINE_BUF, R1)
    call_api(API_FN_DRAW_TEXT)

    c.add(1, R8)
    c.cmp(VISIBLE_ROWS, R8)
    c.bgeu("rb_footer")
    c.bra("rb_row_loop", wide=True)

    c.label("rb_footer")
    c.mov_l(sym["hint_browse"], R1)
    c.mov_l(FOOTER_Y, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.bra("ru_ret", wide=True)

    # --- 7b. File Viewer UI (ST_VIEW: HEX 14x10 or TEXT 14x50) ---
    c.label("ru_view")
    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_VMODE, R14)
    c.movu_b(ind(R14), R7)
    c.cmp(VMODE_HEX, R7)
    c.bne("rv_hdr_txt")
    c.store_ascii(R1, R4, "[HEX] ")
    c.bra("rv_hdr_nm")
    c.label("rv_hdr_txt")
    c.store_ascii(R1, R4, "[TXT] ")
    c.label("rv_hdr_nm")
    c.push_l(R1)
    c.mov_l(S_SEL, R1)
    c.movu_w(ind(R1), R1)
    c.call(entry_ptr_pc)
    c.add(ENTRY_NAME_OFF, R1, R8)
    c.pop(R1)
    c.mov_l(44, R9)
    c.label("rv_nm_cp")
    c.movu_b(postinc(R8), R4)
    c.cmp(0, R4)
    c.beq("rv_nm_end")
    c.mov_b(R4, postinc(R1))
    c.sub(1, R9)
    c.bne("rv_nm_cp")
    c.label("rv_nm_end")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(LINE_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    # Viewer sub-header (y=16): "OFF 00000000 / 123634B  26-12-20 11:52"
    c.mov_l(LINE_BUF, R1)
    c.store_ascii(R1, R4, "OFF ")
    c.mov_l(S_VOFF, R14)
    c.mov_l(ind(R14), R2)
    c.call(hex32_pc)
    c.store_ascii(R1, R4, " / ")
    c.mov_l(S_VSIZE, R14)
    c.mov_l(ind(R14), R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, "B  ")
    c.mov_l(S_VMTIME, R14)
    c.mov_l(ind(R14), R2)
    c.call(mtime_pc)
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(LINE_BUF, R1)
    c.mov_l(16, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_SUB_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.mov_l(S_VLEN, R14)
    c.movu_w(ind(R14), R8)
    c.cmp(0, R8)
    c.bne("rv_has_data")
    c.mov_l(sym["empty_file"], R1)
    c.mov_l(LIST_Y0 + 38, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.mov_l(S_VNEXT, R14)
    c.mov_w(0, ind(R14))
    c.bra("rv_footer", wide=True)

    c.label("rv_has_data")
    c.cmp(VMODE_HEX, R7)
    c.bne("rv_text_mode", wide=True)

    # HEX mode: 14 rows x 10 bytes/row (48 chars/line: "000000: XX ... XX ..........")
    c.mov_l(0, R9)
    c.label("rvh_row")
    c.mov_l(R9, R10)
    c.mul(VIEW_HEX_COLS, R10)
    c.cmp(R8, R10)
    c.bltu("rvh_row_has")
    c.bra("rv_footer", wide=True)
    c.label("rvh_row_has")

    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_VOFF, R14)
    c.mov_l(ind(R14), R2)
    c.add(R10, R2)
    c.call(hex24_pc)
    c.store_ascii(R1, R4, ": ")

    c.mov_l(0, R11)
    c.label("rvh_hex")
    c.add(R10, R11, R12)
    c.cmp(R8, R12)
    c.bgeu("rvh_hex_sp")
    c.mov_l(VIEW_BUF, R14)
    c.movu_b(idx(R12, R14), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, " ")
    c.bra("rvh_hex_next")
    c.label("rvh_hex_sp")
    c.store_ascii(R1, R4, "   ")
    c.label("rvh_hex_next")
    c.add(1, R11)
    c.cmp(VIEW_HEX_COLS, R11)
    c.bltu("rvh_hex")

    c.mov_l(0, R11)
    c.label("rvh_asc")
    c.add(R10, R11, R12)
    c.cmp(R8, R12)
    c.bgeu("rvh_asc_end")
    c.mov_l(VIEW_BUF, R14)
    c.movu_b(idx(R12, R14), R4)
    c.cmp(0x20, R4)
    c.bltu("rvh_dot")
    c.cmp(0x7F, R4)
    c.bltu("rvh_put")
    c.label("rvh_dot")
    c.mov_l(ord("."), R4)
    c.label("rvh_put")
    c.mov_b(R4, postinc(R1))
    c.add(1, R11)
    c.cmp(VIEW_HEX_COLS, R11)
    c.bltu("rvh_asc")
    c.label("rvh_asc_end")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))

    c.mov_l(R9, R2)
    c.mul(LIST_ROW_H, R2)
    c.add(LIST_Y0, R2)
    c.mov_l(LINE_BUF, R1)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.add(1, R9)
    c.cmp(VISIBLE_ROWS, R9)
    c.bgeu("rvh_end")
    c.bra("rvh_row", wide=True)
    c.label("rvh_end")
    c.bra("rv_footer", wide=True)

    # TEXT mode: 14 rows x 50 chars/row
    c.label("rv_text_mode")
    c.mov_l(0, R9)
    c.mov_l(0, R10)
    c.label("rvt_row")
    c.cmp(R8, R10)
    c.bltu("rvt_row_has")
    c.bra("rvt_done", wide=True)
    c.label("rvt_row_has")
    c.mov_l(LINE_BUF, R1)
    c.mov_l(0, R11)
    c.label("rvt_ch")
    c.cmp(R8, R10)
    c.bgeu("rvt_eol")
    c.mov_l(VIEW_BUF, R14)
    c.movu_b(idx(R10, R14), R4)
    c.add(1, R10)
    c.cmp(0x0D, R4)
    c.beq("rvt_ch")
    c.cmp(0x0A, R4)
    c.beq("rvt_eol")
    c.cmp(0x20, R4)
    c.bltu("rvt_dot")
    c.cmp(0x7F, R4)
    c.bltu("rvt_put")
    c.label("rvt_dot")
    c.mov_l(ord("."), R4)
    c.label("rvt_put")
    c.mov_b(R4, postinc(R1))
    c.add(1, R11)
    c.cmp(50, R11)
    c.bltu("rvt_ch")
    c.label("rvt_eol")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(R9, R2)
    c.mul(LIST_ROW_H, R2)
    c.add(LIST_Y0, R2)
    c.mov_l(LINE_BUF, R1)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.add(1, R9)
    c.cmp(VISIBLE_ROWS, R9)
    c.bgeu("rvt_done")
    c.bra("rvt_row", wide=True)
    c.label("rvt_done")
    c.mov_l(S_VNEXT, R14)
    c.mov_w(R10, ind(R14))

    c.label("rv_footer")
    c.mov_l(sym["hint_view"], R1)
    c.mov_l(FOOTER_Y, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.bra("ru_ret", wide=True)

    # --- 7c. Delete Confirmation UI (ST_DEL_CONFIRM) ---
    c.label("ru_del_confirm")
    c.mov_l(S_SEL, R1)
    c.movu_w(ind(R1), R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R7)
    c.movu_b(ind(R7), R8)
    c.cmp(0, R8)
    c.bne("rdc_dir")
    c.mov_l(sym["del_title_file"], R1)
    c.bra("rdc_hdr")
    c.label("rdc_dir")
    c.mov_l(sym["del_title_dir"], R1)
    c.label("rdc_hdr")
    c.mov_l(0, R2)
    c.mov_l(COL_YELLOW, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.add(ENTRY_NAME_OFF, R7, R1)
    c.mov_l(64, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.mov_l(CUR_PATH, R1)
    c.mov_l(92, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.cmp(0, R8)
    c.beq("rdc_foot")
    c.mov_l(sym["del_dir_note"], R1)
    c.mov_l(124, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.label("rdc_foot")
    c.mov_l(sym["hint_del"], R1)
    c.mov_l(FOOTER_Y, R2)
    c.mov_l(COL_RED, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.bra("ru_ret", wide=True)

    # --- 7d. Error UI (ST_ERR) ---
    c.label("ru_err")
    c.mov_l(CUR_PATH, R1)
    c.mov_l(0, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.mov_l(S_ERR_KIND, R14)
    c.movu_b(ind(R14), R7)
    c.cmp(ERR_NO_SD, R7)
    c.beq("re_nosd")
    c.cmp(ERR_OPENFILE, R7)
    c.beq("re_file")
    c.cmp(ERR_DELETE, R7)
    c.beq("re_del")
    c.mov_l(sym["err_opendir"], R1)
    c.bra("re_show")
    c.label("re_nosd")
    c.mov_l(sym["err_no_sd"], R1)
    c.bra("re_show")
    c.label("re_file")
    c.mov_l(sym["err_openfile"], R1)
    c.bra("re_show")
    c.label("re_del")
    c.mov_l(sym["err_delete"], R1)
    c.label("re_show")
    c.mov_l(72, R2)
    c.mov_l(COL_RED, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.mov_l(LINE_BUF, R1)
    c.store_ascii(R1, R4, "RC=")
    c.mov_l(S_RC, R14)
    c.mov_l(ind(R14), R2)
    c.call(hex32_pc)
    c.store_ascii(R1, R4, "  SD=")
    c.mov_l(S_API, R14)
    c.mov_l(ind(R14), R14)
    c.mov_l(disp(R14, API_SD_STATE_ADDR), R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(LINE_BUF, R1)
    c.mov_l(104, R2)
    c.mov_l(COL_YELLOW, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.mov_l(sym["hint_err"], R1)
    c.mov_l(FOOTER_Y, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.label("ru_ret")
    c.popm(R6, R13)
    c.rts()

    # =========================================================================
    # 8. ABI v1 Entry Point: on_key(R1=row0, R2=row1, R3=row2) -> R1 (0/1/2)
    # =========================================================================
    c.label("on_key")
    off_on_key = c.pc
    c.mov_l(R1, R4)
    c.mov_l(R2, R1)

    c.mov_l(S_STATE, R5)
    c.movu_b(ind(R5), R5)
    c.cmp(ST_BROWSE, R5)
    c.beq("kh_browse", wide=True)
    c.cmp(ST_VIEW, R5)
    c.beq("kh_view", wide=True)
    c.cmp(ST_DEL_CONFIRM, R5)
    c.beq("kh_del_confirm", wide=True)
    c.cmp(ST_ERR, R5)
    c.beq("kh_err", wide=True)
    c.bra("ok_noop", wide=True)

    # --- ST_BROWSE ---
    c.label("kh_browse")
    c.btst(2, R3)                            # [VFO] -> exit to sd_loader
    c.beq("kb_chk_left")
    c.bra("ok_exit", wide=True)

    c.label("kb_chk_left")
    c.btst(1, R4)                            # [LEFT] -> parent dir (restore saved sel/top)
    c.beq("kb_chk_up")
    c.call(parent_pc)
    c.cmp(0, R1)
    c.beq("ok_noop", wide=True)
    c.mov_l(0, R2)
    c.mov_l(0, R3)
    c.mov_l(S_DEPTH, R5)
    c.movu_w(ind(R5), R4)
    c.cmp(0, R4)
    c.beq("kb_left_apply")
    c.sub(1, R4)
    c.mov_w(R4, ind(R5))
    c.cmp(MAX_NAV_DEPTH, R4)
    c.bgeu("kb_left_apply")
    c.shll(2, R4)
    c.mov_l(NAV_STACK, R5)
    c.add(R4, R5)
    c.movu_w(ind(R5), R2)
    c.movu_w(disp(R5, 2), R3)
    c.label("kb_left_apply")
    c.mov_l(S_SEL, R5)
    c.mov_w(R2, ind(R5))
    c.mov_l(S_TOP, R5)
    c.mov_w(R3, ind(R5))
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_DIR, ind(R5))
    c.bra("ok_redraw", wide=True)

    c.label("kb_chk_up")
    c.mov_l(S_COUNT, R5)
    c.movu_w(ind(R5), R2)
    c.cmp(0, R2)
    c.beq("ok_noop", wide=True)

    c.btst(2, R1)                            # [UP]
    c.beq("kb_chk_down")
    c.mov_l(S_SEL, R5)
    c.movu_w(ind(R5), R2)
    c.cmp(0, R2)
    c.beq("ok_noop", wide=True)
    c.sub(1, R2)
    c.mov_w(R2, ind(R5))
    c.mov_l(S_TOP, R5)
    c.movu_w(ind(R5), R3)
    c.cmp(R3, R2)
    c.bgeu("kb_up_done")
    c.mov_w(R2, ind(R5))
    c.label("kb_up_done")
    c.bra("ok_redraw", wide=True)

    c.label("kb_chk_down")
    c.btst(0, R1)                            # [DOWN]
    c.beq("kb_chk_open")
    c.mov_l(S_SEL, R5)
    c.movu_w(ind(R5), R3)
    c.add(1, R3)
    c.cmp(R2, R3)
    c.bltu("kb_dn_ok")
    c.bra("ok_noop", wide=True)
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
    c.bra("ok_redraw", wide=True)

    c.label("kb_chk_open")
    c.btst(1, R1)                            # [ENT]
    c.bne("kb_do_open")
    c.btst(1, R3)                            # [RIGHT]
    c.beq("kb_chk_menu", wide=True)
    c.label("kb_do_open")
    c.call(build_path_pc)
    c.mov_l(S_SEL, R1)
    c.movu_w(ind(R1), R1)
    c.call(entry_ptr_pc)
    c.movu_b(ind(R1), R2)                    # is_dir
    c.cmp(0, R2)
    c.beq("kb_open_file")
    # Push current (S_SEL, S_TOP) onto NAV_STACK before entering subdirectory
    c.mov_l(S_DEPTH, R5)
    c.movu_w(ind(R5), R2)
    c.cmp(MAX_NAV_DEPTH, R2)
    c.bgeu("kb_dir_push_done")
    c.mov_l(R2, R3)
    c.shll(2, R3)
    c.mov_l(NAV_STACK, R4)
    c.add(R3, R4)
    c.mov_l(S_SEL, R14)
    c.movu_w(ind(R14), R3)
    c.mov_w(R3, ind(R4))
    c.mov_l(S_TOP, R14)
    c.movu_w(ind(R14), R3)
    c.mov_w(R3, disp(R4, 2))
    c.label("kb_dir_push_done")
    c.add(1, R2)
    c.mov_w(R2, ind(R5))
    c.mov_l(CUR_PATH, R1)
    c.mov_l(TMP_PATH, R2)
    c.mov_l(256, R3)
    c.smovf()
    c.mov_l(S_SEL, R5)
    c.mov_w(0, ind(R5))
    c.mov_l(S_TOP, R5)
    c.mov_w(0, ind(R5))
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_DIR, ind(R5))
    c.bra("ok_redraw", wide=True)

    c.label("kb_open_file")
    c.mov_l(disp(R1, 4), R2)                 # size
    c.mov_l(S_VSIZE, R5)
    c.mov_l(R2, ind(R5))
    c.mov_l(disp(R1, 8), R2)                 # mtime
    c.mov_l(S_VMTIME, R5)
    c.mov_l(R2, ind(R5))
    c.mov_l(S_VOFF, R5)
    c.mov_l(0, R2)
    c.mov_l(R2, ind(R5))
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_VIEW, ind(R5))
    c.bra("ok_redraw", wide=True)

    c.label("kb_chk_menu")
    c.btst(2, R4)                            # [MENU] -> delete confirmation
    c.beq("ok_noop", wide=True)
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_DEL_CONFIRM, ind(R5))
    c.bra("ok_redraw", wide=True)

    # --- ST_VIEW ---
    c.label("kh_view")
    c.btst(2, R3)                            # [VFO] -> back to browser
    c.beq("kv_chk_menu")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_BROWSE, ind(R5))
    c.bra("ok_redraw", wide=True)

    c.label("kv_chk_menu")
    c.btst(2, R4)                            # [MENU] -> toggle HEX / TEXT
    c.beq("kv_chk_up")
    c.mov_l(S_VMODE, R5)
    c.movu_b(ind(R5), R2)
    c.mov_l(1, R3)
    c.sub(R2, R3)
    c.mov_b(R3, ind(R5))
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_VIEW, ind(R5))
    c.bra("ok_redraw", wide=True)

    c.label("kv_chk_up")
    c.btst(2, R1)                            # [UP]
    c.beq("kv_chk_down")
    c.mov_l(S_VMODE, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(VMODE_HEX, R2)
    c.bne("kv_up_txt")
    c.mov_l(VIEW_PAGE_HEX, R2)
    c.bra("kv_sub_off")
    c.label("kv_up_txt")
    c.mov_l(256, R2)
    c.bra("kv_sub_off")

    c.label("kv_chk_down")
    c.btst(0, R1)                            # [DOWN]
    c.beq("kv_chk_left")
    c.mov_l(S_VMODE, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(VMODE_HEX, R2)
    c.bne("kv_dn_txt")
    c.mov_l(VIEW_PAGE_HEX, R2)
    c.bra("kv_add_off")
    c.label("kv_dn_txt")
    c.mov_l(S_VNEXT, R5)
    c.movu_w(ind(R5), R2)
    c.cmp(0, R2)
    c.beq("ok_noop", wide=True)
    c.bra("kv_add_off")

    c.label("kv_chk_left")
    c.btst(1, R4)                            # [LEFT]
    c.beq("kv_chk_right")
    c.mov_l(S_VMODE, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(VMODE_HEX, R2)
    c.bne("kv_lt_txt")
    c.mov_l(VIEW_PAGE_HEX * 4, R2)
    c.bra("kv_sub_off")
    c.label("kv_lt_txt")
    c.mov_l(512, R2)

    c.label("kv_sub_off")
    c.mov_l(S_VOFF, R5)
    c.mov_l(ind(R5), R3)
    c.cmp(0, R3)
    c.beq("ok_noop", wide=True)
    c.cmp(R2, R3)
    c.bleu("kv_zero_off")
    c.sub(R2, R3)
    c.mov_l(R3, ind(R5))
    c.bra("kv_reload")
    c.label("kv_zero_off")
    c.mov_l(0, R3)
    c.mov_l(R3, ind(R5))
    c.bra("kv_reload")

    c.label("kv_chk_right")
    c.btst(1, R3)                            # [RIGHT]
    c.beq("ok_noop", wide=True)
    c.mov_l(S_VMODE, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(VMODE_HEX, R2)
    c.bne("kv_rt_txt")
    c.mov_l(VIEW_PAGE_HEX * 4, R2)
    c.bra("kv_add_off")
    c.label("kv_rt_txt")
    c.mov_l(512, R2)

    c.label("kv_add_off")
    c.mov_l(S_VOFF, R5)
    c.mov_l(ind(R5), R3)
    c.add(R2, R3)
    c.mov_l(S_VSIZE, R4)
    c.mov_l(ind(R4), R4)
    c.cmp(R4, R3)
    c.bltu("kv_add_ok")
    c.bra("ok_noop", wide=True)
    c.label("kv_add_ok")
    c.mov_l(R3, ind(R5))

    c.label("kv_reload")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_VIEW, ind(R5))
    c.bra("ok_redraw", wide=True)

    # --- ST_DEL_CONFIRM ---
    c.label("kh_del_confirm")
    c.btst(1, R1)                            # [ENT] -> execute delete
    c.beq("kdc_chk_vfo")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_DO_DELETE, ind(R5))
    c.bra("ok_redraw", wide=True)
    c.label("kdc_chk_vfo")
    c.btst(2, R3)                            # [VFO] -> cancel
    c.beq("ok_noop", wide=True)
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_BROWSE, ind(R5))
    c.bra("ok_redraw", wide=True)

    # --- ST_ERR ---
    c.label("kh_err")
    c.btst(1, R1)                            # [ENT] -> retry load_dir
    c.beq("ke_chk_vfo")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_DIR, ind(R5))
    c.bra("ok_redraw", wide=True)
    c.label("ke_chk_vfo")
    c.btst(2, R3)                            # [VFO] -> back to browse if file/del error, else exit
    c.beq("ok_noop", wide=True)
    c.mov_l(S_ERR_KIND, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(ERR_OPENFILE, R2)
    c.bgeu("ke_back_browse")
    c.bra("ok_exit")
    c.label("ke_back_browse")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_BROWSE, ind(R5))

    c.label("ok_redraw")
    c.mov_l(1, R1)
    c.rts()

    c.label("ok_exit")
    c.mov_l(2, R1)
    c.rts()

    c.label("ok_noop")
    c.mov_l(0, R1)
    c.rts()

    # =========================================================================
    # 9. ABI v1 Entry Point: on_exit(R1 = &HostApiTable, R2 = reason)
    # =========================================================================
    c.label("on_exit")
    off_on_exit = c.pc
    c.rts()

    c.finish()
    rx_code = bytes(buf[: c.pc])
    info = {
        "code_bytes": len(rx_code),
        "code_len": len(rx_code),
        "rodata_bytes": len(rodata),
        "bss_bytes": BSS_SIZE,
        "rodata_base": rodata_base,
        "bss_base": bss_base,
        "off_on_enter": off_on_enter,
        "off_on_key": off_on_key,
        "off_on_render": off_on_render,
        "off_on_exit": off_on_exit,
        "dec_pc": dec_pc,
        "size_r8_pc": size_r8_pc,
        "kb_compact_pc": kb_compact_pc,
        "mtime_pc": mtime_pc,
        "media_info_pc": media_info_pc,
        "entry_ptr_pc": entry_ptr_pc,
        "build_path_pc": build_path_pc,
        "parent_pc": parent_pc,
        "load_dir_pc": load_dir_pc,
        "load_view_pc": load_view_pc,
        "del_pc": del_pc,
    }
    return rx_code, rodata, info


def build_sd_files_app_with_info() -> tuple[bytes, dict[str, int]]:
    """Build ``SD_FILES.APP`` binary using two-pass linking, returning ``(blob, info)``."""
    p1_code, p1_ro, _ = _assemble(APP_LOAD_BASE + 0x1800, APP_LOAD_BASE + 0x1C00)
    rodata_base = APP_LOAD_BASE + _pad4(len(p1_code))
    bss_base = rodata_base + _pad4(len(p1_ro))

    rx_code, rodata, info = _assemble(rodata_base, bss_base)
    assert _pad4(len(rx_code)) == _pad4(len(p1_code)), (
        f"Two-pass code size drift: {len(p1_code)} -> {len(rx_code)}"
    )
    assert _pad4(len(rodata)) == _pad4(len(p1_ro))

    blob = pack_sd_app(
        title=APP_TITLE,
        rx_code=rx_code,
        rodata=rodata,
        bss_size=BSS_SIZE,
        off_on_enter=info["off_on_enter"],
        off_on_key=info["off_on_key"],
        off_on_render=info["off_on_render"],
        off_on_exit=info["off_on_exit"],
        required_caps=CAP_CORE_UI | CAP_FS_READ | CAP_FS_WRITE | CAP_FS_EXT,
        app_ver=APP_VER,
    )
    return blob, info


def build_sd_files_app() -> bytes:
    """Build and return the complete ``SD_FILES.APP`` binary (ABI v1.1)."""
    blob, _ = build_sd_files_app_with_info()
    return blob


def main() -> None:
    parser = argparse.ArgumentParser(description="Build SD_FILES.APP for ID-52E sd_loader")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=SD_APPS / "SD_FILES.APP",
        help="Output .APP path (default: %(default)s)",
    )
    args = parser.parse_args()
    blob, info = build_sd_files_app_with_info()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(blob)
    total_ram = _pad4(info["code_bytes"]) + _pad4(info["rodata_bytes"]) + info["bss_bytes"]
    print(
        f"Built {args.output}: {len(blob)} B "
        f"(code={info['code_bytes']} B, rodata={info['rodata_bytes']} B, "
        f"bss={info['bss_bytes']} B, total RAM={total_ram} B / 32768 B)"
    )


if __name__ == "__main__":
    main()
