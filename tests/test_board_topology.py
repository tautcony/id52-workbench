import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from emu.hardware.board.gps import SCI2_BASE, SCI2_RXI
from emu.hardware.onchip.gpio import PORT6, PORTA, PORTB, PORTG
from emu.runtime import monitor, snapshot
from emu.runtime.session import EmuSession
from tools._id52.runtime import create_directory
from tools.analysis.probe_hw import create_runtime_session


def board(model):
    rom = bytearray(0x200000)
    rom[3] = 0x2E
    rom[-4:] = (0xFFE00000).to_bytes(4, "big")
    return EmuSession(bytes(rom), b"", model=model)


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

    def test_id50_j105_gps_and_encoder_polling(self):
        source = Path(__file__).resolve().parents[1] / "50J105.dat"
        if not source.exists():
            self.skipTest("缺少 50J105.dat")
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            root = Path(tmp) / "radio"
            create_directory(source, root)
            s = create_runtime_session(root, 0)
            s.utc_epoch = datetime(2026, 12, 18, 3, 34, 50, tzinfo=timezone.utc)
            s.rtc.start = datetime(2026, 12, 18, 12, 34, 50)
            s._advance_ticks(6500)
            self.assertEqual(s.rf.tuned, [145_000_000, 433_000_000])
            self.assertFalse(s.busy_led_on())
            self.assertFalse(s.tx_led_on())
            self.assertEqual(s.mem.ram_low[0xE9EC:0xE9EE], b"\x01\x0c")
            self.assertEqual(s.mem.ram_low[0x9A3C:0x9A42], bytes.fromhex("047806580637"))
            monitor.configure(s, {"type": "gps", "lat": 31.2, "lon": 121.5})
            s.begin_hold({"key": "PTT"})
            for duration, pressed in ((300, True), (1200, True), (500, False)):
                if not pressed:
                    s.end_hold()
                s._advance_ticks(duration)
                self.assertEqual(s.mem.ram_low[0xE9EC] & 1, int(not pressed))
                self.assertEqual(s.tx_led_on(), pressed)
            self.assertGreaterEqual(s.mem.ram_low.find(b"3112.0000,N,12130.0000,E"), 0)
            s.handle_action(dict(type="power", source="lithium", mv=7800))
            s._advance_ticks(3500)
            self.assertEqual(s.mem.read_u16(0xEA24), 868)
            self.assertEqual(s.mem.read_u8(0xEA26), 0)
            s.handle_action(dict(type="power", source="dry", mv=7500))
            s._advance_ticks(3800)
            self.assertEqual(s.mem.read_u16(0xEA24), 835)
            self.assertEqual(s.mem.read_u16(0x9A3E), 0)
            s.handle_action(dict(type="power", source="external", mv=13800))
            s._advance_ticks(3700)
            self.assertEqual(s.mem.read_u8(0xEA26), 182)
            assert s.gps is not None
            local = s.gps._current_utc().replace(tzinfo=None) + timedelta(hours=9)
            self.assertLess(abs((local - s.rtc.now()).total_seconds()), 3)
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

    def test_id50_j105_quick_speech_and_interrupt(self):
        source = Path(__file__).resolve().parents[1] / "50J105.dat"
        if not source.exists():
            self.skipTest("缺少 50J105.dat")
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            root = Path(tmp) / "radio"
            create_directory(source, root)
            s = create_runtime_session(root, 0)
            s._advance_ticks(6500)
            self.assertTrue(s.dsp.diagnostics()["ready"])
            # Long-press QUICK (SPCH) triggers multi-word SCI1 0x12 speech playback
            # (real-time 20 ms/frame AMBE-2400 synthesis across ~8 words / ~212 frames).
            s.begin_hold({"key": "QUICK"})
            s._advance_ticks(1500)
            s.end_hold()
            s._advance_ticks(6000)
            dsp = s.dsp.diagnostics()
            self.assertGreaterEqual(dsp["speech_words"], 4)
            self.assertGreaterEqual(dsp["speech_frames"], 100)
            self.assertEqual(dsp["ambe_frames_decoded"], dsp["speech_frames"])
            self.assertFalse(dsp["speech_playing"])
            self.assertEqual(s.audio.frames_consumed, 0)
            self.assertGreaterEqual(s.audio.dsp_frames_consumed, dsp["speech_frames"] * 160)
            for addr in (0x9A21, 0x9A22, 0x9A23, 0x9A24, 0x156DD, 0xD187):
                self.assertEqual(s.mem.read_u8(addr), 0, f"RAM 0x{addr:X} 未归零")

            # Pressing MENU mid-speech stops playback and redraws the menu.
            prev_frames = dsp["speech_frames"]
            s.begin_hold({"key": "QUICK"})
            s._advance_ticks(1500)
            s.end_hold()
            s._advance_ticks(500)
            mid = s.dsp.diagnostics()
            self.assertTrue(mid["speech_playing"])
            self.assertGreater(mid["speech_frames"], prev_frames)
            mid_words = mid["speech_words"]
            mid_lcd = s.lcd.generation

            s.begin_hold({"key": "MENU"})
            s._advance_ticks(200)
            s.end_hold()
            s._advance_ticks(1500)
            after = s.dsp.diagnostics()
            self.assertFalse(after["speech_playing"])
            self.assertLessEqual(after["speech_words"] - mid_words, 1)
            self.assertGreater(s.lcd.generation, mid_lcd)
            for addr in (0x9A21, 0x9A22, 0x9A23, 0x9A24, 0x156DD, 0xD187):
                self.assertEqual(s.mem.read_u8(addr), 0, f"中断后 RAM 0x{addr:X} 未归零")

    def test_sbycr_gates_deep_standby_and_mono_display_visibility(self):
        s = board("ID-50")
        self.assertEqual(s.mem.read_u16(0x0008000C), 0)
        self.assertFalse(s.system.dpsby)

        # DPSBYCR.DPSBY alone (SBYCR.SSBY == 0) must not enter deep standby.
        s.mem.write_u8(0x0008C280, 0xC0)
        self.assertFalse(s.system.dpsby)

        # Both SBYCR.SSBY and DPSBYCR.DPSBY must be set to enter deep standby.
        s.mem.write_u16(0x0008000C, 0x8000)
        self.assertEqual(s.mem.read_u16(0x0008000C), 0x8000)
        self.assertTrue(s.system.dpsby)

        # Snapshot preserves sbycr and legacy snapshots without sbycr still load.
        snap = s.save_snapshot()
        s.mem.write_u16(0x0008000C, 0x0000)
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

    def test_id50_j105_low_battery_sleep_and_wake(self):
        source = Path(__file__).resolve().parents[1] / "50J105.dat"
        if not source.exists():
            self.skipTest("缺少 50J105.dat")
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            root = Path(tmp) / "radio"
            create_directory(source, root)
            s = create_runtime_session(root, 0)
            s.rtc.start = datetime(2026, 12, 18, 12, 34, 50)
            s._advance_ticks(6500)

            # Low lithium voltage without external DC enters deep software standby.
            s.handle_action(dict(type="power", external_connected=False, battery_type="lithium", battery_mv=5000))
            for _ in range(15):
                s._advance_ticks(1000)
                if s._deep_standby:
                    break
            self.assertTrue(s._deep_standby)
            self.assertEqual(s.system.sbycr, 0x8000)
            self.assertEqual(s.system.dpsbycr, 0xC0)
            self.assertFalse(s.display_visible())

            # Restoring supply and holding PWR wakes cleanly with SBYCR reset to 0.
            s.handle_action(dict(type="power", external_connected=True, external_mv=12000))
            s.begin_hold({"key": "PWR"})
            s._advance_ticks(1200)
            s.end_hold()
            s._advance_ticks(3500)
            self.assertFalse(s._deep_standby)
            self.assertEqual(s.system.sbycr, 0x0000)
            self.assertTrue(s.backlight_on())
            self.assertTrue(s.display_visible())

            # Powering off with external DC must not falsely re-enter deep standby,
            # and holding PWR boots back up cleanly.
            s.begin_hold({"key": "PWR"})
            s._advance_ticks(1200)
            s.end_hold()
            s._advance_ticks(3000)
            self.assertFalse(s._deep_standby)
            self.assertEqual(s.system.sbycr, 0x0000)

            # With external DC + low lithium battery, 50J105 periodically re-enters
            # the standby loop (0xFFEF9CDD) every ~512 ms and masks IRQ1 for ~31 ms;
            # 0xFFEF9DE5 requires PWR high to re-arm IRQ1, so press PWR once armed.
            for _ in range(10):
                if s.icu.is_enabled(65):
                    break
                s._advance_ticks(10)
            self.assertTrue(s.icu.is_enabled(65))

            s.begin_hold({"key": "PWR"})
            s._advance_ticks(1200)
            s.end_hold()
            s._advance_ticks(3500)
            self.assertFalse(s._deep_standby)
            self.assertTrue(s.backlight_on())
            self.assertTrue(s.display_visible())
