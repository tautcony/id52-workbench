import unittest

from emu.core.memory import MemoryBus
from emu.hardware.board.dsp import DSP_VERSION_OFFSET_PRIMARY, SCI1_BASE, SCI1_RXI
from emu.hardware.board.dsp_id50 import (
    ID50_DSP_BOOTLOADER_OFFSET,
    ID50_DSP_BOOTLOADER_VERSION,
    ID50_PROTOCOL_RESPONSES,
    ID50_SPEECH_CMD,
    ID50_SPEECH_TAIL_MS,
    ID50_STATUS_CMD,
    ID50_STATUS_SPEECH_BUSY,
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

    def test_legacy_snapshot_restore(self):
        self.mem.write_u8(SCI1_BASE + 2, 0x70)
        self.mem.write_u8(GPIO_BASE + 0x22, 0)
        for _ in range(5):
            self.transfer()
        self.assertEqual(self.dsp._position, 5)
        legacy = {
            "registers": bytes(self.dsp._registers).hex(),
            "position": 5,
        }
        self.dsp.reset()
        self.dsp.restore(legacy)
        self.assertEqual(self.dsp._position, 5)
        self.assertEqual(self.mem.read_u8(GPIO_BASE + 0x43) & 0x10, 0x10)
        self.assertEqual(self.transfer(), self.dsp._boot_frame[5])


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
        self.mem.write_u8(GPIO_BASE + 2, 0x20)  # PORT2.5 CS# output
        self.mem.write_u8(GPIO_BASE + 0x22, 0x20)  # CS# high

    def enable(self):
        self.mem.write_u8(SCI1_BASE + 2, 0x70)

    def req_pin(self):
        return (self.mem.read_u8(GPIO_BASE + 0x43) >> 4) & 1

    def portj_pidr(self):
        return self.mem.read_u8(GPIO_BASE + 0x52)

    def transfer(self, byte=0xFF, *, cs_low=True):
        self.mem.write_u8(GPIO_BASE + 0x22, 0x00 if cs_low else 0x20)
        self.mem.write_u8(SCI1_BASE + 3, byte)
        self.assertEqual(self.mem.read_u8(SCI1_BASE + 4) & 0x40, 0x40)
        self.assertTrue(self.icu.is_pending(SCI1_RXI))
        response = self.mem.read_u8(SCI1_BASE + 5)
        self.assertFalse(self.icu.is_pending(SCI1_RXI))
        self.mem.write_u8(GPIO_BASE + 0x22, 0x20)
        return response

    def drain_boot(self):
        self.enable()
        out = bytearray()
        while self.req_pin():
            out.append(self.transfer())
        return bytes(out)

    def send_frame(self, command, payload=b""):
        frame = bytes((len(payload) + 2, command)) + payload + b"\xff"
        rx = bytearray()
        for byte in frame:
            rx.append(self.transfer(byte))
        return bytes(rx)

    def read_frame(self):
        self.assertEqual(self.req_pin(), 1)
        first = self.transfer()
        out = bytearray((first,))
        while len(out) < first + 1:
            out.append(self.transfer())
        return bytes(out)

    def test_boot_frame_and_ready_pins(self):
        self.assertEqual(self.req_pin(), 1)
        self.assertEqual(self.portj_pidr() & 0x28, 0)
        self.enable()
        # Clocking while CS# is high returns idle 0xFF without consuming queue.
        self.assertEqual(self.transfer(cs_low=False), 0xFF)
        self.assertEqual(self.req_pin(), 1)
        frame = self.drain_boot()
        expected = b"\x16\x00" + self.version.encode().ljust(20, b"\x00") + b"\xff"
        self.assertEqual(frame, expected)
        self.assertEqual(self.req_pin(), 0)
        self.assertEqual(self.portj_pidr() & 0x28, 0x28)
        diagnostics = self.dsp.diagnostics()
        self.assertTrue(diagnostics["valid"])
        self.assertEqual(diagnostics["version"], self.version)
        self.assertTrue(diagnostics["ready"])
        self.assertEqual(diagnostics["pending"], 0)

    def test_request_response_frames(self):
        self.drain_boot()
        for request, (response, payload_length) in ID50_PROTOCOL_RESPONSES.items():
            rx = self.send_frame(request, b"\x00" * 2)
            self.assertEqual(rx, b"\xff" * len(rx))
            frame = self.read_frame()
            self.assertEqual(frame[0], payload_length + 2)
            self.assertEqual(frame[1], response)
            self.assertEqual(len(frame), frame[0] + 1)
            self.assertEqual(frame[-1], 0xFF)
            self.assertEqual(frame[2:-1], bytes(payload_length))
            self.assertEqual(self.req_pin(), 0)
        diagnostics = self.dsp.diagnostics()
        self.assertEqual(diagnostics["requests"], len(ID50_PROTOCOL_RESPONSES))
        self.assertEqual(diagnostics["responses"], len(ID50_PROTOCOL_RESPONSES))

    def test_speech_frames_report_busy_and_idle_via_status(self):
        self.drain_boot()
        # First 0x12 vocoder frame transitions DSP to playing and queues 0x02 (00 40).
        self.send_frame(ID50_SPEECH_CMD, b"\x11\x22\x33\x44\x55\x66")
        self.assertEqual(
            self.read_frame(),
            bytes((4, ID50_STATUS_CMD, 0x00, ID50_STATUS_SPEECH_BUSY, 0xFF)),
        )
        self.assertEqual(self.req_pin(), 0)
        diag = self.dsp.diagnostics()
        self.assertTrue(diag["speech_playing"])
        self.assertEqual(diag["speech_words"], 1)
        self.assertEqual(diag["speech_frames"], 1)

        # Subsequent 0x12 frames extend the tail without duplicating busy status.
        self.send_frame(ID50_SPEECH_CMD, b"\xaa\xbb\xcc\xdd\xee\xff")
        self.assertEqual(self.req_pin(), 0)
        self.assertEqual(self.dsp.diagnostics()["speech_frames"], 2)
        self.assertEqual(self.dsp.diagnostics()["speech_words"], 1)

        # 0x01 status poll while playing preserves the speech-busy bit.
        self.send_frame(0x01, b"\x00\x00\xc0\x06\x80\x11")
        self.assertEqual(
            self.read_frame(),
            bytes((4, ID50_STATUS_CMD, 0x00, ID50_STATUS_SPEECH_BUSY, 0xFF)),
        )

        # Advancing just short of tail expiry keeps playback active.
        self.dsp.tick(ID50_SPEECH_TAIL_MS - 1)
        self.assertTrue(self.dsp.diagnostics()["speech_playing"])
        self.assertEqual(self.req_pin(), 0)

        # Tail expiry clears playback and raises PORT3.4 with 0x02 (00 00).
        self.dsp.tick(1)
        self.assertFalse(self.dsp.diagnostics()["speech_playing"])
        self.assertEqual(
            self.read_frame(),
            bytes((4, ID50_STATUS_CMD, 0x00, 0x00, 0xFF)),
        )
        self.assertEqual(self.req_pin(), 0)

        # Starting a second word increments speech_words and re-asserts busy.
        self.send_frame(ID50_SPEECH_CMD, b"\x01\x02\x03\x04\x05\x06")
        self.assertEqual(
            self.read_frame(),
            bytes((4, ID50_STATUS_CMD, 0x00, ID50_STATUS_SPEECH_BUSY, 0xFF)),
        )
        self.assertEqual(self.dsp.diagnostics()["speech_words"], 2)
        self.assertEqual(self.dsp.diagnostics()["speech_frames"], 3)

    def test_boot_request_is_not_duplicated(self):
        self.drain_boot()
        rx = self.send_frame(0x00, b"\x01")
        self.assertEqual(rx, b"\xff" * len(rx))
        self.assertEqual(self.req_pin(), 0)
        self.assertEqual(self.dsp.diagnostics()["responses"], 0)

    def test_unknown_request_has_no_response(self):
        self.drain_boot()
        rx = self.send_frame(0x30, b"\x00")
        self.assertEqual(rx, b"\xff" * len(rx))
        self.dsp.tick(10)
        self.assertEqual(self.req_pin(), 0)
        diagnostics = self.dsp.diagnostics()
        self.assertEqual(diagnostics["responses"], 0)
        self.assertEqual(diagnostics["last_command"], 0x30)

    def test_reset_restores_boot_state(self):
        self.drain_boot()
        self.send_frame(ID50_SPEECH_CMD, b"\x00" * 6)
        self.assertEqual(self.portj_pidr() & 0x28, 0x28)
        self.dsp.reset()
        self.assertEqual(self.req_pin(), 1)
        self.assertEqual(self.portj_pidr() & 0x28, 0)
        self.assertFalse(self.dsp.diagnostics()["speech_playing"])
        self.assertEqual(self.dsp.diagnostics()["speech_frames"], 0)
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

    def test_snapshot_round_trip_and_legacy_restore(self):
        self.drain_boot()
        self.send_frame(ID50_SPEECH_CMD, b"\x01\x02\x03\x04\x05\x06")
        before = self.dsp.snapshot()
        self.dsp._parse.append(0x08)
        self.dsp._frame_length = 8
        self.dsp._requests = 99
        self.dsp._speech_playing = False
        self.dsp.restore(before)
        self.assertEqual(self.dsp.snapshot(), before)
        self.assertEqual(self.req_pin(), 1)
        self.assertEqual(self.portj_pidr() & 0x28, 0x28)

        # Older snapshots without speech fields still restore ready pins cleanly.
        legacy = {
            k: v for k, v in before.items()
            if not k.startswith("speech_")
        }
        self.dsp.reset()
        self.dsp.restore(legacy)
        self.assertFalse(self.dsp.diagnostics()["speech_playing"])
        self.assertEqual(self.portj_pidr() & 0x28, 0x28)
