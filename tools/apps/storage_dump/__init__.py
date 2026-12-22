"""ID-52E Storage Dump App Hub module (supports v1.22 / v1.23 / v1.25 / v1.26 / v1.27).

Dumps all RX71M-accessible non-volatile storage regions to `C:\\ID-52\\Dump\\` on the
microSD card using native GRP_FS synchronous file APIs, requiring zero component4 NOR
storage and zero external assets.

Launch path on the radio:
    SET -> Others -> Information -> App Hub -> Start Dump -> [ENT]

Dumped files (default NVM mode: 9 files, ~36.81 MiB; optional NVM+RAM mode via [UP/DN]: 12 files, ~39.34 MiB):
    1. CODE_LO.BIN   (2 MiB)   0xFFC00000..0xFFDFFFFF  RX71M Code Flash lower half
    2. CODE_HI.BIN   (2 MiB)   0xFFE00000..0xFFFFFFFF  RX71M Code Flash upper half
    3. DATAFLSH.BIN  (64 KiB)  0x00100000..0x0010FFFF  RX71M Data Flash (sets DFLCTL=1)
    4. OPT_MEM.BIN   (64 B)    0x00120040..0x0012007F  RX71M Option-Setting Memory
    5. NOR_P0.BIN    (16 MiB)  0x05000000..0x05FFFFFF  IC27 Parallel NOR Page 0 (PG4=0)
    6. NOR_P1.BIN    (16 MiB)  0x05000000..0x05FFFFFF  IC27 Parallel NOR Page 1 (PG4=1, IRQ-safe + sync barrier)
    7. SPI_NOR.BIN   (512 KiB) IC20 EN25Q40B via SCIFA10 (with full pin release teardown)
    8. EEPROM.BIN    (256 KiB) IC31+IC32 via native eeprom_read
    9. DIAG.BIN      (192 B)   SPCC + NOR P0/P1 Autoselect ID + SPI JEDEC ID + Data Flash Blank Check bitmap
   10. RX_RAM.BIN    (512 KiB) 0x00000000..0x0007FFFF  RX71M internal SRAM (optional, direct write)
   11. ECCRAM.BIN    (32 KiB)  0x00FF8000..0x00FFFFFF  RX71M ECC RAM (optional)
   12. EXT_SRAM.BIN  (2 MiB)   0x07000000..0x071FFFFF  IC28 external SRAM (optional)
"""

from __future__ import annotations

from dataclasses import dataclass
from struct import pack

