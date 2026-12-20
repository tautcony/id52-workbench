"""Phase 1 hardware peripheral unit tests and Phase 1 exit condition tests."""

from __future__ import annotations

import unittest
from pathlib import Path

from emu.core.cpu import PSW_I, RxCpu
from emu.core.hooks import HookManager
from emu.core.memory import MemoryBus
from emu.hardware.onchip.gpio import GPIO_BASE, PORT0, PORT1, PORT2, PORT6, PORTG, GpioController
from emu.hardware.onchip.icu import (
    IER_BASE,
    IPR_BASE,
    IR_BASE,
    Icu,
    ipr_index,
)
from emu.hardware.onchip.system import SystemController
from emu.hardware.onchip.timers import CYCLES_PER_STEP, TimerUnit
from emu.runtime.session import EmuSession
from tools.analysis.paths import FIXTURES

ROOT = Path(__file__).resolve().parents[1]
BUILD_DIR = FIXTURES

# RX opcodes for tiny bare-metal CPU tests:
#   NOP  = 0x03
#   RTE  = 0x7F 0x95
#   WAIT = 0x7F 0x96
OP_NOP = b"\x03"
OP_RTE = b"\x7f\x95"
OP_WAIT = b"\x7f\x96"


def _write_code(mem: MemoryBus, base: int, code: bytes) -> None:
    """Write instruction bytes accounting for RX BE 32-bit word-swap (addr ^ 3)."""
    for i, b in enumerate(code):
        mem.write_u8((base + i) ^ 3, b)


def _make_bare_cpu(rom_image: bytes | None = None) -> tuple[MemoryBus, RxCpu, Icu]:
    rom = bytearray(0x1000)
    if rom_image:
        rom[: len(rom_image)] = rom_image
    mem = MemoryBus(bytes(rom), b"")
    icu = Icu()
    icu.install(mem)
    cpu = RxCpu(mem, HookManager())
    cpu.r[0] = 0x00001000  # ISP/SP in RAM
    cpu.isp = 0x00001000
    cpu.intb = 0x00002000  # Interrupt vector table in RAM
    return mem, cpu, icu


