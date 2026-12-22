"""Board topology unit tests for ID-50 and ID-52 hardware models."""

from __future__ import annotations

import functools
import io
import json
import unittest
import zipfile
from datetime import datetime, timedelta, timezone

from emu.hardware.board.gps import SCI2_BASE, SCI2_RXI
from emu.hardware.onchip.gpio import PORT6, PORTA, PORTB, PORTG
from emu.runtime import monitor, snapshot
from emu.runtime.session import EmuSession


@functools.lru_cache(maxsize=1)
def _dummy_rom() -> bytes:
    rom = bytearray(0x200000)
    rom[3] = 0x2E
    rom[-4:] = (0xFFE00000).to_bytes(4, "big")
    return bytes(rom)


def board(model: str) -> EmuSession:
    return EmuSession(_dummy_rom(), b"", model=model)


class BoardTopologyTests(unittest.TestCase):
    def test_id50_snapshot_mid_pll_transfer(self):
        s = board("ID-50")
        gpio = s.gpio
        gpio._write_byte(PORTA, 0x0F)
        gpio._write_byte(0x20 + PORTA, 12)
        gpio._write_byte(0x20 + PORTA, 8)
        for bit in reversed(range(24)):
            data = 8 | ((0x168A21 >> bit) & 1)
            gpio._write_byte(0x20 + PORTA, data)
            gpio._write_byte(0x20 + PORTA, data | 2)
            if bit == 11:
                saved = s.save_snapshot()
                gpio._write_byte(0x20 + PORTA, 12)
                s.load_snapshot(saved)
        gpio._write_byte(0x20 + PORTA, 12)
        assert s.rf.pll is not None
        self.assertEqual(s.rf.pll.regs[0][-1], 0x8A21)

    def test_shared_gps_sci2_and_snapshot(self):
        for model in ("ID-50", "ID-52"):
            with self.subTest(model=model):
                s = board(model)
                monitor.configure(s, {"type": "gps", "lat": 31.2})
                s.mem.write_u8(SCI2_BASE + 2, 0x70)
                for byte in b"@GVI\r\n":
                    s.mem.write_u8(SCI2_BASE + 3, byte)
                assert s.gps is not None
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
        assert s.keypad is not None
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

    def test_power_transport_reset_and_restore(self):
        for model in ("ID-50", "ID-52"):
            with self.subTest(model=model):
                s = board(model)
                s.handle_action(dict(type="power", battery_mv=7800, external_connected=False))
                snap = s.save_snapshot()
                s.handle_action(dict(type="power", source="dry"))
                assert s.power is not None
                self.assertEqual(s.power.samples()[1], 0)
                s.load_snapshot(snap)
                for reset in (False, True):
                    if reset:
                        s.handle_action(dict(type="reset"))
                    self.assertEqual(s.state_dict()["power_source"], "lithium")
                    self.assertEqual(s.power.samples(), (0, 903, 868))
                    if s.subcpu:
                        self.assertEqual(s.subcpu.build_status_payload()[36:42], bytes.fromhex("000007070664"))
                    else:
                        self.assertEqual([s.adc.get_channel(1, ch) for ch in (4, 0, 5)], [0, 903, 868])

    def test_legacy_power_snapshot_migration(self):
        for model in ("ID-50", "ID-52"):
            with self.subTest(model=model):
                s = board(model)
                s.handle_action(dict(type="power", source="dry", mv=7600))
                with zipfile.ZipFile(io.BytesIO(s.save_snapshot())) as archive:
                    blobs = {key: archive.read(key) for key in archive.namelist()}
                data = json.loads(blobs.pop("manifest.json"))
                legacy = data.pop("power")
                data.pop("utc_epoch")
                if model == "ID-52":
                    data["subcpu"].update(legacy)
                else:
                    pulls = bytearray.fromhex(data["gpio"]["default_pull"])
                    pulls[PORTB] = 0x10
                    data["gpio"]["default_pull"] = pulls.hex()
                    data["adc"]["channels"][1][:8] = [0xC00] * 8
                snapshot.apply_snapshot(s, data, blobs)
                assert s.power is not None
                if model == "ID-52":
                    self.assertEqual(s.power.power_state(), legacy)
                else:
                    self.assertEqual(s.gpio.read_port(PORTB) & 0xF0, 0xE0)
                    self.assertEqual(s.adc.get_channel(1, 7), 512)
                    self.assertEqual(s.adc.get_channel(1, 5), 823)
                    self.assertEqual(s.power.power_source, "external")

    def test_gnss_utc_is_independent_of_rtc_writes(self):
        for model in ("ID-50", "ID-52"):
            with self.subTest(model=model):
                s = board(model)
                epoch = datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
                s.utc_epoch = epoch
                s.handle_action(dict(type="rtc", time="2027-01-01T08:59:59"))
                s.ticks = 1250
                snap = s.save_snapshot()
                s.handle_action(dict(type="rtc", time="2001-01-01T00:00:00"))
                assert s.gps is not None
                self.assertEqual(s.gps._current_utc(), epoch + timedelta(milliseconds=1250))
                s.utc_epoch = epoch + timedelta(days=1)
                s.load_snapshot(snap)
                s.handle_action(dict(type="reset"))
                self.assertEqual(s.gps._current_utc(), epoch + timedelta(milliseconds=1250))
                self.assertEqual(s.rtc.now(), datetime(2027, 1, 1, 9))
                s.ticks = 750
                self.assertEqual(s.rtc.now(), datetime(2027, 1, 1, 9, 0, 1))

    def test_sbycr_gates_deep_standby_and_mono_display_visibility(self):
        s = board("ID-50")
        self.assertEqual(s.mem.read_u16(0x0008000C), 0)
        self.assertFalse(s.system.dpsby)

        # Unlock PRCR.PRC1 before writing DPSBYCR and SBYCR.
        s.mem.write_u16(0x000803FE, 0xA502)

        # DPSBYCR.DPSBY alone (SBYCR.SSBY == 0) must not enter deep standby.
        s.mem.write_u8(0x0008C280, 0xC0)
        self.assertEqual(s.mem.read_u8(0x0008C280), 0xC0)
        self.assertFalse(s.system.dpsby)

        # Both SBYCR.SSBY and DPSBYCR.DPSBY must be set to enter deep standby.
        s.mem.write_u16(0x0008000C, 0x8000)
        self.assertEqual(s.mem.read_u16(0x0008000C), 0x8000)
        self.assertTrue(s.system.dpsby)

        # Snapshot preserves sbycr and legacy snapshots without sbycr still load.
        snap = s.save_snapshot()
        s.mem.write_u16(0x0008000C, 0x0000)
        self.assertEqual(s.mem.read_u16(0x0008000C), 0x0000)
        s.load_snapshot(snap)
        self.assertEqual(s.system.sbycr, 0x8000)

        # Waking from deep standby retains DPSBYCR but resets SBYCR to 0.
        s._enter_deep_standby()
        s._wake_from_deep_standby()
        self.assertEqual(s.system.sbycr, 0x0000)
        self.assertEqual(s.system.dpsbycr, 0xC0)
        self.assertFalse(s.system.dpsby)

        # Subsequent regular WAIT with SBYCR=0 must stay out of deep standby.
        s.cpu.waiting = True
        s._run_steps(10)
        self.assertFalse(s._deep_standby)
        self.assertTrue(s.cpu.waiting)

        # Reflective/transflective LCDs (ID-50 mono and ID-52 color) stay visible
        # with backlight off while display_on and sleep_out; DISPOFF blanks them.
        for model in ("ID-50", "ID-52"):
            with self.subTest(model=model):
                sess = board(model)
                sess.gpio.pdr[PORTG] |= 1 << 7
                sess.gpio.podr[PORTG] &= ~(1 << 7)
                sess.lcd.display_on = True
                sess.lcd.sleep_out = True
                self.assertFalse(sess.backlight_on())
                self.assertTrue(sess.display_visible())
                sess.lcd.display_on = False
                self.assertFalse(sess.display_visible())


if __name__ == "__main__":
    unittest.main()
