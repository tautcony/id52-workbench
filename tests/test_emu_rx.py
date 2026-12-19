"""Tests for the pure-Python ID-52 Renesas RX UI emulator."""

import io
import itertools
import sys
import unittest
from contextlib import redirect_stderr
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, call, patch

from tools.analysis.paths import FIXTURES

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from emu import HookManager, MemoryBus, RxCpu
from emu.core.cpu import PSW_C, PSW_O, PSW_S, PSW_Z, RxTrap
from emu.core.memory import MemoryErrorTrap
from emu.core.storage import Mounts
from emu.hardware.board.keypad_id52 import KS1_BIT, KeypadMatrix
from emu.hardware.board.rtc import CalendarClock
from emu.runtime.images import DeviceImages
from emu.runtime.session import EmuSession
from tools._id52.research.glyphs import render_glyphs
from tools._id52.rxdis import RxDisassembler, disasm_range


class CalendarClockTests(unittest.TestCase):
    def test_bcd_and_irq_across_midnight(self):
        clock = CalendarClock(datetime(2024, 2, 28, 23, 59, 59))
        mem = MemoryBus(b"")
        ticks = 999
        clock.install(mem, lambda: ticks)
        self.assertEqual(clock.read(ticks), bytes.fromhex("24022803235959"))
        self.assertEqual(mem.read_u8(0x87040), 0)
        ticks += 1
        self.assertEqual(mem.read_u8(0x87040), 1)
        self.assertEqual(clock.read(ticks), bytes.fromhex("24022904000000"))
        mem.write_u8(0x87040, 0)
        self.assertEqual(mem.read_u8(0x87040), 0)

    def test_set_time_restarts_second(self):
        clock = CalendarClock(datetime(2024, 1, 1))
        clock.write(bytes.fromhex("25123103235959"), 750)
        clock.write(bytes.fromhex("25133203235959"), 800)
        self.assertEqual(clock.read(1749), bytes.fromhex("25123103235959"))
        self.assertEqual(clock.read(1750), bytes.fromhex("26010104000000"))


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


class TestEmulatorCLI(unittest.TestCase):
    def test_cpython_starts_without_warmup(self):
        from emu import ui_server

        device = DeviceImages(mounts=Mounts(outputs={"rx-code": Path("rx-code.bin")}))
        with (
            patch.object(ui_server, "sys") as runtime,
            patch.object(ui_server, "open_directory", return_value=device),
            patch.object(ui_server, "EmuSession") as session,
            patch.object(ui_server, "ThreadingHTTPServer"),
            patch("builtins.print"),
        ):
            runtime.implementation.name = "cpython"
            ui_server.main(["--no-browser", "--dir", "device"])
        session.assert_called_once_with(b"", b"", eeprom=b"", snapshot=None, sd_image=None, mounts=device.mounts)
        session.return_value.handle_action.assert_not_called()

    def test_pypy_warmup_uses_disposable_session(self):
        from emu import ui_server

        warm, live = Mock(), Mock()
        mounts = Mounts(
            inputs={"sub-code": Path("sub-code.bin")},
            outputs={"rx-code": Path("rx-code.bin")},
            overrides={"spi": (Path("dsp.bin"), 0x40000)},
        )
        device = DeviceImages(mounts=mounts, eeprom=b"abc", eeprom_path=Path("test.bin"))
        with (
            patch.object(ui_server, "sys") as runtime,
            patch.dict(sys.modules, {"pypyjit": Mock()}),
            patch.object(ui_server, "open_directory", return_value=device),
            patch.object(ui_server, "EmuSession", side_effect=[warm, live]) as session,
            patch.object(ui_server, "make_handler") as handler,
            patch.object(ui_server, "ThreadingHTTPServer"),
            patch("builtins.print"),
        ):
            runtime.implementation.name = "pypy"
            ui_server.main(["--no-browser", "--eeprom", "test.bin", "--dir", "device"])
        read_only = Mounts(inputs={**mounts.inputs, **mounts.outputs}, overrides=mounts.overrides)
        self.assertEqual(session.call_args_list, [
            call(b"", b"", eeprom=b"abc", mounts=read_only),
            call(b"", b"", eeprom=b"abc", snapshot=None, sd_image=None, mounts=mounts),
        ])
        self.assertNotIn("eeprom_path", vars(warm))
        self.assertEqual(live.eeprom_path, Path("test.bin"))
        warm.handle_action.assert_called_once_with({"type": "tick", "count": 600})
        live.handle_action.assert_not_called()
        handler.assert_called_once_with(live)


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


class TestCodeFlash(unittest.TestCase):
    def test_lower_bank_reads_as_erased(self):
        mem = MemoryBus(bytes.fromhex("12345678"), strict=True)
        self.assertEqual(mem.read_u8(0xFFC00000), 0xFF)
        self.assertEqual(mem.read_bytes(0xFFDFFFF0, 16), b"\xff" * 16)
        self.assertEqual(mem.read_u16(0xFFDFFFFE), 0xFFFF)
        self.assertEqual(mem.read_u32(0xFFDFFFFC), 0xFFFFFFFF)
        self.assertEqual(mem.fetch_u8(0xFFDFFFFF), 0xFF)
        self.assertEqual(mem.read_u32(0xFFE00000), 0x12345678)
        self.assertEqual(mem.unmapped_accesses, [])
        with self.assertRaises(MemoryErrorTrap):
            mem.read_u8(0xFFBFFFFF)
        with self.assertRaises(MemoryErrorTrap):
            mem.write_u8(0xFFDFFFFF, 0)


