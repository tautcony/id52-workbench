"""Export a reference pseudo-C skeleton for ID-52 / ID-52 PLUS CODE_HI.

Uses the repository's own MDE=0 RX disassembler (``tools._id52.rxdis``) to
discover functions, lift RX instructions to readable pseudo-C with basic-block
constant/address annotations, and shard the output under ``build/pseudoc/``
alongside ``index.tsv`` and ``callgraph.json`` for downstream analysis tasks.

Supports both raw 2 MiB ``component1.bin`` / ``CODE_HI.BIN`` images and factory
``.dat`` packages (extracting ``component1.bin`` automatically via
``tools._id52.dat.unpack``).

Usage::

    python3 -m tools.analysis.export_pseudoc_skeleton
    python3 -m tools.analysis.export_pseudoc_skeleton --rom 52PLUSE113.dat --out build/pseudoc/plus113
    python3 -m tools.analysis.export_pseudoc_skeleton --rom Dump/CODE_HI.BIN --out build/pseudoc/code_hi
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from emu.core.memory import MemoryBus
from tools._id52 import dat
from tools._id52.rxdis import RxDisassembler
from tools.analysis.paths import BUILD, FIXTURES, input_name


@dataclass(frozen=True)
class Profile:
    name: str
    code_regions: tuple[tuple[str, int, int], ...]
    rodata_start: int
    rodata_end: int
    main_base_page: int
    known_symbols: dict[int, str]


# Verified symbols from docs/evidence/ & docs/hardware/ (ID-52 v1.27).
KNOWN_SYMBOLS_127: dict[int, str] = {
    0xFFE00430: "app_entry",
    0xFFE00615: "rtos_context_restore",
    0xFFE0068E: "rtos_event_queue_next",
    0xFFE006AE: "rtos_task_set_state",
    0xFFE00739: "rtos_task_wake",
    0xFFE0077E: "rtos_task_clear_bits",
    0xFFE007BC: "rtos_schedule",
    0xFFE0084B: "rtos_scan_ready",
    0xFFE00A84: "rtos_task_table_init",
    0xFFE80420: "vox_threshold_calc",
    0xFFE80A5F: "rtos_task_is_blocked",
    0xFFE80A74: "rtos_task_is_dormant",
    0xFFE96F28: "subcpu_rx_poll",
    0xFFE9742C: "subcpu_parse_frame",
    0xFFE974FA: "subcpu_copy_status_frame",
    0xFFE97D02: "subcpu_set_pll_pfl",
    0xFFE97D71: "subcpu_adc_read_temp",
    0xFFE97D82: "subcpu_adc_read_ttemp",
    0xFFE97D93: "subcpu_adc_read_dcin",
    0xFFE97DA4: "subcpu_adc_read_btkensa",
    0xFFE97DB5: "subcpu_adc_read_btsenc",
    0xFFE97DC6: "subcpu_adc_read_txi_v",
    0xFFE97DD7: "subcpu_adc_read_vox",
    0xFFEBF0BA: "interp_linear_u8",
    0xFFEC793B: "power_read_battery_sample",
    0xFFEC8176: "boot_event_poll",
    0xFFEFC945: "tx_power_oob_offset",
    0xFFEFCB64: "pa_overtemp_protect",
    0xFFEFCE0C: "pa_overcurrent_limit",
    0xFFEFD015: "tx_dev_temp_comp",
    0xFFEFDDBF: "rx_temp_comp_piecewise",
    0xFFEFDF38: "smeter_apply_comp",
    0xFFEFE6C4: "bq25703a_set_min_sys_v",
    0xFFEFF020: "ak2365_update_agc",
    0xFFEFFC47: "lmx2571_apply_cal_params",
    0xFFF004CE: "rx_bpf_apply_dac",
    0xFFF00600: "squelch_apply_comp",
    0xFFF010E9: "ref_osc_apply_dac",
    0xFFF01703: "squelch_eval_close",
    0xFFF03A98: "i2c_bq25703a_write_reg",
    0xFFF0719D: "dac_ic7_write_ch",
    0xFFF074B9: "ak2365_write_agc_regs",
    0xFFF07FDA: "tx_bias_id_apply_dac",
    0xFFF08463: "tx_power_po_apply_dac",
    0xFFFFE20C: "bl_faci_hw_init",
    0xFFFFE234: "bl_fcu_firmware_copy",
    0xFFFFE281: "Reset_Handler",
    0xFFFFE2F3: "bl_clock_init",
    0xFFFFE31D: "bl_osc_pll_setup",
    0xFFFFE3BE: "bl_init_ports_mpc",
    0xFFFFE76F: "bl_preset_gpio_warm_or_upd",
    0xFFFFE89F: "bl_check_update_marker",
    0xFFFFE8EE: "bl_copy_flasher_to_ram",
    0xFFFFEA36: "bsp_int_vect_init",
    0xFFFFECAB: "bsp_interrupt_open",
    0xFFFFECC5: "bsp_interrupt_control",
    0xFFFFF3E0: "ram_flasher_start",
    0xFFFFF428: "ram_flasher_resume",
    0xFFFFF493: "rf_copy_and_verify_all",
}

PROFILES: dict[str, Profile] = {
    "id52_127": Profile(
        name="id52_127",
        code_regions=(
            ("startup_rtos", 0xFFE00400, 0xFFE01AD0),
            ("main",         0xFFE64400, 0xFFF7DE00),
            ("tail",         0xFFF8A000, 0xFFF8FDCC),
            ("bootloader",   0xFFFFE000, 0xFFFFF794),
        ),
        rodata_start=0xFFE01AD0,
        rodata_end=0xFFE64400,
        main_base_page=0xFFE60000,
        known_symbols=KNOWN_SYMBOLS_127,
    ),
    "id52plus_113": Profile(
        name="id52plus_113",
        code_regions=(
            ("startup_rtos", 0xFFE08000, 0xFFE09E00),
            ("main",         0xFFE71000, 0xFFF95200),
            ("tail",         0xFFFA3000, 0xFFFA7E14),
            ("bootloader",   0xFFFFE000, 0xFFFFF794),
        ),
        rodata_start=0xFFE09E00,
        rodata_end=0xFFE71000,
        main_base_page=0xFFE70000,
        known_symbols={},
    ),
}

# Branch condition -> C comparison operator (comparing lhs vs rhs from prior CMP).
CC_TO_OP: dict[str, str] = {
    "EQ": "==",
    "NE": "!=",
    "GEU": ">=",
    "LTU": "<",
    "GTU": ">",
    "LEU": "<=",
    "GE": ">=",   # signed
    "LT": "<",    # signed
    "GT": ">",    # signed
    "LE": "<=",   # signed
    "PZ": ">= 0",
    "N": "< 0",
    "O": "/* overflow */",
    "NO": "/* !overflow */",
}

RE_BSR = re.compile(r"^BSR(?:\.[AW])?\s+0x([0-9A-Fa-f]+)$")
RE_BRA = re.compile(r"^BRA(?:\.[ASWB])?\s+0x([0-9A-Fa-f]+)$")
RE_BCC = re.compile(r"^B([A-Z]+)(?:\.[SWB])?\s+0x([0-9A-Fa-f]+)$")
RE_MOV_IMM_REG = re.compile(r"^MOV\.L\s+#0x([0-9A-Fa-f]+),\s*R(\d+)$")
RE_MOV_GEN = re.compile(r"^(MOVU?)\.([BWL])\s+(.+?),\s*(.+)$")
RE_ALU_2 = re.compile(
    r"^(ADD|SUB|MUL|AND|OR|XOR|CMP|TST|SHLL|SHLR|SHAR|MAX|MIN|DIV|DIVU)(?:\.[A-Z]+)?\s+(.+?),\s*R(\d+)$"
)
RE_ALU_3 = re.compile(
    r"^(ADD|SUB|MUL|AND|OR|SHLL|SHLR|SHAR)(?:\.[A-Z]+)?\s+(.+?),\s*R(\d+),\s*R(\d+)$"
)
RE_BIT_OP = re.compile(r"^(BSET|BCLR|BTST|BNOT)\s+(.+?),\s*(.+)$")
RE_MEM_DISP = re.compile(r"^(?:(\d+))?\[R(\d+)\]$")
RE_PUSHM = re.compile(r"^PUSHM\s+R(\d+)-R(\d+)$")
RE_POPM = re.compile(r"^POPM\s+R(\d+)-R(\d+)$")
RE_RTSD = re.compile(r"^RTSD\s+#0x([0-9A-Fa-f]+)(?:,\s*R(\d+)-R(\d+))?$")
RE_JSR = re.compile(r"^JSR\s+R(\d+)$")
RE_JMP = re.compile(r"^JMP\s+R(\d+)$")
RE_IMM = re.compile(r"^#0x([0-9A-Fa-f]+)$")
RE_REG = re.compile(r"^R(\d+)$")


@dataclass(slots=True)
class Insn:
    pc: int
    length: int
    text: str


@dataclass
class FuncInfo:
    addr: int
    end: int
    region: str
    insns: list[Insn]
    name: str = ""
    shard_file: str = ""
    callees: set[int] = field(default_factory=set)
    callers: set[int] = field(default_factory=set)
    jsr_count: int = 0
    mmio_refs: set[int] = field(default_factory=set)
    ram_refs: set[int] = field(default_factory=set)
    str_refs: list[tuple[int, str]] = field(default_factory=list)


def is_mmio(addr: int) -> bool:
    return (0x00080000 <= addr < 0x00100000) or (0x007E0000 <= addr < 0x00800000)


def is_ram(addr: int) -> bool:
    return 0x00000000 < addr < 0x00080000


def read_ascii_preview(rom: bytes, addr: int, profile: Profile, max_len: int = 40) -> str | None:
    """Return a printable ASCII preview if ``addr`` points to a C-string in .rodata."""
    if not (profile.rodata_start <= addr < profile.rodata_end):
        return None
    off = addr - 0xFFE00000
    if off < 0 or off >= len(rom):
        return None
    buf: list[int] = []
    for i in range(max_len + 1):
        if off + i >= len(rom):
            break
        b = rom[off + i]
        if b == 0:
            break
        if 0x20 <= b <= 0x7E:
            buf.append(b)
        else:
            return None
    if len(buf) < 3:
        return None
    s = bytes(buf[:max_len]).decode("ascii")
    if len(buf) > max_len:
        s += "..."
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("*/", "* /")


def disassemble_region(mem: MemoryBus, start: int, end: int) -> list[Insn]:
    d = RxDisassembler(mem)
    insns: list[Insn] = []
    pc = start
    while pc < end:
        text, length = d.disasm(pc)
        insns.append(Insn(pc, length, text))
        pc += length
    return insns


def discover_functions(
    region_insns: dict[str, list[Insn]],
    region_bounds: dict[str, tuple[int, int]],
    known_symbols: dict[int, str],
) -> list[FuncInfo]:
    """Identify function boundaries from BSR targets, known symbols, and post-return prologues."""
    valid_pcs: dict[int, str] = {}
    for region, insns in region_insns.items():
        for ins in insns:
            valid_pcs[ins.pc] = region

    starts_by_region: dict[str, set[int]] = defaultdict(set)

    # Seed known symbols and region starts
    for addr in known_symbols:
        r = valid_pcs.get(addr)
        if r is not None:
            starts_by_region[r].add(addr)
    for region, (s, _) in region_bounds.items():
        if s in valid_pcs:
            starts_by_region[region].add(s)

    # Collect all direct BSR targets + post-return prologue heuristics
    for region, insns in region_insns.items():
        prev_ended = False
        for ins in insns:
            m_bsr = RE_BSR.match(ins.text)
            if m_bsr:
                tgt = int(m_bsr.group(1), 16)
                tgt_region = valid_pcs.get(tgt)
                if tgt_region is not None:
                    starts_by_region[tgt_region].add(tgt)

            if prev_ended:
                if (
                    ins.text.startswith("PUSHM ")
                    or ins.text.startswith("SUB #")
                    or ins.text.startswith("MOV.L R1, ")
                ):
                    starts_by_region[region].add(ins.pc)
                prev_ended = False

            if ins.text in ("RTS", "RTE") or ins.text.startswith("RTSD "):
                prev_ended = True

    # Partition each region's instructions into FuncInfo objects
    funcs: list[FuncInfo] = []
    for region, insns in region_insns.items():
        starts = sorted(starts_by_region[region])
        if not starts:
            continue
        idx = 0
        n = len(insns)
        for s_i, start_addr in enumerate(starts):
            next_start = starts[s_i + 1] if s_i + 1 < len(starts) else region_bounds[region][1]
            while idx < n and insns[idx].pc < start_addr:
                idx += 1
            fn_insns: list[Insn] = []
            while idx < n and insns[idx].pc < next_start:
                fn_insns.append(insns[idx])
                idx += 1
            if not fn_insns:
                continue
            end_addr = fn_insns[-1].pc + fn_insns[-1].length
            name = known_symbols.get(start_addr, f"sub_{start_addr:08X}")
            funcs.append(FuncInfo(addr=start_addr, end=end_addr, region=region, insns=fn_insns, name=name))

    funcs.sort(key=lambda f: f.addr)
    return funcs


def shard_filename_for(fn: FuncInfo, profile: Profile) -> str:
    reg_starts = {name: s for name, s, _ in profile.code_regions}
    if fn.region == "startup_rtos":
        return f"00_startup_rtos_{reg_starts['startup_rtos']:08X}.c"
    if fn.region == "tail":
        return f"90_tail_{reg_starts['tail']:08X}.c"
    if fn.region == "bootloader":
        return f"99_bootloader_{reg_starts['bootloader']:08X}.c"
    page = fn.addr & 0xFFFF0000
    idx = ((page - profile.main_base_page) >> 16) + 1
    return f"{idx:02d}_main_{page:08X}.c"


def _ctype(sz: str, unsigned: bool) -> str:
    if sz == "B":
        return "uint8_t" if unsigned else "int8_t"
    if sz == "W":
        return "uint16_t" if unsigned else "int16_t"
    return "uint32_t"


def _fmt_mem(expr: str, sz: str, unsigned: bool, reg_consts: dict[int, int]) -> tuple[str, int | None]:
    """Format a memory operand ``disp[Rn]`` or ``[Rn]`` and resolve effective address if Rn is const."""
    m = RE_MEM_DISP.match(expr)
    if not m:
        return expr, None
    disp = int(m.group(1)) if m.group(1) else 0
    reg = int(m.group(2))
    ct = _ctype(sz, unsigned)
    ea: int | None = None
    if reg in reg_consts:
        ea = (reg_consts[reg] + disp) & 0xFFFFFFFF
        if is_mmio(ea):
            prefix = "MMIO8" if sz == "B" else ("MMIO16" if sz == "W" else "MMIO32")
            return f"{prefix}(0x{ea:08X}u)", ea
        if is_ram(ea):
            return f"*({ct} *)0x{ea:08X}u", ea
    if reg == 0:
        return f"*({ct} *)(sp + 0x{disp:X}u)" if disp else f"*({ct} *)sp", None
    if disp == 0:
        return f"*({ct} *)r{reg}", ea
    return f"*({ct} *)(r{reg} + 0x{disp:X}u)", ea


def _fmt_val(expr: str, sz: str, unsigned: bool, reg_consts: dict[int, int]) -> tuple[str, int | None]:
    m_imm = RE_IMM.match(expr)
    if m_imm:
        val = int(m_imm.group(1), 16)
        return (f"0x{val:X}u" if val >= 10 else f"{val}u"), None
    m_reg = RE_REG.match(expr)
    if m_reg:
        r = int(m_reg.group(1))
        return ("sp" if r == 0 else f"r{r}"), None
    return _fmt_mem(expr, sz, unsigned, reg_consts)


def lift_function(fn: FuncInfo, fn_names: dict[int, str], rom: bytes, profile: Profile) -> list[str]:
    """Lift a single function's instructions into readable pseudo-C lines."""
    labels: set[int] = set()
    for ins in fn.insns:
        for pat in (RE_BRA, RE_BCC):
            m = pat.match(ins.text)
            if m and m.lastindex is not None:
                tgt = int(m.group(m.lastindex), 16)
                if fn.addr <= tgt < fn.end:
                    labels.add(tgt)
                break

    body: list[str] = []
    reg_consts: dict[int, int] = {}
    last_cmp: tuple[str, str] | None = None
    seen_strings: set[int] = set()

    def record_addr(ea: int | None) -> str:
        if ea is None:
            return ""
        if is_mmio(ea):
            fn.mmio_refs.add(ea)
            return ""
        if is_ram(ea):
            fn.ram_refs.add(ea)
            return ""
        s = read_ascii_preview(rom, ea, profile)
        if s is not None:
            if ea not in seen_strings:
                seen_strings.add(ea)
                fn.str_refs.append((ea, s))
            return f' /* "{s}" */'
        return ""

    for ins in fn.insns:
        if ins.pc in labels:
            body.append(f"L_{ins.pc:08X}:")
            reg_consts.clear()
            last_cmp = None

        t = ins.text

        m = RE_BSR.match(t)
        if m:
            tgt = int(m.group(1), 16)
            fn.callees.add(tgt)
            cname = fn_names.get(tgt, f"sub_{tgt:08X}")
            body.append(f"    r1 = {cname}(r1, r2, r3, r4); /* {ins.pc:08X} */")
            for r in (1, 2, 3, 4, 5, 14, 15):
                reg_consts.pop(r, None)
            last_cmp = None
            continue

        m = RE_JSR.match(t)
        if m:
            fn.jsr_count += 1
            r = int(m.group(1))
            body.append(f"    r1 = ((uint32_t (*)(uint32_t, uint32_t, uint32_t, uint32_t))r{r})(r1, r2, r3, r4); /* {ins.pc:08X}: {t} */")
            for cr in (1, 2, 3, 4, 5, 14, 15):
                reg_consts.pop(cr, None)
            last_cmp = None
            continue

        m = RE_JMP.match(t)
        if m:
            r = int(m.group(1))
            body.append(f"    /* {ins.pc:08X}: {t} (indirect jump / switch) */")
            body.append(f"    return ((uint32_t (*)(void))r{r})();")
            reg_consts.clear()
            last_cmp = None
            continue

        m = RE_BRA.match(t)
        if m:
            tgt = int(m.group(1), 16)
            if fn.addr <= tgt < fn.end:
                body.append(f"    goto L_{tgt:08X};")
            else:
                cname = fn_names.get(tgt, f"sub_{tgt:08X}")
                fn.callees.add(tgt)
                body.append(f"    return {cname}(r1, r2, r3, r4); /* {ins.pc:08X}: tail-call {t} */")
            reg_consts.clear()
            last_cmp = None
            continue

        m = RE_BCC.match(t)
        if m and m.group(1) in CC_TO_OP:
            cc, tgt = m.group(1), int(m.group(2), 16)
            op = CC_TO_OP[cc]
            if last_cmp is not None and cc not in ("PZ", "N", "O", "NO"):
                cond = f"{last_cmp[0]} {op} {last_cmp[1]}"
            elif last_cmp is not None and cc in ("PZ", "N"):
                cond = f"(int32_t)({last_cmp[0]} - {last_cmp[1]}) {op}"
            else:
                cond = f"cc_{cc.lower()}"
            if fn.addr <= tgt < fn.end:
                body.append(f"    if ({cond}) goto L_{tgt:08X};")
            else:
                cname = fn_names.get(tgt, f"sub_{tgt:08X}")
                fn.callees.add(tgt)
                body.append(f"    if ({cond}) return {cname}(r1, r2, r3, r4); /* tail */")
            continue

        if t == "RTS":
            body.append("    return r1;")
            reg_consts.clear()
            last_cmp = None
            continue
        if t == "RTE":
            body.append("    return 0u; /* RTE */")
            reg_consts.clear()
            last_cmp = None
            continue
        m = RE_RTSD.match(t)
        if m:
            body.append(f"    return r1; /* {t} */")
            reg_consts.clear()
            last_cmp = None
            continue

        if RE_PUSHM.match(t) or RE_POPM.match(t):
            body.append(f"    /* {ins.pc:08X}: {t} */")
            continue

        m = RE_MOV_IMM_REG.match(t)
        if m:
            val = int(m.group(1), 16)
            rd = int(m.group(2))
            reg_consts[rd] = val
            note = record_addr(val)
            dname = "sp" if rd == 0 else f"r{rd}"
            val_str = f"0x{val:08X}u" if val >= 0x10000 else (f"0x{val:X}u" if val >= 10 else f"{val}u")
            body.append(f"    {dname} = {val_str};{note}")
            continue

        m = RE_MOV_GEN.match(t)
        if m:
            op, sz, src_raw, dst_raw = m.group(1), m.group(2), m.group(3), m.group(4)
            unsigned = (op == "MOVU") or (sz == "L")
            src, src_ea = _fmt_val(src_raw, sz, unsigned, reg_consts)
            dst, dst_ea = _fmt_val(dst_raw, sz, unsigned, reg_consts)
            note = record_addr(src_ea) or record_addr(dst_ea)
            m_dst_reg = RE_REG.match(dst_raw)
            if m_dst_reg:
                rd = int(m_dst_reg.group(1))
                m_src_reg = RE_REG.match(src_raw)
                if m_src_reg and int(m_src_reg.group(1)) in reg_consts:
                    reg_consts[rd] = reg_consts[int(m_src_reg.group(1))]
                else:
                    reg_consts.pop(rd, None)
            body.append(f"    {dst} = {src};{note}")
            continue

        m = RE_ALU_3.match(t)
        if m:
            op, src_raw, rs2, rd = m.group(1), m.group(2), int(m.group(3)), int(m.group(4))
            src, ea = _fmt_val(src_raw, "L", True, reg_consts)
            note = record_addr(ea)
            op_map = {"ADD": "+", "SUB": "-", "MUL": "*", "AND": "&", "OR": "|", "SHLL": "<<", "SHLR": ">>", "SHAR": ">>"}
            s2 = "sp" if rs2 == 0 else f"r{rs2}"
            d = "sp" if rd == 0 else f"r{rd}"
            reg_consts.pop(rd, None)
            body.append(f"    {d} = {s2} {op_map[op]} {src};{note}")
            last_cmp = None
            continue

        m = RE_ALU_2.match(t)
        if m:
            op, src_raw, rd = m.group(1), m.group(2), int(m.group(3))
            m_sz = re.match(r"^[A-Z]+\.(UB|UW|B|W|L)\s", t)
            if m_sz:
                suf = m_sz.group(1)
                alu_sz = suf[-1]
                alu_u = suf.startswith("U") or alu_sz == "L"
            else:
                alu_sz, alu_u = "L", True
            src, ea = _fmt_val(src_raw, alu_sz, alu_u, reg_consts)
            note = record_addr(ea)
            d = "sp" if rd == 0 else f"r{rd}"
            if op == "CMP":
                last_cmp = (d, src)
                if note:
                    body.append(f"    /* cmp({d}, {src}) */{note}")
                continue
            if op == "TST":
                last_cmp = (f"({d} & {src})", "0u")
                continue
            reg_consts.pop(rd, None)
            if op in ("MAX", "MIN", "DIV", "DIVU"):
                body.append(f"    {d} = {op.lower()}({d}, {src});{note}")
            else:
                op_map = {
                    "ADD": "+=", "SUB": "-=", "MUL": "*=", "AND": "&=",
                    "OR": "|=", "XOR": "^=", "SHLL": "<<=", "SHLR": ">>=", "SHAR": ">>=",
                }
                body.append(f"    {d} {op_map[op]} {src};{note}")
            last_cmp = None
            continue

        m = RE_BIT_OP.match(t)
        if m:
            op, bit_raw, dst_raw = m.group(1), m.group(2), m.group(3)
            bit, _ = _fmt_val(bit_raw, "B", True, reg_consts)
            dst, dst_ea = _fmt_val(dst_raw, "B", True, reg_consts)
            note = record_addr(dst_ea)
            if op == "BTST":
                last_cmp = (f"({dst} & (1u << {bit}))", "0u")
                continue
            if op == "BSET":
                body.append(f"    {dst} |= (1u << {bit});{note}")
            elif op == "BCLR":
                body.append(f"    {dst} &= ~(1u << {bit});{note}")
            else:
                body.append(f"    {dst} ^= (1u << {bit});{note}")
            m_dr = RE_REG.match(dst_raw)
            if m_dr:
                reg_consts.pop(int(m_dr.group(1)), None)
            continue

        body.append(f"    /* {ins.pc:08X}: {t} */")

    return body


