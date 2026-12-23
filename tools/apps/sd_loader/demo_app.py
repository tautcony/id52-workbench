"""Sample dynamically loaded SD card app (HELLO.APP) for ID-52E sd_loader (frozen ABI v1).

Demonstrates:
  - Native RX71M execution from internal SRAM at ``APP_LOAD_BASE`` (0x0006C000)
  - Zero-initialized ``.bss`` state managed by ``sd_loader``
  - Calling back into ``HostApiTable`` (fill_strip, blit_strip, draw_text)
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
    R14,
    RxAsm,
    disp,
    idx,
    postinc,
)
from tools.apps.sd_loader.format import (
    API_FN_BLIT_STRIP,
    API_FN_DRAW_TEXT,
    API_FN_FILL_STRIP,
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
DEMO_BSS_SIZE = 0x54    # 84 B total .bss

DEMO_MAGIC_RAN = 0x1D52A990

COL_BG = 0x1082
COL_HDR_BG = 0x1928
COL_WHITE = 0xFFFF
COL_CYAN = 0x5EBF
COL_GREEN = 0x07E0
COL_YELLOW = 0xFFE0
COL_MUTED = 0xAD55


def _assemble_demo(rodata_va: int, bss_va: int, str_offs: dict[str, int]) -> tuple[bytes, dict[str, int]]:
    buf = bytearray(0x800)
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
    c.mov_l(1, R1)
    c.rts()

    # [ENT] (row1 bit 1) -> reset counter = 0
    c.label("k_ent")
    c.btst(1, R2)
    c.beq("k_color")
    c.mov_l(0, R4)
    c.mov_l(R4, disp(R14, BSS_COUNTER))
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
    c.pushm(R6, R9)
    c.mov_l(R1, R6)                          # R6 = &HostApiTable
    c.mov_l(bss_va, R7)                      # R7 = BSS_BASE

    # Clear 320x280 screen with COL_BG
    c.mov_l(COL_BG, R1)
    c.mov_l(disp(R6, API_FN_FILL_STRIP), R5)
    c.jsr(R5)
    c.mov_l(0, R8)
    c.label("r_clr")
    c.mov_l(R8, R1)
    c.mov_l(disp(R6, API_FN_BLIT_STRIP), R5)
    c.jsr(R5)
    c.add(16, R8)
    c.mov_l(272, R1)
    c.cmp(R1, R8)
    c.bltu("r_clr")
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

    c.popm(R6, R9)
    c.rts()

    c.finish()
    return bytes(buf[: c.pc]), {
        "off_on_enter": off_enter,
        "off_on_key": off_key,
        "off_on_render": off_render,
        "off_on_exit": off_exit,
    }


def build_hello_app() -> tuple[bytes, dict[str, int]]:
    """Assemble and pack ``HELLO.APP`` (frozen ABI v1), returning ``(app_bytes, metadata)``."""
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

    # Two-pass assembly: pass 1 measures exact code_size (with 32-bit addresses in RAM range),
    # pass 2 links with exact rodata_va and bss_va.
    probe_code, _ = _assemble_demo(APP_LOAD_BASE + 0x200, APP_LOAD_BASE + 0x400, str_offs)
    code_padded_len = (len(probe_code) + 3) & ~3
    rodata_va = APP_LOAD_BASE + code_padded_len
    bss_va = rodata_va + len(rodata)

    final_code, offs = _assemble_demo(rodata_va, bss_va, str_offs)
    assert ((len(final_code) + 3) & ~3) == code_padded_len

    app_bytes = pack_sd_app(
        title="Hello RAM App",
        rx_code=final_code,
        off_on_enter=offs["off_on_enter"],
        off_on_key=offs["off_on_key"],
        off_on_render=offs["off_on_render"],
        off_on_exit=offs["off_on_exit"],
        rodata=bytes(rodata),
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