class TestDisplayIo(unittest.TestCase):
    def test_display_ports_are_silent_sinks(self):
        mem = MemoryBus(b"", strict=True)
        mem.write_u8(0x0600FFFE, 0x12)
        mem.write_u16(0x0601FFFE, 0x1234)
        mem.write_u32(0x06000000, 0x12345678)
        self.assertEqual(mem.read_u8(0x0601FFFE), 0)
        self.assertEqual(mem.read_u16(0x0600FFFE), 0)
        self.assertEqual(mem.read_u32(0x06000000), 0)
        self.assertEqual(mem.unmapped_accesses, [])
        with self.assertRaises(MemoryErrorTrap):
            mem.read_u8(0x06020000)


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


class TestRxEmuCore(unittest.TestCase):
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

    def test_eeprom_read_write_and_reset(self):
        rom = bytearray(0x200000)
        rom[:4] = _word_swap(bytes.fromhex("2e 00"))
        rom[-4:] = MemoryBus.ROM_BASE.to_bytes(4, "big")
        session = EmuSession(bytes(rom), b"", eeprom=b"abc")

        self.assertEqual(bytes(session.eeprom[:4]), b"abc\xff")
        self.assertIs(session.eeprom_dev.data, session.eeprom)
        session.eeprom[0x3FFFD:0x40000] = b"abc"
        session.handle_action({"type": "reset"})
        self.assertEqual(bytes(session.eeprom[:4]), b"abc\xff")
        self.assertEqual(bytes(session.eeprom[0x3FFFD:0x40000]), b"abc")
        self.assertIs(session.eeprom_dev.data, session.eeprom)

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

    def test_menu_pixel_writer_matches_pcode_reference(self):
        rom_path = FIXTURES / "127/component1.bin"
        ext_path = FIXTURES / "zh/component4.patched.bin"
        spec_path = FIXTURES / "p1_render/spec.txt"
        ref_path = FIXTURES / "p1_render/text.bin"
        if not (rom_path.exists() and ext_path.exists() and spec_path.exists() and ref_path.exists()):
            self.skipTest("Menu render build artifacts not present")

        fb, steps = render_glyphs(
            rom_path.read_bytes(),
            ext_path.read_bytes(),
            spec_path.read_text(),
        )
        self.assertGreater(steps, 1000)
        fb_le16 = bytearray(len(fb))
        fb_le16[0::2] = fb[1::2]
        fb_le16[1::2] = fb[0::2]
        self.assertEqual(bytes(fb_le16), ref_path.read_bytes())

    def test_menu_glyph_loop_and_decoder_widths(self):
        rom_path = FIXTURES / "127/component1.bin"
        ext_path = FIXTURES / "zh/component4.patched.bin"
        labels_path = FIXTURES / "p1_loop/labels.bin"
        if not (rom_path.exists() and ext_path.exists() and labels_path.exists()):
            self.skipTest("Menu text loop build artifacts not present")

        mem = MemoryBus(rom_path.read_bytes(), ext_path.read_bytes())
        cpu = RxCpu(mem)
        labels = labels_path.read_bytes()
        SENTINEL = 0x0000B000
        TEXT = 0x00039000
        SP = 0x0003D000
        mem.write_u8(0x00FFA7C3, 0)
        cpu.breakpoints.add(SENTINEL)

        positions = [(5, 3), (20, 42), (20, 82), (20, 122), (20, 162), (20, 202), (20, 242)]
        widths = []
        for item, (x, top) in enumerate(positions):
            chunk = labels[item * 64 : (item + 1) * 64].split(b"\x00", 1)[0]
            mem.write_bytes(TEXT, chunk)
            mem.write_u32(SP, SENTINEL)
            mem.write_u32(SP + 4, 0x0C if item == 1 else 0x0A)
            mem.write_bytes(SP + 8, bytes([1, 1, 0, 0]))
            mem.write_u32(SP + 12, SP + 0x40)
            mem.write_u32(SP + 16, 0)
            mem.write_u16(SP + 0x40, x)
            mem.write_u16(SP + 0x42, top)
            mem.write_u16(SP + 0x44, 319)
            mem.write_u16(SP + 0x46, 279)
            cpu.r[0] = SP
            cpu.r[1] = TEXT
            cpu.r[2] = len(chunk)
            cpu.r[3] = 0
            cpu.r[4] = 0
            cpu.pc = 0xFFF10FAE
            self.assertEqual(cpu.run(max_steps=500_000), "breakpoint")
            widths.append(cpu.r[1] - x)

        self.assertEqual(widths, [100, 50, 125, 50, 50, 125, 100])

    def test_ui_session_renders_and_handles_actions(self):
        rom_path = FIXTURES / "127/component1.bin"
        ext_path = FIXTURES / "zh/component4.patched.bin"
        dsp_path = FIXTURES / "127/component3.bin"
        if not (rom_path.exists() and ext_path.exists()):
            self.skipTest("Firmware build artifacts not present")
        dsp_rom = dsp_path.read_bytes() if dsp_path.exists() else None

        session = EmuSession(rom_path.read_bytes(), ext_path.read_bytes(), dsp_rom=dsp_rom)
        png0 = session.render_png()
        self.assertTrue(png0.startswith(b"\x89PNG"))
        s0 = session.state_dict()
        self.assertEqual(s0["steps"], 60_000)

        session.handle_action({"type": "tick"})
        s1 = session.state_dict()
        self.assertGreater(s1["steps"], s0["steps"])
        self.assertGreater(s1["seq"], s0["seq"])

        session.handle_action({"type": "reset"})
        self.assertEqual(session.state_dict()["steps"], 60_000)

    def test_cold_boot_loads_settings_and_writes_rom_defaults(self):
        rom_path = FIXTURES / "127/component1.bin"
        ext_path = FIXTURES / "127/component4.bin"
        dsp_path = FIXTURES / "127/component3.bin"
        if not (rom_path.exists() and ext_path.exists()):
            self.skipTest("Firmware build artifacts not present")
        dsp_rom = dsp_path.read_bytes() if dsp_path.exists() else None

        image = bytearray(b"\xff" * 0x40000)
        image[0x3E4C0:0x3E4C4] = b"TEST"
        image[0x3F943] = 0
        session = EmuSession(rom_path.read_bytes(), ext_path.read_bytes(), eeprom=bytes(image), dsp_rom=dsp_rom)
        session._run_steps(350_000)
        for addr in (0x44490, 0x44976, 0x4B524):
            self.assertEqual(session.mem.read_bytes(addr, 4), b"TEST")
        session._run_steps(5_000_000)
        self.assertEqual(session.status, "max_steps")
        self.assertEqual(session.mem.read_u8(0x46788), 0)
        self.assertEqual(session.eeprom[0x3FA80:0x3FDFC], session.rom[0x38D18:0x39094])

    def test_cold_boot_reaches_rtos_and_vector29_tick(self):
        rom_path = FIXTURES / "127/component1.bin"
        ext_path = FIXTURES / "127/component4.bin"
        if not (rom_path.exists() and ext_path.exists()):
            self.skipTest("Firmware build artifacts not present")

        dsp_path = rom_path.with_name("component3.bin")
        dsp_rom = dsp_path.read_bytes() if dsp_path.exists() else None
        with patch.object(EmuSession, "_run_steps"):
            session = EmuSession(rom_path.read_bytes(), ext_path.read_bytes(), dsp_rom=dsp_rom)
        cpu = session.cpu
        self.assertEqual(cpu.pc, 0xFFFFE281)

        session._run_steps(100_000)
        self.assertEqual(cpu.intb, 0xFFE00030)
        self.assertTrue(cpu.trigger_interrupt(29, ipl=15))
        session._run_steps(50_000)
        self.assertGreater(cpu.steps, 100_000)

    def _boot_standby(self):
        build = FIXTURES / "127"
        paths = (build / "component1.bin", build / "component4.bin",
                 build / "component3.bin")
        if not all(path.is_file() for path in paths):
            self.skipTest("Firmware 1.27 components required")

        rom, ext, dsp = (path.read_bytes() for path in paths)
        with patch("emu.runtime.machine.datetime") as clock:
            clock.now.return_value = datetime(2025, 9, 9, 12)
            session = EmuSession(rom, ext, dsp_rom=dsp)
        session._advance_ticks(7000)
        self.assertEqual(session.status, "max_steps")
        self.assertGreaterEqual(session.ticks, 7000)
        self.assertEqual(session.hooks._hooks, {})
        self.assertEqual(session.mem.read_bytes(0xAF31, 4), bytes(4))
        self.assertGreater(session.state_dict()["lcd_generation"], 0)
        return session

    def test_firmware_boot_and_ui_timers(self):
        session = self._boot_standby()
        state = session.state_dict()
        self.assertEqual(state["status"], "max_steps")
        self.assertGreater(state["fb_nonzero"], 0)
        self.assertGreaterEqual(state["tick_irq"], 3000)
        self.assertGreaterEqual(state["timer_irq"], 3000)
        self.assertEqual(session.mem.read_u8(0x4BE02), 0)
        self.assertEqual(session.mem.read_u8(0x4BE0A), 0)
        self.assertGreaterEqual(session.mem.read_u16(0x44FD8), 800)
        rtc_now = session.rtc.read(session.ticks)
        rtc_prev = session.rtc.read(max(0, session.ticks - 1000))
        rtc_next = session.rtc.read(session.ticks + 1000)
        valid_ymd = {rtc_prev[0:3], rtc_now[0:3], rtc_next[0:3]}
        valid_hms = {rtc_prev[4:7], rtc_now[4:7], rtc_next[4:7]}
        rtc_50360 = session.mem.read_bytes(0x50360, 7)
        rtc_4f1da = session.mem.read_bytes(0x4F1DA, 7)
        self.assertIn(rtc_50360[0:3], valid_ymd)
        self.assertIn(rtc_50360[4:7], valid_hms)
        self.assertIn(rtc_4f1da[0:3], valid_ymd)
        self.assertIn(rtc_4f1da[4:7], valid_hms)
        self.assertEqual(session.mem.read_bytes(0x4B21A, 12), b"302E00010000")
        self.assertEqual(session.mem.read_bytes(0x4B23E, 6), bytes.fromhex("0478 0658 0637"))
        self.assertEqual(session.mem.read_u8(0x4B29E), 1)
        self.assertEqual(session.mem.read_bytes(0x4BE1E, 5), b"\x00\x00\x00\x00\x00")
        session.handle_action({"type": "key_hold", "key": "M_CALL"})
        self.assertEqual(session._active_key, "M_CALL")
        session._advance_ticks(1200)
        self.assertEqual(session.mem.read_u8(0x4BE21), 1)
        session.handle_action({"type": "key_release"})
        self.assertIsNone(session._active_key)
        session._advance_ticks(200)
        self.assertEqual(session.mem.read_u8(0x4BE21), 0)
        with self.assertRaises(ValueError):
            session.handle_action({"type": "key", "key": "NO_SUCH_KEY"})
        with self.assertRaises(ValueError):
            session.handle_action({"type": "encoder", "encoder": "NO_SUCH_ENC", "delta": 1})
        with self.assertRaises(ValueError):
            session.handle_action({"type": "encoder", "encoder": "DIAL", "delta": 0})
        session.handle_action({"type": "encoder", "encoder": "DIAL", "delta": -1, "ticks": 200})
        self.assertEqual(session.mem.read_u8(0x4B21A + 48), 255)
        session.handle_action({"type": "encoder", "encoder": "VOL", "delta": 2, "ticks": 200})
        self.assertEqual(session.mem.read_u8(0x4B21A + 49), 2)

        session._advance_ticks(1200)
        self.assertFalse(session.mem.read_u8(0x3F65C) & 0x20)
        fb_before = session.frame_raw()
        session.handle_action({"type": "encoder", "encoder": "DIAL", "delta": 2, "ticks": 200})
        fb_after_dial = session.frame_raw()
        self.assertTrue(fb_before != fb_after_dial, "DIAL should redraw the standby display")
        session.handle_action({"type": "encoder", "encoder": "VOL", "delta": 1})
        self.assertTrue(session.mem.read_u8(0x3F65C) & 0x20)
        # Repeated single-step VOL clicks must not suffer runaway acceleration.
        for _ in range(5):
            session.handle_action({"type": "encoder", "encoder": "VOL", "delta": 1})
        self.assertGreater(session.mem.read_u8(0x4BA12), 0)
        self.assertGreaterEqual(session.mem.read_u8(0x4BD71), 40)
        # The LCD redraw can lag the volume flag after tuning.
        session._advance_ticks(500)
        self.assertTrue(session.mem.read_u8(0x3F65C) & 0x20)
        self.assertTrue(fb_after_dial != session.frame_raw(), "VOL should redraw the display")
        session._advance_ticks(600)
        self.assertGreaterEqual(session.mem.read_u16(0x44F86), 251)
        self.assertFalse(session.mem.read_u8(0x3F65C) & 0x20)
        fb_before_menu = session.frame_raw()
        session.handle_action({"type": "key", "key": "MENU", "ticks": 100})
        session._advance_ticks(200)
        self.assertTrue(fb_before_menu != session.frame_raw(), "MENU should redraw the display")
        session.handle_action({"type": "key", "key": "V_MHZ", "ticks": 100})
        session._advance_ticks(200)
        session.mem.write_u32(0x3F4BC, 122)
        session.mem.write_u16(0x3F4C2, 500)
        session.mem.write_u16(0x44FD8, 0)
        session._advance_ticks(1900)
        self.assertAlmostEqual(session.mem.read_u16(0x44FD8), 475, delta=5)
        self.assertEqual(session.mem.read_u32(0x3F4BC), 122)
        session._advance_ticks(200)
        self.assertEqual(session.mem.read_u32(0x3F4BC), 0)
        self.assertEqual(session.status, "max_steps")

    def test_quick_speech_stop_returns_to_ui_polling(self):
        session = self._boot_standby()
        session.take_audio()
        audio_before = session.audio.frames_consumed
        session.begin_hold({"key": "QUICK"})
        session._advance_ticks(2000)
        session.end_hold()
        session._advance_ticks(600)
        self.assertEqual(session.mem.read_u8(0x4D9D8), 1)
        self.assertEqual(session.mem.read_u8(0x8A504) & 0x20, 0)
        audio = session.take_audio()
        self.assertGreater(len(audio), 0)
        self.assertEqual(len(audio) % 4, 0)
        self.assertGreater(session.audio.frames_consumed, audio_before)
        self.assertEqual(session.state_dict()["audio_rate"], 8000)
        before = session.frame_raw()
        visits = []

        def observe_poll(cpu, mem):
            visits.append(session.ticks)
            return False

        session.hooks.register(0xFFEAF6F3, observe_poll)
        session.schedule_key({"key": "MENU"})
        session._advance_ticks(700)
        self.assertEqual(session.status, "max_steps")
        self.assertEqual(session.mem.read_u8(0x4D9D8), 0)
        self.assertEqual(session.mem.read_u8(0x8A504) & 0x20, 0)
        self.assertEqual(session.mem.read_bytes(0x4BE1E, 5), bytes(5))
        self.assertTrue(visits and visits[-1] > session.ticks - 50)
        self.assertTrue(before != session.frame_raw(), "MENU should redraw after speech stops")

    def test_parse_icf_and_real_icf_if_present(self):
        from emu.utils.icf import parse_icf

        icf = "38670001\r\n#Comment=\r\n#MapRev=3\r\n0000001004DEADBEEF\r\n#CD=00\r\n"
        img = parse_icf(icf)
        self.assertEqual(len(img), 0x40000)
        self.assertEqual(img[0x10:0x14], bytes.fromhex("DEADBEEF"))
        self.assertEqual(img[0:4], b"\xff\xff\xff\xff")

        real_icf = FIXTURES / "52_JPN_250909.icf"
        if real_icf.exists():
            parsed = parse_icf(real_icf.read_text(encoding="ascii"))
            self.assertEqual(len(parsed), 0x40000)
            self.assertIn(b"IcomCloneFormat3", parsed)


