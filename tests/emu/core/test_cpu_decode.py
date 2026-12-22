"""Renesas RX core instruction execution, disassembler, and decode fix tests."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from emu import HookManager, MemoryBus, RxCpu
from emu.core.cpu import PSW_C, PSW_O, PSW_S, PSW_Z, RxTrap
from emu.runtime.session import EmuSession
from tests.support.firmware_cache import load_firmware_components, load_rom_only
from tools._id52.rxdis import RxDisassembler, disasm_range


def _word_swap(insn_bytes: bytes) -> bytes:
    """Convert LE-ordered RX instruction stream into BE MDE=0 ROM layout (addr ^ 3)."""
    padded = insn_bytes + b"\x00" * ((-len(insn_bytes)) % 4)
    return b"".join(padded[i : i + 4][::-1] for i in range(0, len(padded), 4))


class TestRxCoreOps(unittest.TestCase):
    def test_reject_invalid_short_tst_xor(self):
        for sub in (0xC1, 0xD1):
            with self.subTest(sub=sub):
                mem = MemoryBus(_word_swap(bytes([0x74, sub, 0x20, 0x83, 0xB8, 0xED])))
                cpu = RxCpu(mem, HookManager())
                cpu.pc = mem.ROM_BASE
                self.assertTrue(RxDisassembler(mem).disasm(cpu.pc)[0].startswith(".byte"))
                with self.assertRaises(RxTrap):
                    cpu.step()

    def test_fc_mul_div_registers(self):
        for op, lhs, rhs, low, high, overflow in [
            (0x1B, -7, 3, -21, -1, True),
            (0x1F, -1, 3, -3, 2, True),
            (0x23, -7, 3, -2, 3, False),
            (0x23, 7, 0, 7, 0, True),
            (0x23, -0x80000000, -1, -0x80000000, -1, True),
            (0x27, -1, 3, 0x55555555, 3, False),
        ]:
            with self.subTest(op=op, lhs=lhs, rhs=rhs):
                mem = MemoryBus(_word_swap(bytes([0xFC, op, 0xED])))
                cpu = RxCpu(mem, HookManager())
                cpu.pc = mem.ROM_BASE
                cpu.psw = PSW_C | PSW_O
                cpu.r[13], cpu.r[14] = lhs & 0xFFFFFFFF, rhs & 0xFFFFFFFF
                cpu.step()
                self.assertEqual(cpu.pc, mem.ROM_BASE + 3)
                self.assertEqual(cpu.r[13:15], [low & 0xFFFFFFFF, high & 0xFFFFFFFF])
                self.assertEqual(cpu.psw, PSW_C | (PSW_O if overflow else 0))

    def test_fc_div_memory_unsigned_byte(self):
        mem = MemoryBus(_word_swap(bytes.fromhex("fc 21 12 03")))
        cpu = RxCpu(mem, HookManager())
        cpu.pc = mem.ROM_BASE
        cpu.r[1:3] = [0x1000, 510]
        mem.write_u8(0x1003, 255)
        cpu.step()
        self.assertEqual(cpu.r[2], 2)
        self.assertEqual(cpu.pc, mem.ROM_BASE + 4)

    def test_clock_float_sequence(self):
        code = bytes.fromhex("fc 57 12 fc 93 32 fd 72 22 00 00 80 bf "
                             "fd 72 32 00 00 c8 42 fd 72 12 00 00 00 00 fc 97 24")
        mem = MemoryBus(_word_swap(code))
        cpu = RxCpu(mem, HookManager())
        cpu.pc = mem.ROM_BASE
        cpu.r[1], cpu.r[3] = 3, 0x40800000
        cpu.run(5)
        self.assertEqual(cpu.psw & (PSW_S | PSW_Z), PSW_S)
        cpu.step()
        self.assertEqual(cpu.r[4], (-25) & 0xFFFFFFFF)
        self.assertEqual(cpu.pc, mem.ROM_BASE + len(code))

    def test_memory_be_data_and_word_swapped_fetch(self):
        rom = _word_swap(bytes([0x66, 0x51, 0x02, 0x00]))  # MOV #5, R1; RTS
        mem = MemoryBus(rom)
        self.assertEqual(mem.fetch_u8(MemoryBus.ROM_BASE + 0), 0x66)
        self.assertEqual(mem.fetch_u8(MemoryBus.ROM_BASE + 1), 0x51)
        self.assertEqual(mem.fetch_u8(MemoryBus.ROM_BASE + 2), 0x02)

        mem.write_u32(0x1000, 0x12345678)
        self.assertEqual(mem.read_u8(0x1000), 0x12)
        self.assertEqual(mem.read_u16(0x1000), 0x1234)
        self.assertEqual(mem.read_u32(0x1000), 0x12345678)

    def test_hook_dispatch_and_ccrx_return(self):
        # JSR R2 (0x7F 0x12), NOP (0x03), BRK (0x00)
        rom = _word_swap(bytes([0x7F, 0x12, 0x03, 0x00]))
        mem = MemoryBus(rom)
        hooks = HookManager()
        cpu = RxCpu(mem, hooks)

        def fake_fn(c: RxCpu, m: MemoryBus) -> None:
            a = hooks.get_arg(c, m, 0)
            b = hooks.get_arg(c, m, 1)
            hooks.ret(c, m, a + b)

        hook_addr = 0x00012000
        hooks.register(hook_addr, fake_fn)

        cpu.r[0] = 0x00020000
        cpu.r[1] = 10
        cpu.r[2] = hook_addr
        # Second arg in R2 was used for JSR target; pass b=32 via stack or test R1+R2
        cpu.pc = MemoryBus.ROM_BASE
        cpu.breakpoints.add(MemoryBus.ROM_BASE + 3)  # at BRK
        reason = cpu.run(max_steps=100)
        self.assertEqual(reason, "breakpoint")
        self.assertEqual(cpu.r[1], 10 + hook_addr)
        self.assertEqual(cpu.r[0], 0x00020000)


class TestRxDisassembler(unittest.TestCase):
    """The disassembler must mirror cpu.py's decoder byte for byte."""

    def setUp(self) -> None:
        rom = load_rom_only(127)
        if rom is None:
            self.skipTest("Firmware build artifacts not present")
        self.mem = MemoryBus(rom)
        self.dis = RxDisassembler(self.mem)

    def test_known_encodings_across_rom(self):
        # EEPROM init stub: 892 bytes from ROM 0xFFE38D18 into EEPROM 0x3FA80.
        self.assertEqual(
            [line.split(maxsplit=2)[2] for line in disasm_range(self.mem, 0xFFF0791F, 0xFFF07932)],
            [
                "MOV.L #0x37C, R3",
                "MOV.L #0xFFE38D18, R2",
                "MOV.L #0x3FA80, R1",
                "BRA.A 0xFFF019ED",
            ],
        )
        # RTOS task-state store: state[task] = R2 (base 0x9461, index task-1).
        self.assertEqual(
            [line.split(maxsplit=2)[2] for line in disasm_range(self.mem, 0xFFE006AE, 0xFFE006BA)],
            [
                "ADD #0xFFFFFFFF, R1, R14",
                "MOV.L #0x9461, R15",
                "MOV.B R2, [R15, R14]",
            ],
        )
        # Boot poll: result of the event probe is compared with 1 and 2.
        self.assertEqual(
            [line.split(maxsplit=2)[2] for line in disasm_range(self.mem, 0xFFEB8C64, 0xFFEB8C7D)],
            [
                "BSR.W 0xFFEB7157",
                "MOV.L #0x4BE12, R14",
                "MOVU.B [R14], R2",
                "BSR.A 0xFFEC8176",
                "CMP #0x1, R1",
                "STZ #0x0, R1",
                "BEQ.S 0xFFEB8C7F",
                "CMP #0x2, R1",
                "BNE.S 0xFFEB8C82",
            ],
        )

    def test_lengths_match_executed_stream(self):
        comps = load_firmware_components(127)
        if comps is None:
            self.skipTest("Firmware build artifacts not present")
        rom, ext, dsp_rom = comps
        with patch.object(EmuSession, "_run_steps"):
            session = EmuSession(rom, ext, dsp_rom=dsp_rom)
        cpu = session.cpu

        trace: list[tuple[int, int]] = []
        step = cpu.step

        def traced() -> None:
            pc = cpu.pc
            step()
            trace.append((pc, cpu.pc))

        cpu.step = traced  # type: ignore[method-assign]
        session._run_steps(20_000)

        self.assertEqual(session.status, "max_steps")
        self.assertTrue(trace)
        dis = RxDisassembler(session.mem)
        for pc, nxt in trace:
            text, length = dis.disasm(pc)
            if nxt == (pc + length) & 0xFFFFFFFF:
                continue
            targets = {int(tok, 16) for tok in text.split() if tok.startswith("0x")}
            if nxt in targets:
                continue
            self.assertIn(text.split()[0], {"RTS", "RTSD", "RTE", "JMP", "JSR", "NOP", "BRA.L", "BSR.L"},
                          f"unexpected transition 0x{pc:08X} -> 0x{nxt:08X} via {text}")