class IcuTests(unittest.TestCase):
    def test_ir_write_zero_to_clear_only(self) -> None:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        icu = Icu()
        icu.install(mem)

        # Writing 1 to IR[n] must NOT set the pending flag.
        mem.write_u8(IR_BASE + 138, 1)
        self.assertEqual(mem.read_u8(IR_BASE + 138), 0)
        self.assertFalse(icu.is_pending(138))

        # Hardware raise_irq latches IR[n] = 1.
        icu.raise_irq(138)
        self.assertEqual(mem.read_u8(IR_BASE + 138), 1)
        self.assertTrue(icu.is_pending(138))

        # Writing 1 again keeps IR[n] = 1; writing 0 clears it.
        mem.write_u8(IR_BASE + 138, 1)
        self.assertEqual(mem.read_u8(IR_BASE + 138), 1)
        mem.write_u8(IR_BASE + 138, 0)
        self.assertEqual(mem.read_u8(IR_BASE + 138), 0)
        self.assertFalse(icu.is_pending(138))

    def test_ier_and_ipr_mapping_and_masking(self) -> None:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        icu = Icu()
        icu.install(mem)

        # CMT0..3 map to IPR[4..7]; vectors >= 32 index directly.
        self.assertEqual(ipr_index(28), 4)
        self.assertEqual(ipr_index(29), 5)
        self.assertEqual(ipr_index(30), 6)
        self.assertEqual(ipr_index(31), 7)
        self.assertEqual(ipr_index(32), 32)
        self.assertEqual(ipr_index(138), 138)

        # Write IPR[4..7] with upper bits set -> 4-bit masked.
        for vec, idx, raw in ((28, 4, 0xF5), (29, 5, 0xA9), (30, 6, 0x1E), (31, 7, 0xFF)):
            mem.write_u8(IPR_BASE + idx, raw)
            self.assertEqual(mem.read_u8(IPR_BASE + idx), raw & 0x0F)
            self.assertEqual(icu.priority(vec), raw & 0x0F)

        mem.write_u8(IPR_BASE + 138, 0x7C)
        self.assertEqual(icu.priority(138), 0x0C)

        # IER bit enable/disable: vector 28 -> IER[3] bit 4; vector 138 -> IER[17] bit 2.
        self.assertFalse(icu.is_enabled(28))
        mem.write_u8(IER_BASE + (28 >> 3), 1 << (28 & 7))
        self.assertTrue(icu.is_enabled(28))
        mem.write_u8(IER_BASE + (28 >> 3), 0)
        self.assertFalse(icu.is_enabled(28))

        mem.write_u8(IER_BASE + (138 >> 3), 1 << (138 & 7))
        self.assertTrue(icu.is_enabled(138))

    def test_masked_latched_coalescing_and_deferred_delivery(self) -> None:
        mem, cpu, icu = _make_bare_cpu()
        isr_addr = 0x00003000
        _write_code(mem, isr_addr, OP_NOP + OP_RTE)
        mem.write_u32(cpu.intb + 28 * 4, isr_addr)
        mem.write_u8(IPR_BASE + 4, 5)  # CMT0 priority 5

        # Raise twice while IER=0 and PSW.I=0 -> coalesces into single pending flag.
        icu.raise_irq(28)
        icu.raise_irq(28)
        self.assertEqual(mem.read_u8(IR_BASE + 28), 1)
        self.assertIsNone(icu.pending_interrupt(cpu.psw))
        self.assertFalse(icu.deliver_to(cpu))

        # Enable IER, still masked by PSW.I=0 -> remains latched.
        mem.write_u8(IER_BASE + (28 >> 3), 1 << (28 & 7))
        self.assertIsNone(icu.pending_interrupt(cpu.psw))
        self.assertEqual(mem.read_u8(IR_BASE + 28), 1)

        # Unmask PSW.I -> delivered once and IR cleared.
        cpu.psw |= PSW_I
        cpu.pc = 0x00004000
        self.assertEqual(icu.pending_interrupt(cpu.psw), (28, 5))
        self.assertTrue(icu.deliver_to(cpu))
        self.assertEqual(cpu.pc, isr_addr)
        self.assertEqual(icu.ir[28], 0)
        self.assertEqual(icu.delivered[28], 1)
        # Coalesced: no second pending interrupt.
        self.assertIsNone(icu.pending_interrupt(PSW_I))

    def test_priority_arbitration_rte_and_wait_wakeup(self) -> None:
        mem, cpu, icu = _make_bare_cpu()
        # Main code at 0x00004000: WAIT; NOP
        _write_code(mem, 0x00004000, OP_WAIT + OP_NOP)
        # Three ISRs: each does RTE
        _write_code(mem, 0x00003100, OP_RTE)
        _write_code(mem, 0x00003200, OP_RTE)
        _write_code(mem, 0x00003300, OP_RTE)
        mem.write_u32(cpu.intb + 28 * 4, 0x00003100)  # CMT0
        mem.write_u32(cpu.intb + 29 * 4, 0x00003200)  # CMT1
        mem.write_u32(cpu.intb + 40 * 4, 0x00003300)  # vec 40

        # Enable all three: vec 28 (prio 5), vec 29 (prio 8), vec 40 (prio 8).
        mem.write_u8(IER_BASE + (28 >> 3), (1 << (28 & 7)) | (1 << (29 & 7)))
        mem.write_u8(IER_BASE + (40 >> 3), 1 << (40 & 7))
        mem.write_u8(IPR_BASE + 4, 5)
        mem.write_u8(IPR_BASE + 5, 8)
        mem.write_u8(IPR_BASE + 40, 8)

        # Execute WAIT -> CPU enters waiting state with PSW.I=1.
        cpu.pc = 0x00004000
        cpu.psw = PSW_I
        cpu.run(max_steps=1)
        self.assertTrue(cpu.waiting)
        self.assertEqual(cpu.pc, 0x00004002)

        # Raise all three simultaneously: highest IPR (8) wins, tie-break lowest vector (29 < 40).
        icu.raise_irq(28)
        icu.raise_irq(40)
        icu.raise_irq(29)

        self.assertTrue(icu.deliver_to(cpu))
        self.assertFalse(cpu.waiting)
        self.assertEqual(cpu.pc, 0x00003200)
        self.assertEqual((cpu.psw >> 24) & 0x0F, 8)
        # While inside IPL=8 ISR, neither vec 40 (prio 8) nor vec 28 (prio 5) can preempt.
        self.assertIsNone(icu.pending_interrupt(cpu.psw))

        # RTE restores PSW (IPL=0, I=1) and returns to 0x00004002.
        cpu.run(max_steps=1)
        self.assertEqual(cpu.pc, 0x00004002)
        self.assertEqual((cpu.psw >> 24) & 0x0F, 0)
        self.assertTrue(bool(cpu.psw & PSW_I))

        # Next highest is vec 40 (prio 8), then vec 28 (prio 5).
        self.assertTrue(icu.deliver_to(cpu))
        self.assertEqual(cpu.pc, 0x00003300)
        cpu.run(max_steps=1)  # RTE
        self.assertTrue(icu.deliver_to(cpu))
        self.assertEqual(cpu.pc, 0x00003100)
        cpu.run(max_steps=1)  # RTE
        self.assertEqual(cpu.pc, 0x00004002)
        self.assertIsNone(icu.pending_interrupt(cpu.psw))