def render_function(fn: FuncInfo, body: list[str], fn_names: dict[int, str]) -> str:
    size = fn.end - fn.addr
    header_lines = [
        "/* -------------------------------------------------------------------------",
        f" * {fn.name}  [0x{fn.addr:08X}..0x{fn.end:08X}]  ({size} B, {len(fn.insns)} insns)",
    ]
    if fn.callers:
        callers_s = ", ".join(fn_names.get(c, f"sub_{c:08X}") for c in sorted(fn.callers)[:8])
        if len(fn.callers) > 8:
            callers_s += f" (+{len(fn.callers) - 8} more)"
        header_lines.append(f" * Callers ({len(fn.callers)}): {callers_s}")
    if fn.callees:
        callees_s = ", ".join(fn_names.get(c, f"sub_{c:08X}") for c in sorted(fn.callees)[:8])
        if len(fn.callees) > 8:
            callees_s += f" (+{len(fn.callees) - 8} more)"
        header_lines.append(f" * Callees ({len(fn.callees)}): {callees_s}")
    if fn.mmio_refs:
        mmio_s = ", ".join(f"0x{a:08X}" for a in sorted(fn.mmio_refs)[:10])
        if len(fn.mmio_refs) > 10:
            mmio_s += f" (+{len(fn.mmio_refs) - 10} more)"
        header_lines.append(f" * MMIO: {mmio_s}")
    if fn.str_refs:
        strs_s = ", ".join(f'"{s}"' for _, s in fn.str_refs[:4])
        header_lines.append(f" * Strings: {strs_s}")
    header_lines.append(" * ------------------------------------------------------------------------- */")
    header_lines.append(f"uint32_t {fn.name}(uint32_t r1, uint32_t r2, uint32_t r3, uint32_t r4)")
    header_lines.append("{")
    header_lines.append("    uint32_t r5 = 0, r6 = 0, r7 = 0, r8 = 0, r9 = 0, r10 = 0, r11 = 0, r12 = 0, r13 = 0, r14 = 0, r15 = 0, sp = 0;")
    header_lines.extend(body)
    header_lines.append("}")
    header_lines.append("")
    return "\n".join(header_lines)


