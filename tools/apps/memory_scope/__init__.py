"""ID-52E Memory Channel Scope app (supports v1.22 / v1.23 / v1.25 / v1.26 / v1.27).

Loads pre-extracted PLUS RX code snippets and menu labels from
`tools/apps/memory_scope/assets/plus_snippets.json`. To re-extract from
`52PLUSE113.dat`, run `python3 -m tools.apps.memory_scope.extract_assets`.
"""

from __future__ import annotations

import json
from pathlib import Path
from struct import pack, pack_into

from tools._id52 import dat
from tools.analysis.paths import PROBES
from tools.apps import fw_resolve, screensaver as ss
from tools.apps.memory_scope.extract_assets import ASSETS_DIR
from tools.apps.rx_asm import BASE, Code, branch, mov, near

STATE = 0x5F310
RX_SWEEP = STATE + 8  # Two physical RX flags in the unused cache header before SLOTS.
STRIDE = 0xF8
SLOTS = 0x16
FREQ = 0x1A8000
MODE = FREQ + 0x100
UPDATE = FREQ + 0x200
CENTER = FREQ + 0x400
GROUP = FREQ + 0x500
STEP = FREQ + 0x700
LINEAR = FREQ + 0x800
COUNT = FREQ + 0xA00
SCOPE = 0x40118
OUT = PROBES / "127/memory-scope"



def _load_assets(assets_dir: Path = ASSETS_DIR) -> dict:
    p = assets_dir / "plus_snippets.json"
    if not p.exists():
        raise FileNotFoundError(
            f"Missing Memory Scope assets at {p}. "
            "Run `python3 -m tools.apps.memory_scope.extract_assets` to extract them."
        )
    return json.loads(p.read_text(encoding="utf-8"))