class TestRxDisassembler(unittest.TestCase):
    """The disassembler must mirror cpu.py's decoder byte for byte."""

    def setUp(self) -> None:
        rom_path = FIXTURES / "127/component1.bin"
        if not rom_path.exists():
            self.skipTest("Firmware build artifacts not present")
        self.mem = MemoryBus(rom_path.read_bytes())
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
        rom_path = FIXTURES / "127/component1.bin"
        ext_path = FIXTURES / "127/component4.bin"
        if not ext_path.exists():
            self.skipTest("Firmware build artifacts not present")

        dsp_path = rom_path.with_name("component3.bin")
        dsp_rom = dsp_path.read_bytes() if dsp_path.exists() else None
        with patch.object(EmuSession, "_run_steps"):
            session = EmuSession(rom_path.read_bytes(), ext_path.read_bytes(), dsp_rom=dsp_rom)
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


class DiagnosticsTests(unittest.TestCase):
    def _session(self):
        with patch.object(EmuSession, "_run_steps"):
            session = EmuSession(bytes(0x200000), b"")
        session._run_steps = Mock()
        session.status = "max_steps"
        return session

    def test_image_diagnostics_validate_headers_without_version_gate(self):
        from emu.utils.firmware import image_diagnostics

        for firmware, rx in (("1.27-000", "V4.01"), ("1.22-000", "V3.55")):
            with self.subTest(firmware=firmware):
                rom = bytearray(0x200000)
                rom[:8] = firmware.encode("ascii")
                rom[0x1C:0x28] = f"DX3867 {rx}".encode("ascii")
                diagnostics = image_diagnostics(bytes(rom))
                self.assertTrue(diagnostics["valid"])
                self.assertEqual(diagnostics["firmware"], firmware)
                self.assertEqual(diagnostics["rx"], rx)
        self.assertFalse(image_diagnostics(bytes(0x200000))["valid"])

    def test_trap_logs_once_and_reports_pc(self):
        session = self._session()
        session.cpu.pc = 0xFFE12345
        session.cpu.run = Mock(side_effect=RxTrap("Unhandled opcode 0x00 at 0xFFE12345"))
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            EmuSession._run_steps(session, 10)
            EmuSession._run_steps(session, 10)
        log = stderr.getvalue()
        self.assertIn("固件执行异常", log)
        self.assertIn("0xFFE12345", log)
        self.assertEqual(log.count("固件执行异常"), 1)
        self.assertTrue(session.status.startswith("trap:"))

    def test_stall_logs_pc_and_mmio_register_hint(self):
        from emu.runtime.session import STALL_TICKS

        session = self._session()
        session.cpu.pc = 0xFFE96E45
        session.cpu.r[12] = 0x0008708A
        stderr = io.StringIO()
        with redirect_stderr(stderr), patch("emu.runtime.machine.STEPS_PER_TICK", 1):
            session._advance_ticks(STALL_TICKS)
        log = stderr.getvalue()
        self.assertIn("固件执行停滞", log)
        self.assertIn("0xFFE96E45", log)
        self.assertIn("R12=0x0008708A", log)
        self.assertEqual(log.count("固件执行停滞"), 1)


