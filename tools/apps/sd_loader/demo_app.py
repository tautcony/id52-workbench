"""Sample dynamically loaded SD card app (HELLO.APP) for ID-52E sd_loader (frozen ABI v1).

Demonstrates:
  - Native RX71M execution from internal SRAM at ``APP_LOAD_BASE`` (0x0006C000)
  - Zero-initialized ``.bss`` state managed by ``sd_loader``
  - Calling back into ``HostApiTable`` (fill_strip, blit_strip, draw_text, request_tick)
  - Direct ``LCD_BUF`` strip rendering for a continuous Nyan Cat (彩虹猫) animation
  - Unified lifecycle callbacks (``on_enter``, ``on_key``, ``on_render``, ``on_exit``)
  - Interactive key handling ([UP/DOWN] counter, [ENT] reset, [L/R] color, [VFO] exit)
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
    R15,
    RxAsm,
    disp,
    idx,
    postinc,
)
from tools.apps.sd_loader.format import (
    API_FN_BLIT_STRIP,
    API_FN_DRAW_TEXT,
    API_FN_FILL_STRIP,
    API_FN_REQUEST_TICK,
    API_LCD_BUF_ADDR,
    APP_LOAD_BASE,
    CAP_CORE_UI,
    pack_sd_app,
)

APP_VER = 0x00010000    # v1.0.0

# .bss layout relative to BSS_BASE
BSS_API_PTR = 0x00      # u32: saved HostApiTable pointer
BSS_COUNTER = 0x04      # u32: interactive counter
BSS_COLOR_IDX = 0x08    # u32: 0=cyan, 1=green, 2=yellow
BSS_MAGIC_RAN = 0x0C    # u32: set to DEMO_MAGIC_RAN in on_enter
BSS_EXIT_REASON = 0x10  # u32: exit reason recorded in on_exit(api, reason)
BSS_LINE_BUF = 0x14     # 64 B: formatted line scratch
BSS_FRAME = 0x54        # u32: animation frame counter
BSS_STATIC_DIRTY = 0x58 # u32: 1 when header/counter/footer need redraw
DEMO_BSS_SIZE = 0x5C    # 92 B total .bss

DEMO_MAGIC_RAN = 0x1D52A990

COL_BG = 0x1082
COL_SKY = 0x0193        # Deep navy space background for Nyan Cat stage
COL_HDR_BG = 0x1928
COL_WHITE = 0xFFFF
COL_CYAN = 0x5EBF
COL_GREEN = 0x07E0
COL_YELLOW = 0xFFE0
COL_MUTED = 0xAD55

# Animation stage geometry (y = 128..255, 8 strips x 16 px = 32 logical rows @ 4x4 scale)
STAGE_Y = 128
STAGE_STRIPS = 8
ROW_STRIDE = 640        # 320 px * 2 B/px
LROW_STRIDE = 2560      # 4 pixel rows * 640 B/row

CAT_W = 24
CAT_H = 16
CAT_BPR = CAT_W // 2    # 12 bytes per row (4 bpp)
CAT_X_PX = 176          # logical col 44 * 4 px
CAT_X_OFF = CAT_X_PX * 2
CAT_Y_BASE = 7          # logical row base inside 0..31

RAINBOW_SEGS = 12       # 12 * 16 px = 192 px (x = 0..191)
RAINBOW_Y_BASE = 9      # 6 stripes * 2 logical rows = 12 logical rows (9..20 or 10..21)

# 16-entry RGB565 palette for 4 bpp Nyan Cat sprite (index 0 = transparent)
CAT_PALETTE: tuple[int, ...] = (
    0x0000,  # 0: transparent
    0x0000,  # 1: K black outline/eyes
    0xFECB,  # 2: T tan Pop-Tart crust
    0xFD19,  # 3: P pink frosting
    0xF813,  # 4: S magenta sprinkle
    0x9CF3,  # 5: G light gray cat fur
    0x7BEF,  # 6: D dark gray shade
    0xFCD6,  # 7: C rosy cheek
    0xFFFF,  # 8: W white eye glint
    0x0000,
    0x0000,
    0x0000,
    0x0000,
    0x0000,
    0x0000,
    0x0000,
)

# 6 rainbow stripe RGB565 colors (top -> bottom)
RAINBOW_COLORS: tuple[int, ...] = (
    0xF800,  # red
    0xFC00,  # orange
    0xFFE0,  # yellow
    0x07E0,  # green
    0x04BF,  # cyan-blue
    0x801F,  # violet
)

# Star positions in logical coordinates (sx in 0..79, sy in 0..31)
STARS: tuple[tuple[int, int], ...] = (
    (6, 2),
    (22, 5),
    (41, 1),
    (58, 4),
    (73, 2),
    (12, 26),
    (29, 29),
    (48, 27),
    (66, 30),
    (76, 17),
)

_CHAR_TO_IDX = {
    ".": 0,
    "K": 1,
    "T": 2,
    "P": 3,
    "S": 4,
    "G": 5,
    "D": 6,
    "C": 7,
    "W": 8,
}

# Two 24x16 Nyan Cat frames (tail up/down, paws alternating)
_CAT_FRAME_0 = (
    "....KKKKKKKKKKKKKK......",
    "...KTTTTTTTTTTTTTTK.....",
    "..KTTPPPPSPPPPPPPTTK....",
    "..KTTPPPSPPPPPSPPTTK....",
    "..KTTPPPPPPPPPPPPTTK..K.",
    ".KTTPPPPPSPPPPPPPKGGKKGK",
    ".KTTPPPSPPPPPPPPPKGGGGGK",
    "KGGKTPPPPPPPPSPPPKGGGGGK",
    "KK.KTPPPPPPPPPPPPKGWKGWK",
    "...KTPPPPSPPPPPPKGGGGGGK",
    "...KTPPPPPPSPPPPKCKGKCK.",
    "...KTTPPPPPPPPPTKGGGGGGK",
    "....KTTTTTTTTTTTKGGGGGK.",
    "...KGGK..KGGK..KGGK.KGGK",
    "....KK....KK....KK...KK.",
    "........................",
)

_CAT_FRAME_1 = (
    "....KKKKKKKKKKKKKK......",
    "...KTTTTTTTTTTTTTTK.....",
    "..KTTPPPSPPPPPPPPTTK....",
    "..KTTPPPPPPPSPPPPTTK....",
    "..KTTPPPPPPPPPPPPTTK..K.",
    ".KTTPPPSPPPPPPPPPKGGKKGK",
    ".KTTPPPPPPPSPPPPPKGGGGGK",
    "...KTPPPPPPPPPPPPKGGGGGK",
    "...KTPPPPSPPPPPPPKGWKGWK",
    "KK.KTPPPPPPSPPPPKGGGGGGK",
    "KGGKTPPPPPPPPPPPKCKGKCK.",
    "...KTTPPPPPSPPPTKGGGGGGK",
    "....KTTTTTTTTTTTKGGGGGK.",
    "..KGGK..KGGK..KGGK.KGGK.",
    "...KK....KK....KK...KK..",
    "........................",
)


def _pack_sprite_4bpp(rows: tuple[str, ...]) -> bytes:
    assert len(rows) == CAT_H
    out = bytearray()
    for row in rows:
        assert len(row) == CAT_W, f"Bad cat row len {len(row)}: {row!r}"
        for x in range(0, CAT_W, 2):
            hi = _CHAR_TO_IDX[row[x]]
            lo = _CHAR_TO_IDX[row[x + 1]]
            out.append((hi << 4) | lo)
    return bytes(out)


def _emit_plot_4x4(c: RxAsm, dst: R1, pair: R2) -> None:
    """Write a 4x4 pixel block (2 u32 pairs across 4 scanlines) at ``dst``."""
    c.mov_l(pair, disp(dst, 0))
    c.mov_l(pair, disp(dst, 4))
    c.mov_l(pair, disp(dst, ROW_STRIDE))
    c.mov_l(pair, disp(dst, ROW_STRIDE + 4))
    c.mov_l(pair, disp(dst, ROW_STRIDE * 2))
    c.mov_l(pair, disp(dst, ROW_STRIDE * 2 + 4))
    c.mov_l(pair, disp(dst, ROW_STRIDE * 3))
    c.mov_l(pair, disp(dst, ROW_STRIDE * 3 + 4))


def _assemble_demo(
    rodata_va: int,
    bss_va: int,
    str_offs: dict[str, int],
    data_offs: dict[str, int],
) -> tuple[bytes, dict[str, int]]:
    buf = bytearray(0x1000)
    c = RxAsm(buf, 0)

    # =========================================================================
    # on_enter(R1 = &HostApiTable) -> R1 = 0
    # =========================================================================
    c.label("on_enter")
    off_enter = c.pc
    c.mov_l(bss_va, R14)
    c.mov_l(R1, disp(R14, BSS_API_PTR))
    c.mov_l(0, R2)
    c.mov_l(R2, disp(R14, BSS_COUNTER))
    c.mov_l(R2, disp(R14, BSS_COLOR_IDX))
    c.mov_l(R2, disp(R14, BSS_EXIT_REASON))
    c.mov_l(R2, disp(R14, BSS_FRAME))
    c.mov_l(1, R2)
    c.mov_l(R2, disp(R14, BSS_STATIC_DIRTY))
    c.mov_l(DEMO_MAGIC_RAN, R2)
    c.mov_l(R2, disp(R14, BSS_MAGIC_RAN))
    c.mov_l(0, R1)
    c.rts()

    # =========================================================================
    # on_exit(R1 = &HostApiTable, R2 = reason) -> void
    # =========================================================================
    c.label("on_exit")
    off_exit = c.pc
    c.mov_l(bss_va, R14)
    c.mov_l(R2, disp(R14, BSS_EXIT_REASON))
    c.rts()

    # =========================================================================
    # on_key(R1 = row0, R2 = row1, R3 = row2) -> R1 = 0 (idle) / 1 (redraw) / 2 (exit)
    # =========================================================================
    c.label("on_key")
    off_key = c.pc
    c.mov_l(bss_va, R14)

    # [VFO] (row2 bit 2) -> exit (return 2)
    c.btst(2, R3)
    c.beq("k_up")
    c.mov_l(2, R1)
    c.rts()

    # [UP] (row1 bit 2) -> counter += 1
    c.label("k_up")
    c.btst(2, R2)
    c.beq("k_dn")
    c.mov_l(disp(R14, BSS_COUNTER), R4)
    c.add(1, R4)
    c.mov_l(R4, disp(R14, BSS_COUNTER))
    c.mov_l(1, R4)
    c.mov_l(R4, disp(R14, BSS_STATIC_DIRTY))
    c.mov_l(1, R1)
    c.rts()

    # [DOWN] (row1 bit 0) -> counter -= 1 (clamp at 0)
    c.label("k_dn")
    c.btst(0, R2)
    c.beq("k_ent")
    c.mov_l(disp(R14, BSS_COUNTER), R4)
    c.cmp(0, R4)
    c.beq("k_none")
    c.sub(1, R4)
    c.mov_l(R4, disp(R14, BSS_COUNTER))
    c.mov_l(1, R4)
    c.mov_l(R4, disp(R14, BSS_STATIC_DIRTY))
    c.mov_l(1, R1)
    c.rts()

    # [ENT] (row1 bit 1) -> reset counter = 0
    c.label("k_ent")
    c.btst(1, R2)
    c.beq("k_color")
    c.mov_l(0, R4)
    c.mov_l(R4, disp(R14, BSS_COUNTER))
    c.mov_l(1, R4)
    c.mov_l(R4, disp(R14, BSS_STATIC_DIRTY))
    c.mov_l(1, R1)
    c.rts()

    # [LEFT] (row0 bit 1) or [RIGHT] (row2 bit 1) -> cycle color_idx 0..2
    c.label("k_color")
    c.btst(1, R1)
    c.bne("k_do_color")
    c.btst(1, R3)
    c.beq("k_none")
    c.label("k_do_color")
    c.mov_l(disp(R14, BSS_COLOR_IDX), R4)
    c.add(1, R4)
    c.cmp(3, R4)
    c.bltu("k_col_st")
    c.mov_l(0, R4)
    c.label("k_col_st")
    c.mov_l(R4, disp(R14, BSS_COLOR_IDX))
    c.mov_l(1, R4)
    c.mov_l(R4, disp(R14, BSS_STATIC_DIRTY))
    c.mov_l(1, R1)
    c.rts()

    c.label("k_none")
    c.mov_l(0, R1)
    c.rts()

    # =========================================================================
    # fmt_u32_dec(R1 = dst, R2 = val) -> R1 = advanced dst
    # =========================================================================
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
    # on_render(R1 = &HostApiTable) -> void
    # =========================================================================
    c.label("on_render")
    off_render = c.pc
    c.pushm(R6, R15)
    c.mov_l(R1, R6)                          # R6 = &HostApiTable
    c.mov_l(bss_va, R7)                      # R7 = BSS_BASE

    # Redraw static chrome (header, subtitle, counter, footer) only when dirty
    c.mov_l(disp(R7, BSS_STATIC_DIRTY), R1)
    c.cmp(0, R1)
    c.beq("r_stage", wide=True)
    c.mov_l(0, R1)
    c.mov_l(R1, disp(R7, BSS_STATIC_DIRTY))

    # Clear top region (y=0..127) and footer region (y=256..279) with COL_BG
    c.mov_l(COL_BG, R1)
    c.mov_l(disp(R6, API_FN_FILL_STRIP), R5)
    c.jsr(R5)
    c.mov_l(0, R8)
    c.label("r_clr_top")
    c.mov_l(R8, R1)
    c.mov_l(disp(R6, API_FN_BLIT_STRIP), R5)
    c.jsr(R5)
    c.add(16, R8)
    c.mov_l(STAGE_Y, R1)
    c.cmp(R1, R8)
    c.bltu("r_clr_top")
    c.mov_l(256, R1)
    c.mov_l(disp(R6, API_FN_BLIT_STRIP), R5)
    c.jsr(R5)
    c.mov_l(264, R1)
    c.mov_l(disp(R6, API_FN_BLIT_STRIP), R5)
    c.jsr(R5)

    # Header (y=0)
    c.mov_l(rodata_va + str_offs["title"], R1)
    c.mov_l(0, R2)
    c.mov_l(COL_WHITE, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.mov_l(disp(R6, API_FN_DRAW_TEXT), R5)
    c.jsr(R5)

    # Subtitle (y=40)
    c.mov_l(rodata_va + str_offs["sub"], R1)
    c.mov_l(40, R2)
    c.mov_l(COL_CYAN, R3)
    c.mov_l(COL_BG, R4)
    c.mov_l(disp(R6, API_FN_DRAW_TEXT), R5)
    c.jsr(R5)

    # Build "COUNTER: <N>" in BSS_LINE_BUF
    c.mov_l(bss_va + BSS_LINE_BUF, R1)
    c.store_ascii(R1, R4, "COUNTER: ")
    c.mov_l(disp(R7, BSS_COUNTER), R2)
    c.call(dec_pc)
    c.mov_l(0, R4)
    c.mov_b(R4, postinc(R1))

    # Pick foreground color based on BSS_COLOR_IDX
    c.mov_l(disp(R7, BSS_COLOR_IDX), R8)
    c.cmp(1, R8)
    c.beq("r_col_g")
    c.cmp(2, R8)
    c.beq("r_col_y")
    c.mov_l(COL_CYAN, R3)
    c.bra("r_draw_cnt")
    c.label("r_col_g")
    c.mov_l(COL_GREEN, R3)
    c.bra("r_draw_cnt")
    c.label("r_col_y")
    c.mov_l(COL_YELLOW, R3)
    c.label("r_draw_cnt")
    c.mov_l(bss_va + BSS_LINE_BUF, R1)
    c.mov_l(96, R2)
    c.mov_l(COL_BG, R4)
    c.mov_l(disp(R6, API_FN_DRAW_TEXT), R5)
    c.jsr(R5)

    # Footer (y=260)
    c.mov_l(rodata_va + str_offs["hint"], R1)
    c.mov_l(260, R2)
    c.mov_l(COL_MUTED, R3)
    c.mov_l(COL_HDR_BG, R4)
    c.mov_l(disp(R6, API_FN_DRAW_TEXT), R5)
    c.jsr(R5)

    # =========================================================================
    # Nyan Cat Animation Stage: y = 128..255 (8 strips x 16 px = 32 logical rows)
    #   R6 = &HostApiTable
    #   R7 = BSS_BASE
    #   R8 = frame counter
    #   R9 = strip_idx (0..7)
    #   R10 = sub_row (0..3) / inner loop counter
    #   R11 = lrow (0..31)
    #   R12 = buf_row_ptr (LCD_BUF + sub_row * 2560)
    #   R13 = cat_y0 (7 or 8)
    #   R14 = cat_frame_ptr (cat0 or cat1)
    #   R15 = wave_phase (frame >> 2)
    # =========================================================================
    c.label("r_stage")
    c.mov_l(disp(R7, BSS_FRAME), R8)

    # cat_y0 = CAT_Y_BASE + ((frame >> 1) & 1)
    c.mov_l(R8, R13)
    c.shlr(1, R13)
    c.and_(1, R13)
    c.add(CAT_Y_BASE, R13)

    # cat_frame_ptr = cat0 if (frame & 2) == 0 else cat1
    c.btst(1, R8)
    c.bne("r_cat1")
    c.mov_l(rodata_va + data_offs["cat0"], R14)
    c.bra("r_cat_ok")
    c.label("r_cat1")
    c.mov_l(rodata_va + data_offs["cat1"], R14)
    c.label("r_cat_ok")

    # wave_phase = frame >> 2
    c.mov_l(R8, R15)
    c.shlr(2, R15)

    # Loop over 8 strips (y = 128, 144, ..., 240)
    c.mov_l(0, R9)
    c.label("r_strip_loop")

    # Fill entire 320x16 strip with COL_SKY
    c.pushm(R14, R15)
    c.mov_l(COL_SKY, R1)
    c.mov_l(disp(R6, API_FN_FILL_STRIP), R5)
    c.jsr(R5)
    c.popm(R14, R15)

    # Loop over 4 logical rows in this strip
    c.mov_l(0, R10)
    c.mov_l(disp(R6, API_LCD_BUF_ADDR), R12)
    c.label("r_lrow_loop")
    c.mov_l(R9, R11)
    c.shll(2, R11)
    c.add(R10, R11)                          # R11 = lrow = strip_idx * 4 + sub_row

    c.pushm(R8, R10)                         # Save frame, strip_idx, sub_row

    # --- 1) Scrolling stars on this logical row ---
    c.mov_l(rodata_va + data_offs["stars"], R3)
    c.mov_l(0xFFFFFFFF, R2)                  # white pixel pair
    c.mov_l(R8, R4)
    c.mov_l(80, R5)
    c.divu(R5, R4)
    c.mul(80, R4)
    c.sub(R4, R8)                            # R8 = frame % 80
    c.label("r_star_loop")
    c.movu_b(disp(R3, 1), R4)                # sy
    c.cmp(0xFF, R4)
    c.beq("r_stars_done")
    c.cmp(R11, R4)
    c.bne("r_star_next")
    c.movu_b(disp(R3, 0), R4)                # sx (0..79)
    c.sub(R8, R4)                            # sx - (frame % 80)
    c.bge("r_star_wrap_ok")
    c.add(80, R4)
    c.label("r_star_wrap_ok")
    c.shll(3, R4)                            # byte offset = col * 4 px * 2 B = col * 8
    c.mov_l(R12, R1)
    c.add(R4, R1)
    _emit_plot_4x4(c, R1, R2)
    c.label("r_star_next")
    c.add(2, R3)
    c.bra("r_star_loop")
    c.label("r_stars_done")

    # --- 2) Waving 6-stripe rainbow (12 segments x 16 px wide) ---
    c.mov_l(rodata_va + data_offs["rainbow"], R3)
    c.mov_l(0, R8)                           # R8 = seg (0..11)
    c.mov_l(R12, R1)                         # R1 = segment base ptr in LCD_BUF
    c.label("r_rb_loop")
    c.mov_l(R8, R4)
    c.add(R15, R4)
    c.and_(1, R4)                            # wave = (seg + wave_phase) & 1
    c.add(RAINBOW_Y_BASE, R4)                # y0 = RAINBOW_Y_BASE + wave
    c.mov_l(R11, R5)
    c.sub(R4, R5)                            # rel = lrow - y0
    c.cmp(12, R5)
    c.bgeu("r_rb_next")
    c.shlr(1, R5)                            # stripe_idx = rel >> 1 (0..5)
    c.mov_l(idx(R5, R3), R2)                 # R2 = rainbow_pair[stripe_idx]
    # Write 16 px (8 x u32 pairs) across 4 pixel rows
    c.mov_l(R1, R4)
    c.mov_l(4, R5)                           # 4 pixel rows
    c.label("r_rb_row")
    c.mov_l(R2, disp(R4, 0))
    c.mov_l(R2, disp(R4, 4))
    c.mov_l(R2, disp(R4, 8))
    c.mov_l(R2, disp(R4, 12))
    c.mov_l(R2, disp(R4, 16))
    c.mov_l(R2, disp(R4, 20))
    c.mov_l(R2, disp(R4, 24))
    c.mov_l(R2, disp(R4, 28))
    c.add(ROW_STRIDE, R4)
    c.sub(1, R5)
    c.bne("r_rb_row")
    c.label("r_rb_next")
    c.add(32, R1)                            # next 16 px segment (16 * 2 B)
    c.add(1, R8)
    c.cmp(RAINBOW_SEGS, R8)
    c.bltu("r_rb_loop")

    # --- 3) Nyan Cat 24x16 4bpp sprite ---
    c.mov_l(R11, R5)
    c.sub(R13, R5)                           # srow = lrow - cat_y0
    c.cmp(CAT_H, R5)
    c.bltu("r_cat_draw")
    c.bra("r_cat_done", wide=True)
    c.label("r_cat_draw")
    c.mul(CAT_BPR, R5)
    c.mov_l(R14, R3)
    c.add(R5, R3)                            # R3 = sprite row ptr
    c.mov_l(rodata_va + data_offs["palette"], R9)
    c.mov_l(R12, R1)
    c.add(CAT_X_OFF, R1)                     # R1 = dst ptr in LCD_BUF
    c.mov_l(CAT_BPR, R8)                     # R8 = 12 byte pairs (24 pixels)
    c.label("r_cat_px")
    c.movu_b(postinc(R3), R4)                # R4 = two 4bpp pixels

    # Left pixel (high nibble)
    c.mov_l(R4, R5)
    c.shlr(4, R5)
    c.cmp(0, R5)
    c.beq("r_cat_lo")
    c.mov_l(idx(R5, R9), R2)
    _emit_plot_4x4(c, R1, R2)

    # Right pixel (low nibble)
    c.label("r_cat_lo")
    c.add(8, R1)
    c.and_(0x0F, R4)
    c.cmp(0, R4)
    c.beq("r_cat_next")
    c.mov_l(idx(R4, R9), R2)
    _emit_plot_4x4(c, R1, R2)

    c.label("r_cat_next")
    c.add(8, R1)
    c.sub(1, R8)
    c.bne("r_cat_px")
    c.label("r_cat_done")

    c.popm(R8, R10)                          # Restore frame, strip_idx, sub_row

    c.add(LROW_STRIDE, R12)
    c.add(1, R10)
    c.cmp(4, R10)
    c.bgeu("r_lrow_done")
    c.bra("r_lrow_loop", wide=True)
    c.label("r_lrow_done")

    # Flush strip to LCD at y = STAGE_Y + strip_idx * 16
    c.pushm(R14, R15)
    c.mov_l(R9, R1)
    c.shll(4, R1)
    c.add(STAGE_Y, R1)
    c.mov_l(disp(R6, API_FN_BLIT_STRIP), R5)
    c.jsr(R5)
    c.popm(R14, R15)

    c.add(1, R9)
    c.cmp(STAGE_STRIPS, R9)
    c.bgeu("r_stage_done")
    c.bra("r_strip_loop", wide=True)
    c.label("r_stage_done")

    # Advance frame counter and request next cooperative tick
    c.add(1, R8)
    c.mov_l(R8, disp(R7, BSS_FRAME))
    c.mov_l(disp(R6, API_FN_REQUEST_TICK), R5)
    c.jsr(R5)

    c.popm(R6, R15)
    c.rts()

    c.finish()
    return bytes(buf[: c.pc]), {
        "off_on_enter": off_enter,
        "off_on_key": off_key,
        "off_on_render": off_render,
        "off_on_exit": off_exit,
    }


def _build_rodata() -> tuple[bytes, dict[str, int], dict[str, int]]:
    rodata = bytearray()
    str_offs: dict[str, int] = {}
    for key, text in (
        ("title", "HELLO FROM MICROSD RAM!"),
        ("sub", f"EXEC @ 0x{APP_LOAD_BASE:08X} (ABI V1)"),
        ("hint", "[UP/DN]CNT [L/R]COL [ENT]0 [VFO]EXIT"),
    ):
        str_offs[key] = len(rodata)
        rodata.extend(text.encode("ascii") + b"\x00")
    while len(rodata) & 3:
        rodata.append(0)

    data_offs: dict[str, int] = {}

    # 16-entry palette as packed big-endian u32 pixel pairs ((c << 16) | c)
    data_offs["palette"] = len(rodata)
    for col in CAT_PALETTE:
        pair = ((col & 0xFFFF) << 16) | (col & 0xFFFF)
        rodata.extend(pair.to_bytes(4, "big"))

    # 6 rainbow stripe colors as packed big-endian u32 pixel pairs
    data_offs["rainbow"] = len(rodata)
    for col in RAINBOW_COLORS:
        pair = ((col & 0xFFFF) << 16) | (col & 0xFFFF)
        rodata.extend(pair.to_bytes(4, "big"))

    # Two 24x16 4bpp cat sprite frames
    data_offs["cat0"] = len(rodata)
    rodata.extend(_pack_sprite_4bpp(_CAT_FRAME_0))
    data_offs["cat1"] = len(rodata)
    rodata.extend(_pack_sprite_4bpp(_CAT_FRAME_1))

    # Stars table: (sx, sy) byte pairs terminated by (0xFF, 0xFF)
    data_offs["stars"] = len(rodata)
    for sx, sy in STARS:
        rodata.extend((sx, sy))
    rodata.extend((0xFF, 0xFF))

    while len(rodata) & 3:
        rodata.append(0)
    return bytes(rodata), str_offs, data_offs


def build_hello_app() -> tuple[bytes, dict[str, int]]:
    """Assemble and pack ``HELLO.APP`` (frozen ABI v1), returning ``(app_bytes, metadata)``."""
    rodata, str_offs, data_offs = _build_rodata()

    # Two-pass assembly: pass 1 measures exact code_size (with 32-bit addresses in RAM range),
    # pass 2 links with exact rodata_va and bss_va.
    probe_code, _ = _assemble_demo(
        APP_LOAD_BASE + 0x400, APP_LOAD_BASE + 0x800, str_offs, data_offs
    )
    code_padded_len = (len(probe_code) + 3) & ~3
    rodata_va = APP_LOAD_BASE + code_padded_len
    bss_va = rodata_va + len(rodata)

    final_code, offs = _assemble_demo(rodata_va, bss_va, str_offs, data_offs)
    assert ((len(final_code) + 3) & ~3) == code_padded_len

    app_bytes = pack_sd_app(
        title="Hello RAM App",
        rx_code=final_code,
        off_on_enter=offs["off_on_enter"],
        off_on_key=offs["off_on_key"],
        off_on_render=offs["off_on_render"],
        off_on_exit=offs["off_on_exit"],
        rodata=rodata,
        bss_size=DEMO_BSS_SIZE,
        required_caps=CAP_CORE_UI,
        app_ver=APP_VER,
    )
    meta = {
        **offs,
        "code_len": len(final_code),
        "rodata_va": rodata_va,
        "bss_va": bss_va,
        "bss_size": DEMO_BSS_SIZE,
        "total_bytes": len(app_bytes),
    }
    return app_bytes, meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build ID-52E sd_loader sample app HELLO.APP")
    ap.add_argument(
        "--out",
        type=Path,
        default=SD_APPS / "HELLO.APP",
        help="Output .APP path (default: %(default)s)",
    )
    args = ap.parse_args(argv)
    app_bytes, meta = build_hello_app()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(app_bytes)
    print(
        f"{args.out} ({len(app_bytes)} B, code={meta['code_len']} B, "
        f"bss={meta['bss_size']} B @ {meta['bss_va']:#010x})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