def install(
    rx,
    snippets: dict,
    *,
    profile: fw_resolve.FirmwareProfile | None = None,
    startup_next: int | None = None,
):
    p = profile if profile is not None else fw_resolve.resolve_profile(dat.word_swap(rx))

    def port(name: str, dest: int, calls: dict[int, int]):
        info = snippets[name]
        start = int(info["start"])
        raw = bytes.fromhex(info["hex"])
        rx[dest : dest + len(raw)] = raw
        for pc, target in calls.items():
            rel = pc - start
            site = dest + rel
            if raw[rel] == 5:
                rx[site : site + 4] = branch(site, target, 5)
            elif raw[rel] == 0x39:
                rx[site : site + 3] = near(site, target)
            else:
                raise ValueError(f"Unexpected call at {pc:#x}")

    # Grouped memories use mode 2. Recenter on the actual group/channel.
    port(
        "center",
        CENTER,
        {
            0xC3D1C: p.fn_98693,
            0xC3D28: p.fn_ee3e2,
            0xC3D30: p.fn_ee402,
            0xC3D3A: p.fn_98d1b,
            0xC3D42: p.fn_98cc3,
        },
    )
    port("group", GROUP, {0xC46ED: COUNT + 4, 0xC4702: CENTER, 0xC471D: CENTER, 0xC4773: STEP, 0xC47F5: STEP})
    for pc in (0xC4758, 0xC47DA):
        site = GROUP + pc - 0xC46E0
        rx[site : site + 6] = mov(1, p.settings_base)
    port("step", STEP, {0xD6463: p.fn_9e8df, 0xD6473: p.fn_9ec65, 0xD6493: p.fn_9e8df})
    port(
        "linear",
        LINEAR,
        {
            0xF00B1: p.fn_ecfed,
            0xF00B9: p.fn_ee402,
            0xF00C1: p.fn_ee3e2,
            0xF0104: p.fn_ee23b,
            0xF017C: p.fn_ee23b,
        },
    )
    c = Code(rx, COUNT)
    c.emit(branch(c.pc, p.fn_b5830))
    c.emit(branch(c.pc, p.fn_b5983))

    # R1 = band. Return a pointer to the selected slot in R1, or zero for VFO/CALL.
    c.pc = UPDATE
    c.emit("6e6b ef16")
    c.call(p.fn_b593c)
    c.emit("6101")
    c.jump(0x20, "skip")
    c.emit("ef61")
    c.call(p.fn_98693)
    c.emit("ef17 6101")
    c.jump(0x20, "supported")
    c.emit("6121")
    c.jump(0x21, "skip")
    c.label("supported")
    c.emit("ef61")
    c.call(p.fn_b5a0e)
    c.emit("ef18")
    c.call(p.fn_b5830)
    c.emit("ef19 4798")
    c.jump(0x22, "skip")
    c.emit("ef6a 761af800", mov(11, STATE), "4bab ef61")
    c.call(CENTER)
    # Cache key: packed group/channel, mode and count. Refresh on sweep wrap.
    c.emit("ecb2 4721")
    c.jump(0x21, "fill")
    c.emit("59b204 4772")
    c.jump(0x21, "fill")
    c.emit("59b205 4792")
    c.jump(0x21, "fill")
    c.emit("59b206 4728")
    c.jump(0x22, "ready")
    c.label("fill")
    c.emit("e3b1 c7b704 c7b905 71b116 ef92 ef63 6107")
    c.jump(0x20, "linear")
    c.call(GROUP)
    c.jump(0x2E, "ready")
    c.label("linear")
    c.call(LINEAR)
    c.label("ready")
    c.emit("c7b806 6c28 4b8b 71b116 3f6b06")
    c.label("skip")
    c.emit("6601 3f6b06")
    update_end_pc = c.pc

    # Frequency and modulation share the native sweep cursor.
    for start, original, read, center, grouped, linear in [
        (FREQ, FREQ + 0x80, p.fn_b5a0e, p.fn_98a2b, p.fn_9b300, p.fn_ed1a1),
        (MODE, p.fn_fc84c, p.fn_b5a0e, p.fn_fc84c, p.fn_9b309, p.fn_ed30e),
    ]:
        c.pc = start
        name = str(start)
        c.emit("6e68 ef16")
        c.call(UPDATE)
        c.emit("6101")
        c.jump(0x21, name + "slot")
        c.emit("ef61 6f68")
        c.emit(branch(c.pc, original))
        c.label(name + "slot")
        c.emit("5817 5d1801 ef61")
        c.call(read)
        c.emit("ef12")
        c.call(p.fn_b5830)
        c.emit("6811 4712")
        c.jump(0x21, name + "other")
        c.emit("ef61 6f68")
        c.emit(branch(c.pc, center))
        c.label(name + "other")
        c.emit("7708ffff00")
        c.jump(0x20, name + "empty")
        c.emit("ef61")
        c.call(p.fn_98693)
        c.emit("6101")
        c.jump(0x20, name + "dr")
        c.emit("ef71 ef82")
        c.call(p.fn_9ec65)
        c.emit("6101")
        c.jump(0x21, name + "empty")
        c.emit("ef71 ef82 6f68")
        c.emit(branch(c.pc, grouped))
        c.label(name + "dr")
        c.emit("ef81")
        c.call(linear)
        if start == MODE:
            c.emit(mov(14, BASE + COUNT + 8), "fece11")
        c.emit("3f6803")
        c.label(name + "empty")
        c.emit("6601 3f6803")
        if c.pc > start + 0x80:
            raise ValueError(f"Memory Scope slot resolver overflowed at {start:#x}")
    rx[COUNT + 8 : COUNT + 12] = bytes([5, 0, 1, 5])[::-1]
    # The LCD task passes the address of the language-specific Quick label in R14.
    c.pc = FREQ + 0xC00
    rx[p.scope_quick : p.scope_quick + 5] = branch(p.scope_quick, c.pc) + b"\x03"
    c.emit("6e16 efe6", mov(1, p.data_1c604), "4716")
    c.jump(0x20, "scope_label")
    c.emit(mov(1, p.data_1c608), "4716")
    c.jump(0x21, "original_label")
    c.label("scope_label")
    c.emit("7eaf")
    c.call(p.fn_af503)
    c.call(p.fn_98693)
    c.emit("7ebf 6101")
    c.jump(0x20, "memory_label")
    c.emit("6121")
    c.jump(0x21, "original_label")
    c.label("memory_label")
    c.emit(mov(1, p.data_1c604), "4716", mov(14, BASE + FREQ + 0xE00))
    c.jump(0x20, "label_done")
    c.emit("62de")
    c.jump(0x2E, "label_done")
    c.label("original_label")
    c.emit("ec6e")
    c.label("label_done")
    c.emit("6f16 fb36ff")
    c.emit(branch(c.pc, p.scope_quick + 5))
    # Hide the VFO/CALL mode editor when the active scope follows memories.
    c.pc = FREQ + 0xC80
    rx[p.scope_hide_mode : p.scope_hide_mode + 4] = branch(p.scope_hide_mode, c.pc, 5)
    c.emit("ef61")
    c.call(p.fn_98693)
    c.emit("6101")
    c.jump(0x20, "hide_mode")
    c.emit("6121")
    c.jump(0x20, "hide_mode")
    c.emit("ef61")
    c.emit(branch(c.pc, p.fn_b593c))
    c.label("hide_mode")
    c.emit("6601 02")
    # Validation and hardware dispatch must agree on the frequency.
    rx[p.scope_freq : p.scope_freq + 5] = branch(p.scope_freq, FREQ) + b"\x03"
    # Original entry trampoline for the non-memory paths.
    rx[FREQ + 0x80 : FREQ + 0x89] = bytes.fromhex("6e68 7100f0") + branch(FREQ + 0x85, p.scope_freq + 5)
    c.pc = COUNT + 0x10
    rx[p.scope_disp1 : p.scope_disp1 + 4] = branch(p.scope_disp1, c.pc, 5)
    c.emit("6e67 ef16")
    c.call(FREQ)
    c.emit("ef17 ef61")
    c.call(p.fn_98693)
    c.emit("6101")
    c.jump(0x20, "read_mode")
    c.emit("6121")
    c.jump(0x21, "keep_mode")
    c.label("read_mode")
    c.emit("ef61")
    c.call(MODE)
    c.emit("ef1b")
    c.label("keep_mode")
    c.emit("ef71 3f6702")
    c.finish()
    rx[p.scope_disp2 : p.scope_disp2 + 7] = branch(p.scope_disp2, c.pc) + bytes(3)
    c.call(MODE)
    c.emit("661e ef1b")
    c.emit(branch(c.pc, p.scope_disp2 + 7))
    # Clear per-band cache keys during startup via generic hook chain.
    c.pc = COUNT + 0x80
    startup_pc = c.pc
    c.startup(p, startup_next, mov(14, STATE), "e7e601 e7e602", mov(14, STATE + STRIDE), "e7e601")
    # Match PLUS 1.13 Memory Scope squelch gating (0xFFEC51F4..0xFFEC5213) and
    # dwell timing (0xFFEC518A..0xFFEC519E, 0xFFEC5254..0xFFEC526E).
    c.pc = FREQ + 0xB00
    gate_pc = c.pc
    rx[p.scope_gate : p.scope_gate + 6] = branch(p.scope_gate, gate_pc, 5) + b"\x61\x09"
    c.emit("efb1")
    c.call(p.fn_98693)
    c.emit("6101")
    c.jump(0x20, "gate_ms")
    c.emit("6121")
    c.jump(0x21, "gate_done")
    c.label("gate_ms")
    c.emit(mov(14, p.ram_single_band), "58ee efb1 610e")
    c.jump(0x20, "gate_noswap")
    c.emit("6411 fde0f1")
    c.label("gate_noswap")
    c.emit("751118", mov(14, p.ram_rx_base), "4b1e 5aee", pack("<H", p.rx_sq_off), "610e")
    c.jump(0x21, "gate_done")
    c.emit("660d 660c")
    c.label("gate_done")
    c.emit("a901 5b19 02")
    dwell_call_pc = c.pc
    rx[p.scope_dwell_call : p.scope_dwell_call + 4] = branch(p.scope_dwell_call, dwell_call_pc, 5)
    c.emit("6e13 ef31")
    c.call(p.fn_98693)
    c.emit("ef1e 6f13 610e")
    c.jump(0x20, "dwell_ms")
    c.emit("612e")
    c.jump(0x21, "dwell_go")
    c.label("dwell_ms")
    c.emit("6512")
    c.label("dwell_go")
    c.emit(branch(c.pc, p.fn_dwell))
    dwell_set_pc = c.pc
    rx[p.scope_dwell_set : p.scope_dwell_set + 8] = branch(p.scope_dwell_set, dwell_set_pc, 5) + b"\x61\x0e\x03\x03"
    c.emit("6101")
    c.jump(0x21, "dset_slow")
    c.emit("efb1")
    c.call(p.fn_98693)
    c.emit("6101")
    c.jump(0x20, "dset_ms")
    c.emit("6121")
    c.jump(0x20, "dset_ms")
    c.emit("6601")
    c.jump(0x2E, "dset_store")
    c.label("dset_ms")
    c.emit("6611")
    c.jump(0x2E, "dset_store")
    c.label("dset_slow")
    c.emit("6621")
    c.label("dset_store")
    c.emit("c3a1 586e 02")
    c.finish()

    # Match PLUS 1.13 Memory Scope MR/DR channel-shift and clear-guard behavior.
    c.pc = FREQ + 0xE60
    is_ms_pc = c.pc
    c.call(p.fn_98693)
    c.emit("6101")
    c.jump(0x20, "is_ms_yes")
    c.emit("6121")
    c.jump(0x20, "is_ms_yes")
    c.emit("6601 02")
    c.label("is_ms_yes")
    c.emit("6611 02")

    # Force Center scope mode (return 0) in MR/DR for all FIX/Scroll checks.
    is_fix_pc = c.pc
    rx[p.scope_is_fix_ui : p.scope_is_fix_ui + 6] = branch(p.scope_is_fix_ui, is_fix_pc) + b"\x03\x03"
    rx[p.scope_is_fix : p.scope_is_fix + 6] = branch(p.scope_is_fix, is_fix_pc) + b"\x03\x03"
    c.emit("7ea1")
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x21, "mode_ret0")
    c.emit("7eb1", mov(14, p.settings_base))
    c.emit(branch(c.pc, p.scope_is_fix + 6))

    is_scroll_ui_pc = c.pc
    rx[p.scope_is_scroll_ui : p.scope_is_scroll_ui + 6] = branch(p.scope_is_scroll_ui, is_scroll_ui_pc) + b"\x03\x03"
    c.emit("7ea1")
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x21, "mode_ret0")
    c.emit("7eb1", mov(14, p.settings_base))
    c.emit(branch(c.pc, p.scope_is_scroll_ui + 6))

    is_scroll_pc = c.pc
    rx[p.scope_is_scroll : p.scope_is_scroll + 6] = branch(p.scope_is_scroll, is_scroll_pc) + b"\x03\x03"
    c.emit("7ea1")
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x21, "mode_ret0")
    c.emit("7eb1", mov(14, p.settings_base))
    c.emit(branch(c.pc, p.scope_is_scroll + 6))

    c.label("mode_ret0")
    c.emit("7eb1 6601 02")

    # Suppress band-boundary clear in MR/DR (matches PLUS 0xFFEC50BB).
    bchk_pc = c.pc
    rx[p.scope_band_chk : p.scope_band_chk + 4] = branch(p.scope_band_chk, bchk_pc, 5)
    c.emit("6e13")
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x21, "bchk_zero")
    c.emit("6f13")
    c.emit(branch(c.pc, p.fn_band_chk))
    c.label("bchk_zero")
    c.emit("6f13 6601 02")

    # Suppress tuning-step-change clears in MR/DR after initial cold-boot init
    # (0xFFEB5D18 seeds 17[scope]=0xFF so first Scope start still clears 0x00FF9471).
    sinit_pc = c.pc
    rx[p.scope_step_init - 2 : p.scope_step_init + 5] = branch(p.scope_step_init - 2, sinit_pc, 5) + b"\x03\x03\x03"
    c.emit("58fe c3f1 755eff")
    c.jump(0x20, "sinit_clear")
    c.emit("5b71")
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x21, "sinit_skip")
    c.label("sinit_clear")
    c.emit("5b71")
    c.emit(branch(c.pc, p.fn_scope_clear_all))
    c.label("sinit_skip")
    c.emit("02")

    sloop_pc = c.pc
    rx[p.scope_step_loop : p.scope_step_loop + 4] = branch(p.scope_step_loop, sloop_pc, 5)
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x21, "sloop_keep")
    c.emit("efb1")
    c.emit(branch(c.pc, p.fn_get_step))
    c.label("sloop_keep")
    c.emit("ef71 02")

    # Suppress single-band receiver-swap clear in MR/DR while preserving mode_changed (R14).
    sb_pc = c.pc
    rx[p.scope_sb_clear : p.scope_sb_clear + 6] = branch(p.scope_sb_clear, sb_pc) + b"\x03\x03"
    c.emit("7eae efb1")
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x21, "sb_skip")
    c.emit("7ebe", mov(1, p.ram_sb_swap))
    c.emit(branch(c.pc, p.scope_sb_clear + 6))
    c.label("sb_skip")
    c.emit("7ebe", mov(1, p.ram_sb_swap), "5812 801a")
    c.emit(branch(c.pc, p.scope_sb_clear + 12))

    # Allow MR/DR channel shifting whenever the scope is visible (incl. Single Sweep / Stop).
    sgate_pc = c.pc
    rx[p.scope_shift_gate : p.scope_shift_gate + 5] = branch(p.scope_shift_gate, sgate_pc, 5) + b"\x03"
    c.emit("ef61")
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x21, "sgate_ms")
    c.emit("ef61")
    c.emit(branch(c.pc, p.fn_b5983))
    c.label("sgate_ms")
    c.emit("ef61")
    c.emit(branch(c.pc, p.fn_b593c))

    # Channel-index shift in MR/DR (matches PLUS 0xFFEC4A9B..0xFFEC4B85).
    shift_pc = c.pc
    rx[p.scope_shift_entry : p.scope_shift_entry + 4] = branch(p.scope_shift_entry, shift_pc)
    c.emit("7eae efc1")
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x21, "shift_ms")
    c.emit("7ebe a889 efc6")
    c.emit(branch(c.pc, p.scope_shift_entry + 4))
    c.label("shift_ms")
    c.emit("7ebe efc6 75164c 4bd6 716b04")
    c.call(p.fn_b5830)
    c.emit("ef19 efc1")
    c.call(CENTER)
    c.emit("ef14 efc3 7613f800", mov(2, STATE), "4b23 ec35 4745")
    c.jump(0x20, "shift_noop")
    c.emit("593205 4792")
    c.jump(0x21, "shift_clear")
    c.emit("713316 6602")
    c.label("shift_scan")
    c.emit("4792")
    c.jump(0x22, "shift_clear")
    c.emit("ec35 6243 7425ffff00ff 4745")
    c.jump(0x20, "shift_found")
    c.emit("6212")
    c.jump(0x2E, "shift_scan")
    c.label("shift_found")
    c.emit("ef95 6815 4752")
    c.jump(0x20, "shift_noop")
    c.jump(0x23, "shift_right")
    c.emit("ff0852 661a")
    c.jump(0x2E, "shift_do")
    c.label("shift_right")
    c.emit("ff0825 660a")
    c.jump(0x2E, "shift_do")
    c.label("shift_clear")
    c.emit("754864 660a")
    c.label("shift_do")
    c.emit("efc1")
    c.call(UPDATE)
    c.emit("719eff")
    c.emit(branch(c.pc, p.scope_shift_apply))
    c.label("shift_noop")
    c.emit(branch(c.pc, p.scope_redraw + 4))
    c.finish()
    if c.pc > FREQ + 0x1000:
        raise ValueError(f"Memory Scope hooks overflowed reserved area: {c.pc:#x} > {FREQ + 0x1000:#x}")

    # Remaining PLUS 1.13 parity hooks in the free cave after UPDATE (0x1A828C..0x1A8400):
    # 1. Force Center Scope Mode (0) in MR/DR at the 4 remaining direct-read sites.
    # 2. Allow empty MR channels, bypass TSQL/DTCS, and use tuned-slot mode in squelch eval.
    c.pc = update_end_pc
    is_ms_sweeping_pc = c.pc
    c.emit("7ea6 ef16")
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x20, "ms_sw_no")
    c.emit("ef61")
    c.call(p.fn_b593c)
    c.emit("6101")
    c.jump(0x20, "ms_sw_no")
    c.emit("ef61")
    c.call(p.fn_b5983)
    c.emit("6101 fcdb11 3f6601")
    c.label("ms_sw_no")
    c.emit("6601 3f6601")

    # PLUS FFEC40FC: keep the stock A path (including receiver swap).
    # B needs the same slot's modulation and frequency, in R2 and R3.
    rx[p.scope_validate : p.scope_validate + 4] = branch(p.scope_validate, c.pc)
    c.emit("7ea6 ef16 6106")
    c.jump(0x21, "validate_b")
    c.emit(branch(c.pc, p.scope_validate + 4))
    c.label("validate_b")
    c.call(FREQ)
    c.emit("7ea1 ef61")
    c.call(MODE)
    c.emit("ef12 ef61 7eb3")
    c.call(p.fn_validate_mode_freq)
    c.emit("6101 fcdb10 3f6601")

    # In single-band swap only the background receiver follows the main sweep.
    rx_sweeping_pc = c.pc
    c.emit("7ea6 ef16")
    c.call(p.fn_scope_swap_active)
    c.emit("6101")
    c.jump(0x20, "rx_same_band")
    c.call(p.fn_af503)
    c.emit("4716")
    c.jump(0x20, "ms_sw_no")
    c.emit("ef16")
    c.label("rx_same_band")
    c.emit("ef61")
    c.call(is_ms_sweeping_pc)
    c.emit("3f6601")

    # Latch at dispatch. A stale latch must never override ordinary reception.
    rx[p.scope_rx_latch : p.scope_rx_latch + 4] = branch(p.scope_rx_latch, c.pc, 5)
    c.emit("ef81")
    c.call(rx_sweeping_pc)
    c.emit(mov(14, RX_SWEEP), "4b8e c3e1")
    c.emit(branch(c.pc, p.fn_scope_swap_active))

    # R6 = physical RX. Require both a latched slot and a live sweep.
    latched_pc = c.pc
    c.emit(mov(14, RX_SWEEP), "4b6e 58e1 6101")
    c.jump(0x20, "rx_idle")
    c.emit("ef61")
    c.call(rx_sweeping_pc)
    c.emit("ef6e 751e30", mov(15, p.ram_rx_base), "4bfe 6101")
    c.label("rx_idle")
    c.emit("02")

    mode_r14_common = c.pc
    c.emit("7eae")
    c.call(is_ms_pc)
    c.emit("6101")
    c.jump(0x21, "mode_r14_zero")
    c.emit("7ebe 5aee451b 02")
    c.label("mode_r14_zero")
    c.emit("7ebe 660e 02")

    mode_ui_line_pc = c.pc
    rx[p.scope_mode_ui_line : p.scope_mode_ui_line + 4] = branch(p.scope_mode_ui_line, mode_ui_line_pc, 5)
    c.emit("6e13 ef31")
    c.call(mode_r14_common)
    c.emit("6f13 02")

    mode_r6_pc = c.pc
    rx[p.scope_mode_cursor_src : p.scope_mode_cursor_src + 4] = branch(p.scope_mode_cursor_src, mode_r6_pc, 5)
    rx[p.scope_mode_cursor_wr : p.scope_mode_cursor_wr + 4] = branch(p.scope_mode_cursor_wr, mode_r6_pc, 5)
    c.emit("ef61")
    c.emit(branch(c.pc, mode_r14_common))

    mode_r1_pc = c.pc
    rx[p.scope_mode_band_clr : p.scope_mode_band_clr + 4] = branch(p.scope_mode_band_clr, mode_r1_pc, 5)
    c.emit("7ea1")
    c.call(mode_r14_common)
    c.emit("7eb1 02")

    empty_rf_pc = c.pc
    rx[p.scope_empty_rf_guard : p.scope_empty_rf_guard + 5] = branch(p.scope_empty_rf_guard, empty_rf_pc) + b"\x03"
    c.emit("6109")
    c.jump(0x21, "empty_rf_ok")
    c.emit("ef81")
    c.call(is_ms_sweeping_pc)
    c.emit("6101")
    c.jump(0x21, "empty_rf_ok")
    c.emit("660b")
    c.emit(branch(c.pc, p.scope_empty_rf_guard + 5))
    c.label("empty_rf_ok")
    c.emit(branch(c.pc, p.scope_empty_rf_guard + 10))

    tone_hw_pc = c.pc
    rx[p.scope_tone_hw_bypass : p.scope_tone_hw_bypass + 4] = branch(p.scope_tone_hw_bypass, tone_hw_pc, 5)
    c.call(p.fn_ef9da3)
    # PLUS FFF19B65: suppress hardware bypass during single-band swap.
    c.call(p.fn_scope_swap_active)
    c.emit("6101")
    c.jump(0x21, "tone_hw_done")
    c.call(p.fn_dual_band)
    c.emit("6101")
    c.jump(0x21, "tone_hw_same")
    c.call(p.fn_af503)
    c.emit("4716")
    c.jump(0x20, "tone_hw_same")
    c.emit("ef61 fde0f1")
    c.jump(0x2E, "tone_hw_check")
    c.label("tone_hw_same")
    c.emit("ef61")
    c.label("tone_hw_check")
    c.emit("7ea1")
    c.call(is_ms_sweeping_pc)
    c.emit("6101 7eb1")
    c.jump(0x20, "tone_hw_done")
    c.call(p.fn_rx_flag32)
    c.emit("6101")
    c.jump(0x21, "tone_hw_done")
    c.emit("3c0a00")
    c.label("tone_hw_done")
    c.emit("02")

    sq_empty_pc = c.pc
    rx[p.scope_sq_empty_ch : p.scope_sq_empty_ch + 4] = branch(p.scope_sq_empty_ch, sq_empty_pc, 5)
    c.call(latched_pc)
    c.jump(0x20, "sq_empty_orig")
    c.emit("59ef20 610f")
    c.jump(0x21, "sq_empty_orig")
    c.emit("ece1 6101")
    c.jump(0x20, "sq_empty_orig")
    c.emit("02")
    c.label("sq_empty_orig")
    c.emit("ef61")
    c.emit(branch(c.pc, p.fn_98a2b))

    sq_tone_pc = c.pc
    rx[p.scope_sq_tone_bypass : p.scope_sq_tone_bypass + 4] = branch(p.scope_sq_tone_bypass, sq_tone_pc, 5)
    c.call(latched_pc)
    c.jump(0x20, "sq_tone_orig")
    for field in (41, 32):
        c.emit("59ef", bytes([field]), "610f")
        c.jump(0x21, "sq_tone_orig")
    c.emit("6601 02")
    c.label("sq_tone_orig")
    c.emit("ef61")
    c.emit(branch(c.pc, p.fn_988d0))

    if c.pc > CENTER:
        raise ValueError(f"Memory Scope parity hooks overflowed UPDATE cave: {c.pc:#x} > {CENTER:#x}")
    c.pc = MODE + 0x80
    sq_mode_pc = c.pc
    rx[p.scope_sq_mode_chk : p.scope_sq_mode_chk + 7] = branch(p.scope_sq_mode_chk, sq_mode_pc, 5) + b"\x03\x03\x03"
    # Preserve the stock BCLR and mode resolver outside the active sweep RX.
    c.emit("f0ee")
    c.call(latched_pc)
    c.jump(0x20, "sq_mode_orig")
    c.emit("59e109 02")
    c.label("sq_mode_orig")
    c.emit("ef61")
    c.emit(branch(c.pc, p.fn_fc84c))
    c.finish()
    if c.pc > UPDATE:
        raise ValueError("Memory Scope mode hook overflowed MODE cave")
    return startup_pc


