"""Tests for SCI6 HRM1016 Bluetooth subdevice, framing, Sub-CPU gating, and snapshot."""

from __future__ import annotations

import unittest

from emu.core.memory import MemoryBus
from emu.hardware.board.bluetooth import (
    DEFAULT_DEVICE_NAME,
    FRAME_END,
    FRAME_START,
    PROTO_CIV,
    PROTO_CTRL,
    SCI6_BASE,
    SCI6_RXI,
    SCI6_TXI,
    SUBCPU_BT_CTRL_OFFSET,
    BluetoothSerial,
    encode_bt_frame,
    escape_bt_bytes,
    format_bd_addr,
    parse_bd_addr,
    unescape_bt_bytes,
)
from emu.hardware.board.subcpu import SubCpuDevice, encode_frame
from emu.hardware.onchip.icu import Icu
from emu.runtime.models import ID50_MODEL, ID52_MODEL


class BluetoothSerialTest(unittest.TestCase):
    def setUp(self) -> None:
        self.mem = MemoryBus(b"\x00" * 0x1000, b"\x00" * 0x1000)
        self.icu = Icu()
        self.icu.install(self.mem)
        self.bt = BluetoothSerial()
        self.bt.install(self.mem, self.icu)

    def _send_frame(self, payload: bytes) -> None:
        # Enable TE, RE, TIE, RIE
        self.mem.write_u8(SCI6_BASE + 2, 0xF0)
        for b in encode_bt_frame(payload):
            self.icu.clear_irq(SCI6_TXI)
            self.mem.write_u8(SCI6_BASE + 3, b)
            self.assertTrue(self.icu.is_pending(SCI6_TXI))

    def _drain_rx(self, max_ticks: int = 128) -> bytes:
        out = bytearray()
        for _ in range(max_ticks):
            self.bt.tick()
            if self.mem.read_u8(SCI6_BASE + 4) & 0x40:
                self.assertTrue(self.icu.is_pending(SCI6_RXI))
                out.append(self.mem.read_u8(SCI6_BASE + 5))
                self.assertFalse(self.icu.is_pending(SCI6_RXI))
        return bytes(out)

    def test_escape_roundtrip_for_high_bytes(self) -> None:
        raw = bytes([0x00, 0x90, 0xFA, 0xFB, 0xFC, 0xFD, 0xFE, 0xFF])
        escaped = escape_bt_bytes(raw)
        self.assertNotIn(FRAME_START, escaped)
        self.assertNotIn(FRAME_END, escaped)
        self.assertEqual(unescape_bt_bytes(escaped), raw)

    def test_boot_handshake_sequence(self) -> None:
        # 1. Init parameters (0x18) -> FE F1 18 FD
        self._send_frame(bytes((PROTO_CTRL, 0x18, 0x01, 0x00, 0x01, 0x00)))
        self.assertEqual(self._drain_rx(16), encode_bt_frame(bytes((PROTO_CTRL, 0x18))))
        self.assertEqual(self.bt.init_config, b"\x01\x00\x01\x00")

        # 2. Version query (0x0F) -> FE F1 0F <16B ASCII> FD
        self._send_frame(bytes((PROTO_CTRL, 0x0F)))
        ver_frame = self._drain_rx(32)
        self.assertEqual(len(ver_frame), 20)
        self.assertEqual(ver_frame[:3], bytes((FRAME_START, PROTO_CTRL, 0x0F)))
        self.assertEqual(ver_frame[-1], FRAME_END)
        self.assertEqual(ver_frame[3:19].decode("ascii").strip(), "2.00")

        # 3. High-speed baud switch (0x86 0x01) -> FE F1 86 00 FD
        self._send_frame(bytes((PROTO_CTRL, 0x86, 0x01)))
        self.assertEqual(self._drain_rx(16), encode_bt_frame(bytes((PROTO_CTRL, 0x86, 0x00))))
        self.assertTrue(self.bt.high_speed)

        # 4. Extended config (0x3E 0x01 0x01) -> FE F1 3E 00 FD
        self._send_frame(bytes((PROTO_CTRL, 0x3E, 0x01, 0x01)))
        self.assertEqual(self._drain_rx(16), encode_bt_frame(bytes((PROTO_CTRL, 0x3E, 0x00))))

        # 5. Local device info (0x12) with BD_ADDR containing >= 0xFA byte
        self.bt.configure(bd_addr="00:90:C7:FE:FD:FF", device_name="ID-52 TEST")
        self._send_frame(bytes((PROTO_CTRL, 0x12)))
        info_frame = self._drain_rx(64)
        self.assertEqual(info_frame[:3], bytes((FRAME_START, PROTO_CTRL, 0x12)))
        self.assertEqual(info_frame[-1], FRAME_END)
        # Escaped 6-byte BD_ADDR (3 normal + 3 escaped = 9 wire bytes)
        self.assertEqual(
            unescape_bt_bytes(info_frame[3:12]),
            bytes.fromhex("0090C7FEFDFF"),
        )
        # 3-byte CoD + 2 extra bytes + ASCII name
        self.assertEqual(info_frame[17:-1], b"ID-52 TEST")

    def test_rename_and_initialize_device(self) -> None:
        self._send_frame(bytes((PROTO_CTRL, 0x13)) + b"MY-ID52\x00")
        self.assertEqual(self._drain_rx(16), encode_bt_frame(bytes((PROTO_CTRL, 0x13, 0x00, 0x00))))
        self.assertEqual(self.bt.device_name, "MY-ID52")

        self.bt.paired_devices.append({"bd_addr": "11:22:33:44:55:66", "name": "VS-3"})
        self._send_frame(bytes((PROTO_CTRL, 0x14)))
        self.assertEqual(self._drain_rx(16), encode_bt_frame(bytes((PROTO_CTRL, 0x14, 0x00))))
        self.assertEqual(self.bt.device_name, DEFAULT_DEVICE_NAME)
        self.assertEqual(self.bt.paired_devices, [])

    def test_civ_passthrough_tx_and_rx(self) -> None:
        captured: list[bytes] = []
        self.bt._on_civ_tx = captured.append

        # Firmware -> BT CI-V frame (FE EE ... FD)
        self._send_frame(bytes((PROTO_CIV, 0xE0, 0xA6, 0x03)))
        self.assertEqual(self.bt.civ_tx_count, 1)
        self.assertEqual(captured, [bytes((PROTO_CIV, 0xE0, 0xA6, 0x03))])

        # Host -> Firmware CI-V injection
        self.mem.write_u8(SCI6_BASE + 2, 0xF0)
        self.bt.inject_civ(bytes((0xA6, 0xE0, 0x03)))
        rx = self._drain_rx(32)
        self.assertEqual(rx, encode_bt_frame(bytes((PROTO_CIV, 0xA6, 0xE0, 0x03))))
        self.assertEqual(self.bt.civ_rx_count, 1)

    def test_subcpu_ctrl_power_and_reset_gating(self) -> None:
        sub = SubCpuDevice()
        sub.watch_tx_byte(SUBCPU_BT_CTRL_OFFSET, self.bt.on_subcpu_ctrl)

        # Power off (byte 36 = 0x00)
        sub._process_tx_frame(encode_frame(SUBCPU_BT_CTRL_OFFSET, b"\x00"))
        self.assertFalse(self.bt.powered)
        self.assertFalse(self.bt.reset_released)
        self.assertFalse(self.bt.active)

        # Commands sent while powered off produce no response
        self._send_frame(bytes((PROTO_CTRL, 0x0F)))
        self.assertEqual(self._drain_rx(32), b"")

        # Power on + release reset (byte 36 = 0x03)
        sub._process_tx_frame(encode_frame(SUBCPU_BT_CTRL_OFFSET, b"\x03"))
        self.assertTrue(self.bt.active)
        self._send_frame(bytes((PROTO_CTRL, 0x0F)))
        self.assertEqual(len(self._drain_rx(32)), 20)

    def test_snapshot_roundtrip_and_model_flags(self) -> None:
        self.assertTrue(ID52_MODEL.has_bluetooth)
        self.assertFalse(ID50_MODEL.has_bluetooth)

        self.bt.configure(version="2.10", bd_addr="AA:BB:CC:DD:EE:FF", device_name="EMU-52")
        self._send_frame(bytes((PROTO_CTRL, 0x86, 0x01)))
        snap = self.bt.snapshot()

        other = BluetoothSerial()
        other.restore(snap)
        self.assertEqual(other.version, "2.10")
        self.assertEqual(format_bd_addr(other.bd_addr), "AA:BB:CC:DD:EE:FF")
        self.assertEqual(other.device_name, "EMU-52")
        self.assertTrue(other.high_speed)
        self.assertEqual(other.tx_frames, 1)

        with self.assertRaises(ValueError):
            parse_bd_addr("invalid")
        with self.assertRaises(ValueError):
            self.bt.configure(enabled="yes")


if __name__ == "__main__":
    unittest.main()
