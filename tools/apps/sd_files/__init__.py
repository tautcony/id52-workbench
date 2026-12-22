"""ID-52E SD Card File Manager App Hub module (supports v1.22 / v1.23 / v1.25 / v1.26 / v1.27).

Interactive microSD card file browser, HEX/TEXT file viewer, and file/empty-directory
deleter using native GRP_FS synchronous file APIs, requiring zero component4 NOR storage
and zero external assets.

Launch path on the radio:
    SET -> Others -> Information -> App Hub -> SD File Manager -> [ENT]

Controls:
    Browser:
      [UP/DOWN]    Move cursor
      [ENT/RIGHT]  Open directory or view file
      [LEFT]       Go to parent directory
      [MENU]       Delete selected file or empty directory (with confirmation)
      [VFO]        Exit to App Hub menu

    File Viewer:
      [UP/DOWN]    Previous / next page (88 B in HEX mode, screenful in TEXT mode)
      [LEFT/RIGHT] Fast jump (-/+ 4 pages in HEX mode, -/+ 256 B in TEXT mode)
      [MENU]       Toggle HEX / TEXT view mode
      [VFO]        Back to directory browser
"""

from __future__ import annotations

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
from tools.apps.storage_dump.font8x8 import build_font_blob

APP_VER = 0x00010000  # v1.0.0
CODE_RESERVE = 0x1800  # 6 KiB slot in component1 Code Pool

# Scratchpad layout (Zone 3: 0x5FD40..0x67D3F, 32 KiB)
CUR_PATH = hub.SCRATCHPAD_ADDR + 0x0000       # 256 B: current directory path ("C:\\...")
TMP_PATH = hub.SCRATCHPAD_ADDR + 0x0100       # 256 B: full path to selected item
FS_ATTR_BUF = hub.SCRATCHPAD_ADDR + 0x0200    # 64 B: zeroed 60 B grp_fs_attr_t
FS_DIRENT_BUF = hub.SCRATCHPAD_ADDR + 0x0240  # 64 B: 52 B grp_fs_dirent_t
FS_NAME_BUF = hub.SCRATCHPAD_ADDR + 0x0280    # 128 B: readdir name buffer (70 B)
LFN_BUF = hub.SCRATCHPAD_ADDR + 0x0300        # 128 B: pending LFN (dirent type == 3)
LINE_BUF = hub.SCRATCHPAD_ADDR + 0x0380       # 128 B: formatted ASCII line / swap temp
VIEW_BUF = hub.SCRATCHPAD_ADDR + 0x0400       # 256 B: file viewer read chunk
ENTRY_TABLE = hub.SCRATCHPAD_ADDR + 0x0500    # 192 * 76 B = 14,592 B (0x3900, ends 0x63B40)
LCD_BUF = hub.SCRATCHPAD_ADDR + 0x4000        # 0x63D40..0x67D3F (16 KiB; 320x16 RGB565 = 10,240 B)

MAX_ENTRIES = 192
ENTRY_STRIDE = 76        # +0: is_dir (u8), +1: name_len (u8), +2: pad (u16), +4: size (u32), +8: name (68 B)
ENTRY_NAME_MAX = 67      # max chars stored per entry name (excl. NUL)
DIRENT_NAME_CAP = 70     # 0x46: native GRP_FS dirent name buffer size

VISIBLE_ROWS = 11
LIST_Y0 = 36
LIST_ROW_H = 19
VIEW_PAGE_HEX = 88       # 11 lines * 8 bytes/line
VIEW_PAGE_TXT = 256      # max bytes read per TEXT screen

# State machine values
ST_IDLE = 0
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

# Zone 2 RAM state layout (48 bytes)
SF_STATE_SIZE = 48

# Colors (RGB565)
COL_BG = 0x1082       # dark slate
COL_HDR_BG = 0x1928   # navy header
COL_SUB_BG = 0x2104   # dark charcoal sub-header
COL_SEL_BG = 0x296B   # steel blue selection bar
COL_WHITE = 0xFFFF
COL_CYAN = 0x5EBF
COL_GREEN = 0x07E0
COL_YELLOW = 0xFFE0
COL_RED = 0xF800
COL_MUTED = 0xAD55


