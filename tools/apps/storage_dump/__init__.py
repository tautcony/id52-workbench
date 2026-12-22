"""ID-52E Storage Dump App Hub module (supports v1.22 / v1.23 / v1.25 / v1.26 / v1.27).

Dumps all RX71M-accessible non-volatile storage regions to `C:\\ID-52\\Dump\\` on the
microSD card using native GRP_FS synchronous file APIs, requiring zero component4 NOR
storage and zero external assets.

Launch path on the radio:
    SET -> Others -> Information -> App Hub -> Dump: ON -> Start Dump -> [ENT]

Dumped files (8 non-volatile files, 38,600,768 B / ~36.81 MiB total):
    1. CODE_LO.BIN   (2 MiB)   0xFFC00000..0xFFDFFFFF  RX71M Code Flash lower half
    2. CODE_HI.BIN   (2 MiB)   0xFFE00000..0xFFFFFFFF  RX71M Code Flash upper half
    3. DATAFLSH.BIN  (64 KiB)  0x00100000..0x0010FFFF  RX71M Data Flash (sets DFLCTL=1)
    4. OPT_MEM.BIN   (64 B)    0x00120040..0x0012007F  RX71M Option-Setting Memory
    5. NOR_P0.BIN    (16 MiB)  0x05000000..0x05FFFFFF  IC27 Parallel NOR Page 0 (PG4=0)
    6. NOR_P1.BIN    (16 MiB)  0x05000000..0x05FFFFFF  IC27 Parallel NOR Page 1 (PG4=1, IRQ-safe)
    7. SPI_NOR.BIN   (512 KiB) IC20 EN25Q40B via SCIFA10 (with full pin release teardown)
    8. EEPROM.BIN    (256 KiB) IC31+IC32 via native eeprom_read
"""

from __future__ import annotations

from dataclasses import dataclass
from struct import pack

from tools._id52 import dat
from tools.apps import app_hub as hub
from tools.apps import fw_resolve
from tools.apps.rx_asm import BASE, RxCode, branch, mov
from tools.apps.storage_dump.font8x8 import build_font_blob

APP_VER = 0x00010000  # v1.0.0
CODE_RESERVE = 0x1000  # 4 KiB slot in component1 Code Pool

# Scratchpad split (Zone 3: 0x5FD40..0x67D3F, 32 KiB)
COPY_BUF = hub.SCRATCHPAD_ADDR          # 0x5FD40..0x63D3F (16 KiB copy chunk buffer)
CHUNK_SIZE = 0x4000                     # 16 KiB per SD write
CHUNKS_PER_TICK = 16                    # 256 KiB per UI refresh (smooth progress & responsive cancel)
LCD_BUF = hub.SCRATCHPAD_ADDR + 0x4000  # 0x63D40..0x67D3F (16 KiB; 320x16 RGB565 = 10,240 B)

# Hardware registers (RX71M)
REG_MSTPCRC = 0x00080018    # bit 1 = SCIFA10 module stop; PRCR is at +998 (0x803FE)
REG_PORT1_PDR = 0x0008C001  # bit 6 = SPI CS# direction
REG_PORTG_PDR = 0x0008C010  # bit 4 = YOBI1 (IC27 A23) direction
REG_PORTF_PODR = 0x0008C02F # bit 5 = green LED
REG_PORTG_PODR = 0x0008C030 # bit 4 = YOBI1 (IC27 A23: 0=Page 0, 1=Page 1)
REG_DFLCTL = 0x007FC090     # bit 0 = DFLEN (Data Flash read enable)

# Target read modes
MODE_MEM = 0
MODE_NOR_P1 = 1
MODE_SPI = 2
MODE_EEPROM = 3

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

