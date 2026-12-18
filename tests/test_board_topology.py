import tempfile
import unittest
from pathlib import Path

from emu.hardware.board.gps import SCI2_BASE, SCI2_RXI
from emu.hardware.onchip.gpio import PORT6, PORTB, PORTG
from emu.runtime import monitor
from emu.runtime.session import EmuSession
from tools._id52.runtime import create_directory
from tools.analysis.probe_hw import create_runtime_session


def board(model):
    rom = bytearray(0x200000)
    rom[3] = 0x2E
    rom[-4:] = (0xFFE00000).to_bytes(4, "big")
    return EmuSession(bytes(rom), b"", model=model)


class BoardTopologyTests(unittest.TestCase):
    def test_shared_gps_sci2_and_snapshot(self):
        for model in ("ID-50", "ID-52"):
            with self.subTest(model=model):
                s = board(model)
                monitor.configure(s, {"type": "gps", "lat": 31.2})
                s.mem.write_u8(SCI2_BASE + 2, 0x70)
                for byte in b"@GVI\r\n":
                    s.mem.write_u8(SCI2_BASE + 3, byte)
                s.gps.tick()
                self.assertTrue(s.icu.is_pending(SCI2_RXI))
                snap = s.save_snapshot()
                self.assertEqual(s.mem.read_u8(SCI2_BASE + 5), ord("1"))
                s.gps.configure(lat=0)
                s.load_snapshot(snap)
                self.assertEqual(monitor.telemetry(s)["gps"]["lat"], 31.2)
                self.assertEqual(s.mem.read_u8(SCI2_BASE + 5), ord("1"))

    def test_memory_and_display(self):
        for model in ("ID-50", "ID-52"):
            with self.subTest(model=model):
                s = board(model)
                self.assertEqual(s.state_dict()["model"], model)
                rows = {r["id"]: r for r in monitor.storage_map(s)}
                color = model == "ID-52"
                self.assertEqual(s.subcpu is not None, color)
                for key in ("sram", "parallel", "sub-code", "sub-ram", "sub-eeprom"):
                    self.assertEqual(key in rows, color)
                self.assertEqual(len(s.mem.ext_ram), 0x200000 if color else 0)
                self.assertEqual(s.mem._resolve(0x07000000, 1)[0] is not None, color)
                self.assertIn("RX71M" if color else "RX64M", rows["rx-code"]["owner"])
                self.assertIn("06000000" if color else "PORT9", rows["lcd"]["mapping"])
                if not color:
                    with self.assertRaises(KeyError):
                        monitor.storage_bytes(s, "sram")

    def test_id50_tx_led_uses_p61(self):
        s = board("ID-50")
        s.gpio.pdr[PORTG] = s.gpio.podr[PORTG] = 1
        s.gpio.podr[PORT6] = 2
        self.assertFalse(s.tx_led_on())
        s.gpio.pdr[PORT6] = 2
        self.assertTrue(s.tx_led_on())
        s.gpio.podr[PORT6] = 0
        self.assertFalse(s.tx_led_on())

    def test_id50_ptt_and_encoder_snapshot(self):
        s = board("ID-50")
        self.assertEqual(s.gpio.read_port(PORTB) & 0x2F, 0x2F)
        s.keypad.press("PTT")
        self.assertEqual(s.gpio.read_pin(PORTB, 5), 0)
        s.schedule_encoder({"encoder": "DIAL", "delta": 1})
        s._advance_ticks(1)
        self.assertEqual(s.gpio.read_port(PORTB) & 0x2F, 0x0B)
        snap = s.save_snapshot()
        s._advance_ticks(12)
        self.assertEqual(s.gpio.read_port(PORTB) & 0x2F, 0x0A)
        s.keypad.release()
        s.load_snapshot(snap)
        self.assertEqual(s.gpio.read_port(PORTB) & 0x2F, 0x0B)
        s._advance_ticks(12)
        s.keypad.release()
        self.assertEqual(s.gpio.read_port(PORTB) & 0x2F, 0x2A)
        s.schedule_encoder({"encoder": "VOL", "delta": -1})
        s._advance_ticks(1)
        self.assertEqual(s.gpio.read_port(PORTB) & 0x2F, 0x28)
        s._advance_ticks(12)
        self.assertEqual(s.gpio.read_port(PORTB) & 0x2F, 0x20)
        self.assertEqual(monitor.telemetry(s)["subcpu"]["encoders"], [1, 255])

    def test_id50_j105_gps_and_encoder_polling(self):
        source = Path(__file__).resolve().parents[1] / "50J105.dat"
        if not source.exists():
            self.skipTest("缺少 50J105.dat")
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            root = Path(tmp) / "radio"
            create_directory(source, root)
            s = create_runtime_session(root, 6500)
            self.assertFalse(s.busy_led_on())
            self.assertFalse(s.tx_led_on())
            for key, expected in ((None, 3), ("PTT", 2), (None, 3)):
                s._set_key(key)
                s._advance_ticks(300)
                self.assertEqual(s.mem.ram_low[0xE9EC] & 3, expected)
            monitor.configure(s, {"type": "gps", "lat": 31.2, "lon": 121.5})
            s._advance_ticks(1100)
            self.assertGreaterEqual(s.mem.ram_low.find(b"3112.0000,N,12130.0000,E"), 0)
            counts = [0, 0]
            for idx, name in enumerate(("DIAL", "VOL")):
                for delta in (1, -1, 3, -3, 16, -16):
                    s.schedule_encoder({"encoder": name, "delta": delta})
                    s._advance_ticks(220)
                    counts[idx] += delta
                    self.assertEqual(s.mem.ram_low[0xE9E9:0xE9EB], bytes(counts), (name, delta))
            gps = s.gps.diagnostics()
            self.assertTrue(gps["streaming"])
            self.assertEqual(gps["last_command"], "@GSP")
            self.assertGreater(gps["nmea_sentences"], 0)
            self.assertGreater(gps["rx_bytes"], 0)