def _build_data_blob(data_va: int) -> tuple[bytes, dict[str, int]]:
    """Build DATA_POOL blob: trigger_sid (u16) + trigger_idx (u16) + strings + 8x8 font."""
    blob = bytearray(4)
    blob[0:4] = b"\xff\xff\xff\xff"
    sym: dict[str, int] = {
        "trigger_sid": data_va,
        "trigger_idx": data_va + 2,
    }

    def add_cstr(key: str, text: str) -> int:
        va = data_va + len(blob)
        blob.extend(text.encode("ascii") + b"\x00")
        sym[key] = va
        return va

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
    startup_next: int | None = None,
    lcd_cmp_next: int | None = None,
    lcd_draw_next: int | None = None,
    key_hook_next: int | None = None,
    on_activity_fns: list[int] | None = None,
) -> dict[str, int]:
    """Emit RX71M SD Card File Manager state machine, 8x16 terminal UI, and hooks."""
    p = profile
    if lcd_cmp_next is None:
        lcd_cmp_next = p.ss_lcd_cmp_target

    key_scan_base = p.g2048_key_ram + (0x4BE1F - 0x4BD67)
    key_scan_row1 = key_scan_base + 1
    key_prev_base = p.g2048_key_ram + (0x4BD73 - 0x4BD67)
    key_prev_row1 = key_prev_base + 1

    # RAM state addresses (48 bytes)
    S_STATE = ram_base + 0
    S_LAST = ram_base + 1
    S_SEQ = ram_base + 2
    S_DSEQ = ram_base + 3
    S_VMODE = ram_base + 4
    S_ERR_KIND = ram_base + 5
    S_COUNT = ram_base + 8
    S_SEL = ram_base + 10
    S_TOP = ram_base + 12
    S_VLEN = ram_base + 14
    S_VOFF = ram_base + 16
    S_VSIZE = ram_base + 20
    S_FD = ram_base + 24
    S_OUT = ram_base + 28
    S_RC = ram_base + 32
    S_PKEYS = ram_base + 36
    S_DIR_CNT = ram_base + 40
    S_VNEXT = ram_base + 42

    c = RxAsm(rx, code_off)

    # =========================================================================
    # 1. Low-level LCD strip helpers (320x16 RGB565)
    # =========================================================================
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
    c.mov_l(8, R9)                           # x = 8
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
    # 2. Formatting helpers: fmt_hex8, fmt_hex16, fmt_hex32, fmt_u32_dec, fmt_size_r8
    # =========================================================================
    c.label("fmt_hex8")
    hex8_pc = c.pc
    c.shll(24, R2)
    c.mov_l(2, R3)
    c.bra("fh_loop")

    c.label("fmt_hex16")
    hex16_pc = c.pc
    c.shll(16, R2)
    c.mov_l(4, R3)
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

    # fmt_u32_dec(R1 = dst, R2 = val) -> R1 = advanced dst (no NUL)
    c.label("fmt_u32_dec")
    dec_pc = c.pc
    c.pushm(R6, R8)
    c.sub(16, R0)                            # temp digit buffer on stack
    c.mov_l(0, R6)                           # digit count
    c.cmp(0, R2)
    c.bne("fd_loop")
    c.mov_l(ord("0"), R3)
    c.mov_b(R3, postinc(R1))
    c.bra("fd_done")
    c.label("fd_loop")
    c.mov_l(R2, R7)
    c.mov_l(10, R8)
    c.divu(R8, R2)                           # R2 = q = val / 10
    c.mov_l(R2, R3)
    c.mul(10, R3)
    c.sub(R3, R7)                            # R7 = rem = val - q * 10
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

    # fmt_size_r8(R1 = dst_8B, R2 = size_u32) -> writes 8 right-aligned chars ("   512 B" / "   16 KB" / "   16 MB")
    c.label("fmt_size_r8")
    size_r8_pc = c.pc
    c.pushm(R6, R9)
    c.mov_l(R1, R6)                          # dst
    c.sub(16, R0)                            # temp string on stack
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
    c.sub(R0, R1, R7)                        # R7 = len (1..8)
    c.mov_l(8, R8)
    c.sub(R7, R8)                            # R8 = leading spaces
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

    # =========================================================================
    # 3. Path helpers
    #    entry_ptr(R1 = index) -> R1 = ENTRY_TABLE + index * ENTRY_STRIDE
    #    build_selected_path() -> populates TMP_PATH with CUR_PATH + "\" + ENTRY[S_SEL].name
    #    go_parent_dir()       -> truncates CUR_PATH to parent; returns R1=1 if changed else 0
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
    c.mov_l(0, R8)                           # last char copied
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
    c.add(8, R1, R6)                         # R6 = &entry.name[0]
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
    c.mov_l(0, R7)                           # len
    c.label("gp_len")
    c.movu_b(idx(R7, R6), R1)
    c.cmp(0, R1)
    c.beq("gp_chk")
    c.add(1, R7)
    c.bra("gp_len")
    c.label("gp_chk")
    c.cmp(3, R7)
    c.bleu("gp_root")                        # already "C:\"
    c.sub(1, R7)                             # last char index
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
    c.add(1, R7)                             # keep trailing '\' for "C:\"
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

    # =========================================================================
    # 4. load_dir() -- enumerates CUR_PATH via GRP_FS opendir/readdir/closedir
    #    Handles LFN (type == 3), skips "." and "..", partitions dirs before files.
    # =========================================================================
    c.label("load_dir")
    load_dir_pc = c.pc
    c.pushm(R6, R12)
    c.call(p.ss_backlight)

    # Zero FS_ATTR_BUF (64 B) and LFN_BUF[0]
    c.mov_l(FS_ATTR_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(64, R3)
    c.sstr_b()
    c.mov_l(LFN_BUF, R14)
    c.mov_b(0, ind(R14))

    # opendir(CUR_PATH, &S_FD, FS_ATTR_BUF)
    c.mov_l(CUR_PATH, R1)
    c.mov_l(S_FD, R2)
    c.mov_l(FS_ATTR_BUF, R3)
    c.call(p.fn_fs_opendir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.mov_l(S_RC, R14)
    c.mov_l(R1, ind(R14))
    c.cmp(0, R1)
    c.beq("ld_open_ok")

    # Determine ERR_NO_SD vs ERR_OPENDIR
    c.mov_l(p.ram_sd_state, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.bne("ld_err_dir")
    c.mov_l(S_ERR_KIND, R14)
    c.mov_b(ERR_NO_SD, ind(R14))
    c.bra("ld_err_set", wide=True)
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
    c.mov_l(0, R7)                           # R7 = dir count (partition boundary)
    c.mov_l(0, R8)                           # R8 = dirent in_offset

    c.label("ld_read_loop")
    # Zero FS_DIRENT_BUF (64 B) and set name_ptr, name_len, in_offset
    c.mov_l(FS_DIRENT_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(64, R3)
    c.sstr_b()
    c.mov_l(FS_DIRENT_BUF, R9)
    c.mov_l(FS_NAME_BUF, R1)
    c.mov_l(R1, disp(R9, 0x08))
    c.mov_l(DIRENT_NAME_CAP, R1)
    c.mov_w(R1, disp(R9, 0x0C))
    c.mov_l(R8, disp(R9, 0x2C))              # in_offset
    c.mov_l(FS_NAME_BUF, R14)
    c.mov_b(0, ind(R14))

    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(FS_DIRENT_BUF, R2)
    c.call(p.fn_fs_readdir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.btst(31, R1)                           # negative => end of directory / error
    c.bne("ld_close", wide=True)

    # Advance offset for next iteration
    c.mov_l(FS_DIRENT_BUF, R9)
    c.mov_l(disp(R9, 0x30), R8)              # R8 = next_offset

    # NUL-terminate FS_NAME_BUF at min(name_len, DIRENT_NAME_CAP - 1)
    c.movu_w(disp(R9, 0x0C), R10)            # R10 = name_len
    c.cmp(DIRENT_NAME_CAP - 1, R10)
    c.bleu("ld_nlen_ok")
    c.mov_l(DIRENT_NAME_CAP - 1, R10)
    c.label("ld_nlen_ok")
    c.mov_l(FS_NAME_BUF, R1)
    c.mov_l(0, R2)
    c.mov_b(R2, idx(R10, R1))

    # Check dirent type (+0x0E): 3 = LFN, 2 = DIR, 1 = FILE
    c.movu_b(disp(R9, 0x0E), R11)
    c.cmp(3, R11)
    c.bne("ld_not_lfn")
    # Save LFN into LFN_BUF and continue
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
    # Unknown type: clear any pending LFN and skip
    c.mov_l(LFN_BUF, R14)
    c.mov_b(0, ind(R14))
    c.bra("ld_read_loop", wide=True)

    c.label("ld_valid_type")
    # Skip "." and ".." (check FS_NAME_BUF)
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

    # Choose source name: LFN_BUF if non-empty, else FS_NAME_BUF
    c.mov_l(LFN_BUF, R12)
    c.movu_b(ind(R12), R1)
    c.cmp(0, R1)
    c.bne("ld_use_lfn")
    c.mov_l(FS_NAME_BUF, R12)
    c.label("ld_use_lfn")

    # Populate ENTRY_TABLE[R6]
    c.mov_l(R6, R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R10)                         # R10 = &ENTRY_TABLE[R6]
    c.mov_l(0, R2)
    c.cmp(2, R11)
    c.bne("ld_is_file")
    c.mov_l(1, R2)
    c.label("ld_is_file")
    c.mov_b(R2, ind(R10))                    # +0: is_dir
    c.mov_l(0, R1)
    c.mov_w(R1, disp(R10, 2))                # +2: pad
    c.mov_l(FS_DIRENT_BUF, R9)
    c.mov_l(disp(R9, 0x14), R1)              # +4: file_size
    c.mov_l(R1, disp(R10, 4))

    # Copy name (up to ENTRY_NAME_MAX chars) into entry + 8
    c.add(8, R10, R1)                        # dst
    c.mov_l(0, R3)                           # copied len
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
    c.mov_b(R3, disp(R10, 1))                # +1: name_len

    # Clear pending LFN
    c.mov_l(LFN_BUF, R14)
    c.mov_b(0, ind(R14))

    # Partition dirs before files: if is_dir && R6 != R7, swap ENTRY[R6] <-> ENTRY[R7]
    c.cmp(2, R11)
    c.bne("ld_inc_cnt")
    c.cmp(R7, R6)
    c.beq("ld_inc_dir")
    c.mov_l(R7, R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R11)                         # R11 = &ENTRY[R7]
    # LINE_BUF <- ENTRY[R7]
    c.mov_l(LINE_BUF, R1)
    c.mov_l(R11, R2)
    c.mov_l(ENTRY_STRIDE, R3)
    c.smovf()
    # ENTRY[R7] <- ENTRY[R6]
    c.mov_l(R11, R1)
    c.mov_l(R10, R2)
    c.mov_l(ENTRY_STRIDE, R3)
    c.smovf()
    # ENTRY[R6] <- LINE_BUF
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
    c.call(p.fn_fs_closedir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)

    # Save counts & clamp S_SEL / S_TOP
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
    c.call(p.ss_backlight)
    c.mov_l(TMP_PATH, R1)
    c.mov_l(0, R2)                           # O_RDONLY
    c.mov_l(S_FD, R3)
    c.mov_l(0, R4)
    c.call(p.fn_fs_open_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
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
    c.mov_l(0, R3)                           # SEEK_SET
    c.mov_l(S_OUT, R4)
    c.call(p.fn_fs_lseek_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)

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
    c.call(p.fn_fs_read_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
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
    c.call(p.fn_fs_close)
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
    c.call(p.ss_backlight)
    c.call(build_path_pc)
    c.mov_l(S_SEL, R1)
    c.movu_w(ind(R1), R1)
    c.call(entry_ptr_pc)
    c.movu_b(ind(R1), R6)                    # is_dir
    c.mov_l(TMP_PATH, R1)
    c.mov_l(0, R2)
    c.cmp(0, R6)
    c.bne("dd_rmdir")
    c.call(p.fn_fs_unlink_submit)
    c.bra("dd_wait")
    c.label("dd_rmdir")
    c.call(p.fn_fs_rmdir_submit)
    c.label("dd_wait")
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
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
    # 7. render_ui() -- draws full 320x280 screen for current S_STATE
    # =========================================================================
    c.label("render_ui")
    render_pc = c.pc
    c.pushm(R6, R13)

    # Clear entire 320x280 screen with COL_BG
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
    c.cmp(ST_VIEW, R6)
    c.beq("ru_view", wide=True)
    c.cmp(ST_DEL_CONFIRM, R6)
    c.beq("ru_del_confirm", wide=True)
    c.cmp(ST_ERR, R6)
    c.beq("ru_err", wide=True)

    # -------------------------------------------------------------------------
    # 7a. Browser UI (ST_BROWSE)
    # -------------------------------------------------------------------------
    # Header (y=0): "SD:" + CUR_PATH (tail-truncated if > 34 chars)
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
    c.cmp(34, R8)
    c.bleu("rb_pfull")
    c.store_ascii(R1, R4, "...")
    c.mov_l(R8, R2)
    c.sub(31, R2)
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
    c.call(text_pc)

    # Sub-header (y=18): "<N> ITEMS   SEL <S>/<N>"
    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_COUNT, R14)
    c.movu_w(ind(R14), R7)                   # R7 = S_COUNT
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
    c.mov_l(18, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_SUB_BG, R4)
    c.call(text_pc)

    # Empty directory check
    c.cmp(0, R7)
    c.bne("rb_list")
    c.mov_l(sym["empty_dir"], R1)
    c.mov_l(LIST_Y0 + 38, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.bra("rb_footer", wide=True)

    # Render up to VISIBLE_ROWS entries starting at S_TOP
    c.label("rb_list")
    c.mov_l(0, R8)                           # row = 0..10
    c.label("rb_row_loop")
    c.mov_l(S_TOP, R14)
    c.movu_w(ind(R14), R9)
    c.add(R8, R9)                            # R9 = entry idx = S_TOP + row
    c.cmp(R7, R9)
    c.bltu("rb_row_has")
    c.bra("rb_footer", wide=True)
    c.label("rb_row_has")

    c.mov_l(R9, R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R10)                         # R10 = &ENTRY[R9]

    # Build 38-char line in LINE_BUF:
    #   [0..1]  "> " if R9 == S_SEL else "  "
    #   [2..29] name (max 27 chars) padded with spaces to col 30
    #   [30..37] "   <DIR>" or right-aligned size (8 chars)
    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_SEL, R14)
    c.movu_w(ind(R14), R11)                  # R11 = S_SEL
    c.cmp(R11, R9)
    c.bne("rb_unsel_pfx")
    c.store_ascii(R1, R4, "> ")
    c.bra("rb_name_cp")
    c.label("rb_unsel_pfx")
    c.store_ascii(R1, R4, "  ")

    c.label("rb_name_cp")
    c.add(8, R10, R12)                       # src = &entry.name[0]
    c.mov_l(0, R13)                          # col count (0..27)
    c.label("rb_nm_ch")
    c.cmp(27, R13)
    c.beq("rb_nm_pad")
    c.movu_b(postinc(R12), R4)
    c.cmp(0, R4)
    c.beq("rb_nm_pad")
    c.mov_b(R4, postinc(R1))
    c.add(1, R13)
    c.bra("rb_nm_ch")
    c.label("rb_nm_pad")
    c.mov_l(28, R2)                          # pad to col 30 (2 + 28)
    c.mov_l(ord(" "), R4)
    c.label("rb_pad_loop")
    c.cmp(R2, R13)
    c.bgeu("rb_size_col")
    c.mov_b(R4, postinc(R1))
    c.add(1, R13)
    c.bra("rb_pad_loop")

    c.label("rb_size_col")
    c.movu_b(ind(R10), R12)                  # R12 = is_dir
    c.cmp(0, R12)
    c.beq("rb_file_sz")
    c.store_ascii(R1, R4, "   <DIR>")
    c.bra("rb_row_nul")
    c.label("rb_file_sz")
    c.mov_l(disp(R10, 4), R2)                # file_size
    c.call(size_r8_pc)
    c.label("rb_row_nul")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))

    # Choose fg / bg colors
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
    c.call(text_pc)

    c.add(1, R8)
    c.cmp(VISIBLE_ROWS, R8)
    c.bgeu("rb_footer")
    c.bra("rb_row_loop", wide=True)

    c.label("rb_footer")
    c.mov_l(sym["hint_browse"], R1)
    c.mov_l(260, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)
    c.bra("ru_ret", wide=True)

    # -------------------------------------------------------------------------
    # 7b. File Viewer UI (ST_VIEW: HEX or TEXT)
    # -------------------------------------------------------------------------
    c.label("ru_view")
    # Header (y=0): "[HEX] " or "[TXT] " + filename
    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_VMODE, R14)
    c.movu_b(ind(R14), R7)                   # R7 = S_VMODE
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
    c.add(8, R1, R8)                         # R8 = &entry.name[0]
    c.pop(R1)
    c.mov_l(32, R9)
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
    c.call(text_pc)

    # Sub-header (y=18): "OFF XXXXXXXX  SIZE <dec> B"
    c.mov_l(LINE_BUF, R1)
    c.store_ascii(R1, R4, "OFF ")
    c.mov_l(S_VOFF, R14)
    c.mov_l(ind(R14), R2)
    c.call(hex32_pc)
    c.store_ascii(R1, R4, "  SIZE ")
    c.mov_l(S_VSIZE, R14)
    c.mov_l(ind(R14), R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " B")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(LINE_BUF, R1)
    c.mov_l(18, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_SUB_BG, R4)
    c.call(text_pc)

    # Empty file check
    c.mov_l(S_VLEN, R14)
    c.movu_w(ind(R14), R8)                   # R8 = S_VLEN
    c.cmp(0, R8)
    c.bne("rv_has_data")
    c.mov_l(sym["empty_file"], R1)
    c.mov_l(LIST_Y0 + 38, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.mov_l(S_VNEXT, R14)
    c.mov_w(0, ind(R14))
    c.bra("rv_footer", wide=True)

    c.label("rv_has_data")
    c.cmp(VMODE_HEX, R7)
    c.bne("rv_text_mode", wide=True)

    # --- HEX mode: 11 rows x 8 bytes ---
    c.mov_l(0, R9)                           # row = 0..10
    c.label("rvh_row")
    c.mov_l(R9, R10)
    c.shll(3, R10)                           # R10 = row * 8
    c.cmp(R8, R10)
    c.bltu("rvh_row_has")
    c.bra("rv_footer", wide=True)
    c.label("rvh_row_has")

    c.mov_l(LINE_BUF, R1)
    c.mov_l(S_VOFF, R14)
    c.mov_l(ind(R14), R2)
    c.add(R10, R2)
    c.call(hex16_pc)
    c.store_ascii(R1, R4, ": ")

    # 8 hex bytes
    c.mov_l(0, R11)                          # col = 0..7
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
    c.cmp(8, R11)
    c.bltu("rvh_hex")

    # 8 ASCII chars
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
    c.cmp(8, R11)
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
    c.call(text_pc)

    c.add(1, R9)
    c.cmp(VISIBLE_ROWS, R9)
    c.bgeu("rvh_end")
    c.bra("rvh_row", wide=True)
    c.label("rvh_end")
    c.bra("rv_footer", wide=True)

    # --- TEXT mode: up to 11 rows x 38 chars ---
    c.label("rv_text_mode")
    c.mov_l(0, R9)                           # row = 0..10
    c.mov_l(0, R10)                          # byte cursor in VIEW_BUF (0..R8)
    c.label("rvt_row")
    c.cmp(R8, R10)
    c.bltu("rvt_row_has")
    c.bra("rvt_done", wide=True)
    c.label("rvt_row_has")
    c.mov_l(LINE_BUF, R1)
    c.mov_l(0, R11)                          # col = 0..37
    c.label("rvt_ch")
    c.cmp(R8, R10)
    c.bgeu("rvt_eol")
    c.mov_l(VIEW_BUF, R14)
    c.movu_b(idx(R10, R14), R4)
    c.add(1, R10)
    c.cmp(0x0D, R4)                          # skip '\r'
    c.beq("rvt_ch")
    c.cmp(0x0A, R4)                          # '\n' ends line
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
    c.cmp(38, R11)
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
    c.call(text_pc)
    c.add(1, R9)
    c.cmp(VISIBLE_ROWS, R9)
    c.bgeu("rvt_done")
    c.bra("rvt_row", wide=True)
    c.label("rvt_done")
    c.mov_l(S_VNEXT, R14)
    c.mov_w(R10, ind(R14))

    c.label("rv_footer")
    c.mov_l(sym["hint_view"], R1)
    c.mov_l(260, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)
    c.bra("ru_ret", wide=True)

    # -------------------------------------------------------------------------
    # 7c. Delete Confirmation UI (ST_DEL_CONFIRM)
    # -------------------------------------------------------------------------
    c.label("ru_del_confirm")
    c.mov_l(S_SEL, R1)
    c.movu_w(ind(R1), R1)
    c.call(entry_ptr_pc)
    c.mov_l(R1, R7)                          # R7 = &ENTRY[S_SEL]
    c.movu_b(ind(R7), R8)                    # R8 = is_dir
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
    c.call(text_pc)

    c.add(8, R7, R1)
    c.mov_l(64, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)

    c.mov_l(CUR_PATH, R1)
    c.mov_l(92, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)

    c.cmp(0, R8)
    c.beq("rdc_foot")
    c.mov_l(sym["del_dir_note"], R1)
    c.mov_l(124, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)

    c.label("rdc_foot")
    c.mov_l(sym["hint_del"], R1)
    c.mov_l(260, R2)
    c.mov_l(COL_RED, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)
    c.bra("ru_ret", wide=True)

    # -------------------------------------------------------------------------
    # 7d. Error UI (ST_ERR)
    # -------------------------------------------------------------------------
    c.label("ru_err")
    c.mov_l(CUR_PATH, R1)
    c.mov_l(0, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)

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
    c.call(text_pc)

    # Show raw GRP_FS return code + SD state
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
    # 8. Keypad hook (chained via key_hook_next)
    # =========================================================================
    c.label("key_hook")
    key_hook_pc = c.pc
    c.hook(p.g2048_key_hook)
    c.mov_l(S_STATE, R6)
    c.movu_b(ind(R6), R14)
    c.cmp(ST_IDLE, R14)
    c.bne("kh_active", wide=True)

    # Check trigger: ram_screen == trigger_sid && ram_menu_idx == trigger_idx && ENT rising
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
    c.mov_l(key_scan_row1, R6)
    c.movu_b(ind(R6), R14)
    c.btst(1, R14)                           # ENT pressed?
    c.beq("kh_chain", wide=True)
    c.mov_l(key_prev_row1, R6)
    c.movu_b(ind(R6), R14)
    c.btst(1, R14)                           # rising edge?
    c.bne("kh_chain", wide=True)

    # Initialize CUR_PATH = "C:\" and enter ST_LOAD_DIR
    c.mov_l(CUR_PATH, R6)
    c.mov_b(ord("C"), ind(R6))
    c.mov_b(ord(":"), disp(R6, 1))
    c.mov_b(ord("\\"), disp(R6, 2))
    c.mov_b(0, disp(R6, 3))
    c.mov_l(S_SEL, R6)
    c.mov_w(0, ind(R6))
    c.mov_l(S_TOP, R6)
    c.mov_w(0, ind(R6))
    c.mov_l(S_VMODE, R6)
    c.mov_b(VMODE_HEX, ind(R6))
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

    # Compute rising edges:
    #   R4 = row0 rising (LEFT=bit 1, MENU=bit 2)
    #   R1 = row1 rising (DOWN=bit 0, ENT=bit 1, UP=bit 2)
    #   R3 = row2 rising (RIGHT=bit 1, VFO=bit 2)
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
    c.cmp(ST_VIEW, R5)
    c.beq("kh_view", wide=True)
    c.cmp(ST_DEL_CONFIRM, R5)
    c.beq("kh_del_confirm", wide=True)
    c.cmp(ST_ERR, R5)
    c.beq("kh_err", wide=True)
    c.bra("kh_done", wide=True)

    # --- ST_BROWSE key handling ---
    c.label("kh_browse")
    # [VFO] (row2 bit 2) -> exit to App Hub
    c.btst(2, R3)
    c.beq("kb_chk_left")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_IDLE, ind(R5))
    c.call(p.fn_89b03)
    c.bra("kh_done", wide=True)

    c.label("kb_chk_left")
    # [LEFT] (row0 bit 1) -> go to parent dir
    c.btst(1, R4)
    c.beq("kb_chk_up")
    c.call(parent_pc)
    c.cmp(0, R1)
    c.beq("kh_done", wide=True)
    c.mov_l(S_SEL, R5)
    c.mov_w(0, ind(R5))
    c.mov_l(S_TOP, R5)
    c.mov_w(0, ind(R5))
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_DIR, ind(R5))
    c.bra("kh_bump", wide=True)

    c.label("kb_chk_up")
    c.mov_l(S_COUNT, R5)
    c.movu_w(ind(R5), R2)
    c.cmp(0, R2)
    c.beq("kh_done", wide=True)              # empty dir: ignore UP/DOWN/ENT/RIGHT/MENU

    # [UP] (row1 bit 2)
    c.btst(2, R1)
    c.beq("kb_chk_down")
    c.mov_l(S_SEL, R5)
    c.movu_w(ind(R5), R2)
    c.cmp(0, R2)
    c.beq("kh_done", wide=True)
    c.sub(1, R2)
    c.mov_w(R2, ind(R5))
    c.mov_l(S_TOP, R5)
    c.movu_w(ind(R5), R3)
    c.cmp(R3, R2)
    c.bgeu("kb_up_done")
    c.mov_w(R2, ind(R5))
    c.label("kb_up_done")
    c.bra("kh_bump", wide=True)

    c.label("kb_chk_down")
    # [DOWN] (row1 bit 0)
    c.btst(0, R1)
    c.beq("kb_chk_open")
    c.mov_l(S_SEL, R5)
    c.movu_w(ind(R5), R3)
    c.add(1, R3)
    c.cmp(R2, R3)                            # R2 = S_COUNT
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

    c.label("kb_chk_open")
    # [ENT] (row1 bit 1) or [RIGHT] (row2 bit 1)
    c.btst(1, R1)
    c.bne("kb_do_open")
    c.btst(1, R3)
    c.beq("kb_chk_menu")
    c.label("kb_do_open")
    c.call(build_path_pc)
    c.mov_l(S_SEL, R1)
    c.movu_w(ind(R1), R1)
    c.call(entry_ptr_pc)
    c.movu_b(ind(R1), R2)                    # is_dir
    c.cmp(0, R2)
    c.beq("kb_open_file")
    # Open directory: copy TMP_PATH -> CUR_PATH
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
    c.bra("kh_bump", wide=True)

    c.label("kb_open_file")
    c.mov_l(disp(R1, 4), R2)                 # file_size
    c.mov_l(S_VSIZE, R5)
    c.mov_l(R2, ind(R5))
    c.mov_l(S_VOFF, R5)
    c.mov_l(0, R2)
    c.mov_l(R2, ind(R5))
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_VIEW, ind(R5))
    c.bra("kh_bump", wide=True)

    c.label("kb_chk_menu")
    # [MENU] (row0 bit 2) -> delete confirmation
    c.btst(2, R4)
    c.beq("kh_done", wide=True)
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_DEL_CONFIRM, ind(R5))
    c.bra("kh_bump", wide=True)

    # --- ST_VIEW key handling ---
    c.label("kh_view")
    # [VFO] -> back to browser
    c.btst(2, R3)
    c.beq("kv_chk_menu")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_BROWSE, ind(R5))
    c.bra("kh_bump", wide=True)

    c.label("kv_chk_menu")
    # [MENU] -> toggle HEX / TEXT mode
    c.btst(2, R4)
    c.beq("kv_chk_up")
    c.mov_l(S_VMODE, R5)
    c.movu_b(ind(R5), R2)
    c.mov_l(1, R3)
    c.sub(R2, R3)
    c.mov_b(R3, ind(R5))
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_VIEW, ind(R5))
    c.bra("kh_bump", wide=True)

    c.label("kv_chk_up")
    # [UP] (row1 bit 2) -> back 1 page
    c.btst(2, R1)
    c.beq("kv_chk_down")
    c.mov_l(S_VMODE, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(VMODE_HEX, R2)
    c.bne("kv_up_txt")
    c.mov_l(VIEW_PAGE_HEX, R2)
    c.bra("kv_sub_off")
    c.label("kv_up_txt")
    c.mov_l(128, R2)
    c.bra("kv_sub_off")

    c.label("kv_chk_down")
    # [DOWN] (row1 bit 0) -> forward 1 page
    c.btst(0, R1)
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
    c.beq("kh_done", wide=True)
    c.bra("kv_add_off")

    c.label("kv_chk_left")
    # [LEFT] (row0 bit 1) -> fast back (4 pages HEX = 352 B, or 256 B TXT)
    c.btst(1, R4)
    c.beq("kv_chk_right")
    c.mov_l(S_VMODE, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(VMODE_HEX, R2)
    c.bne("kv_lt_txt")
    c.mov_l(VIEW_PAGE_HEX * 4, R2)
    c.bra("kv_sub_off")
    c.label("kv_lt_txt")
    c.mov_l(VIEW_PAGE_TXT, R2)

    c.label("kv_sub_off")
    c.mov_l(S_VOFF, R5)
    c.mov_l(ind(R5), R3)
    c.cmp(0, R3)
    c.beq("kh_done", wide=True)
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
    # [RIGHT] (row2 bit 1) -> fast forward
    c.btst(1, R3)
    c.beq("kh_done", wide=True)
    c.mov_l(S_VMODE, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(VMODE_HEX, R2)
    c.bne("kv_rt_txt")
    c.mov_l(VIEW_PAGE_HEX * 4, R2)
    c.bra("kv_add_off")
    c.label("kv_rt_txt")
    c.mov_l(VIEW_PAGE_TXT, R2)

    c.label("kv_add_off")
    c.mov_l(S_VOFF, R5)
    c.mov_l(ind(R5), R3)
    c.add(R2, R3)
    c.mov_l(S_VSIZE, R4)
    c.mov_l(ind(R4), R4)
    c.cmp(R4, R3)
    c.bltu("kv_add_ok")
    c.bra("kh_done", wide=True)
    c.label("kv_add_ok")
    c.mov_l(R3, ind(R5))

    c.label("kv_reload")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_VIEW, ind(R5))
    c.bra("kh_bump", wide=True)

    # --- ST_DEL_CONFIRM key handling ---
    c.label("kh_del_confirm")
    c.btst(1, R1)                            # [ENT] -> execute delete
    c.beq("kdc_chk_vfo")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_DO_DELETE, ind(R5))
    c.bra("kh_bump", wide=True)
    c.label("kdc_chk_vfo")
    c.btst(2, R3)                            # [VFO] -> cancel
    c.beq("kh_done", wide=True)
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_BROWSE, ind(R5))
    c.bra("kh_bump", wide=True)

    # --- ST_ERR key handling ---
    c.label("kh_err")
    c.btst(1, R1)                            # [ENT] -> retry load_dir
    c.beq("ke_chk_vfo")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_LOAD_DIR, ind(R5))
    c.bra("kh_bump", wide=True)
    c.label("ke_chk_vfo")
    c.btst(2, R3)                            # [VFO] -> back to browse if file/del error, else exit
    c.beq("kh_done", wide=True)
    c.mov_l(S_ERR_KIND, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(ERR_OPENFILE, R2)
    c.bgeu("ke_back_browse")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_IDLE, ind(R5))
    c.call(p.fn_89b03)
    c.bra("kh_done", wide=True)
    c.label("ke_back_browse")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_BROWSE, ind(R5))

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
    # 9. LCD compare & draw hooks (chained cleanly)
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
    c.cmp(ST_LOAD_VIEW, R15)
    c.beq("lc_dirty")
    c.cmp(ST_DO_DELETE, R15)
    c.beq("lc_dirty")
    c.movu_b(disp(R14, 1), R5)               # S_LAST
    c.cmp(0, R5)
    c.beq("lc_dirty")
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

    # Execute pending synchronous GRP_FS work in LCD task context
    c.mov_l(S_STATE, R15)
    c.movu_b(ind(R15), R15)
    c.cmp(ST_DO_DELETE, R15)
    c.bne("ld_chk_dir")
    c.call(del_pc)
    c.mov_l(S_STATE, R15)
    c.movu_b(ind(R15), R15)
    c.label("ld_chk_dir")
    c.cmp(ST_LOAD_DIR, R15)
    c.bne("ld_chk_view")
    c.call(load_dir_pc)
    c.bra("ld_render")
    c.label("ld_chk_view")
    c.cmp(ST_LOAD_VIEW, R15)
    c.bne("ld_render")
    c.call(load_view_pc)

    c.label("ld_render")
    c.call(render_pc)
    c.mov_l(S_SEQ, R2)
    c.movu_b(ind(R2), R2)
    c.mov_l(S_DSEQ, R1)
    c.mov_b(R2, ind(R1))
    c.bra_a(p.fn_12b91b)

    # =========================================================================
    # 10. Startup state clear (48 bytes = 12 words at ram_base)
    # =========================================================================
    c.label("startup_clr")
    startup_pc = c.pc

    def _clear_state() -> None:
        c.mov_l(ram_base, R14)
        c.mov_l(0, R15)
        for off in range(0, SF_STATE_SIZE, 4):
            c.mov_l(R15, disp(R14, off))

    c.startup(p, startup_next, _clear_state)

    c.finish()
    code_size = c.pc - code_off
    if code_size > CODE_RESERVE:
        raise ValueError(f"sd_files code overflowed reserved slot: {code_size} B > {CODE_RESERVE} B")
    return {
        "code_bytes": code_size,
        "text_pc": text_pc,
        "dec_pc": dec_pc,
        "size_r8_pc": size_r8_pc,
        "entry_ptr_pc": entry_ptr_pc,
        "build_path_pc": build_path_pc,
        "parent_pc": parent_pc,
        "load_dir_pc": load_dir_pc,
        "load_view_pc": load_view_pc,
        "del_pc": del_pc,
        "render_pc": render_pc,
        "key_hook_pc": key_hook_pc,
        "lcd_cmp_pc": lcd_cmp_pc,
        "lcd_draw_pc": lcd_draw_pc,
        "startup_pc": startup_pc,
    }


