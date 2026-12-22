"""Renesas RX CPU fast-path batching, ROM NOP runs, and hot opcode tests."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from emu import HookManager, MemoryBus, RxCpu
from emu.core.cpu import PSW_C, PSW_O, PSW_S, PSW_Z


def _word_swap(insn_bytes: bytes) -> bytes:
    """Convert LE-ordered RX instruction stream into BE MDE=0 ROM layout (addr ^ 3)."""
    padded = insn_bytes + b"\x00" * ((-len(insn_bytes)) % 4)
    return b"".join(padded[i : i + 4][::-1] for i in range(0, len(padded), 4))


def _rom_with_code_at(pc: int, code: bytes) -> bytes:
    """Build a ROM image whose fetched instruction bytes at ``pc`` are ``code``."""
    offset = pc - MemoryBus.ROM_BASE
    assert offset >= 0
    rom = bytearray((offset + len(code) + 3) & ~3)
    for i, byte in enumerate(code):
        rom[(offset + i) ^ 3] = byte
    return bytes(rom)


class TestRxFastPaths(unittest.TestCase):
    POLL = 0xFFED7EEC

    def setUp(self):
        code = bytes(self.POLL - MemoryBus.ROM_BASE) + bytes.fromhex("a962 7d02 20fc 2e00")
        self.mem = MemoryBus(code[:-8] + _word_swap(code[-8:]))

    def cpu(self):
        cpu = RxCpu(self.mem)
        cpu.pc = self.POLL
        cpu.psw = PSW_C | PSW_S | PSW_O
        cpu.r[6] = 0x8A500
        cpu.r[2] = 0xFFFFFFFF
        return cpu

    def test_poll_matches_single_steps(self):
        for budget in range(16):
            fast, ref = self.cpu(), self.cpu()
            for _ in range(budget):
                ref.step()
            self.assertEqual(fast.run(budget), "max_steps")
            self.assertEqual((fast.pc, fast.r, fast.psw, fast.steps), (ref.pc, ref.r, ref.psw, ref.steps))

    def test_poll_respects_debugger_and_hooks(self):
        for offset in (0, 2, 4):
            cpu = self.cpu()
            cpu.breakpoints.add(self.POLL + offset)
            self.assertEqual(cpu.run(100), "breakpoint")
            self.assertEqual(cpu.steps, offset // 2)
            cpu = self.cpu()
            calls = []
            cpu.hooks.register(self.POLL + offset, lambda c, m, log=calls: log.append(c.steps) or False)
            cpu.run(9)
            self.assertEqual(calls, [offset // 2 + i for i in (0, 3, 6)])

    def test_poll_dynamic_mmio_and_ram(self):
        cpu = self.cpu()
        values = iter((0, 0, 1 << 16))
        self.mem.mmio_reads[0x8A510] = lambda addr, size: next(values)
        cpu.run(9)
        self.assertEqual(cpu.pc, self.POLL + 6)
        cpu = self.cpu()
        cpu.r[6] = 0
        self.mem.write_u32(16, 1 << 16)
        cpu.run(3)
        self.assertEqual(cpu.pc, self.POLL + 6)

    def test_instruction_order_and_partial_rom(self):
        mem = MemoryBus(bytes(range(10)))
        cpu = RxCpu(mem)
        self.assertEqual(mem.read_u32(mem.ROM_BASE), 0x00010203)
        for offset in range(12):
            pc = mem.ROM_BASE + offset
            self.assertEqual(cpu._f8(pc), mem.fetch_u8(pc))


class TestRxHotLoopFastPaths(unittest.TestCase):
    WAIT = 0xFFE8A56F
    DISPLAY = 0xFFF14222
    COMPARE = 0xFFF8BB0E

    def _state(self, cpu):
        return (cpu.pc, list(cpu.r), cpu.psw, cpu.steps)

    def _wait_cpu(self, value):
        rom = _rom_with_code_at(self.WAIT, bytes.fromhex("5cef760f770123fa") + b"\x02")
        mem = MemoryBus(rom)
        cpu = RxCpu(mem)
        cpu.pc = self.WAIT
        cpu.r[14] = 0x44FB8
        mem.write_u16(0x44FB8, value)
        return cpu, mem

    def _display_cpu(self, x=2, x_end=7, y=3):
        code = bytes.fromhex("5f435f7247232414ef526c137612800262144be24b32d02f2ee8")
        mem = MemoryBus(_rom_with_code_at(self.DISPLAY, code))
        cpu = RxCpu(mem)
        cpu.pc = self.DISPLAY
        cpu.r[14] = 0xB8DC
        cpu.r[15] = 0x601FFFE
        cpu.r[5] = y
        cpu.r[7] = x_end
        cpu.r[4] = x
        return cpu, mem

    def _compare_cpu(self, first, second):
        code = bytes.fromhex("473e220efd382f621efd381547f520f2")
        mem = MemoryBus(_rom_with_code_at(self.COMPARE, code))
        mem.write_bytes(0x1000, first)
        mem.write_bytes(0x2000, second)
        cpu = RxCpu(mem)
        cpu.pc = self.COMPARE
        cpu.r[1] = 0x2000
        cpu.r[2] = 0x1000
        cpu.r[3] = len(first)
        cpu.r[14] = 0
        cpu.r[5] = 0xAA
        cpu.r[15] = 0xBB
        return cpu, mem

    def test_startup_wait_consumes_budget_with_exact_phase(self):
        for budget in (3, 4, 5, 999, 1000):
            with self.subTest(budget=budget):
                fast, _ = self._wait_cpu(100)
                ref, _ = self._wait_cpu(100)
                for _ in range(budget):
                    ref.step()
                self.assertEqual(fast.run(budget), "max_steps")
                self.assertEqual(self._state(fast), self._state(ref))

        fast, mem = self._wait_cpu(100)
        self.assertEqual(fast.run(999), "max_steps")
        mem.write_u16(0x44FB8, 400)
        self.assertEqual(fast.run(3), "max_steps")
        self.assertEqual((fast.pc, fast.r[15], fast.steps), (self.WAIT + 8, 400, 1002))

    def test_startup_wait_respects_budget_and_breakpoints(self):
        cpu, _ = self._wait_cpu(0)
        self.assertEqual(cpu.run(1), "max_steps")
        self.assertEqual((cpu.pc, cpu.steps), (self.WAIT + 2, 1))
        cpu, _ = self._wait_cpu(0)
        cpu.breakpoints.add(self.WAIT + 2)
        self.assertEqual(cpu.run(10), "breakpoint")
        self.assertEqual(cpu.steps, 1)

    def test_display_real_gram_and_bus_trace(self):
        from emu.hardware.board.lcd import LcdController

        def replay(disabled):
            cpu, mem = self._display_cpu(x=0, x_end=319, y=0)
            cpu.disabled_fast_paths = disabled
            lcd = LcdController()
            lcd.install(mem)
            mem.write_u16(0x06000000, 0x2C)
            mem.write_bytes(cpu.r[14], bytes(i & 255 for i in range(640)))
            trace = []
            write = mem.write_u16

            def record(addr, value):
                trace.append((cpu.steps, cpu.pc, mem.current_pc, addr, value))
                write(addr, value)

            states = []
            with patch.object(mem, "write_u16", record):
                for budget in (25, 10, 1, 1200, 2604, 4):
                    cpu.run(budget)
                    states.append((self._state(cpu), mem.current_pc, bytes(lcd._gram), lcd.diagnostics()))
            self.assertEqual(len(trace), 320)
            self.assertEqual(lcd._gram[:640], mem.read_bytes(cpu.r[14], 640))
            return trace, states

        self.assertEqual(replay(set()), replay({"display_blit"}))

    def test_ram_poll_remainders_exit_and_debug_stops(self):
        def make():
            mem = MemoryBus(_word_swap(bytes.fromhex("58de610e21fc")))
            cpu = RxCpu(mem)
            cpu.pc = mem.ROM_BASE
            cpu.r[13] = 0x1234
            mem.write_u8(0x1234, 9)
            return cpu

        fast, ref = make(), make()
        for budget in (30, 31, 32, 3):
            fast.run(budget)
            for _ in range(budget):
                ref.step()
            self.assertEqual(self._state(fast), self._state(ref))
            self.assertEqual(fast.mem.current_pc, ref.mem.current_pc)
        fast.mem.write_u8(0x1234, 0)
        fast.run(3)
        self.assertEqual(fast.pc, MemoryBus.ROM_BASE + 6)
        cpu = make()
        cpu.breakpoints.add(cpu.pc + 4)
        self.assertEqual(cpu.run(30), "breakpoint")
        self.assertEqual(cpu.steps, 2)
        cpu = make()
        cpu.hooks.register(cpu.pc + 2, lambda c, m: False)
        self.assertEqual(cpu._batch_poll(cpu.pc, 30), 0)

    def test_poll_yields_before_branch_on_reschedule(self):
        mem = MemoryBus(_word_swap(bytes.fromhex("f48020fe")))
        cpu = RxCpu(mem)
        cpu.pc = mem.ROM_BASE
        cpu.r[8] = 0x8708A

        def read():
            cpu.request_reschedule()
            return 0

        mem.bind_register(cpu.r[8], 1, read)
        self.assertEqual(cpu.run(50), "reschedule")
        self.assertEqual((cpu.steps, cpu.pc, mem.current_pc), (1, mem.ROM_BASE + 2, mem.ROM_BASE))

    def test_bit_poll_observes_each_device_read(self):
        def replay(disabled):
            mem = MemoryBus(_word_swap(bytes.fromhex("f48020fe")))
            cpu = RxCpu(mem, disabled_fast_paths=disabled)
            cpu.pc = mem.ROM_BASE
            cpu.r[8] = 0x8708A
            cpu.psw = PSW_S | PSW_O
            reads = []

            def read():
                reads.append((cpu.steps, cpu.pc, mem.current_pc))
                return int(len(reads) == 5)

            mem.bind_register(cpu.r[8], 1, read)
            cpu.run(5)
            middle = self._state(cpu)
            cpu.run(5)
            self.assertEqual(cpu.pc, mem.ROM_BASE + 4)
            self.assertEqual([r[0] for r in reads], [1, 3, 5, 7, 9])
            return middle, self._state(cpu), reads, mem.current_pc

        self.assertEqual(replay(set()), replay({"poll"}))

    def test_display_blit_partial_and_mid_frame(self):
        fast, _ = self._display_cpu()
        ref, _ = self._display_cpu()
        for _ in range(24):
            ref.step()
        self.assertEqual(fast.run(24), "max_steps")
        self.assertEqual(self._state(fast), self._state(ref))

        fast, _ = self._display_cpu()
        ref, _ = self._display_cpu()
        for _ in range(30):
            ref.step()
        self.assertEqual(fast.run(30), "max_steps")
        self.assertEqual(self._state(fast), self._state(ref))

    def test_display_blit_finishes_row_and_respects_breakpoints(self):
        fast, _ = self._display_cpu(x=2, x_end=4)
        ref, _ = self._display_cpu(x=2, x_end=4)
        fast.breakpoints.add(0xFFF1423C)
        for _ in range(40):
            ref.step()
        self.assertEqual(fast.run(100), "breakpoint")
        self.assertEqual(self._state(fast), self._state(ref))

        cpu, _ = self._display_cpu()
        cpu.breakpoints.add(self.DISPLAY + 8)
        self.assertEqual(cpu.run(100), "breakpoint")
        self.assertEqual(cpu.steps, 4)

    def test_byte_compare_equal_mismatch_and_partial(self):
        fast, _ = self._compare_cpu(b"abcdef", b"abcdef")
        ref, _ = self._compare_cpu(b"abcdef", b"abcdef")
        fast.breakpoints.add(0xFFF8BB1E)
        for _ in range(44):
            ref.step()
        self.assertEqual(fast.run(1000), "breakpoint")
        self.assertEqual(self._state(fast), self._state(ref))

        fast, _ = self._compare_cpu(b"abcdef", b"abcXef")
        ref, _ = self._compare_cpu(b"abcdef", b"abcXef")
        fast.breakpoints.add(0xFFF8BB1E)
        for _ in range(28):
            ref.step()
        self.assertEqual(fast.run(1000), "breakpoint")
        self.assertEqual(self._state(fast), self._state(ref))

        fast, _ = self._compare_cpu(b"abcdef", b"abcdef")
        ref, _ = self._compare_cpu(b"abcdef", b"abcdef")
        for _ in range(21):
            ref.step()
        self.assertEqual(fast.run(21), "max_steps")
        self.assertEqual(self._state(fast), self._state(ref))

    def test_byte_compare_early_mismatch_and_breakpoints(self):
        fast, _ = self._compare_cpu(b"a" * 100, b"aX" + b"a" * 98)
        ref, _ = self._compare_cpu(b"a" * 100, b"aX" + b"a" * 98)
        fast.breakpoints.add(0xFFF8BB1E)
        for _ in range(14):
            ref.step()
        self.assertEqual(fast.run(30), "breakpoint")
        self.assertEqual(self._state(fast), self._state(ref))

        cpu, _ = self._compare_cpu(b"abcdef", b"abcdef")
        cpu.breakpoints.add(self.COMPARE + 4)
        self.assertEqual(cpu.run(100), "breakpoint")
        self.assertEqual(cpu.steps, 2)


class TestRomNopRuns(unittest.TestCase):
    def test_repeated_runs_and_rom_end(self):
        base = MemoryBus.ROM_BASE
        cpu = RxCpu(MemoryBus(_word_swap(b"\x03" * 16 + b"\x00\x03\x03\x03")))
        for step, (start, end) in enumerate([(0, 16), (0, 16), (15, 16), (17, 20), (17, 20)], 1):
            cpu.pc = base + start
            cpu.step()
            self.assertEqual((cpu.pc, cpu.steps), (base + end, step))

    def test_debug_stops_after_cache_warmup(self):
        base = MemoryBus.ROM_BASE
        cpu = RxCpu(MemoryBus(_word_swap(b"\x03" * 16 + b"\x00")))
        cpu.pc = base
        cpu.step()
        cpu.breakpoints.add(base + 5)
        cpu.pc = base
        cpu.step()
        self.assertEqual(cpu.pc, base + 5)
        cpu.breakpoints.clear()
        cpu.hooks.register(base + 7, lambda cpu, mem: True)
        cpu.pc = base
        cpu.step()
        self.assertEqual(cpu.pc, base + 7)


class TestHotOpcodeFastPaths(unittest.TestCase):
    def _cpu(self, code: str):
        mem = MemoryBus(_word_swap(bytes.fromhex(code)))
        cpu = RxCpu(mem, HookManager())
        cpu.pc = mem.ROM_BASE
        return cpu, mem

    def test_mov_immediate_and_fallback(self):
        cpu, mem = self._cpu("fb2278563412")
        cpu.psw = 0
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[2], cpu.psw), (mem.ROM_BASE + 6, 0x12345678, 0))

        cpu, mem = self._cpu("fb16ff")
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[1]), (mem.ROM_BASE + 3, 0xFFFFFFFF))

    def test_cmp_add_mov_registers(self):
        cpu, mem = self._cpu("6115")
        cpu.r[5] = 1
        cpu.step()
        self.assertEqual((cpu.pc, cpu.psw), (mem.ROM_BASE + 2, PSW_C | PSW_Z))

        cpu, mem = self._cpu("ef16")
        cpu.r[1] = 0x12345678
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[6]), (mem.ROM_BASE + 2, 0x12345678))

        cpu, mem = self._cpu("4b12")
        cpu.r[1], cpu.r[2] = 5, 7
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[2]), (mem.ROM_BASE + 2, 12))

        cpu, mem = self._cpu("4712")
        cpu.r[1], cpu.r[2] = 3, 5
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[2], cpu.psw), (mem.ROM_BASE + 2, 5, PSW_C))

        cpu, mem = self._cpu("6212")
        cpu.r[2] = 7
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[2]), (mem.ROM_BASE + 2, 8))

        cpu, mem = self._cpu("6612")
        cpu.r[2] = 9
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[2]), (mem.ROM_BASE + 2, 1))

    def test_branches_and_calls(self):
        cpu, mem = self._cpu("2108")
        cpu.psw = 0
        cpu.step()
        self.assertEqual((cpu.pc, cpu.steps), (mem.ROM_BASE + 8, 1))
        cpu, mem = self._cpu("2108")
        cpu.psw = PSW_Z
        cpu.step()
        self.assertEqual(cpu.pc, mem.ROM_BASE + 2)

        cpu, mem = self._cpu("05040000")
        cpu.r[0] = 0x1000
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[0]), (mem.ROM_BASE + 4, 0xFFC))
        self.assertEqual(mem.read_u32(0xFFC), mem.ROM_BASE + 4)

        cpu, mem = self._cpu("390400")
        cpu.r[0] = 0x1000
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[0]), (mem.ROM_BASE + 4, 0xFFC))
        self.assertEqual(mem.read_u32(0xFFC), mem.ROM_BASE + 3)

    def test_movu_and_immediate_alu(self):
        cpu, mem = self._cpu("5812")
        cpu.r[1] = 0x1000
        mem.write_u8(0x1000, 0xAB)
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[2]), (mem.ROM_BASE + 2, 0xAB))

        cpu, mem = self._cpu("5b12")
        cpu.r[1] = 0x12345678
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[2]), (mem.ROM_BASE + 2, 0x78))

        cpu, mem = self._cpu("5f12")
        cpu.r[1] = 0x12345678
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[2]), (mem.ROM_BASE + 2, 0x5678))

        cpu, mem = self._cpu("755134")
        cpu.r[1] = 0x34
        cpu.step()
        self.assertEqual((cpu.pc, cpu.psw), (mem.ROM_BASE + 3, PSW_C | PSW_Z))

        cpu, mem = self._cpu("75427f")
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[2]), (mem.ROM_BASE + 3, 0x7F))

        cpu, mem = self._cpu("751303")
        cpu.r[3] = 5
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[3]), (mem.ROM_BASE + 3, 15))

        cpu, mem = self._cpu("750203")
        cpu.r[2] = 3
        cpu.step()
        self.assertEqual((cpu.pc, cpu.psw), (mem.ROM_BASE + 3, PSW_C | PSW_Z))

        cpu, mem = self._cpu("75210f")
        cpu.r[1] = 0x12345678
        cpu.psw = 0
        cpu.step()
        self.assertEqual((cpu.pc, cpu.r[1], cpu.psw), (mem.ROM_BASE + 3, 8, 0))


class ExecutionFastPathSwitchTests(unittest.TestCase):
    def test_defaults_enable_verified_batches(self):
        mem = MemoryBus(_rom_with_code_at(MemoryBus.ROM_BASE, b"\x03\x00"))
        cpu = RxCpu(mem)
        self.assertEqual(cpu.disabled_fast_paths, set())
        cpu.pc = mem.ROM_BASE
        cpu.step()
        self.assertEqual(mem.current_pc, mem.ROM_BASE)
        self.assertEqual(cpu.pc, mem.ROM_BASE + 1)

    def test_poll_fast_path_switch_matches_single_steps(self):
        poll = 0xFFED7EEC
        code = bytes(poll - MemoryBus.ROM_BASE) + bytes.fromhex("a962 7d02 20fc 2e00")
        rom = code[:-8] + _word_swap(code[-8:])

        def make(disabled):
            mem = MemoryBus(rom)
            cpu = RxCpu(mem, disabled_fast_paths=disabled)
            cpu.pc = poll
            cpu.psw = PSW_C | PSW_S | PSW_O
            cpu.r[6] = 0x8A500
            cpu.r[2] = 0xFFFFFFFF
            return cpu

        ref = make({"poll", "display_blit", "startup_wait", "byte_compare"})
        fast = make(set())
        ref.run(9)
        fast.run(9)
        self.assertEqual(
            (fast.pc, fast.r, fast.psw, fast.steps),
            (ref.pc, ref.r, ref.psw, ref.steps),
        )

    def test_display_blit_fast_path_switch_matches_single_steps(self):
        display = 0xFFF14222
        code = bytes.fromhex("5f435f7247232414ef526c137612800262144be24b32d02f2ee8")

        def make(disabled):
            mem = MemoryBus(_rom_with_code_at(display, code))
            cpu = RxCpu(mem, disabled_fast_paths=disabled)
            cpu.pc = display
            cpu.r[14] = 0xB8DC
            cpu.r[15] = 0x601FFFE
            cpu.r[5] = 3
            cpu.r[7] = 7
            cpu.r[4] = 2
            return cpu

        for budget in (24, 30):
            with self.subTest(budget=budget):
                ref = make({"poll", "display_blit", "startup_wait", "byte_compare"})
                fast = make(set())
                for _ in range(budget):
                    ref.step()
                fast.run(budget)
                self.assertEqual(
                    (fast.pc, fast.r, fast.psw, fast.steps),
                    (ref.pc, ref.r, ref.psw, ref.steps),
                )


if __name__ == "__main__":
    unittest.main()
