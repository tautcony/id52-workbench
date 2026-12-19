"""Exercise memory sweep lookup in the injected code, without the scheduler."""

import unittest
from struct import unpack_from

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from tools.analysis import memory_scope as ms
from tools.analysis.paths import FIXTURES


class MemoryScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rom = ms.patch((FIXTURES / "127/component1.bin").read_bytes())

    def setUp(self):
        self.mem = MemoryBus(self.rom, b"")
        self.cpu = RxCpu(self.mem)
        self.cpu.breakpoints.add(0x12340)

    def call(self, fn, band=0):
        self.cpu.r[0] = 0x7EFFC
        self.mem.write_u32(0x7EFFC, 0x12340)
        self.cpu.r[1] = band
        self.cpu.pc = ms.BASE + fn
        self.assertEqual(self.cpu.run(500000), "breakpoint", hex(self.cpu.pc))
        self.assertEqual(self.cpu.r[0], 0x7F000)
        return self.cpu.r[1]

    def test_linear(self):
        m = self.mem
        m.write_u8(0x3D738, 7)
        m.write_u8(0x3D73C, 0x10)
        m.write_u32(0x41A5C, 0x4B6C2)
        m.write_u16(0x4B6C6, 2)
        m.write_u16(0x45FDC, 5)
        for i in range(5):
            m.write_u16(0x3BBD4 + i * 2, i)
            m.write_u32(0x70B16B8 + 22816 + 4 * i, 145000000 + i * 5000)
        m.write_u8(0x3BBD4 + 0x1931, 0b11101)
        m.write_u8(0x70B16B8 + 0x864B, 0b01111)
        m.write_u8(ms.SCOPE + 2, 14)
        self.assertEqual(self.call(ms.FREQ), 145000000)
        m.write_u8(ms.SCOPE + 2, 16)
        self.assertEqual(self.call(ms.FREQ), 145015000)
        m.write_u8(ms.SCOPE + 2, 17)
        self.assertEqual(self.call(ms.FREQ), 0)

    def test_grouped(self):
        m = self.mem
        m.write_u8(0x3D739, 7)
        m.write_u8(0x3D71B, 1)
        m.write_u8(0x4B98F, 2)
        for i in range(100):
            m.write_u16(0x70BAE20 + 2 * i, i)
            m.write_u32(0x70AF4F8 + 4 * i, 433000000 + 12500 * i)
            m.write_u8(0x70AF4F8 + 6000 + i, 3)
        m.write_u8(0x70C0716 + 250, 0b10)
        m.write_u8(ms.SCOPE + 76 + 2, 19)
        self.assertEqual(self.call(ms.FREQ, 1), 433000000)
        m.write_u8(ms.SCOPE + 76 + 2, 21)
        self.assertEqual(self.call(ms.FREQ, 1), 433037500)
        self.assertEqual(self.call(ms.MODE, 1), 3)
        self.assertEqual(m.read_u8(ms.STATE + ms.STRIDE + 5), 41)
        self.assertEqual(m.read_bytes(ms.STATE, ms.STRIDE), bytes(ms.STRIDE))

    def test_gate(self):
        for enabled, mode in [(0, 0), (7, 0x20), (7, 0x40), (7, 0x80)]:
            self.mem.write_u8(0x3D738, enabled)
            self.mem.write_u8(0x3D73C, mode)
            self.assertEqual(self.call(ms.UPDATE), 0)

    def test_labels(self):
        (ptr,) = unpack_from(">I", self.rom, ms.ss.TABLE + 14 * 68 + 44)
        self.assertEqual(self.rom[ptr - ms.BASE :].split(b"\0", 1)[0], b"Scope Mode (VFO/CALL)")