class TimerUnitTests(unittest.TestCase):
    def _make_timers(self) -> tuple[MemoryBus, Icu, TimerUnit, list[int]]:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        icu = Icu()
        icu.install(mem)
        steps = [0]
        timers = TimerUnit(icu, lambda: steps[0])
        timers.install(mem)
        return mem, icu, timers, steps

    def test_power_monitor_cascaded_compare(self) -> None:
        mem, icu, timers, steps = self._make_timers()
        mem.write_u8(0x88200, 0x48)
        mem.write_u16(0x88204, 0x16E2)
        mem.write_u8(0x8820A, 0x18)
        self.assertIsNone(timers.next_event_steps())
        mem.write_u8(0x8820B, 0x0D)
        period = 5859 * 1024 // CYCLES_PER_STEP
        self.assertEqual(timers.next_event_steps(), period)
        steps[0] = period - 1
        self.assertEqual(mem.read_u16(0x88208), 5858)
        self.assertFalse(icu.is_pending(146))
        steps[0] += 1
        self.assertEqual(mem.read_u16(0x88208), 0)
        self.assertTrue(icu.is_pending(146))
        self.assertEqual(timers.next_event_steps(), 2 * period)

    def test_cmt_compare_match_prescaler_and_cycle_remainders(self) -> None:
        mem, icu, timers, steps = self._make_timers()

        # CMT0: prescaler /8 (CMCR[1:0]=0), CMIE=1 (0x40), CMCOR=2 -> 3 ticks = 24 cycles.
        mem.write_u16(0x00088002, 0x0040)  # CMT0.CMCR
        mem.write_u16(0x00088004, 0x0000)  # CMT0.CMCNT
        mem.write_u16(0x00088006, 0x0002)  # CMT0.CMCOR
        mem.write_u16(0x00088000, 0x0001)  # CMSTR0: start CMT0

        match_steps = 24 // CYCLES_PER_STEP
        self.assertEqual(timers.next_event_steps(0), match_steps)

        # Advance 1 step at a time: cycle remainders accumulate cleanly with no early match.
        for s in range(1, match_steps):
            steps[0] = s
            timers.sync()
            self.assertEqual(icu.ir[28], 0)
        self.assertEqual(mem.read_u16(0x00088004), 2)

        # Final step -> 24 cycles = 3 ticks -> compare match sets IR[28] and clears CMCNT to 0.
        steps[0] = match_steps
        timers.sync()
        self.assertEqual(icu.ir[28], 1)
        self.assertEqual(mem.read_u16(0x00088004), 0)

        # Verify CMT1..3 vectors (29, 30, 31) with prescaler /32 (CMCR[1:0]=1).
        step_32 = (32 + CYCLES_PER_STEP - 1) // CYCLES_PER_STEP
        for ch, cmstr_addr, str_bit, base in (
            (1, 0x00088000, 0x02, 0x00088008),
            (2, 0x00088010, 0x01, 0x00088012),
            (3, 0x00088010, 0x02, 0x00088018),
        ):
            mem.write_u16(base + 0, 0x0041)  # CMIE=1, /32
            mem.write_u16(base + 2, 0x0000)  # CMCNT
            mem.write_u16(base + 4, 0x0000)  # CMCOR=0 -> 1 tick = 32 cycles
            mem.write_u16(cmstr_addr, mem.read_u16(cmstr_addr) | str_bit)
            target = steps[0] + step_32
            steps[0] = target - 1
            timers.sync()
            self.assertEqual(icu.ir[28 + ch], 0)
            steps[0] = target
            timers.sync()
            self.assertEqual(icu.ir[28 + ch], 1)

    def test_tpu_free_running_compare_clear_wrap_and_polled_deadline(self) -> None:
        mem, icu, timers, steps = self._make_timers()

        # TPU1 (base 0x88120): free-running (CCLR=0), /1 (TCR=0), TIER=0x03.
        mem.write_u8(0x00088120, 0x00)   # TPU1.TCR: CCLR=0, /1
        mem.write_u8(0x00088124, 0x03)   # TPU1.TIER: TGIEA | TGIEB
        mem.write_u16(0x00088126, 0xFFFC)  # TPU1.TCNT near wrap
        mem.write_u16(0x00088128, (0xFFFC + CYCLES_PER_STEP) & 0xFFFF)  # TGRA -> 1 step away
        mem.write_u16(0x0008812A, (0xFFFC + 2 * CYCLES_PER_STEP) & 0xFFFF)  # TGRB -> 2 steps away
        mem.write_u8(0x00088100, 0x02)   # TSTR: start TPU1

        self.assertEqual(timers.next_event_steps(0), 1)
        steps[0] = 1
        timers.sync()
        self.assertEqual(mem.read_u16(0x00088126), (0xFFFC + CYCLES_PER_STEP) & 0xFFFF)
        self.assertEqual(mem.read_u8(0x00088125) & 0x03, 0x01)  # TSR.TGFA
        self.assertEqual(icu.ir[144], 1)  # TPU1.TGIA
        self.assertEqual(icu.ir[135], 0)  # TPU1.TGIB not yet

        steps[0] = 2
        timers.sync()
        self.assertEqual(mem.read_u16(0x00088126), (0xFFFC + 2 * CYCLES_PER_STEP) & 0xFFFF)
        self.assertEqual(mem.read_u8(0x00088125) & 0x03, 0x03)  # TSR.TGFA | TGFB
        self.assertEqual(icu.ir[135], 1)  # TPU1.TGIB
        mem.write_u8(0x00088100, 0x00)  # stop TPU1

        # TPU2 (base 0x88130): CCLR=1 (clear on TGRA), /64 (TCR=0x23), TGRA=2 (3 ticks = 192 cycles).
        # Polled mode: TIER.TGIEA=1, ICU.IER[138]=0 -> next_event_steps() must STILL predict exact step.
        mem.write_u8(0x00088130, 0x23)   # CCLR=1, /64
        mem.write_u8(0x00088134, 0x01)   # TIER.TGIEA=1
        mem.write_u16(0x00088136, 0x0000)
        mem.write_u16(0x00088138, 0x0002)  # TGRA=2 -> period=3 ticks = 192 cycles
        mem.write_u8(0x00088100, 0x04)   # start TPU2

        self.assertFalse(icu.is_enabled(138))
        expected = steps[0] + 192 // CYCLES_PER_STEP
        self.assertEqual(timers.next_event_steps(steps[0]), expected)
        steps[0] = expected - 1
        timers.sync()
        self.assertEqual(icu.ir[138], 0)
        steps[0] = expected
        timers.sync()
        self.assertEqual(icu.ir[138], 1)
        self.assertEqual(mem.read_u16(0x00088136), 0)  # cleared on TGRA match

        # TPU2 CCLR=2 (clear on TGRB), /1 -> vector 139.
        mem.write_u8(0x00088100, 0x00)
        mem.write_u8(0x00088130, 0x40)   # CCLR=2, /1
        mem.write_u8(0x00088134, 0x02)   # TIER.TGIEB=1
        mem.write_u16(0x00088136, 0x0000)
        mem.write_u16(0x0008813A, CYCLES_PER_STEP - 1)  # 1 step
        mem.write_u8(0x00088100, 0x04)
        steps[0] += 1
        timers.sync()
        self.assertEqual(icu.ir[139], 1)
        self.assertEqual(mem.read_u16(0x00088136), 0)
        mem.write_u8(0x00088100, 0x00)

        # TPU4 (base 0x88150 -> vec 160) and TPU5 (base 0x88160 -> vec 164).
        for ch, base, vec in ((4, 0x00088150, 160), (5, 0x00088160, 164)):
            mem.write_u8(base + 0x00, 0x20)  # CCLR=1, /1
            mem.write_u8(base + 0x04, 0x01)  # TIER.TGIEA=1
            mem.write_u16(base + 0x06, 0x0000)
            mem.write_u16(base + 0x08, CYCLES_PER_STEP - 1)  # 1 step
            mem.write_u8(0x00088100, 1 << ch)
            steps[0] += 1
            timers.sync()
            self.assertEqual(icu.ir[vec], 1)
            mem.write_u8(0x00088100, 0x00)

    def test_cmtw0_lazy_32bit_counter(self) -> None:
        mem, _icu, _timers, steps = self._make_timers()

        # CMWCR[1:0]=0 -> /8. Stopped initially -> CMWCNT does not advance.
        mem.write_u16(0x00094284, 0x0000)
        mem.write_u32(0x00094290, 0xFFFFFFFE)
        steps[0] = 100
        self.assertEqual(mem.read_u32(0x00094290), 0xFFFFFFFE)

        # Start CMTW0 (CMWSTR.bit0 = 1).
        mem.write_u16(0x00094280, 0x0001)
        # Advance 24 cycles = 3 ticks -> 0xFFFFFFFE + 3 = 1 (mod 2^32).
        steps[0] += 24 // CYCLES_PER_STEP
        self.assertEqual(mem.read_u32(0x00094290), 1)
        # Verify CMWCOR is readable/writable.
        mem.write_u32(0x00094294, 0x12345678)
        self.assertEqual(mem.read_u32(0x00094294), 0x12345678)