# Zone 2 RAM state layout (36 bytes)
SD_STATE_SIZE = 36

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
)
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
        add_cstr(f"label_{i}", f"[{i + 1}/{len(DUMP_TARGETS)}] {tgt.filename}")

    add_cstr("title", "ID-52 STORAGE DUMP v1.0")
    add_cstr("dest", "DIR: C:\\ID-52\\Dump")
    add_cstr("info", f"{len(DUMP_TARGETS)} FILES ({TOTAL_DUMP_BYTES // 1024} KB TOTAL)")
    add_cstr("confirm", "[ENT] START     [VFO] EXIT")
    add_cstr("running", "DUMPING...      [VFO] STOP")
    add_cstr("done", f"ALL {len(DUMP_TARGETS)} FILES SAVED TO SD!")
    add_cstr("err_open", "ERR: OPEN FAILED")
    add_cstr("err_write", "ERR: SD WRITE FAILED")
    add_cstr("err_abort", "STOPPED BY USER")
    add_cstr("exit_hint", "PRESS [VFO] OR [ENT] EXIT")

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

    c = RxCode(rx, code_off)

    # =========================================================================
    # 1. blit_strip(R1 = y) -- blits 320x16 RGB565 from LCD_BUF to (0, y)
    # =========================================================================
    c.label("blit_strip")
    blit_pc = c.pc
    c.emit("6040")                           # SUB #4, R0 (Point {u16 x, u16 y})
    c.emit("6602 d302 9009")                 # x=0 ([R0]), y=R1 (2[R0])
    c.emit("754110 fb2a4001 ef03", mov(4, LCD_BUF))  # h=16, w=320, R3=R0, R4=LCD_BUF
    c.call(p.fn_11023d)
    c.emit("6240 02")                        # ADD #4, R0 ; RTS

    # =========================================================================
    # 2. fill_strip(R1 = rgb565) -- fills 320x16 LCD_BUF with R1 via SSTR.W
    # =========================================================================
    c.label("fill_strip")
    fill_pc = c.pc
    c.emit("ef12", mov(1, LCD_BUF), mov(3, 320 * 16), "7f89 02")  # SSTR.W ; RTS

    # =========================================================================
    # 3. draw_text(R1 = cstr, R2 = y, R3 = fg_rgb565, R4 = bg_rgb565)
    #    Renders 8x16 crisp monospace ASCII line into LCD_BUF and blits at y.
    # =========================================================================
    c.label("draw_text")
    text_pc = c.pc
    c.emit("6e6d")                           # PUSHM R6-R13
    c.emit("ef16 ef27 ef38 ef41")            # R6=cstr, R7=y, R8=fg, R1=bg
    c.call(fill_pc)
    c.emit("6689")                           # R9 = x = 8
    c.label("dt_ch")
    c.emit("fd286a 610a")                    # R10 = *R6++ (u8) ; CMP #0, R10
    c.jw("beq", "dt_blit")
    c.emit("fb1a3801 4719")                  # CMP #312, R9 (right margin)
    c.jw("beq", "dt_blit")
    c.emit("755a20")                         # CMP #0x20, R10
    c.jump(0x23, "dt_sp")                    # BLTU -> space
    c.emit("755a80")                         # CMP #0x80, R10
    c.jump(0x23, "dt_ok")                    # BLTU -> ok
    c.label("dt_sp")
    c.emit("754a20")                         # R10 = ' '
    c.label("dt_ok")
    c.emit("71aae0 6c3a", mov(1, sym["font"]), "4b1a")  # R10 = font + (ch-0x20)*8
    c.emit("660b")                           # R11 = row = 0
    c.label("dt_row")
    c.emit("fecab5")                         # R5 = glyph[R11]
    # dst = LCD_BUF + (row * 2 * 320 + x) * 2 = LCD_BUF + row * 1280 + x * 2
    c.emit("efb1 76110005", mov(2, LCD_BUF), "4b21 ef92 6c12 4b21")
    c.emit("660c")                           # R12 = col = 0
    c.label("dt_col")
    c.emit("ef52 fd60c2 6412 6102")          # R2 = (R5 >> R12) & 1 (LSB = leftmost)
    c.jump(0x20, "dt_nopix")
    c.emit("d318")                           # MOV.W R8, [R1]
    c.emit("72128002 d328")                  # R2 = R1 + 640 ; MOV.W R8, [R2]
    c.label("dt_nopix")
    c.emit("6221 621c 618c")                 # R1 += 2 ; col++ ; CMP #8, col
    c.jump(0x23, "dt_col")
    c.emit("621b 618b")                      # row++ ; CMP #8, row
    c.jump(0x23, "dt_row")
    c.emit("6289")                           # x += 8
    c.jw("bra", "dt_ch")
    c.label("dt_blit")
    c.emit("ef71")                           # R1 = y
    c.call(blit_pc)
    c.emit("6f6d 02")                        # POPM R6-R13 ; RTS

    # =========================================================================
    # 4. draw_bar(R1 = fill_px 0..304, R2 = y)
    # =========================================================================
    c.label("draw_bar")
    bar_pc = c.pc
    c.emit("6e69")                           # PUSHM R6-R9
    c.emit("ef16 ef27")                      # R6 = fill_px, R7 = y
    c.emit(mov(1, COL_BG))
    c.call(fill_pc)
    c.emit("6628")                           # R8 = row = 2
    c.label("db_row")
    c.emit("ef81 76118002", mov(2, LCD_BUF + 16), "4b21")
    c.emit("6609")                           # R9 = px = 0
    c.label("db_px")
    c.emit("4769")                           # CMP R6, R9 (px < fill_px?)
    c.jump(0x22, "db_gray")                  # BGEU -> gray
    c.emit(mov(2, COL_GREEN))
    c.jump(0x2E, "db_put")
    c.label("db_gray")
    c.emit(mov(2, COL_GRAY))
    c.label("db_put")
    c.emit("fd2112 6219 fb2a3001 4729")      # MOV.W R2, [R1+] ; px++ ; CMP #304, px
    c.jump(0x23, "db_px")
    c.emit("6218 61e8")                      # row++ ; CMP #14, row
    c.jump(0x23, "db_row")
    c.emit("ef71")                           # R1 = y
    c.call(blit_pc)
    c.emit("6f69 02")                        # POPM R6-R9 ; RTS

    # =========================================================================
    # 4b. fmt_hex8 / fmt_hex32(R1 = dst, R2 = val) -> R1 = advanced dst
    # =========================================================================
    c.label("fmt_hex8")
    hex8_pc = c.pc
    c.emit("6d82 6623")                      # SHLL #24, R2 ; R3 = 2 nibbles
    c.jump(0x2E, "fh_loop")
    c.label("fmt_hex32")
    hex32_pc = c.pc
    c.emit("6683")                           # R3 = 8 nibbles
    c.label("fh_loop")
    c.emit("ef24 69c4 61a4")                 # R4 = R2 >> 28 ; CMP #10, R4
    c.jump(0x23, "fh_dig")
    c.emit("6274")                           # R4 += 7 ('A'-'0'-10)
    c.label("fh_dig")
    c.emit("714430 fd2014")                  # R4 += '0' ; MOV.B R4, [R1+]
    c.emit("6c42 6013")                      # R2 <<= 4 ; R3 -= 1
    c.jump(0x21, "fh_loop")
    c.emit("02")                             # RTS

    # =========================================================================
    # 5. render_ui() -- draws full 320x280 Storage Dump status screen
    # =========================================================================
    c.label("render_ui")
    render_pc = c.pc
    c.emit("6e69")                           # PUSHM R6-R9
    c.emit(mov(1, COL_BG))
    c.call(fill_pc)
    c.emit("6606")                           # R6 = y = 0
    c.label("ru_clr")
    c.emit("ef61")
    c.call(blit_pc)
    c.emit("716610 fb1a1001 4716")           # y += 16 ; CMP #272, y
    c.jump(0x23, "ru_clr")
    c.emit(mov(1, 264))
    c.call(blit_pc)

    # Header & static info
    c.emit(mov(1, sym["title"]), "754210", mov(3, COL_WHITE), mov(4, COL_HDR_BG))
    c.call(text_pc)
    c.emit(mov(1, sym["dest"]), "754230", mov(3, COL_CYAN), mov(4, COL_BG))
    c.call(text_pc)
    c.emit(mov(1, sym["info"]), "754248", mov(3, COL_MUTED), mov(4, COL_BG))
    c.call(text_pc)

    # Branch on S_STATE (skip progress bar on ST_ERROR so hex diagnostics fit cleanly)
    c.emit(mov(6, S_STATE), "5866")
    c.emit("6166")
    c.jw("beq", "ru_error")

    # Progress bar: fill_px = (DONE_BYTES >> 10) * 304 / (TOTAL_DUMP_BYTES >> 10)
    c.emit(mov(1, S_DONE), "ec11 68a1")      # R1 = DONE_KB
    c.emit(mov(2, 304), "4f21")
    c.emit(mov(2, TOTAL_DUMP_BYTES >> 10), "fc2721")  # DIVU R2, R1
    c.emit(mov(2, 304), "4721")
    c.jump(0x25, "ru_bar_ok")
    c.emit("ef21")
    c.label("ru_bar_ok")
    c.emit("754298")                         # y = 152 (0x98)
    c.call(bar_pc)

    c.emit("6116")
    c.jw("beq", "ru_confirm")
    c.emit("6156")
    c.jw("beq", "ru_done")

    # Running (2, 3, 4)
    c.emit(mov(1, S_FIDX), f"5811 61{len(DUMP_TARGETS):x}1")
    c.jump(0x22, "ru_run_hint")
    c.emit("6c41", mov(2, sym["target_tbl"]), "4b21")
    c.emit("5d1107", mov(2, data_va), "4b21")  # label_va = data_va + 14[R1]
    c.emit("754278", mov(3, COL_YELLOW), mov(4, COL_BG))
    c.call(text_pc)
    c.label("ru_run_hint")
    c.emit(mov(1, sym["running"]), "7542c8", mov(3, COL_WHITE), mov(4, COL_BG))
    c.call(text_pc)
    c.jw("bra", "ru_ret")

    c.label("ru_confirm")
    c.emit(mov(1, sym["confirm"]), "7542c8", mov(3, COL_GREEN), mov(4, COL_BG))
    c.call(text_pc)
    c.jw("bra", "ru_ret")

    c.label("ru_done")
    c.emit(mov(1, sym["done"]), "754278", mov(3, COL_GREEN), mov(4, COL_BG))
    c.call(text_pc)
    c.emit(mov(1, sym["exit_hint"]), "7542c8", mov(3, COL_WHITE), mov(4, COL_BG))
    c.call(text_pc)
    c.jw("bra", "ru_ret")

    c.label("ru_error")
    c.emit(mov(1, S_ERR), "5817")            # R7 = S_ERR
    c.emit("6117")
    c.jump(0x20, "ru_e1")
    c.emit("6127")
    c.jump(0x20, "ru_e2")
    c.emit(mov(1, sym["err_abort"]))
    c.jump(0x2E, "ru_eshow")
    c.label("ru_e1")
    c.emit(mov(1, sym["err_open"]))
    c.jump(0x2E, "ru_eshow")
    c.label("ru_e2")
    c.emit(mov(1, sym["err_write"]))
    c.label("ru_eshow")
    c.emit("754278", mov(3, COL_RED), mov(4, COL_BG))
    c.call(text_pc)
    # Show raw GRP_FS hex diagnostics for ERR_OPEN / ERR_WRITE
    c.emit("6137")
    c.jw("beq", "ru_ehint")
    # Line 1 (y=0x90): "MK=XXXXXXXX OP=XXXXXXXX"
    c.emit(mov(1, COPY_BUF))
    c.emit("75444d fd2014 75444b fd2014 75443d fd2014")  # "MK="
    c.emit(mov(14, S_MK_RC), "ece2")
    c.call(hex32_pc)
    c.emit("754420 fd2014 75444f fd2014 754450 fd2014 75443d fd2014")  # " OP="
    c.emit(mov(14, S_OP_RC), "ece2")
    c.call(hex32_pc)
    c.emit("6604 fd2014")                    # NUL
    c.emit(mov(1, COPY_BUF), "754290", mov(3, COL_YELLOW), mov(4, COL_BG))
    c.call(text_pc)
    # Line 2 (y=0xA8): "SD=XX F=XX"
    c.emit(mov(1, COPY_BUF))
    c.emit("754453 fd2014 754444 fd2014 75443d fd2014")  # "SD="
    c.emit(mov(14, p.ram_sd_state), "58e2")
    c.call(hex8_pc)
    c.emit("754420 fd2014 754446 fd2014 75443d fd2014")  # " F="
    c.emit(mov(14, S_FIDX), "58e2")
    c.call(hex8_pc)
    c.emit("6604 fd2014")                    # NUL
    c.emit(mov(1, COPY_BUF), "7542a8", mov(3, COL_CYAN), mov(4, COL_BG))
    c.call(text_pc)
    c.label("ru_ehint")
    c.emit(mov(1, sym["exit_hint"]), "7542c8", mov(3, COL_WHITE), mov(4, COL_BG))
    c.call(text_pc)

    c.label("ru_ret")
    c.emit("6f69 02")                        # POPM R6-R9 ; RTS

    # =========================================================================
    # 6. spi_teardown() -- exact SCIFA10 & pin release sequence from stock fw
    # =========================================================================
    c.label("spi_teardown")
    spi_td_pc = c.pc
    c.emit("6e69")                           # PUSHM R6-R9
    c.emit(mov(14, REG_MSTPCRC))
    c.emit("fae9f3010ba5")                   # MOV.W #0xA50B, 998[R14] (PRCR unlock)
    c.emit("f0e1")                           # BSET #1, [R14] (stop SCIFA10)
    c.emit("fae9f30100a5")                   # MOV.W #0xA500, 998[R14] (PRCR lock)
    c.emit(mov(14, REG_PORT1_PDR), "f0ee")   # BCLR #6, [PORT1.PDR]
    c.emit("fb7a0308 fb8a0608 fb9a0708")     # R7=0x803, R8=0x806, R9=0x807
    c.emit("6606")
    for reg in (7, 8, 9):
        c.emit(f"ef{reg}1 ef62")
        c.call(p.fn_spi_pin_a)
    for mode_val in (6, 3):
        c.emit(f"66{mode_val}6")
        for reg in (7, 8, 9):
            c.emit(f"ef{reg}1 ef62")
            c.call(p.fn_spi_pin_b)
    c.emit(mov(14, S_SPI), "f8e400")
    c.emit("6f69 02")

    # =========================================================================
    # 7. fs_mkdir(R1 = path_cstr) -> R1 = raw 32-bit GRP_FS return code
    #    Passes a zeroed 60-byte grp_fs_attr_t buffer at COPY_BUF (64B-aligned).
    # =========================================================================
    c.label("do_mkdir")
    mkdir_pc = c.pc
    c.emit("7ea6 ef16")                      # PUSH.L R6 ; R6 = path
    c.emit(mov(1, COPY_BUF), "6602 754340 7f88")  # memset(COPY_BUF, 0, 64)
    c.emit("ef61 6602", mov(3, COPY_BUF))    # R1 = path, R2 = 0, R3 = COPY_BUF
    c.call(p.fn_fs_mkdir_submit)
    c.emit("754246")
    c.call(p.fn_fs_wait)
    c.emit("7eb6 02")                        # POP R6 ; RTS

    # =========================================================================
    # 8. step_dump() -- advances active dump state machine
    # =========================================================================
    c.label("step_dump")
    step_pc = c.pc
    c.emit("6e6c")                           # PUSHM R6-R12
    c.call(p.ss_backlight)
    c.emit(mov(14, S_STATE), "58e6")

    # --- ST_MKDIR (2) ---
    c.emit("6126")
    c.jw("bne", "st_chk_open")
    c.emit(mov(1, sym["dir_root"]))
    c.call(mkdir_pc)
    c.emit(mov(1, sym["dir_dump"]))
    c.call(mkdir_pc)
    c.emit(mov(14, S_MK_RC), "e3e1")         # record raw mkdir("C:\ID-52\Dump") rc
    c.emit(mov(14, S_OP_RC), "6601 e3e1")
    c.emit(mov(14, S_FIDX), "f8e400")
    c.emit(mov(14, S_ERR), "f8e400")
    c.emit(mov(14, S_ABORT), "f8e400")
    c.emit(mov(14, S_SPI), "f8e400")
    c.emit(mov(14, S_OFF), "6601 e3e1")
    c.emit(mov(14, S_DONE), "6601 e3e1")
    c.emit(mov(14, S_STATE), "f8e403")       # -> ST_OPEN
    c.jw("bra", "st_done_step")

    # --- ST_OPEN (3) ---
    c.label("st_chk_open")
    c.emit("6136")
    c.jw("bne", "st_chk_copy")
    c.emit(mov(14, S_ABORT), "58e1 6101")
    c.jw("bne", "st_abort_now")
    c.emit(mov(14, S_FIDX), "58e7")
    c.emit(f"61{len(DUMP_TARGETS):x}7")
    c.jump(0x23, "st_open_go")
    c.emit(mov(14, REG_PORTF_PODR), "f0ed")  # LED off
    c.emit(mov(14, S_STATE), "f8e405")       # -> ST_DONE
    c.jw("bra", "st_done_step")

    c.label("st_open_go")
    c.emit("ef78 6c48", mov(1, sym["target_tbl"]), "4b18")
    c.emit("ed8102 fb2a0106", mov(3, S_FD), "6604")  # R1=path, R2=0x0601, R3=&S_FD, R4=0
    c.call(p.fn_fs_open_submit)
    c.emit("754246")
    c.call(p.fn_fs_wait)
    c.emit(mov(14, S_OP_RC), "e3e1")         # record raw GRP_FS open rc
    c.emit("6101")
    c.jump(0x20, "st_open_ok")
    c.emit(mov(14, REG_PORTF_PODR), "f0ed")
    c.emit(mov(14, S_ERR), "f8e401")
    c.emit(mov(14, S_STATE), "f8e406")
    c.jw("bra", "st_done_step")

    c.label("st_open_ok")
    c.emit("59810d 7c01")
    c.jump(0x20, "st_no_dfl")
    c.emit(mov(14, REG_DFLCTL), "f8e401")
    c.label("st_no_dfl")
    c.emit("59810c 6121")
    c.jump(0x21, "st_no_spi_init")
    c.call(p.fn_spi_init)
    c.call(p.fn_spi_reset)
    c.emit(mov(14, S_SPI), "f8e401")
    c.label("st_no_spi_init")
    c.emit(mov(14, S_OFF), "6601 e3e1")
    c.emit(mov(14, S_STATE), "f8e404")       # -> ST_COPY
    c.jw("bra", "st_done_step")

    # --- ST_COPY (4) ---
    c.label("st_chk_copy")
    c.emit("6146")
    c.jw("bne", "st_done_step")
    c.emit("660c")                           # R12 = chunks_done_this_tick

    c.label("st_chunk_loop")
    c.emit(mov(14, S_ABORT), "58e1 6101")
    c.jw("bne", "st_close_abort")

    c.emit(mov(14, S_FIDX), "58e8 6c48", mov(1, sym["target_tbl"]), "4b18")
    c.emit(mov(14, S_OFF), "ece9", "ed8a01") # R9=S_OFF, R10=target.size
    c.emit("efab 439b")                      # R11 = remaining
    c.emit("610b")
    c.jw("beq", "st_file_done")
    c.emit(mov(1, CHUNK_SIZE), "471b")
    c.jump(0x25, "st_len_ok")
    c.emit("ef1b")
    c.label("st_len_ok")

    # Toggle green LED (PORTF.PODR bit 5)
    c.emit(mov(14, REG_PORTF_PODR), "f4e5")
    c.jump(0x20, "st_led_on")
    c.emit("f0ed")
    c.jump(0x2E, "st_led_done")
    c.label("st_led_on")
    c.emit("f0e5")
    c.label("st_led_done")

    # Dispatch read mode
    c.emit("59870c")
    c.emit("6117")
    c.jw("beq", "st_rd_nor_p1")
    c.emit("6127")
    c.jw("beq", "st_rd_spi")
    c.emit("6137")
    c.jw("beq", "st_rd_eeprom")

    # MODE_MEM (0)
    c.emit("ec82 4b92", mov(1, COPY_BUF), "efb3 7f8f")
    c.jw("bra", "st_write_sd")

    # MODE_NOR_P1 (1): IRQ-masked PG4=1 copy -> PG4=0 -> restore PSW
    c.label("st_rd_nor_p1")
    c.emit("fd6a07")                         # MVFC PSW, R7
    c.emit("7fb8")                           # CLRPSW I
    c.emit(mov(14, REG_PORTG_PDR), "f0e4")   # BSET #4, [PORTG.PDR]
    c.emit(mov(14, REG_PORTG_PODR), "f0e4")  # BSET #4, [PORTG.PODR] -> Page 1
    c.emit("ec82 4b92", mov(1, COPY_BUF), "efb3 7f8f")
    c.emit(mov(14, REG_PORTG_PODR), "f0ec")  # BCLR #4, [PORTG.PODR] -> Page 0
    c.emit("fd6870")                         # MVTC R7, PSW
    c.jw("bra", "st_write_sd")

    # MODE_SPI (2)
    c.label("st_rd_spi")
    c.emit("ef91 efb2", mov(3, COPY_BUF))
    c.call(p.fn_spi_read)
    c.jw("bra", "st_write_sd")

    # MODE_EEPROM (3)
    c.label("st_rd_eeprom")
    c.emit("ef91", mov(2, COPY_BUF), "efb3")
    c.call(p.fn_eeprom_read)

    # Write chunk to SD (raw submit + wait to preserve exact GRP_FS rc)
    c.label("st_write_sd")
    c.emit(mov(14, S_FD), "ece1", mov(2, COPY_BUF), "efb3", mov(4, S_OUT))
    c.call(p.fn_fs_write_submit)
    c.emit("754246")
    c.call(p.fn_fs_wait)
    c.emit(mov(14, S_OP_RC), "e3e1")         # record raw GRP_FS write rc
    c.emit("6101")
    c.jump(0x20, "st_wr_ok")
    c.emit(mov(14, S_FD), "ece1")
    c.call(p.fn_fs_close)
    c.emit(mov(14, S_SPI), "58e1 6101")
    c.jump(0x20, "st_wr_err_done")
    c.call(spi_td_pc)
    c.label("st_wr_err_done")
    c.emit(mov(14, REG_PORTF_PODR), "f0ed")
    c.emit(mov(14, S_ERR), "f8e402")
    c.emit(mov(14, S_STATE), "f8e406")
    c.jw("bra", "st_done_step")

    c.label("st_wr_ok")
    c.emit(mov(14, S_OFF), "ece1 4bb1 e3e1")
    c.emit(mov(14, S_DONE), "ece1 4bb1 e3e1")
    c.emit(mov(14, S_OFF), "ece1 47a1")
    c.jump(0x22, "st_file_done")
    c.emit("621c", f"755c{CHUNKS_PER_TICK:02x}")
    c.jw("bne", "st_chunk_loop")
    c.jw("bra", "st_done_step")

    c.label("st_file_done")
    c.emit(mov(14, S_FD), "ece1")
    c.call(p.fn_fs_close)
    c.emit(mov(14, S_SPI), "58e1 6101")
    c.jump(0x20, "st_next_file")
    c.call(spi_td_pc)
    c.label("st_next_file")
    c.emit(mov(14, S_FIDX), "58e1 6211 c3e1")
    c.emit(mov(14, S_STATE), "f8e403")
    c.jw("bra", "st_done_step")

    c.label("st_close_abort")
    c.emit(mov(14, S_FD), "ece1")
    c.call(p.fn_fs_close)
    c.emit(mov(14, S_SPI), "58e1 6101")
    c.jump(0x20, "st_abort_now")
    c.call(spi_td_pc)
    c.label("st_abort_now")
    c.emit(mov(14, REG_PORTF_PODR), "f0ed")
    c.emit(mov(14, S_ERR), "f8e403")
    c.emit(mov(14, S_STATE), "f8e406")

    c.label("st_done_step")
    c.emit(mov(14, S_SEQ), "58e1 6211 c3e1")
    c.emit("6f6c 02")

    # =========================================================================
    # 9. Keypad hook (chained via key_hook_next)
    # =========================================================================
    c.label("key_hook")
    key_hook_pc = c.pc
    c.hook(p.g2048_key_hook)
    c.emit(mov(6, S_STATE), "586e 610e")
    c.jw("bne", "kh_active")

    c.emit(mov(6, sym["trigger_sid"]), "5c6e")
    c.emit(mov(6, p.ram_screen), "5c6f 47ef")
    c.jump(0x21, "kh_chain")
    c.emit(mov(6, p.ram_menu_idx), "5c6e 610e")
    c.jump(0x21, "kh_chain")
    c.emit(mov(6, key_scan_row1), "586e 7c1e")
    c.jump(0x20, "kh_chain")
    c.emit(mov(6, key_prev_row1), "586e 7c1e")
    c.jump(0x21, "kh_chain")

    # Enter ST_CONFIRM
    c.emit(mov(6, S_STATE), "f86401")
    c.emit(mov(6, S_DONE), "660e e36e")
    c.emit(mov(6, S_ERR), "f86400")
    c.emit(mov(6, S_ABORT), "f86400")
    c.emit(mov(6, S_SEQ), "586e 621e c36e")
    c.emit(mov(6, key_scan_base), mov(7, S_PKEYS), "ec6e e37e")
    c.emit("6e15")
    c.call(p.fn_89b03)
    c.call(p.ss_backlight)
    c.emit("6f15")
    c.jw("bra", "kh_swallow")

    c.label("kh_chain")
    if key_hook_next is not None:
        c.emit(branch(c.pc, key_hook_next))
    else:
        c.emit(mov(6, p.g2048_key_ram))
        c.emit(branch(c.pc, p.g2048_key_hook + 6))

    c.label("kh_active")
    c.emit("6e15")
    c.emit(mov(6, key_scan_base), mov(7, S_PKEYS))
    c.emit("ec61 ec72 7e02 5321 6101")
    c.jump(0x20, "kh_no_bl")
    c.call(p.ss_backlight)
    c.label("kh_no_bl")

    c.emit("596101 597201 c77101 7e02 5321")  # R1 = row1 rising (ENT = bit 1)
    c.emit("596302 597402 c77302 7e04 5343")  # R3 = row2 rising (VFO = bit 2)
    c.emit("5864 c374 596403 c77403")

    c.emit(mov(5, S_STATE), "5855")
    c.emit("6115")
    c.jump(0x20, "kh_st_confirm")
    c.emit("6155")
    c.jump(0x22, "kh_st_end")

    # Running (2, 3, 4): VFO requests clean abort
    c.emit("7c23")
    c.jump(0x20, "kh_done")
    c.emit(mov(5, S_ABORT), "f85401")
    c.jump(0x2E, "kh_done")

    c.label("kh_st_confirm")
    c.emit("7c11")
    c.jump(0x20, "kh_chk_vfo_exit")
    c.emit(mov(5, S_STATE), "f85402")
    c.emit(mov(5, S_SEQ), "5854 6214 c354")
    c.call(p.fn_89b03)
    c.jump(0x2E, "kh_done")

    c.label("kh_st_end")
    c.emit("7c11")
    c.jump(0x21, "kh_do_exit")
    c.label("kh_chk_vfo_exit")
    c.emit("7c23")
    c.jump(0x20, "kh_done")
    c.label("kh_do_exit")
    c.emit(mov(5, S_STATE), "f85400")
    c.call(p.fn_89b03)

    c.label("kh_done")
    for fn_pc in on_activity_fns or ():
        c.call(fn_pc)
    c.emit("6f15")

    c.label("kh_swallow")
    c.emit(mov(6, key_scan_base), mov(7, key_prev_base), "ec6e e37e")
    c.emit("6f6a 02")

    # =========================================================================
    # 10. LCD compare & draw hooks (chained cleanly)
    # =========================================================================
    c.label("lcd_cmp_hook")
    lcd_cmp_pc = c.pc
    rx[p.ss_lcd_cmp : p.ss_lcd_cmp + 4] = branch(p.ss_lcd_cmp, lcd_cmp_pc, 5)
    c.emit(mov(14, S_STATE), "58ef")
    c.emit("610f")
    c.jump(0x21, "lc_active")
    c.emit("59e501 6105")
    c.jump(0x21, "lc_dirty")
    c.emit(branch(c.pc, lcd_cmp_next))

    c.label("lc_active")
    c.emit("612f")
    c.jump(0x23, "lc_chk_seq")
    c.emit("615f")
    c.jump(0x23, "lc_dirty")
    c.label("lc_chk_seq")
    c.emit("59e501 6105")
    c.jump(0x20, "lc_dirty")
    c.emit("59ef02 59e503 475f")
    c.jump(0x21, "lc_dirty")
    c.emit(branch(c.pc, lcd_cmp_next))
    c.label("lc_dirty")
    c.emit("6611 02")

    c.label("lcd_draw_hook")
    lcd_draw_pc = c.pc
    rx[p.ss_lcd_draw : p.ss_lcd_draw + 6] = branch(p.ss_lcd_draw, lcd_draw_pc) + b"\x03\x03"
    c.emit(mov(15, S_STATE), "58ff 610f")
    c.jump(0x21, "ld_dump")
    c.emit(mov(1, S_LAST), "5812 6102")
    c.jump(0x20, "ld_chain_next")
    c.emit("f81400", mov(8, 0xFFFF), "ef81")
    c.call(p.fn_12d808)
    c.emit("5b7e")
    c.label("ld_chain_next")
    if lcd_draw_next is not None:
        c.emit(branch(c.pc, lcd_draw_next))
    else:
        c.emit(mov(15, p.ss_lcd_draw_imm))
        c.emit(branch(c.pc, p.ss_lcd_draw + 6))

    c.label("ld_dump")
    c.emit(mov(1, S_LAST), "f81401")
    c.emit(mov(1, 0xFFFF))
    c.call(p.fn_12d808)
    # Advance one dump step when active (ST_MKDIR..ST_COPY = 2..4)
    c.emit(mov(15, S_STATE), "58ff")
    c.emit("612f")
    c.jump(0x23, "ld_render")                # < 2 (CONFIRM) -> just render
    c.emit("615f")
    c.jump(0x22, "ld_render")                # >= 5 (DONE/ERROR) -> just render
    c.call(step_pc)
    c.label("ld_render")
    c.call(render_pc)
    # If still running (2..4), re-wake the LCD task so it runs again after flush
    c.emit(mov(15, S_STATE), "58ff")
    c.emit("612f")
    c.jump(0x23, "ld_finish")
    c.emit("615f")
    c.jump(0x22, "ld_finish")
    c.call(p.fn_89b03)
    c.label("ld_finish")
    c.emit(mov(2, S_SEQ), "5822", mov(1, S_DSEQ), "c312")
    c.emit(branch(c.pc, p.fn_12b91b))

    # =========================================================================
    # 11. Startup state clear (28 bytes = 7 words at ram_base)
    # =========================================================================
    c.label("startup_clr")
    startup_pc = c.pc
    stores = [bytes([0xE7, 0xEF, i]) for i in range(1, SD_STATE_SIZE // 4)]
    c.startup(p, startup_next, mov(14, ram_base), "660f e3ef", *stores)

    c.finish()
    code_size = c.pc - code_off
    if code_size > CODE_RESERVE:
        raise ValueError(f"storage_dump code overflowed reserved slot: {code_size} B > {CODE_RESERVE} B")
    return {
        "code_bytes": code_size,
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
