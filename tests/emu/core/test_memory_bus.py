"""MemoryBus device binding, code flash, display I/O, tick delivery, and RTC tests."""

from __future__ import annotations

import itertools
import unittest
from datetime import datetime
from unittest.mock import patch

from emu import MemoryBus
from emu.core.memory import MemoryErrorTrap
from emu.hardware.board.keypad_id52 import KS1_BIT, KeypadMatrix
from emu.hardware.board.rtc import CalendarClock
from emu.runtime.session import EmuSession


def _word_swap(insn_bytes: bytes) -> bytes:
    """Convert LE-ordered RX instruction stream into BE MDE=0 ROM layout (addr ^ 3)."""
    padded = insn_bytes + b"\x00" * ((-len(insn_bytes)) % 4)
    return b"".join(padded[i : i + 4][::-1] for i in range(0, len(padded), 4))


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


if __name__ == "__main__":
    unittest.main()