class MessageTimerTests(unittest.TestCase):
    def setUp(self):
        with patch.object(EmuSession, "_run_steps"):
            self.session = EmuSession(bytes(0x200000), b"")
        self.session._run_steps = Mock()
        self.mem = self.session.mem
        self.mem.write_u32(0x3F4BC, 122)
        self.mem.write_u16(0x3F4C2, 500)

    def test_scheduled_input_reaches_peripherals_without_writing_guest_state(self):
        self.session.schedule_encoder({"encoder": "VOL", "delta": 1})
        self.session._advance_ticks(1)
        assert self.session.subcpu is not None
        assert self.session.keypad is not None
        self.assertEqual(self.session.subcpu.encoders[1], 1)
        self.assertGreaterEqual(len(self.session.subcpu._rx_queue), 1)
        self.mem.write_u8(0x4BE0C, 1)
        self.session.schedule_key({"key": "MENU"})
        self.session._advance_ticks(1)
        self.assertEqual(self.mem.read_u8(0x4BE0C), 1)
        self.assertIn("MENU", self.session.keypad.pressed_keys)

    def test_no_host_timer_compensation(self):
        self.session._advance_ticks(8)
        self.assertEqual(self.mem.read_u16(0x44FD8), 0)
        self.assertEqual(self.mem.read_u16(0x4BA11), 0)

    def test_back_reaches_keypad_while_guest_notice_is_active(self):
        self.session.schedule_key({"key": "V_MHZ"})
        self.session._advance_ticks(1)
        self.assertEqual(self.mem.read_u16(0x44FD8), 0)
        self.assertEqual(self.mem.read_u32(0x3F4BC), 122)
        assert self.session.keypad is not None
        self.assertIn("V_MHZ", self.session.keypad.pressed_keys)

    def test_confirmation_and_untimed_prompts_keep_key_handling(self):
        for timeout, accept, cancel in [(500, 1, 0), (500, 0, 1), (0, 0, 0), (65535, 0, 0)]:
            with self.subTest(timeout=timeout, accept=accept, cancel=cancel):
                self.mem.write_u16(0x3F4C2, timeout)
                self.mem.write_u32(0x3F4C8, accept)
                self.mem.write_u32(0x3F4CC, cancel)
                self.session.handle_action({"type": "key_hold", "key": "V_MHZ"})
                self.assertEqual(self.session._active_key, "V_MHZ")
                self.assertEqual(self.mem.read_u16(0x44FD8), 0)


