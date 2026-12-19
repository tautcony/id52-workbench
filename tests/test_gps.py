"""Tests for SCI2 Sony GNSS GPS subdevice, NMEA generation, and snapshot integration."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from emu.core.memory import MemoryBus
from emu.hardware.board.gps import (
    SCI2_BASE,
    SCI2_RXI,
    SCI2_TXI,
    GpsSerial,
    format_nmea,
)
from emu.hardware.onchip.icu import Icu


def _verify_nmea_checksum(sentence: str) -> bool:
    if not sentence.startswith("$") or "*" not in sentence:
        return False
    body, csum_hex = sentence[1:].split("*", 1)
    csum = 0
    for ch in body:
        csum ^= ord(ch)
    return f"{csum:02X}" == csum_hex.strip()


class GpsSerialTest(unittest.TestCase):
    def setUp(self) -> None:
        self.mem = MemoryBus(b"\x00" * 0x1000, b"\x00" * 0x1000)
        self.icu = Icu()
        self.icu.install(self.mem)
        self.fixed_time = datetime(2026, 12, 17, 12, 34, 56, tzinfo=timezone.utc)
        self.gps = GpsSerial(time_source=lambda: self.fixed_time)
        self.gps.install(self.mem, self.icu)

    def _send_cmd(self, text: str) -> None:
        # Enable TE, RE, TIE, RIE
        self.mem.write_u8(SCI2_BASE + 2, 0xF0)
        for b in text.encode("ascii"):
            self.icu.clear_irq(SCI2_TXI)
            self.mem.write_u8(SCI2_BASE + 3, b)
            self.assertTrue(self.icu.is_pending(SCI2_TXI))

    def _drain_rx(self, max_ticks: int = 512) -> bytes:
        out = bytearray()
        for _ in range(max_ticks):
            self.gps.tick()
            if self.mem.read_u8(SCI2_BASE + 4) & 0x40:
                self.assertTrue(self.icu.is_pending(SCI2_RXI))
                out.append(self.mem.read_u8(SCI2_BASE + 5))
                self.assertFalse(self.icu.is_pending(SCI2_RXI))
        return bytes(out)

    def test_sony_gnss_handshake_and_version(self) -> None:
        # Leading NUL bytes should be ignored before '@'
        self._send_cmd("\x00\x00@GSTP\r\n")
        self.assertEqual(self._drain_rx(32), b"[GSTP] Done\r\n")

        self._send_cmd("@GVI\r\n")
        self.assertEqual(self._drain_rx(64), b"14266,22770\r\n[GVI] Done\r\n")

        self._send_cmd("@GSOP 1 1000 0\r\n")
        self.assertEqual(self._drain_rx(32), b"[GSOP] Done\r\n")
        self.assertEqual(self.gps.interval_ms, 1000)

        self._send_cmd("@BSSL 0x000040EF\r\n")
        self.assertEqual(self._drain_rx(32), b"[BSSL] Done\r\n")
        self.assertEqual(self.gps.bssl_mask, 0x000040EF)

    def test_gsp_starts_nmea_streaming_with_valid_checksums(self) -> None:
        self._send_cmd("@GNS 0x01\r\n")
        self._drain_rx(32)
        self._send_cmd("@GSP\r\n")
        data = self._drain_rx(600).decode("ascii")
        self.assertTrue(self.gps.streaming)
        self.assertIn("[GSP] Done\r\n", data)

        lines = [ln for ln in data.splitlines() if ln.startswith("$")]
        self.assertGreaterEqual(len(lines), 5)
        for ln in lines:
            self.assertTrue(_verify_nmea_checksum(ln), f"Invalid checksum: {ln}")
        self.assertTrue(any(ln.startswith("$GPGGA,123456.00,3540.5720,N,13946.0260,E,1,08,") for ln in lines))
        self.assertTrue(any(ln.startswith("$GPRMC,123456.00,A,3540.5720,N,13946.0260,E,") for ln in lines))

        # @BUP stops streaming
        self._send_cmd("@BUP\r\n")
        resp = self._drain_rx(32)
        self.assertIn(b"[BUP] Done\r\n", resp)
        self.assertFalse(self.gps.streaming)

    def test_no_fix_and_custom_nmea_injection(self) -> None:
        self.gps.configure(fix=False, satellites=0)
        self._send_cmd("@GCD\r\n")
        data = self._drain_rx(400).decode("ascii")
        lines = [ln for ln in data.splitlines() if ln.startswith("$")]
        self.assertTrue(any(ln.startswith("$GNGGA,123456.00,,,,,0,00,") for ln in lines))
        self.assertTrue(any(ln.startswith("$GNRMC,123456.00,V,") for ln in lines))

        self.gps.inject_nmea("GPGLL,3540.5720,N,13946.0260,E,123456.00,A,A")
        injected = self._drain_rx(100).decode("ascii")
        self.assertIn("$GPGLL,3540.5720,N,13946.0260,E,123456.00,A,A*", injected)
        for ln in injected.splitlines():
            if ln.startswith("$"):
                self.assertTrue(_verify_nmea_checksum(ln))

    def test_configure_validation_and_snapshot_roundtrip(self) -> None:
        self.gps.configure(lat=-33.8688, lon=151.2093, alt_m=58.5, satellites=10, fix=True)
        snap = self.gps.snapshot()

        other = GpsSerial()
        other.restore(snap)
        self.assertEqual(other.lat, -33.8688)
        self.assertEqual(other.lon, 151.2093)
        self.assertEqual(other.alt_m, 58.5)
        self.assertEqual(other.satellites, 10)
        self.assertTrue(other.fix)

        with self.assertRaises(ValueError):
            self.gps.configure(lat=91.0)
        with self.assertRaises(ValueError):
            self.gps.configure(satellites=30)

    def test_format_nmea(self) -> None:
        raw = format_nmea("GPGGA,000000.00,,,,,0,00,,,M,,M,,")
        self.assertTrue(raw.endswith(b"\r\n"))
        self.assertTrue(_verify_nmea_checksum(raw.decode("ascii").strip()))


if __name__ == "__main__":
    unittest.main()
