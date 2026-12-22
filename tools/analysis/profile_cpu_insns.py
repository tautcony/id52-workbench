#!/usr/bin/env python3
"""Microbenchmark & coverage profiler for every implemented RxCpu instruction.

Builds minimal, self-contained RX instruction loops in ROM (BE MDE=0 word-swapped)
with valid RAM operands so every opcode and sub-decoder branch in ``emu/core/cpu.py``
can be verified and profiled individually under both CPython and PyPy.

Examples:
    .venv/bin/python tools/analysis/profile_cpu_insns.py --list
    .venv/bin/python tools/analysis/profile_cpu_insns.py --filter "0xED|0xEF|0xFD" --iterations 50000
    .venv/bin/python tools/analysis/profile_cpu_insns.py --filter "0xEC" --cprofile
    uv run --locked --isolated --python pypy3.11 python tools/analysis/profile_cpu_insns.py --warmup 20000 --iterations 200000
"""

from __future__ import annotations

import argparse
import cProfile
import pstats
import re
import struct
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from emu.core.cpu import PSW_I, PSW_Z, RxCpu, RxTrap
from emu.core.memory import MemoryBus

ROM_BASE = MemoryBus.ROM_BASE
RAM_WORK = 0x00010000
RAM_STACK = 0x00020000
RAM_SRC = 0x00014000
RAM_DST = 0x00018000


def word_swap(insn_bytes: bytes) -> bytes:
    """Convert LE-ordered RX instruction stream into BE MDE=0 ROM layout (addr ^ 3)."""
    padded = insn_bytes + b"\x00" * ((-len(insn_bytes)) % 4)
    return b"".join(padded[i : i + 4][::-1] for i in range(0, len(padded), 4))


def bra_w(offset: int) -> bytes:
    """Encode ``BRA.W disp16`` (0x38 lo hi) where ``offset`` is relative to instruction PC."""
    return bytes([0x38]) + struct.pack("<h", offset)


@dataclass
class InsnCase:
    name: str
    category: str
    code: bytes
    setup: Callable[[RxCpu, MemoryBus], Any] | None = None
    unroll: int = 64
    loop_tail: bytes | None = None  # None -> auto BRA.W back to ROM_BASE
    single_step_only: bool = False
    expect_trap: bool = False
    expect_waiting: bool = False
    note: str = ""


def _build_rom_for_case(case: InsnCase) -> tuple[bytes, int]:
    """Assemble an unrolled loop (or single-step image) and return (rom_bytes, body_count)."""
    if case.single_step_only or case.expect_trap or case.expect_waiting:
        stream = case.code
        return word_swap(stream), 1

    body = case.code * case.unroll
    if case.loop_tail is not None:
        stream = body + case.loop_tail
    else:
        disp = -len(body)
        if -32768 <= disp <= 32767:
            stream = body + bra_w(disp)
        else:
            # Fallback to BRA.A disp24 (0x04 d0 d1 d2)
            d24 = disp & 0xFFFFFF
            stream = body + bytes([0x04, d24 & 0xFF, (d24 >> 8) & 0xFF, (d24 >> 16) & 0xFF])
    return word_swap(stream), case.unroll


def _init_default_cpu(cpu: RxCpu, mem: MemoryBus) -> None:
    cpu.r[0] = RAM_STACK
    for i in range(1, 16):
        cpu.r[i] = 0x12340000 + i
    cpu.r[1] = RAM_DST
    cpu.r[2] = RAM_SRC
    cpu.r[3] = 4
    cpu.r[4] = RAM_WORK
    cpu.r[5] = RAM_WORK + 0x100
    cpu.r[6] = 0x00000003
    cpu.r[7] = 0x00000007
    cpu.r[8] = 0x3F800000  # 1.0f
    cpu.r[9] = 0x40000000  # 2.0f
    cpu.isp = RAM_STACK + 0x1000
    cpu.usp = RAM_STACK + 0x2000
    cpu.psw = PSW_I | PSW_Z
    mem.write_bytes(RAM_WORK, bytes(range(256)) * 4)
    mem.write_bytes(RAM_SRC, b"HELLO_ID52\x00" + b"\x00" * 64)
    mem.write_bytes(RAM_DST, b"HELLO_ID52\x00" + b"\x00" * 64)


def _setup_r4_work(cpu: RxCpu, mem: MemoryBus) -> None:
    cpu.r[4] = RAM_WORK


def _setup_str_ops(cpu: RxCpu, mem: MemoryBus) -> None:
    # SUNTIL / SWHILE / SCMPU / SMOVU / SMOVF / SMOVB / SSTR: reset R1/R2/R3 each iteration via ROM?
    # Note: with unroll=1 and R3=0 or short reset, or we embed MOV.L #imm32, R1/R2/R3 before the op!
    cpu.r[1] = RAM_DST
    cpu.r[2] = RAM_SRC
    cpu.r[3] = 4