class TickDeliveryTests(unittest.TestCase):
    def test_masked_ticks_share_one_pending_request_and_preserve_budget(self):
        # NOP; BRA -2 (loop at ROM_BASE) and ISR at ROM_BASE+4: MOV #1, R1; RTE
        code = _word_swap(bytes.fromhex("0303 2efe 6611 7f95"))
        with patch.object(EmuSession, "_run_steps"):
            session = EmuSession(code, b"")
        cpu = session.cpu
        cpu.pc = session.mem.ROM_BASE
        cpu.r[0] = 0x1000
        cpu.psw = 0  # PSW.I = 0 (interrupts masked)
        session.mem.write_u32(164 * 4, cpu.pc + 4)
        session.mem.write_u8(0x00087200 + (164 >> 3), 1 << (164 & 7))
        session.mem.write_u8(0x00087300 + 164, 1)

        # Duplicate IRQs while masked coalesce into a single latched IR bit.
        session.icu.raise_irq(164)
        session.icu.raise_irq(164)
        session._run_steps(5)
        self.assertTrue(session.icu.is_pending(164))
        self.assertEqual(session.icu.delivered[164], 0)
        self.assertEqual(cpu.r[1], 0)

        # Unmask interrupts: single latched IRQ is delivered once.
        cpu.psw = 1 << 16  # PSW.I = 1, IPL = 0
        session._run_steps(5)
        self.assertFalse(session.icu.is_pending(164))
        self.assertEqual(session.icu.delivered[164], 1)
        self.assertEqual(cpu.r[1], 1)

    def test_startup_leaves_menu_released(self):
        code = _word_swap(bytes.fromhex("0303 2efe 7f95 0303"))
        with patch.object(EmuSession, "_run_steps"):
            session = EmuSession(code, b"")
        cpu = session.cpu
        cpu.pc = session.mem.ROM_BASE
        cpu.r[0] = 0x1000
        cpu.psw = 1 << 16
        session.mem.write_u32(164 * 4, cpu.pc + 4)
        session.mem.write_u8(0x00087200 + (164 >> 3), 1 << (164 & 7))
        session.mem.write_u8(0x00087300 + 164, 1)

        boundary_ticks = (199, 200, 349, 350)
        for delivered in range(1, 351):
            session.icu.raise_irq(164)
            session._run_steps(5)
            if delivered in boundary_ticks:
                with self.subTest(delivered=delivered):
                    self.assertEqual(session.icu.delivered[164], delivered)
                    assert isinstance(session.keypad, KeypadMatrix)
                    self.assertEqual(session.keypad.active_columns(0xFFFF ^ KS1_BIT),
                                     0xFF)

    def test_timer_wakes_wait_with_rtos_masked(self):
        with patch.object(EmuSession, "_run_steps"):
            session = EmuSession(_word_swap(bytes.fromhex("7f96 6611 7f95")), b"")
        cpu = session.cpu
        cpu.pc = session.mem.ROM_BASE
        cpu.r[0] = 0x1000
        cpu.psw = (1 << 16) | (1 << 24)  # PSW.I = 1, IPL = 1 (masks IPR=1, allows IPR=3)
        session.mem.write_u32(144 * 4, cpu.pc + 2)
        session.mem.write_u8(0x00087200 + (164 >> 3), 1 << (164 & 7))
        session.mem.write_u8(0x00087300 + 164, 1)
        session.mem.write_u8(0x00087200 + (144 >> 3), 1 << (144 & 7))
        session.mem.write_u8(0x00087300 + 144, 3)

        # Enter WAIT first, then raise both masked vector 164 and unmasked vector 144.
        session._run_steps(1)
        self.assertTrue(cpu.waiting)
        session.icu.raise_irq(164)
        session.icu.raise_irq(144)
        session._run_steps(6)
        self.assertTrue(session.icu.is_pending(164))
        self.assertEqual(session.icu.delivered[144], 1)
        self.assertFalse(cpu.waiting)
        self.assertEqual(cpu.r[1], 1)