class GpioTests(unittest.TestCase):
    def test_big_endian_multi_byte_access(self) -> None:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        gpio = GpioController()
        gpio.install(mem)

        # 2-byte big-endian write to PDR[PORT0..PORT1] (0x8C000..0x8C001).
        mem.write_u16(GPIO_BASE + 0x00 + PORT0, 0xA53C)
        self.assertEqual(mem.read_u8(GPIO_BASE + 0x00 + PORT0), 0xA5)
        self.assertEqual(mem.read_u8(GPIO_BASE + 0x00 + PORT1), 0x3C)
        self.assertEqual(mem.read_u16(GPIO_BASE + 0x00 + PORT0), 0xA53C)

        # 4-byte big-endian write to PODR[0..3] (0x8C020..0x8C023).
        mem.write_u32(GPIO_BASE + 0x20, 0x11223344)
        self.assertEqual(mem.read_u32(GPIO_BASE + 0x20), 0x11223344)
        self.assertEqual(mem.read_u8(GPIO_BASE + 0x20 + PORT2), 0x33)

        # ODR (0x8C080) and PCR (0x8C0C0) round-trip; PIDR (0x8C040) is read-only.
        mem.write_u16(GPIO_BASE + 0x80, 0x55AA)
        self.assertEqual(mem.read_u16(GPIO_BASE + 0x80), 0x55AA)
        mem.write_u8(GPIO_BASE + 0xC0 + PORT0, 0xFF)
        self.assertEqual(mem.read_u8(GPIO_BASE + 0xC0 + PORT0), 0xFF)
        before_pidr = mem.read_u8(GPIO_BASE + 0x40 + PORT0)
        mem.write_u8(GPIO_BASE + 0x40 + PORT0, before_pidr ^ 0xFF)
        self.assertEqual(mem.read_u8(GPIO_BASE + 0x40 + PORT0), before_pidr)

    def test_pin_resolution_priority_and_open_drain(self) -> None:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        gpio = GpioController()
        gpio.install(mem)

        # Default floating input -> 0.
        self.assertEqual(gpio.read_pin(PORT6, 2), 0)

        # Default board pull-up -> 1.
        gpio.set_default_pull(PORT6, 1 << 2, True)
        self.assertEqual(gpio.read_pin(PORT6, 2), 1)
        gpio.set_default_pull(PORT6, 1 << 2, False)
        self.assertEqual(gpio.read_pin(PORT6, 2), 0)

        # Internal PCR pull-up -> 1.
        mem.write_u8(GPIO_BASE + 0xC0 + PORT6, 1 << 2)
        self.assertEqual(gpio.read_pin(PORT6, 2), 1)

        # External input overrides pull-up.
        gpio.set_external_input(PORT6, 2, 0)
        self.assertEqual(gpio.read_pin(PORT6, 2), 0)
        gpio.set_external_input(PORT6, 2, 1)
        self.assertEqual(gpio.read_pin(PORT6, 2), 1)

        # MCU push-pull output overrides external input.
        mem.write_u8(GPIO_BASE + 0x00 + PORT6, 1 << 2)  # PDR=output
        mem.write_u8(GPIO_BASE + 0x20 + PORT6, 0x00)    # PODR=0
        self.assertEqual(gpio.read_pin(PORT6, 2), 0)
        mem.write_u8(GPIO_BASE + 0x20 + PORT6, 1 << 2)  # PODR=1
        self.assertEqual(gpio.read_pin(PORT6, 2), 1)

        # Open-drain (ODR0 bit 4 for pin 2): PODR=1 releases line to external/pull-up.
        mem.write_u8(GPIO_BASE + 0x80 + PORT6 * 2, 1 << (2 * 2))
        gpio.set_external_input(PORT6, 2, 0)
        self.assertEqual(gpio.read_pin(PORT6, 2), 0)  # external pulls low
        gpio.set_external_input(PORT6, 2, None)
        self.assertEqual(gpio.read_pin(PORT6, 2), 1)  # internal PCR pull-up pulls high
        mem.write_u8(GPIO_BASE + 0x20 + PORT6, 0x00)  # PODR=0 actively drives low
        self.assertEqual(gpio.read_pin(PORT6, 2), 0)

    def test_watch_pin_callbacks(self) -> None:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        gpio = GpioController()
        gpio.install(mem)

        events: list[tuple[int, int, int, int]] = []
        gpio.watch_pin(PORT6, 7, lambda p, pin, o, n: events.append((p, pin, o, n)))

        # 1. PDR direction switch (input 0 -> output with PODR=1)
        mem.write_u8(GPIO_BASE + 0x20 + PORT6, 0x80)  # PODR=1 while input (still 0)
        self.assertEqual(events, [])
        mem.write_u8(GPIO_BASE + 0x00 + PORT6, 0x80)  # PDR=output -> 0 -> 1
        self.assertEqual(events, [(PORT6, 7, 0, 1)])

        # 2. PODR write (1 -> 0)
        mem.write_u8(GPIO_BASE + 0x20 + PORT6, 0x00)
        self.assertEqual(events[-1], (PORT6, 7, 1, 0))

        # 3. Switch back to input and drive via set_external_input (0 -> 1 -> 0)
        mem.write_u8(GPIO_BASE + 0x00 + PORT6, 0x00)
        gpio.set_external_input(PORT6, 7, 1)
        self.assertEqual(events[-1], (PORT6, 7, 0, 1))
        gpio.set_external_input(PORT6, 7, 0)
        self.assertEqual(events[-1], (PORT6, 7, 1, 0))


