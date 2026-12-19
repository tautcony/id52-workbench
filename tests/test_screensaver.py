"""Exercise the injected RX code independently of LCD and RTOS scheduling."""

import unittest
from struct import unpack_from

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from tools.analysis import screensaver as ss
from tools.analysis.paths import FIXTURES


class ScreenSaverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original = (FIXTURES / "127/component1.bin").read_bytes()
        cls.rom = ss.patch(cls.original)

    def setUp(self):
        self.mem = MemoryBus(self.rom, b"")
        self.cpu = RxCpu(self.mem)
        self.cpu.r[0] = 0x7F000

    def execute(self, hook, resume, budget=120):
        self.cpu.pc = ss.BASE + hook
        for _ in range(budget):
            self.cpu.step()
            if self.cpu.pc == ss.BASE + resume:
                self.assertEqual(self.cpu.r[0], 0x7F000)
                return
        self.fail(f"hook did not return: {self.cpu.pc:#x}")

    def tick(self):
        self.execute(0xA59E0, 0xA59E6)

    def test_layout(self):
        with self.assertRaises(ValueError):
            ss.patch(self.rom)
        self.assertEqual(len(self.rom), len(self.original))
        self.assertEqual(self.rom[ss.TABLE : ss.TABLE + 311 * 68], self.original[0x2AF58:0x301F4])
        self.assertEqual(unpack_from(">I", self.rom, ss.TABLE + 311 * 68)[0], 0x3D71C)
        menu = self.rom[ss.MENU : ss.MENU + 75]
        self.assertEqual(menu[:18] + menu[21:], self.original[0x26DC:0x2724])
        self.assertEqual(menu[18:21], b"\x02\x01\x37")
        for i, label in enumerate([b"OFF", b"1min", b"2min", b"5min", b"15min", b"30min", b"60min"] * 2):
            pos = unpack_from(">I", self.rom, ss.OPTIONS + 4 * i)[0] - ss.BASE
            self.assertEqual(self.rom[pos : pos + len(label) + 1], label + b"\0")

    def test_model_and_theme_frames(self):
        self.mem.write_u8(ss.ACTIVE, 1)
        self.mem.write_u8(ss.SEED, 1)
        self.mem.write_u8(0x374FE, 15)
        for theme in (0, 1):
            self.mem.write_u8(ss.THEME, theme)
            table = ss.LOGOS + 32 * theme
            self.assertEqual(self.rom[table + 8 : table + 16], self.rom[table + 24 : table + 32])
            for variant, slot in enumerate((2, 0, 2, 2, 0, 2, 0, 1)):
                with self.subTest(theme=theme, variant=variant):
                    self.mem.write_u8(ss.MODEL, variant << 4)
                    self.mem.write_u8(ss.STATE + 8, 0)
                    self.execute(0x12B732, 0x12B91B, 100000)
                    width, height, addr = unpack_from(">HHI", self.rom, table + 8 * slot)
                    self.assertEqual((width, height), ((193, 221, 225)[slot], 21))
                    x = (74, 8, 23)[slot]
                    expected = bytearray([0 if theme else 255]) * 179200
                    for row in range(height):
                        src = addr - ss.BASE + row * width * 2
                        dst = ((60 + row) * 320 + x) * 2
                        expected[dst : dst + width * 2] = self.rom[src : src + width * 2]
                    self.assertEqual(self.mem.read_bytes(0xB8DC, 179200), bytes(expected))

    def test_thresholds_and_wake(self):
        for index, ticks in enumerate([300, 600, 1500, 4500, 9000, 18000], 1):
            self.mem.write_u8(ss.SETTING, index)
            self.mem.write_u16(ss.IDLE, ticks - 2)
            self.tick()
            self.assertEqual(self.mem.read_u8(ss.ACTIVE), 0)
            self.mem.write_u8(0x47991, 1)
            self.tick()
            self.assertEqual(self.mem.read_u8(ss.PENDING), 1)
            self.assertEqual(self.mem.read_u8(ss.ACTIVE), 0)
            self.mem.write_u8(0x47991, 0)
            self.tick()
            self.assertEqual(self.mem.read_u8(ss.ACTIVE), 1)
            self.assertEqual(self.mem.read_u8(ss.SEED), index)
            self.assertEqual(self.mem.read_u16(ss.SHIFT), 0)
            self.execute(0xFDCDA, 0xFDCE0)
            self.assertEqual(self.mem.read_bytes(ss.IDLE, 6), bytes(6))

    def test_shift_and_suppression(self):
        self.mem.write_u8(ss.SETTING, 1)
        self.mem.write_u8(ss.ACTIVE, 1)
        self.mem.write_u8(ss.SEED, 255)
        for _ in range(249):
            self.tick()
        self.assertEqual(self.mem.read_u8(ss.SEED), 255)
        self.tick()
        self.assertEqual(self.mem.read_u8(ss.SEED), 0)
        for setting, ptt, menu in [(0, 0, 0), (7, 0, 0), (255, 0, 0), (1, 128, 0), (1, 0, 1)]:
            self.mem.write_u8(ss.ACTIVE, 1)
            self.mem.write_u8(ss.SETTING, setting)
            self.mem.write_u8(0x47665, ptt)
            self.mem.write_u16(0x3D932, menu)
            self.tick()
            self.assertEqual(self.mem.read_bytes(ss.IDLE, 6), bytes(6))
