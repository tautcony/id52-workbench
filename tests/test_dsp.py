import unittest

from emu.hardware.board.dsp import SCI1_BASE, SCI1_RXI, DspSerial
from emu.hardware.onchip.gpio import GPIO_BASE, GpioController
from emu.hardware.onchip.icu import Icu
from emu.core.memory import MemoryBus
from emu.hardware.board.spiflash import DSP_VERSION_OFFSET_PRIMARY


class DspSerialTests(unittest.TestCase):
    def setUp(self):
        self.mem = MemoryBus(b"")
        self.gpio = GpioController()
        self.gpio.install(self.mem)
        self.icu = Icu()
        self.icu.install(self.mem)
        self.version = "3.61-000"
        rom = bytes(DSP_VERSION_OFFSET_PRIMARY) + self.version.encode("utf-16be")
        self.dsp = DspSerial(rom)
        self.dsp.install(self.mem, self.gpio, self.icu)
        self.mem.write_u8(GPIO_BASE + 2, 0x20)  # PORT2 direction
        self.mem.write_u8(GPIO_BASE + 0x22, 0x20)  # CS# high

    def transfer(self, *, expect_irq=True):
        self.mem.write_u8(SCI1_BASE + 3, 0xFF)
        self.assertEqual(self.icu.is_pending(SCI1_RXI), expect_irq)
        self.assertEqual(self.mem.read_u8(SCI1_BASE + 4) & 0x40, 0x40)
        response = self.mem.read_u8(SCI1_BASE + 5)
        self.assertFalse(self.icu.is_pending(SCI1_RXI))
        self.assertEqual(self.mem.read_u8(SCI1_BASE + 4) & 0x40, 0)
        return response

    def test_boot_frame_is_clocked_through_sci1(self):
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x43) & 0x10, 0x10)
        self.mem.write_u8(SCI1_BASE + 2, 0x70)
        self.assertEqual(self.transfer(), 0xFF)
        frame = bytearray()
        for _ in range(23):
            self.mem.write_u8(GPIO_BASE + 0x22, 0)
            frame.append(self.transfer())
            self.mem.write_u8(GPIO_BASE + 0x22, 0x20)
        self.assertEqual(frame, b"\x16\x00" + self.version.encode().ljust(20, b"\x00") + b"\xff")
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x43) & 0x10, 0)
        self.assertEqual(self.transfer(), 0xFF)

    def test_enable_and_reset(self):
        self.mem.write_u8(GPIO_BASE + 0x22, 0)
        self.mem.write_u8(SCI1_BASE + 3, 0xFF)
        self.assertEqual(self.mem.read_u8(SCI1_BASE + 4), 0x84)
        self.mem.write_u8(SCI1_BASE + 2, 0x30)
        self.assertEqual(self.transfer(expect_irq=False), 0x16)
        self.mem.write_u8(SCI1_BASE + 2, 0x70)
        self.mem.write_u8(SCI1_BASE + 3, 0xFF)
        self.assertTrue(self.icu.is_pending(SCI1_RXI))
        self.dsp.reset()
        self.assertFalse(self.icu.is_pending(SCI1_RXI))
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x43) & 0x10, 0x10)
        self.mem.write_u8(SCI1_BASE + 2, 0x70)
        self.assertEqual(self.transfer(), 0x16)