class MemoryBusDeviceTests(unittest.TestCase):
    def setUp(self):
        self.mem = MemoryBus(b"")
        self.base = self.mem.MMIO_BASE

    def test_big_endian_register_subword_reads_and_writes(self):
        state = [0x11223344]
        reads = []
        self.mem.bind_register(
            self.base,
            4,
            lambda: state[0],
            lambda value: state.__setitem__(0, value),
            write_mask=0xFFFFFF7F,
            on_read=lambda addr, size, value: reads.append((addr, size, value)),
        )
        self.assertEqual(self.mem.read_u8(self.base), 0x11)
        self.assertEqual(self.mem.read_u16(self.base + 2), 0x3344)
        self.assertEqual(self.mem.read_u32(self.base), 0x11223344)
        self.assertEqual([item[2] for item in reads], [0x11, 0x3344, 0x11223344])

        self.mem.write_u8(self.base + 3, 0xFF)
        self.assertEqual(state[0], 0x1122337F)  # read-only bit 7 preserved
        self.assertEqual(len(reads), 3)  # writes never invoke on_read
        self.mem.write_u16(self.base, 0xBEEF)
        self.assertEqual(state[0], 0xBEEF337F)

    def test_read_clear_and_zero_clear_masks(self):
        clear_state = [0xFF]
        self.mem.bind_register(
            self.base + 4,
            1,
            lambda: clear_state[0],
            lambda value: clear_state.__setitem__(0, value),
            read_clear_mask=0x01,
        )
        self.assertEqual(self.mem.read_u8(self.base + 4), 0xFF)
        self.assertEqual(clear_state[0], 0xFE)
        self.assertEqual(self.mem.read_u8(self.base + 4), 0xFE)

        w0c_state = [0x0F]
        self.mem.bind_register(
            self.base + 8,
            1,
            lambda: w0c_state[0],
            lambda value: w0c_state.__setitem__(0, value),
            write_mask=0,
            zero_clear_mask=0x03,
        )
        self.mem.write_u8(self.base + 8, 0x02)  # bit0 written 0 clears; bit1 written 1 keeps
        self.assertEqual(w0c_state[0], 0x0E)
        self.mem.write_u8(self.base + 8, 0x01)  # bit1 written 0 clears
        self.assertEqual(w0c_state[0], 0x0C)

    def test_registration_validation_overlap_and_cross_boundary(self):
        self.mem.bind_register(self.base + 0x100, 2, lambda: 0x1234, lambda value: None)
        with self.assertRaises(ValueError):
            self.mem.bind_register(self.base + 0x100, 1, lambda: 0, lambda value: None)
        with self.assertRaises(ValueError):
            self.mem.bind_register(self.base + 0x120, 3, lambda: 0, lambda value: None)
        with self.assertRaises(ValueError):
            self.mem.bind_register(self.base + 0x122, 4, lambda: 0, lambda value: None)
        with self.assertRaises(ValueError):
            self.mem.bind_register(0x1000, 4, lambda: 0, lambda value: None)
        with self.assertRaises(ValueError):
            self.mem.bind_region(self.mem.DISPLAY_IO_BASE + 2, 8, read=lambda a, s: 0)
        with self.assertRaises(ValueError):
            self.mem.bind_region(self.base + 0x100, 4, read=lambda a, s: 0)

        self.mem.mmio_reads[self.base + 0x200] = lambda a, s: 0
        with self.assertRaises(ValueError):
            self.mem.bind_register(self.base + 0x200, 1, lambda: 0, lambda value: None)

        self.mem.current_pc = 0xFFE12345
        self.assertEqual(self.mem.read_u32(self.base + 0x100), 0)
        self.assertEqual(self.mem.invalid_accesses, [("r", self.base + 0x100, 4, 0)])

        strict = MemoryBus(b"", strict_devices=True, diagnostics=True)
        strict.bind_register(strict.MMIO_BASE, 2, lambda: 0x1234, lambda value: None)
        with self.assertRaises(MemoryErrorTrap):
            strict.read_u32(strict.MMIO_BASE)

    def test_display_io_region_callbacks_and_crossing(self):
        mem = MemoryBus(b"", strict=True)
        writes = []
        mem.bind_display_io(
            read=lambda addr, size: 0x1234,
            write=lambda addr, size, value: writes.append((addr, size, value)),
        )
        mem.write_u16(mem.DISPLAY_IO_BASE + 2, 0xABCD)
        self.assertEqual(writes, [(mem.DISPLAY_IO_BASE + 2, 2, 0xABCD)])
        self.assertEqual(mem.read_u16(mem.DISPLAY_IO_BASE + 2), 0x1234)
        self.assertEqual(mem.unmapped_accesses, [])

        strict = MemoryBus(b"", strict_devices=True, diagnostics=True)
        strict.bind_region(strict.DISPLAY_IO_BASE, 0x10, write=lambda a, s, v: None)
        with self.assertRaises(MemoryErrorTrap):
            strict.write_u32(strict.DISPLAY_IO_BASE + 14, 0x12345678)

    def test_unimplemented_mmio_stats_and_strict_device_mode(self):
        mem = MemoryBus(b"", diagnostics=True)
        mem.now_ms = lambda: 0
        logs = []
        mem.unimpl_log = logs.append
        mem.current_pc = 0xFFE96E41
        for _ in range(3):
            self.assertEqual(mem.read_u16(0x0008C050), 0)
        stat = mem.unimplemented_mmio[0x0008C050]
        self.assertEqual(stat.reads, 3)
        self.assertEqual(stat.first_pc, 0xFFE96E41)
        self.assertEqual(stat.last_pc, 0xFFE96E41)
        self.assertEqual(stat.consecutive_reads, 3)
        self.assertEqual(stat.same_value_reads, 3)
        self.assertEqual(mem.unmapped_accesses, [])
        self.assertEqual(logs, [
            "[MMIO-UNIMPL] addr=0x0008C050 op=read16 pc=0xFFE96E41 count=1"
        ])

        mem.current_pc = 0xFFE96E45
        mem.write_u16(0x0008C050, 0xFFFF)
        self.assertEqual(stat.writes, 1)
        self.assertEqual(stat.last_pc, 0xFFE96E45)
        self.assertEqual(stat.consecutive_reads, 0)
        self.assertEqual(logs[1], "[MMIO-UNIMPL] addr=0x0008C050 op=write16 pc=0xFFE96E45 count=1")

        mem.mmio_reads[0x0008003C] = lambda a, s: 0xFF
        self.assertEqual(mem.read_u8(0x0008003C), 0xFF)
        self.assertNotIn(0x0008003C, mem.unimplemented_mmio)
        self.assertEqual(mem.mmio_stats[0x0008003C].reads, 1)

        strict = MemoryBus(b"", strict_devices=True, diagnostics=True)
        with self.assertRaises(MemoryErrorTrap):
            strict.read_u8(0x0008C050)
        self.assertIn(0x0008C050, strict.unimplemented_mmio)

    def test_poll_warning_requires_two_windows_same_value_and_rate_limits(self):
        mem = MemoryBus(b"", diagnostics=True)
        now = [0]
        mem.now_ms = lambda: now[0]
        logs = []
        mem.poll_log = logs.append
        mem.current_pc = 0xFFE96E41
        mem.mmio_reads[0x0008C050] = lambda a, s: 0xFF

        for _ in range(256):
            mem.read_u8(0x0008C050)
        self.assertEqual(logs, [])
        now[0] = 10
        for _ in range(255):
            mem.read_u8(0x0008C050)
        self.assertEqual(logs, [])
        mem.read_u8(0x0008C050)
        self.assertEqual(logs, [
            "[MMIO-POLL] addr=0x0008C050 op=read8 pc=0xFFE96E41 count=256"
        ])

        for _ in range(256):
            mem.read_u8(0x0008C050)
        now[0] = 20
        for _ in range(256):
            mem.read_u8(0x0008C050)
        self.assertEqual(len(logs), 1)  # same site suppressed for 1 s

    def test_poll_warning_alternating_sites_and_progress_reset(self):
        mem = MemoryBus(b"", diagnostics=True)
        now = [0]
        mem.now_ms = lambda: now[0]
        logs = []
        mem.poll_log = logs.append
        mem.mmio_reads[0x0008C050] = lambda a, s: 0xFF

        def burst(address: int, pc: int) -> None:
            mem.current_pc = pc
            for _ in range(256):
                mem.read_u8(address)

        for window in (0, 10):
            now[0] = window
            burst(0x0008C050, 0xFFE96E41)
            burst(0x0008708A, 0xFFE96E45)
        self.assertEqual(len(logs), 2)
        self.assertIn("addr=0x0008C050", logs[0])
        self.assertIn("pc=0xFFE96E41", logs[0])
        self.assertIn("addr=0x0008708A", logs[1])
        self.assertIn("pc=0xFFE96E45", logs[1])

        # Any MMIO write is transaction progress and restarts the window.
        fresh = MemoryBus(b"", diagnostics=True)
        clock = [0]
        fresh.now_ms = lambda: clock[0]
        fresh_logs = []
        fresh.poll_log = fresh_logs.append
        fresh.current_pc = 0xFFE96E41
        fresh.mmio_reads[0x0008C050] = lambda a, s: 0xFF
        for _ in range(256):
            fresh.read_u8(0x0008C050)
        clock[0] = 10
        fresh.write_u8(0x00080000, 1)
        for _ in range(256):
            fresh.read_u8(0x0008C050)
        self.assertEqual(fresh_logs, [])

        # Changing read value or short waits must not warn.
        toggling = MemoryBus(b"", diagnostics=True)
        tick = [0]
        toggling.now_ms = lambda: tick[0]
        tog_logs = []
        toggling.poll_log = tog_logs.append
        toggling.current_pc = 0xFFE96E41
        values = iter(itertools.cycle((0, 1)))
        toggling.mmio_reads[0x0008C050] = lambda a, s: next(values)
        for window in (0, 10):
            tick[0] = window
            for _ in range(300):
                toggling.read_u8(0x0008C050)
        self.assertEqual(tog_logs, [])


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


