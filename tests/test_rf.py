"""Tests for RadioEnvironment synthetic RF signal simulation and ADC RSSI overrides."""

from __future__ import annotations

import types
import unittest

from emu.core.hooks import HookManager
from emu.hardware.board.rf import DISPATCH, SIGNATURE, RadioEnvironment, Signal
from emu.hardware.onchip.adc import S12AdController
from emu.runtime.models import ID50_MODEL, ID52_MODEL
from emu.runtime.monitor import configure


class _FakeSession:
    def __init__(self, *, model=ID52_MODEL, signature=SIGNATURE) -> None:
        self.model = model
        self.adc = S12AdController()
        self.hooks = HookManager()
        rom_base = 0xFFE00000
        code = bytearray(0x200000)
        offset = DISPATCH - rom_base
        code[offset:offset + len(signature)] = signature
        self.mem = types.SimpleNamespace(ROM_BASE=rom_base, code=bytes(code))
        self.rf = RadioEnvironment()
        self.rf.connect(self)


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

    def test_unsupported_model_or_signature(self) -> None:
        for session in (
            _FakeSession(model=ID50_MODEL),
            _FakeSession(signature=b"\x00" * len(SIGNATURE)),
        ):
            self.assertFalse(session.rf.supported)
            with self.assertRaises(ValueError):
                session.rf.configure([{"frequency_hz": 146_010_000, "bandwidth_hz": 12_500, "strength": 50}])
            # Clearing with an empty list is allowed even when unsupported.
            session.rf.configure([])
            self.assertEqual(session.rf.signals, [])

    def test_bandwidth_overlap_strength_and_clear(self) -> None:
        session = _FakeSession()
        self.assertTrue(session.rf.supported)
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
            cpu = types.SimpleNamespace(r=[0] * 16)
            cpu.r[8] = band
            cpu.r[9] = hz
            self.assertFalse(session.hooks.dispatch(DISPATCH, cpu, session.mem))

        # Exact boundary of 146.010 MHz ± 5 kHz -> strength 50 -> 241 + 49*84//99 = 282
        tune(0, 146_005_000)
        self.assertEqual(session.adc.get_channel(0, 6), 282)

        # Outside 146.010 ± 5 kHz and disabled 50 kHz signal ignored -> 0
        tune(0, 146_004_999)
        self.assertEqual(session.adc.get_channel(0, 6), 0)

        # Overlapping enabled signals: max(50, 100) = 100 -> 325 (full 8 segments)
        tune(0, 146_012_000)
        self.assertEqual(session.adc.get_channel(0, 6), 325)

        # Independent B band (AN007): strength 75 -> 241 + 74*84//99 = 303
        tune(1, 440_000_000)
        self.assertEqual(session.adc.get_channel(0, 7), 303)
        self.assertEqual(session.rf.state()["tuned_hz"], [146_012_000, 440_000_000])

        # Clearing restores underlying ADC channels
        configure(session, {"type": "rf", "signals": []})
        self.assertEqual(session.adc.get_channel(0, 6), default_a)
        self.assertEqual(session.adc.get_channel(0, 7), default_b)

    def test_configure_rejects_invalid_payload(self) -> None:
        session = _FakeSession()
        for bad in (None, "not-a-list", [123], [{"frequency_hz": 146_010_000}]):
            with self.assertRaises(ValueError):
                configure(session, {"type": "rf", "signals": bad})


if __name__ == "__main__":
    unittest.main()