class SystemControllerTests(unittest.TestCase):
    def test_keyed_writes_syscr0_prcr_swrr(self) -> None:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        resets: list[int] = []
        sysctrl = SystemController(on_software_reset=lambda: resets.append(1))
        sysctrl.install(mem)

        # SYSCR0: wrong key ignored, 0x5A03 updates low 2 bits.
        mem.write_u16(0x00080006, 0x0003)
        self.assertEqual(mem.read_u16(0x00080006), 0x0001)
        mem.write_u16(0x00080006, 0x5A03)
        self.assertEqual(mem.read_u16(0x00080006), 0x0003)

        # PRCR: wrong key ignored, 0xA50B updates low 4 bits.
        mem.write_u16(0x000803FE, 0x000B)
        self.assertEqual(mem.read_u16(0x000803FE), 0x0000)
        mem.write_u16(0x000803FE, 0xA50B)
        self.assertEqual(mem.read_u16(0x000803FE), 0x000B)

        # SWRR: wrong key ignored, 0xA501 increments software_resets and fires callback.
        mem.write_u16(0x000800C2, 0xA500)
        self.assertEqual(sysctrl.software_resets, 0)
        self.assertEqual(resets, [])
        mem.write_u16(0x000800C2, 0xA501)
        self.assertEqual(sysctrl.software_resets, 1)
        self.assertEqual(resets, [1])

    def test_oscovfsr_tracks_mosccr_and_pllcr2(self) -> None:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        sysctrl = SystemController()
        sysctrl.install(mem)

        # Initially MOSCCR=1 (stopped) and PLLCR2=1 (stopped) -> bits 0 and 2 are 0.
        self.assertEqual(mem.read_u8(0x0008003C) & 0x05, 0x00)

        # Enable main clock (MOSCCR=0) -> OSCOVFSR bit 0 becomes 1.
        mem.write_u8(0x00080032, 0x00)
        self.assertEqual(mem.read_u8(0x0008003C) & 0x05, 0x01)

        # Enable PLL (PLLCR2=0) -> OSCOVFSR bit 2 becomes 1.
        mem.write_u8(0x0008002A, 0x00)
        self.assertEqual(mem.read_u8(0x0008003C) & 0x05, 0x05)

        # Stop MOSCCR -> bit 0 clears while bit 2 stays 1.
        mem.write_u8(0x00080032, 0x01)
        self.assertEqual(mem.read_u8(0x0008003C) & 0x05, 0x04)


