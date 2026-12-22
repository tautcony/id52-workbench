"""Unit tests for tools.apps.rx_asm with RxDisassembler round-trip verification."""

from __future__ import annotations

import unittest

from emu.core.memory import MemoryBus
from tools._id52 import dat
from tools._id52.rxdis import RxDisassembler
from tools.apps.rx_asm import (
    BASE,
    PSW,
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
    R14,
    R15,
    RxAsm,
    disp,
    idx,
    ind,
    postinc,
    predec,
)


def _assemble(fn) -> tuple[bytes, list[str]]:
    buf = bytearray(0x1000)
    asm = RxAsm(buf, 0)
    fn(asm)
    asm.finish()
    raw = bytes(buf[: asm.pc])

    padded = raw + b"\x00" * ((4 - len(raw) % 4) % 4) + b"\x00" * 16
    rom = bytearray(0x200000)
    rom[: len(padded)] = dat.word_swap(padded)
    dis = RxDisassembler(MemoryBus(bytes(rom)))
    out: list[str] = []
    pc = BASE
    end = BASE + len(raw)
    while pc < end:
        txt, length = dis.disasm(pc)
        out.append(txt)
        pc += length
    return raw, out


class TestRxAsm(unittest.TestCase):
    def test_xor_immediate_gnu_rx_encodings(self):
        for value, expected in [
            (1, "fd 74 d1 01"),
            (256, "fd 78 d1 00 01"),
            (65536, "fd 7c d1 00 00 01"),
            (0xEDB88320, "fd 70 d1 20 83 b8 ed"),
        ]:
            with self.subTest(value=value):
                raw, _ = _assemble(lambda c: c.xor(value, R1))
                self.assertEqual(raw, bytes.fromhex(expected))

    def test_mov_and_movu_encodings(self) -> None:
        raw, insns = _assemble(
            lambda c: (
                c.mov_l(0, R1),
                c.mov_l(0x12, R2),
                c.mov_l(0x140, R3),
                c.mov_l(0x5F300, R4),
                c.mov_l(0xFFE00000, R5),
                c.mov_l(R5, R3),
                c.mov_b(0, ind(R6)),
                c.mov_b(1, disp(R0, 8)),
                c.mov_w(0xA50B, disp(R14, 998)),
                c.mov_b(R4, postinc(R1)),
                c.mov_b(postinc(R6), R10),
                c.mov_b(R4, idx(R6, R2)),
                c.mov_w(R7, disp(R0, 2)),
                c.mov_w(disp(R15, 2), disp(R0, 18)),
                c.mov_l(disp(R0, 16), R1),
                c.mov_l(R1, disp(R7, 32)),
                c.movu_b(ind(R6), R1),
                c.movu_b(disp(R0, 9), R1),
                c.movu_b(disp(R11, 4), R2),
                c.movu_b(idx(R6, R2), R3),
                c.movu_b(R7, R14),
                c.movu_w(ind(R6), R14),
                c.movu_w(disp(R4, 2), R1),
                c.movu_w(postinc(R1), R2),
                c.mov_l(predec(R0), R3),
            )
        )
        self.assertGreater(len(raw), 0)
        self.assertEqual(
            insns,
            [
                "MOV.L.L #0x0, R1",
                "MOV.L #0x12, R2",
                "MOV.L #0x140, R3",
                "MOV.L #0x5F300, R4",
                "MOV.L #0xFFE00000, R5",
                "MOV.L R5, R3",
                "MOV.B #0x0, [R6]",
                "MOV.B #0x1, 8[R0]",
                "MOV.W #0xFFFFA50B, 998[R14]",
                "MOV.B R4, [R1+]",
                "MOV.B [R6+], R10",
                "MOV.B R4, [R6, R2]",
                "MOV.W R7, 2[R0]",
                "MOV.W 2[R15], 18[R0]",
                "MOV.L 16[R0], R1",
                "MOV.L R1, 32[R7]",
                "MOVU.B [R6], R1",
                "MOVU.B 9[R0], R1",
                "MOVU.B 4[R11], R2",
                "MOVU.B [R6, R2], R3",
                "MOVU.B R7, R14",
                "MOVU.W [R6], R14",
                "MOVU.W 2[R4], R1",
                "MOVU.W [R1+], R2",
                "MOV.L [-R0], R3",
            ],
        )

    def test_alu_shift_bit_string_sys_encodings(self) -> None:
        _, insns = _assemble(
            lambda c: (
                c.add(1, R1),
                c.add(0x3039, R5, R5),
                c.add(R1, R11),
                c.sub(12, R0),
                c.sub(R7, R3),
                c.sub(R5, R2, R8),
                c.cmp(0, R3),
                c.cmp(0x10, R2),
                c.cmp(0xFFFF, R8),
                c.cmp(R3, R5),
                c.mul(0x41C64E6D, R5),
                c.mul(R1, R7),
                c.and_(0x7FFF, R3),
                c.and_(7, R7),
                c.and_(R2, R1),
                c.or_(1, R2),
                c.or_(R3, R4),
                c.xor(0xEDB88320, R1),
                c.xor(R6, R1),
                c.not_(R2),
                c.div(R1, R7),
                c.divu(R2, R1),
                c.shll(2, R1),
                c.shll(R3, R5),
                c.shlr(16, R3),
                c.shlr(R12, R2),
                c.bset(4, ind(R14)),
                c.bclr(6, ind(R14)),
                c.btst(1, R14),
                c.btst(7, ind(R1)),
                c.bnot(0, R1),
                c.sceq_l(R9),
                c.scne_l(R1),
                c.push_l(R5),
                c.pop(R5),
                c.pushm(R6, R9),
                c.popm(R6, R9),
                c.rtsd(24, R6, R11),
                c.smovf(),
                c.sstr_b(),
                c.sstr_w(),
                c.mvfc(PSW, R7),
                c.clrpsw("I"),
                c.mvtc(R7, PSW),
                c.jsr(R9),
                c.jmp(R5),
                c.nop(2),
                c.rts(),
            )
        )
        self.assertEqual(
            insns,
            [
                "ADD #0x1, R1",
                "ADD #0x3039, R5, R5",
                "ADD.L R1, R11",
                "SUB #0xC, R0",
                "SUB.L R7, R3",
                "SUB.L R5, R2, R8",
                "CMP #0x0, R3",
                "CMP #0x10, R2",
                "CMP #0xFFFF, R8",
                "CMP.L R3, R5",
                "MUL #0x41C64E6D, R5",
                "MUL.L R1, R7",
                "AND #0x7FFF, R3",
                "AND #0x7, R7",
                "AND.L R2, R1",
                "OR #0x1, R2",
                "OR.L R3, R4",
                "XOR #0xEDB88320, R1",
                "XOR R6, R1",
                "NOT R2",
                "DIV R1, R7",
                "DIVU R2, R1",
                "SHLL #0x2, R1",
                "SHLL R3, R5",
                "SHLR #0x10, R3",
                "SHLR R12, R2",
                "BSET #0x4, [R14]",
                "BCLR #0x6, [R14]",
                "BTST #0x1, R14",
                "BTST #0x7, [R1]",
                "BNOT #0x0, R1",
                "SCEQ.L R9",
                "SCNE.L R1",
                "PUSH.L R5",
                "POP R5",
                "PUSHM R9-R6",
                "POPM R6-R9",
                "RTSD #0x6, R6-R11",
                "SMOVF",
                "SSTR.B",
                "SSTR.W",
                "MVFC CR0, R7",
                "CLRPSW 8",
                "MVTC R7, CR0",
                "JSR R9",
                "JMP R5",
                "NOP",
                "NOP",
                "RTS",
            ],
        )

    def test_branches_and_store_ascii(self) -> None:
        def build(c: RxAsm) -> None:
            c.label("entry")
            c.beq("target")
            c.bne("target", wide=True)
            c.bra("target", wide=True)
            c.call("entry")
            c.store_ascii(R1, R4, "OK", nul=True)
            c.label("target")
            c.rts()

        _, insns = _assemble(build)
        self.assertTrue(insns[0].startswith("BEQ.B "))
        self.assertTrue(insns[1].startswith("BNE.W "))
        self.assertTrue(insns[2].startswith("BRA.W "))
        self.assertEqual(insns[3], f"BSR.A 0x{BASE:08X}")
        self.assertEqual(
            insns[4:10],
            [
                "MOV.L #0x4F, R4",
                "MOV.B R4, [R1+]",
                "MOV.L #0x4B, R4",
                "MOV.B R4, [R1+]",
                "MOV.L.L #0x0, R4",
                "MOV.B R4, [R1+]",
            ],
        )
        self.assertEqual(insns[-1], "RTS")

    def test_error_checks(self) -> None:
        # Duplicate label
        c = RxAsm(bytearray(256), 0)
        c.label("dup")
        with self.assertRaises(ValueError):
            c.label("dup")

        # Undefined label
        c = RxAsm(bytearray(256), 0)
        c.beq("missing")
        with self.assertRaises(KeyError):
            c.finish()

        # 8-bit branch overflow
        c = RxAsm(bytearray(512), 0)
        c.beq("far")
        c.nop(140)
        c.label("far")
        with self.assertRaises(ValueError):
            c.finish()

        # Misaligned displacement
        c = RxAsm(bytearray(64), 0)
        with self.assertRaises(ValueError):
            c.mov_l(R1, disp(R0, 2))

        # Type safety: bare int cannot be passed as register
        with self.assertRaises(TypeError):
            c.add(1, 2)  # type: ignore[arg-type]

    def test_disasm_helper(self) -> None:
        buf = bytearray(64)
        c = RxAsm(buf, 0)
        c.label("start")
        c.mov_l(1, R1)
        c.rts()
        c.finish()
        lines = c.disasm(0)
        self.assertEqual(lines[0], "start:")
        self.assertIn("RTS", lines[-1])


if __name__ == "__main__":
    unittest.main()
