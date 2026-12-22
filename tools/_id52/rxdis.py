"""Minimal RX (MDE=0) disassembler that mirrors ``cpu.py``'s decoder.

The instruction fetch follows the same word-swapped model as the emulator
(``fetch_u8(addr) == read_u8(addr ^ 3)``), so a :class:`MemoryBus` loaded with
``component1.bin`` decodes exactly the bytes the CPU executes.

Only the encodings implemented by :class:`~.emu.core.cpu.RxCpu` are decoded;
anything else yields a ``.byte`` pseudo-instruction so gaps stay visible.
"""

from __future__ import annotations

from emu.core.memory import MemoryBus
from emu.core.rxops import EXT_ALU, mov_imm_destination

CC = ("EQ", "NE", "GEU", "LTU", "GTU", "LEU", "PZ", "N",
      "GE", "LT", "GT", "LE", "O", "NO", "", "")

ALU = {0x0: "SUB", 0x1: "CMP", 0x2: "ADD", 0x3: "MUL", 0x4: "AND", 0x5: "OR",
       0x6: "XCHG", 0x7: "SBB", 0x8: "TST"}
SHIFT1 = {0x0: "NOT", 0x1: "NEG", 0x2: "ABS", 0x3: "SAT", 0x4: "RORC", 0x5: "ROLC",
          0x8: "PUSH.B", 0x9: "PUSH.W", 0xA: "PUSH.L", 0xB: "POP", 0xC: "PUSHC", 0xE: "POPC"}
SZNAME = ("B", "W", "L")


def _s8(v: int) -> int:
    return v - 0x100 if v & 0x80 else v


def _s16(v: int) -> int:
    return v - 0x10000 if v & 0x8000 else v


def _s24(v: int) -> int:
    return v - 0x1000000 if v & 0x800000 else v


def _s32(v: int) -> int:
    return v - 0x100000000 if v & 0x80000000 else v