def install_bundle(ctx: hub.BundleContext) -> None:
    """Install SD Card File Manager via App Hub: code in comp1 Code Pool, strings+font in Data Pool, 0 B NOR."""
    p = ctx.profile
    app_id = ctx.alloc_app_id()
    code_off = ctx.alloc_code(CODE_RESERVE, "sd_files")
    ram_addr = ctx.alloc_ram_state(SF_STATE_SIZE, "sd_files")

    probe_blob, _ = _build_data_blob(0)
    data_off = ctx.alloc_data(len(probe_blob), "sd_files", align=16)
    data_va = BASE + data_off
    data_blob, sym = _build_data_blob(data_va)
    assert len(data_blob) == len(probe_blob)
    ctx.comp1[data_off : data_off + len(data_blob)] = data_blob
    ctx.sd_files_sid_patch_off = data_off

    rx = bytearray(dat.word_swap(ctx.comp1))
    info = install(
        rx,
        code_off=code_off,
        data_va=data_va,
        sym=sym,
        ram_base=ram_addr,
        profile=p,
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
    ctx.comp1[:] = dat.word_swap(rx)

    ctx.register_app(
        hub.AppDescriptor(
            app_id=app_id,
            flags=hub.FLAG_USES_SCRATCHPAD,
            app_ver=APP_VER,
            slug="sd_files",
            code_start=BASE + code_off,
            code_size=info["code_bytes"],
            ram_state_addr=ram_addr,
            ram_state_size=SF_STATE_SIZE,
            fn_on_key=BASE + info["key_hook_pc"],
            fn_on_render=BASE + info["render_pc"],
        )
    )
    print(
        f"SD File Manager (App Hub): comp1 code={info['code_bytes']} B @ {BASE + code_off:#010x}, "
        f"data={len(data_blob)} B @ {data_va:#010x}, RAM state={SF_STATE_SIZE} B @ {ram_addr:#x}"
    )