def write_symbols_header(out_dir: Path, funcs: list[FuncInfo], profile_name: str) -> None:
    lines = [
        f"/* Auto-generated reference declarations for {profile_name} CODE_HI pseudo-C skeleton.",
        " * Generated by: python3 -m tools.analysis.export_pseudoc_skeleton",
        " */",
        "#ifndef ID52_CODE_HI_SYMBOLS_H",
        "#define ID52_CODE_HI_SYMBOLS_H",
        "",
        "#include <stdint.h>",
        "",
        "#define MMIO8(addr)   (*(volatile uint8_t  *)(uintptr_t)(addr))",
        "#define MMIO16(addr)  (*(volatile uint16_t *)(uintptr_t)(addr))",
        "#define MMIO32(addr)  (*(volatile uint32_t *)(uintptr_t)(addr))",
        "",
    ]
    for fn in funcs:
        lines.append(f"uint32_t {fn.name}(uint32_t r1, uint32_t r2, uint32_t r3, uint32_t r4); /* 0x{fn.addr:08X} ({fn.shard_file}) */")
    lines.extend(["", "#endif /* ID52_CODE_HI_SYMBOLS_H */", ""])
    (out_dir / "symbols.h").write_text("\n".join(lines), encoding="utf-8")


def load_rom_image(rom_path: Path) -> bytes:
    """Load a 2 MiB CODE_HI image from a raw .bin or by unpacking a factory .dat."""
    raw = rom_path.read_bytes()
    if rom_path.suffix.lower() == ".dat":
        images, _ = dat.unpack(raw)
        by_name = dict(images)
        if "component1.bin" not in by_name:
            raise ValueError(f"No component1.bin found inside {rom_path}")
        raw = by_name["component1.bin"]
    if 0x100000 <= len(raw) < 0x200000:
        raw = raw.rjust(0x200000, b"\xff")
    if len(raw) != 0x200000:
        raise ValueError(f"Expected 2 MiB CODE_HI/component1 image, got {len(raw)} bytes: {rom_path}")
    return raw


