"""End-to-end ID-50 (50J105.dat) firmware tests accelerated by shared booted snapshot."""

from __future__ import annotations

import unittest
from datetime import timedelta

from emu.runtime import monitor
from tests.support.firmware_cache import restore_id50_j105


class Id50FirmwareE2ETests(unittest.TestCase):
    def _booted_session(self):
        session = restore_id50_j105(6500)
        if session is None:
            self.skipTest("缺少 50J105.dat")
        return session

    def test_id50_j105_gps_and_encoder_polling(self):
        s = self._booted_session()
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
        s = self._booted_session()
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

    def test_id50_j105_low_battery_sleep_and_wake(self):
        s = self._booted_session()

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


if __name__ == "__main__":
    unittest.main()