class RxDisassembler:
    def __init__(self, mem: MemoryBus) -> None:
        self.mem = mem

    # -- fetch helpers ----------------------------------------------------
    def f8(self, pc: int) -> int:
        return self.mem.fetch_u8(pc)

    def le16(self, pc: int) -> int:
        return self.f8(pc) | (self.f8(pc + 1) << 8)

    def le24(self, pc: int) -> int:
        return self.f8(pc) | (self.f8(pc + 1) << 8) | (self.f8(pc + 2) << 16)

    def le32(self, pc: int) -> int:
        return (self.f8(pc) | (self.f8(pc + 1) << 8)
                | (self.f8(pc + 2) << 16) | (self.f8(pc + 3) << 24))

    def imm(self, pc: int, li: int, signed: bool = True) -> tuple[int, int]:
        if li == 0:
            v, n = self.le32(pc), 4
        elif li == 1:
            v, n = self.f8(pc), 1
        elif li == 2:
            v, n = self.le16(pc), 2
        else:
            v, n = self.le24(pc), 3
        if signed:
            return {4: _s32, 1: _s8, 2: _s16, 3: _s24}[n](v), n
        return v, n

    def ea(self, pos: int, ld: int, reg: int, scale: int) -> tuple[str, int]:
        if ld == 0:
            return f"[R{reg}]", 0
        if ld == 1:
            return f"{self.f8(pos) * scale}[R{reg}]", 1
        if ld == 2:
            return f"{self.le16(pos) * scale}[R{reg}]", 2
        return f"R{reg}", 0

    # -- main decoder -----------------------------------------------------
    def disasm(self, pc: int) -> tuple[str, int]:
        op = self.f8(pc)

        if op == 0x00:
            return "BRK", 1
        if op == 0x02:
            return "RTS", 1
        if op == 0x03:
            return "NOP", 1
        if op == 0x04:
            return f"BRA.A 0x{(pc + _s24(self.le24(pc + 1))) & 0xFFFFFFFF:08X}", 4
        if op == 0x05:
            return f"BSR.A 0x{(pc + _s24(self.le24(pc + 1))) & 0xFFFFFFFF:08X}", 4
        if op == 0x06:
            return self._op06(pc)
        if 0x08 <= op <= 0x0F:
            d = op & 7
            d = d + 8 if d < 3 else d
            return f"BRA.S 0x{(pc + d) & 0xFFFFFFFF:08X}", 1
        if 0x10 <= op <= 0x1F:
            d = op & 7
            d = d + 8 if d < 3 else d
            name = "BEQ.S" if not op & 8 else "BNE.S"
            return f"{name} 0x{(pc + d) & 0xFFFFFFFF:08X}", 1
        if 0x20 <= op <= 0x2E:
            cc = op & 0xF
            d = _s8(self.f8(pc + 1))
            name = "BRA.B" if cc == 0xE else f"B{CC[cc]}.B"
            return f"{name} 0x{(pc + d) & 0xFFFFFFFF:08X}", 2
        if op == 0x38:
            return f"BRA.W 0x{(pc + _s16(self.le16(pc + 1))) & 0xFFFFFFFF:08X}", 3
        if op == 0x39:
            return f"BSR.W 0x{(pc + _s16(self.le16(pc + 1))) & 0xFFFFFFFF:08X}", 3
        if op in (0x3A, 0x3B):
            name = "BEQ.W" if op == 0x3A else "BNE.W"
            return f"{name} 0x{(pc + _s16(self.le16(pc + 1))) & 0xFFFFFFFF:08X}", 3
        if 0x3C <= op <= 0x3E:
            b1, imm = self.f8(pc + 1), self.f8(pc + 2)
            rd, dsp = mov_imm_destination(b1, op - 0x3C)
            return f"MOV.{SZNAME[op - 0x3C]} #0x{imm:X}, {dsp}[R{rd}]", 3
        if op == 0x3F:
            b1 = self.f8(pc + 1)
            return f"RTSD #0x{self.f8(pc + 2):X}, R{(b1 >> 4) & 0xF}-R{b1 & 0xF}", 3
        if 0x40 <= op <= 0x5F:
            return self._op40(pc, op)
        if 0x60 <= op <= 0x6F:
            return self._op60(pc, op)
        if 0x70 <= op <= 0x7F:
            return self._op70(pc, op)
        if 0x80 <= op <= 0xAF:
            return self._op80(pc, op)
        if 0xB0 <= op <= 0xBF:
            return self._opB0(pc, op)
        if 0xC0 <= op <= 0xEF:
            return self._opC0(pc, op)
        if 0xF0 <= op <= 0xF2:
            b1 = self.f8(pc + 1)
            rd, bit = (b1 >> 4) & 0xF, b1 & 7
            ea, n = self.ea(pc + 2, op & 3, rd, 1)
            name = "BCLR" if b1 & 8 else "BSET"
            return f"{name} #0x{bit:X}, {ea}", 2 + n
        if 0xF4 <= op <= 0xF6:
            b1 = self.f8(pc + 1)
            rd, bit = (b1 >> 4) & 0xF, b1 & 7
            ea, n = self.ea(pc + 2, op & 3, rd, 1)
            return f"BTST #0x{bit:X}, {ea}", 2 + n
        if 0xF8 <= op <= 0xFA:
            b1 = self.f8(pc + 1)
            rd, li, sz = (b1 >> 4) & 0xF, (b1 >> 2) & 3, b1 & 3
            if sz == 3:  # 无 3 号尺寸，说明落进了数据区
                return f".byte 0x{op:02X}", 1
            ea, n = self.ea(pc + 2, op & 3, rd, 1 << sz)
            imm, ilen = self.imm(pc + 2 + n, li)
            return f"MOV.{SZNAME[sz]} #0x{imm & 0xFFFFFFFF:X}, {ea}", 2 + n + ilen
        if op == 0xFB:
            b1 = self.f8(pc + 1)
            rd, li = (b1 >> 4) & 0xF, (b1 >> 2) & 3
            imm, ilen = self.imm(pc + 2, li)
            return f"MOV.L #0x{imm & 0xFFFFFFFF:X}, R{rd}", 2 + ilen
        if op == 0xFC:
            return self._opFC(pc)
        if op == 0xFD:
            return self._opFD(pc)
        if op == 0xFE:
            return self._opFE(pc)
        if op == 0xFF:
            return self._opFF(pc)
        return f".byte 0x{op:02X}", 1

    # -- sub-decoders -----------------------------------------------------
    def _op06(self, pc: int) -> tuple[str, int]:
        b1, b2 = self.f8(pc + 1), self.f8(pc + 2)
        mi, subop, ld = (b1 >> 6) & 3, (b1 >> 2) & 0xF, b1 & 3
        sz = (SZNAME[2] if mi == 2 else ("UW" if mi == 3 else SZNAME[mi]))
        rs, rd = (b2 >> 4) & 0xF, b2 & 0xF
        if subop == 0x8:
            regs = self.f8(pc + 3)
            rs, rd = regs >> 4, regs & 15
            ea, n = self.ea(pc + 4, ld, rs, (1, 2, 4, 2)[mi])
            if b2 not in EXT_ALU or (b2 == 2 and mi != 2):
                return f".byte 0x06, 0x{b1:02X}, 0x{b2:02X}, 0x{regs:02X}", 4 + n
            suffix = "" if ld == 3 else f".{sz}"
            return f"{EXT_ALU[b2]} {ea}{suffix}, R{rd}", 4 + n
        if ld == 3:
            return f"{ALU.get(subop, '?')}.{sz} R{rs}, R{rd}", 3
        ea, n = self.ea(pc + 3, ld, rs, 1 << mi if mi < 3 else 2)
        return f"{ALU.get(subop, '?')}.{sz} {ea}, R{rd}", 3 + n

    def _op40(self, pc: int, op: int) -> tuple[str, int]:
        subop, ld = (op >> 2) & 7, op & 3
        b1 = self.f8(pc + 1)
        rs, rd = (b1 >> 4) & 0xF, b1 & 0xF
        if ld == 3:
            if subop == 6:
                return f"MOVU.B R{rs}, R{rd}", 2
            if subop == 7:
                return f"MOVU.W R{rs}, R{rd}", 2
            return f"{ALU[subop]}.L R{rs}, R{rd}", 2
        if subop == 6:
            ea, n = self.ea(pc + 2, ld, rs, 1)
            return f"MOVU.B {ea}, R{rd}", 2 + n
        if subop == 7:
            ea, n = self.ea(pc + 2, ld, rs, 2)
            return f"MOVU.W {ea}, R{rd}", 2 + n
        ea, n = self.ea(pc + 2, ld, rs, 1)
        return f"{ALU[subop]}.UB {ea}, R{rd}", 2 + n

    def _op60(self, pc: int, op: int) -> tuple[str, int]:
        b1 = self.f8(pc + 1)
        if op == 0x67:
            return f"RTSD #0x{self.f8(pc + 1):X}", 2
        hi, lo = (b1 >> 4) & 0xF, b1 & 0xF
        simple = {0x60: "SUB", 0x61: "CMP", 0x62: "ADD", 0x63: "MUL",
                  0x64: "AND", 0x65: "OR", 0x66: "MOV.L"}
        if op in simple:
            name = simple[op]
            suffix = ".L" if name == "MOV.L" else ""
            return f"{name}{suffix} #0x{hi:X}, R{lo}", 2
        shifts = {0x68: "SHLR", 0x69: "SHLR", 0x6A: "SHAR", 0x6B: "SHAR",
                  0x6C: "SHLL", 0x6D: "SHLL"}
        if op in shifts:
            cnt = ((op & 1) << 4) | hi
            return f"{shifts[op]} #0x{cnt:X}, R{lo}", 2
        if op == 0x6E:
            return f"PUSHM R{lo}-R{hi}", 2
        if op == 0x6F:
            return f"POPM R{hi}-R{lo}", 2
        return f".byte 0x{op:02X}", 1

    def _op70(self, pc: int, op: int) -> tuple[str, int]:
        b1 = self.f8(pc + 1)
        if 0x70 <= op <= 0x73:
            li = op & 3
            rs, rd = (b1 >> 4) & 0xF, b1 & 0xF
            imm, ilen = self.imm(pc + 2, li)
            return f"ADD #0x{imm & 0xFFFFFFFF:X}, R{rs}, R{rd}", 2 + ilen
        if 0x74 <= op <= 0x77:
            li = op & 3
            sub, rd = (b1 >> 4) & 0xF, b1 & 0xF
            if sub in (0xC, 0xD):
                return f".byte 0x{op:02X}, 0x{b1:02X}", 2
            imm, ilen = self.imm(pc + 2, li, signed=False)
            name = {0x0: "CMP", 0x1: "MUL", 0x2: "AND", 0x3: "OR", 0x4: "MOV.L",
                    0x5: "CMP"}.get(sub, f"?{sub:X}")
            return f"{name} #0x{imm:X}, R{rd}", 2 + ilen
        if 0x78 <= op <= 0x7D:
            imm5 = ((op & 1) << 4) | ((b1 >> 4) & 0xF)
            name = ("BSET", "BCLR", "BTST")[(op - 0x78) >> 1]
            return f"{name} #0x{imm5:X}, R{b1 & 0xF}", 2
        if op == 0x7E:
            sub, rd = (b1 >> 4) & 0xF, b1 & 0xF
            return f"{SHIFT1.get(sub, f'?{sub:X}')} R{rd}", 2
        # 0x7F
        sub, rs = (b1 >> 4) & 0xF, b1 & 0xF
        if sub == 0x0:
            return f"JMP R{rs}", 2
        if sub == 0x1:
            return f"JSR R{rs}", 2
        if sub == 0x4:
            return f"BRA.L R{rs}", 2
        if sub == 0x5:
            return f"BSR.L R{rs}", 2
        if b1 in (0x80, 0x81, 0x82):
            return f"SUNTIL.{SZNAME[b1 - 0x80]}", 2
        if b1 == 0x83:
            return "SCMPU", 2
        if b1 in (0x84, 0x85, 0x86):
            return f"SWHILE.{SZNAME[b1 - 0x84]}", 2
        if b1 == 0x87:
            return "SMOVU", 2
        if b1 in (0x88, 0x89, 0x8A):
            return f"SSTR.{SZNAME[b1 - 0x88]}", 2
        if b1 == 0x8B:
            return "SMOVB", 2
        if b1 == 0x8F:
            return "SMOVF", 2
        if b1 == 0x95:
            return "RTE", 2
        if b1 == 0x96:
            return "WAIT", 2
        if sub == 0xA:
            return f"SETPSW {b1 & 0xF:X}", 2
        if sub == 0xB:
            return f"CLRPSW {b1 & 0xF:X}", 2
        return f".byte 0x7F 0x{b1:02X}", 2

    def _op80(self, pc: int, op: int) -> tuple[str, int]:
        sz = (op >> 4) - 8
        scale = 1 << sz
        load = bool(op & 0x08)
        b1 = self.f8(pc + 1)
        dsp = (((op & 0x07) << 2) | ((b1 >> 6) & 0x02) | ((b1 >> 3) & 0x01)) * scale
        r_hi, r_lo = (b1 >> 4) & 0x7, b1 & 0x7
        if load:
            return f"MOV.{SZNAME[sz]} {dsp}[R{r_hi}], R{r_lo}", 2
        return f"MOV.{SZNAME[sz]} R{r_lo}, {dsp}[R{r_hi}]", 2

    def _opB0(self, pc: int, op: int) -> tuple[str, int]:
        sz = 1 if (op & 0x08) else 0
        scale = 1 << sz
        b1 = self.f8(pc + 1)
        dsp = (((op & 0x07) << 2) | ((b1 >> 6) & 0x02) | ((b1 >> 3) & 0x01)) * scale
        rs, rd = (b1 >> 4) & 0x7, b1 & 0x7
        return f"MOVU.{SZNAME[sz]} {dsp}[R{rs}], R{rd}", 2

    def _opC0(self, pc: int, op: int) -> tuple[str, int]:
        sz = (op >> 4) - 0xC
        scale = 1 << sz
        ldd, lds = (op >> 2) & 3, op & 3
        b1 = self.f8(pc + 1)
        if lds == 3 and ldd != 3:
            rd, rs = (b1 >> 4) & 0xF, b1 & 0xF
        else:
            rs, rd = (b1 >> 4) & 0xF, b1 & 0xF
        pos = pc + 2
        if lds == 3:
            src, n1 = f"R{rs}", 0
        else:
            src, n1 = self.ea(pos, lds, rs, scale)
        pos += n1
        if ldd == 3:
            dst, n2 = f"R{rd}", 0
        else:
            dst, n2 = self.ea(pos, ldd, rd, scale)
        return f"MOV.{SZNAME[sz]} {src}, {dst}", 2 + n1 + n2

    def _opFC(self, pc: int) -> tuple[str, int]:
        b1, b2 = self.f8(pc + 1), self.f8(pc + 2)
        subop, ld = (b1 >> 2) & 0x3F, b1 & 3
        rs, rd = (b2 >> 4) & 0xF, b2 & 0xF
        if ld == 3:
            ea, n = f"R{rs}", 0
        elif subop in EXT_ALU:
            ea, n = self.ea(pc + 3, ld, rs, 1)
            ea += ".UB"
        else:
            ea, n = self.ea(pc + 3, ld, rs, 4)
        if 0x18 <= subop <= 0x1B:
            name = ("BSET", "BCLR", "BTST", "BNOT")[subop - 0x18]
            dest, n = self.ea(pc + 3, ld, rs, 1)
            return f"{name} R{rd}, {dest}", 3 + n
        if subop in EXT_ALU and (ld == 3 or subop not in (0, 2)):
            return f"{EXT_ALU[subop]} {ea}, R{rd}", 3 + n
        names = {0x07: "NEG", 0x0F: "ABS", 0x3B: "NOT", 0x4B: "STZ", 0x4F: "STNZ"}
        if b1 in names:
            return f"{names[b1]} {ea}, R{rd}", 3 + n
        if 0xD0 <= b1 <= 0xDB:  # SCCnd.B/W/L dsp[Rd] / [Rd] / Rd
            sz = (b1 >> 2) & 3
            ld2 = b1 & 3
            dest, cc = (b2 >> 4) & 0xF, b2 & 0xF
            if ld2 == 3:
                return f"SC{CC[cc]}.{SZNAME[sz]} R{dest}", 3
            ea, n = self.ea(pc + 3, ld2, dest, 1 << sz)
            return f"SC{CC[cc]}.{SZNAME[sz]} {ea}", 3 + n
        if 0x38 <= subop <= 0x3F:
            dest, n = self.ea(pc + 3, ld, rs, 1)
            name = "BNOT" if rd == 15 else f"BM{CC[rd]}"
            return f"{name} #0x{subop & 7:X}, {dest}", 3 + n
        if subop in (0x21, 0x22, 0x23, 0x24, 0x25, 0x29):
            fname = {0x21: "FCMP", 0x22: "FADD", 0x23: "FMUL", 0x24: "FDIV",
                     0x25: "FTOI", 0x29: "FTOU"}[subop]
            return f"{fname} {ea}, R{rd}", 3 + n
        return f".word 0xFC{b1:02X}", 2

    def _opFD(self, pc: int) -> tuple[str, int]:
        b1, b2 = self.f8(pc + 1), self.f8(pc + 2)
        if b1 == 0x72 and (b2 >> 4) in (1, 2, 3):
            name = {1: "FCMP", 2: "FADD", 3: "FMUL"}[b2 >> 4]
            return f"{name} #0x{self.le32(pc + 3):08X}, R{b2 & 0xF}", 7
        if b1 == 0x17:
            return f"MVTA{'CHI' if (b2 >> 4) == 0 else 'CLO'} R{b2 & 0xF}, A0", 3
        if b1 == 0x1F:
            return f"MVFA{['CHI', 'CLO', 'CMI'][(b2 >> 4) & 3]} #0, A0, R{b2 & 0xF}", 3
        if 0x20 <= b1 <= 0x22:
            return f"MOV.{SZNAME[b1 - 0x20]} R{b2 & 0xF}, [R{(b2 >> 4) & 0xF}+]", 3
        if 0x24 <= b1 <= 0x26:
            return f"MOV.{SZNAME[b1 - 0x24]} R{b2 & 0xF}, [-R{(b2 >> 4) & 0xF}]", 3
        if 0x28 <= b1 <= 0x2A:
            return f"MOV.{SZNAME[b1 - 0x28]} [R{(b2 >> 4) & 0xF}+], R{b2 & 0xF}", 3
        if 0x2C <= b1 <= 0x2E:
            return f"MOV.{SZNAME[b1 - 0x2C]} [-R{(b2 >> 4) & 0xF}], R{b2 & 0xF}", 3
        if b1 in (0x38, 0x39):
            return f"MOVU.{SZNAME[b1 - 0x38]} [R{(b2 >> 4) & 0xF}+], R{b2 & 0xF}", 3
        if b1 in (0x3C, 0x3D):
            return f"MOVU.{SZNAME[b1 - 0x3C]} [-R{(b2 >> 4) & 0xF}], R{b2 & 0xF}", 3
        if b1 == 0x68:
            return f"MVTC R{(b2 >> 4) & 0xF}, CR{b2 & 0xF}", 3
        if b1 == 0x6A:
            return f"MVFC CR{(b2 >> 4) & 0xF}, R{b2 & 0xF}", 3
        if 0x70 <= b1 <= 0x7F and (b1 & 3) in (0, 3):
            li = (b1 >> 2) & 3
            imm, ilen = self.imm(pc + 3, li)
            if (b1 & 3) == 3:
                return f"MVTC #0x{imm & 0xFFFFFFFF:X}, CR{b2 & 0xF}", 3 + ilen
            op_hi, rd = (b2 >> 4) & 0xF, b2 & 0xF
            name = {0x2: "ADC", 0x4: "MAX", 0x5: "MIN", 0x6: "EMUL", 0x7: "EMULU", 0x8: "DIV",
                    0x9: "DIVU", 0xC: "TST", 0xD: "XOR", 0xE: "STZ", 0xF: "STNZ"}.get(
                        op_hi, f"?{op_hi:X}")
            return f"{name} #0x{imm & 0xFFFFFFFF:X}, R{rd}", 3 + ilen
        if b1 in (0x60, 0x61, 0x62, 0x64, 0x65, 0x66, 0x67):
            name = {0x60: "SHLR", 0x61: "SHAR", 0x62: "SHLL", 0x64: "ROTR",
                    0x65: "REVW", 0x66: "ROTL", 0x67: "REVL"}[b1]
            return f"{name} R{(b2 >> 4) & 0xF}, R{b2 & 0xF}", 3
        if 0x80 <= b1 <= 0xDF:
            name = "SHLR" if b1 < 0xA0 else ("SHAR" if b1 < 0xC0 else "SHLL")
            return f"{name} #0x{b1 & 0x1F:X}, R{(b2 >> 4) & 0xF}, R{b2 & 0xF}", 3
        if 0xE0 <= b1 <= 0xFF:  # BMCnd #bit, Rd / BNOT #bit, Rd（cc=0xF）
            bit, rd, cc = b1 & 0x1F, b2 & 0xF, (b2 >> 4) & 0xF
            if cc == 0xF:
                return f"BNOT #0x{bit:X}, R{rd}", 3
            return f"BM{CC[cc]} #0x{bit:X}, R{rd}", 3
        return f".word 0xFD{b1:02X}", 2

    def _opFE(self, pc: int) -> tuple[str, int]:
        b1, b2 = self.f8(pc + 1), self.f8(pc + 2)
        op, ri, rb, rd = (b1 >> 4) & 0xF, b1 & 0xF, (b2 >> 4) & 0xF, b2 & 0xF
        if op in (0, 1, 2):
            return f"MOV.{SZNAME[op]} R{rd}, [R{ri}, R{rb}]", 3
        if op in (4, 5, 6):
            return f"MOV.{SZNAME[op - 4]} [R{ri}, R{rb}], R{rd}", 3
        if op in (0xC, 0xD):
            return f"MOVU.{SZNAME[op - 0xC]} [R{ri}, R{rb}], R{rd}", 3
        return f".word 0xFE{b1:02X}", 2

    def _opFF(self, pc: int) -> tuple[str, int]:
        b1, b2 = self.f8(pc + 1), self.f8(pc + 2)
        sub, rd = (b1 >> 4) & 0xF, b1 & 0xF
        rs1, rs2 = (b2 >> 4) & 0xF, b2 & 0xF
        name = {0x0: "SUB", 0x2: "ADD", 0x3: "MUL", 0x4: "AND", 0x5: "OR"}.get(sub)
        if name is None:
            return f".word 0xFF{b1:02X}", 2
        return f"{name}.L R{rs1}, R{rs2}, R{rd}", 3