class TestRxDecodeFixes(unittest.TestCase):
    """Encodings whose CPU semantics and disassembly were corrected.

    Every expectation here was cross-checked against binutils ``rx-elf``
    (``objdump -m rx``) on the exact bytes, so the mnemonics are ground truth
    rather than this project's own reading of the ISA.
    """

    def _cpu(self, code: bytes) -> tuple[RxCpu, MemoryBus]:
        mem = MemoryBus(_word_swap(code))
        cpu = RxCpu(mem, HookManager())
        cpu.pc = mem.ROM_BASE
        return cpu, mem

    def _disasm(self, code: bytes) -> list[str]:
        mem = MemoryBus(_word_swap(code))
        return [line.split(maxsplit=2)[2] for line in disasm_range(mem, mem.ROM_BASE, mem.ROM_BASE + len(code))]

    def test_mov_immediate_short_displacement(self):
        for code, size, reg, disp in [
            ("3c9c01", "B", 1, 28), ("3cc120", "B", 4, 17),
            ("3dffff", "W", 7, 62), ("3e80ff", "L", 0, 64),
            ("3e6440", "L", 6, 16),
        ]:
            with self.subTest(code=code):
                raw = bytes.fromhex(code)
                width = 1 << "BWL".index(size)
                self.assertEqual(self._disasm(raw), [f"MOV.{size} #0x{raw[2]:X}, {disp}[R{reg}]"])
                cpu, mem = self._cpu(raw)
                cpu.r[reg], cpu.r[reg + 8] = 0x1000, 0x2000
                mem.write_bytes(0x1000 + disp, b"\xaa" * (width + 1))
                cpu.step()
                self.assertEqual(cpu.pc, mem.ROM_BASE + 3)
                self.assertEqual(mem.read_bytes(0x1000 + disp, width + 1),
                                 raw[2].to_bytes(width, "big") + b"\xaa")
                self.assertEqual(mem.read_bytes(0x2000, 64), bytes(64))

    def test_adc_immediate_with_carry(self):
        code = bytes.fromhex("fd742400")
        self.assertEqual(self._disasm(code), ["ADC #0x0, R4"])
        cpu, mem = self._cpu(code)
        cpu.r[4], cpu.psw = 0xFFFFFFFF, PSW_C
        cpu.step()
        self.assertEqual(cpu.r[4], 0)
        self.assertEqual(cpu.psw, PSW_C | PSW_Z)
        self.assertEqual(cpu.pc, mem.ROM_BASE + 4)

    def test_fc_bit_register_order(self):
        for opcode, name, expected in [
            (0x63, "BSET", 0x18), (0x67, "BCLR", 0x10),
            (0x6B, "BTST", 0x10), (0x6F, "BNOT", 0x18),
        ]:
            code = bytes([0xFC, opcode, 0xEF])
            self.assertEqual(self._disasm(code), [f"{name} R15, R14"])
            cpu, mem = self._cpu(code)
            cpu.r[14:] = [0x18 if name == "BCLR" else 0x10, 3]
            cpu.step()
            self.assertEqual(cpu.r[14:], [expected, 3])
            self.assertEqual(cpu.pc, mem.ROM_BASE + 3)

        # GPIO query at FFECA7A5, including the consumer of Z.
        cpu, _ = self._cpu(bytes.fromhex("fc 6b ef fc db 11"))
        cpu.r[14:] = [0, 1]
        cpu.r[1] = 1
        cpu.run(2)
        self.assertEqual((cpu.psw, cpu.r[1]), (PSW_Z, 0))

    def test_fc_mmio_operands(self):
        for code, expected in [
            ("fc611203", [("r", 1), ("w", 1, 9)]),
            ("fc651203", [("r", 1), ("w", 1, 1)]),
            ("fc691203", [("r", 1)]),
            ("fc6d1203", [("r", 1), ("w", 1, 1)]),
            ("fcd11003", [("w", 1, 1)]),
        ]:
            with self.subTest(code=code):
                cpu, mem = self._cpu(bytes.fromhex(code))
                cpu.r[1:3] = [mem.MMIO_BASE, 11]
                cpu.psw = PSW_Z
                calls = []
                mem.mmio_reads[mem.MMIO_BASE] = lambda a, n, log=calls: log.append(("extra", n)) or 0
                mem.mmio_reads[mem.MMIO_BASE + 3] = lambda a, n, log=calls: log.append(("r", n)) or 9
                mem.mmio_writes[mem.MMIO_BASE + 3] = lambda a, n, v, log=calls: log.append(("w", n, v))
                cpu.step()
                self.assertEqual(calls, expected)
                self.assertEqual(cpu.pc, mem.ROM_BASE + 4)
                if code == "fc691203":
                    self.assertEqual(cpu.psw, PSW_C)
        self.assertEqual(self._disasm(bytes.fromhex("fc611203")), ["BSET R2, 3[R1]"])

    def test_fc_bnot_and_byte_exchange(self):
        code = bytes.fromhex("fce01f fce01f fc4112ff")
        self.assertEqual(self._disasm(code), ["BNOT #0x0, [R1]", "BNOT #0x0, [R1]", "XCHG 255[R1].UB, R2"])
        cpu, mem = self._cpu(code)
        cpu.r[1:3] = [0x1000, 0xAB]
        mem.write_u32(0x10FF, 0x92345678)
        for expected in (1, 0):
            cpu.step()
            self.assertEqual(mem.read_u8(0x1000), expected)
        cpu.step()
        self.assertEqual(cpu.r[2], 0x92)
        self.assertEqual(mem.read_u32(0x10FF), 0xAB345678)

    def test_divu_zero_quotient_and_overflow(self):
        for code in ("fc2731", "fd749100", "06a10931 02"):
            with self.subTest(code=code):
                cpu, mem = self._cpu(bytes.fromhex(code))
                cpu.r[1] = 0x5A018C00
                cpu.r[3] = 0x1000 if code.startswith("06") else 0
                mem.write_u32(0x1008, 0)
                cpu.psw = PSW_C | PSW_S
                cpu.step()
                self.assertEqual(cpu.r[1], 0)
                self.assertEqual(cpu.psw, PSW_C | PSW_S | PSW_O)
                self.assertEqual(cpu.pc, mem.ROM_BASE + len(bytes.fromhex(code)))

    def test_extended_alu_dispatch(self):
        for op, name, expected in [
            (0, "SBB", 9), (2, "ADC", 16), (4, "MAX", 12), (5, "MIN", 3),
            (6, "EMUL", 36), (7, "EMULU", 36), (8, "DIV", 4), (9, "DIVU", 4),
            (12, "TST", 12), (13, "XOR", 15), (16, "XCHG", 3),
            (17, "ITOF", 0x40400000), (21, "UTOF", 0x40400000),
        ]:
            with self.subTest(name=name):
                code = bytes([6, 0xA1, op, 0x12, 2])
                self.assertEqual(self._disasm(code), [f"{name} 8[R1].L, R2"])
                cpu, mem = self._cpu(code)
                cpu.r[1:3] = [0x1000, 12]
                cpu.psw = PSW_C
                mem.write_u32(0x1008, 3)
                cpu.step()
                self.assertEqual(cpu.r[2], expected)
                self.assertEqual(mem.read_u32(0x1008), 12 if name == "XCHG" else 3)
                self.assertEqual(cpu.pc, mem.ROM_BASE + 5)
        cpu, mem = self._cpu(bytes.fromhex("06a0ff12"))
        cpu.r[1:3] = [0x1000, 1]
        with self.assertRaises(RxTrap):
            cpu.step()
        self.assertEqual(mem.read_u32(0x1000), 0)

    def test_shift_flags_across_encodings(self):
        for kind, src, result, flags in [
            (0, 1, 0, PSW_O | PSW_C | PSW_Z),
            (1, 0x80000001, 0xC0000000, PSW_S | PSW_C),
            (2, 0x40000000, 0x80000000, PSW_S | PSW_O),
            (2, 0xFFFFFFFF, 0xFFFFFFFE, PSW_S | PSW_C),
        ]:
            for code in (bytes([0x68 + 2 * kind, 0x12]), bytes([0xFD, 0x60 + kind, 0x12]),
                         bytes([0xFD, 0x81 + 32 * kind, 0x32])):
                with self.subTest(code=code.hex(), src=src):
                    cpu, _ = self._cpu(code)
                    cpu.r[1:4] = [1, src, src]
                    cpu.psw = PSW_C | (PSW_O if kind != 2 else 0)
                    cpu.step()
                    self.assertEqual((cpu.r[2], cpu.psw), (result, flags))
        cpu, _ = self._cpu(bytes.fromhex("fd6212"))
        cpu.r[1:3] = [32, 0xFFFFFFFF]
        cpu.psw = PSW_C | PSW_O
        cpu.step()
        self.assertEqual(cpu.psw, PSW_S)

    def test_div_immediate_overflow(self):
        cpu, _ = self._cpu(bytes.fromhex("fd7482ff"))
        cpu.r[2] = 0x80000000
        cpu.step()
        self.assertEqual((cpu.r[2], cpu.psw), (0x80000000, PSW_O))

    def test_smovf_forward_overlap(self):
        cpu, mem = self._cpu(bytes.fromhex("7f8f"))
        mem.write_bytes(0x1000, b"ABCDE")
        cpu.r[1:4] = [0x1001, 0x1000, 4]
        cpu.step()
        self.assertEqual(mem.read_bytes(0x1000, 5), b"AAAAA")
        self.assertEqual(cpu.r[1:4], [0x1005, 0x1004, 0])

    def test_wait_until_interrupt_accepted(self):
        cpu, mem = self._cpu(bytes.fromhex("7f96 6611 7f95"))
        cpu.r[0] = 0x1000
        mem.write_u32(4, mem.ROM_BASE + 4)
        self.assertEqual(cpu.run(10), "waiting")
        self.assertFalse(cpu.trigger_interrupt(1, ipl=0))
        cpu.step()
        self.assertEqual((cpu.pc, cpu.steps), (mem.ROM_BASE + 2, 1))
        self.assertTrue(cpu.trigger_interrupt(1, ipl=1))
        cpu.run(2)
        self.assertEqual(cpu.r[1], 1)

    def test_sccnd_memory_operand(self):
        # FC D1 60 14 -> sceq.b 20[r6] (4 bytes). Previously decoded as
        # "SCEQ.B R6" + a phantom BEQ.S, i.e. a branch that does not exist.
        self.assertEqual(self._disasm(bytes.fromhex("fcd16014")), ["SCEQ.B 20[R6]"])
        cpu, mem = self._cpu(bytes.fromhex("fcd16014"))
        cpu.r[6] = 0x1000
        cpu.psw = PSW_Z
        cpu.step()
        self.assertEqual(cpu.pc, mem.ROM_BASE + 4)
        self.assertEqual(mem.read_u8(0x1014), 1)
        cpu2, mem2 = self._cpu(bytes.fromhex("fcd16014"))
        cpu2.r[6] = 0x1000
        cpu2.psw = 0
        cpu2.step()
        self.assertEqual(mem2.read_u8(0x1014), 0)

    def test_stz_stnz_are_not_min_max(self):
        # FC 4B E6 -> stz r14, r6 ; FC 4F E6 -> stnz r14, r6
        self.assertEqual(self._disasm(bytes.fromhex("fc4be6")), ["STZ R14, R6"])
        self.assertEqual(self._disasm(bytes.fromhex("fc4fe6")), ["STNZ R14, R6"])
        cpu, mem = self._cpu(bytes.fromhex("fc4be6"))
        cpu.r[14], cpu.r[6], cpu.psw = 0x12345678, 0xDEADBEEF, PSW_Z
        cpu.step()
        self.assertEqual(cpu.r[6], 0x12345678)
        cpu, mem = self._cpu(bytes.fromhex("fc4fe6"))
        cpu.r[14], cpu.r[6], cpu.psw = 0x12345678, 0xDEADBEEF, PSW_Z
        cpu.step()
        self.assertEqual(cpu.r[6], 0xDEADBEEF)
        cpu, mem = self._cpu(bytes.fromhex("fc4fe6"))
        cpu.r[14], cpu.r[6], cpu.psw = 0x12345678, 0xDEADBEEF, 0
        cpu.step()
        self.assertEqual(cpu.r[6], 0x12345678)

    def test_bmcnd_and_bnot(self):
        # FD E5 03 -> bmeq #5, r3 ; FD E0 F1 -> bnot #0, r1
        self.assertEqual(self._disasm(bytes.fromhex("fde503")), ["BMEQ #0x5, R3"])
        self.assertEqual(self._disasm(bytes.fromhex("fde0f1")), ["BNOT #0x0, R1"])
        cpu, _ = self._cpu(bytes.fromhex("fde503"))
        cpu.r[3], cpu.psw = 0, PSW_Z
        cpu.step()
        self.assertEqual(cpu.r[3], 1 << 5)
        cpu, _ = self._cpu(bytes.fromhex("fde0f1"))
        cpu.r[1], cpu.psw = 1, 0
        cpu.step()
        self.assertEqual(cpu.r[1], 0)

    def test_fd_fd0_is_shift_not_sccnd(self):
        # FD D1 60 -> shll #17, r6, r0 (was swallowed by a bogus SCCnd branch)
        self.assertEqual(self._disasm(bytes.fromhex("fdd160")), ["SHLL #0x11, R6, R0"])
        cpu, mem = self._cpu(bytes.fromhex("fdd160"))
        cpu.r[6] = 0x0000_FFFF
        cpu.step()
        self.assertEqual(cpu.pc, mem.ROM_BASE + 3)
        self.assertEqual(cpu.r[0], 0xFFFE_0000)

    def test_op40_mem_ub_and_movuw(self):
        # 49 EF 29 -> add 41[r14].ub, r15 (previously scaled disp by 4 as 164[R14])
        # 5D EF 05 -> movu.w 10[r14], r15 (previously scaled disp by 1 as 5[R14])
        self.assertEqual(self._disasm(bytes.fromhex("49ef29")), ["ADD.UB 41[R14], R15"])
        self.assertEqual(self._disasm(bytes.fromhex("5def05")), ["MOVU.W 10[R14], R15"])
        cpu, mem = self._cpu(bytes.fromhex("49ef29"))
        mem.write_u8(0x1029, 0xAB)
        cpu.r[14], cpu.r[15] = 0x1000, 0x80
        cpu.step()
        self.assertEqual(cpu.r[15], 0x12B)

    def test_three_op_sub_operand_order(self):
        # FF 0E E1 -> sub r14, r1, r14 (Rd = Rs2 - Rs1; previously computed Rs1 - Rs2)
        self.assertEqual(self._disasm(bytes.fromhex("ff0ee1")), ["SUB.L R14, R1, R14"])
        cpu, _ = self._cpu(bytes.fromhex("ff0ee1"))
        cpu.r[1], cpu.r[14] = 445, 400
        cpu.step()
        self.assertEqual(cpu.r[14], 45)


if __name__ == "__main__":
    unittest.main()