def _mov_imm32(reg: int, val: int) -> bytes:
    return bytes([0xFB, (reg << 4) | 0x02]) + struct.pack("<I", val & 0xFFFFFFFF)


def _mov_uimm4(reg: int, val: int) -> bytes:
    return bytes([0x66, ((val & 0xF) << 4) | (reg & 0xF)])


def build_all_cases() -> list[InsnCase]:
    """Return a comprehensive list covering every implemented RxCpu instruction."""
    cases: list[InsnCase] = []
    add = cases.append

    # -- 0x00..0x0F ----------------------------------------------------------
    add(InsnCase("0x00_BRK", "control", b"\x00", unroll=1, expect_trap=True))
    add(InsnCase(
        "0x02_RTS+0x05_BSR.A",
        "control",
        # BSR.A +4 -> RTS at +4, then BRA.W back; simpler: BSR.A to +8 where RTS lives, +4 is BRA.W -4
        # PC+0: BSR.A +7 (4B) -> PC+4: BRA.W -4 (3B) -> PC+7: RTS (1B)
        b"\x05\x07\x00\x00" + bra_w(-4) + b"\x02",
        unroll=1,
        loop_tail=b"",
        note="BSR.A + RTS pair",
    ))
    add(InsnCase("0x03_NOP_single", "control", b"\x03", unroll=1, note="Single NOP + BRA.W loop"))
    add(InsnCase("0x03_NOP_sled", "control", b"\x03" * 16, unroll=1, note="16-byte NOP sled"))
    add(InsnCase("0x04_BRA.A", "control", b"\x04\x00\x00\x00", unroll=1, loop_tail=b"", note="BRA.A self-loop"))

    # -- 0x06: 2-op reg/mem ALU + extended ALU -------------------------------
    # Format: 0x06 | (mi<<6)|(subop<<2)|ld | (rs<<4)|rd
    for subop, sname in (
        (0x0, "SUB"), (0x1, "CMP"), (0x2, "ADD"), (0x3, "MUL"),
        (0x4, "AND"), (0x5, "OR"), (0x7, "SBB"), (0x8, "TST"),
    ):
        if subop == 0x8:
            # subop=8 is extended! Test 0x06 extended subops below
            continue
        add(InsnCase(f"0x06_{sname}_reg", "alu_06", bytes([0x06, (2 << 6) | (subop << 2) | 3, 0x67])))
        add(InsnCase(f"0x06_{sname}_mem_ind", "alu_06", bytes([0x06, (2 << 6) | (subop << 2) | 0, 0x47])))
        add(InsnCase(f"0x06_{sname}_mem_dsp8", "alu_06", bytes([0x06, (2 << 6) | (subop << 2) | 1, 0x47, 0x01])))
        add(InsnCase(f"0x06_{sname}_mem_dsp16", "alu_06", bytes([0x06, (2 << 6) | (subop << 2) | 2, 0x47, 0x01, 0x00])))

    for ext_op, ename in (
        (0x00, "SBB"), (0x02, "ADC"), (0x04, "MAX"), (0x05, "MIN"),
        (0x06, "EMUL"), (0x07, "EMULU"), (0x08, "DIV"), (0x09, "DIVU"),
        (0x0C, "TST"), (0x0D, "XOR"), (0x10, "XCHG"),
        (0x11, "ITOF"), (0x15, "UTOF"),
    ):
        add(InsnCase(f"0x06_ext_{ename}_reg", "alu_06_ext", bytes([0x06, (2 << 6) | (8 << 2) | 3, ext_op, 0x67])))
        add(InsnCase(f"0x06_ext_{ename}_mem", "alu_06_ext", bytes([0x06, (2 << 6) | (8 << 2) | 0, ext_op, 0x47])))

    # -- 0x08..0x0F: BRA.S ---------------------------------------------------
    for disp in range(3, 11):
        op = 0x08 | (disp & 7)
        add(InsnCase(f"0x{op:02X}_BRA.S_d{disp}", "branch", bytes([op]) + b"\x03" * (disp - 1), unroll=16))

    # -- 0x10..0x1F: BEQ.S / BNE.S ------------------------------------------
    add(InsnCase("0x13_BEQ.S_taken", "branch", b"\x13\x03\x03", unroll=32))
    add(InsnCase("0x1B_BNE.S_not_taken", "branch", b"\x1B", unroll=64))

    # -- 0x20..0x2E: BCnd.B / BRA.B ------------------------------------------
    for cc in range(0x0, 0xF):
        op = 0x20 | cc
        add(InsnCase(f"0x{op:02X}_BCnd.B_cc{cc:X}", "branch", bytes([op, 0x02]), unroll=64))

    # -- 0x38..0x3F ----------------------------------------------------------
    add(InsnCase("0x38_BRA.W", "branch", bra_w(3), unroll=64))
    add(InsnCase(
        "0x39_BSR.W+0x02_RTS",
        "branch",
        bytes([0x39, 0x06, 0x00]) + bra_w(-3) + b"\x02",
        unroll=1,
        loop_tail=b"",
    ))
    add(InsnCase("0x3A_BEQ.W", "branch", b"\x3A\x03\x00", unroll=64))
    add(InsnCase("0x3B_BNE.W", "branch", b"\x3B\x03\x00", unroll=64))
    add(InsnCase("0x3C_MOV.B_#u8_dsp5[R4]", "mov_imm_mem", b"\x3C\x04\x5A"))
    add(InsnCase("0x3D_MOV.W_#u8_dsp5[R4]", "mov_imm_mem", b"\x3D\x04\x5A"))
    add(InsnCase("0x3E_MOV.L_#u8_dsp5[R4]", "mov_imm_mem", b"\x3E\x04\x5A"))
    add(InsnCase(
        "0x3F_RTSD_regs",
        "control",
        # BSR.A +7 -> BRA.W -4 -> PUSHM R6-R7; RTSD #8, R6-R7
        b"\x05\x07\x00\x00" + bra_w(-4) + b"\x6E\x67\x3F\x67\x02",
        unroll=1,
        loop_tail=b"",
    ))

    # -- 0x40..0x5F: 2-op mem/reg ALU & MOVU ---------------------------------
    for subop, sname in (
        (0, "SUB"), (1, "CMP"), (2, "ADD"), (3, "MUL"),
        (4, "AND"), (5, "OR"), (6, "MOVU.B"), (7, "MOVU.W"),
    ):
        op_ind = (0x40 + (subop << 2)) | 0
        op_dsp8 = (0x40 + (subop << 2)) | 1
        op_dsp16 = (0x40 + (subop << 2)) | 2
        op_reg = (0x40 + (subop << 2)) | 3
        add(InsnCase(f"0x{op_ind:02X}_{sname}_[R4]", "alu_40_5f", bytes([op_ind, 0x47])))
        add(InsnCase(f"0x{op_dsp8:02X}_{sname}_d8[R4]", "alu_40_5f", bytes([op_dsp8, 0x47, 0x01])))
        add(InsnCase(f"0x{op_dsp16:02X}_{sname}_d16[R4]", "alu_40_5f", bytes([op_dsp16, 0x47, 0x01, 0x00])))
        add(InsnCase(f"0x{op_reg:02X}_{sname}_reg", "alu_40_5f", bytes([op_reg, 0x67])))

    # -- 0x60..0x6F ----------------------------------------------------------
    add(InsnCase("0x60_SUB_#u4", "alu_60_6f", b"\x60\x17"))
    add(InsnCase("0x61_CMP_#u4", "alu_60_6f", b"\x61\x17"))
    add(InsnCase("0x62_ADD_#u4", "alu_60_6f", b"\x62\x17"))
    add(InsnCase("0x63_MUL_#u4", "alu_60_6f", b"\x63\x37"))
    add(InsnCase("0x64_AND_#u4", "alu_60_6f", b"\x64\xF7"))
    add(InsnCase("0x65_OR_#u4", "alu_60_6f", b"\x65\x17"))
    add(InsnCase("0x66_MOV.L_#u4", "alu_60_6f", b"\x66\x57"))
    add(InsnCase(
        "0x67_RTSD_#u8",
        "control",
        # BSR.A +7 -> BRA.W -4 -> ADD #-4, R0 (0x60 0x40? no, SUB #4, R0 = 0x60 0x40); RTSD #4
        b"\x05\x07\x00\x00" + bra_w(-4) + b"\x60\x40\x67\x01",
        unroll=1,
        loop_tail=b"",
    ))
    for op, sname in (
        (0x68, "SHLR_lo"), (0x69, "SHLR_hi"),
        (0x6A, "SHAR_lo"), (0x6B, "SHAR_hi"),
        (0x6C, "SHLL_lo"), (0x6D, "SHLL_hi"),
    ):
        add(InsnCase(f"0x{op:02X}_{sname}", "shift_60_6f", bytes([op, 0x27])))
    add(InsnCase("0x6E_PUSHM+0x6F_POPM", "stack", b"\x6E\x67\x6F\x67", unroll=32))

    # -- 0x70..0x73: ADD #imm, Rs, Rd ----------------------------------------
    add(InsnCase("0x70_ADD_#i32", "alu_70_7f", b"\x70\x67\x01\x00\x00\x00"))
    add(InsnCase("0x71_ADD_#i8", "alu_70_7f", b"\x71\x67\x01"))
    add(InsnCase("0x72_ADD_#i16", "alu_70_7f", b"\x72\x67\x01\x00"))
    add(InsnCase("0x73_ADD_#i24", "alu_70_7f", b"\x73\x67\x01\x00\x00"))

    # -- 0x74..0x77: immediate ALU -------------------------------------------
    for sub, sname in (
        (0x0, "CMP"), (0x1, "MUL"), (0x2, "AND"), (0x3, "OR"),
        (0x4, "MOV.L"), (0x5, "CMP_u"), (0xC, "TST"), (0xD, "XOR"),
    ):
        add(InsnCase(f"0x75_{sname}_#i8", "alu_70_7f", bytes([0x75, (sub << 4) | 7, 0x05])))
        add(InsnCase(f"0x74_{sname}_#i32", "alu_70_7f", bytes([0x74, (sub << 4) | 7, 0x05, 0x00, 0x00, 0x00])))
        add(InsnCase(f"0x76_{sname}_#i16", "alu_70_7f", bytes([0x76, (sub << 4) | 7, 0x05, 0x00])))
        add(InsnCase(f"0x77_{sname}_#i24", "alu_70_7f", bytes([0x77, (sub << 4) | 7, 0x05, 0x00, 0x00])))

    # -- 0x78..0x7D: BSET / BCLR / BTST #imm5, Rd ----------------------------
    for op, bname in (
        (0x78, "BSET_lo"), (0x79, "BSET_hi"),
        (0x7A, "BCLR_lo"), (0x7B, "BCLR_hi"),
        (0x7C, "BTST_lo"), (0x7D, "BTST_hi"),
    ):
        add(InsnCase(f"0x{op:02X}_{bname}", "bit_reg", bytes([op, 0x37])))

    # -- 0x7E: 1-op reg ------------------------------------------------------
    for sub, sname in (
        (0x0, "NOT"), (0x1, "NEG"), (0x2, "ABS"), (0x3, "SAT"),
        (0x4, "RORC"), (0x5, "ROLC"),
    ):
        add(InsnCase(f"0x7E_{sname}", "unary_7e", bytes([0x7E, (sub << 4) | 7])))
    add(InsnCase("0x7E_PUSH.B+POP", "stack", b"\x7E\x87\x7E\xB7", unroll=32))
    add(InsnCase("0x7E_PUSH.W+POP", "stack", b"\x7E\x97\x7E\xB7", unroll=32))
    add(InsnCase("0x7E_PUSH.L+POP", "stack", b"\x7E\xA7\x7E\xB7", unroll=32))
    add(InsnCase("0x7E_PUSHC+POPC_FPSW", "stack", b"\x7E\xC3\x7E\xE3", unroll=32))

    # -- 0x7F: JMP/JSR/BRA.L/BSR.L/string/PSW/RTE/WAIT -----------------------
    add(InsnCase("0x7F_JMP_R6", "control", b"\x7F\x06", unroll=1, loop_tail=b"", setup=lambda c, m: c.r.__setitem__(6, ROM_BASE)))
    add(InsnCase("0x7F_JSR_R6+RTS", "control", b"\x7F\x16" + bra_w(-2) + b"\x02", unroll=1, loop_tail=b"", setup=lambda c, m: c.r.__setitem__(6, ROM_BASE + 5)))
    add(InsnCase("0x7F_BRA.L_R6", "control", b"\x7F\x46", unroll=1, loop_tail=b"", setup=lambda c, m: c.r.__setitem__(6, 0)))
    add(InsnCase("0x7F_BSR.L_R6+RTS", "control", b"\x7F\x56" + bra_w(-2) + b"\x02", unroll=1, loop_tail=b"", setup=lambda c, m: c.r.__setitem__(6, 5)))

    str_prefix = _mov_imm32(1, RAM_DST) + _mov_imm32(2, RAM_SRC) + _mov_uimm4(3, 4)
    add(InsnCase("0x7F_SUNTIL.B", "string", str_prefix + b"\x7F\x80", unroll=8))
    add(InsnCase("0x7F_SUNTIL.W", "string", str_prefix + b"\x7F\x81", unroll=8))
    add(InsnCase("0x7F_SUNTIL.L", "string", str_prefix + b"\x7F\x82", unroll=8))
    add(InsnCase("0x7F_SCMPU", "string", str_prefix + b"\x7F\x83", unroll=8))
    add(InsnCase("0x7F_SWHILE.B", "string", str_prefix + b"\x7F\x84", unroll=8))
    add(InsnCase("0x7F_SWHILE.W", "string", str_prefix + b"\x7F\x85", unroll=8))
    add(InsnCase("0x7F_SWHILE.L", "string", str_prefix + b"\x7F\x86", unroll=8))
    add(InsnCase("0x7F_SMOVU", "string", str_prefix + b"\x7F\x87", unroll=8))
    add(InsnCase("0x7F_SSTR.B", "string", str_prefix + b"\x7F\x88", unroll=8))
    add(InsnCase("0x7F_SSTR.W", "string", str_prefix + b"\x7F\x89", unroll=8))
    add(InsnCase("0x7F_SSTR.L", "string", str_prefix + b"\x7F\x8A", unroll=8))
    add(InsnCase("0x7F_SMOVB", "string", _mov_imm32(1, RAM_DST + 8) + _mov_imm32(2, RAM_SRC + 8) + _mov_uimm4(3, 4) + b"\x7F\x8B", unroll=8))
    add(InsnCase("0x7F_SMOVF", "string", str_prefix + b"\x7F\x8F", unroll=8))
    add(InsnCase("0x7F_SETPSW_C+CLRPSW_C", "psw", b"\x7F\xA0\x7F\xB0", unroll=32))
    add(InsnCase("0x7F_SETPSW_I+CLRPSW_I", "psw", b"\x7F\xA8\x7F\xB8", unroll=32))
    add(InsnCase(
        "0x7F_RTE",
        "control",
        # Push PSW, Push PC+7, RTE -> lands at BRA.W -6? Simpler: single_step_only!
        b"\x7F\x95",
        single_step_only=True,
        setup=lambda c, m: (c._push32(PSW_I), c._push32(ROM_BASE + 2)),
    ))
    add(InsnCase("0x7F_WAIT", "control", b"\x7F\x96", expect_waiting=True))

    # -- 0x80..0xAF: short-displacement MOV.B/W/L ----------------------------
    # R4 is 0x00010000; r_hi=4, r_lo=6 -> b1 = (4 << 4) | 6 = 0x46
    add(InsnCase("0x80_MOV.B_Rs_d5[R4]", "mov_dsp5", b"\x80\x46"))
    add(InsnCase("0x88_MOV.B_d5[R4]_Rd", "mov_dsp5", b"\x88\x46"))
    add(InsnCase("0x90_MOV.W_Rs_d5[R4]", "mov_dsp5", b"\x90\x46"))
    add(InsnCase("0x98_MOV.W_d5[R4]_Rd", "mov_dsp5", b"\x98\x46"))
    add(InsnCase("0xA0_MOV.L_Rs_d5[R4]", "mov_dsp5", b"\xA0\x46"))
    add(InsnCase("0xA9_MOV.L_d5[R4]_Rd", "mov_dsp5", b"\xA9\x46"))

    # -- 0xB0..0xBF: short-displacement MOVU.B/W -----------------------------
    add(InsnCase("0xB0_MOVU.B_d5[R4]_Rd", "mov_dsp5", b"\xB0\x46"))
    add(InsnCase("0xB8_MOVU.W_d5[R4]_Rd", "mov_dsp5", b"\xB8\x46"))

    # -- 0xC0..0xEF: general MOV.B/W/L matrix --------------------------------
    for sz, sname in ((0, "B"), (1, "W"), (2, "L")):
        base = 0xC0 + (sz << 4)
        # reg -> reg (ldd=3, lds=3)
        add(InsnCase(f"0x{base | 0xF:02X}_MOV.{sname}_R6_R7", "mov_c0_ef", bytes([base | 0xF, 0x67])))
        # [R4] -> R7 (ldd=3, lds=0)
        add(InsnCase(f"0x{base | 0xC:02X}_MOV.{sname}_[R4]_R7", "mov_c0_ef", bytes([base | 0xC, 0x47])))
        # dsp8[R4] -> R7 (ldd=3, lds=1)
        add(InsnCase(f"0x{base | 0xD:02X}_MOV.{sname}_d8[R4]_R7", "mov_c0_ef", bytes([base | 0xD, 0x47, 0x01])))
        # dsp16[R4] -> R7 (ldd=3, lds=2)
        add(InsnCase(f"0x{base | 0xE:02X}_MOV.{sname}_d16[R4]_R7", "mov_c0_ef", bytes([base | 0xE, 0x47, 0x01, 0x00])))
        # R7 -> [R4] (ldd=0, lds=3 -> hi=Rd=4, lo=Rs=7)
        add(InsnCase(f"0x{base | 0x3:02X}_MOV.{sname}_R7_[R4]", "mov_c0_ef", bytes([base | 0x3, 0x47])))
        # R7 -> dsp8[R4] (ldd=1, lds=3)
        add(InsnCase(f"0x{base | 0x7:02X}_MOV.{sname}_R7_d8[R4]", "mov_c0_ef", bytes([base | 0x7, 0x47, 0x01])))
        # R7 -> dsp16[R4] (ldd=2, lds=3)
        add(InsnCase(f"0x{base | 0xB:02X}_MOV.{sname}_R7_d16[R4]", "mov_c0_ef", bytes([base | 0xB, 0x47, 0x01, 0x00])))
        # [R4] -> [R5] (ldd=0, lds=0)
        add(InsnCase(f"0x{base | 0x0:02X}_MOV.{sname}_[R4]_[R5]", "mov_c0_ef", bytes([base | 0x0, 0x45])))

    # -- 0xF0..0xFB ----------------------------------------------------------
    add(InsnCase("0xF0_BSET_#bit_[R4]", "bit_mem", b"\xF0\x43"))
    add(InsnCase("0xF1_BCLR_#bit_d8[R4]", "bit_mem", b"\xF1\x4B\x01"))
    add(InsnCase("0xF2_BSET_#bit_d16[R4]", "bit_mem", b"\xF2\x43\x01\x00"))
    add(InsnCase("0xF4_BTST_#bit_[R4]", "bit_mem", b"\xF4\x43"))
    add(InsnCase("0xF5_BTST_#bit_d8[R4]", "bit_mem", b"\xF5\x43\x01"))
    add(InsnCase("0xF6_BTST_#bit_d16[R4]", "bit_mem", b"\xF6\x43\x01\x00"))
    add(InsnCase("0xF8_MOV.L_#i8_[R4]", "mov_imm_mem", b"\xF8\x46\x2A"))
    add(InsnCase("0xF9_MOV.W_#i16_d8[R4]", "mov_imm_mem", b"\xF9\x49\x01\x34\x12"))
    add(InsnCase("0xFA_MOV.B_#i8_d16[R4]", "mov_imm_mem", b"\xFA\x44\x01\x00\x55"))
    add(InsnCase("0xFB_MOV.L_#i32_R7", "mov_imm_reg", b"\xFB\x72\x78\x56\x34\x12"))
    add(InsnCase("0xFB_MOV.L_#i8_R7", "mov_imm_reg", b"\xFB\x76\x7F"))
    add(InsnCase("0xFB_MOV.L_#i16_R7", "mov_imm_reg", b"\xFB\x7A\x34\x12"))
    add(InsnCase("0xFB_MOV.L_#i24_R7", "mov_imm_reg", b"\xFB\x7E\x56\x34\x12"))

    # -- 0xFC: extended 2-op / bit / float / SCCnd / BMCnd -------------------
    for subop, sname in (
        (0x18, "BSET_R6_R7"), (0x19, "BCLR_R6_R7"),
        (0x1A, "BTST_R6_R7"), (0x1B, "BNOT_R6_R7"),
    ):
        add(InsnCase(f"0xFC_{sname}_reg", "fc_bit", bytes([0xFC, (subop << 2) | 3, 0x76])))
        add(InsnCase(f"0xFC_{sname}_mem", "fc_bit", bytes([0xFC, (subop << 2) | 0, 0x46])))
    add(InsnCase("0xFC_NEG", "fc_unary", b"\xFC\x07\x67"))
    add(InsnCase("0xFC_ABS", "fc_unary", b"\xFC\x0F\x67"))
    add(InsnCase("0xFC_NOT", "fc_unary", bytes([0xFC, (0x0E << 2) | 3, 0x67])))
    add(InsnCase("0xFC_STZ", "fc_cond", bytes([0xFC, (0x12 << 2) | 3, 0x67])))
    add(InsnCase("0xFC_STNZ", "fc_cond", bytes([0xFC, (0x13 << 2) | 3, 0x67])))
    for subop, sname in (
        (0x00, "SBB"), (0x02, "ADC"), (0x04, "MAX"), (0x05, "MIN"),
        (0x06, "EMUL"), (0x07, "EMULU"), (0x08, "DIV"), (0x09, "DIVU"),
        (0x0C, "TST"), (0x0D, "XOR"), (0x10, "XCHG"),
        (0x11, "ITOF"), (0x15, "UTOF"),
    ):
        add(InsnCase(f"0xFC_{sname}_reg", "fc_alu", bytes([0xFC, (subop << 2) | 3, 0x67])))
    for subop, sname in (
        (0x21, "FCMP"), (0x22, "FADD"), (0x23, "FMUL"),
        (0x24, "FDIV"), (0x25, "FTOI"), (0x29, "FTOU"),
    ):
        # R8=1.0f, R9=1.0f (avoid float32 overflow on repeated FMUL) -> rs=9, rd=8
        add(InsnCase(
            f"0xFC_{sname}",
            "fc_float",
            bytes([0xFC, (subop << 2) | 3, 0x98]),
            setup=lambda c, m: c.r.__setitem__(9, 0x3F800000),
        ))
    add(InsnCase("0xFC_SCCnd.B_reg", "fc_cond", bytes([0xFC, (0x34 << 2) | 3, 0x70])))
    add(InsnCase("0xFC_SCCnd.W_reg", "fc_cond", bytes([0xFC, (0x35 << 2) | 3, 0x70])))
    add(InsnCase("0xFC_SCCnd.L_reg", "fc_cond", bytes([0xFC, (0x36 << 2) | 3, 0x70])))
    add(InsnCase("0xFC_SCCnd.L_mem", "fc_cond", bytes([0xFC, (0x36 << 2) | 0, 0x40])))
    add(InsnCase("0xFC_BMCnd_mem", "fc_cond", bytes([0xFC, (0x38 << 2) | 0, 0x40])))
    add(InsnCase("0xFC_BNOT_mem", "fc_cond", bytes([0xFC, (0x38 << 2) | 0, 0x4F])))

    # -- 0xFD: ACC / [R+] / [-R] / MVTC / ROT / imm / shift / BMCnd / float --
    add(InsnCase("0xFD_MVTACHI", "fd_acc", b"\xFD\x17\x06"))
    add(InsnCase("0xFD_MVTACLO", "fd_acc", b"\xFD\x17\x16"))
    add(InsnCase("0xFD_MVFACHI", "fd_acc", b"\xFD\x1F\x07"))
    add(InsnCase("0xFD_MVFACLO", "fd_acc", b"\xFD\x1F\x17"))
    add(InsnCase("0xFD_MVFACMI", "fd_acc", b"\xFD\x1F\x27"))
    for sz, sname in ((0, "B"), (1, "W"), (2, "L")):
        # Pair [R4+] with [-R4] so R4 stays bounded in RAM_WORK!
        add(InsnCase(f"0xFD_MOV.{sname}_[R4+]+[-R4]_store", "fd_incdec", bytes([0xFD, 0x20 + sz, 0x46, 0xFD, 0x24 + sz, 0x46]), unroll=32))
        add(InsnCase(f"0xFD_MOV.{sname}_[R4+]+[-R4]_load", "fd_incdec", bytes([0xFD, 0x28 + sz, 0x46, 0xFD, 0x2C + sz, 0x46]), unroll=32))
    add(InsnCase("0xFD_MOVU.B_[R4+]+[-R4]", "fd_incdec", b"\xFD\x38\x46\xFD\x3C\x46", unroll=32))
    add(InsnCase("0xFD_MOVU.W_[R4+]+[-R4]", "fd_incdec", b"\xFD\x39\x46\xFD\x3D\x46", unroll=32))
    add(InsnCase("0xFD_MVTC_R6_FPSW", "fd_cr", b"\xFD\x68\x63"))
    add(InsnCase("0xFD_MVFC_FPSW_R7", "fd_cr", b"\xFD\x6A\x37"))
    add(InsnCase("0xFD_MVTC_#i8_FPSW", "fd_cr", b"\xFD\x77\x03\x00"))
    add(InsnCase("0xFD_ROTR_#imm", "fd_rot", b"\xFD\x6C\x37"))
    add(InsnCase("0xFD_ROTL_#imm", "fd_rot", b"\xFD\x6E\x37"))
    for op_hi, sname in (
        (0x2, "ADC"), (0x4, "MAX"), (0x5, "MIN"), (0x6, "EMUL"), (0x7, "EMULU"),
        (0x8, "DIV"), (0x9, "DIVU"), (0xC, "TST"), (0xD, "XOR"), (0xE, "STZ"), (0xF, "STNZ"),
    ):
        add(InsnCase(f"0xFD_{sname}_#i8", "fd_imm", bytes([0xFD, 0x74, (op_hi << 4) | 7, 0x03])))
    for b1, sname in (
        (0x60, "SHLR_reg"), (0x61, "SHAR_reg"), (0x62, "SHLL_reg"),
        (0x64, "ROTR_reg"), (0x65, "REVW"), (0x66, "ROTL_reg"), (0x67, "REVL"),
    ):
        add(InsnCase(f"0xFD_{sname}", "fd_reg", bytes([0xFD, b1, 0x67])))
    add(InsnCase("0xFD_SHLR_#imm5_3op", "fd_shift3", b"\xFD\x83\x67"))
    add(InsnCase("0xFD_SHAR_#imm5_3op", "fd_shift3", b"\xFD\xA3\x67"))
    add(InsnCase("0xFD_SHLL_#imm5_3op", "fd_shift3", b"\xFD\xC3\x67"))
    add(InsnCase("0xFD_BMCnd_reg", "fd_bit", b"\xFD\xE3\x07"))
    add(InsnCase("0xFD_BNOT_reg", "fd_bit", b"\xFD\xE3\xF7"))
    for sub, sname in ((1, "FCMP"), (2, "FADD"), (3, "FMUL")):
        add(InsnCase(f"0xFD_{sname}_#f32", "fd_float", bytes([0xFD, 0x72, (sub << 4) | 8]) + struct.pack("<f", 1.0)))

    # -- 0xFE: indexed [Ri, Rb] ----------------------------------------------
    # Ri=R6 (3), Rb=R4 (RAM_WORK), Rd=R7
    add(InsnCase("0xFE_MOV.B_R7_[R6,R4]", "fe_idx", b"\xFE\x06\x47"))
    add(InsnCase("0xFE_MOV.W_R7_[R6,R4]", "fe_idx", b"\xFE\x16\x47"))
    add(InsnCase("0xFE_MOV.L_R7_[R6,R4]", "fe_idx", b"\xFE\x26\x47"))
    add(InsnCase("0xFE_MOV.B_[R6,R4]_R7", "fe_idx", b"\xFE\x46\x47"))
    add(InsnCase("0xFE_MOV.W_[R6,R4]_R7", "fe_idx", b"\xFE\x56\x47"))
    add(InsnCase("0xFE_MOV.L_[R6,R4]_R7", "fe_idx", b"\xFE\x66\x47"))
    add(InsnCase("0xFE_MOVU.B_[R6,R4]_R7", "fe_idx", b"\xFE\xC6\x47"))
    add(InsnCase("0xFE_MOVU.W_[R6,R4]_R7", "fe_idx", b"\xFE\xD6\x47"))

    # -- 0xFF: 3-op reg ------------------------------------------------------
    for sub, sname in ((0x0, "SUB"), (0x2, "ADD"), (0x3, "MUL"), (0x4, "AND"), (0x5, "OR")):
        add(InsnCase(f"0xFF_{sname}_3op", "ff_3op", bytes([0xFF, (sub << 4) | 7, 0x67])))

    return cases