def disasm_range(mem: MemoryBus, start: int, end: int) -> list[str]:
    """Linear sweep from ``start`` (inclusive) to ``end`` (exclusive)."""
    d = RxDisassembler(mem)
    out: list[str] = []
    pc = start
    while pc < end:
        text, length = d.disasm(pc)
        raw = "".join(f"{mem.fetch_u8(pc + i):02x}" for i in range(length))
        out.append(f"{pc:08X}  {raw:<14} {text}")
        pc += length
    return out


def main(argv: list[str] | None = None) -> int:
    """``id52 disasm 0xFFE00A84 0xFFE00B25``"""
    import argparse
    from pathlib import Path
    from tools.analysis.paths import FIXTURES

    parser = argparse.ArgumentParser(prog="id52 disasm", description="解码 RX 固件区间（MDE=0，指令按 32 位字翻转）")
    parser.add_argument("start", type=lambda v: int(v, 0), help="起始地址，如 0xFFE00A84")
    parser.add_argument("end", type=lambda v: int(v, 0), help="结束地址（不含）")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--rom", type=Path, help="component1 裸镜像")
    source.add_argument("--fw", default="127", help="测试夹具版本（默认 %(default)s）")
    args = parser.parse_args(argv)
    args.rom = args.rom or FIXTURES / args.fw / "component1.bin"
    if not args.rom.exists():
        print(f"缺少固件镜像：{args.rom}")
        return 2
    rom = args.rom.read_bytes()
    if 0x100000 <= len(rom) < 0x200000:
        rom = rom.rjust(0x200000, b"\xff")
    print("\n".join(disasm_range(MemoryBus(rom), args.start, args.end)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
