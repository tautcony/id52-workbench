"""ID-52E Memory Channel Scope app (supports v1.22 / v1.23 / v1.25 / v1.26 / v1.27).

Loads pre-extracted PLUS RX code snippets and menu labels from
`tools/apps/memory_scope/assets/plus_snippets.json`. To re-extract from
`52PLUSE113.dat`, run `python3 -m tools.apps.memory_scope.extract_assets --out tools/apps/memory_scope/assets`.
"""

from __future__ import annotations

import json
from pathlib import Path
from struct import pack, pack_into

from tools._id52 import dat
from tools.analysis.paths import PROBES
from tools.apps import fw_resolve
from tools.apps import screensaver as ss
from tools.apps.memory_scope.extract_assets import ASSETS_DIR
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
    mov,
    near,
)

STATE = 0x74110
STRIDE = 0xF8
SLOTS = 0x16
FREQ = 0x1AA000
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
            "Run `python3 -m tools.apps.memory_scope.extract_assets --out tools/apps/memory_scope/assets` to extract them."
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
    c = RxAsm(rx, COUNT)
    c.bra_a(p.fn_b5830)
    c.bra_a(p.fn_b5983)

    # R1 = band. Return a pointer to the selected slot in R1, or zero for VFO/CALL.
    c.pc = UPDATE
    c.pushm(R6, R11)
    c.mov_l(R1, R6)
    c.call(p.fn_b593c)
    c.cmp(0, R1)
    c.beq("skip")
    c.mov_l(R6, R1)
    c.call(p.fn_98693)
    c.mov_l(R1, R7)
    c.cmp(0, R1)
    c.beq("supported")
    c.cmp(2, R1)
    c.bne("skip")
    c.label("supported")
    c.mov_l(R6, R1)
    c.call(p.fn_b5a0e)
    c.mov_l(R1, R8)
    c.call(p.fn_b5830)
    c.mov_l(R1, R9)
    c.cmp(R9, R8)
    c.bgeu("skip")
    c.mov_l(R6, R10)
    c.mul(STRIDE, R10)
    c.mov_l(STATE, R11)
    c.add(R10, R11)
    c.mov_l(R6, R1)
    c.call(CENTER)
    # Cache key: packed group/channel, mode and count. Refresh on sweep wrap.
    c.mov_l(ind(R11), R2)
    c.cmp(R2, R1)
    c.bne("fill")
    c.movu_b(disp(R11, 4), R2)
    c.cmp(R7, R2)
    c.bne("fill")
    c.movu_b(disp(R11, 5), R2)
    c.cmp(R9, R2)
    c.bne("fill")
    c.movu_b(disp(R11, 6), R2)
    c.cmp(R2, R8)
    c.bgeu("ready")
    c.label("fill")
    c.mov_l(R1, ind(R11))
    c.mov_b(R7, disp(R11, 4))
    c.mov_b(R9, disp(R11, 5))
    c.add(SLOTS, R11, R1)
    c.mov_l(R9, R2)
    c.mov_l(R6, R3)
    c.cmp(0, R7)
    c.beq("linear")
    c.call(GROUP)
    c.bra("ready")
    c.label("linear")
    c.call(LINEAR)
    c.label("ready")
    c.mov_b(R8, disp(R11, 6))
    c.shll(2, R8)
    c.add(R8, R11)
    c.add(SLOTS, R11, R1)
    c.rtsd(24, R6, R11)
    c.label("skip")
    c.mov_l(0, R1)
    c.rtsd(24, R6, R11)
    update_end_pc = c.pc

    # Frequency and modulation share the native sweep cursor.
    for start, original, read, center, grouped, linear in [
        (FREQ, FREQ + 0x80, p.fn_b5a0e, p.fn_98a2b, p.fn_9b300, p.fn_ed1a1),
        (MODE, p.fn_fc84c, p.fn_b5a0e, p.fn_fc84c, p.fn_9b309, p.fn_ed30e),
    ]:
        c.pc = start
        name = str(start)
        c.pushm(R6, R8)
        c.mov_l(R1, R6)
        c.call(UPDATE)
        c.cmp(0, R1)
        c.bne(name + "slot")
        c.mov_l(R6, R1)
        c.popm(R6, R8)
        c.bra_a(original)
        c.label(name + "slot")
        c.movu_b(ind(R1), R7)
        c.movu_w(disp(R1, 2), R8)
        c.mov_l(R6, R1)
        c.call(read)
        c.mov_l(R1, R2)
        c.call(p.fn_b5830)
        c.shlr(1, R1)
        c.cmp(R1, R2)
        c.bne(name + "other")
        c.mov_l(R6, R1)
        c.popm(R6, R8)
        c.bra_a(center)
        c.label(name + "other")
        c.cmp(0xFFFF, R8)
        c.beq(name + "empty")
        c.mov_l(R6, R1)
        c.call(p.fn_98693)
        c.cmp(0, R1)
        c.beq(name + "dr")
        c.mov_l(R7, R1)
        c.mov_l(R8, R2)
        c.call(p.fn_9ec65)
        c.cmp(0, R1)
        c.bne(name + "empty")
        c.mov_l(R7, R1)
        c.mov_l(R8, R2)
        c.popm(R6, R8)
        c.bra_a(grouped)
        c.label(name + "dr")
        c.mov_l(R8, R1)
        c.call(linear)
        if start == MODE:
            c.mov_l(BASE + COUNT + 8, R14)
            c.movu_b(idx(R14, R1), R1)
        c.rtsd(12, R6, R8)
        c.label(name + "empty")
        c.mov_l(0, R1)
        c.rtsd(12, R6, R8)
        if c.pc > start + 0x80:
            raise ValueError(f"Memory Scope slot resolver overflowed at {start:#x}")
    rx[COUNT + 8 : COUNT + 12] = bytes([5, 0, 1, 5])[::-1]
    # The LCD task passes the address of the language-specific Quick label in R14.
    c.pc = FREQ + 0xC00
    rx[p.scope_quick : p.scope_quick + 5] = branch(p.scope_quick, c.pc) + b"\x03"
    c.pushm(R1, R6)
    c.mov_l(R14, R6)
    c.mov_l(p.data_1c604, R1)
    c.cmp(R1, R6)
    c.beq("scope_label")
    c.mov_l(p.data_1c608, R1)
    c.cmp(R1, R6)
    c.bne("original_label")
    c.label("scope_label")
    c.push_l(R15)
    c.call(p.fn_af503)
    c.call(p.fn_98693)
    c.pop(R15)
    c.cmp(0, R1)
    c.beq("memory_label")
    c.cmp(2, R1)
    c.bne("original_label")
    c.label("memory_label")
    c.mov_l(p.data_1c604, R1)
    c.cmp(R1, R6)
    c.mov_l(BASE + FREQ + 0xE00, R14)
    c.beq("label_done")
    c.add(13, R14)
    c.bra("label_done")
    c.label("original_label")
    c.mov_l(ind(R6), R14)
    c.label("label_done")
    c.popm(R1, R6)
    c.mov_l(-1, R3)
    c.bra_a(p.scope_quick + 5)
    # Hide the VFO/CALL mode editor when the active scope follows memories.
    c.pc = FREQ + 0xC80
    rx[p.scope_hide_mode : p.scope_hide_mode + 4] = branch(p.scope_hide_mode, c.pc, 5)
    c.mov_l(R6, R1)
    c.call(p.fn_98693)
    c.cmp(0, R1)
    c.beq("hide_mode")
    c.cmp(2, R1)
    c.beq("hide_mode")
    c.mov_l(R6, R1)
    c.bra_a(p.fn_b593c)
    c.label("hide_mode")
    c.mov_l(0, R1)
    c.rts()
    # Validation and hardware dispatch must agree on the frequency.
    rx[p.scope_freq : p.scope_freq + 5] = branch(p.scope_freq, FREQ) + b"\x03"
    # Original entry trampoline for the non-memory paths.
    c.pc = FREQ + 0x80
    c.pushm(R6, R8)
    c.add(-16, R0, R0)
    c.bra_a(p.scope_freq + 5)
    c.pc = COUNT + 0x10
    rx[p.scope_disp1 : p.scope_disp1 + 4] = branch(p.scope_disp1, c.pc, 5)
    c.pushm(R6, R7)
    c.mov_l(R1, R6)
    c.call(FREQ)
    c.mov_l(R1, R7)
    c.mov_l(R6, R1)
    c.call(p.fn_98693)
    c.cmp(0, R1)
    c.beq("read_mode")
    c.cmp(2, R1)
    c.bne("keep_mode")
    c.label("read_mode")
    c.mov_l(R6, R1)
    c.call(MODE)
    c.mov_l(R1, R11)
    c.label("keep_mode")
    c.mov_l(R7, R1)
    c.rtsd(8, R6, R7)
    c.finish()
    rx[p.scope_disp2 : p.scope_disp2 + 7] = branch(p.scope_disp2, c.pc) + bytes(3)
    c.call(MODE)
    c.mov_l(1, R14)
    c.mov_l(R1, R11)
    c.bra_a(p.scope_disp2 + 7)
    # Clear per-band cache keys during startup via generic hook chain.
    c.pc = COUNT + 0x80
    startup_pc = c.pc

    def _clear_scope_cache() -> None:
        c.mov_l(STATE, R14)
        c.mov_l(R6, disp(R14, 4))
        c.mov_l(STATE + STRIDE, R14)
        c.mov_l(R6, disp(R14, 4))

    c.startup(p, startup_next, _clear_scope_cache)
    # Keep measured bars even when the receiver snapshot lags the dwell. Match PLUS
    # dwell timing (0xFFEC518A..0xFFEC519E, 0xFFEC5254..0xFFEC526E).
    c.pc = FREQ + 0xB00
    gate_pc = c.pc
    rx[p.scope_gate : p.scope_gate + 6] = branch(p.scope_gate, gate_pc, 5) + b"\x61\x09"
    c.mov_l(R11, R1)
    c.call(p.fn_98693)
    c.cmp(0, R1)
    c.beq("gate_ms")
    c.cmp(2, R1)
    c.bne("gate_done")
    c.label("gate_ms")
    c.cmp(0, R13)
    c.bne("gate_done")
    c.mov_l(p.ram_single_band, R14)
    c.movu_b(ind(R14), R14)
    c.mov_l(R11, R1)
    c.cmp(0, R14)
    c.beq("gate_noswap")
    c.and_(1, R1)
    c.bnot(0, R1)
    c.label("gate_noswap")
    c.mul(0x18, R1)
    c.mov_l(p.ram_rx_base, R14)
    c.add(R1, R14)
    c.movu_b(disp(R14, p.rx_sq_off), R14)
    c.cmp(0, R14)
    c.bne("gate_done")
    c.mov_l(0, R13)
    c.mov_l(0, R12)
    c.label("gate_done")
    c.mov_l(disp(R0, 16), R1)
    c.movu_b(R1, R9)
    c.rts()
    dwell_call_pc = c.pc
    rx[p.scope_dwell_call : p.scope_dwell_call + 4] = branch(p.scope_dwell_call, dwell_call_pc, 5)
    c.pushm(R1, R3)
    c.mov_l(R3, R1)
    c.call(p.fn_98693)
    c.mov_l(R1, R14)
    c.popm(R1, R3)
    c.cmp(0, R14)
    c.beq("dwell_ms")
    c.cmp(2, R14)
    c.bne("dwell_go")
    c.label("dwell_ms")
    c.or_(1, R2)
    c.label("dwell_go")
    c.bra_a(p.fn_dwell)
    dwell_set_pc = c.pc
    rx[p.scope_dwell_set : p.scope_dwell_set + 8] = branch(p.scope_dwell_set, dwell_set_pc, 5) + b"\x61\x0e\x03\x03"
    c.cmp(0, R1)
    c.bne("dset_slow")
    c.mov_l(R11, R1)
    c.call(p.fn_98693)
    c.cmp(0, R1)
    c.beq("dset_ms")
    c.cmp(2, R1)
    c.beq("dset_ms")
    c.mov_l(0, R1)
    c.bra("dset_store")
    c.label("dset_ms")
    c.mov_l(1, R1)
    c.bra("dset_store")
    c.label("dset_slow")
    c.mov_l(2, R1)
    c.label("dset_store")
    c.mov_b(R1, ind(R10))
    c.movu_b(ind(R6), R14)
    c.rts()
    c.finish()

    # Match PLUS 1.13 Memory Scope MR/DR channel-shift and clear-guard behavior.
    c.pc = FREQ + 0xE60
    is_ms_pc = c.pc
    c.call(p.fn_98693)
    c.cmp(0, R1)
    c.beq("is_ms_yes")
    c.cmp(2, R1)
    c.beq("is_ms_yes")
    c.mov_l(0, R1)
    c.rts()
    c.label("is_ms_yes")
    c.mov_l(1, R1)
    c.rts()

    # Force Center scope mode (return 0) in MR/DR for all FIX/Scroll checks.
    is_fix_pc = c.pc
    rx[p.scope_is_fix_ui : p.scope_is_fix_ui + 6] = branch(p.scope_is_fix_ui, is_fix_pc) + b"\x03\x03"
    rx[p.scope_is_fix : p.scope_is_fix + 6] = branch(p.scope_is_fix, is_fix_pc) + b"\x03\x03"
    c.push_l(R1)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("mode_ret0")
    c.pop(R1)
    c.mov_l(p.settings_base, R14)
    c.bra_a(p.scope_is_fix + 6)

    is_scroll_ui_pc = c.pc
    rx[p.scope_is_scroll_ui : p.scope_is_scroll_ui + 6] = branch(p.scope_is_scroll_ui, is_scroll_ui_pc) + b"\x03\x03"
    c.push_l(R1)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("mode_ret0")
    c.pop(R1)
    c.mov_l(p.settings_base, R14)
    c.bra_a(p.scope_is_scroll_ui + 6)

    is_scroll_pc = c.pc
    rx[p.scope_is_scroll : p.scope_is_scroll + 6] = branch(p.scope_is_scroll, is_scroll_pc) + b"\x03\x03"
    c.push_l(R1)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("mode_ret0")
    c.pop(R1)
    c.mov_l(p.settings_base, R14)
    c.bra_a(p.scope_is_scroll + 6)

    c.label("mode_ret0")
    c.pop(R1)
    c.mov_l(0, R1)
    c.rts()

    # Suppress band-boundary clear in MR/DR (matches PLUS 0xFFEC50BB).
    bchk_pc = c.pc
    rx[p.scope_band_chk : p.scope_band_chk + 4] = branch(p.scope_band_chk, bchk_pc, 5)
    c.pushm(R1, R3)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("bchk_zero")
    c.popm(R1, R3)
    c.bra_a(p.fn_band_chk)
    c.label("bchk_zero")
    c.popm(R1, R3)
    c.mov_l(0, R1)
    c.rts()

    # Suppress tuning-step-change clears in MR/DR after initial cold-boot init
    # (0xFFEB5D18 seeds 17[scope]=0xFF so first Scope start still clears 0x00FF9471).
    sinit_pc = c.pc
    rx[p.scope_step_init - 2 : p.scope_step_init + 5] = branch(p.scope_step_init - 2, sinit_pc, 5) + b"\x03\x03\x03"
    c.movu_b(ind(R15), R14)
    c.mov_b(R1, ind(R15))
    c.cmp(0xFF, R14)
    c.beq("sinit_clear")
    c.movu_b(R7, R1)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("sinit_skip")
    c.label("sinit_clear")
    c.movu_b(R7, R1)
    c.bra_a(p.fn_scope_clear_all)
    c.label("sinit_skip")
    c.rts()

    sloop_pc = c.pc
    rx[p.scope_step_loop : p.scope_step_loop + 4] = branch(p.scope_step_loop, sloop_pc, 5)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("sloop_keep")
    c.mov_l(R11, R1)
    c.bra_a(p.fn_get_step)
    c.label("sloop_keep")
    c.mov_l(R7, R1)
    c.rts()

    # Suppress single-band receiver-swap clear in MR/DR while preserving mode_changed (R14).
    sb_pc = c.pc
    rx[p.scope_sb_clear : p.scope_sb_clear + 6] = branch(p.scope_sb_clear, sb_pc) + b"\x03\x03"
    c.push_l(R14)
    c.mov_l(R11, R1)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("sb_skip")
    c.pop(R14)
    c.mov_l(p.ram_sb_swap, R1)
    c.bra_a(p.scope_sb_clear + 6)
    c.label("sb_skip")
    c.pop(R14)
    c.mov_l(p.ram_sb_swap, R1)
    c.movu_b(ind(R1), R2)
    c.mov_b(R2, disp(R1, 1))
    c.bra_a(p.scope_sb_clear + 12)

    # Allow MR/DR channel shifting whenever the scope is visible (incl. Single Sweep / Stop).
    sgate_pc = c.pc
    rx[p.scope_shift_gate : p.scope_shift_gate + 5] = branch(p.scope_shift_gate, sgate_pc, 5) + b"\x03"
    c.mov_l(R6, R1)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("sgate_ms")
    c.mov_l(R6, R1)
    c.bra_a(p.fn_b5983)
    c.label("sgate_ms")
    c.mov_l(R6, R1)
    c.bra_a(p.fn_b593c)

    # Channel-index shift in MR/DR (matches PLUS 0xFFEC4A9B..0xFFEC4B85).
    shift_pc = c.pc
    rx[p.scope_shift_entry : p.scope_shift_entry + 4] = branch(p.scope_shift_entry, shift_pc)
    c.push_l(R14)
    c.mov_l(R12, R1)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("shift_ms")
    c.pop(R14)
    c.mov_l(disp(R0, 12), R1)
    c.mov_l(R12, R6)
    c.bra_a(p.scope_shift_entry + 4)
    c.label("shift_ms")
    c.pop(R14)
    c.mov_l(R12, R6)
    c.mul(0x4C, R6)
    c.add(R13, R6)
    c.add(4, R6, R11)
    c.call(p.fn_b5830)
    c.mov_l(R1, R9)
    c.mov_l(R12, R1)
    c.call(CENTER)
    c.mov_l(R1, R4)
    c.mov_l(R12, R3)
    c.mul(STRIDE, R3)
    c.mov_l(STATE, R2)
    c.add(R2, R3)
    c.mov_l(ind(R3), R5)
    c.cmp(R4, R5)
    c.beq("shift_noop")
    c.movu_b(disp(R3, 5), R2)
    c.cmp(R9, R2)
    c.bne("shift_clear")
    c.add(SLOTS, R3, R3)
    c.mov_l(0, R2)
    c.label("shift_scan")
    c.cmp(R9, R2)
    c.bgeu("shift_clear")
    c.mov_l(ind(R3), R5)
    c.add(4, R3)
    c.and_(0xFF00FFFF, R5)
    c.cmp(R4, R5)
    c.beq("shift_found")
    c.add(1, R2)
    c.bra("shift_scan")
    c.label("shift_found")
    c.mov_l(R9, R5)
    c.shlr(1, R5)
    c.cmp(R5, R2)
    c.beq("shift_noop")
    c.bltu("shift_right")
    c.sub(R5, R2, R8)
    c.mov_l(1, R10)
    c.bra("shift_do")
    c.label("shift_right")
    c.sub(R2, R5, R8)
    c.mov_l(0, R10)
    c.bra("shift_do")
    c.label("shift_clear")
    c.mov_l(0x64, R8)
    c.mov_l(0, R10)
    c.label("shift_do")
    c.mov_l(R12, R1)
    c.call(UPDATE)
    c.add(-1, R9, R14)
    c.bra_a(p.scope_shift_apply)
    c.label("shift_noop")
    c.bra_a(p.scope_redraw + 4)
    c.finish()
    if c.pc > FREQ + 0x1000:
        raise ValueError(f"Memory Scope hooks overflowed reserved area: {c.pc:#x} > {FREQ + 0x1000:#x}")

    # Remaining PLUS 1.13 parity hooks in the free cave after UPDATE (0x1A828C..0x1A8400):
    # 1. Force Center Scope Mode (0) in MR/DR at the 4 remaining direct-read sites.
    # 2. Allow empty centers and validate B slots without changing receiver squelch.
    c.pc = update_end_pc
    is_ms_sweeping_pc = c.pc
    c.push_l(R6)
    c.mov_l(R1, R6)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.beq("ms_sw_no")
    c.mov_l(R6, R1)
    c.call(p.fn_b593c)
    c.cmp(0, R1)
    c.beq("ms_sw_no")
    c.mov_l(R6, R1)
    c.call(p.fn_b5983)
    c.cmp(0, R1)
    c.scne_l(R1)
    c.rtsd(4, R6, R6)
    c.label("ms_sw_no")
    c.mov_l(0, R1)
    c.rtsd(4, R6, R6)

    # PLUS FFEC40FC: keep the stock A path (including receiver swap).
    # B needs the same slot's modulation and frequency, in R2 and R3.
    rx[p.scope_validate : p.scope_validate + 4] = branch(p.scope_validate, c.pc)
    c.push_l(R6)
    c.mov_l(R1, R6)
    c.cmp(0, R6)
    c.beq("validate_stock")
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("validate_b")
    c.label("validate_stock")
    c.mov_l(R6, R1)
    c.bra_a(p.scope_validate + 4)
    c.label("validate_b")
    c.mov_l(R6, R1)
    c.call(FREQ)
    c.push_l(R1)
    c.mov_l(R6, R1)
    c.call(MODE)
    c.mov_l(R1, R2)
    c.mov_l(R6, R1)
    c.pop(R3)
    c.call(p.fn_validate_mode_freq)
    c.cmp(0, R1)
    c.sceq_l(R1)
    c.rtsd(4, R6, R6)

    mode_r14_common = c.pc
    c.push_l(R14)
    c.call(is_ms_pc)
    c.cmp(0, R1)
    c.bne("mode_r14_zero")
    c.pop(R14)
    c.movu_b(disp(R14, 0x1B45), R14)
    c.rts()
    c.label("mode_r14_zero")
    c.pop(R14)
    c.mov_l(0, R14)
    c.rts()

    mode_ui_line_pc = c.pc
    rx[p.scope_mode_ui_line : p.scope_mode_ui_line + 4] = branch(p.scope_mode_ui_line, mode_ui_line_pc, 5)
    c.pushm(R1, R3)
    c.mov_l(R3, R1)
    c.call(mode_r14_common)
    c.popm(R1, R3)
    c.rts()

    mode_r6_pc = c.pc
    rx[p.scope_mode_cursor_src : p.scope_mode_cursor_src + 4] = branch(p.scope_mode_cursor_src, mode_r6_pc, 5)
    rx[p.scope_mode_cursor_wr : p.scope_mode_cursor_wr + 4] = branch(p.scope_mode_cursor_wr, mode_r6_pc, 5)
    c.mov_l(R6, R1)
    c.bra_a(mode_r14_common)

    mode_r1_pc = c.pc
    rx[p.scope_mode_band_clr : p.scope_mode_band_clr + 4] = branch(p.scope_mode_band_clr, mode_r1_pc, 5)
    c.push_l(R1)
    c.call(mode_r14_common)
    c.pop(R1)
    c.rts()

    empty_rf_pc = c.pc
    rx[p.scope_empty_rf_guard : p.scope_empty_rf_guard + 5] = branch(p.scope_empty_rf_guard, empty_rf_pc) + b"\x03"
    c.cmp(0, R9)
    c.bne("empty_rf_ok")
    c.mov_l(R8, R1)
    c.call(is_ms_sweeping_pc)
    c.cmp(0, R1)
    c.bne("empty_rf_ok")
    c.mov_l(0, R11)
    c.bra_a(p.scope_empty_rf_guard + 5)
    c.label("empty_rf_ok")
    c.bra_a(p.scope_empty_rf_guard + 10)

    if c.pc > CENTER:
        raise ValueError(f"Memory Scope parity hooks overflowed UPDATE cave: {c.pc:#x} > {CENTER:#x}")
    c.finish()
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
    ctx.ram_cursor = max(ctx.ram_cursor, STATE + 2 * STRIDE)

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
    patched, _ = _apply_scope(image, _load_assets(assets_dir), profile=p, startup_next=0x1A9000)
    return patched


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT / "memory-scope.dat")
    ss.build_dat(parser.parse_args().out, patch)