class HardwareDiagnosticsTests(unittest.TestCase):
    def test_session_reports_image_and_bus_diagnostics_for_non_127(self):
        rom = bytearray(0x200000)
        rom[:8] = b"1.22-000"
        rom[0x1C:0x2C] = b"DX3867 V3.55    "
        with patch.object(EmuSession, "_run_steps"):
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                hardware = EmuSession(bytes(rom), b"", diagnostics=True)

        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(hardware.hooks._hooks, {})
        self.assertEqual(hardware.mem.mmio_reads, {})
        self.assertIsNone(hardware.firmware_warning)

        hardware.mem.current_pc = 0xFFE12345
        hardware.mem.read_u8(0x0008C050)
        hardware.mem.read_u8(0x00081000)
        diagnostics = hardware.device_diagnostics()
        self.assertEqual(diagnostics["mode"], "hardware")
        self.assertIsNone(diagnostics["firmware_warning"])
        self.assertTrue(diagnostics["image"]["valid"])
        self.assertEqual(diagnostics["image"]["firmware"], "1.22-000")
        self.assertNotIn("0x0008C050", diagnostics["unimplemented_mmio"])
        self.assertEqual(diagnostics["unimplemented_mmio"]["0x00081000"]["reads"], 1)


class InterruptVectorTests(unittest.TestCase):
    EXPECTED = {
        122: (0xFFECA49D, 0xFFE9EE4F, 0xFFE9EE4F, 0xFFEA49E3, 0xFFE01C14),
        123: (0xFFECA606, 0xFFE9EFAA, 0xFFE9EFAA, 0xFFEA4B3E, 0xFFE01C14),
        125: (0xFFECAB73, 0xFFE9F370, 0xFFE9F370, 0xFFEA4F35, 0xFFE01C14),
        126: (0xFFECABDB, 0xFFE9F3A3, 0xFFE9F3A3, 0xFFEA4F70, 0xFFE01C14),
        127: (0xFFECABDB, 0xFFE9F3A3, 0xFFE9F3A3, 0xFFEA4F70, 0xFFE01C14),
    }

    def test_vector_entries_for_available_builds(self):
        checked = 0
        for version, expected in self.EXPECTED.items():
            path = FIXTURES / str(version) / "component1.bin"
            if not path.is_file():
                continue
            rom = path.read_bytes()
            vectors = tuple(
                int.from_bytes(rom[0x30 + 4 * n : 0x34 + 4 * n], "big")
                for n in (64, 138, 139, 144, 164)
            )
            self.assertEqual(vectors, expected, f"build/tests/fixtures/{version}")
            checked += 1
        if not checked:
            self.skipTest("Firmware build artifacts not present")




if __name__ == "__main__":
    unittest.main()