class SubCpuHandshakeFixture:
    """Test-only fixture for the 3-wire Sub-CPU handshake on PORT6/PORTG."""

    def __init__(self, session: EmuSession, *, ack_on_req: bool) -> None:
        self.session = session
        self.ack_on_req = ack_on_req
        self.req_edges: list[tuple[int, int, int]] = []
        self.clk_edges: list[tuple[int, int, int]] = []
        self.data_edges: list[tuple[int, int, int]] = []

        session.gpio.watch_pin(PORT6, 7, self._on_req)
        session.gpio.watch_pin(PORT6, 4, self._on_clk)
        session.gpio.watch_pin(PORT6, 6, self._on_data)

    def _on_req(self, _port: int, _pin: int, old: int, new: int) -> None:
        self.req_edges.append((self.session.cpu.steps, old, new))
        if self.ack_on_req:
            if old == 1 and new == 0:
                self.session.gpio.set_external_input(PORTG, 1, 0)
            elif old == 0 and new == 1:
                self.session.gpio.set_external_input(PORTG, 1, 1)

    def _on_clk(self, _port: int, _pin: int, old: int, new: int) -> None:
        self.clk_edges.append((self.session.cpu.steps, old, new))

    def _on_data(self, _port: int, _pin: int, old: int, new: int) -> None:
        self.data_edges.append((self.session.cpu.steps, old, new))


