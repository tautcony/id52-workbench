import unittest

from emu.core.memory import MemoryBus
from emu.hardware.board.dsp import DSP_VERSION_OFFSET_PRIMARY, SCI1_BASE, SCI1_RXI
from emu.hardware.board.dsp_id50 import (
    ID50_DSP_BOOTLOADER_OFFSET,
    ID50_DSP_BOOTLOADER_VERSION,
    ID50_PROTOCOL_RESPONSES,
    DspProtocol,
    seed_id50_flash,
)
from emu.hardware.board.dsp_id52 import DspSerial
from emu.hardware.onchip.gpio import GPIO_BASE, GpioController
from emu.hardware.onchip.icu import Icu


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


class DspProtocolTests(unittest.TestCase):
    def setUp(self):
        self.mem = MemoryBus(b"")
        self.gpio = GpioController()
        self.gpio.install(self.mem)
        self.icu = Icu()
        self.icu.install(self.mem)
        self.version = "3.01-000"
        rom = bytearray(0x30000)
        rom[0x10020:0x10030] = self.version.encode("utf-16be")
        rom[0x2FFEE:0x2FFFE] = self.version.encode("utf-16be")
        self.dsp = DspProtocol(bytes(rom), expected_size=0x30000, backup_offset=0x2FFEE)
        self.dsp.install(self.mem, self.gpio, self.icu)

    def enable(self):
        self.mem.write_u8(SCI1_BASE + 2, 0x70)

    def read_rx(self):
        if self.mem.read_u8(SCI1_BASE + 4) & 0x40:
            return self.mem.read_u8(SCI1_BASE + 5)
        return None

    def drain_boot(self):
        self.enable()
        out = bytearray()
        for _ in range(100):
            self.dsp.tick()
            byte = self.read_rx()
            if byte is not None:
                out.append(byte)
            if len(out) == len(self.dsp._boot_frame):
                break
        return out

    def exchange(self, command, request_payload=b""):
        frame = bytes((len(request_payload) + 2, command)) + request_payload + b"\xff"
        for index, byte in enumerate(frame):
            self.mem.write_u8(SCI1_BASE + 3, byte)
            if index < len(frame) - 1:
                self.assertEqual(self.mem.read_u8(SCI1_BASE + 4) & 0x40, 0x40)
                self.assertEqual(self.mem.read_u8(SCI1_BASE + 5), 0xFF)
        self.assertEqual(self.mem.read_u8(SCI1_BASE + 4) & 0x40, 0x40)
        first = self.mem.read_u8(SCI1_BASE + 5)
        if first == 0xFF:
            return b"\xff"
        out = bytearray((first,))
        while len(out) < out[0] + 1:
            self.dsp.tick()
            byte = self.read_rx()
            if byte is not None:
                out.append(byte)
        return bytes(out)

    def test_boot_frame_and_ready_pin(self):
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x43) & 0x10, 0x10)
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x52) & 0x20, 0)
        frame = self.drain_boot()
        expected = b"\x16\x00" + self.version.encode().ljust(20, b"\x00") + b"\xff"
        self.assertEqual(frame, expected)
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x43) & 0x10, 0)
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x52) & 0x20, 0x20)
        diagnostics = self.dsp.diagnostics()
        self.assertTrue(diagnostics["valid"])
        self.assertEqual(diagnostics["version"], self.version)
        self.assertTrue(diagnostics["ready"])
        self.assertEqual(diagnostics["pending"], 0)

    def test_request_response_frames(self):
        self.drain_boot()
        for request, (response, payload_length) in ID50_PROTOCOL_RESPONSES.items():
            frame = self.exchange(request, b"\x00" * 2)
            self.assertEqual(frame[0], payload_length + 2)
            self.assertEqual(frame[1], response)
            self.assertEqual(len(frame), frame[0] + 1)
            self.assertEqual(frame[-1], 0xFF)
            self.assertEqual(frame[2:-1], bytes(payload_length))
        diagnostics = self.dsp.diagnostics()
        self.assertEqual(diagnostics["requests"], len(ID50_PROTOCOL_RESPONSES))
        self.assertEqual(diagnostics["responses"], len(ID50_PROTOCOL_RESPONSES))

    def test_boot_request_is_not_duplicated(self):
        self.drain_boot()
        frame = self.exchange(0x00, b"\x01")
        self.assertEqual(frame, b"\xff")
        self.assertEqual(self.dsp.diagnostics()["responses"], 0)

    def test_unknown_request_has_no_response(self):
        self.drain_boot()
        frame = self.exchange(0x30, b"\x00")
        self.assertEqual(frame, b"\xff")
        self.dsp.tick()
        self.assertIsNone(self.read_rx())
        diagnostics = self.dsp.diagnostics()
        self.assertEqual(diagnostics["responses"], 0)
        self.assertEqual(diagnostics["last_command"], 0x30)

    def test_reset_restores_boot_state(self):
        self.drain_boot()
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x43) & 0x10, 0)
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x52) & 0x20, 0x20)
        self.dsp.reset()
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x43) & 0x10, 0x10)
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x52) & 0x20, 0)
        self.assertEqual(self.drain_boot(), self.dsp._boot_frame)

    def test_flash_bootloader_marker(self):
        data = bytearray(b"\xff" * 0x80000)
        seed_id50_flash(data)
        expected = ID50_DSP_BOOTLOADER_VERSION.encode("utf-16be").ljust(16, b"\x00")
        start = ID50_DSP_BOOTLOADER_OFFSET
        self.assertEqual(data[start:start + 16], expected)
        custom = bytearray(b"\x00" * 0x80000)
        custom[start:start + 16] = b"custom-marker!!!"
        seed_id50_flash(custom)
        self.assertEqual(custom[start:start + 16], b"custom-marker!!!")

    def test_snapshot_round_trip(self):
        self.drain_boot()
        before = self.dsp.snapshot()
        self.dsp._parse.append(0x08)
        self.dsp._frame_length = 8
        self.dsp._requests = 99
        self.dsp.restore(before)
        self.assertEqual(self.dsp.snapshot(), before)