def _apply_scope(
    image,
    assets: dict,
    *,
    profile: fw_resolve.FirmwareProfile,
    startup_next: int | None = None,
    translations: dict[bytes, bytes] | None = None,
):
    def localized(raw: bytes, limit: int) -> bytes:
        if not translations:
            return raw
        source = raw.split(b"\0", 1)[0]
        label = translations.get(source, source) + b"\0"
        if len(label) > limit:
            raise ValueError(f"Memory Scope label exceeds reserved space: {source!r}")
        return label

    # Scope Mode (VFO/CALL) in the relocated settings descriptor.
    text = FREQ + 0xD00
    labels = assets["labels"]
    for offset, key in [(44, "en_hex"), (56, "jp_hex")]:
        label = bytes.fromhex(labels[key])
        if key == "jp_hex":
            label = localized(label, FREQ + 0xE00 - text)
        image[text : text + len(label)] = label
        pack_into(">I", image, ss.TABLE + 14 * 68 + offset, BASE + text)
        text += len(label)
    quick = bytes.fromhex(labels["quick_hex"])
    # The QUICK hook skips the 13-byte English string for the second language.
    quick = quick[:13] + localized(quick[13:], 0x60 - 13)
    image[FREQ + 0xE00 : FREQ + 0xE00 + len(quick)] = quick
    rx = bytearray(dat.word_swap(image))
    startup_pc = install(rx, assets["rx_snippets"], profile=profile, startup_next=startup_next)
    return dat.word_swap(rx), startup_pc