@unittest.skipUnless(
    (BUILD_DIR / "122" / "component1.bin").exists(),
    "build/tests/fixtures/122/component1.bin not available",
)
class SubCpuHandshakeExitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rom = (BUILD_DIR / "122" / "component1.bin").read_bytes()
        ext_path = BUILD_DIR / "122" / "component4.bin"
        cls.ext = ext_path.read_bytes() if ext_path.exists() else b""

    def _run_until_handshake_returns(
        self,
        *,
        ack_on_req: bool,
        max_chunks: int = 50,
    ) -> tuple[EmuSession, SubCpuHandshakeFixture, dict[str, int]]:
        session = EmuSession(self.rom, self.ext)
        assert session.subcpu is not None
        session.subcpu.connected = False
        fixture = SubCpuHandshakeFixture(session, ack_on_req=ack_on_req)
        result: dict[str, int] = {}

        def _on_enter(cpu: RxCpu, mem: MemoryBus) -> bool:
            ret_addr = mem.read_u32(cpu.r[0])
            result["entered_steps"] = cpu.steps

            def _on_return(c2: RxCpu, _m2: MemoryBus) -> bool:
                result["returned_steps"] = c2.steps
                result["r1"] = c2.r[1]
                result["ir138"] = session.icu.ir[138]
                result["req_pin"] = session.gpio.read_pin(PORT6, 7)
                c2.breakpoints.add(ret_addr)
                return False

            session.hooks.register(ret_addr, _on_return)
            return False

        session.hooks.register(0xFFE96DFF, _on_enter)
        for _ in range(max_chunks):
            session._run_steps(100_000)
            if "returned_steps" in result:
                break
        return session, fixture, result

    def test_a_no_ack_timeout(self) -> None:
        _session, _fixture, result = self._run_until_handshake_returns(ack_on_req=False)
        self.assertIn("returned_steps", result, "0xFFE96DFF did not return within budget")
        self.assertEqual(result["ir138"], 1, "TPU2 timeout should latch ICU.IR[138]")
        self.assertEqual(result["r1"], 1, "0xFFE96DFF should return timeout status R1=1")
        self.assertEqual(result["req_pin"], 1, "REQ (PORT6.bit7) should be deasserted high")

    def test_b_timely_ack_enters_bitbang_tx(self) -> None:
        _session, fixture, result = self._run_until_handshake_returns(ack_on_req=True)
        self.assertIn("returned_steps", result, "0xFFE96DFF did not return within budget")
        self.assertEqual(result["ir138"], 0, "Timely ACK must leave no residual TPU2 timeout")
        self.assertGreater(len(fixture.clk_edges), 0, "Expected PORT6.bit4 CLK toggles")
        self.assertGreater(len(fixture.data_edges), 0, "Expected PORT6.bit6 DATA toggles")


class MultiVersionHardwareBootTests(unittest.TestCase):
    def test_cold_boot_passes_oscovfsr_all_available_versions(self) -> None:
        tested = 0
        for ver in (122, 123, 125, 126, 127):
            rom_path = BUILD_DIR / str(ver) / "component1.bin"
            if not rom_path.exists():
                continue
            ext_path = BUILD_DIR / str(ver) / "component4.bin"
            rom = rom_path.read_bytes()
            ext = ext_path.read_bytes() if ext_path.exists() else b""
            with self.subTest(version=ver):
                session = EmuSession(rom, ext, legacy_hle=False)
                self.assertNotIn(0x0008003C, session.mem.unimplemented_mmio)
                self.assertNotIn(0x0008C050, session.mem.unimplemented_mmio)
                self.assertGreater(session.cpu.steps, 0)
            tested += 1
        if tested == 0:
            self.skipTest("No firmware build images available under build/tests/fixtures/")


if __name__ == "__main__":
    unittest.main()