def detect_profile(rom: bytes, requested: str) -> Profile:
    if requested != "auto":
        return PROFILES[requested]
    # ID-52 PLUS 1.13 component1 starts at 0xFFE08000 (first 32 KiB are 0xFF) and extends into 0xFFFA0000+.
    low_empty = all(b == 0xFF for b in rom[:0x8000])
    high_used = any(b != 0xFF for b in rom[0x1A0000:0x1A8000])
    if low_empty and high_used:
        return PROFILES["id52plus_113"]
    return PROFILES["id52_127"]


def export_skeleton(rom_path: Path, out_dir: Path, profile_name: str = "auto") -> dict[str, Any]:
    rom = load_rom_image(rom_path)
    profile = detect_profile(rom, profile_name)

    mem = MemoryBus(rom)
    region_insns: dict[str, list[Insn]] = {}
    region_bounds: dict[str, tuple[int, int]] = {}
    for name, s, e in profile.code_regions:
        region_insns[name] = disassemble_region(mem, s, e)
        region_bounds[name] = (s, e)

    funcs = discover_functions(region_insns, region_bounds, profile.known_symbols)
    fn_by_addr = {f.addr: f for f in funcs}
    fn_names = {f.addr: f.name for f in funcs}
    for fn in funcs:
        fn.shard_file = shard_filename_for(fn, profile)

    bodies: dict[int, list[str]] = {}
    for fn in funcs:
        bodies[fn.addr] = lift_function(fn, fn_names, rom, profile)

    for fn in funcs:
        for callee in fn.callees:
            if callee in fn_by_addr:
                fn_by_addr[callee].callers.add(fn.addr)

    out_dir.mkdir(parents=True, exist_ok=True)
    write_symbols_header(out_dir, funcs, profile.name)

    by_shard: dict[str, list[FuncInfo]] = defaultdict(list)
    for fn in funcs:
        by_shard[fn.shard_file].append(fn)

    total_c_lines = 0
    for shard, shard_funcs in sorted(by_shard.items()):
        shard_funcs.sort(key=lambda f: f.addr)
        chunks = [
            f"/* Auto-generated reference pseudo-C skeleton: {shard}",
            f" * Source: {rom_path.name} ({profile.name})  Functions: {len(shard_funcs)}  "
            f"Range: 0x{shard_funcs[0].addr:08X}..0x{shard_funcs[-1].end:08X}",
            " * NOTE: Reference-only skeleton lifted from RX disassembly (not compilable as-is).",
            " */",
            '#include "symbols.h"',
            "",
        ]
        for fn in shard_funcs:
            chunks.append(render_function(fn, bodies[fn.addr], fn_names))
        text = "\n".join(chunks)
        total_c_lines += text.count("\n")
        (out_dir / shard).write_text(text, encoding="utf-8")

    tsv_lines = ["addr\tend\tsize\tinsns\tname\tfile\tcallers\tcallees\tjsr\tmmio_count\tstrings"]
    for fn in funcs:
        strs = " | ".join(s for _, s in fn.str_refs[:3])
        tsv_lines.append(
            f"0x{fn.addr:08X}\t0x{fn.end:08X}\t{fn.end - fn.addr}\t{len(fn.insns)}\t"
            f"{fn.name}\t{fn.shard_file}\t{len(fn.callers)}\t{len(fn.callees)}\t"
            f"{fn.jsr_count}\t{len(fn.mmio_refs)}\t{strs}"
        )
    (out_dir / "index.tsv").write_text("\n".join(tsv_lines) + "\n", encoding="utf-8")

    cg = {
        "source": str(rom_path),
        "profile": profile.name,
        "function_count": len(funcs),
        "functions": {
            f"0x{fn.addr:08X}": {
                "name": fn.name,
                "end": f"0x{fn.end:08X}",
                "size": fn.end - fn.addr,
                "insns": len(fn.insns),
                "file": fn.shard_file,
                "callers": [f"0x{c:08X}" for c in sorted(fn.callers)],
                "callees": [f"0x{c:08X}" for c in sorted(fn.callees)],
                "jsr": fn.jsr_count,
                "mmio": [f"0x{a:08X}" for a in sorted(fn.mmio_refs)],
                "strings": [s for _, s in fn.str_refs],
            }
            for fn in funcs
        },
    }
    (out_dir / "callgraph.json").write_text(json.dumps(cg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    total_insns = sum(len(f.insns) for f in funcs)
    total_bytes = sum(f.end - f.addr for f in funcs)
    named_cnt = sum(1 for f in funcs if f.addr in profile.known_symbols)
    readme = [
        f"# {profile.name} CODE_HI 伪 C 参考骨架",
        "",
        f"- 源镜像：`{rom_path}`（profile: `{profile.name}`）",
        f"- 函数数：{len(funcs):,}（含 {named_cnt} 个已命名已知符号）",
        f"- 覆盖指令：{total_insns:,} 条（{total_bytes:,} B / {total_bytes / 1024:.1f} KiB）",
        f"- 生成伪 C 总行数：{total_c_lines:,} 行（分 {len(by_shard)} 个 64 KiB 分片文件）",
        "",
        "## 文件说明",
        "",
        "- `index.tsv`：全量函数索引（起止地址、大小、指令数、所在分片、调用/被调用数、MMIO 数、字符串预览），适合 `rg`/`awk` 快速定位。",
        "- `callgraph.json`：机器可读的调用图、MMIO 访问集合与字符串引用表，供分析脚本直接加载。",
        "- `symbols.h`：全部函数声明与 `MMIO8/16/32` 宏定义。",
        "- `*.c`：按 64 KiB 地址区间分片的伪 C 骨架（仅作静态分析参考，不保证直接编译通过）。",
        "",
        "## 分片清单",
        "",
        "| 文件 | 函数数 | 地址范围 |",
        "| --- | ---: | --- |",
    ]
    for shard, shard_funcs in sorted(by_shard.items()):
        readme.append(f"| `{shard}` | {len(shard_funcs)} | `0x{shard_funcs[0].addr:08X}..0x{shard_funcs[-1].end:08X}` |")
    (out_dir / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")

    return {
        "profile": profile.name,
        "functions": len(funcs),
        "insns": total_insns,
        "bytes": total_bytes,
        "shards": len(by_shard),
        "c_lines": total_c_lines,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 ID-52 / ID-52 PLUS CODE_HI 伪 C 参考骨架到 build/pseudoc/")
    parser.add_argument("--rom", type=Path, default=FIXTURES / "127/component1.bin", help="2 MiB CODE_HI / component1.bin 或原厂 .dat 路径（默认 %(default)s）")
    parser.add_argument("--out", type=Path, help="输出目录（默认 build/pseudoc/<镜像名>，component1.bin 和 CODE_HI.BIN 使用所在目录名）")
    parser.add_argument("--profile", choices=("auto", *PROFILES.keys()), default="auto", help="分区配置（默认 auto 自动识别）")
    args = parser.parse_args(argv)
    if not args.rom.exists():
        print(f"缺少固件镜像：{args.rom}")
        return 2
    if args.out is None:
        label = input_name(args.rom)
        if args.rom.name.lower() in {"component1.bin", "code_hi.bin"}:
            label = args.rom.parent.resolve().name or label
        args.out = BUILD / "pseudoc" / label
    stats = export_skeleton(args.rom, args.out, profile_name=args.profile)
    print(
        f"已生成伪 C 骨架 -> {args.out} (profile={stats['profile']})\n"
        f"  函数: {stats['functions']:,}  指令: {stats['insns']:,}  "
        f"代码: {stats['bytes'] / 1024:.1f} KiB  分片: {stats['shards']}  伪 C 行数: {stats['c_lines']:,}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