def install_bundle(ctx, *, assets_dir: Path = ASSETS_DIR):
    """Install Memory Scope via App Hub (auto-relocates settings table if needed)."""
    from tools.apps import app_hub as hub

    hub.ensure_settings_table_relocated(ctx)
    ctx.reserve_comp1(FREQ, FREQ + 0x1000, "mem_scope")
    ctx.reserve_ram(STATE, STATE + 2 * STRIDE, "mem_scope")

    assets = _load_assets(assets_dir)
    ctx.comp1[:], startup_pc = _apply_scope(
        ctx.comp1,
        assets,
        profile=ctx.profile,
        startup_next=ctx.startup_next,
        translations=ctx.app_labels.get("mem_scope"),
    )
    ctx.startup_next = startup_pc
    app_id = ctx.alloc_app_id()
    ctx.register_app(
        hub.AppDescriptor(
            app_id=app_id,
            flags=0,
            app_ver=0x00010000,
            slug="mem_scope",
            code_start=BASE + FREQ,
            code_size=0x1000,
            ram_state_addr=STATE,
            ram_state_size=2 * STRIDE,
        )
    )
    print(f"Memory Scope (App Hub): comp1=4096 B @ {BASE + FREQ:#010x}, RAM={2 * STRIDE} B @ {STATE:#x}")


def patch(rom, *, assets_dir: Path = ASSETS_DIR):
    p = fw_resolve.resolve_profile(rom)
    image = bytearray(ss.patch(rom))
    if image[FREQ : FREQ + 0x1000].strip(b"\xff"):
        raise ValueError("Occupied scope code area")
    pack_into(">I", image, p.heap_start_ptr, STATE + 2 * STRIDE)
    patched, _ = _apply_scope(image, _load_assets(assets_dir), profile=p, startup_next=0x197000)
    return patched


if __name__ == "__main__":
    ss.build_dat(OUT / "memory-scope.dat", patch)