from tools._id52 import dat
from tools.apps import app_hub as hub
from tools.apps import fw_resolve
from tools.apps.rx_asm import (
    BASE,
    PSW,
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

APP_VER = 0x00010100  # v1.1.0
CODE_RESERVE = 0x1400  # 5 KiB slot in component1 Code Pool

# Scratchpad split (Zone 3: 0x5FD40..0x67D3F, 32 KiB)
COPY_BUF = hub.SCRATCHPAD_ADDR          # 0x5FD40..0x63D3F (16 KiB copy chunk buffer)
CHUNK_SIZE = 0x4000                     # 16 KiB per SD write
CHUNKS_PER_TICK = 16                    # 256 KiB per UI refresh (smooth progress & responsive cancel)
LCD_BUF = hub.SCRATCHPAD_ADDR + 0x4000  # 0x63D40..0x67D3F (16 KiB; 320x16 RGB565 = 10,240 B)

# Hardware registers (RX71M)
REG_MSTPCRC = 0x00080018    # bit 1 = SCIFA10 module stop; PRCR is at +998 (0x803FE)
REG_PORT1_PDR = 0x0008C001  # bit 6 = SPI CS# direction
REG_PORT1_PODR = 0x0008C021 # bit 6 = SPI CS# output
REG_PORTG_PDR = 0x0008C010  # bit 4 = YOBI1 (IC27 A23) direction
REG_PORTF_PODR = 0x0008C02F # bit 5 = green LED
REG_PORTG_PODR = 0x0008C030 # bit 4 = YOBI1 (IC27 A23: 0=Page 0, 1=Page 1)
REG_SCIFA10_SCR = 0x000D0044
REG_DFLCTL = 0x007FC090     # bit 0 = DFLEN (Data Flash read enable)
FACI_CMD_AREA = 0x007E0000  # RX71M FACI command issue area
FACI_BASE = 0x007FE010      # FASTAT (+0x00), FSADDR (+0x20), FEADDR (+0x24), FCURAME (+0x44), FSTATR (+0x70), FENTRYR (+0x74), FBCCNT (+0xC0), FBCSTAT (+0xC4)
FCU_FW_SRC = 0xFEFFF000
FCU_FW_DST = 0x007F8000
NOR_BASE = 0x05000000
SPCC_ADDR = 0x00120040      # RX71M SPCC (Big Endian byte 0: b7=RDPR b6=WRPR b5=SEPR b3=SPE b0=IDE, 0=active)
OSIS_ADDR = 0x00120050      # 16-byte RX71M OSIS ID (OPT_MEM.BIN offset 0x10..0x1F)

# Target read modes
MODE_MEM = 0
MODE_NOR_P1 = 1
MODE_SPI = 2
MODE_EEPROM = 3
MODE_DIRECT = 4             # write directly from src_addr + S_OFF (avoids COPY_BUF overlap for RX_RAM)
MODE_DIAG = 5               # generate 192-byte DIAG.BIN into COPY_BUF

DIAG_SIZE = 0xC0            # 192 B: header + SPCC + NOR P0/P1 ID + SPI JEDEC + 1024-bit Data Flash Blank Check
NVM_TARGET_COUNT = 9        # 8 non-volatile files + DIAG.BIN

FLAG_SET_DFLCTL = 1 << 0

# State machine values
ST_IDLE = 0
ST_CONFIRM = 1
ST_MKDIR = 2
ST_OPEN = 3
ST_COPY = 4
ST_DONE = 5
ST_ERROR = 6

# Error codes
ERR_NONE = 0
ERR_OPEN = 1
ERR_WRITE = 2
ERR_ABORT = 3

# Zone 2 RAM state layout (40 bytes)
SD_STATE_SIZE = 40

# Colors (RGB565)
COL_BG = 0x1082       # dark slate
COL_HDR_BG = 0x1928   # navy header
COL_WHITE = 0xFFFF
COL_CYAN = 0x5EBF
COL_GREEN = 0x07E0
COL_YELLOW = 0xFFE0
COL_RED = 0xF800
COL_GRAY = 0x3186
COL_MUTED = 0xAD55


@dataclass(frozen=True)
class DumpTarget:
    filename: str
    src_addr: int
    size: int
    mode: int
    flags: int = 0


DUMP_TARGETS: tuple[DumpTarget, ...] = (
    DumpTarget("CODE_LO.BIN", 0xFFC00000, 0x00200000, MODE_MEM),
    DumpTarget("CODE_HI.BIN", 0xFFE00000, 0x00200000, MODE_MEM),
    DumpTarget("DATAFLSH.BIN", 0x00100000, 0x00010000, MODE_MEM, FLAG_SET_DFLCTL),
    DumpTarget("OPT_MEM.BIN", 0x00120040, 0x00000040, MODE_MEM),
    DumpTarget("NOR_P0.BIN", 0x05000000, 0x01000000, MODE_MEM),
    DumpTarget("NOR_P1.BIN", 0x05000000, 0x01000000, MODE_NOR_P1),
    DumpTarget("SPI_NOR.BIN", 0x00000000, 0x00080000, MODE_SPI),
    DumpTarget("EEPROM.BIN", 0x00000000, 0x00040000, MODE_EEPROM),
    DumpTarget("DIAG.BIN", 0x00000000, DIAG_SIZE, MODE_DIAG),
    # Optional volatile RAM targets (enabled via [UP/DN] on confirm screen)
    DumpTarget("RX_RAM.BIN", 0x00000000, 0x00080000, MODE_DIRECT),
    DumpTarget("ECCRAM.BIN", 0x00FF8000, 0x00008000, MODE_MEM),
    DumpTarget("EXT_SRAM.BIN", 0x07000000, 0x00200000, MODE_MEM),
)
TOTAL_NVM_BYTES = sum(t.size for t in DUMP_TARGETS[:NVM_TARGET_COUNT])
TOTAL_DUMP_BYTES = sum(t.size for t in DUMP_TARGETS)
TARGET_REC_SIZE = 16


def _build_data_blob(data_va: int) -> tuple[bytes, dict[str, int]]:
    """Build DATA_POOL blob: trigger_sid + target table + strings + 8x8 font."""
    tbl_off = 4
    str_start = tbl_off + len(DUMP_TARGETS) * TARGET_REC_SIZE
    blob = bytearray(str_start)
    blob[0:4] = b"\xff\xff\x00\x00"
    sym: dict[str, int] = {
        "trigger_sid": data_va,
        "target_tbl": data_va + tbl_off,
    }

    def add_cstr(key: str, text: str) -> int:
        va = data_va + len(blob)
        blob.extend(text.encode("ascii") + b"\x00")
        sym[key] = va
        return va

    add_cstr("dir_root", "C:\\ID-52")
    add_cstr("dir_dump", "C:\\ID-52\\Dump")

    path_vas: list[int] = []
    for i, tgt in enumerate(DUMP_TARGETS):
        path_vas.append(add_cstr(f"path_{i}", f"C:\\ID-52\\Dump\\{tgt.filename}"))
        add_cstr(f"label_{i}", f"[{i + 1:02d}] {tgt.filename}")

    add_cstr("title", "ID-52 STORAGE DUMP v1.1")
    add_cstr("dest", "DIR: SD:/ID-52/Dump")
    add_cstr("mode_nvm", f"MODE: NVM ({NVM_TARGET_COUNT} FILES, {TOTAL_NVM_BYTES // 1024} KB)")
    add_cstr("mode_all", f"MODE: NVM+RAM ({len(DUMP_TARGETS)} FILES, {TOTAL_DUMP_BYTES // 1024} KB)")
    add_cstr("mode_hint", "[UP/DN] MODE   [MENU] OSIS")
    add_cstr("osis_mask", "OSIS: ** ** ** ** ** ** ** **")
    add_cstr("osis_hint", "      [MENU] SHOW/HIDE OSIS")
    add_cstr("confirm", "[ENT] START     [VFO] EXIT")
    add_cstr("running", "DUMPING...      [VFO] STOP")
    add_cstr("done", "ALL FILES SAVED TO SD!")
    add_cstr("err_open", "ERR: OPEN FAILED")
    add_cstr("err_write", "ERR: SD WRITE FAILED")
    add_cstr("err_abort", "STOPPED BY USER")
    add_cstr("exit_hint", "[ENT/VFO] EXIT  [MENU] OSIS")

    while len(blob) & 3:
        blob.append(0)
    sym["font"] = data_va + len(blob)
    blob.extend(build_font_blob())

    for i, tgt in enumerate(DUMP_TARGETS):
        rec_off = tbl_off + i * TARGET_REC_SIZE
        label_rel = sym[f"label_{i}"] - data_va
        blob[rec_off : rec_off + TARGET_REC_SIZE] = pack(
            ">IIIBBH",
            tgt.src_addr,
            tgt.size,
            path_vas[i],
            tgt.mode,
            tgt.flags,
            label_rel,
        )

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
    """Emit RX71M storage dumper state machine, 8x16 terminal UI, and hooks."""
    p = profile
    if lcd_cmp_next is None:
        lcd_cmp_next = p.ss_lcd_cmp_target

    key_scan_base = p.g2048_key_ram + (0x4BE1F - 0x4BD67)
    key_scan_row1 = key_scan_base + 1
    key_prev_base = p.g2048_key_ram + (0x4BD73 - 0x4BD67)
    key_prev_row1 = key_prev_base + 1

    # RAM state addresses
    S_STATE = ram_base + 0
    S_LAST = ram_base + 1
    S_SEQ = ram_base + 2
    S_DSEQ = ram_base + 3
    S_FIDX = ram_base + 4
    S_ERR = ram_base + 5
    S_ABORT = ram_base + 6
    S_SPI = ram_base + 7
    S_FD = ram_base + 8
    S_OFF = ram_base + 12
    S_DONE = ram_base + 16
    S_PKEYS = ram_base + 20
    S_OUT = ram_base + 24
    S_MK_RC = ram_base + 28
    S_OP_RC = ram_base + 32
    S_RAM_ON = ram_base + 36
    S_OSIS_SHOW = ram_base + 37

    c = RxAsm(rx, code_off)

    # =========================================================================
    # 1. blit_strip(R1 = y) -- blits 320x16 RGB565 from LCD_BUF to (0, y)
    # =========================================================================
    c.label("blit_strip")
    blit_pc = c.pc
    c.sub(4, R0)                             # Point {u16 x, u16 y}
    c.mov_l(0, R2)
    c.mov_w(R2, ind(R0))
    c.mov_w(R1, disp(R0, 2))
    c.mov_l(16, R1)                          # h = 16
    c.mov_l(320, R2)                         # w = 320
    c.mov_l(R0, R3)
    c.mov_l(LCD_BUF, R4)
    c.call(p.fn_11023d)
    c.add(4, R0)
    c.rts()

    # =========================================================================
    # 2. fill_strip(R1 = rgb565) -- fills 320x16 LCD_BUF with R1 via SSTR.W
    # =========================================================================
    c.label("fill_strip")
    fill_pc = c.pc
    c.mov_l(R1, R2)
    c.mov_l(LCD_BUF, R1)
    c.mov_l(320 * 16, R3)
    c.sstr_w()
    c.rts()

    # =========================================================================
    # 3. draw_text(R1 = cstr, R2 = y, R3 = fg_rgb565, R4 = bg_rgb565)
    #    Renders 8x16 crisp monospace ASCII line into LCD_BUF and blits at y.
    # =========================================================================
    c.label("draw_text")
    text_pc = c.pc
    c.pushm(R6, R13)
    c.mov_l(R1, R6)                          # cstr
    c.mov_l(R2, R7)                          # y
    c.mov_l(R3, R8)                          # fg
    c.mov_l(R4, R1)                          # bg
    c.call(fill_pc)
    c.mov_l(8, R9)                           # x = 8
    c.label("dt_ch")
    c.movu_b(postinc(R6), R10)
    c.cmp(0, R10)
    c.beq("dt_blit", wide=True)
    c.mov_l(312, R1)                         # right margin
    c.cmp(R1, R9)
    c.beq("dt_blit", wide=True)
    c.cmp(0x20, R10)
    c.bltu("dt_sp")
    c.cmp(0x80, R10)
    c.bltu("dt_ok")
    c.label("dt_sp")
    c.mov_l(0x20, R10)                       # ' '
    c.label("dt_ok")
    c.sub(0x20, R10)
    c.shll(3, R10)
    c.mov_l(sym["font"], R1)
    c.add(R1, R10)                           # R10 = font + (ch - 0x20) * 8
    c.mov_l(0, R11)                          # row = 0
    c.label("dt_row")
    c.movu_b(idx(R11, R10), R5)              # R5 = glyph[row]
    # dst = LCD_BUF + (row * 2 * 320 + x) * 2 = LCD_BUF + row * 1280 + x * 2
    c.mov_l(R11, R1)
    c.mul(1280, R1)
    c.mov_l(LCD_BUF, R2)
    c.add(R2, R1)
    c.mov_l(R9, R2)
    c.shll(1, R2)
    c.add(R2, R1)
    c.mov_l(0, R12)                          # col = 0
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
    c.add(8, R9)                             # x += 8
    c.bra("dt_ch", wide=True)
    c.label("dt_blit")
    c.mov_l(R7, R1)                          # y
    c.call(blit_pc)
    c.popm(R6, R13)
    c.rts()

    # =========================================================================
    # 4. draw_bar(R1 = fill_px 0..304, R2 = y)
    # =========================================================================
    c.label("draw_bar")
    bar_pc = c.pc
    c.pushm(R6, R9)
    c.mov_l(R1, R6)                          # fill_px
    c.mov_l(R2, R7)                          # y
    c.mov_l(COL_BG, R1)
    c.call(fill_pc)
    c.mov_l(2, R8)                           # row = 2
    c.label("db_row")
    c.mov_l(R8, R1)
    c.mul(640, R1)
    c.mov_l(LCD_BUF + 16, R2)
    c.add(R2, R1)
    c.mov_l(0, R9)                           # px = 0
    c.label("db_px")
    c.cmp(R6, R9)                            # px < fill_px?
    c.bgeu("db_gray")
    c.mov_l(COL_GREEN, R2)
    c.bra("db_put")
    c.label("db_gray")
    c.mov_l(COL_GRAY, R2)
    c.label("db_put")
    c.mov_w(R2, postinc(R1))
    c.add(1, R9)
    c.mov_l(304, R2)
    c.cmp(R2, R9)
    c.bltu("db_px")
    c.add(1, R8)
    c.cmp(14, R8)
    c.bltu("db_row")
    c.mov_l(R7, R1)
    c.call(blit_pc)
    c.popm(R6, R9)
    c.rts()

    # =========================================================================
    # 4b. fmt_hex8 / fmt_hex32(R1 = dst, R2 = val) -> R1 = advanced dst
    # =========================================================================
    c.label("fmt_hex8")
    hex8_pc = c.pc
    c.shll(24, R2)
    c.mov_l(2, R3)                           # 2 nibbles
    c.bra("fh_loop")
    c.label("fmt_hex32")
    hex32_pc = c.pc
    c.mov_l(8, R3)                           # 8 nibbles
    c.label("fh_loop")
    c.mov_l(R2, R4)
    c.shlr(28, R4)
    c.cmp(10, R4)
    c.bltu("fh_dig")
    c.add(7, R4)                             # 'A' - '0' - 10
    c.label("fh_dig")
    c.add(ord("0"), R4)
    c.mov_b(R4, postinc(R1))
    c.shll(4, R2)
    c.sub(1, R3)
    c.bne("fh_loop")
    c.rts()

    # =========================================================================
    # 4c. draw_osis() -- renders RX71M SPCC protection state + 16-byte OSIS ID
    #       y=0xD4: "SPCC: 1E  RD WR SE ID"  (or "SPCC: FF  UNLOCKED")
    #       y=0xE8: "OSIS: ** ** ** ** ** ** ** **" (or plaintext when S_OSIS_SHOW=1)
    #       y=0xFC: "      [MENU] SHOW/HIDE OSIS"  (or bytes 8..15 when S_OSIS_SHOW=1)
    # =========================================================================
    c.label("draw_osis")
    osis_pc = c.pc
    c.pushm(R6, R9)
    # Line 0 (y=0xD4): SPCC byte 0 (0x00120040) + active-low protection flags
    c.mov_l(SPCC_ADDR, R6)
    c.movu_b(ind(R6), R6)
    c.mov_l(COPY_BUF, R1)
    c.store_ascii(R1, R4, "SPCC: ")
    c.mov_l(R6, R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, " ")
    c.cmp(0xFF, R6)
    c.bne("sp_locked")
    c.store_ascii(R1, R4, " UNLOCKED")
    c.mov_l(COL_GREEN, R3)
    c.bra("sp_draw", wide=True)
    c.label("sp_locked")
    c.btst(7, R6)                            # RDPR=0 -> active
    c.bne("sp_no_rd")
    c.store_ascii(R1, R4, " RD")
    c.label("sp_no_rd")
    c.btst(6, R6)                            # WRPR=0 -> active
    c.bne("sp_no_wr")
    c.store_ascii(R1, R4, " WR")
    c.label("sp_no_wr")
    c.btst(5, R6)                            # SEPR=0 -> active
    c.bne("sp_no_se")
    c.store_ascii(R1, R4, " SE")
    c.label("sp_no_se")
    c.btst(3, R6)                            # SPE=0 -> disabled
    c.bne("sp_no_spe")
    c.store_ascii(R1, R4, " NO-SP")
    c.label("sp_no_spe")
    c.btst(0, R6)                            # IDE=0 -> active
    c.bne("sp_no_id")
    c.store_ascii(R1, R4, " ID")
    c.label("sp_no_id")
    c.mov_l(COL_YELLOW, R3)
    c.label("sp_draw")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(COPY_BUF, R1)
    c.mov_l(0xD4, R2)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)

    # Lines 1..2 (y=0xE8, 0xFC): masked by default for safe photos; [MENU] reveals plaintext
    c.mov_l(S_OSIS_SHOW, R6)
    c.movu_b(ind(R6), R6)
    c.cmp(0, R6)
    c.bne("do_plain")
    c.mov_l(sym["osis_mask"], R1)
    c.mov_l(0xE8, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.mov_l(sym["osis_hint"], R1)
    c.mov_l(0xFC, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.bra("do_ret", wide=True)

    c.label("do_plain")
    c.mov_l(OSIS_ADDR, R6)
    c.mov_l(0xE8, R7)                        # y = 0xE8 (232)
    c.label("do_line")
    c.mov_l(COPY_BUF, R1)
    c.cmp(0xE8, R7)
    c.bne("do_spaces")
    c.store_ascii(R1, R4, "OSIS: ")
    c.bra("do_bytes")
    c.label("do_spaces")
    c.mov_l(6, R8)
    c.mov_l(ord(" "), R4)
    c.label("do_sp_loop")
    c.mov_b(R4, postinc(R1))
    c.sub(1, R8)
    c.bne("do_sp_loop")
    c.label("do_bytes")
    c.mov_l(8, R8)                           # 8 bytes per line
    c.label("do_byte_loop")
    c.movu_b(postinc(R6), R2)
    c.call(hex8_pc)
    c.sub(1, R8)
    c.beq("do_eol")
    c.store_ascii(R1, R4, " ")
    c.bra("do_byte_loop")
    c.label("do_eol")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(COPY_BUF, R1)
    c.mov_l(R7, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.add(20, R7)                            # 0xE8 -> 0xFC
    c.cmp(0xFC, R7)
    c.beq("do_line", wide=True)
    c.label("do_ret")
    c.popm(R6, R9)
    c.rts()

    # =========================================================================
    # 5. render_ui() -- draws full 320x280 Storage Dump v1.1 status screen
    # =========================================================================
    c.label("render_ui")
    render_pc = c.pc
    c.pushm(R6, R9)
    c.mov_l(COL_BG, R1)
    c.call(fill_pc)
    c.mov_l(0, R6)                           # y = 0
    c.label("ru_clr")
    c.mov_l(R6, R1)
    c.call(blit_pc)
    c.add(16, R6)
    c.mov_l(272, R1)
    c.cmp(R1, R6)
    c.bltu("ru_clr")
    c.mov_l(264, R1)
    c.call(blit_pc)

    # Header & static info
    c.mov_l(sym["title"], R1)
    c.mov_l(0x0C, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.call(text_pc)
    c.mov_l(sym["dest"], R1)
    c.mov_l(0x26, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)

    # Mode line (y=0x3C): yellow in ST_CONFIRM, muted otherwise
    c.mov_l(S_STATE, R6)
    c.movu_b(ind(R6), R6)                    # R6 = S_STATE
    c.mov_l(S_RAM_ON, R1)
    c.movu_b(ind(R1), R1)
    c.cmp(0, R1)
    c.bne("ru_mode_all")
    c.mov_l(sym["mode_nvm"], R1)
    c.bra("ru_mode_col")
    c.label("ru_mode_all")
    c.mov_l(sym["mode_all"], R1)
    c.label("ru_mode_col")
    c.cmp(ST_CONFIRM, R6)
    c.beq("ru_mode_hi")
    c.mov_l(COL_MUTED, R3)
    c.bra("ru_mode_draw")
    c.label("ru_mode_hi")
    c.mov_l(COL_YELLOW, R3)
    c.label("ru_mode_draw")
    c.mov_l(0x3C, R2)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.call(osis_pc)

    # Branch on S_STATE (skip progress bar on ST_ERROR so hex diagnostics fit cleanly)
    c.cmp(ST_ERROR, R6)
    c.beq("ru_error", wide=True)

    # Progress bar: fill_px = (DONE_BYTES >> 10) * 304 / (TOTAL_BYTES >> 10)
    c.mov_l(S_DONE, R1)
    c.mov_l(ind(R1), R1)
    c.shlr(10, R1)                           # R1 = DONE_KB
    c.mov_l(304, R2)
    c.mul(R2, R1)
    c.mov_l(S_RAM_ON, R3)
    c.movu_b(ind(R3), R3)
    c.cmp(0, R3)
    c.bne("ru_tot_all")
    c.mov_l(TOTAL_NVM_BYTES >> 10, R2)
    c.bra("ru_div")
    c.label("ru_tot_all")
    c.mov_l(TOTAL_DUMP_BYTES >> 10, R2)
    c.label("ru_div")
    c.divu(R2, R1)
    c.mov_l(304, R2)
    c.cmp(R2, R1)
    c.bleu("ru_bar_ok")
    c.mov_l(R2, R1)
    c.label("ru_bar_ok")
    c.mov_l(0x88, R2)                        # y = 136
    c.call(bar_pc)

    c.cmp(ST_CONFIRM, R6)
    c.beq("ru_confirm", wide=True)
    c.cmp(ST_DONE, R6)
    c.beq("ru_done", wide=True)

    # Running (2, 3, 4)
    c.mov_l(S_FIDX, R1)
    c.movu_b(ind(R1), R1)
    c.cmp(len(DUMP_TARGETS), R1)
    c.bgeu("ru_run_hint")
    c.shll(4, R1)
    c.mov_l(sym["target_tbl"], R2)
    c.add(R2, R1)
    c.movu_w(disp(R1, 14), R1)               # label_rel
    c.mov_l(data_va, R2)
    c.add(R2, R1)                            # label_va = data_va + 14[R1]
    c.mov_l(0x6C, R2)
    c.mov_l(COL_YELLOW, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.label("ru_run_hint")
    c.mov_l(sym["running"], R1)
    c.mov_l(0xB4, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.bra("ru_ret", wide=True)

    c.label("ru_confirm")
    c.mov_l(sym["mode_hint"], R1)
    c.mov_l(0x52, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.mov_l(sym["confirm"], R1)
    c.mov_l(0xB4, R2)
    c.mov_l(COL_GREEN, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.bra("ru_ret", wide=True)

    c.label("ru_done")
    c.mov_l(sym["done"], R1)
    c.mov_l(0x6C, R2)
    c.mov_l(COL_GREEN, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.mov_l(sym["exit_hint"], R1)
    c.mov_l(0xB4, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.bra("ru_ret", wide=True)

    c.label("ru_error")
    c.mov_l(S_ERR, R1)
    c.movu_b(ind(R1), R7)                    # R7 = S_ERR
    c.cmp(ERR_OPEN, R7)
    c.beq("ru_e1")
    c.cmp(ERR_WRITE, R7)
    c.beq("ru_e2")
    c.mov_l(sym["err_abort"], R1)
    c.bra("ru_eshow")
    c.label("ru_e1")
    c.mov_l(sym["err_open"], R1)
    c.bra("ru_eshow")
    c.label("ru_e2")
    c.mov_l(sym["err_write"], R1)
    c.label("ru_eshow")
    c.mov_l(0x6C, R2)
    c.mov_l(COL_RED, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    # Show raw GRP_FS hex diagnostics for ERR_OPEN / ERR_WRITE
    c.cmp(ERR_ABORT, R7)
    c.beq("ru_ehint", wide=True)
    # Line 1 (y=0x84): "MK=XXXXXXXX OP=XXXXXXXX"
    c.mov_l(COPY_BUF, R1)
    c.store_ascii(R1, R4, "MK=")
    c.mov_l(S_MK_RC, R14)
    c.mov_l(ind(R14), R2)
    c.call(hex32_pc)
    c.store_ascii(R1, R4, " OP=")
    c.mov_l(S_OP_RC, R14)
    c.mov_l(ind(R14), R2)
    c.call(hex32_pc)
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(COPY_BUF, R1)
    c.mov_l(0x84, R2)
    c.mov_l(COL_YELLOW, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    # Line 2 (y=0x98): "SD=XX F=XX"
    c.mov_l(COPY_BUF, R1)
    c.store_ascii(R1, R4, "SD=")
    c.mov_l(p.ram_sd_state, R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, " F=")
    c.mov_l(S_FIDX, R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(COPY_BUF, R1)
    c.mov_l(0x98, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)
    c.label("ru_ehint")
    c.mov_l(sym["exit_hint"], R1)
    c.mov_l(0xB4, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_BG, R4)
    c.call(text_pc)

    c.label("ru_ret")
    c.popm(R6, R9)
    c.rts()

    # =========================================================================
    # 6. spi_teardown() -- exact SCIFA10 & pin release sequence from stock fw
    # =========================================================================
    c.label("spi_teardown")
    spi_td_pc = c.pc
    c.pushm(R6, R9)
    c.mov_l(REG_MSTPCRC, R14)
    c.mov_w(0xA50B, disp(R14, 998))          # PRCR unlock
    c.bset(1, ind(R14))                      # stop SCIFA10
    c.mov_w(0xA500, disp(R14, 998))          # PRCR lock
    c.mov_l(REG_PORT1_PDR, R14)
    c.bclr(6, ind(R14))
    c.mov_l(0x803, R7)
    c.mov_l(0x806, R8)
    c.mov_l(0x807, R9)
    c.mov_l(0, R6)
    for reg in (R7, R8, R9):
        c.mov_l(reg, R1)
        c.mov_l(R6, R2)
        c.call(p.fn_spi_pin_a)
    for mode_val in (6, 3):
        c.mov_l(mode_val, R6)
        for reg in (R7, R8, R9):
            c.mov_l(reg, R1)
            c.mov_l(R6, R2)
            c.call(p.fn_spi_pin_b)
    c.mov_l(S_SPI, R14)
    c.mov_b(0, ind(R14))
    c.popm(R6, R9)
    c.rts()

    # =========================================================================
    # 6b. probe_nor_id(R1 = dst_8B, R2 = pg4_flag)
    #     IRQ-masked CFI/Autoselect (0xAA/0x55/0x90) -> 4 x u16 -> 0xF0 Reset
    # =========================================================================
    c.label("probe_nor_id")
    nor_id_pc = c.pc
    c.pushm(R6, R7)
    c.mvfc(PSW, R7)
    c.clrpsw("I")
    c.mov_l(REG_PORTG_PDR, R14)
    c.bset(4, ind(R14))
    c.mov_l(REG_PORTG_PODR, R14)
    c.cmp(0, R2)
    c.beq("pni_p0")
    c.bset(4, ind(R14))                      # Page 1
    c.bra("pni_sync")
    c.label("pni_p0")
    c.bclr(4, ind(R14))                      # Page 0
    c.label("pni_sync")
    c.movu_b(ind(R14), R3)                   # PG4 sync barrier
    c.nop(2)
    c.mov_l(NOR_BASE, R6)
    c.mov_l(0xAA, R3)
    c.mov_l(NOR_BASE + 0xAAA, R4)
    c.mov_w(R3, ind(R4))                     # [0x555*2] = 0x00AA
    c.mov_l(0x55, R3)
    c.mov_l(NOR_BASE + 0x554, R4)
    c.mov_w(R3, ind(R4))                     # [0x2AA*2] = 0x0055
    c.mov_l(0x90, R3)
    c.mov_l(NOR_BASE + 0xAAA, R4)
    c.mov_w(R3, ind(R4))                     # [0x555*2] = 0x0090
    for off in (0x0000, 0x0002, 0x001C, 0x001E):
        c.movu_w(disp(R6, off), R3)
        c.mov_w(R3, postinc(R1))
    c.mov_l(0xF0, R3)
    c.mov_w(R3, ind(R6))                     # 0x00F0 Read Array Reset
    c.movu_w(ind(R6), R3)
    c.nop(2)
    c.bclr(4, ind(R14))                      # Restore PG4=0 + sync barrier
    c.movu_b(ind(R14), R3)
    c.nop(2)
    c.mvtc(R7, PSW)
    c.popm(R6, R7)
    c.rts()

    # =========================================================================
    # 6c. probe_spi_jedec(R1 = dst_4B)
    #     Reads 3-byte JEDEC ID (0x9F) from IC20 via SCIFA10 + 1-byte status.
    #     Every FSR wait has a bounded timeout (0x4000) so it can never hang.
    # =========================================================================
    c.label("probe_spi_jedec")
    spi_id_pc = c.pc
    c.pushm(R6, R10)
    c.mov_l(R1, R6)                          # dst
    c.call(p.fn_spi_init)
    c.call(p.fn_spi_reset)
    c.mov_l(REG_PORT1_PODR, R14)
    c.mov_l(REG_SCIFA10_SCR, R7)
    c.mov_l(0, R8)                           # status (0=ok, 1=timeout)
    c.bclr(6, ind(R14))                      # CS# low
    c.mov_l(0x21, R3)
    c.mov_w(R3, ind(R7))                     # SCR = 0x0021 (TE=1)
    c.mov_l(0x9F, R3)
    c.mov_b(R3, disp(R7, 2))                 # FTDR = 0x9F
    c.mov_l(0x4000, R9)                      # timeout counter
    c.label("psj_txw")
    c.movu_w(disp(R7, 4), R3)                # FSR
    c.btst(6, R3)                            # TEND
    c.bne("psj_txok")
    c.sub(1, R9)
    c.cmp(0, R9)
    c.bne("psj_txw")
    c.mov_l(1, R8)                           # status = 1 (timeout)
    c.bra("psj_done", wide=True)
    c.label("psj_txok")
    c.mov_l(0, R3)
    c.mov_w(R3, disp(R7, 4))                 # FSR = 0
    c.mov_l(0x11, R3)
    c.mov_w(R3, ind(R7))                     # SCR = 0x0011 (RE=1)
    c.mov_l(3, R10)                          # 3 bytes
    c.label("psj_rxloop")
    c.mov_l(0x4000, R9)
    c.label("psj_rxw")
    c.movu_w(disp(R7, 4), R3)                # FSR
    c.btst(1, R3)                            # RDF
    c.bne("psj_rxok")
    c.sub(1, R9)
    c.cmp(0, R9)
    c.bne("psj_rxw")
    c.mov_l(1, R8)
    c.bra("psj_done", wide=True)
    c.label("psj_rxok")
    c.movu_b(disp(R7, 6), R3)                # FRDR
    c.mov_b(R3, postinc(R6))
    c.mov_l(0, R3)
    c.mov_w(R3, disp(R7, 4))                 # FSR = 0
    c.sub(1, R10)
    c.bne("psj_rxloop")
    c.label("psj_done")
    c.mov_l(0, R3)
    c.mov_w(R3, ind(R7))                     # SCR = 0
    c.mov_w(R3, disp(R7, 4))                 # FSR = 0
    c.bset(6, ind(R14))                      # CS# high
    c.mov_b(R8, ind(R6))                     # dst[3] = status
    c.call(spi_td_pc)
    c.popm(R6, R10)
    c.rts()

    # =========================================================================
    # 6d. probe_df_blank(R1 = dst_bitmap_128B) -> R1 = rc, R2 = nonblank_cnt
    #     Runs RX71M FACI Blank Check (0x71/0xD0) across all 1024 x 64 B blocks
    #     of Data Flash (0x00100000..0x0010FFFF). Every wait is timeout-bounded.
    # =========================================================================
    c.label("probe_df_blank")
    df_bc_pc = c.pc
    c.pushm(R6, R11)
    c.mov_l(R1, R9)                          # bitmap base (128 B, pre-zeroed)
    c.mov_l(FACI_BASE, R7)
    c.mov_l(FACI_CMD_AREA, R10)
    c.mov_l(0, R8)                           # nonblank_cnt = 0
    c.mov_l(0, R11)                          # rc = 0
    # Load FCU RAM firmware (identical to stock sub_FFECA1C2)
    c.mov_l(0xC403, R3)
    c.mov_w(R3, disp(R7, 0x44))              # FCURAME = 0xC403
    c.mov_l(FCU_FW_DST, R1)
    c.mov_l(FCU_FW_SRC, R2)
    c.mov_l(0x1000, R3)
    c.smovf()
    c.mov_l(0xC400, R3)
    c.mov_w(R3, disp(R7, 0x44))              # FCURAME = 0xC400
    # Enter Data Flash P/E mode
    c.mov_l(0xAA80, R3)
    c.mov_w(R3, disp(R7, 0x74))              # FENTRYR = 0xAA80
    c.movu_w(disp(R7, 0x74), R3)
    c.cmp(0x80, R3)
    c.beq("pfb_in_pe")
    c.mov_l(1, R11)                          # rc = 1 (FENTRYR failed / unmapped)
    c.bra("pfb_exit", wide=True)
    c.label("pfb_in_pe")
    c.mov_l(0, R3)
    c.mov_b(R3, disp(R7, 0xC0))              # FBCCNT = 0
    c.mov_l(0, R6)                           # block idx (0..1023)
    c.label("pfb_loop")
    c.mov_l(R6, R1)
    c.shll(6, R1)
    c.mov_l(0x00100000, R2)
    c.add(R2, R1)                            # addr = 0x00100000 + R6 * 64
    c.mov_l(R1, disp(R7, 0x20))              # FSADDR = addr
    c.add(63, R1, R2)
    c.mov_l(R2, disp(R7, 0x24))              # FEADDR = addr + 63
    c.mov_l(0x71, R3)
    c.mov_b(R3, ind(R10))                    # FACI cmd 0x71
    c.mov_l(0xD0, R3)
    c.mov_b(R3, ind(R10))                    # FACI cmd 0xD0
    c.mov_l(0x4000, R4)                      # FRDY timeout
    c.label("pfb_wait")
    c.mov_l(disp(R7, 0x70), R3)              # FSTATR
    c.btst(15, R3)                           # FRDY
    c.bne("pfb_rdy")
    c.sub(1, R4)
    c.cmp(0, R4)
    c.bne("pfb_wait")
    c.mov_l(0xB3, R3)
    c.mov_b(R3, ind(R10))                    # Forced stop 0xB3
    c.mov_l(2, R11)                          # rc = 2 (timeout)
    c.bra("pfb_exit", wide=True)
    c.label("pfb_rdy")
    c.movu_b(ind(R7), R3)                    # FASTAT
    c.btst(4, R3)                            # CMDLK
    c.beq("pfb_chk_bc")
    c.mov_l(0x50, R3)
    c.mov_b(R3, ind(R10))                    # Status clear 0x50
    c.mov_l(3, R11)                          # rc = 3 (CMDLK)
    c.bra("pfb_exit", wide=True)
    c.label("pfb_chk_bc")
    c.movu_b(disp(R7, 0xC4), R3)             # FBCSTAT
    c.btst(0, R3)                            # BCST
    c.beq("pfb_next")                        # 0 = blank
    c.add(1, R8)                             # nonblank_cnt++
    # Set bit (R6 & 7) in R9[R6 >> 3]
    c.mov_l(R6, R1)
    c.shlr(3, R1)
    c.add(R9, R1)
    c.mov_l(R6, R2)
    c.and_(7, R2)
    c.mov_l(1, R3)
    c.shll(R2, R3)
    c.movu_b(ind(R1), R4)
    c.or_(R3, R4)
    c.mov_b(R4, ind(R1))
    c.label("pfb_next")
    c.add(1, R6)
    c.mov_l(1024, R1)
    c.cmp(R1, R6)
    c.bne("pfb_loop", wide=True)
    c.label("pfb_exit")
    c.mov_l(0xAA00, R3)
    c.mov_w(R3, disp(R7, 0x74))              # FENTRYR = 0xAA00 (Read mode)
    c.mov_l(0x4000, R4)
    c.label("pfb_exw")
    c.mov_l(disp(R7, 0x70), R3)              # wait FRDY
    c.btst(15, R3)
    c.bne("pfb_ret")
    c.sub(1, R4)
    c.cmp(0, R4)
    c.bne("pfb_exw")
    c.label("pfb_ret")
    c.mov_l(R11, R1)                         # rc
    c.mov_l(R8, R2)                          # nonblank_cnt
    c.popm(R6, R11)
    c.rts()

    # =========================================================================
    # 6e. build_diag() -- builds 192-byte DIAG.BIN into COPY_BUF
    # =========================================================================
    c.label("build_diag")
    diag_pc = c.pc
    c.pushm(R6, R7)
    c.mov_l(COPY_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(DIAG_SIZE, R3)
    c.sstr_b()
    c.mov_l(COPY_BUF, R6)
    c.mov_l(0x49443532, R1)                  # "ID52"
    c.mov_l(R1, ind(R6))
    c.mov_l(0x44494147, R1)                  # "DIAG"
    c.mov_l(R1, disp(R6, 0x04))
    c.mov_l(APP_VER, R1)
    c.mov_l(R1, disp(R6, 0x08))
    c.mov_l(SPCC_ADDR, R1)
    c.mov_l(ind(R1), R1)
    c.mov_l(R1, disp(R6, 0x0C))              # raw 4-byte SPCC
    c.add(0x10, R6, R1)
    c.mov_l(0, R2)                           # Page 0
    c.call(nor_id_pc)
    c.add(0x18, R6, R1)
    c.mov_l(1, R2)                           # Page 1
    c.call(nor_id_pc)
    c.add(0x20, R6, R1)                      # SPI JEDEC
    c.call(spi_id_pc)
    c.add(0x40, R6, R1)                      # 128 B DF bitmap
    c.call(df_bc_pc)
    c.mov_l(R1, disp(R6, 0x24))              # DF_BC_RC
    c.mov_l(R2, disp(R6, 0x28))              # DF_NONBLANK_COUNT
    c.popm(R6, R7)
    c.rts()

    # =========================================================================
    # 7. fs_mkdir(R1 = path_cstr) -> R1 = raw 32-bit GRP_FS return code
    #    Passes a zeroed 60-byte grp_fs_attr_t buffer at COPY_BUF (64B-aligned).
    # =========================================================================
    c.label("do_mkdir")
    mkdir_pc = c.pc
    c.push_l(R6)
    c.mov_l(R1, R6)                          # path
    c.mov_l(COPY_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(64, R3)
    c.sstr_b()
    c.mov_l(R6, R1)
    c.mov_l(0, R2)
    c.mov_l(COPY_BUF, R3)
    c.call(p.fn_fs_mkdir_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.pop(R6)
    c.rts()

    # =========================================================================
    # 8. step_dump() -- advances active dump state machine
    # =========================================================================
    c.label("step_dump")
    step_pc = c.pc
    c.pushm(R6, R12)
    c.call(p.ss_backlight)
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R6)

    # --- ST_MKDIR (2) ---
    c.cmp(ST_MKDIR, R6)
    c.bne("st_chk_open", wide=True)
    c.mov_l(sym["dir_root"], R1)
    c.call(mkdir_pc)
    c.mov_l(sym["dir_dump"], R1)
    c.call(mkdir_pc)
    c.mov_l(S_MK_RC, R14)
    c.mov_l(R1, ind(R14))                    # record raw mkdir("C:\ID-52\Dump") rc
    c.mov_l(S_OP_RC, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    for addr in (S_FIDX, S_ERR, S_ABORT, S_SPI):
        c.mov_l(addr, R14)
        c.mov_b(0, ind(R14))
    c.mov_l(S_OFF, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_DONE, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_OPEN, ind(R14))
    c.bra("st_done_step", wide=True)

    # --- ST_OPEN (3) ---
    c.label("st_chk_open")
    c.cmp(ST_OPEN, R6)
    c.bne("st_chk_copy", wide=True)
    c.mov_l(S_ABORT, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.bne("st_abort_now", wide=True)
    c.mov_l(S_FIDX, R14)
    c.movu_b(ind(R14), R7)
    c.mov_l(S_RAM_ON, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.bne("st_lim_all")
    c.mov_l(NVM_TARGET_COUNT, R2)
    c.bra("st_lim_cmp")
    c.label("st_lim_all")
    c.mov_l(len(DUMP_TARGETS), R2)
    c.label("st_lim_cmp")
    c.cmp(R2, R7)                            # CMP limit, S_FIDX
    c.bltu("st_open_go")
    c.mov_l(REG_PORTF_PODR, R14)
    c.bclr(5, ind(R14))                      # LED off
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_DONE, ind(R14))
    c.bra("st_done_step", wide=True)

    c.label("st_open_go")
    c.mov_l(R7, R8)
    c.shll(4, R8)
    c.mov_l(sym["target_tbl"], R1)
    c.add(R1, R8)
    c.mov_l(disp(R8, 8), R1)                 # path
    c.mov_l(0x0601, R2)
    c.mov_l(S_FD, R3)
    c.mov_l(0, R4)
    c.call(p.fn_fs_open_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.mov_l(S_OP_RC, R14)
    c.mov_l(R1, ind(R14))                    # record raw GRP_FS open rc
    c.cmp(0, R1)
    c.beq("st_open_ok")
    c.mov_l(REG_PORTF_PODR, R14)
    c.bclr(5, ind(R14))
    c.mov_l(S_ERR, R14)
    c.mov_b(ERR_OPEN, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_ERROR, ind(R14))
    c.bra("st_done_step", wide=True)

    c.label("st_open_ok")
    c.movu_b(disp(R8, 13), R1)               # target.flags
    c.btst(0, R1)
    c.beq("st_no_dfl")
    c.mov_l(REG_DFLCTL, R14)
    c.mov_b(1, ind(R14))
    c.label("st_no_dfl")
    c.movu_b(disp(R8, 12), R1)               # target.mode
    c.cmp(MODE_SPI, R1)
    c.bne("st_no_spi_init")
    c.call(p.fn_spi_init)
    c.call(p.fn_spi_reset)
    c.mov_l(S_SPI, R14)
    c.mov_b(1, ind(R14))
    c.label("st_no_spi_init")
    c.mov_l(S_OFF, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_COPY, ind(R14))
    c.bra("st_done_step", wide=True)

    # --- ST_COPY (4) ---
    c.label("st_chk_copy")
    c.cmp(ST_COPY, R6)
    c.bne("st_done_step", wide=True)
    c.mov_l(0, R12)                          # chunks_done_this_tick

    c.label("st_chunk_loop")
    c.mov_l(S_ABORT, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.bne("st_close_abort", wide=True)

    c.mov_l(S_FIDX, R14)
    c.movu_b(ind(R14), R8)
    c.shll(4, R8)
    c.mov_l(sym["target_tbl"], R1)
    c.add(R1, R8)
    c.mov_l(S_OFF, R14)
    c.mov_l(ind(R14), R9)                    # R9 = S_OFF
    c.mov_l(disp(R8, 4), R10)                # R10 = target.size
    c.mov_l(R10, R11)
    c.sub(R9, R11)                           # R11 = remaining
    c.cmp(0, R11)
    c.beq("st_file_done", wide=True)
    c.mov_l(CHUNK_SIZE, R1)
    c.cmp(R1, R11)
    c.bleu("st_len_ok")
    c.mov_l(R1, R11)
    c.label("st_len_ok")

    # Toggle green LED (PORTF.PODR bit 5)
    c.mov_l(REG_PORTF_PODR, R14)
    c.btst(5, ind(R14))
    c.beq("st_led_on")
    c.bclr(5, ind(R14))
    c.bra("st_led_done")
    c.label("st_led_on")
    c.bset(5, ind(R14))
    c.label("st_led_done")

    # Dispatch read mode
    c.movu_b(disp(R8, 12), R7)
    c.cmp(MODE_NOR_P1, R7)
    c.beq("st_rd_nor_p1", wide=True)
    c.cmp(MODE_SPI, R7)
    c.beq("st_rd_spi", wide=True)
    c.cmp(MODE_EEPROM, R7)
    c.beq("st_rd_eeprom", wide=True)
    c.cmp(MODE_DIRECT, R7)
    c.beq("st_rd_direct", wide=True)
    c.cmp(MODE_DIAG, R7)
    c.beq("st_rd_diag", wide=True)

    # MODE_MEM (0)
    c.mov_l(ind(R8), R2)
    c.add(R9, R2)
    c.mov_l(COPY_BUF, R1)
    c.mov_l(R11, R3)
    c.smovf()
    c.bra("st_write_sd", wide=True)

    # MODE_NOR_P1 (1): IRQ-masked PG4=1 + sync barrier -> copy -> PG4=0 + sync barrier -> restore PSW
    c.label("st_rd_nor_p1")
    c.mvfc(PSW, R7)
    c.clrpsw("I")
    c.mov_l(REG_PORTG_PDR, R14)
    c.bset(4, ind(R14))
    c.mov_l(REG_PORTG_PODR, R14)
    c.bset(4, ind(R14))                      # Page 1 + sync barrier
    c.movu_b(ind(R14), R1)
    c.nop(2)
    c.mov_l(ind(R8), R2)
    c.add(R9, R2)
    c.mov_l(COPY_BUF, R1)
    c.mov_l(R11, R3)
    c.smovf()
    c.mov_l(REG_PORTG_PODR, R14)
    c.bclr(4, ind(R14))                      # Page 0 + sync barrier
    c.movu_b(ind(R14), R1)
    c.nop(2)
    c.mvtc(R7, PSW)
    c.bra("st_write_sd", wide=True)

    # MODE_SPI (2)
    c.label("st_rd_spi")
    c.mov_l(R9, R1)
    c.mov_l(R11, R2)
    c.mov_l(COPY_BUF, R3)
    c.call(p.fn_spi_read)
    c.bra("st_write_sd", wide=True)

    # MODE_EEPROM (3)
    c.label("st_rd_eeprom")
    c.mov_l(R9, R1)
    c.mov_l(COPY_BUF, R2)
    c.mov_l(R11, R3)
    c.call(p.fn_eeprom_read)
    c.bra("st_write_sd", wide=True)

    # MODE_DIRECT (4): write directly from src_addr + S_OFF (no COPY_BUF overlap for RX_RAM)
    c.label("st_rd_direct")
    c.mov_l(ind(R8), R2)
    c.add(R9, R2)                            # R2 = target.src_addr + S_OFF
    c.bra("st_write_sd_buf", wide=True)

    # MODE_DIAG (5): build 192-byte DIAG.BIN into COPY_BUF
    c.label("st_rd_diag")
    c.call(diag_pc)

    # Write chunk to SD (raw submit + wait to preserve exact GRP_FS rc)
    c.label("st_write_sd")
    c.mov_l(COPY_BUF, R2)
    c.label("st_write_sd_buf")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(R11, R3)
    c.mov_l(S_OUT, R4)
    c.call(p.fn_fs_write_submit)
    c.mov_l(0x46, R2)
    c.call(p.fn_fs_wait)
    c.mov_l(S_OP_RC, R14)
    c.mov_l(R1, ind(R14))                    # record raw GRP_FS write rc
    c.cmp(0, R1)
    c.beq("st_wr_ok")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.call(p.fn_fs_close)
    c.mov_l(S_SPI, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("st_wr_err_done")
    c.call(spi_td_pc)
    c.label("st_wr_err_done")
    c.mov_l(REG_PORTF_PODR, R14)
    c.bclr(5, ind(R14))
    c.mov_l(S_ERR, R14)
    c.mov_b(ERR_WRITE, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_ERROR, ind(R14))
    c.bra("st_done_step", wide=True)

    c.label("st_wr_ok")
    c.mov_l(S_OFF, R14)
    c.mov_l(ind(R14), R1)
    c.add(R11, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_DONE, R14)
    c.mov_l(ind(R14), R1)
    c.add(R11, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_OFF, R14)
    c.mov_l(ind(R14), R1)
    c.cmp(R10, R1)
    c.bgeu("st_file_done")
    c.add(1, R12)
    c.cmp(CHUNKS_PER_TICK, R12)
    c.bne("st_chunk_loop", wide=True)
    c.bra("st_done_step", wide=True)

    c.label("st_file_done")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.call(p.fn_fs_close)
    c.mov_l(S_SPI, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("st_next_file")
    c.call(spi_td_pc)
    c.label("st_next_file")
    c.mov_l(S_FIDX, R14)
    c.movu_b(ind(R14), R1)
    c.add(1, R1)
    c.mov_b(R1, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_OPEN, ind(R14))
    c.bra("st_done_step", wide=True)

    c.label("st_close_abort")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.call(p.fn_fs_close)
    c.mov_l(S_SPI, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("st_abort_now")
    c.call(spi_td_pc)
    c.label("st_abort_now")
    c.mov_l(REG_PORTF_PODR, R14)
    c.bclr(5, ind(R14))
    c.mov_l(S_ERR, R14)
    c.mov_b(ERR_ABORT, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_ERROR, ind(R14))

    c.label("st_done_step")
    c.mov_l(S_SEQ, R14)
    c.movu_b(ind(R14), R1)
    c.add(1, R1)
    c.mov_b(R1, ind(R14))
    c.popm(R6, R12)
    c.rts()

    # =========================================================================
    # 9. Keypad hook (chained via key_hook_next)
    # =========================================================================
    c.label("key_hook")
    key_hook_pc = c.pc
    c.hook(p.g2048_key_hook)
    c.mov_l(S_STATE, R6)
    c.movu_b(ind(R6), R14)
    c.cmp(0, R14)
    c.bne("kh_active", wide=True)

    c.mov_l(sym["trigger_sid"], R6)
    c.movu_w(ind(R6), R14)
    c.mov_l(p.ram_screen, R6)
    c.movu_w(ind(R6), R15)
    c.cmp(R14, R15)
    c.bne("kh_chain")
    c.mov_l(p.ram_menu_idx, R6)
    c.movu_w(ind(R6), R14)
    c.cmp(0, R14)
    c.bne("kh_chain")
    c.mov_l(key_scan_row1, R6)
    c.movu_b(ind(R6), R14)
    c.btst(1, R14)
    c.beq("kh_chain")
    c.mov_l(key_prev_row1, R6)
    c.movu_b(ind(R6), R14)
    c.btst(1, R14)
    c.bne("kh_chain")

    # Enter ST_CONFIRM
    c.mov_l(S_STATE, R6)
    c.mov_b(ST_CONFIRM, ind(R6))
    c.mov_l(S_DONE, R6)
    c.mov_l(0, R14)
    c.mov_l(R14, ind(R6))
    c.mov_l(S_ERR, R6)
    c.mov_b(0, ind(R6))
    c.mov_l(S_ABORT, R6)
    c.mov_b(0, ind(R6))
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

    c.movu_b(ind(R6), R4)                    # R4 = row0 rising (MENU = bit 2)
    c.movu_b(ind(R7), R2)
    c.mov_b(R4, ind(R7))
    c.not_(R2)
    c.and_(R2, R4)
    c.movu_b(disp(R6, 1), R1)                # R1 = row1 rising (DOWN=b0, ENT=b1, UP=b2)
    c.movu_b(disp(R7, 1), R2)
    c.mov_b(R1, disp(R7, 1))
    c.not_(R2)
    c.and_(R2, R1)
    c.movu_b(disp(R6, 2), R3)                # R3 = row2 rising (VFO = bit 2)
    c.movu_b(disp(R7, 2), R2)
    c.mov_b(R3, disp(R7, 2))
    c.not_(R2)
    c.and_(R2, R3)
    c.movu_b(disp(R6, 3), R2)                # sync row3
    c.mov_b(R2, disp(R7, 3))

    c.mov_l(S_STATE, R5)
    c.movu_b(ind(R5), R5)
    c.cmp(ST_CONFIRM, R5)
    c.beq("kh_st_confirm")
    c.cmp(ST_DONE, R5)
    c.bgeu("kh_st_end")

    # Running (2, 3, 4): VFO requests clean abort
    c.btst(2, R3)
    c.beq("kh_done", wide=True)
    c.mov_l(S_ABORT, R5)
    c.mov_b(1, ind(R5))
    c.bra("kh_done", wide=True)

    c.label("kh_st_confirm")
    # [UP] (bit 2) or [DOWN] (bit 0) toggles S_RAM_ON (NVM vs NVM+RAM)
    c.mov_l(R1, R2)
    c.and_(0x05, R2)
    c.cmp(0, R2)
    c.beq("kh_chk_ent")
    c.mov_l(S_RAM_ON, R5)
    c.movu_b(ind(R5), R2)
    c.mov_l(1, R3)
    c.sub(R2, R3)                            # S_RAM_ON = 1 - S_RAM_ON
    c.mov_b(R3, ind(R5))
    c.mov_l(S_SEQ, R5)
    c.movu_b(ind(R5), R2)
    c.add(1, R2)
    c.mov_b(R2, ind(R5))
    c.call(p.fn_89b03)
    c.bra("kh_done", wide=True)
    c.label("kh_chk_ent")
    c.btst(1, R1)
    c.beq("kh_chk_menu")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_MKDIR, ind(R5))
    c.mov_l(S_SEQ, R5)
    c.movu_b(ind(R5), R2)
    c.add(1, R2)
    c.mov_b(R2, ind(R5))
    c.call(p.fn_89b03)
    c.bra("kh_done", wide=True)

    c.label("kh_st_end")
    c.btst(1, R1)
    c.bne("kh_do_exit")
    c.label("kh_chk_menu")
    # [MENU] (row0 bit 2) toggles S_OSIS_SHOW (masked vs plaintext OSIS)
    c.btst(2, R4)
    c.beq("kh_chk_vfo_exit")
    c.mov_l(S_OSIS_SHOW, R5)
    c.movu_b(ind(R5), R2)
    c.mov_l(1, R3)
    c.sub(R2, R3)                            # S_OSIS_SHOW = 1 - S_OSIS_SHOW
    c.mov_b(R3, ind(R5))
    c.mov_l(S_SEQ, R5)
    c.movu_b(ind(R5), R2)
    c.add(1, R2)
    c.mov_b(R2, ind(R5))
    c.call(p.fn_89b03)
    c.bra("kh_done", wide=True)
    c.label("kh_chk_vfo_exit")
    c.btst(2, R3)
    c.beq("kh_done")
    c.label("kh_do_exit")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_IDLE, ind(R5))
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
    # 10. LCD compare & draw hooks (chained cleanly)
    # =========================================================================
    c.label("lcd_cmp_hook")
    lcd_cmp_pc = c.pc
    rx[p.ss_lcd_cmp : p.ss_lcd_cmp + 4] = branch(p.ss_lcd_cmp, lcd_cmp_pc, 5)
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R15)
    c.cmp(0, R15)
    c.bne("lc_active")
    c.movu_b(disp(R14, 1), R5)
    c.cmp(0, R5)
    c.bne("lc_dirty")
    c.bra_a(lcd_cmp_next)

    c.label("lc_active")
    c.cmp(ST_MKDIR, R15)
    c.bltu("lc_chk_seq")
    c.cmp(ST_DONE, R15)
    c.bltu("lc_dirty")
    c.label("lc_chk_seq")
    c.movu_b(disp(R14, 1), R5)
    c.cmp(0, R5)
    c.beq("lc_dirty")
    c.movu_b(disp(R14, 2), R15)
    c.movu_b(disp(R14, 3), R5)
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
    c.cmp(0, R15)
    c.bne("ld_dump")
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

    c.label("ld_dump")
    c.mov_l(S_LAST, R1)
    c.mov_b(1, ind(R1))
    c.mov_l(0xFFFF, R1)
    c.call(p.fn_12d808)
    # Advance one dump step when active (ST_MKDIR..ST_COPY = 2..4)
    c.mov_l(S_STATE, R15)
    c.movu_b(ind(R15), R15)
    c.cmp(ST_MKDIR, R15)
    c.bltu("ld_render")                      # < 2 (CONFIRM) -> just render
    c.cmp(ST_DONE, R15)
    c.bgeu("ld_render")                      # >= 5 (DONE/ERROR) -> just render
    c.call(step_pc)
    c.label("ld_render")
    c.call(render_pc)
    # If still running (2..4), re-wake the LCD task so it runs again after flush
    c.mov_l(S_STATE, R15)
    c.movu_b(ind(R15), R15)
    c.cmp(ST_MKDIR, R15)
    c.bltu("ld_finish")
    c.cmp(ST_DONE, R15)
    c.bgeu("ld_finish")
    c.call(p.fn_89b03)
    c.label("ld_finish")
    c.mov_l(S_SEQ, R2)
    c.movu_b(ind(R2), R2)
    c.mov_l(S_DSEQ, R1)
    c.mov_b(R2, ind(R1))
    c.bra_a(p.fn_12b91b)

    # =========================================================================
    # 11. Startup state clear (40 bytes = 10 words at ram_base)
    # =========================================================================
    c.label("startup_clr")
    startup_pc = c.pc

    def _clear_state() -> None:
        c.mov_l(ram_base, R14)
        c.mov_l(0, R15)
        for off in range(0, SD_STATE_SIZE, 4):
            c.mov_l(R15, disp(R14, off))

    c.startup(p, startup_next, _clear_state)

    c.finish()
    code_size = c.pc - code_off
    if code_size > CODE_RESERVE:
        raise ValueError(f"storage_dump code overflowed reserved slot: {code_size} B > {CODE_RESERVE} B")
    return {
        "code_bytes": code_size,
        "text_pc": text_pc,
        "osis_pc": osis_pc,
        "diag_pc": diag_pc,
        "render_pc": render_pc,
        "step_pc": step_pc,
        "key_hook_pc": key_hook_pc,
        "lcd_cmp_pc": lcd_cmp_pc,
        "lcd_draw_pc": lcd_draw_pc,
        "startup_pc": startup_pc,
    }


def install_bundle(ctx: hub.BundleContext) -> None:
    """Install Storage Dump via App Hub: code in comp1 Code Pool, tables+font in Data Pool, 0 B NOR."""
    p = ctx.profile
    app_id = ctx.alloc_app_id()
    code_off = ctx.alloc_code(CODE_RESERVE, "sd_dump")
    ram_addr = ctx.alloc_ram_state(SD_STATE_SIZE, "sd_dump")

    probe_blob, _ = _build_data_blob(0)
    data_off = ctx.alloc_data(len(probe_blob), "sd_dump", align=16)
    data_va = BASE + data_off
    data_blob, sym = _build_data_blob(data_va)
    assert len(data_blob) == len(probe_blob)
    ctx.comp1[data_off : data_off + len(data_blob)] = data_blob
    ctx.storage_dump_sid_patch_off = data_off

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
            slug="sd_dump",
            code_start=BASE + code_off,
            code_size=info["code_bytes"],
            ram_state_addr=ram_addr,
            ram_state_size=SD_STATE_SIZE,
            fn_on_key=BASE + info["key_hook_pc"],
            fn_on_render=BASE + info["render_pc"],
        )
    )
    print(
        f"Storage Dump (App Hub): comp1 code={info['code_bytes']} B @ {BASE + code_off:#010x}, "
        f"data={len(data_blob)} B @ {data_va:#010x}, RAM state={SD_STATE_SIZE} B @ {ram_addr:#x}"
    )