def run_case(
    case: InsnCase,
    *,
    warmup: int,
    iterations: int,
    profile_cp: bool = False,
) -> tuple[float, int, pstats.Stats | None]:
    rom, _ = _build_rom_for_case(case)
    mem = MemoryBus(rom, diagnostics=False)
    cpu = RxCpu(mem)
    _init_default_cpu(cpu, mem)
    if case.setup is not None:
        case.setup(cpu, mem)
    cpu.pc = ROM_BASE

    if case.expect_trap:
        try:
            cpu.step()
        except RxTrap:
            return 0.0, 1, None
        raise AssertionError(f"{case.name}: expected RxTrap, did not trap")

    if case.expect_waiting:
        cpu.step()
        if not cpu.waiting:
            raise AssertionError(f"{case.name}: expected cpu.waiting=True")
        return 0.0, 1, None

    if case.single_step_only:
        t0 = time.perf_counter()
        cpu.step()
        dt = time.perf_counter() - t0
        return dt, 1, None

    if warmup > 0:
        cpu.run(max_steps=warmup)
        cpu.pc = ROM_BASE
        _init_default_cpu(cpu, mem)
        if case.setup is not None:
            case.setup(cpu, mem)

    pr = cProfile.Profile() if profile_cp else None
    t0 = time.perf_counter()
    if pr is not None:
        pr.enable()
    status = cpu.run(max_steps=iterations)
    if pr is not None:
        pr.disable()
    dt = time.perf_counter() - t0
    if status != "max_steps":
        raise AssertionError(f"{case.name}: unexpected stop status={status!r} at pc=0x{cpu.pc:08X}")
    stats = pstats.Stats(pr) if pr is not None else None
    return dt, iterations, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Profile every RxCpu instruction individually.")
    parser.add_argument("--filter", default="", help="Regex filter on case name or category")
    parser.add_argument("--iterations", type=int, default=50_000, help="Steps per benchmark case")
    parser.add_argument("--warmup", type=int, default=5_000, help="Warmup steps before timing")
    parser.add_argument("--cprofile", action="store_true", help="Run cProfile on matched cases (CPython)")
    parser.add_argument("--list", action="store_true", help="List all instruction cases and exit")
    parser.add_argument("--sort", choices=("none", "ns", "mips", "name"), default="none")
    args = parser.parse_args(argv)

    all_cases = build_all_cases()
    if args.filter:
        pat = re.compile(args.filter, re.IGNORECASE)
        cases = [c for c in all_cases if pat.search(c.name) or pat.search(c.category)]
    else:
        cases = all_cases

    if args.list:
        for i, c in enumerate(cases, 1):
            print(f"{i:3d}. [{c.category:12s}] {c.name:30s} ({len(c.code)}B) {c.note}")
        print(f"Total: {len(cases)} cases")
        return 0

    if not cases:
        print("No matching cases.", file=sys.stderr)
        return 1

    if sys.implementation.name == "pypy":
        try:
            import pypyjit  # pyright: ignore[reportMissingImports]
            pypyjit.set_param(trace_eagerness=10, trace_limit=3200)
        except ImportError:
            pass

    results: list[tuple[str, str, float, float, int]] = []
    for c in cases:
        dt, steps, stats = run_case(
            c,
            warmup=args.warmup,
            iterations=args.iterations,
            profile_cp=args.cprofile,
        )
        ns_per_insn = (dt * 1e9 / steps) if steps and dt > 0 else 0.0
        mips = (steps / dt / 1e6) if dt > 0 else 0.0
        results.append((c.category, c.name, ns_per_insn, mips, steps))
        if stats is not None:
            print(f"\n=== cProfile: {c.name} ({steps} steps, {dt:.4f}s, {ns_per_insn:.1f} ns/insn) ===")
            stats.sort_stats("tottime").print_stats(12)

    if args.sort == "ns":
        results.sort(key=lambda r: r[2], reverse=True)
    elif args.sort == "mips":
        results.sort(key=lambda r: r[3], reverse=True)
    elif args.sort == "name":
        results.sort(key=lambda r: r[1])

    print(f"{'Category':12s} {'Instruction':32s} {'ns/insn':>10s} {'MIPS':>8s} {'Steps':>9s}")
    print("-" * 76)
    for cat, name, ns, mips, steps in results:
        print(f"{cat:12s} {name:32s} {ns:10.1f} {mips:8.2f} {steps:9d}")
    print("-" * 76)
    print(f"Verified & profiled {len(results)} instruction cases on {sys.implementation.name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
