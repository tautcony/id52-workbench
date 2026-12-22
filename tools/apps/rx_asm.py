"""Shared RX71M fetch-order assembler and branch helpers for App Hub modules."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from struct import pack, pack_into
from typing import TypeGuard

BASE = 0xFFE00000


class Reg(int):
    """Typed RX general-purpose register (R0..R15)."""

    def __new__(cls, num: int) -> Reg:
        if not isinstance(num, int) or isinstance(num, bool) or not 0 <= num <= 15:
            raise ValueError(f"RX register out of range: {num!r}")
        return super().__new__(cls, num)

    def __repr__(self) -> str:
        return f"R{int(self)}"


class CReg(int):
    """Typed RX control register (PSW=0, USP=2, ...)."""

    _NAMES = {
        0: "PSW",
        2: "USP",
        3: "FPSW",
        8: "BPSW",
        9: "BPC",
        10: "ISP",
        11: "FINTV",
        12: "INTB",
    }

    def __new__(cls, num: int) -> CReg:
        if not isinstance(num, int) or isinstance(num, bool) or not 0 <= num <= 15:
            raise ValueError(f"RX control register out of range: {num!r}")
        return super().__new__(cls, num)

    def __repr__(self) -> str:
        return self._NAMES.get(int(self), f"CR{int(self)}")


R0, R1, R2, R3, R4, R5, R6, R7 = (Reg(i) for i in range(8))
R8, R9, R10, R11, R12, R13, R14, R15 = (Reg(i) for i in range(8, 16))
SP = R0

PSW = CReg(0)
USP = CReg(2)
FPSW = CReg(3)
BPSW = CReg(8)
BPC = CReg(9)
ISP = CReg(10)
FINTV = CReg(11)
INTB = CReg(12)

_PSW_FLAGS = {"C": 0, "Z": 1, "S": 2, "O": 3, "I": 8, "U": 9}
_CC_MAP = {
    "eq": 0x0,
    "ne": 0x1,
    "geu": 0x2,
    "ltu": 0x3,
    "gtu": 0x4,
    "leu": 0x5,
    "pz": 0x6,
    "n": 0x7,
    "ge": 0x8,
    "lt": 0x9,
    "gt": 0xA,
    "le": 0xB,
    "o": 0xC,
    "no": 0xD,
}


@dataclass(frozen=True)
class Mem:
    """Register-indirect or displacement memory operand: ``[Rn]`` or ``disp[Rn]``."""

    reg: Reg
    offset: int = 0


@dataclass(frozen=True)
class IdxMem:
    """Indexed memory operand: ``[Ri, Rb]`` (EA = Ri * scale + Rb)."""

    index: Reg
    base: Reg


@dataclass(frozen=True)
class PostInc:
    """Post-increment memory operand: ``[Rn+]``."""

    reg: Reg


@dataclass(frozen=True)
class PreDec:
    """Pre-decrement memory operand: ``[-Rn]``."""

    reg: Reg


def ind(reg: Reg) -> Mem:
    """Construct ``[reg]`` memory operand."""
    return Mem(_reg(reg), 0)


def disp(reg: Reg, offset: int) -> Mem:
    """Construct ``offset[reg]`` memory operand (byte offset)."""
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError(f"RX memory displacement must be a non-negative int: {offset!r}")
    return Mem(_reg(reg), offset)


def idx(index: Reg, base: Reg) -> IdxMem:
    """Construct ``[index, base]`` indexed memory operand."""
    return IdxMem(_reg(index), _reg(base))


def postinc(reg: Reg) -> PostInc:
    """Construct ``[reg+]`` post-increment memory operand."""
    return PostInc(_reg(reg))


def predec(reg: Reg) -> PreDec:
    """Construct ``[-reg]`` pre-decrement memory operand."""
    return PreDec(_reg(reg))


def _is_imm(val: object) -> TypeGuard[int]:
    return isinstance(val, int) and not isinstance(val, (bool, Reg, CReg))


def _reg(val: object) -> Reg:
    if not isinstance(val, Reg):
        raise TypeError(f"Expected RX Reg (R0..R15), got {val!r}")
    return val


def _creg(val: object) -> CReg:
    if not isinstance(val, CReg):
        raise TypeError(f"Expected RX CReg (e.g. PSW), got {val!r}")
    return val


def _encode_simm(val: int) -> tuple[int, bytes]:
    """Encode a signed 32-bit immediate into ``(li, payload_bytes)`` using shortest form."""
    if not -0x80000000 <= val <= 0xFFFFFFFF:
        raise ValueError(f"Immediate out of 32-bit range: {val:#x}")
    if val >= 0x80000000:
        val -= 0x100000000
    if -0x80 <= val <= 0x7F:
        return 1, pack("<b", val)
    if -0x8000 <= val <= 0x7FFF:
        return 2, pack("<h", val)
    if -0x800000 <= val <= 0x7FFFFF:
        return 3, val.to_bytes(3, "little", signed=True)
    return 0, pack("<i", val)


def _encode_disp(mem: Mem, sz: int) -> tuple[int, bytes]:
    """Encode ``Mem`` displacement for size ``sz`` (0=B, 1=W, 2=L) into ``(ld, payload)``."""
    scale = 1 << sz
    if mem.offset == 0:
        return 0, b""
    if mem.offset % scale != 0:
        raise ValueError(f"Displacement {mem.offset} is not {scale}-byte aligned for size {sz}")
    scaled = mem.offset // scale
    if scaled <= 0xFF:
        return 1, bytes((scaled,))
    if scaled <= 0xFFFF:
        return 2, pack("<H", scaled)
    raise ValueError(f"Displacement {mem.offset} exceeds 16-bit scaled range")


def mov(reg: int, value: int) -> bytes:
    """Encode 6-byte ``MOV.L #imm32, R<reg>``."""
    return bytes((0xFB, int(reg) * 16 + 2)) + pack("<I", value & 0xFFFFFFFF)


