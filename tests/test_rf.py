"""Tests for RadioEnvironment synthetic RF signal simulation via Sub-CPU PLL bus."""

from __future__ import annotations

import struct
import unittest

from emu.hardware.board.rf import SUBCPU_PLL_OFFSET, RadioEnvironment, Signal
from emu.hardware.board.subcpu import SubCpuDevice, encode_frame
from emu.hardware.onchip.adc import S12AdController
from emu.hardware.onchip.gpio import PORTC, GpioController
from emu.runtime.models import ID50_MODEL, ID52_MODEL
from emu.runtime.monitor import configure


class _FakeSession:
    def __init__(self, *, model=ID52_MODEL, with_subcpu: bool | None = None) -> None:
        self.ticks = 0
        self.model = model
        self.adc = S12AdController()
        self.gpio = GpioController()
        self.gpio.set_default_pull(PORTC, 0b11, high=True)
        has_sub = model.has_subcpu if with_subcpu is None else with_subcpu
        self.subcpu = SubCpuDevice() if has_sub else None
        if self.subcpu is not None:
            self.subcpu.install(self.gpio)
        self.rf = RadioEnvironment()
        self.rf.connect(self)

    def send_subcpu_tx(self, offset: int, payload: bytes) -> None:
        assert self.subcpu is not None
        self.subcpu._process_tx_frame(encode_frame(offset, payload))


