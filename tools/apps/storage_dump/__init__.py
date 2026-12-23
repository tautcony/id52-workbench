"""ID-52E Storage Dump — dynamically loaded microSD ``.APP`` (ABI v1).

Dumps selected RX71M-accessible non-volatile storage regions (plus optional volatile
RAM regions) to ``C:\\ID-52\\Dump\\`` on the microSD card. Built as a standalone
``SD_DUMP.APP`` binary for ``sd_loader``, running inside the 32 KiB SRAM App
Arena (``0x0006C000..0x00073FFF``) using ``HostApiTable`` (zero Flash code or
component4 NOR footprint).

Deploy to microSD:
    ``C:\\ID-52\\Apps\\SD_DUMP.APP``

Launch path on the radio:
    Main MENU Page 2 -> SD Apps -> SD_DUMP.APP -> [ENT]
    (or SET -> Others -> Information -> App Hub -> SD App Loader -> SD_DUMP.APP)

Controls (Selection Screen):
    [UP/DOWN]  Move cursor through the 13 dump targets
    [RIGHT]    Toggle check/uncheck on the highlighted target
    [LEFT]     Cycle presets: NVM (10) -> ALL (13) -> NONE (0)
    [ENT]      Start dumping selected targets (requires >= 1 selected)
    [MENU]     Show / hide 16-byte RX71M OSIS ID
    [VFO]      Exit to SD App Loader

Dumped targets (default NVM preset: 10 files, ~36.82 MiB; ALL preset: 13 files, ~39.35 MiB):
    1. DIAG.BIN      (192 B)   SPCC + NOR P0/P1 Autoselect ID + SPI JEDEC ID + Data Flash Blank Check bitmap
    2. OPT_MEM.BIN   (64 B)    0x00120040..0x0012007F  RX71M Option-Setting Memory
    3. FCU_FW.BIN    (4 KiB)   0xFEFFF000..0xFEFFFFFF  RX71M FCU firmware (sets FCURAME=0xC403)
    4. DATAFLSH.BIN  (64 KiB)  0x00100000..0x0010FFFF  RX71M Data Flash (sets DFLCTL=1)
    5. EEPROM.BIN    (256 KiB) IC31+IC32 via native eeprom_read
    6. CODE_LO.BIN   (2 MiB)   0xFFC00000..0xFFDFFFFF  RX71M Code Flash lower half
    7. CODE_HI.BIN   (2 MiB)   0xFFE00000..0xFFFFFFFF  RX71M Code Flash upper half
    8. NOR_P0.BIN    (16 MiB)  0x05000000..0x05FFFFFF  IC27 Parallel NOR Page 0 (PG4=0)
    9. NOR_P1.BIN    (16 MiB)  0x05000000..0x05FFFFFF  IC27 Parallel NOR Page 1 (PG4=1, IRQ-safe + sync barrier)
   10. SPI_NOR.BIN   (512 KiB) IC20 EN25Q40B via SCIFA10 (non-fatal skip on runtime DSP bus timeout)
   11. RX_RAM.BIN    (512 KiB) 0x00000000..0x0007FFFF  RX71M internal SRAM (optional, direct write)
   12. ECCRAM.BIN    (32 KiB)  0x00FF8000..0x00FFFFFF  RX71M ECC RAM (optional)
   13. EXT_SRAM.BIN  (2 MiB)   0x07000000..0x071FFFFF  IC28 external SRAM (optional)
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from struct import pack, pack_into

from tools.analysis.paths import SD_APPS
from tools.apps.rx_asm import (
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
    API_FN_EEPROM_READ,
    API_FN_FILL_STRIP,
    API_FN_FS_CLOSE,
    API_FN_FS_MKDIR,
    API_FN_FS_OPEN,
    API_FN_FS_UNLINK,
    API_FN_FS_WRITE,
    API_FN_REQUEST_TICK,
    API_FN_SPI_INIT,
    API_FN_SPI_PIN_A,
    API_FN_SPI_PIN_B,
    API_FN_SPI_READ,
    API_FN_SPI_RESET,
    API_LCD_BUF_ADDR,
    API_SD_STATE_ADDR,
    APP_LOAD_BASE,
    CAP_CORE_UI,
    CAP_EEPROM,
    CAP_FS_READ,
    CAP_FS_WRITE,
    CAP_SPI_FLASH,
    CAP_TICK,
    pack_sd_app,
)

APP_TITLE = "SD_DUMP"
APP_VER = 0x00010400  # v1.4.0

# 8 KiB copy chunk buffer inside .bss (32 chunks/tick = 256 KiB per UI refresh)
CHUNK_SIZE = 0x2000
CHUNKS_PER_TICK = 32

# Hardware registers (RX71M)
REG_MSTPCRC = 0x00080018    # bit 1 = SCIFA10 module stop; PRCR is at +998 (0x803FE)
REG_PORT1_PDR = 0x0008C001  # bit 6 = SPI CS# direction
REG_PORT1_PODR = 0x0008C021 # bit 6 = SPI CS# output
REG_PORTG_PDR = 0x0008C010  # bit 4 = YOBI1 (IC27 A23) direction
REG_PORTF_PODR = 0x0008C02F # bit 5 = green LED
REG_PORTG_PODR = 0x0008C030 # bit 4 = YOBI1 (IC27 A23: 0=Page 0, 1=Page 1)
REG_FWEPROR = 0x0008C296    # Flash P/E Protect Register (0x01=enable, 0x02=disable)
REG_SCIFA10_SCR = 0x000D0044
REG_DFLCTL = 0x007FC090     # bit 0 = DFLEN (Data Flash read enable)
FACI_CMD_AREA = 0x007E0000  # RX71M FACI command issue area
FACI_BASE = 0x007FE010      # FASTAT (+0x00), FSADDR (+0x20), FEADDR (+0x24), FCURAME (+0x44), FSTATR (+0x70), FENTRYR (+0x74), FBCCNT (+0xC0), FBCSTAT (+0xC4), FPCKAR (+0xD4)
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
MODE_FCU = 6                # read 0xFEFFF000..0xFEFFFFFF with FCURAME=0xC403

DIAG_SIZE = 0xC0            # 192 B: header + SPCC + NOR P0/P1 ID + SPI JEDEC + 1024-bit Data Flash Blank Check
NVM_TARGET_COUNT = 10       # 8 non-volatile files + DIAG.BIN + FCU_FW.BIN

FLAG_SET_DFLCTL = 1 << 0

# UI layout constants (320x280, 6x12 font = 50 chars/line, 16px strip height)
VISIBLE_ROWS = 10
LIST_Y0 = 36
LIST_ROW_H = 16
SPCC_Y = 204
OSIS_Y1 = 222
OSIS_Y2 = 240
FOOTER_Y = 260
STATUS_TITLE_Y = 68
STATUS_BAR_Y = 92
STATUS_SUB_Y = 116

# State machine values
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
ERR_SPI_READ = 4
ERR_EEPROM_READ = 5

# Colors (RGB565) — aligned with SD_FILES.APP
COL_BG = 0x1082       # dark slate
COL_HDR_BG = 0x1928   # navy header / footer
COL_SUB_BG = 0x2104   # dark charcoal sub-header
COL_SEL_BG = 0x296B   # steel blue selection bar
COL_WHITE = 0xFFFF
COL_CYAN = 0x5EBF
COL_GREEN = 0x07E0
COL_YELLOW = 0xFFE0
COL_RED = 0xF800
COL_GRAY = 0x3186
COL_MUTED = 0xAD55

# BSS layout relative to bss_base (total 8,256 B = 0x2040)
OFF_S_API = 0x0000
OFF_S_STATE = 0x0004
OFF_S_FIDX = 0x0005
OFF_S_ERR = 0x0006
OFF_S_ABORT = 0x0007
OFF_S_SPI = 0x0008
OFF_S_CURSOR = 0x0009
OFF_S_OSIS_SHOW = 0x000A
OFF_S_FD_OPEN = 0x000B
OFF_S_FD = 0x000C
OFF_S_OFF = 0x0010
OFF_S_DONE = 0x0014
OFF_S_OUT = 0x0018
OFF_S_MK_RC = 0x001C
OFF_S_OP_RC = 0x0020
OFF_S_DIAG_SPI = 0x0024
OFF_S_DIAG_DF = 0x0025
OFF_S_SPI_ERR = 0x0026
OFF_S_TOP = 0x0027
OFF_S_DIAG_JEDEC = 0x0028
OFF_S_DF_FSTATR = 0x002C
OFF_S_DF_FASTAT = 0x0030
OFF_S_SEL_CNT = 0x0031
OFF_S_DF_FENTRYR = 0x0032
OFF_S_DF_FPCKAR = 0x0034
OFF_S_DF_BLK = 0x0036
OFF_S_SEL_MASK = 0x0038
OFF_S_DONE_CNT = 0x003A
OFF_S_TOTAL_BYTES = 0x003C
OFF_COPY_BUF = 0x0040
BSS_SIZE = OFF_COPY_BUF + CHUNK_SIZE  # 0x2040 (8,256 B)


@dataclass(frozen=True)
class DumpTarget:
    filename: str
    src_addr: int
    size: int
    mode: int
    flags: int = 0
    desc: str = ""


DUMP_TARGETS: tuple[DumpTarget, ...] = (
    DumpTarget("DIAG.BIN", 0x00000000, DIAG_SIZE, MODE_DIAG, 0, "DIAG/SPCC/ID"),
    DumpTarget("OPT_MEM.BIN", 0x00120040, 0x00000040, MODE_MEM, 0, "OPTION MEM"),
    DumpTarget("FCU_FW.BIN", FCU_FW_SRC, 0x00001000, MODE_FCU, 0, "FCU FIRMWARE"),
    DumpTarget("DATAFLSH.BIN", 0x00100000, 0x00010000, MODE_MEM, FLAG_SET_DFLCTL, "DATA FLASH"),
    DumpTarget("EEPROM.BIN", 0x00000000, 0x00040000, MODE_EEPROM, 0, "IC31+IC32 EEPROM"),
    DumpTarget("CODE_LO.BIN", 0xFFC00000, 0x00200000, MODE_MEM, 0, "CODE FLASH LO"),
    DumpTarget("CODE_HI.BIN", 0xFFE00000, 0x00200000, MODE_MEM, 0, "CODE FLASH HI"),
    DumpTarget("NOR_P0.BIN", 0x05000000, 0x01000000, MODE_MEM, 0, "IC27 NOR PAGE 0"),
    DumpTarget("NOR_P1.BIN", 0x05000000, 0x01000000, MODE_NOR_P1, 0, "IC27 NOR PAGE 1"),
    DumpTarget("SPI_NOR.BIN", 0x00000000, 0x00080000, MODE_SPI, 0, "IC20 SPI NOR"),
    # Optional volatile RAM targets (toggleable individually or via ALL preset)
    DumpTarget("RX_RAM.BIN", 0x00000000, 0x00080000, MODE_DIRECT, 0, "RX71M SRAM (RAM)"),
    DumpTarget("ECCRAM.BIN", 0x00FF8000, 0x00008000, MODE_MEM, 0, "ECC RAM (RAM)"),
    DumpTarget("EXT_SRAM.BIN", 0x07000000, 0x00200000, MODE_MEM, 0, "IC28 SRAM (RAM)"),
)
TARGET_COUNT = len(DUMP_TARGETS)
MASK_NVM = (1 << NVM_TARGET_COUNT) - 1  # 0x03FF (10 NVM targets)
MASK_ALL = (1 << TARGET_COUNT) - 1      # 0x1FFF (all 13 targets)
TOTAL_NVM_BYTES = sum(t.size for t in DUMP_TARGETS[:NVM_TARGET_COUNT])
TOTAL_DUMP_BYTES = sum(t.size for t in DUMP_TARGETS)
TARGET_REC_SIZE = 16


def _pad4(n: int) -> int:
    return (n + 3) & ~3


def _format_size_col(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size // 1024} K"
    return f"{size // (1024 * 1024)} M"


def _build_rodata(rodata_base: int) -> tuple[bytes, dict[str, int]]:
    """Build unswapped rodata: 13-entry target table + row offset table + ASCII strings."""
    row_tbl_off = TARGET_COUNT * TARGET_REC_SIZE
    str_start = _pad4(row_tbl_off + TARGET_COUNT * 2)
    blob = bytearray(str_start)
    sym: dict[str, int] = {
        "target_tbl": rodata_base,
        "row_tbl": rodata_base + row_tbl_off,
    }

    def add_cstr(key: str, text: str) -> int:
        va = rodata_base + len(blob)
        blob.extend(text.encode("ascii") + b"\x00")
        sym[key] = va
        return va

    add_cstr("dir_root", "C:\\ID-52")
    add_cstr("dir_dump", "C:\\ID-52\\Dump")
    add_cstr("path_spi_err", "C:\\ID-52\\Dump\\SPI_NOR.ERR")
    add_cstr("path_df_err", "C:\\ID-52\\Dump\\DF_DIAG.ERR")

    path_vas: list[int] = []
    for i, tgt in enumerate(DUMP_TARGETS):
        path_vas.append(add_cstr(f"path_{i}", f"C:\\ID-52\\Dump\\{tgt.filename}"))
        add_cstr(f"label_{i}", f"[{i + 1:02d}] {tgt.filename}")
        row_text = f"{i + 1:02d} {tgt.filename:<13s} {tgt.desc:<17s} {_format_size_col(tgt.size):>6s}"
        add_cstr(f"row_{i}", row_text)

    add_cstr("title", "ID-52 STORAGE DUMP v1.4.0       SD:/ID-52/Dump")
    add_cstr("osis_mask", "OSIS: ** ** ** ** ** ** ** **")
    add_cstr("osis_mask2", "      ** ** ** ** ** ** ** **")
    add_cstr("hint_confirm", "[R]CHK [L]PRESET [ENT]START [MENU]OSIS [VFO]EXIT")
    add_cstr("hint_none", "[R]CHK [L]PRESET  (SELECT >=1)         [VFO]EXIT")
    add_cstr("hint_running", "DUMPING...                            [VFO] STOP")
    add_cstr("hint_exit", "[ENT/VFO] EXIT                       [MENU] OSIS")
    add_cstr("done", "ALL FILES SAVED TO SD!")
    add_cstr("done_skip", "DONE (WITH SKIPS)")
    add_cstr("err_open", "ERR: OPEN FAILED")
    add_cstr("err_write", "ERR: SD WRITE FAILED")
    add_cstr("err_abort", "STOPPED BY USER")
    add_cstr("err_spi", "ERR: SPI READ TIMEOUT")
    add_cstr("err_eeprom", "ERR: EEPROM READ FAILED")

    while len(blob) & 3:
        blob.append(0)

    for i, tgt in enumerate(DUMP_TARGETS):
        rec_off = i * TARGET_REC_SIZE
        label_rel = sym[f"label_{i}"] - rodata_base
        blob[rec_off : rec_off + TARGET_REC_SIZE] = pack(
            ">IIIBBH",
            tgt.src_addr,
            tgt.size,
            path_vas[i],
            tgt.mode,
            tgt.flags,
            label_rel,
        )
        row_rel = sym[f"row_{i}"] - rodata_base
        pack_into(">H", blob, row_tbl_off + i * 2, row_rel)

    return bytes(blob), sym


def _assemble(rodata_base: int, bss_base: int) -> tuple[bytes, bytes, dict[str, int]]:
    """Assemble SD_DUMP.APP RX71M fetch-order machine code for fixed ``rodata_base`` & ``bss_base``."""
    rodata, sym = _build_rodata(rodata_base)

    # Resolved BSS absolute addresses
    S_API = bss_base + OFF_S_API
    S_STATE = bss_base + OFF_S_STATE
    S_FIDX = bss_base + OFF_S_FIDX
    S_ERR = bss_base + OFF_S_ERR
    S_ABORT = bss_base + OFF_S_ABORT
    S_SPI = bss_base + OFF_S_SPI
    S_CURSOR = bss_base + OFF_S_CURSOR
    S_OSIS_SHOW = bss_base + OFF_S_OSIS_SHOW
    S_FD_OPEN = bss_base + OFF_S_FD_OPEN
    S_FD = bss_base + OFF_S_FD
    S_OFF = bss_base + OFF_S_OFF
    S_DONE = bss_base + OFF_S_DONE
    S_OUT = bss_base + OFF_S_OUT
    S_MK_RC = bss_base + OFF_S_MK_RC
    S_OP_RC = bss_base + OFF_S_OP_RC
    S_DIAG_SPI = bss_base + OFF_S_DIAG_SPI
    S_DIAG_DF = bss_base + OFF_S_DIAG_DF
    S_SPI_ERR = bss_base + OFF_S_SPI_ERR
    S_TOP = bss_base + OFF_S_TOP
    S_DIAG_JEDEC = bss_base + OFF_S_DIAG_JEDEC
    S_DF_FSTATR = bss_base + OFF_S_DF_FSTATR
    S_DF_FASTAT = bss_base + OFF_S_DF_FASTAT
    S_SEL_CNT = bss_base + OFF_S_SEL_CNT
    S_DF_FENTRYR = bss_base + OFF_S_DF_FENTRYR
    S_DF_FPCKAR = bss_base + OFF_S_DF_FPCKAR
    S_DF_BLK = bss_base + OFF_S_DF_BLK
    S_SEL_MASK = bss_base + OFF_S_SEL_MASK
    S_DONE_CNT = bss_base + OFF_S_DONE_CNT
    S_TOTAL_BYTES = bss_base + OFF_S_TOTAL_BYTES
    COPY_BUF = bss_base + OFF_COPY_BUF

    buf = bytearray(0x3000)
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
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_CONFIRM, ind(R14))
    c.mov_l(S_CURSOR, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(S_TOP, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(S_SEL_MASK, R14)
    c.mov_l(MASK_NVM, R2)
    c.mov_w(R2, ind(R14))
    c.mov_l(0, R1)
    c.rts()

    # =========================================================================
    # 2. draw_bar(R1 = fill_px 0..304, R2 = y)
    # =========================================================================
    c.label("draw_bar")
    bar_pc = c.pc
    c.pushm(R6, R10)
    c.mov_l(R1, R6)                          # fill_px
    c.mov_l(R2, R7)                          # y
    c.mov_l(COL_BG, R1)
    call_api(API_FN_FILL_STRIP)
    # R10 = HostApiTable[API_LCD_BUF_ADDR] + 16
    c.mov_l(S_API, R14)
    c.mov_l(ind(R14), R14)
    c.mov_l(disp(R14, API_LCD_BUF_ADDR), R10)
    c.add(16, R10)
    c.mov_l(2, R8)                           # row = 2
    c.label("db_row")
    c.mov_l(R8, R1)
    c.mul(640, R1)
    c.add(R10, R1)
    c.mov_l(0, R9)                           # px = 0
    c.label("db_px")
    c.cmp(R6, R9)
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
    call_api(API_FN_BLIT_STRIP)
    c.popm(R6, R10)
    c.rts()

    # =========================================================================
    # 3. Formatting helpers: fmt_hex8 / fmt_hex16 / fmt_hex32 / fmt_u32_dec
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

    # =========================================================================
    # 3b. calc_sel_totals() -> R1 = selected_count, R2 = selected_total_bytes
    # =========================================================================
    c.label("calc_sel_totals")
    calc_sel_pc = c.pc
    c.pushm(R6, R9)
    c.mov_l(S_SEL_MASK, R14)
    c.movu_w(ind(R14), R6)                   # R6 = bitmask
    c.mov_l(0, R7)                           # R7 = count
    c.mov_l(0, R8)                           # R8 = total bytes
    c.mov_l(0, R9)                           # R9 = index 0..12
    c.label("cst_loop")
    c.mov_l(1, R3)
    c.shll(R9, R3)
    c.and_(R6, R3)
    c.cmp(0, R3)
    c.beq("cst_next")
    c.add(1, R7)
    c.mov_l(R9, R1)
    c.shll(4, R1)
    c.mov_l(sym["target_tbl"], R2)
    c.add(R2, R1)
    c.mov_l(disp(R1, 4), R1)
    c.add(R1, R8)
    c.label("cst_next")
    c.add(1, R9)
    c.cmp(TARGET_COUNT, R9)
    c.bltu("cst_loop")
    c.mov_l(R7, R1)
    c.mov_l(R8, R2)
    c.popm(R6, R9)
    c.rts()

    # =========================================================================
    # 4. draw_osis() -- renders RX71M SPCC protection state + 16-byte OSIS ID
    # =========================================================================
    c.label("draw_osis")
    osis_pc = c.pc
    c.pushm(R6, R9)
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
    c.btst(7, R6)
    c.bne("sp_no_rd")
    c.store_ascii(R1, R4, " RD")
    c.label("sp_no_rd")
    c.btst(6, R6)
    c.bne("sp_no_wr")
    c.store_ascii(R1, R4, " WR")
    c.label("sp_no_wr")
    c.btst(5, R6)
    c.bne("sp_no_se")
    c.store_ascii(R1, R4, " SE")
    c.label("sp_no_se")
    c.btst(3, R6)
    c.bne("sp_no_spe")
    c.store_ascii(R1, R4, " NO-SP")
    c.label("sp_no_spe")
    c.btst(0, R6)
    c.bne("sp_no_id")
    c.store_ascii(R1, R4, " ID")
    c.label("sp_no_id")
    c.mov_l(COL_YELLOW, R3)
    c.label("sp_draw")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(COPY_BUF, R1)
    c.mov_l(SPCC_Y, R2)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.mov_l(S_OSIS_SHOW, R6)
    c.movu_b(ind(R6), R6)
    c.cmp(0, R6)
    c.bne("do_plain")
    c.mov_l(sym["osis_mask"], R1)
    c.mov_l(OSIS_Y1, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.mov_l(sym["osis_mask2"], R1)
    c.mov_l(OSIS_Y2, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.bra("do_ret", wide=True)

    c.label("do_plain")
    c.mov_l(OSIS_ADDR, R6)
    c.mov_l(OSIS_Y1, R7)
    c.label("do_line")
    c.mov_l(COPY_BUF, R1)
    c.cmp(OSIS_Y1, R7)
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
    c.mov_l(8, R8)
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
    call_api(API_FN_DRAW_TEXT)
    c.add(OSIS_Y2 - OSIS_Y1, R7)
    c.cmp(OSIS_Y2, R7)
    c.beq("do_line", wide=True)
    c.label("do_ret")
    c.popm(R6, R9)
    c.rts()

    # =========================================================================
    # 5. render_ui() -- draws full 320x280 Storage Dump v1.4.0 screen
    # =========================================================================
    c.label("render_ui")
    render_pc = c.pc
    c.pushm(R6, R13)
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
    c.mov_l(264, R1)
    call_api(API_FN_BLIT_STRIP)

    # Top header bar (y=0)
    c.mov_l(sym["title"], R1)
    c.mov_l(0, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    # Sub-header bar (y=18): SEL X/13  YYYYY KB  [NVM/ALL/NONE/CUSTOM]  (#N/13 in ST_CONFIRM)
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R6)                   # R6 = state
    c.call(calc_sel_pc)
    c.mov_l(R1, R7)                          # R7 = selected count
    c.mov_l(R2, R8)                          # R8 = selected total bytes

    c.mov_l(COPY_BUF, R1)
    c.store_ascii(R1, R4, "SEL ")
    c.mov_l(R7, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, "/13  ")
    c.mov_l(1024, R3)
    c.cmp(R3, R8)
    c.bltu("ru_sub_bytes")
    c.mov_l(R8, R2)
    c.shlr(10, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " KB  ")
    c.bra("ru_sub_preset")
    c.label("ru_sub_bytes")
    c.mov_l(R8, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " B  ")
    c.label("ru_sub_preset")
    c.mov_l(S_SEL_MASK, R14)
    c.movu_w(ind(R14), R9)
    c.mov_l(MASK_NVM, R3)
    c.cmp(R3, R9)
    c.bne("ru_pr_all")
    c.store_ascii(R1, R4, "[NVM]")
    c.bra("ru_sub_cur", wide=True)
    c.label("ru_pr_all")
    c.mov_l(MASK_ALL, R3)
    c.cmp(R3, R9)
    c.bne("ru_pr_none")
    c.store_ascii(R1, R4, "[ALL]")
    c.bra("ru_sub_cur")
    c.label("ru_pr_none")
    c.cmp(0, R9)
    c.bne("ru_pr_custom")
    c.store_ascii(R1, R4, "[NONE]")
    c.bra("ru_sub_cur")
    c.label("ru_pr_custom")
    c.store_ascii(R1, R4, "[CUSTOM]")
    c.label("ru_sub_cur")
    c.cmp(ST_CONFIRM, R6)
    c.bne("ru_sub_draw")
    c.store_ascii(R1, R4, "  #")
    c.mov_l(S_CURSOR, R14)
    c.movu_b(ind(R14), R2)
    c.add(1, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, "/13")
    c.label("ru_sub_draw")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(COPY_BUF, R1)
    c.mov_l(18, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_SUB_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    # SPCC + OSIS panel (y=204..255)
    c.call(osis_pc)

    # Dispatch main area + footer by state
    c.cmp(ST_CONFIRM, R6)
    c.beq("ru_confirm", wide=True)
    c.cmp(ST_ERROR, R6)
    c.beq("ru_error", wide=True)
    c.cmp(ST_DONE, R6)
    c.beq("ru_done", wide=True)

    # --- Running (ST_MKDIR..ST_COPY) ---
    c.mov_l(S_FIDX, R1)
    c.movu_b(ind(R1), R1)
    c.cmp(TARGET_COUNT, R1)
    c.bgeu("ru_run_bar")
    c.shll(4, R1)
    c.mov_l(sym["target_tbl"], R2)
    c.add(R2, R1)
    c.movu_w(disp(R1, 14), R1)
    c.mov_l(rodata_base, R2)
    c.add(R2, R1)
    c.mov_l(STATUS_TITLE_Y, R2)
    c.mov_l(COL_YELLOW, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.label("ru_run_bar")
    # Compute safe progress bar width (0..304) using S_TOTAL_BYTES (fallback R8)
    c.mov_l(S_TOTAL_BYTES, R14)
    c.mov_l(ind(R14), R9)                    # R9 = total_bytes
    c.cmp(0, R9)
    c.bne("ru_tot_ok")
    c.mov_l(R8, R9)
    c.label("ru_tot_ok")
    c.mov_l(S_DONE, R14)
    c.mov_l(ind(R14), R10)                   # R10 = done_bytes
    c.mov_l(0, R1)
    c.cmp(0, R9)
    c.beq("ru_bar_draw")
    c.cmp(R9, R10)
    c.bltu("ru_bar_calc")
    c.mov_l(304, R1)
    c.bra("ru_bar_draw")
    c.label("ru_bar_calc")
    c.mov_l(0x00400000, R3)
    c.cmp(R3, R9)
    c.bgeu("ru_bar_kb")
    c.mov_l(R10, R1)
    c.mov_l(304, R2)
    c.mul(R2, R1)
    c.divu(R9, R1)
    c.bra("ru_bar_clamp")
    c.label("ru_bar_kb")
    c.mov_l(R10, R1)
    c.shlr(10, R1)
    c.mov_l(304, R2)
    c.mul(R2, R1)
    c.mov_l(R9, R2)
    c.shlr(10, R2)
    c.divu(R2, R1)
    c.label("ru_bar_clamp")
    c.mov_l(304, R2)
    c.cmp(R2, R1)
    c.bleu("ru_bar_draw")
    c.mov_l(R2, R1)
    c.label("ru_bar_draw")
    c.mov_l(STATUS_BAR_Y, R2)
    c.call(bar_pc)

    # Progress bytes line (y=116)
    c.mov_l(COPY_BUF, R1)
    c.mov_l(1024, R3)
    c.cmp(R3, R9)
    c.bltu("ru_prog_b")
    c.mov_l(R10, R2)
    c.shlr(10, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " / ")
    c.mov_l(R9, R2)
    c.shlr(10, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " KB")
    c.bra("ru_prog_draw")
    c.label("ru_prog_b")
    c.mov_l(R10, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " / ")
    c.mov_l(R9, R2)
    c.call(dec_pc)
    c.store_ascii(R1, R4, " B")
    c.label("ru_prog_draw")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(COPY_BUF, R1)
    c.mov_l(STATUS_SUB_Y, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.mov_l(sym["hint_running"], R1)
    c.mov_l(FOOTER_Y, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.bra("ru_ret", wide=True)

    # --- Target Selection Checklist (ST_CONFIRM) ---
    c.label("ru_confirm")
    c.mov_l(S_SEL_MASK, R14)
    c.movu_w(ind(R14), R10)                  # R10 = selection bitmask
    c.mov_l(S_CURSOR, R14)
    c.movu_b(ind(R14), R11)                  # R11 = cursor index
    c.mov_l(0, R7)                           # R7 = visible row 0..9
    c.label("rc_row_loop")
    c.mov_l(S_TOP, R14)
    c.movu_b(ind(R14), R8)
    c.add(R7, R8)                            # R8 = target index
    c.cmp(TARGET_COUNT, R8)
    c.bltu("rc_row_ok")
    c.bra("rc_footer", wide=True)
    c.label("rc_row_ok")

    c.mov_l(COPY_BUF, R1)
    c.cmp(R11, R8)
    c.bne("rc_unsel_pfx")
    c.store_ascii(R1, R4, "> ")
    c.bra("rc_chk_bit")
    c.label("rc_unsel_pfx")
    c.store_ascii(R1, R4, "  ")

    c.label("rc_chk_bit")
    c.mov_l(1, R3)
    c.shll(R8, R3)
    c.and_(R10, R3)
    c.cmp(0, R3)
    c.beq("rc_unchecked")
    c.store_ascii(R1, R4, "[x] ")
    c.mov_l(1, R9)                           # R9 = is_checked
    c.bra("rc_copy_row")
    c.label("rc_unchecked")
    c.store_ascii(R1, R4, "[ ] ")
    c.mov_l(0, R9)

    c.label("rc_copy_row")
    c.mov_l(R8, R12)
    c.shll(1, R12)
    c.mov_l(sym["row_tbl"], R2)
    c.add(R2, R12)
    c.movu_w(ind(R12), R12)
    c.mov_l(rodata_base, R2)
    c.add(R2, R12)
    c.label("rc_cp_ch")
    c.movu_b(postinc(R12), R4)
    c.mov_b(R4, postinc(R1))
    c.cmp(0, R4)
    c.bne("rc_cp_ch")

    # Pick FG color: unchecked -> MUTED, checked RAM -> YELLOW, checked NVM -> WHITE
    c.cmp(0, R9)
    c.bne("rc_fg_checked")
    c.mov_l(COL_MUTED, R3)
    c.bra("rc_bg_pick")
    c.label("rc_fg_checked")
    c.cmp(NVM_TARGET_COUNT, R8)
    c.bltu("rc_fg_nvm")
    c.mov_l(COL_YELLOW, R3)
    c.bra("rc_bg_pick")
    c.label("rc_fg_nvm")
    c.mov_l(COL_WHITE, R3)
    c.label("rc_bg_pick")
    c.cmp(R11, R8)
    c.bne("rc_bg_norm")
    c.mov_l(COL_SEL_BG, R4)
    c.bra("rc_draw_row")
    c.label("rc_bg_norm")
    c.mov_l(COL_BG, R4)
    c.label("rc_draw_row")
    c.mov_l(R7, R2)
    c.mul(LIST_ROW_H, R2)
    c.add(LIST_Y0, R2)
    c.mov_l(COPY_BUF, R1)
    call_api(API_FN_DRAW_TEXT)

    c.add(1, R7)
    c.cmp(VISIBLE_ROWS, R7)
    c.bgeu("rc_footer")
    c.bra("rc_row_loop", wide=True)

    c.label("rc_footer")
    c.cmp(0, R10)
    c.bne("rc_foot_ok")
    c.mov_l(sym["hint_none"], R1)
    c.mov_l(COL_YELLOW, R3)
    c.bra("rc_foot_draw")
    c.label("rc_foot_ok")
    c.mov_l(sym["hint_confirm"], R1)
    c.mov_l(COL_MUTED, R3)
    c.label("rc_foot_draw")
    c.mov_l(FOOTER_Y, R2)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.bra("ru_ret", wide=True)

    # --- Done (ST_DONE) ---
    c.label("ru_done")
    c.mov_l(304, R1)
    c.mov_l(STATUS_BAR_Y, R2)
    c.call(bar_pc)
    c.mov_l(S_SPI_ERR, R14)
    c.movu_b(ind(R14), R9)
    c.mov_l(S_DIAG_DF, R14)
    c.movu_b(ind(R14), R8)
    c.mov_l(R9, R1)
    c.or_(R8, R1)
    c.cmp(0, R1)
    c.bne("ru_done_skip")
    c.mov_l(sym["done"], R1)
    c.mov_l(COL_GREEN, R3)
    c.bra("ru_done_title")
    c.label("ru_done_skip")
    c.mov_l(sym["done_skip"], R1)
    c.mov_l(COL_YELLOW, R3)
    c.label("ru_done_title")
    c.mov_l(STATUS_TITLE_Y, R2)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.mov_l(R9, R1)
    c.or_(R8, R1)
    c.cmp(0, R1)
    c.beq("ru_done_hint", wide=True)
    c.mov_l(COPY_BUF, R1)
    c.store_ascii(R1, R4, "SKIPPED: ")
    c.cmp(0, R9)
    c.beq("ru_skip_df_only")
    c.store_ascii(R1, R4, "SPI_NOR")
    c.cmp(0, R8)
    c.beq("ru_skip_draw")
    c.store_ascii(R1, R4, ", DF_DIAG")
    c.bra("ru_skip_draw")
    c.label("ru_skip_df_only")
    c.store_ascii(R1, R4, "DF_DIAG")
    c.label("ru_skip_draw")
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(COPY_BUF, R1)
    c.mov_l(STATUS_SUB_Y, R2)
    c.mov_l(COL_YELLOW, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.label("ru_done_hint")
    c.mov_l(sym["hint_exit"], R1)
    c.mov_l(FOOTER_Y, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.bra("ru_ret", wide=True)

    # --- Error / Abort (ST_ERROR) ---
    c.label("ru_error")
    c.mov_l(S_ERR, R1)
    c.movu_b(ind(R1), R7)
    c.cmp(ERR_OPEN, R7)
    c.beq("ru_e1")
    c.cmp(ERR_WRITE, R7)
    c.beq("ru_e2")
    c.cmp(ERR_SPI_READ, R7)
    c.beq("ru_e4")
    c.cmp(ERR_EEPROM_READ, R7)
    c.beq("ru_e5")
    c.mov_l(sym["err_abort"], R1)
    c.bra("ru_eshow")
    c.label("ru_e1")
    c.mov_l(sym["err_open"], R1)
    c.bra("ru_eshow")
    c.label("ru_e2")
    c.mov_l(sym["err_write"], R1)
    c.bra("ru_eshow")
    c.label("ru_e4")
    c.mov_l(sym["err_spi"], R1)
    c.bra("ru_eshow")
    c.label("ru_e5")
    c.mov_l(sym["err_eeprom"], R1)
    c.label("ru_eshow")
    c.mov_l(STATUS_TITLE_Y, R2)
    c.mov_l(COL_RED, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)
    c.cmp(ERR_ABORT, R7)
    c.beq("ru_ehint", wide=True)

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
    c.mov_l(STATUS_BAR_Y, R2)
    c.mov_l(COL_YELLOW, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.mov_l(COPY_BUF, R1)
    c.store_ascii(R1, R4, "SD=")
    c.mov_l(S_API, R14)
    c.mov_l(ind(R14), R14)
    c.mov_l(disp(R14, API_SD_STATE_ADDR), R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, " F=")
    c.mov_l(S_FIDX, R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))
    c.mov_l(COPY_BUF, R1)
    c.mov_l(STATUS_SUB_Y, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.label("ru_ehint")
    c.mov_l(sym["hint_exit"], R1)
    c.mov_l(FOOTER_Y, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    call_api(API_FN_DRAW_TEXT)

    c.label("ru_ret")
    c.popm(R6, R13)
    c.rts()

    # =========================================================================
    # 6. spi_teardown() -- exact SCIFA10 & pin release sequence from stock fw
    # =========================================================================
    c.label("spi_teardown")
    spi_td_pc = c.pc
    c.pushm(R6, R9)
    c.mov_l(REG_MSTPCRC, R14)
    c.mov_w(0xA50B, disp(R14, 998))
    c.bset(1, ind(R14))
    c.mov_w(0xA500, disp(R14, 998))
    c.mov_l(REG_PORT1_PDR, R14)
    c.bclr(6, ind(R14))
    c.mov_l(0x803, R7)
    c.mov_l(0x806, R8)
    c.mov_l(0x807, R9)
    c.mov_l(0, R6)
    for reg in (R7, R8, R9):
        c.mov_l(reg, R1)
        c.mov_l(R6, R2)
        call_api(API_FN_SPI_PIN_A)
    for mode_val in (6, 3):
        c.mov_l(mode_val, R6)
        for reg in (R7, R8, R9):
            c.mov_l(reg, R1)
            c.mov_l(R6, R2)
            call_api(API_FN_SPI_PIN_B)
    c.mov_l(S_SPI, R14)
    c.mov_b(0, ind(R14))
    c.popm(R6, R9)
    c.rts()

    # =========================================================================
    # 6b. probe_nor_id(R1 = dst_8B, R2 = pg4_flag)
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
    c.bset(4, ind(R14))
    c.bra("pni_sync")
    c.label("pni_p0")
    c.bclr(4, ind(R14))
    c.label("pni_sync")
    c.movu_b(ind(R14), R3)
    c.nop(2)
    c.mov_l(NOR_BASE, R6)
    c.mov_l(0xAA, R3)
    c.mov_l(NOR_BASE + 0xAAA, R4)
    c.mov_w(R3, ind(R4))
    c.mov_l(0x55, R3)
    c.mov_l(NOR_BASE + 0x554, R4)
    c.mov_w(R3, ind(R4))
    c.mov_l(0x90, R3)
    c.mov_l(NOR_BASE + 0xAAA, R4)
    c.mov_w(R3, ind(R4))
    for off in (0x0000, 0x0002, 0x001C, 0x001E):
        c.movu_w(disp(R6, off), R3)
        c.mov_w(R3, postinc(R1))
    c.mov_l(0xF0, R3)
    c.mov_w(R3, ind(R6))
    c.movu_w(ind(R6), R3)
    c.nop(2)
    c.bclr(4, ind(R14))
    c.movu_b(ind(R14), R3)
    c.nop(2)
    c.mvtc(R7, PSW)
    c.popm(R6, R7)
    c.rts()

    # =========================================================================
    # 6c. probe_spi_jedec(R1 = dst_4B)
    # =========================================================================
    c.label("probe_spi_jedec")
    spi_id_pc = c.pc
    c.pushm(R6, R11)
    c.mov_l(R1, R6)
    c.mov_l(R1, R11)
    call_api(API_FN_SPI_INIT)
    call_api(API_FN_SPI_RESET)
    c.mov_l(REG_PORT1_PODR, R14)
    c.mov_l(REG_SCIFA10_SCR, R7)
    c.mov_l(0, R8)
    c.bclr(6, ind(R14))
    c.mov_l(0x21, R3)
    c.mov_w(R3, ind(R7))
    c.mov_l(0x9F, R3)
    c.mov_b(R3, disp(R7, 2))
    c.mov_l(0x4000, R9)
    c.label("psj_txw")
    c.movu_w(disp(R7, 4), R3)
    c.btst(6, R3)
    c.bne("psj_txok")
    c.sub(1, R9)
    c.cmp(0, R9)
    c.bne("psj_txw")
    c.mov_l(1, R8)
    c.bra("psj_done", wide=True)
    c.label("psj_txok")
    c.mov_l(0, R3)
    c.mov_w(R3, disp(R7, 4))
    c.mov_l(0x11, R3)
    c.mov_w(R3, ind(R7))
    c.mov_l(3, R10)
    c.label("psj_rxloop")
    c.mov_l(0x4000, R9)
    c.label("psj_rxw")
    c.movu_w(disp(R7, 4), R3)
    c.btst(1, R3)
    c.bne("psj_rxok")
    c.sub(1, R9)
    c.cmp(0, R9)
    c.bne("psj_rxw")
    c.mov_l(1, R8)
    c.bra("psj_done", wide=True)
    c.label("psj_rxok")
    c.movu_b(disp(R7, 6), R3)
    c.mov_b(R3, postinc(R6))
    c.mov_l(0, R3)
    c.mov_w(R3, disp(R7, 4))
    c.sub(1, R10)
    c.bne("psj_rxloop")
    c.label("psj_done")
    c.mov_l(0, R3)
    c.mov_w(R3, ind(R7))
    c.mov_w(R3, disp(R7, 4))
    c.bset(6, ind(R14))
    c.mov_b(R8, disp(R11, 3))
    c.call(spi_td_pc)
    c.popm(R6, R11)
    c.rts()

    # =========================================================================
    # 6d. probe_df_blank(R1 = dst_bitmap_128B) -> R1 = rc, R2 = nonblank_cnt
    #     Follows stock 1.27 FACI init (0xFFECA193..0xFFECA1BE) + 0xB3 Forced
    #     Stop handshake, and snapshots FASTAT/FSTATR/FENTRYR/FPCKAR/BLK.
    # =========================================================================
    c.label("probe_df_blank")
    df_bc_pc = c.pc
    c.pushm(R6, R11)
    c.mov_l(R1, R9)
    c.mov_l(FACI_BASE, R7)
    c.mov_l(FACI_CMD_AREA, R10)
    c.mov_l(0, R6)
    c.mov_l(0, R8)
    c.mov_l(0, R11)
    c.mov_l(REG_DFLCTL, R14)
    c.mov_b(1, ind(R14))
    c.mov_l(REG_FWEPROR, R14)
    c.mov_b(1, ind(R14))
    c.mov_l(0x1E3C, R3)
    c.mov_w(R3, disp(R7, 0xD4))
    # Ensure Read mode before copying FCU firmware (matches 0xFFECA1C2)
    c.movu_w(disp(R7, 0x74), R3)
    c.cmp(0, R3)
    c.beq("pfb_fcu_copy")
    c.mov_l(0xAA00, R3)
    c.mov_w(R3, disp(R7, 0x74))
    c.label("pfb_fcu_copy")
    c.mov_l(0xC403, R3)
    c.mov_w(R3, disp(R7, 0x44))
    c.mov_l(FCU_FW_DST, R1)
    c.mov_l(FCU_FW_SRC, R2)
    c.mov_l(0x1000, R3)
    c.smovf()
    c.mov_l(0xC400, R3)
    c.mov_w(R3, disp(R7, 0x44))
    # Enter Data Flash P/E mode
    c.mov_l(0xAA80, R3)
    c.mov_w(R3, disp(R7, 0x74))
    c.movu_w(disp(R7, 0x74), R3)
    c.cmp(0x80, R3)
    c.beq("pfb_in_pe")
    c.mov_l(1, R11)
    c.bra("pfb_snap", wide=True)
    # Stock 0xFFECA323 handshake: clear FASTAT.DFAE/CFAE + issue 0xB3 Forced Stop & wait FRDY
    c.label("pfb_in_pe")
    c.mov_l(0, R3)
    c.mov_b(R3, ind(R7))
    c.mov_l(0xB3, R3)
    c.mov_b(R3, ind(R10))
    c.mov_l(0x4000, R4)
    c.label("pfb_init_wait")
    c.mov_l(disp(R7, 0x70), R3)
    c.btst(15, R3)
    c.bne("pfb_init_rdy")
    c.sub(1, R4)
    c.cmp(0, R4)
    c.bne("pfb_init_wait")
    c.mov_l(4, R11)
    c.bra("pfb_snap", wide=True)
    c.label("pfb_init_rdy")
    c.movu_b(ind(R7), R3)
    c.btst(4, R3)
    c.beq("pfb_clr_ok")
    c.mov_l(5, R11)
    c.bra("pfb_snap", wide=True)
    c.label("pfb_clr_ok")
    c.mov_l(0, R3)
    c.mov_b(R3, disp(R7, 0xC0))
    c.mov_l(0, R6)
    c.label("pfb_loop")
    c.mov_l(R6, R1)
    c.shll(6, R1)
    c.mov_l(0x00100000, R2)
    c.add(R2, R1)
    c.mov_l(R1, disp(R7, 0x20))
    c.add(63, R1, R2)
    c.mov_l(R2, disp(R7, 0x24))
    c.mov_l(0x71, R3)
    c.mov_b(R3, ind(R10))
    c.mov_l(0xD0, R3)
    c.mov_b(R3, ind(R10))
    c.mov_l(0x10000, R4)
    c.label("pfb_wait")
    c.mov_l(disp(R7, 0x70), R3)
    c.btst(15, R3)
    c.bne("pfb_rdy")
    c.sub(1, R4)
    c.cmp(0, R4)
    c.bne("pfb_wait")
    c.mov_l(2, R11)
    c.bra("pfb_snap", wide=True)
    c.label("pfb_rdy")
    c.movu_b(ind(R7), R3)
    c.btst(4, R3)
    c.beq("pfb_chk_bc")
    c.mov_l(3, R11)
    c.bra("pfb_snap", wide=True)
    c.label("pfb_chk_bc")
    c.movu_b(disp(R7, 0xC4), R3)
    c.btst(0, R3)
    c.beq("pfb_next")
    c.add(1, R8)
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
    # Snapshot raw FACI status registers before clearing/exiting P/E mode
    c.label("pfb_snap")
    c.mov_l(disp(R7, 0x70), R3)
    c.mov_l(S_DF_FSTATR, R14)
    c.mov_l(R3, ind(R14))
    c.movu_b(ind(R7), R3)
    c.mov_l(S_DF_FASTAT, R14)
    c.mov_b(R3, ind(R14))
    c.movu_w(disp(R7, 0x74), R3)
    c.mov_l(S_DF_FENTRYR, R14)
    c.mov_w(R3, ind(R14))
    c.movu_w(disp(R7, 0xD4), R3)
    c.mov_l(S_DF_FPCKAR, R14)
    c.mov_w(R3, ind(R14))
    c.mov_l(S_DF_BLK, R14)
    c.mov_w(R6, ind(R14))
    c.cmp(0, R11)
    c.beq("pfb_exit")
    # Recover sequencer via Forced Stop 0xB3 if locked/timed out
    c.mov_l(0, R3)
    c.mov_b(R3, ind(R7))
    c.mov_l(0xB3, R3)
    c.mov_b(R3, ind(R10))
    c.label("pfb_exit")
    c.mov_l(0xAA00, R3)
    c.mov_w(R3, disp(R7, 0x74))
    c.mov_l(0x4000, R4)
    c.label("pfb_exw")
    c.mov_l(disp(R7, 0x70), R3)
    c.btst(15, R3)
    c.bne("pfb_ret")
    c.sub(1, R4)
    c.cmp(0, R4)
    c.bne("pfb_exw")
    c.label("pfb_ret")
    c.mov_l(REG_FWEPROR, R14)
    c.mov_b(2, ind(R14))
    c.mov_l(R11, R1)
    c.mov_l(R8, R2)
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
    c.mov_l(R1, disp(R6, 0x0C))
    c.add(0x10, R6, R1)
    c.mov_l(0, R2)
    c.call(nor_id_pc)
    c.add(0x18, R6, R1)
    c.mov_l(1, R2)
    c.call(nor_id_pc)
    c.add(0x20, R6, R1)
    c.call(spi_id_pc)
    c.mov_l(disp(R6, 0x20), R1)
    c.mov_l(S_DIAG_JEDEC, R14)
    c.mov_l(R1, ind(R14))
    c.add(0x40, R6, R1)
    c.call(df_bc_pc)
    c.mov_l(R1, disp(R6, 0x24))
    c.mov_l(R2, disp(R6, 0x28))
    c.mov_l(S_DIAG_DF, R14)
    c.mov_b(R1, ind(R14))
    # Store FACI snapshot at 0x2C..0x37 in DIAG.BIN header
    c.mov_l(S_DF_FSTATR, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(R1, disp(R6, 0x2C))
    c.mov_l(S_DF_FASTAT, R14)
    c.movu_b(ind(R14), R1)
    c.mov_b(R1, disp(R6, 0x30))
    c.mov_l(S_DF_FENTRYR, R14)
    c.movu_w(ind(R14), R1)
    c.mov_w(R1, disp(R6, 0x32))
    c.mov_l(S_DF_FPCKAR, R14)
    c.movu_w(ind(R14), R1)
    c.mov_w(R1, disp(R6, 0x34))
    c.mov_l(S_DF_BLK, R14)
    c.movu_w(ind(R14), R1)
    c.mov_w(R1, disp(R6, 0x36))
    c.movu_b(disp(R6, 0x23), R1)
    c.mov_l(S_DIAG_SPI, R14)
    c.mov_b(R1, ind(R14))
    c.popm(R6, R7)
    c.rts()

    # =========================================================================
    # 7. do_mkdir(R1 = path_cstr) -> R1 = raw 32-bit GRP_FS return code
    # =========================================================================
    c.label("do_mkdir")
    mkdir_pc = c.pc
    c.push_l(R6)
    c.mov_l(R1, R6)
    c.mov_l(COPY_BUF, R1)
    c.mov_l(0, R2)
    c.mov_l(64, R3)
    c.sstr_b()
    c.mov_l(R6, R1)
    c.mov_l(0, R2)
    c.mov_l(COPY_BUF, R3)
    call_api(API_FN_FS_MKDIR)
    c.pop(R6)
    c.rts()

    # =========================================================================
    # 8. step_dump() -- advances active dump state machine
    # =========================================================================
    c.label("step_dump")
    step_pc = c.pc
    c.pushm(R6, R12)
    call_api(API_FN_BACKLIGHT)
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R6)

    # --- ST_MKDIR ---
    c.cmp(ST_MKDIR, R6)
    c.bne("st_chk_open", wide=True)
    c.mov_l(sym["dir_root"], R1)
    c.call(mkdir_pc)
    c.mov_l(sym["dir_dump"], R1)
    c.call(mkdir_pc)
    c.mov_l(S_MK_RC, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_OP_RC, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    for addr in (
        S_FIDX,
        S_ERR,
        S_ABORT,
        S_SPI,
        S_FD_OPEN,
        S_DIAG_SPI,
        S_DIAG_DF,
        S_SPI_ERR,
        S_DONE_CNT,
    ):
        c.mov_l(addr, R14)
        c.mov_b(0, ind(R14))
    c.mov_l(S_DIAG_JEDEC, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_OFF, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_DONE, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.call(calc_sel_pc)
    c.mov_l(S_SEL_CNT, R14)
    c.mov_b(R1, ind(R14))
    c.mov_l(S_TOTAL_BYTES, R14)
    c.mov_l(R2, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_OPEN, ind(R14))
    c.bra("st_done_step", wide=True)

    # --- ST_OPEN ---
    c.label("st_chk_open")
    c.cmp(ST_OPEN, R6)
    c.bne("st_chk_copy", wide=True)
    c.mov_l(S_ABORT, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.bne("st_abort_now", wide=True)
    c.mov_l(S_FIDX, R14)
    c.movu_b(ind(R14), R7)
    c.mov_l(S_SEL_MASK, R14)
    c.movu_w(ind(R14), R2)
    c.cmp(0, R2)
    c.bne("st_skip_scan")
    # Defensive fallback if S_SEL_MASK was never initialized (direct unit test calls)
    c.mov_l(MASK_NVM, R2)
    c.label("st_skip_scan")
    c.cmp(TARGET_COUNT, R7)
    c.bgeu("st_all_done")
    c.mov_l(1, R3)
    c.shll(R7, R3)
    c.and_(R2, R3)
    c.cmp(0, R3)
    c.bne("st_open_sel")
    c.add(1, R7)
    c.bra("st_skip_scan")
    c.label("st_all_done")
    c.mov_l(S_FIDX, R14)
    c.mov_b(R7, ind(R14))
    c.mov_l(REG_PORTF_PODR, R14)
    c.bclr(5, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_DONE, ind(R14))
    c.bra("st_done_step", wide=True)

    c.label("st_open_sel")
    c.mov_l(S_FIDX, R14)
    c.mov_b(R7, ind(R14))
    c.mov_l(R7, R8)
    c.shll(4, R8)
    c.mov_l(sym["target_tbl"], R1)
    c.add(R1, R8)
    c.mov_l(disp(R8, 8), R1)
    c.mov_l(0x0601, R2)
    c.mov_l(S_FD, R3)
    c.mov_l(0, R4)
    call_api(API_FN_FS_OPEN)
    c.mov_l(S_OP_RC, R14)
    c.mov_l(R1, ind(R14))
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
    c.mov_l(S_FD_OPEN, R14)
    c.mov_b(1, ind(R14))
    c.movu_b(disp(R8, 13), R1)
    c.btst(0, R1)
    c.beq("st_no_dfl")
    c.mov_l(REG_DFLCTL, R14)
    c.mov_b(1, ind(R14))
    c.label("st_no_dfl")
    c.movu_b(disp(R8, 12), R1)
    c.cmp(MODE_SPI, R1)
    c.bne("st_no_spi_init")
    call_api(API_FN_SPI_INIT)
    call_api(API_FN_SPI_RESET)
    c.mov_l(S_SPI, R14)
    c.mov_b(1, ind(R14))
    c.label("st_no_spi_init")
    c.mov_l(S_OFF, R14)
    c.mov_l(0, R1)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_STATE, R14)
    c.mov_b(ST_COPY, ind(R14))
    c.bra("st_done_step", wide=True)

    # --- ST_COPY ---
    c.label("st_chk_copy")
    c.cmp(ST_COPY, R6)
    c.bne("st_done_step", wide=True)
    c.mov_l(0, R12)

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
    c.mov_l(ind(R14), R9)
    c.mov_l(disp(R8, 4), R10)
    c.mov_l(R10, R11)
    c.sub(R9, R11)
    c.cmp(0, R11)
    c.beq("st_file_done", wide=True)
    c.mov_l(CHUNK_SIZE, R1)
    c.cmp(R1, R11)
    c.bleu("st_len_ok")
    c.mov_l(R1, R11)
    c.label("st_len_ok")

    c.mov_l(REG_PORTF_PODR, R14)
    c.btst(5, ind(R14))
    c.beq("st_led_on")
    c.bclr(5, ind(R14))
    c.bra("st_led_done")
    c.label("st_led_on")
    c.bset(5, ind(R14))
    c.label("st_led_done")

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
    c.cmp(MODE_FCU, R7)
    c.beq("st_rd_fcu", wide=True)

    # MODE_MEM
    c.mov_l(ind(R8), R2)
    c.add(R9, R2)
    c.mov_l(COPY_BUF, R1)
    c.mov_l(R11, R3)
    c.smovf()
    c.bra("st_write_sd", wide=True)

    # MODE_NOR_P1
    c.label("st_rd_nor_p1")
    c.mvfc(PSW, R7)
    c.clrpsw("I")
    c.mov_l(REG_PORTG_PDR, R14)
    c.bset(4, ind(R14))
    c.mov_l(REG_PORTG_PODR, R14)
    c.bset(4, ind(R14))
    c.movu_b(ind(R14), R1)
    c.nop(2)
    c.mov_l(ind(R8), R2)
    c.add(R9, R2)
    c.mov_l(COPY_BUF, R1)
    c.mov_l(R11, R3)
    c.smovf()
    c.mov_l(REG_PORTG_PODR, R14)
    c.bclr(4, ind(R14))
    c.movu_b(ind(R14), R1)
    c.nop(2)
    c.mvtc(R7, PSW)
    c.bra("st_write_sd", wide=True)

    # MODE_SPI (non-fatal skip + write SPI_NOR.ERR on runtime DSP bus contention / timeout)
    c.label("st_rd_spi")
    c.mov_l(R9, R1)
    c.mov_l(R11, R2)
    c.mov_l(COPY_BUF, R3)
    call_api(API_FN_SPI_READ)
    c.cmp(0, R1)
    c.beq("st_write_sd", wide=True)
    c.mov_l(S_OP_RC, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_SPI_ERR, R14)
    c.mov_b(R1, ind(R14))
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    call_api(API_FN_FS_CLOSE)
    c.mov_l(S_FD_OPEN, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(disp(R8, 8), R1)
    c.mov_l(0, R2)
    call_api(API_FN_FS_UNLINK)
    c.call(spi_td_pc)
    # Format ASCII error diagnostics into COPY_BUF and save to C:\ID-52\Dump\SPI_NOR.ERR
    c.mov_l(COPY_BUF, R1)
    c.store_ascii(R1, R4, "TARGET: SPI_NOR.BIN\r\nERROR: SPI READ TIMEOUT (DSP BUS CONTENTION)\r\nRC=")
    c.mov_l(S_OP_RC, R14)
    c.mov_l(ind(R14), R2)
    c.call(hex32_pc)
    c.store_ascii(R1, R4, " OFF=")
    c.mov_l(R9, R2)
    c.call(hex32_pc)
    c.store_ascii(R1, R4, "\r\nJEDEC=")
    c.mov_l(S_DIAG_JEDEC, R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, " ")
    c.mov_l(S_DIAG_JEDEC, R14)
    c.movu_b(disp(R14, 1), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, " ")
    c.mov_l(S_DIAG_JEDEC, R14)
    c.movu_b(disp(R14, 2), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, " ST=")
    c.mov_l(S_DIAG_JEDEC, R14)
    c.movu_b(disp(R14, 3), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, "\r\nSD=")
    c.mov_l(S_API, R14)
    c.mov_l(ind(R14), R14)
    c.mov_l(disp(R14, API_SD_STATE_ADDR), R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, " DF=")
    c.mov_l(S_DIAG_DF, R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, "\r\n")
    c.mov_l(R1, R7)
    c.mov_l(COPY_BUF, R2)
    c.sub(R2, R7)
    c.mov_l(sym["path_spi_err"], R1)
    c.mov_l(0x0601, R2)
    c.mov_l(S_FD, R3)
    c.mov_l(0, R4)
    call_api(API_FN_FS_OPEN)
    c.cmp(0, R1)
    c.bne("st_spi_err_done")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(COPY_BUF, R2)
    c.mov_l(R7, R3)
    c.mov_l(S_OUT, R4)
    call_api(API_FN_FS_WRITE)
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    call_api(API_FN_FS_CLOSE)
    c.label("st_spi_err_done")
    c.mov_l(R10, R1)
    c.sub(R9, R1)
    c.mov_l(S_DONE, R14)
    c.mov_l(ind(R14), R2)
    c.add(R2, R1)
    c.mov_l(R1, ind(R14))
    c.bra("st_next_file", wide=True)

    # MODE_EEPROM
    c.label("st_rd_eeprom")
    c.mov_l(R9, R1)
    c.mov_l(COPY_BUF, R2)
    c.mov_l(R11, R3)
    call_api(API_FN_EEPROM_READ)
    c.cmp(0, R1)
    c.beq("st_write_sd", wide=True)
    c.mov_l(S_OP_RC, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(ERR_EEPROM_READ, R7)
    c.bra("st_close_err", wide=True)

    # MODE_DIRECT
    c.label("st_rd_direct")
    c.mov_l(ind(R8), R2)
    c.add(R9, R2)
    c.bra("st_write_sd_buf", wide=True)

    # MODE_FCU (enable FCURAME=0xC403, copy from 0xFEFFF000 + S_OFF, restore FCURAME=0xC400)
    c.label("st_rd_fcu")
    c.mov_l(FACI_BASE + 0x44, R14)
    c.mov_l(0xC403, R3)
    c.mov_w(R3, ind(R14))
    c.mov_l(ind(R8), R2)
    c.add(R9, R2)
    c.mov_l(COPY_BUF, R1)
    c.mov_l(R11, R3)
    c.smovf()
    c.mov_l(0xC400, R3)
    c.mov_w(R3, ind(R14))
    c.bra("st_write_sd", wide=True)

    # MODE_DIAG
    c.label("st_rd_diag")
    c.call(diag_pc)

    # Write chunk to SD
    c.label("st_write_sd")
    c.mov_l(COPY_BUF, R2)
    c.label("st_write_sd_buf")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(R11, R3)
    c.mov_l(S_OUT, R4)
    c.mov_l(0, R14)
    c.mov_l(R14, ind(R4))
    call_api(API_FN_FS_WRITE)
    c.mov_l(S_OP_RC, R14)
    c.mov_l(R1, ind(R14))
    c.cmp(0, R1)
    c.bne("st_wr_failed")
    c.mov_l(S_OUT, R14)
    c.mov_l(ind(R14), R1)
    c.cmp(R11, R1)
    c.beq("st_wr_ok")
    # A successful return with fewer bytes is still an incomplete dump.
    c.mov_l(0xFFFFFFFF, R1)
    c.mov_l(S_OP_RC, R14)
    c.mov_l(R1, ind(R14))
    c.label("st_wr_failed")
    c.mov_l(ERR_WRITE, R7)
    c.label("st_close_err")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    call_api(API_FN_FS_CLOSE)
    c.label("st_err_cleanup")
    c.mov_l(S_FD_OPEN, R14)
    c.mov_b(0, ind(R14))
    c.mov_l(S_SPI, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("st_wr_err_done")
    c.call(spi_td_pc)
    c.label("st_wr_err_done")
    c.mov_l(REG_PORTF_PODR, R14)
    c.bclr(5, ind(R14))
    c.mov_l(S_ERR, R14)
    c.mov_b(R7, ind(R14))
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
    call_api(API_FN_FS_CLOSE)
    c.cmp(0, R1)
    c.beq("st_close_ok")
    c.mov_l(S_OP_RC, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(ERR_WRITE, R7)
    c.bra("st_err_cleanup", wide=True)
    c.label("st_close_ok")
    c.mov_l(S_FD_OPEN, R14)
    c.mov_b(0, ind(R14))
    # If DIAG.BIN (fidx==0) had a Data Flash Blank Check error, write C:\ID-52\Dump\DF_DIAG.ERR
    c.mov_l(S_FIDX, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.bne("st_chk_spi_td", wide=True)
    c.mov_l(S_DIAG_DF, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("st_chk_spi_td", wide=True)
    c.mov_l(COPY_BUF, R1)
    c.store_ascii(R1, R4, "TARGET: DIAG.BIN (DATA FLASH BLANK CHECK)\r\nERROR: FACI BLANK CHECK FAILED\r\nRC=")
    c.mov_l(S_DIAG_DF, R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, " BLK=")
    c.mov_l(S_DF_BLK, R14)
    c.movu_w(ind(R14), R2)
    c.call(hex16_pc)
    c.store_ascii(R1, R4, "\r\nFASTAT=")
    c.mov_l(S_DF_FASTAT, R14)
    c.movu_b(ind(R14), R2)
    c.call(hex8_pc)
    c.store_ascii(R1, R4, " FSTATR=")
    c.mov_l(S_DF_FSTATR, R14)
    c.mov_l(ind(R14), R2)
    c.call(hex32_pc)
    c.store_ascii(R1, R4, "\r\nFENTRYR=")
    c.mov_l(S_DF_FENTRYR, R14)
    c.movu_w(ind(R14), R2)
    c.call(hex16_pc)
    c.store_ascii(R1, R4, " FPCKAR=")
    c.mov_l(S_DF_FPCKAR, R14)
    c.movu_w(ind(R14), R2)
    c.call(hex16_pc)
    c.store_ascii(R1, R4, "\r\n")
    c.mov_l(R1, R7)
    c.mov_l(COPY_BUF, R2)
    c.sub(R2, R7)
    c.mov_l(sym["path_df_err"], R1)
    c.mov_l(0x0601, R2)
    c.mov_l(S_FD, R3)
    c.mov_l(0, R4)
    call_api(API_FN_FS_OPEN)
    c.cmp(0, R1)
    c.bne("st_chk_spi_td")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    c.mov_l(COPY_BUF, R2)
    c.mov_l(R7, R3)
    c.mov_l(S_OUT, R4)
    call_api(API_FN_FS_WRITE)
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    call_api(API_FN_FS_CLOSE)
    c.label("st_chk_spi_td")
    c.mov_l(S_SPI, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("st_next_file")
    c.call(spi_td_pc)
    c.label("st_next_file")
    c.mov_l(S_DONE_CNT, R14)
    c.movu_b(ind(R14), R1)
    c.add(1, R1)
    c.mov_b(R1, ind(R14))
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
    call_api(API_FN_FS_CLOSE)
    c.mov_l(S_FD_OPEN, R14)
    c.mov_b(0, ind(R14))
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
    c.popm(R6, R12)
    c.rts()

    # =========================================================================
    # 9. ABI v1 Entry Point: on_render(R1 = &HostApiTable)
    # =========================================================================
    c.label("on_render")
    off_on_render = c.pc
    c.mov_l(S_API, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(ST_MKDIR, R1)
    c.bltu("or_render")
    c.cmp(ST_DONE, R1)
    c.bgeu("or_render")
    c.call(step_pc)
    c.label("or_render")
    c.call(render_pc)
    # Request cooperative next-frame tick while active (ST_MKDIR..ST_COPY)
    c.mov_l(S_STATE, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(ST_MKDIR, R1)
    c.bltu("or_ret")
    c.cmp(ST_DONE, R1)
    c.bgeu("or_ret")
    call_api(API_FN_REQUEST_TICK)
    c.label("or_ret")
    c.rts()

    # =========================================================================
    # 10. ABI v1 Entry Point: on_key(R1=row0, R2=row1, R3=row2) -> R1 (0/1/2)
    # =========================================================================
    c.label("on_key")
    off_on_key = c.pc
    # Remap to R4=row0 (LEFT=b1, MENU=b2), R1=row1 (DOWN=b0, ENT=b1, UP=b2), R3=row2 (RIGHT=b1, VFO=b2)
    c.mov_l(R1, R4)
    c.mov_l(R2, R1)

    c.mov_l(S_STATE, R5)
    c.movu_b(ind(R5), R5)
    c.cmp(ST_CONFIRM, R5)
    c.beq("kh_st_confirm")
    c.cmp(ST_DONE, R5)
    c.bltu("kh_st_run")
    c.bra("kh_st_end", wide=True)

    # Running (ST_MKDIR..ST_COPY): [VFO] requests clean abort
    c.label("kh_st_run")
    c.btst(2, R3)
    c.beq("ok_noop", wide=True)
    c.mov_l(S_ABORT, R5)
    c.mov_b(1, ind(R5))
    c.bra("ok_noop", wide=True)

    # --- ST_CONFIRM ---
    c.label("kh_st_confirm")
    c.btst(2, R1)                            # [UP] -> cursor up
    c.beq("kh_chk_down")
    c.mov_l(S_CURSOR, R5)
    c.movu_b(ind(R5), R2)
    c.cmp(0, R2)
    c.beq("ok_noop", wide=True)
    c.sub(1, R2)
    c.mov_b(R2, ind(R5))
    c.mov_l(S_TOP, R5)
    c.movu_b(ind(R5), R3)
    c.cmp(R3, R2)
    c.bltu("kh_up_scroll")
    c.bra("ok_redraw", wide=True)
    c.label("kh_up_scroll")
    c.mov_b(R2, ind(R5))
    c.bra("ok_redraw", wide=True)

    c.label("kh_chk_down")
    c.btst(0, R1)                            # [DOWN] -> cursor down
    c.beq("kh_chk_right")
    c.mov_l(S_CURSOR, R5)
    c.movu_b(ind(R5), R2)
    c.add(1, R2)
    c.cmp(TARGET_COUNT, R2)
    c.bltu("kh_dn_ok")
    c.bra("ok_noop", wide=True)
    c.label("kh_dn_ok")
    c.mov_b(R2, ind(R5))
    c.mov_l(S_TOP, R5)
    c.movu_b(ind(R5), R3)
    c.add(VISIBLE_ROWS, R3, R14)
    c.cmp(R14, R2)
    c.bgeu("kh_dn_scroll")
    c.bra("ok_redraw", wide=True)
    c.label("kh_dn_scroll")
    c.mov_l(R2, R3)
    c.sub(VISIBLE_ROWS - 1, R3)
    c.mov_b(R3, ind(R5))
    c.bra("ok_redraw", wide=True)

    c.label("kh_chk_right")
    c.btst(1, R3)                            # [RIGHT] -> toggle highlighted item
    c.beq("kh_chk_left")
    c.mov_l(S_CURSOR, R5)
    c.movu_b(ind(R5), R2)
    c.mov_l(1, R14)
    c.shll(R2, R14)
    c.mov_l(S_SEL_MASK, R5)
    c.movu_w(ind(R5), R2)
    c.xor(R14, R2)
    c.mov_w(R2, ind(R5))
    c.bra("ok_redraw", wide=True)

    c.label("kh_chk_left")
    c.btst(1, R4)                            # [LEFT] -> cycle preset NVM -> ALL -> NONE -> NVM
    c.beq("kh_chk_ent")
    c.mov_l(S_SEL_MASK, R5)
    c.movu_w(ind(R5), R2)
    c.mov_l(MASK_NVM, R14)
    c.cmp(R14, R2)
    c.bne("kh_pr_chk_all")
    c.mov_l(MASK_ALL, R2)
    c.bra("kh_pr_store")
    c.label("kh_pr_chk_all")
    c.mov_l(MASK_ALL, R14)
    c.cmp(R14, R2)
    c.bne("kh_pr_to_nvm")
    c.mov_l(0, R2)
    c.bra("kh_pr_store")
    c.label("kh_pr_to_nvm")
    c.mov_l(MASK_NVM, R2)
    c.label("kh_pr_store")
    c.mov_w(R2, ind(R5))
    c.bra("ok_redraw", wide=True)

    c.label("kh_chk_ent")
    c.btst(1, R1)                            # [ENT] -> start dump (if >= 1 selected)
    c.beq("kh_chk_menu")
    c.mov_l(S_SEL_MASK, R5)
    c.movu_w(ind(R5), R2)
    c.cmp(0, R2)
    c.beq("ok_noop")
    c.mov_l(S_STATE, R5)
    c.mov_b(ST_MKDIR, ind(R5))
    c.bra("ok_redraw")

    c.label("kh_st_end")
    c.btst(1, R1)                            # [ENT] -> exit
    c.bne("ok_exit")
    c.label("kh_chk_menu")
    c.btst(2, R4)                            # [MENU] -> toggle OSIS
    c.beq("kh_chk_vfo_exit")
    c.mov_l(S_OSIS_SHOW, R5)
    c.movu_b(ind(R5), R2)
    c.mov_l(1, R3)
    c.sub(R2, R3)
    c.mov_b(R3, ind(R5))
    c.bra("ok_redraw")

    c.label("kh_chk_vfo_exit")
    c.btst(2, R3)                            # [VFO] -> exit
    c.beq("ok_noop")

    c.label("ok_exit")
    c.mov_l(2, R1)
    c.rts()

    c.label("ok_redraw")
    c.mov_l(1, R1)
    c.rts()

    c.label("ok_noop")
    c.mov_l(0, R1)
    c.rts()

    # =========================================================================
    # 11. ABI v1 Entry Point: on_exit(R1 = &HostApiTable, R2 = reason)
    #     Closes any active dump FD, releases SCIFA10/SPI pins, clears green LED.
    # =========================================================================
    c.label("on_exit")
    off_on_exit = c.pc
    c.mov_l(S_API, R14)
    c.mov_l(R1, ind(R14))
    c.mov_l(S_FD_OPEN, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("ox_chk_spi")
    c.mov_l(S_FD, R14)
    c.mov_l(ind(R14), R1)
    call_api(API_FN_FS_CLOSE)
    c.mov_l(S_FD_OPEN, R14)
    c.mov_b(0, ind(R14))
    c.label("ox_chk_spi")
    c.mov_l(S_SPI, R14)
    c.movu_b(ind(R14), R1)
    c.cmp(0, R1)
    c.beq("ox_clr_led")
    c.call(spi_td_pc)
    c.label("ox_clr_led")
    c.mov_l(REG_PORTF_PODR, R14)
    c.bclr(5, ind(R14))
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
        "bar_pc": bar_pc,
        "calc_sel_pc": calc_sel_pc,
        "osis_pc": osis_pc,
        "diag_pc": diag_pc,
        "render_pc": render_pc,
        "step_pc": step_pc,
        "spi_td_pc": spi_td_pc,
        "nor_id_pc": nor_id_pc,
        "spi_id_pc": spi_id_pc,
        "df_bc_pc": df_bc_pc,
    }
    return rx_code, rodata, info


def build_sd_dump_app_with_info() -> tuple[bytes, dict[str, int]]:
    """Build ``SD_DUMP.APP`` binary using two-pass linking, returning ``(blob, info)``."""
    p1_code, p1_ro, _ = _assemble(APP_LOAD_BASE + 0x1000, APP_LOAD_BASE + 0x1800)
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
        required_caps=(
            CAP_CORE_UI
            | CAP_TICK
            | CAP_FS_READ
            | CAP_FS_WRITE
            | CAP_EEPROM
            | CAP_SPI_FLASH
        ),
        app_ver=APP_VER,
    )
    return blob, info


def build_sd_dump_app() -> bytes:
    """Build and return the complete ``SD_DUMP.APP`` binary (ABI v1)."""
    blob, _ = build_sd_dump_app_with_info()
    return blob


def main() -> None:
    parser = argparse.ArgumentParser(description="Build SD_DUMP.APP for ID-52E sd_loader")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=SD_APPS / "SD_DUMP.APP",
        help="Output .APP path (default: %(default)s)",
    )
    args = parser.parse_args()
    blob, info = build_sd_dump_app_with_info()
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