def branch(pc: int, target: int, opcode: int = 4) -> bytes:
    """Encode 24-bit PC-relative ``BRA.A`` (opcode=4) or ``BSR.A`` (opcode=5)."""
    return bytes((opcode,)) + (target - pc).to_bytes(3, "little", signed=True)


def near(pc: int, target: int) -> bytes:
    """Encode 16-bit PC-relative ``BSR.W`` (opcode=0x39)."""
    return b"\x39" + pack("<h", target - pc)


class RxAsm:
    """RX71M fetch-order assembler emitting into a component1 RX byte buffer."""

    def __init__(self, image: bytearray, pc: int) -> None:
        self.image = image
        self.pc = pc
        self.labels: dict[str, int] = {}
        self.fixups: list[tuple[int, str]] = []
        self.wfixups: list[tuple[int, str]] = []
        self.afixups: list[tuple[int, str]] = []

    # -- Low-level emission & labels ------------------------------------------

    def emit(self, *parts: str | bytes | bytearray) -> None:
        for part in parts:
            data = bytes.fromhex(part) if isinstance(part, str) else part
            self.image[self.pc : self.pc + len(data)] = data
            self.pc += len(data)

    def label(self, name: str) -> None:
        if name in self.labels:
            raise ValueError(f"Duplicate RX label: {name!r}")
        self.labels[name] = self.pc

    def finish(self) -> None:
        for pc, label in self.fixups:
            if label not in self.labels:
                raise KeyError(f"Undefined RX label {label!r} referenced at {pc:#x}")
            disp_val = self.labels[label] - pc
            if not -128 <= disp_val <= 127:
                raise ValueError(
                    f"8-bit branch to {label!r} from {pc:#x} out of range: {disp_val} "
                    "(use wide=True or bra_a)"
                )
            self.image[pc + 1] = disp_val & 0xFF
        for pc, label in self.wfixups:
            if label not in self.labels:
                raise KeyError(f"Undefined RX label {label!r} referenced at {pc:#x}")
            disp_val = self.labels[label] - pc
            if not -32768 <= disp_val <= 32767:
                raise ValueError(
                    f"16-bit branch to {label!r} from {pc:#x} out of range: {disp_val}"
                )
            pack_into("<h", self.image, pc + 1, disp_val)
        for pc, label in self.afixups:
            if label not in self.labels:
                raise KeyError(f"Undefined RX label {label!r} referenced at {pc:#x}")
            disp_val = self.labels[label] - pc
            if not -0x800000 <= disp_val <= 0x7FFFFF:
                raise ValueError(
                    f"24-bit branch to {label!r} from {pc:#x} out of range: {disp_val}"
                )
            self.image[pc + 1 : pc + 4] = disp_val.to_bytes(3, "little", signed=True)
        self.fixups.clear()
        self.wfixups.clear()
        self.afixups.clear()

    # -- Moves (MOV.B / MOV.W / MOV.L / MOVU.B / MOVU.W) ----------------------

    def _mov(self, sz: int, src: object, dst: object) -> None:
        scale = 1 << sz

        # MOV.L #imm, Rd
        if _is_imm(src) and isinstance(dst, Reg):
            if sz != 2:
                raise ValueError("Immediate-to-register move is only defined for mov_l")
            val = int(src)
            if 0 <= val <= 15:
                self.emit(bytes((0x66, (val << 4) | dst)))
                return
            if 16 <= val <= 255:
                self.emit(bytes((0x75, 0x40 | dst, val)))
                return
            li, payload = _encode_simm(val)
            self.emit(bytes((0xFB, (dst << 4) | (li << 2) | 2)) + payload)
            return

        # MOV.sz #imm, [Rd] / dsp[Rd]
        if _is_imm(src) and isinstance(dst, Mem):
            val = int(src)
            if dst.offset % scale != 0:
                raise ValueError(f"Displacement {dst.offset} not aligned to {scale} bytes")
            scaled = dst.offset // scale
            # Short 3-byte MOV.sz #uimm8, dsp5[Rd] when Rd in R0..R7, 1 <= dsp5 <= 31, 0 <= imm <= 255
            if dst.reg <= 7 and 1 <= scaled <= 31 and 0 <= val <= 255:
                b1 = ((scaled & 0x10) << 3) | (dst.reg << 4) | (scaled & 0x0F)
                self.emit(bytes((0x3C + sz, b1, val)))
                return
            ld, disp_bytes = _encode_disp(dst, sz)
            if sz == 0 and 0 <= val <= 0xFF:
                val = val - 0x100 if val >= 0x80 else val
            elif sz == 1 and 0 <= val <= 0xFFFF:
                val = val - 0x10000 if val >= 0x8000 else val
            li, imm_bytes = _encode_simm(val)
            self.emit(bytes((0xF8 + ld, (dst.reg << 4) | (li << 2) | sz)) + disp_bytes + imm_bytes)
            return

        # MOV.sz Rs, Rd
        if isinstance(src, Reg) and isinstance(dst, Reg):
            self.emit(bytes((0xC0 | (sz << 4) | 0x0F, (src << 4) | dst)))
            return

        # MOV.sz Rs, [Rd] / dsp[Rd]
        if isinstance(src, Reg) and isinstance(dst, Mem):
            if dst.offset == 0:
                self.emit(bytes((0xC0 | (sz << 4) | 0x03, (dst.reg << 4) | src)))
                return
            if dst.offset % scale == 0:
                scaled = dst.offset // scale
                if src <= 7 and dst.reg <= 7 and 1 <= scaled <= 31:
                    op = 0x80 | (sz << 4) | (scaled >> 2)
                    b1 = ((scaled & 2) << 6) | (dst.reg << 4) | ((scaled & 1) << 3) | src
                    self.emit(bytes((op, b1)))
                    return
            ldd, disp_bytes = _encode_disp(dst, sz)
            self.emit(bytes((0xC0 | (sz << 4) | (ldd << 2) | 3, (dst.reg << 4) | src)) + disp_bytes)
            return

        # MOV.sz [Rs] / dsp[Rs], Rd
        if isinstance(src, Mem) and isinstance(dst, Reg):
            if src.offset == 0:
                self.emit(bytes((0xC0 | (sz << 4) | 0x0C, (src.reg << 4) | dst)))
                return
            if src.offset % scale == 0:
                scaled = src.offset // scale
                if src.reg <= 7 and dst <= 7 and 1 <= scaled <= 31:
                    op = 0x88 | (sz << 4) | (scaled >> 2)
                    b1 = ((scaled & 2) << 6) | (src.reg << 4) | ((scaled & 1) << 3) | dst
                    self.emit(bytes((op, b1)))
                    return
            lds, disp_bytes = _encode_disp(src, sz)
            self.emit(bytes((0xC0 | (sz << 4) | 0x0C | lds, (src.reg << 4) | dst)) + disp_bytes)
            return

        # MOV.sz [Rs]/dsp[Rs], [Rd]/dsp[Rd]
        if isinstance(src, Mem) and isinstance(dst, Mem):
            lds, s_bytes = _encode_disp(src, sz)
            ldd, d_bytes = _encode_disp(dst, sz)
            self.emit(
                bytes((0xC0 | (sz << 4) | (ldd << 2) | lds, (src.reg << 4) | dst.reg))
                + s_bytes
                + d_bytes
            )
            return

        # MOV.sz Rs, [Ri, Rb] / [Ri, Rb], Rd
        if isinstance(src, Reg) and isinstance(dst, IdxMem):
            self.emit(bytes((0xFE, (sz << 4) | dst.index, (dst.base << 4) | src)))
            return
        if isinstance(src, IdxMem) and isinstance(dst, Reg):
            self.emit(bytes((0xFE, ((sz + 4) << 4) | src.index, (src.base << 4) | dst)))
            return

        # MOV.sz Rs, [Rd+] / [-Rd] and [Rs+] / [-Rs], Rd
        if isinstance(src, Reg) and isinstance(dst, PostInc):
            self.emit(bytes((0xFD, 0x20 + sz, (dst.reg << 4) | src)))
            return
        if isinstance(src, Reg) and isinstance(dst, PreDec):
            self.emit(bytes((0xFD, 0x24 + sz, (dst.reg << 4) | src)))
            return
        if isinstance(src, PostInc) and isinstance(dst, Reg):
            self.emit(bytes((0xFD, 0x28 + sz, (src.reg << 4) | dst)))
            return
        if isinstance(src, PreDec) and isinstance(dst, Reg):
            self.emit(bytes((0xFD, 0x2C + sz, (src.reg << 4) | dst)))
            return

        raise TypeError(f"Unsupported mov operand combination: {src!r} -> {dst!r}")

    def mov_b(self, src: object, dst: object) -> None:
        self._mov(0, src, dst)

    def mov_w(self, src: object, dst: object) -> None:
        self._mov(1, src, dst)

    def mov_l(self, src: object, dst: object) -> None:
        self._mov(2, src, dst)

    def _movu(self, sz: int, src: object, dst: Reg) -> None:
        rd = _reg(dst)
        scale = 1 << sz
        if isinstance(src, Reg):
            self.emit(bytes((0x5B if sz == 0 else 0x5F, (src << 4) | rd)))
            return
        if isinstance(src, Mem):
            if src.offset == 0:
                self.emit(bytes((0x58 if sz == 0 else 0x5C, (src.reg << 4) | rd)))
                return
            if src.offset % scale == 0:
                scaled = src.offset // scale
                if src.reg <= 7 and rd <= 7 and 1 <= scaled <= 31:
                    op = 0xB0 | (sz << 3) | (scaled >> 2)
                    b1 = ((scaled & 2) << 6) | (src.reg << 4) | ((scaled & 1) << 3) | rd
                    self.emit(bytes((op, b1)))
                    return
            lds, disp_bytes = _encode_disp(src, sz)
            self.emit(bytes(((0x58 if sz == 0 else 0x5C) | lds, (src.reg << 4) | rd)) + disp_bytes)
            return
        if isinstance(src, IdxMem):
            self.emit(bytes((0xFE, ((0xC + sz) << 4) | src.index, (src.base << 4) | rd)))
            return
        if isinstance(src, PostInc):
            self.emit(bytes((0xFD, 0x38 + sz, (src.reg << 4) | rd)))
            return
        if isinstance(src, PreDec):
            self.emit(bytes((0xFD, 0x3C + sz, (src.reg << 4) | rd)))
            return
        raise TypeError(f"Unsupported movu operand: {src!r} -> {dst!r}")

    def movu_b(self, src: object, dst: Reg) -> None:
        self._movu(0, src, dst)

    def movu_w(self, src: object, dst: Reg) -> None:
        self._movu(1, src, dst)

    # -- Arithmetic & Logic ---------------------------------------------------

    def add(self, src: int | Reg, rs_or_rd: Reg, rd: Reg | None = None) -> None:
        if rd is not None:
            dst = _reg(rd)
            if _is_imm(src):
                rs = _reg(rs_or_rd)
                li, payload = _encode_simm(int(src))
                self.emit(bytes((0x70 + li, (rs << 4) | dst)) + payload)
                return
            rs1, rs2 = _reg(src), _reg(rs_or_rd)
            self.emit(bytes((0xFF, 0x20 | dst, (rs1 << 4) | rs2)))
            return
        dst = _reg(rs_or_rd)
        if _is_imm(src):
            val = int(src)
            if 0 <= val <= 15:
                self.emit(bytes((0x62, (val << 4) | dst)))
                return
            li, payload = _encode_simm(val)
            self.emit(bytes((0x70 + li, (dst << 4) | dst)) + payload)
            return
        rs = _reg(src)
        self.emit(bytes((0x4B, (rs << 4) | dst)))

    def sub(self, src: int | Reg, rs_or_rd: Reg, rd: Reg | None = None) -> None:
        if rd is not None:
            # SUB.L Rs1, Rs2, Rd => Rd = Rs2 - Rs1
            rs1, rs2, dst = _reg(src), _reg(rs_or_rd), _reg(rd)
            self.emit(bytes((0xFF, 0x00 | dst, (rs1 << 4) | rs2)))
            return
        dst = _reg(rs_or_rd)
        if _is_imm(src):
            val = int(src)
            if 0 <= val <= 15:
                self.emit(bytes((0x60, (val << 4) | dst)))
                return
            self.add(-val, dst)
            return
        rs = _reg(src)
        self.emit(bytes((0x43, (rs << 4) | dst)))

    def cmp(self, src: int | Reg, dst: Reg) -> None:
        rd = _reg(dst)
        if _is_imm(src):
            val = int(src)
            if 0 <= val <= 15:
                self.emit(bytes((0x61, (val << 4) | rd)))
                return
            if 16 <= val <= 255:
                self.emit(bytes((0x75, 0x50 | rd, val)))
                return
            li, payload = _encode_simm(val)
            self.emit(bytes((0x74 + li, 0x00 | rd)) + payload)
            return
        rs = _reg(src)
        self.emit(bytes((0x47, (rs << 4) | rd)))

    def mul(self, src: int | Reg, rs_or_rd: Reg, rd: Reg | None = None) -> None:
        if rd is not None:
            rs1, rs2, dst = _reg(src), _reg(rs_or_rd), _reg(rd)
            self.emit(bytes((0xFF, 0x30 | dst, (rs1 << 4) | rs2)))
            return
        dst = _reg(rs_or_rd)
        if _is_imm(src):
            val = int(src)
            if 0 <= val <= 15:
                self.emit(bytes((0x63, (val << 4) | dst)))
                return
            li, payload = _encode_simm(val)
            self.emit(bytes((0x74 + li, 0x10 | dst)) + payload)
            return
        rs = _reg(src)
        self.emit(bytes((0x4F, (rs << 4) | dst)))

    def and_(self, src: int | Reg, rs_or_rd: Reg, rd: Reg | None = None) -> None:
        if rd is not None:
            rs1, rs2, dst = _reg(src), _reg(rs_or_rd), _reg(rd)
            self.emit(bytes((0xFF, 0x40 | dst, (rs1 << 4) | rs2)))
            return
        dst = _reg(rs_or_rd)
        if _is_imm(src):
            val = int(src)
            if 0 <= val <= 15:
                self.emit(bytes((0x64, (val << 4) | dst)))
                return
            li, payload = _encode_simm(val)
            self.emit(bytes((0x74 + li, 0x20 | dst)) + payload)
            return
        rs = _reg(src)
        self.emit(bytes((0x53, (rs << 4) | dst)))

    def or_(self, src: int | Reg, rs_or_rd: Reg, rd: Reg | None = None) -> None:
        if rd is not None:
            rs1, rs2, dst = _reg(src), _reg(rs_or_rd), _reg(rd)
            self.emit(bytes((0xFF, 0x50 | dst, (rs1 << 4) | rs2)))
            return
        dst = _reg(rs_or_rd)
        if _is_imm(src):
            val = int(src)
            if 0 <= val <= 15:
                self.emit(bytes((0x65, (val << 4) | dst)))
                return
            li, payload = _encode_simm(val)
            self.emit(bytes((0x74 + li, 0x30 | dst)) + payload)
            return
        rs = _reg(src)
        self.emit(bytes((0x57, (rs << 4) | dst)))

    def xor(self, src: int | Reg, dst: Reg) -> None:
        rd = _reg(dst)
        if _is_imm(src):
            li, payload = _encode_simm(int(src))
            self.emit(bytes((0xFD, 0x70 | (li << 2), 0xD0 | rd)) + payload)
            return
        rs = _reg(src)
        self.emit(bytes((0xFC, 0x37, (rs << 4) | rd)))

    def not_(self, rs: Reg, rd: Reg | None = None) -> None:
        r_src = _reg(rs)
        if rd is None:
            self.emit(bytes((0x7E, 0x00 | r_src)))
        else:
            self.emit(bytes((0xFC, 0x3B, (r_src << 4) | _reg(rd))))

    def neg(self, rd: Reg) -> None:
        self.emit(bytes((0x7E, 0x10 | _reg(rd))))

    def div(self, rs: Reg, rd: Reg) -> None:
        self.emit(bytes((0xFC, 0x23, (_reg(rs) << 4) | _reg(rd))))

    def divu(self, rs: Reg, rd: Reg) -> None:
        self.emit(bytes((0xFC, 0x27, (_reg(rs) << 4) | _reg(rd))))

    # -- Shifts & Bit Operations ----------------------------------------------

    def _shift(self, kind: int, cnt: int | Reg, rs_or_rd: Reg, rd: Reg | None = None) -> None:
        if rd is not None:
            if not _is_imm(cnt) or not 0 <= int(cnt) <= 31:
                raise ValueError(f"3-operand shift count must be 0..31: {cnt!r}")
            self.emit(bytes((0xFD, (0x80 + kind * 0x20) | int(cnt), (_reg(rs_or_rd) << 4) | _reg(rd))))
            return
        dst = _reg(rs_or_rd)
        if _is_imm(cnt):
            n = int(cnt)
            if not 0 <= n <= 31:
                raise ValueError(f"Shift count out of range (0..31): {n}")
            base_op = (0x68, 0x6A, 0x6C)[kind]
            self.emit(bytes((base_op + (n >> 4), ((n & 0xF) << 4) | dst)))
            return
        rs = _reg(cnt)
        self.emit(bytes((0xFD, 0x60 + kind, (rs << 4) | dst)))

    def shlr(self, cnt: int | Reg, rs_or_rd: Reg, rd: Reg | None = None) -> None:
        self._shift(0, cnt, rs_or_rd, rd)

    def shar(self, cnt: int | Reg, rs_or_rd: Reg, rd: Reg | None = None) -> None:
        self._shift(1, cnt, rs_or_rd, rd)

    def shll(self, cnt: int | Reg, rs_or_rd: Reg, rd: Reg | None = None) -> None:
        self._shift(2, cnt, rs_or_rd, rd)

    def _bitop(self, kind: int, bit: int, dst: Reg | Mem) -> None:
        if not _is_imm(bit):
            raise TypeError(f"Bit index must be int, got {bit!r}")
        b = int(bit)
        if isinstance(dst, Reg):
            if not 0 <= b <= 31:
                raise ValueError(f"Register bit index out of range (0..31): {b}")
            base_op = (0x78, 0x7A, 0x7C)[kind]
            self.emit(bytes((base_op + (b >> 4), ((b & 0xF) << 4) | dst)))
            return
        if isinstance(dst, Mem):
            if not 0 <= b <= 7:
                raise ValueError(f"Memory bit index out of range (0..7): {b}")
            ld, disp_bytes = _encode_disp(dst, 0)
            op = (0xF4 if kind == 2 else 0xF0) + ld
            clr_bit = 0x08 if kind == 1 else 0x00
            self.emit(bytes((op, (dst.reg << 4) | clr_bit | b)) + disp_bytes)
            return
        raise TypeError(f"Bit operation target must be Reg or Mem, got {dst!r}")

    def bset(self, bit: int, dst: Reg | Mem) -> None:
        self._bitop(0, bit, dst)

    def bclr(self, bit: int, dst: Reg | Mem) -> None:
        self._bitop(1, bit, dst)

    def btst(self, bit: int, dst: Reg | Mem) -> None:
        self._bitop(2, bit, dst)

    def bnot(self, bit: int, dst: Reg) -> None:
        if not _is_imm(bit) or not 0 <= int(bit) <= 31:
            raise ValueError(f"BNOT bit index out of range (0..31): {bit!r}")
        self.emit(bytes((0xFD, 0xE0 | int(bit), 0xF0 | _reg(dst))))

    # -- Conditional Set (SCCnd.L) --------------------------------------------

    def scc_l(self, cond: str, dst: Reg) -> None:
        cc = _CC_MAP.get(cond.lower())
        if cc is None:
            raise ValueError(f"Unknown RX condition code: {cond!r}")
        self.emit(bytes((0xFC, 0xDB, (_reg(dst) << 4) | cc)))

    def sceq_l(self, dst: Reg) -> None:
        self.scc_l("eq", dst)

    def scne_l(self, dst: Reg) -> None:
        self.scc_l("ne", dst)

    # -- Stack & Control Flow -------------------------------------------------

    def push_l(self, rs: Reg) -> None:
        self.emit(bytes((0x7E, 0xA0 | _reg(rs))))

    def pop(self, rd: Reg) -> None:
        self.emit(bytes((0x7E, 0xB0 | _reg(rd))))

    def pushm(self, first: Reg, last: Reg) -> None:
        lo, hi = _reg(first), _reg(last)
        if lo > hi:
            raise ValueError(f"PUSHM register range must have first <= last: {lo}..{hi}")
        self.emit(bytes((0x6E, (lo << 4) | hi)))

    def popm(self, first: Reg, last: Reg) -> None:
        lo, hi = _reg(first), _reg(last)
        if lo > hi:
            raise ValueError(f"POPM register range must have first <= last: {lo}..{hi}")
        self.emit(bytes((0x6F, (lo << 4) | hi)))

    def rts(self) -> None:
        self.emit(b"\x02")

    def rtsd(self, nbytes: int, first: Reg | None = None, last: Reg | None = None) -> None:
        if not _is_imm(nbytes) or nbytes < 0 or nbytes % 4 != 0 or nbytes // 4 > 255:
            raise ValueError(f"RTSD stack bytes must be a multiple of 4 in 0..1020: {nbytes!r}")
        words = nbytes // 4
        if first is None and last is None:
            self.emit(bytes((0x67, words)))
            return
        lo, hi = _reg(first), _reg(last)
        if lo > hi:
            raise ValueError(f"RTSD register range must have first <= last: {lo}..{hi}")
        self.emit(bytes((0x3F, (lo << 4) | hi, words)))

    def nop(self, count: int = 1) -> None:
        if count < 0:
            raise ValueError(f"NOP count must be >= 0: {count}")
        if count:
            self.emit(b"\x03" * count)

    def call(self, target: int | str) -> None:
        if isinstance(target, str):
            self.afixups.append((self.pc, target))
            self.emit(b"\x05\x00\x00\x00")
        else:
            self.emit(branch(self.pc, target, 5))

    def jsr(self, reg: Reg) -> None:
        self.emit(bytes((0x7F, 0x10 | _reg(reg))))

    def jmp(self, reg: Reg) -> None:
        self.emit(bytes((0x7F, 0x00 | _reg(reg))))

    def bra_a(self, target: int | str) -> None:
        if isinstance(target, str):
            self.afixups.append((self.pc, target))
            self.emit(b"\x04\x00\x00\x00")
        else:
            self.emit(branch(self.pc, target, 4))

    def jump(self, opcode: int, label: str) -> None:
        self.fixups.append((self.pc, label))
        self.emit(bytes((opcode, 0)))

    def jw(self, cond: str, label: str) -> None:
        """Emit 3-byte 16-bit PC-relative branch (BEQ.W=0x3A, BNE.W=0x3B, BRA.W=0x38)."""
        op = {"beq": 0x3A, "bne": 0x3B, "bra": 0x38}.get(cond.lower())
        if op is None:
            raise ValueError(f"16-bit branch only supports bra/beq/bne, got {cond!r}")
        self.wfixups.append((self.pc, label))
        self.emit(bytes((op, 0, 0)))

    def bra(self, label: str, *, wide: bool = False) -> None:
        if wide:
            self.jw("bra", label)
        else:
            self.jump(0x2E, label)

    def bcc(self, cond: str, label: str, *, wide: bool = False) -> None:
        key = cond.lower()
        if wide:
            if key not in ("eq", "ne"):
                raise ValueError(f"16-bit conditional branch only supports eq/ne, got {cond!r}")
            self.jw("b" + key, label)
            return
        cc = _CC_MAP.get(key)
        if cc is None:
            raise ValueError(f"Unknown RX condition code: {cond!r}")
        self.jump(0x20 | cc, label)

    def beq(self, label: str, *, wide: bool = False) -> None:
        self.bcc("eq", label, wide=wide)

    def bne(self, label: str, *, wide: bool = False) -> None:
        self.bcc("ne", label, wide=wide)

    def bgeu(self, label: str) -> None:
        self.bcc("geu", label)

    def bltu(self, label: str) -> None:
        self.bcc("ltu", label)

    def bgtu(self, label: str) -> None:
        self.bcc("gtu", label)

    def bleu(self, label: str) -> None:
        self.bcc("leu", label)

    def bge(self, label: str) -> None:
        self.bcc("ge", label)

    def blt(self, label: str) -> None:
        self.bcc("lt", label)

    def bgt(self, label: str) -> None:
        self.bcc("gt", label)

    def ble(self, label: str) -> None:
        self.bcc("le", label)

    # -- String & System Control ----------------------------------------------

    def smovf(self) -> None:
        self.emit(b"\x7f\x8f")

    def sstr_b(self) -> None:
        self.emit(b"\x7f\x88")

    def sstr_w(self) -> None:
        self.emit(b"\x7f\x89")

    def sstr_l(self) -> None:
        self.emit(b"\x7f\x8a")

    def mvfc(self, cr: CReg, rd: Reg) -> None:
        self.emit(bytes((0xFD, 0x6A, (_creg(cr) << 4) | _reg(rd))))

    def mvtc(self, rs: Reg, cr: CReg) -> None:
        self.emit(bytes((0xFD, 0x68, (_reg(rs) << 4) | _creg(cr))))

    def _psw_flag(self, flag: str | int) -> int:
        if isinstance(flag, str):
            bit = _PSW_FLAGS.get(flag.upper())
            if bit is None:
                raise ValueError(f"Unknown PSW flag: {flag!r}")
            return bit
        if not isinstance(flag, int) or isinstance(flag, bool) or not 0 <= flag <= 15:
            raise ValueError(f"PSW flag index out of range: {flag!r}")
        return flag

    def setpsw(self, flag: str | int) -> None:
        self.emit(bytes((0x7F, 0xA0 | self._psw_flag(flag))))

    def clrpsw(self, flag: str | int) -> None:
        self.emit(bytes((0x7F, 0xB0 | self._psw_flag(flag))))

    # -- High-level Helpers & Hook Macros -------------------------------------

    def store_ascii(self, dst: Reg, tmp: Reg, text: str, *, nul: bool = False) -> None:
        """Emit inline ``MOV.L #ch, tmp; MOV.B tmp, [dst+]`` for an ASCII literal."""
        dst_r, tmp_r = _reg(dst), _reg(tmp)
        for b in text.encode("ascii"):
            self.mov_l(b, tmp_r)
            self.mov_b(tmp_r, postinc(dst_r))
        if nul:
            self.mov_l(0, tmp_r)
            self.mov_b(tmp_r, postinc(dst_r))

    def hook(self, pc: int) -> None:
        self.image[pc : pc + 6] = branch(pc, self.pc) + b"\x03\x03"

    def startup(
        self,
        profile,
        next_pc: int | None,
        *clear_state: str | bytes | bytearray | Callable[[], None],
    ) -> None:
        self.hook(profile.ss_startup)
        # MOV.L #imm,R1 leaves R14 live for the following MOV.B R6,[R14].
        preserve = profile.ss_startup_op == b"\xfb\x12"
        if preserve:
            self.pushm(R14, R15)
        for item in clear_state:
            if callable(item):
                item()
            else:
                self.emit(item)
        if preserve:
            self.popm(R14, R15)
        if next_pc is None:
            self.emit(profile.ss_startup_op + pack("<I", profile.ss_startup_ram))
            target_pc = int(profile.ss_startup) + 6
        else:
            target_pc = next_pc
        self.bra_a(target_pc)

    def disasm(self, start: int, end: int | None = None) -> list[str]:
        """Disassemble ``[start, end)`` from ``self.image`` using ``RxDisassembler``."""
        from emu.core.memory import MemoryBus
        from tools._id52 import dat
        from tools._id52.rxdis import RxDisassembler

        stop = self.pc if end is None else end
        by_pc: dict[int, list[str]] = {}
        for name, addr in self.labels.items():
            by_pc.setdefault(addr, []).append(name)

        padded = bytes(self.image[: ((stop + 19) & ~3)])
        rom = bytearray(0x200000)
        rom[: len(padded)] = dat.word_swap(padded)
        dis = RxDisassembler(MemoryBus(bytes(rom)))

        lines: list[str] = []
        pc = start
        while pc < stop:
            for lbl in by_pc.get(pc, ()):
                lines.append(f"{lbl}:")
            text, length = dis.disasm(BASE + pc)
            raw = self.image[pc : pc + length].hex()
            lines.append(f"  {pc:06X}  {raw:<14} {text}")
            pc += length
        return lines


Code = RxAsm
RxCode = RxAsm