class RadioEnvironmentTest(unittest.TestCase):
    def test_signal_validation(self) -> None:
        sig = Signal(frequency_hz=146_010_000, bandwidth_hz=12_500, strength=55)
        self.assertTrue(sig.enabled)

        for bad in (
            dict(frequency_hz=0, bandwidth_hz=1000, strength=10),
            dict(frequency_hz=146_010_000, bandwidth_hz=0, strength=10),
            dict(frequency_hz=146_010_000, bandwidth_hz=1000, strength=-1),
            dict(frequency_hz=146_010_000, bandwidth_hz=1000, strength=101),
            dict(frequency_hz=146_010_000, bandwidth_hz=1000, strength=10, enabled=1),
            dict(frequency_hz=True, bandwidth_hz=1000, strength=10),
        ):
            with self.assertRaises(ValueError):
                Signal(**bad)

    def test_unsupported_model_or_missing_subcpu(self) -> None:
        for session in (
            _FakeSession(model=ID50_MODEL),
            _FakeSession(model=ID52_MODEL, with_subcpu=False),
        ):
            self.assertFalse(session.rf.supported)
            self.assertIsNone(session.rf.state()["source"])
            with self.assertRaises(ValueError):
                session.rf.configure([{"frequency_hz": 146_010_000, "bandwidth_hz": 12_500, "strength": 50}])
            # Clearing with an empty list is allowed even when unsupported.
            session.rf.configure([])
            self.assertEqual(session.rf.signals, [])

    def test_bandwidth_overlap_strength_incremental_write_and_powerdown(self) -> None:
        session = _FakeSession()
        self.assertTrue(session.rf.supported)
        self.assertEqual(session.rf.state()["source"], "Sub-CPU · LMX2571")
        default_a = session.adc.get_channel(0, 6)
        default_b = session.adc.get_channel(0, 7)

        configure(session, {
            "type": "rf",
            "signals": [
                {"frequency_hz": 146_010_000, "bandwidth_hz": 10_000, "strength": 50, "enabled": True},
                {"frequency_hz": 146_012_000, "bandwidth_hz": 6_000, "strength": 100, "enabled": True},
                {"frequency_hz": 146_010_000, "bandwidth_hz": 50_000, "strength": 90, "enabled": False},
                {"frequency_hz": 440_000_000, "bandwidth_hz": 12_500, "strength": 75, "enabled": True},
            ],
        })

        def tune(band: int, hz: int) -> None:
            session.send_subcpu_tx(SUBCPU_PLL_OFFSET + band * 4, struct.pack(">I", hz))
            session.ticks += 60
            session.rf.tick(session.ticks)

        # Exact boundary of 146.010 MHz ± 5 kHz -> strength 50 -> 241 + 49*87//99 = 284, ANOISE=0 (open)
        tune(0, 146_005_000)
        self.assertEqual(session.adc.get_channel(0, 6), 284)
        self.assertEqual(session.gpio.read_pin(PORTC, 0), 0)

        # Incremental low-2-byte write (matches real firmware DIAL step frame) -> 146.004999 MHz -> outside BW
        low2 = struct.pack(">I", 146_004_999)[2:]
        session.send_subcpu_tx(SUBCPU_PLL_OFFSET + 2, low2)
        self.assertEqual(session.rf.tuned[0], 146_004_999)
        self.assertEqual(session.adc.get_channel(0, 6), 0)
        self.assertEqual(session.gpio.read_pin(PORTC, 0), 1)

        # Overlapping enabled signals: max(50, 100) = 100 -> 328 (full scope + full S-meter), ANOISE=0
        tune(0, 146_012_000)
        self.assertEqual(session.adc.get_channel(0, 6), 328)
        self.assertEqual(session.gpio.read_pin(PORTC, 0), 0)

        # Independent B band (AN007): strength 75 -> 241 + 74*87//99 = 306, BNOISE=0
        tune(1, 440_000_000)
        self.assertEqual(session.adc.get_channel(0, 7), 306)
        self.assertEqual(session.gpio.read_pin(PORTC, 1), 0)
        self.assertEqual(session.rf.state()["tuned_hz"], [146_012_000, 440_000_000])

        # Single-Band idle powers down Band B PLL (offset 21 = 0x02) -> Band B reports 0 Hz and closes squelch
        session.send_subcpu_tx(21, b"\x02")
        self.assertEqual(session.rf.tuned, [146_012_000, 0])
        self.assertEqual(session.adc.get_channel(0, 7), 0)
        self.assertEqual(session.gpio.read_pin(PORTC, 1), 1)
        # Band A remains untouched
        self.assertEqual(session.adc.get_channel(0, 6), 328)
        self.assertEqual(session.gpio.read_pin(PORTC, 0), 0)

        # Re-enabling Band B PLL (offset 21 = 0x00) restores Band B tuning from shadow register
        session.send_subcpu_tx(21, b"\x00")
        session.ticks += 60
        session.rf.tick(session.ticks)
        self.assertEqual(session.rf.tuned, [146_012_000, 440_000_000])
        self.assertEqual(session.adc.get_channel(0, 7), 306)
        self.assertEqual(session.gpio.read_pin(PORTC, 1), 0)

        # Clearing restores underlying ADC channels and releases ANOISE/BNOISE back to pull-up (1)
        configure(session, {"type": "rf", "signals": []})
        self.assertEqual(session.adc.get_channel(0, 6), default_a)
        self.assertEqual(session.adc.get_channel(0, 7), default_b)
        self.assertEqual(session.gpio.read_pin(PORTC, 0), 1)
        self.assertEqual(session.gpio.read_pin(PORTC, 1), 1)

    def test_configure_rejects_invalid_payload(self) -> None:
        session = _FakeSession()
        for bad in (None, "not-a-list", [123], [{"frequency_hz": 146_010_000}]):
            with self.assertRaises(ValueError):
                configure(session, {"type": "rf", "signals": bad})

    def test_scope_activity_and_squelch_without_polling(self):
        session = _FakeSession()
        session.rf.configure([dict(frequency_hz=146035000, bandwidth_hz=4000, strength=100)])
        session.send_subcpu_tx(8, struct.pack(">II", 146010000, 440000000))
        session.send_subcpu_tx(21, b"\x02")
        session.ticks = 500
        session.send_subcpu_tx(21, b"\x00")
        for band in (0, 1):
            for hz in (146020000, 146025000, 146030000, 146035000):
                session.ticks += 10
                session.send_subcpu_tx(8 + 4 * band, struct.pack(">I", hz))
            self.assertEqual(session.adc.get_channel(0, 6 + band), 328)
        self.assertEqual(session.gpio.read_pin(PORTC, 1), 1)
        state = session.rf.state()
        self.assertEqual(state["activity"], ["scanning", "scanning"])
        session.ticks += 150
        session.rf.tick(session.ticks)
        self.assertEqual(session.gpio.read_pin(PORTC, 1), 0)
        self.assertEqual(session.rf.state()["activity"], ["receiving", "receiving"])
        session.send_subcpu_tx(20, b"\x01\x02")
        self.assertEqual(session.rf.tuned, [146035000, 0])

    def test_per_band_adc_offsets(self) -> None:
        session = _FakeSession()
        configure(session, {
            "type": "rf",
            "signals": [
                {"frequency_hz": 120_575_000, "bandwidth_hz": 25_000, "strength": 100, "enabled": True},
                {"frequency_hz": 250_000_000, "bandwidth_hz": 25_000, "strength": 100, "enabled": True},
                {"frequency_hz": 440_000_000, "bandwidth_hz": 25_000, "strength": 100, "enabled": True},
            ],
        })

        def tune(hz: int) -> int:
            session.send_subcpu_tx(SUBCPU_PLL_OFFSET, struct.pack(">I", hz))
            return session.adc.get_channel(0, 6)

        # Airband (120.575 MHz): floor=263, full=350
        self.assertEqual(tune(120_575_000), 350)
        # Mid-band (250 MHz): floor=218, full=305
        self.assertEqual(tune(250_000_000), 305)
        # UHF (440 MHz): floor=241, full=328
        self.assertEqual(tune(440_000_000), 328)


if __name__ == "__main__":
    unittest.main()
