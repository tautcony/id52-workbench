"""Dynamic offset & instruction-signature resolver for ID-52E firmware (v1.22 / v1.23 / v1.25 / v1.26 / v1.27).

Resolves per-version table addresses, RAM addresses, callee addresses, and RX hook sites
via signature scanning and structural invariants, asserting a unique match for each.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from struct import pack, unpack_from

from tools._id52 import dat

BASE = 0xFFE00000


def _compile_sig(pattern: str) -> bytes:
    """Compile hex pattern with `??` wildcard bytes into a raw bytes regex."""
    parts: list[bytes] = []
    for tok in pattern.split():
        if tok == "??":
            parts.append(b".")
        else:
            parts.append(re.escape(bytes.fromhex(tok)))
    return b"".join(parts)


def find_unique(
    buf: bytes | bytearray,
    pattern: str,
    *,
    name: str,
    lo: int = 0,
    hi: int | None = None,
    offset: int = 0,
) -> int:
    """Find a unique signature match in `buf[lo:hi]` and return `match_start + offset`."""
    end = len(buf) if hi is None else hi
    regex = _compile_sig(pattern)
    hits = [lo + m.start() + offset for m in re.finditer(regex, buf[lo:end], re.DOTALL)]
    if len(hits) != 1:
        raise ValueError(
            f"Dynamic resolve failed for {name}: expected 1 match, got {len(hits)} "
            f"({[hex(h) for h in hits[:5]]})"
        )
    return hits[0]


def find_imm32_refs(rx: bytes | bytearray, va: int, *, limit: int = 0x190000) -> list[int]:
    """Return offsets of all little-endian 32-bit immediate occurrences of `va` in `rx[:limit]`."""
    pat = pack("<I", va)
    return [m.start() for m in re.finditer(re.escape(pat), rx[:limit])]


def _read_branch24_target(rx: bytes | bytearray, pc: int) -> int:
    """Decode signed 24-bit RX branch/call target (`opcode disp24`)."""
    disp = int.from_bytes(rx[pc + 1 : pc + 4], "little", signed=True)
    return pc + disp


@dataclass(frozen=True)
class FirmwareProfile:
    """Dynamically resolved tables, RAM/ROM pointers, callees, and RX hook sites for ID-52E."""

    # Core tables & heap
    heap_start_ptr: int
    menu0_items: int
    menu_tbl: int
    menu_ss_items: int
    menu_ss_idx: int
    menu_info_idx: int
    settings_tbl: int
    settings_count: int
    settings_refs: int
    settings_base: int
    dim_timer_off: int
    display_lang_off: int
    node_tbl: int
    node_count: int
    node_refs: int
    scr_tbl: int
    scr_count: int
    scr_refs: int
    scr_id_bound_cmp: int
    empty_str_va: int

    # Native list screen entrypoints (for app_info)
    list_render_fn: int
    list_init_fn: int
    list_scr_flags: int

    # Shared RAM / ROM data pointers
    model_ram: int
    theme_ram: int
    ram_ptt: int
    ram_screen: int
    ram_ss_busy: int
    ram_menu_idx: int
    ram_single_band: int
    ram_sb_swap: int
    ram_rx_base: int
    rx_sq_off: int
    data_159a8: int
    data_24cd4: int
    data_03241: int
    data_1c604: int
    data_1c608: int

    # Shared RX callee functions
    fn_89b03: int
    fn_12d808: int
    fn_12b91b: int
    fn_111cb9: int
    fn_11023d: int
    fn_12e1b9: int
    fn_af503: int
    fn_98693: int
    fn_ee3e2: int
    fn_ee402: int
    fn_98d1b: int
    fn_98cc3: int
    fn_9e8df: int
    fn_9ec65: int
    fn_ecfed: int
    fn_ee23b: int
    fn_b5830: int
    fn_b5983: int
    fn_b593c: int
    fn_b5a0e: int
    fn_98a2b: int
    fn_9b300: int
    fn_ed1a1: int
    fn_fc84c: int
    fn_9b309: int
    fn_ed30e: int
    fn_dwell: int
    fn_band_chk: int
    fn_get_step: int
    fn_scope_clear_all: int

    # Screen Saver hooks & displaced operands
    ss_startup: int
    ss_startup_op: bytes
    ss_startup_ram: int
    ss_backlight: int
    ss_backlight_ram: int
    ss_200ms: int
    ss_200ms_ram: int
    ss_lcd_cmp: int
    ss_lcd_cmp_target: int
    ss_lcd_draw: int
    ss_lcd_draw_imm: int

    # Memory Scope hooks
    scope_quick: int
    scope_hide_mode: int
    scope_validate: int
    fn_validate_mode_freq: int
    scope_freq: int
    scope_disp1: int
    scope_disp2: int
    scope_gate: int
    scope_dwell_call: int
    scope_dwell_set: int
    scope_is_fix_ui: int
    scope_is_scroll_ui: int
    scope_is_fix: int
    scope_is_scroll: int
    scope_step_init: int
    scope_shift_gate: int
    scope_shift_entry: int
    scope_shift_apply: int
    scope_redraw: int
    scope_band_chk: int
    scope_sb_clear: int
    scope_step_loop: int
    scope_mode_ui_line: int
    scope_mode_cursor_src: int
    scope_mode_band_clr: int
    scope_mode_cursor_wr: int
    scope_empty_rf_guard: int

    # 2048 hooks & displaced operand
    g2048_menu_cnt: int
    g2048_menu_rwrap: int
    g2048_menu_lwrap: int
    g2048_menu_id_hook: int
    g2048_menu_ico_hook: int
    g2048_key_hook: int
    g2048_key_ram: int
    menu_ent_hook: int
    menu_ent_target: int

    # Storage & GRP_FS synchronous file APIs (for storage_dump / sd_files / sd_loader)
    fn_fs_wait: int
    fn_fs_open: int
    fn_fs_open_submit: int
    fn_fs_close: int
    fn_fs_read: int
    fn_fs_read_submit: int
    fn_fs_write: int
    fn_fs_write_submit: int
    fn_fs_lseek: int
    fn_fs_lseek_submit: int
    fn_fs_mkdir_submit: int
    fn_fs_rmdir_submit: int
    fn_fs_opendir_submit: int
    fn_fs_closedir_submit: int
    fn_fs_readdir_submit: int
    fn_fs_rename_submit: int
    fn_fs_unlink_submit: int
    fn_fs_stat_submit: int
    fn_fs_setattr_submit: int
    fn_fs_media_info_submit: int
    fn_fs_sync_submit: int
    ram_sd_state: int
    ram_utc_offset: int
    fn_eeprom_read: int
    fn_spi_init: int
    fn_spi_reset: int
    fn_spi_read: int
    fn_spi_pin_a: int
    fn_spi_pin_b: int


def _find_cstr(c1: bytes | bytearray, text: bytes) -> int:
    hits = [m.start() + 1 for m in re.finditer(re.escape(b"\x00" + text + b"\x00"), c1)]
    return _unique(hits, repr(text))


def _unique(hits: list[int], name: str) -> int:
    if len(hits) != 1:
        raise ValueError(f"Expected one {name}, got {hits[:5]}")
    return hits[0]


def _find_menu_idx_by_ptr(c1: bytes | bytearray, menu_tbl: int, items_off: int) -> int:
    pat = pack(">I", BASE + items_off)
    hits = [idx for idx in range(256) if c1[menu_tbl + idx * 12 + 4 : menu_tbl + idx * 12 + 8] == pat]
    return _unique(hits, f"menu pointing to {items_off:#x}")


def _find_cstr_ptr(c1: bytes | bytearray, text: bytes, *, name: str) -> int:
    str_off = _find_cstr(c1, text)
    hits = [m.start() for m in re.finditer(re.escape(pack(">I", BASE + str_off)), c1[:0x40000])]
    if len(hits) != 1:
        raise ValueError(
            f"Dynamic resolve failed for {name}: expected 1 ptr to {str_off:#x}, "
            f"got {[hex(h) for h in hits[:5]]}"
        )
    return BASE + hits[0]


def resolve_profile(comp1: bytes | bytearray) -> FirmwareProfile:
    """Dynamically resolve every table, RAM/ROM pointer, callee, and hook site from component1."""
    rx = dat.word_swap(comp1)

    # 1. Heap start pointer (stock firmware value is 0x0005f300)
    heap_start_ptr = find_unique(
        comp1,
        "00 00 00 02 00 00 00 03 00 00 00 05",
        name="heap_start_ptr",
        lo=0x40000,
        hi=0x60000,
        offset=12,
    )

    # 2. Main MENU, Screen Saver menu & Information menu
    menu0_sig = "01 00 03 01 00 06 01 00 15 03 00 a5 01 00 1f 01 00 21 03 00 92 01 00 22 01 00 4e 01 00 1e"
    menu0_items = find_unique(comp1, menu0_sig, name="menu0_items", lo=0x1000, hi=0x10000)
    menu_tbl_ptrs = [m.start() - 4 for m in re.finditer(re.escape(pack(">I", BASE + menu0_items)), comp1[:0x40000])]
    if len(menu_tbl_ptrs) != 1:
        raise ValueError(f"Expected 1 MENU_TBL[0] pointer to {menu0_items:#x}, got {menu_tbl_ptrs}")
    menu_tbl = menu_tbl_ptrs[0]

    menu_ss_sig = "02 00 b5 02 00 b6 02 00 b7 02 00 b8 02 00 b9 02 00 ba 02 00 bb 02 00 bc"
    menu_ss_items = find_unique(comp1, menu_ss_sig, name="menu_ss_items", lo=0x1000, hi=0x10000)
    menu_ss_idx = _find_menu_idx_by_ptr(comp1, menu_tbl, menu_ss_items)
    info_items = find_unique(comp1, "01 00 c5 01 00 c6", name="menu_info_items", lo=0x1000, hi=0x10000)
    menu_info_idx = _find_menu_idx_by_ptr(comp1, menu_tbl, info_items)

    # 3. Settings descriptor table (68 B records)
    dim_str = _find_cstr(comp1, b"Dim Timer")
    dim_ptrs = [m.start() - 0x2C for m in re.finditer(re.escape(pack(">I", BASE + dim_str)), comp1[:0x40000])]
    if len(dim_ptrs) != 1:
        raise ValueError(f"Expected 1 Dim Timer record, got {[hex(x) for x in dim_ptrs]}")
    dim_timer_off = dim_ptrs[0]

    dl_str = _find_cstr(comp1, b"Display Language")
    dl_ptrs = [m.start() - 0x2C for m in re.finditer(re.escape(pack(">I", BASE + dl_str)), comp1[:0x40000])]
    if len(dl_ptrs) != 1:
        raise ValueError(f"Expected 1 Display Language record, got {[hex(x) for x in dl_ptrs]}")
    display_lang_off = dl_ptrs[0]

    def table(candidates, minimum, name):
        counts = {off: len(find_imm32_refs(rx, BASE + off)) for off in set(candidates) if off >= 0}
        selected = _unique([off for off, count in counts.items() if count >= minimum], name)
        return selected, counts[selected]

    settings_tbl, settings_refs = table((dim_timer_off - k * 68 for k in range(101, 251)), 30, "SETTINGS_TBL")
    settings_count = 0
    while True:
        off = settings_tbl + settings_count * 68
        if off + 68 > len(comp1) or comp1[off + 0x2C] != 0xFF or comp1[off + 0x2D] < 0xE0:
            break
        settings_count += 1

    # 4. NODE_TBL (32 B records) & SCR_TBL (20 B records)
    ver_str = _find_cstr(comp1, b"Version")
    ver_recs = [m.start() - 0x10 for m in re.finditer(re.escape(pack(">I", BASE + ver_str)), comp1[:0x40000])]
    # A second heavily referenced table has the same alignment but no ROM renderer.
    candidates = (r - k * 32 for r in ver_recs for k in range(1, 280))
    node_tbl, node_refs = table(
        (off for off in candidates if off >= 0x20000 and unpack_from(">I", comp1, off)[0] >= BASE),
        8, "NODE_TBL",
    )
    node_count = 273

    scr_tbl, scr_refs = table(
        (0x2F000 + m.start() for m in re.finditer(bytes.fromhex("00 01 ff 00"), comp1[0x2F000:0x32000])),
        8, "SCR_TBL"
    )
    scr_count = 274

    scr_ref0 = find_imm32_refs(rx, BASE + scr_tbl)[0]
    scr_id_bound_cmp = find_unique(rx, "76 04 11 01", name="scr_id_bound_cmp", lo=scr_ref0, hi=scr_ref0 + 0x80)
    empty_str_va = unpack_from(">I", comp1, display_lang_off + 0x30)[0]

    # Native list screen entrypoints derived directly from the Information menu screen entry
    info_page_sid = _unique(
        [sid for sid in range(1, scr_count) if comp1[scr_tbl + sid * 0x14 + 2] == menu_info_idx],
        "Information screen",
    )
    list_init_fn = unpack_from(">I", comp1, scr_tbl + info_page_sid * 0x14 + 4)[0]
    list_scr_flags = unpack_from(">I", comp1, scr_tbl + info_page_sid * 0x14 + 16)[0]
    list_render_fn = unpack_from(">I", comp1, node_tbl + (info_page_sid - 1) * 0x20)[0]

    # 5. Screen Saver hooks (unique opcode signatures)
    ss_200ms = find_unique(
        rx,
        "58 12 60 12 c3 12 fb 12 ?? ?? 04 00 58 12 62 12 c3 12 fb 12 ?? ?? 04 00 dc 12 62 12 d3 12 fb 12 ?? ?? 04 00 58 12 62 12 fd 20",
        name="ss_200ms",
        lo=0x90000,
        hi=0x120000,
        offset=18,
    )
    ss_200ms_ram = unpack_from("<I", rx, ss_200ms + 2)[0]

    ss_startup = find_unique(
        rx,
        "fb ?? ?? ?? 04 00 c3 e6 fb e2 b6 4f 04 00 d3 e6",
        name="ss_startup",
        lo=0x90000,
        hi=0x120000,
    )
    ss_startup_op = bytes(rx[ss_startup : ss_startup + 2])
    if ss_startup_op not in (b"\xfb\x12", b"\xfb\xe2"):
        raise ValueError(f"Unsupported startup MOV.L opcode {ss_startup_op.hex()}")
    ss_startup_ram = unpack_from("<I", rx, ss_startup + 2)[0]

    ss_backlight = find_unique(
        rx,
        "1a 62 1e 5b e1 38 81 fe fb e2 ?? ?? 04 00 66 01 f1 e7 03 2e 6e fb e2",
        name="ss_backlight",
        lo=0xE0000,
        hi=0x120000,
        offset=8,
    )
    ss_backlight_ram = unpack_from("<I", rx, ss_backlight + 2)[0]

    ss_lcd_cmp = find_unique(
        rx,
        "ff 00 ef 81 ef 72 ef 63 05 ?? ?? ?? 61 01 19 39 d3 fb 61 01 1b 2e 68 b0",
        name="ss_lcd_cmp",
        lo=0x110000,
        hi=0x150000,
        offset=8,
    )
    ss_lcd_cmp_target = _read_branch24_target(rx, ss_lcd_cmp)

    ss_lcd_draw = find_unique(
        rx,
        "75 5e 41 25 05 38 aa 01 fb f2 ?? ?? e1 ff fe 5e fe 7f 4e 5f 8e 61 0e 3a",
        name="ss_lcd_draw",
        lo=0x110000,
        hi=0x150000,
        offset=8,
    )
    ss_lcd_draw_imm = unpack_from("<I", rx, ss_lcd_draw + 2)[0]

    # 6. Memory Scope hooks
    scope_quick = find_unique(rx, "ec ee fb 36 ff", name="scope_quick", lo=0x110000, hi=0x150000)
    scope_hide_mode = find_unique(
        rx,
        "db 10 2e 10 5b 16 ef 61 05 ?? ?? ?? 61 01 21 42 66 11 2e 0d 5b 11 05",
        name="scope_hide_mode",
        lo=0x80000,
        hi=0xB0000,
        offset=8,
    )
    scope_freq = find_unique(rx, "6e 68 71 00 f0", name="scope_freq", lo=0xA0000, hi=0xD0000)
    scope_validate = find_unique(
        rx, "7e a6 ef 16 39 ?? ?? fb e2 ?? ?? 04 00 58 ee 61 0e 13 66 16 5b 62 66 03 ef 34 05",
        name="scope_validate", lo=scope_freq, hi=scope_freq + 0x800,
    )
    rx_dispatch = find_unique(
        rx, "c5 0a 07 28 05 ?? ?? ?? fb e2 ?? ?? 03 00 c7 a1 29 ef 81",
        name="rx_dispatch", lo=0xF0000, hi=0x120000, offset=4,
    )
    validate_call = find_unique(
        rx, "b2 7a a0 7b 05 ?? ?? ?? 85 ?? 3f 6b 08",
        name="validate_call", lo=rx_dispatch, hi=rx_dispatch + 0x200, offset=4,
    )
    fn_validate_mode_freq = _read_branch24_target(rx, validate_call)
    scope_disp1 = find_unique(
        rx,
        "e9 75 4e ff 2e 3c ef 81 05 ?? ?? ?? 66 1e ef 19 2e 30 fb e2",
        name="scope_disp1",
        lo=0xF0000,
        hi=0x120000,
        offset=8,
    )
    scope_disp2 = find_unique(
        rx,
        "05 ?? ?? ?? ef 19 ef d1 39 ?? ?? 66 1e ef 1b 61 06 13 e3 69 61 07 13 c3",
        name="scope_disp2",
        lo=scope_disp1,
        hi=scope_disp1 + 0x80,
        offset=8,
    )
    scope_gate = find_unique(
        rx,
        "62 1e df ef 61 0f 27 0a 61 9f 66 8d 28 04 ef ed a8 89 5b 19 61 09 1a",
        name="scope_gate",
        lo=0xA0000,
        hi=0xC0000,
        offset=16,
    )
    scope_dwell_call = find_unique(
        rx,
        "59 a1 3d ef b3 05 ?? ?? ?? 71 aa 3d 62 61 47 1c 24 05",
        name="scope_dwell_call",
        lo=scope_gate - 0x100,
        hi=scope_gate,
        offset=5,
    )
    fn_dwell = _read_branch24_target(rx, scope_dwell_call)
    scope_dwell_set = find_unique(
        rx,
        "39 ?? ?? 61 01 58 6e fd 74 f1 02 61 0e c3 a1",
        name="scope_dwell_set",
        lo=scope_gate,
        hi=scope_gate + 0x80,
        offset=7,
    )
    rx_ref = find_unique(
        rx,
        "fb 42 ?? ?? 04 00 75 15 18 4b 54 5a 45 ?? 04",
        name="ram_rx_base",
        lo=scope_gate - 0x100,
        hi=scope_gate,
    )
    ram_rx_base = unpack_from("<I", rx, rx_ref + 2)[0]
    sb_ref = find_unique(
        rx,
        "fb 12 ?? ?? 04 00 58 12 75 1a 4c",
        name="ram_single_band",
        lo=scope_gate - 0x100,
        hi=scope_gate,
    )
    ram_single_band = unpack_from("<I", rx, sb_ref + 2)[0]
    sq_fn = find_unique(
        rx,
        "75 11 18 4b 1e 5a ee ?? ?? 61 0e fc db 11 02",
        name="rx_sq_off",
        lo=0xD0000,
        hi=0x115000,
    )
    rx_sq_off = unpack_from("<H", rx, sq_fn + 7)[0]
    scope_is_scroll = find_unique(
        rx,
        "fb e2 ?? ?? 03 00 4b 1e 5a ee 45 1b 61 2e 1c 66 11 02 61 3e fc db 10 02",
        name="scope_is_scroll",
        lo=0xB0000,
        hi=0xC0000,
    )
    scope_is_fix = find_unique(
        rx,
        "fb e2 ?? ?? 03 00 4b 1e 5a ee 45 1b 61 0e 1c 66 01 02 61 2e fc db 11 02",
        name="scope_is_fix",
        lo=scope_is_scroll - 0x20,
        hi=scope_is_scroll,
    )
    scope_is_fix_ui = find_unique(
        rx,
        "fb e2 ?? ?? 03 00 4b 1e 5a ee 45 1b 61 0e 1c 66 01 02 61 2e fc db 11 02",
        name="scope_is_fix_ui",
        lo=0xB0000,
        hi=scope_is_fix,
    )
    scope_is_scroll_ui = scope_is_fix_ui + 0x18
    scope_step_init = find_unique(
        rx,
        "45 e1 11 10 c3 f1 5b 71 39 ?? ?? ef 79 66 0b 75 19 4c",
        name="scope_step_init",
        lo=0xB0000,
        hi=0xC0000,
        offset=6,
    )
    fn_scope_clear_all = scope_step_init + 2 + int.from_bytes(
        rx[scope_step_init + 3 : scope_step_init + 5], "little", signed=True
    )
    scope_shift_gate = find_unique(
        rx,
        "ef 61 39 ?? ?? 61 01 fb d2 ?? ?? 04 00 3a",
        name="scope_shift_gate",
        lo=0xB0000,
        hi=0xC0000,
    )
    scope_shift_entry = find_unique(
        rx,
        "a8 89 ef c6 75 16 4c 4b d6 71 6b 04 a8 6a 47 12 3a",
        name="scope_shift_entry",
        lo=0xB0000,
        hi=0xC0000,
    )
    scope_shift_apply = find_unique(
        rx,
        "71 9e ff 06 a1 09 08 08 75 58 64 23 0a ef c1 39",
        name="scope_shift_apply",
        lo=scope_shift_entry,
        hi=scope_shift_entry + 0x150,
        offset=8,
    )
    scope_redraw = find_unique(
        rx,
        "f8 14 00 05 ?? ?? ?? c5 06 13 10 a8 81 5b 1c",
        name="scope_redraw",
        lo=scope_shift_apply,
        hi=scope_shift_apply + 0x150,
        offset=3,
    )
    scope_band_chk = find_unique(
        rx,
        "5b 92 5b 61 05 ?? ?? ?? 61 01 fc db 11 0b 66 11 3f 69 04",
        name="scope_band_chk",
        lo=0xB0000,
        hi=0xC0000,
        offset=4,
    )
    fn_band_chk = _read_branch24_target(rx, scope_band_chk)
    scope_sb_clear = find_unique(
        rx,
        "fb 12 ?? ?? 04 00 58 12 45 12 01 19 5b ee 61 0e 21 0c 2e 16",
        name="scope_sb_clear",
        lo=0xB0000,
        hi=0xC0000,
    )
    ram_sb_swap = unpack_from("<I", rx, scope_sb_clear + 2)[0]
    scope_step_loop = find_unique(
        rx,
        "ef b1 b4 6f 05 ?? ?? ?? 47 71 20 0e ef b1 39",
        name="scope_step_loop",
        lo=0xB0000,
        hi=0xC0000,
        offset=4,
    )
    fn_get_step = _read_branch24_target(rx, scope_step_loop)
    scope_mode_ui_line = find_unique(
        rx,
        "fb e2 ?? ?? 03 00 4b 3e ef 26 5a ee 45 1b 61 0e 21 17",
        name="scope_mode_ui_line",
        lo=0xB0000,
        hi=0xC0000,
        offset=10,
    )
    scope_mode_cursor_src = find_unique(
        rx,
        "5b 16 ff 2e 67 5a ee 45 1b 61 0e 18 ef 61",
        name="scope_mode_cursor_src",
        lo=0x80000,
        hi=0x95000,
        offset=5,
    )
    scope_mode_band_clr = find_unique(
        rx,
        "f6 f2 64 1b 20 26 4b 1e 5a ee 45 1b 61 0e 20 1c",
        name="scope_mode_band_clr",
        lo=0xB0000,
        hi=0xC0000,
        offset=8,
    )
    scope_mode_cursor_wr = find_unique(
        rx,
        "4b 6e 5a ee 45 1b 61 0e 1b ef 78 cf 81 ef 62",
        name="scope_mode_cursor_wr",
        lo=0xB0000,
        hi=0xC0000,
        offset=2,
    )
    scope_empty_rf_guard = find_unique(
        rx,
        "61 09 18 66 0b ef be 38 ?? ?? ef 81 05",
        name="scope_empty_rf_guard",
        lo=0xF8000,
        hi=0x108000,
    )
    # 7. Game 2048 hooks
    g2048_menu_cnt = find_unique(
        rx,
        "fb e2 ?? ?? 04 00 5c ee 66 af 60 11 3c 2b 01 91 21 ef e1 fd 74 91 09 5b",
        name="g2048_menu_cnt",
        lo=0x70000,
        hi=0x90000,
        offset=8,
    )
    g2048_menu_rwrap = find_unique(
        rx,
        "61 93 23 10 66 04 2e 3d 5f 43 61 03 21 0f 66 94",
        name="g2048_menu_rwrap",
        lo=0x9C000,
        hi=0xA3000,
    )
    g2048_menu_lwrap = find_unique(rx, "66 94", name="g2048_menu_lwrap", lo=g2048_menu_rwrap, hi=g2048_menu_rwrap + 0x20)
    g2048_menu_id_hook = find_unique(
        rx,
        "ec 78 62 1e 62 15 58 88",
        name="g2048_menu_id_hook",
        lo=g2048_menu_cnt,
        hi=g2048_menu_cnt + 0x100,
    )
    g2048_menu_ico_hook = find_unique(
        rx,
        "e0 02 05 ?? ?? ?? 2e 59 ec 6f cf e7 ec 02 75 17 18 6c 3f 4b df 47 2a dc",
        name="g2048_menu_ico_hook",
        lo=0x110000,
        hi=0x150000,
        offset=8,
    )
    g2048_key_hook = find_unique(
        rx,
        "6f 68 04 ?? ?? ?? 6e 6a fb 62 ?? ?? 04 00 fb e2 ?? ?? 04 00 58 67 fb 82",
        name="g2048_key_hook",
        lo=0xA0000,
        hi=0xC0000,
        offset=8,
    )
    g2048_key_ram = unpack_from("<I", rx, g2048_key_hook + 2)[0]
    menu_ent_hook = find_unique(
        rx,
        "63 3e 4b e5 62 15 5c 51 05 ?? ?? ?? 2e ?? 63 3e fb f2",
        name="menu_ent_hook",
        lo=0x70000,
        hi=0x90000,
        offset=8,
    )
    menu_ent_target = _read_branch24_target(rx, menu_ent_hook)

    # 8. Shared RX callee functions
    fn_98693 = find_unique(rx, "fb e2 ?? ?? 03 00 4b 1e 72 ef 68 1b", name="fn_98693", lo=0x90000, hi=0xA0000)
    settings_base = unpack_from("<I", rx, fn_98693 + 2)[0]
    fn_89b03 = find_unique(rx, "fb e2 ?? ?? 04 00 f0 e5 02 fb e2 ?? ?? 04 00", name="fn_89b03", lo=0x88000, hi=0x8C000)
    fn_12d808 = find_unique(rx, "fb e2 ?? ?? 03 00 d3 e1 02 66 0e fb", name="fn_12d808", lo=0x12A000, hi=0x130000)
    fn_12b91b = find_unique(
        rx, "3f 69 0c 38 ?? ?? 6e 69 75 43 10 fb 22", name="fn_12b91b",
        lo=ss_lcd_draw, hi=ss_lcd_draw + 0x400,
    )
    fn_11023d = find_unique(rx, "b8 3d dc 3e 7e a6 ff 2f 15 76 0f 18 01 2b 08 fb", name="fn_11023d", lo=0x10E000, hi=0x112000)
    fn_111cb9 = find_unique(rx, "6e 67 ef 16 ef 27 ef 71 05 ?? ?? 01 61 11 21 30", name="fn_111cb9", lo=0x110800, hi=0x113000)
    fn_12e1b9 = find_unique(
        rx, "62 86 62 1a 62 1c 38 ?? ?? 3f 6d 0d 75 11 7c", name="fn_12e1b9",
        lo=g2048_menu_ico_hook, hi=g2048_menu_ico_hook + 0x100,
    )
    fn_af503 = find_unique(rx, "fb e2 ?? ?? 03 00 5a e1 62 1b 68 61", name="fn_af503", lo=0xAD000, hi=0xB1000)
    fn_ee3e2 = find_unique(rx, "6c 41 fb 22 ?? ?? 04 00 4b 12 a8 a9 59 11 45 02", name="fn_ee3e2", lo=0xED000, hi=0xF0000)
    fn_ee402 = find_unique(rx, "6c 41 fb 22 ?? ?? 04 00 4b 12 a8 a9 b8 91 02", name="fn_ee402", lo=fn_ee3e2 + 4, hi=fn_ee3e2 + 0x40)
    fn_98d1b = find_unique(rx, "fb e2 ?? ?? 04 00 4b 1e 5a e1 98 03", name="fn_98d1b", lo=0x97000, hi=0x9A000)
    fn_98cc3 = find_unique(rx, "6c 11 fb e2 ?? ?? 04 00 4b 1e 5a e1", name="fn_98cc3", lo=0x97000, hi=0x9A000)
    fn_ecfed = find_unique(rx, "fb e2 ?? ?? 04 00 5c e1 02 66 0e fb", name="fn_ecfed", lo=0xEC000, hi=0xEE000)
    fn_ee23b = find_unique(rx, "6e 6d ef 16 ef 27 ef 38 ef 49 05 ?? ?? ff 61 01", name="fn_ee23b", lo=0xED000, hi=0xEF500)
    fn_b5983 = find_unique(rx, "fb e2 ?? ?? 03 00 4b 1e 5a ee 64 1b 64 3e 61 1e 17", name="fn_b5983", lo=0xB4000, hi=0xB7000)
    fn_b593c = find_unique(rx, "fb e2 ?? ?? 03 00 4b 1e 5a e1 64 1b", name="fn_b593c", lo=0xB4000, hi=0xB7000)
    fn_b5a0e = find_unique(rx, "75 11 4c fb 22 ?? ?? 04 00 4b 12 88 a1 02", name="fn_b5a0e", lo=0xB4000, hi=0xB7000)
    fn_98a2b = find_unique(rx, "75 11 39 fb e2 ?? ?? 04 00 4b 1e 72 ee fe 02 ec e1 02", name="fn_98a2b", lo=0x97000, hi=0x9A000)
    fn_ed1a1 = find_unique(rx, "fb e2 ?? ?? 03 00 fe d1 ee 76 0e c3 09 24 06 5f e1 2e e0 fb 16 ff", name="fn_ed1a1", lo=0xEC000, hi=0xEE500)
    fn_fc84c = find_unique(rx, "ef 1e fb f2 ?? ?? 03 00 75 1e 78 4b", name="fn_fc84c", lo=0xFA000, hi=0xFE000)
    fn_9b309 = find_unique(rx, "38 7b 08 fb e2 ?? ?? 03 00 5a e1 1c", name="fn_9b309", lo=0x9A000, hi=0x9C500)
    fn_9b300 = find_unique(
        rx, "38 ?? ?? 39 ?? ?? 38 ?? ?? 38 7b 08 fb e2", name="fn_9b300",
        lo=fn_9b309 - 0x40, hi=fn_9b309 + 5,
    )
    fn_b5830 = find_unique(rx, "39 f5 ff 61 01 75 41 1f fd 74 f1 29 02 fb e2", name="fn_b5830", lo=fn_b593c - 0x200, hi=fn_b593c)
    fn_9e8df = find_unique(rx, "6e 6d 58 16 71 00 ec dc 27 ef 3d 75 56 66 59 08", name="fn_9e8df", lo=0x9D800, hi=0x9F000)
    fn_9ec65 = find_unique(rx, "75 51 64 fb e2 16 07 0c 07 20 23 75 51 65 20 2f", name="fn_9ec65", lo=fn_9e8df, hi=fn_9e8df + 0x500)
    fn_ed30e = find_unique(
        rx, "7e a6 ef 16 39 ?? ?? 61 01 21 10 5f 61 39 ?? ?? 61 01", name="fn_ed30e",
        lo=fn_ed1a1, hi=fn_ed1a1 + 0x300,
    )

    # 9. Shared RAM / ROM data pointers
    r47665_pc = find_unique(
        rx,
        "05 ?? ?? ?? fb e2 ?? ?? 04 00 f4 e5 20 47 5b 1e",
        name="ram_ptt",
        lo=0x70000,
        hi=0x80000,
        offset=4,
    )
    ram_ptt = unpack_from("<I", rx, r47665_pc + 2)[0]
    r47991_pc = find_unique(
        rx,
        "fb b2 ?? ?? 04 00 58 be 61 0e 17 05 ?? ?? ff 2e",
        name="ram_ss_busy",
        lo=0x7E000,
        hi=0x85000,
    )
    ram_ss_busy = unpack_from("<I", rx, r47991_pc + 2)[0]
    ram_menu_idx = unpack_from("<I", rx, g2048_menu_cnt - 6)[0]
    theme_pc = find_unique(
        rx,
        "ef 36 fb e2 ?? ?? ff 00 fb f2 ?? ?? e4 ff 58 ee a0 0a",
        name="theme_ram",
        lo=0x108000,
        hi=0x118000,
        offset=2,
    )
    theme_ram = unpack_from("<I", rx, theme_pc + 2)[0]
    d159a8_pc = find_unique(
        rx,
        "ec fe fb 52 ?? ?? e1 ff a8 84 62 12 6c 3e 4b e5 dc 5f",
        name="data_159a8",
        lo=0x105000,
        hi=0x110000,
        offset=2,
    )
    data_159a8 = unpack_from("<I", rx, d159a8_pc + 2)[0]
    d24cd4_pc = find_unique(
        rx,
        "00 51 fe 02 fb f2 ?? ?? e2 ff 68 2e 4b ef ec fe 61 8e 21 23",
        name="data_24cd4",
        lo=0x64000,
        hi=0x70000,
        offset=4,
    )
    data_24cd4 = unpack_from("<I", rx, d24cd4_pc + 2)[0]
    d03241_pc = find_unique(
        rx,
        "4b e5 ec 5e fb 52 ?? ?? e0 ff c3 46 fe c5 e1 61 8e",
        name="data_03241",
        lo=0x88000,
        hi=0x8E000,
        offset=4,
    )
    data_03241 = unpack_from("<I", rx, d03241_pc + 2)[0]
    data_1c604 = _find_cstr_ptr(comp1, b"Band Scope", name="data_1c604")
    data_1c608 = data_1c604 + 4
    # Struct-relative offsets invariant across the five supported versions
    model_ram = ram_menu_idx + (0x4504A - 0x44300)
    ram_screen = settings_base + (0x3D932 - 0x3BBD4)

    # 10. Storage & GRP_FS synchronous file APIs (for storage_dump)
    fn_fs_wait = find_unique(
        rx,
        "6e 67 ef 16 7f b8 fd 6a 0e 7d 0e 21 fb fb 72",
        name="fn_fs_wait",
        lo=0x120000,
        hi=0x150000,
    )
    fn_fs_open = find_unique(
        rx,
        "7e a6 ef 36 60 40 66 04 ef 03 05 ?? ?? ?? 75 42 46 39",
        name="fn_fs_open",
        lo=0x120000,
        hi=0x150000,
    )
    fn_fs_close = find_unique(
        rx,
        "66 02 05 ?? ?? ?? 75 42 46 39 ?? ?? 2e",
        name="fn_fs_close",
        lo=0x120000,
        hi=0x150000,
    )
    fn_fs_write = find_unique(
        rx,
        "6e 67 60 40 ef 36 ef 47 ef 04 05 ?? ?? ?? 75 42 46 39",
        name="fn_fs_write",
        lo=0x120000,
        hi=0x150000,
    )
    fn_fs_read = find_unique(
        rx,
        "7e a6 ef 46 60 40 ef 04 05 ?? ?? ?? 75 42 46 39",
        name="fn_fs_read",
        lo=fn_fs_close,
        hi=fn_fs_write,
    )
    fn_fs_lseek = find_unique(
        rx,
        "7e a6 ef 46 60 40 ef 04 05 ?? ?? ?? 75 42 46 39",
        name="fn_fs_lseek",
        lo=fn_fs_write,
        hi=fn_fs_write + 0x60,
    )
    fn_fs_open_submit = _read_branch24_target(rx, fn_fs_open + 10)
    fn_fs_write_submit = _read_branch24_target(rx, fn_fs_write + 10)
    fn_fs_mkdir_submit = find_unique(
        rx,
        "71 00 cc 66 04 f8 06 01 a0 0c a0 81",
        name="fn_fs_mkdir_submit",
        lo=0x160000,
        hi=0x190000,
    )
    fs_hi = fn_fs_mkdir_submit + 0x500
    fn_fs_rmdir_submit = find_unique(
        rx,
        "71 00 cc 66 03 f8 06 02 a0 0b a0 81",
        name="fn_fs_rmdir_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_opendir_submit = find_unique(
        rx,
        "71 00 cc 66 04 f8 06 06 a0 0c a0 81",
        name="fn_fs_opendir_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_closedir_submit = find_unique(
        rx,
        "71 00 cc 66 02 75 43 34 f8 06 07 a0 0a a0 81",
        name="fn_fs_closedir_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_readdir_submit = find_unique(
        rx,
        "71 00 cc 66 03 f8 06 09 a0 0b a0 81",
        name="fn_fs_readdir_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_rename_submit = find_unique(
        rx,
        "71 00 cc 66 03 f8 06 0a a0 0b a0 81",
        name="fn_fs_rename_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_unlink_submit = find_unique(
        rx,
        "71 00 cc 66 03 f8 06 0c a0 0b a0 81",
        name="fn_fs_unlink_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_stat_submit = find_unique(
        rx,
        "71 00 cc 66 03 f8 06 0d a0 0b a0 81",
        name="fn_fs_stat_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_setattr_submit = find_unique(
        rx,
        "71 00 cc 66 03 f8 06 0e a0 0b a0 81",
        name="fn_fs_setattr_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_read_submit = find_unique(
        rx,
        "71 00 cc 66 05 f8 06 11 a0 0d a0 81",
        name="fn_fs_read_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_lseek_submit = find_unique(
        rx,
        "71 00 cc 66 05 f8 06 13 a0 0d a0 81",
        name="fn_fs_lseek_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_media_info_submit = find_unique(
        rx,
        "71 00 cc 66 04 f8 06 17 a0 0c a0 81",
        name="fn_fs_media_info_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    fn_fs_sync_submit = find_unique(
        rx,
        "71 00 cc 66 03 f8 06 1a a0 0b a0 81",
        name="fn_fs_sync_submit",
        lo=fn_fs_mkdir_submit,
        hi=fs_hi,
    )
    ram_utc_offset = settings_base + 0x1B73
    sd_state_pc = find_unique(
        rx,
        "fb e2 ?? ?? 04 00 58 ee 60 3e 5b ee 61 1e 25 05 38 f0 00",
        name="ram_sd_state",
        lo=0x78000,
        hi=0x90000,
    )
    ram_sd_state = unpack_from("<I", rx, sd_state_pc + 2)[0]
    fn_eeprom_read = find_unique(
        rx,
        "61 03 6e 6b 20 65 ef 36 ef 27 ef 18",
        name="fn_eeprom_read",
        lo=0x0F0000,
        hi=0x120000,
    )
    spi_helper = find_unique(
        rx,
        "6e 69 71 00 ec 39 ?? ?? 39 ?? ?? 71 03 02 75 42 12 fb 1e ee ff 03 39",
        name="spi_helper",
        lo=0x080000,
        hi=0x0A0000,
    )

    def _bsr_w(pc: int) -> int:
        if rx[pc] != 0x39:
            raise ValueError(f"Expected BSR.W (0x39) at {BASE + pc:#x}, got {rx[pc]:#x}")
        return pc + int.from_bytes(rx[pc + 1 : pc + 3], "little", signed=True)

    fn_spi_init = _bsr_w(spi_helper + 5)
    fn_spi_reset = _bsr_w(spi_helper + 8)
    fn_spi_read = _bsr_w(spi_helper + 22)
    fn_spi_pin_a = _read_branch24_target(rx, spi_helper + 0x53)
    fn_spi_pin_b = _read_branch24_target(rx, spi_helper + 0x75)

    return FirmwareProfile(
        heap_start_ptr=heap_start_ptr,
        menu0_items=menu0_items,
        menu_tbl=menu_tbl,
        menu_ss_items=menu_ss_items,
        menu_ss_idx=menu_ss_idx,
        menu_info_idx=menu_info_idx,
        settings_tbl=settings_tbl,
        settings_count=settings_count,
        settings_refs=settings_refs,
        settings_base=settings_base,
        dim_timer_off=dim_timer_off,
        display_lang_off=display_lang_off,
        node_tbl=node_tbl,
        node_count=node_count,
        node_refs=node_refs,
        scr_tbl=scr_tbl,
        scr_count=scr_count,
        scr_refs=scr_refs,
        scr_id_bound_cmp=scr_id_bound_cmp,
        empty_str_va=empty_str_va,
        list_render_fn=list_render_fn,
        list_init_fn=list_init_fn,
        list_scr_flags=list_scr_flags,
        model_ram=model_ram,
        theme_ram=theme_ram,
        ram_ptt=ram_ptt,
        ram_screen=ram_screen,
        ram_ss_busy=ram_ss_busy,
        ram_menu_idx=ram_menu_idx,
        ram_single_band=ram_single_band,
        ram_sb_swap=ram_sb_swap,
        ram_rx_base=ram_rx_base,
        rx_sq_off=rx_sq_off,
        data_159a8=data_159a8,
        data_24cd4=data_24cd4,
        data_03241=data_03241,
        data_1c604=data_1c604,
        data_1c608=data_1c608,
        fn_89b03=fn_89b03,
        fn_12d808=fn_12d808,
        fn_12b91b=fn_12b91b,
        fn_111cb9=fn_111cb9,
        fn_11023d=fn_11023d,
        fn_12e1b9=fn_12e1b9,
        fn_af503=fn_af503,
        fn_98693=fn_98693,
        fn_ee3e2=fn_ee3e2,
        fn_ee402=fn_ee402,
        fn_98d1b=fn_98d1b,
        fn_98cc3=fn_98cc3,
        fn_9e8df=fn_9e8df,
        fn_9ec65=fn_9ec65,
        fn_ecfed=fn_ecfed,
        fn_ee23b=fn_ee23b,
        fn_b5830=fn_b5830,
        fn_b5983=fn_b5983,
        fn_b593c=fn_b593c,
        fn_b5a0e=fn_b5a0e,
        fn_98a2b=fn_98a2b,
        fn_9b300=fn_9b300,
        fn_ed1a1=fn_ed1a1,
        fn_fc84c=fn_fc84c,
        fn_9b309=fn_9b309,
        fn_ed30e=fn_ed30e,
        fn_dwell=fn_dwell,
        fn_band_chk=fn_band_chk,
        fn_get_step=fn_get_step,
        fn_scope_clear_all=fn_scope_clear_all,
        ss_startup=ss_startup,
        ss_startup_op=ss_startup_op,
        ss_startup_ram=ss_startup_ram,
        ss_backlight=ss_backlight,
        ss_backlight_ram=ss_backlight_ram,
        ss_200ms=ss_200ms,
        ss_200ms_ram=ss_200ms_ram,
        ss_lcd_cmp=ss_lcd_cmp,
        ss_lcd_cmp_target=ss_lcd_cmp_target,
        ss_lcd_draw=ss_lcd_draw,
        ss_lcd_draw_imm=ss_lcd_draw_imm,
        scope_quick=scope_quick,
        scope_hide_mode=scope_hide_mode,
        scope_validate=scope_validate,
        fn_validate_mode_freq=fn_validate_mode_freq,
        scope_freq=scope_freq,
        scope_disp1=scope_disp1,
        scope_disp2=scope_disp2,
        scope_gate=scope_gate,
        scope_dwell_call=scope_dwell_call,
        scope_dwell_set=scope_dwell_set,
        scope_is_fix_ui=scope_is_fix_ui,
        scope_is_scroll_ui=scope_is_scroll_ui,
        scope_is_fix=scope_is_fix,
        scope_is_scroll=scope_is_scroll,
        scope_step_init=scope_step_init,
        scope_shift_gate=scope_shift_gate,
        scope_shift_entry=scope_shift_entry,
        scope_shift_apply=scope_shift_apply,
        scope_redraw=scope_redraw,
        scope_band_chk=scope_band_chk,
        scope_sb_clear=scope_sb_clear,
        scope_step_loop=scope_step_loop,
        scope_mode_ui_line=scope_mode_ui_line,
        scope_mode_cursor_src=scope_mode_cursor_src,
        scope_mode_band_clr=scope_mode_band_clr,
        scope_mode_cursor_wr=scope_mode_cursor_wr,
        scope_empty_rf_guard=scope_empty_rf_guard,
        g2048_menu_cnt=g2048_menu_cnt,
        g2048_menu_rwrap=g2048_menu_rwrap,
        g2048_menu_lwrap=g2048_menu_lwrap,
        g2048_menu_id_hook=g2048_menu_id_hook,
        g2048_menu_ico_hook=g2048_menu_ico_hook,
        g2048_key_hook=g2048_key_hook,
        g2048_key_ram=g2048_key_ram,
        menu_ent_hook=menu_ent_hook,
        menu_ent_target=menu_ent_target,
        fn_fs_wait=fn_fs_wait,
        fn_fs_open=fn_fs_open,
        fn_fs_open_submit=fn_fs_open_submit,
        fn_fs_close=fn_fs_close,
        fn_fs_read=fn_fs_read,
        fn_fs_read_submit=fn_fs_read_submit,
        fn_fs_write=fn_fs_write,
        fn_fs_write_submit=fn_fs_write_submit,
        fn_fs_lseek=fn_fs_lseek,
        fn_fs_lseek_submit=fn_fs_lseek_submit,
        fn_fs_mkdir_submit=fn_fs_mkdir_submit,
        fn_fs_rmdir_submit=fn_fs_rmdir_submit,
        fn_fs_opendir_submit=fn_fs_opendir_submit,
        fn_fs_closedir_submit=fn_fs_closedir_submit,
        fn_fs_readdir_submit=fn_fs_readdir_submit,
        fn_fs_rename_submit=fn_fs_rename_submit,
        fn_fs_unlink_submit=fn_fs_unlink_submit,
        fn_fs_stat_submit=fn_fs_stat_submit,
        fn_fs_setattr_submit=fn_fs_setattr_submit,
        fn_fs_media_info_submit=fn_fs_media_info_submit,
        fn_fs_sync_submit=fn_fs_sync_submit,
        ram_sd_state=ram_sd_state,
        ram_utc_offset=ram_utc_offset,
        fn_eeprom_read=fn_eeprom_read,
        fn_spi_init=fn_spi_init,
        fn_spi_reset=fn_spi_reset,
        fn_spi_read=fn_spi_read,
        fn_spi_pin_a=fn_spi_pin_a,
        fn_spi_pin_b=fn_spi_pin_b,
    )
