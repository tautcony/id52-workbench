"""End-to-end ID-52 1.27 firmware tests accelerated by shared booted snapshots."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from emu.core.memory import MemoryBus
from emu.hardware.board.lcd import FB_SIZE, HEIGHT, WIDTH
from emu.hardware.onchip.gpio import PORTC, PORTG
from emu.runtime.session import EmuSession
from tests.support.firmware_cache import (
    load_dsp_only,
    load_firmware_components,
    load_icf_eeprom,
    load_zh_patched_ext,
    restore_id52_127_icf,
    restore_id52_127_standby,
)

LCD_CMD_ADDR = 0x0600FFFE
LCD_DATA_ADDR = 0x0601FFFE
FB_BASE = 0x0000B8DC


def _write_cmd(mem: MemoryBus, cmd: int) -> None:
    mem.write_u16(LCD_CMD_ADDR, cmd)


def _write_data(mem: MemoryBus, val: int) -> None:
    mem.write_u16(LCD_DATA_ADDR, val)


def _set_window(mem: MemoryBus, x0: int, y0: int, x1: int, y1: int) -> None:
    _write_cmd(mem, 0x2A)  # CASET
    _write_data(mem, (x0 >> 8) & 0xFF)
    _write_data(mem, x0 & 0xFF)
    _write_data(mem, (x1 >> 8) & 0xFF)
    _write_data(mem, x1 & 0xFF)

    _write_cmd(mem, 0x2B)  # PASET
    _write_data(mem, (y0 >> 8) & 0xFF)
    _write_data(mem, y0 & 0xFF)
    _write_data(mem, (y1 >> 8) & 0xFF)
    _write_data(mem, y1 & 0xFF)


def _rgb565_be(color: int) -> bytes:
    return bytes([(color >> 8) & 0xFF, color & 0xFF])


class EndToEndHardwareDspTests(unittest.TestCase):
    """ID-52 1.27 hardware DSP, power, backlight, and PTT end-to-end tests."""

    @classmethod
    def setUpClass(cls) -> None:
        comps = load_firmware_components(127)
        eeprom = load_icf_eeprom("52_JPN_250909.icf")
        if comps is None or comps[2] is None or eeprom is None:
            raise unittest.SkipTest("build/tests/fixtures/127 firmware images or 52_JPN_250909.icf not available")
        cls.rom, cls.ext, cls.dsp_127 = comps
        cls.eeprom = eeprom

    def _booted_icf_session(self) -> EmuSession:
        session = restore_id52_127_icf(6500)
        if session is None:
            self.skipTest("build/tests/fixtures/127 firmware images or 52_JPN_250909.icf not available")
        return session

    def test_build_127_native_dsp_version_without_hook(self) -> None:
        session = EmuSession(self.rom, self.ext, eeprom=self.eeprom, dsp_rom=self.dsp_127)
        self.assertNotIn(0xFFEAD7C2, session.hooks._hooks)
        self.assertNotIn(0xFFE8F346, session.hooks._hooks)
        session._advance_ticks(600)

        dsp_ver = session.mem.read_bytes(0x4BD50, 9)
        err_flags = session.mem.read_bytes(0xAF31, 4)
        self.assertEqual(dsp_ver, b"3.61-000\x00")
        self.assertEqual(err_flags, b"\x00\x00\x00\x00")
        diag = session.device_diagnostics()
        self.assertTrue(diag["dsp"]["valid"])
        self.assertEqual(diag["dsp"]["version"], "3.61-000")

    def test_build_127_with_mismatched_122_dsp_reads_real_version(self) -> None:
        dsp_122 = load_dsp_only(122)
        if dsp_122 is None:
            self.skipTest("build/tests/fixtures/122/component3.bin not available")

        session = EmuSession(self.rom, self.ext, eeprom=self.eeprom, dsp_rom=dsp_122)
        self.assertNotIn(0xFFEAD7C2, session.hooks._hooks)
        session._advance_ticks(600)

        # Must read the actual 1.22 DSP version from SPI flash, NOT patched to 3.61-000
        dsp_ver = session.mem.read_bytes(0x4BD50, 9)
        self.assertEqual(dsp_ver, b"3.41-000\x00")
        diag = session.device_diagnostics()
        self.assertEqual(diag["dsp"]["version"], "3.41-000")

    def test_voltage_samples_refresh_without_source_change(self) -> None:
        session = self._booted_icf_session()
        self.assertGreater(session.icu.delivered[146], 0)
        self.assertEqual(session.mem.read_u8(0x403DE), 158)
        session.handle_action({"type": "power", "external_mv": 13800})
        session._advance_ticks(3200)
        dc = session.mem.read_u8(0x403DE)
        self.assertEqual((dc * 0x2010C // 0x43BC + 5) // 10, 138)
        session.handle_action({"type": "power", "external_connected": False})
        for mv in (7400, 7800):
            session.handle_action({"type": "power", "battery_mv": mv})
            session._advance_ticks(3200)
            raw = session.mem.read_u16(0x403DC)
            self.assertEqual((raw * 0x7DAF0 // 0x8BDD0 + 5) // 10, mv // 100)
            self.assertEqual(session.mem.read_u8(0x403DE), 0)
            assert session.subcpu is not None
            self.assertEqual(session.subcpu.external_mv, 13800)

    def test_power_action_drives_firmware_and_dc_backlight(self) -> None:
        session = self._booted_icf_session()
        self.assertEqual(session.mem.read_u8(0x41BE7), 6)
        self.assertEqual(session.mem.read_u8(0x41F70), 3)
        session.mem.write_u8(0x3D677, 0)
        session.mem.write_u8(0x3D712, 0)
        for source, sense in (("dry", 0), ("lithium", 1)):
            session.handle_action({"type": "power", "source": source})
            session._advance_ticks(800)
            self.assertEqual(session.mem.read_u8(0x41BE7), 0)
            self.assertEqual(session.mem.read_u8(0x403BE), sense)
            self.assertTrue(session.backlight_on())
        session.handle_action({"type": "power", "source": "lithium", "mv": 7800})
        session._advance_ticks(4500)
        self.assertEqual(session.mem.read_bytes(0x4B242, 2), bytes(divmod(868, 128)))
        self.assertFalse(session.backlight_on())
        self.assertTrue(session.panel_powered())
        session.handle_action({"type": "power", "source": "external"})
        session._advance_ticks(800)
        self.assertEqual(session.mem.read_u8(0x41BE7), 6)
        self.assertTrue(session.backlight_on())

    def test_build_127_auto_backlight_timeout_and_wake(self) -> None:
        session = self._booted_icf_session()
        session.mem.write_u8(0x3D678, 2)  # Auto
        session.mem.write_u8(0x3D677, 0)  # 5 seconds
        session.mem.write_u8(0x3D712, 0)  # Dim Screen off
        assert session.keypad is not None
        session.keypad.press("SQL")
        session._advance_ticks(200)
        session.keypad.release("SQL")
        session._advance_ticks(4500)
        self.assertTrue(session.backlight_on())
        session._advance_ticks(1000)
        self.assertTrue(session.state_dict()["panel_powered"])
        self.assertFalse(session.gpio.podr[PORTG] & 0x80)
        self.assertFalse(session.backlight_on())
        self.assertTrue(any(session.lcd.frame_bytes()))
        self.assertTrue(session.display_visible())
        self.assertTrue(any(session.frame_raw()))
        session.keypad.press("SQL")
        session._advance_ticks(200)
        session.keypad.release("SQL")
        self.assertTrue(session.backlight_on())
        self.assertGreater(session.state_dict()["fb_nonzero"], 0)

    def test_build_127_ptt_keeps_display_visible(self) -> None:
        session = self._booted_icf_session()
        self.assertFalse(session.busy_led_on())
        self.assertFalse(session.tx_led_on())
        session.gpio.set_external_input(PORTC, 0, 0)
        session._advance_ticks(200)
        self.assertTrue(session.busy_led_on())
        self.assertFalse(session.tx_led_on())
        session.gpio.set_external_input(PORTC, 0, 1)
        session._advance_ticks(200)
        self.assertFalse(session.busy_led_on())
        session.begin_hold({"key": "PTT"})
        for ticks, pressed in ((300, True), (900, True), (600, False)):
            if not pressed:
                session.end_hold()
            session._advance_ticks(ticks)
            self.assertEqual(bool(session.mem.read_u8(0x47665) & 0x80), pressed)
            self.assertEqual(session.tx_led_on(), pressed)
            self.assertFalse(session.busy_led_on())
            self.assertTrue(session.panel_powered())
            self.assertTrue(session.backlight_on())
            self.assertTrue(any(session.frame_raw()))

    def test_build_127_power_off_and_wake(self) -> None:
        session = self._booted_icf_session()
        self.assertTrue(session.backlight_on())
        self.assertGreater(session.state_dict()["fb_nonzero"], 0)

        # Sample POWER OFF before the LCD switches to charging mode.
        standby_frame = session.frame_raw()
        assert session.keypad is not None
        session.keypad.press("PWR")
        session._advance_ticks(1000)
        self.assertTrue(session.backlight_on())
        self.assertFalse(session.tx_led_on())
        self.assertFalse(session.busy_led_on())
        self.assertTrue(any(session.frame_raw()))
        self.assertNotEqual(session.frame_raw(), standby_frame)
        session._advance_ticks(500)
        session.keypad.release("PWR")
        session._advance_ticks(12000)
        self.assertTrue(session.cpu.waiting)
        self.assertFalse(session._deep_standby)
        self.assertFalse(session.panel_powered())
        self.assertFalse(session.backlight_on())
        self.assertFalse(session.tx_led_on())
        self.assertFalse(session.busy_led_on())
        # With external DC connected, ID-52 keeps the LCD on for the Charging... screen.
        self.assertTrue(session.lcd.display_on)
        self.assertTrue(session.display_visible())
        self.assertTrue(any(session.frame_raw()))

        # Disconnecting external DC turns the LCD off and enters deep standby.
        session.handle_action({"type": "power", "external_connected": False})
        session._advance_ticks(3000)
        self.assertTrue(session._deep_standby)
        self.assertFalse(session.lcd.display_on)
        self.assertFalse(session.display_visible())
        self.assertEqual(session.frame_raw(), bytes(len(session.frame_raw())))

        # Press PWR again -> IRQ1 wakes CPU and boots back to standby
        self.assertTrue(session.standby_idle_ticks(500))
        session.schedule_key({"key": "PWR", "ticks": 500})
        session._advance_ticks(500)
        session._advance_ticks(4500)
        self.assertFalse(session._deep_standby)
        self.assertFalse(session.cpu.waiting)
        self.assertTrue(session.backlight_on())
        # LCD enable precedes the first standby redraw after wake.
        session._advance_ticks(500)
        self.assertTrue(session.display_visible())
        self.assertGreater(session.state_dict()["fb_nonzero"], 0)


class LcdFirmwareVerificationTests(unittest.TestCase):
    """End-to-end firmware verification of ST7796S GRAM vs FB_BASE."""

    def test_boot_vol_and_partial_window_update(self) -> None:
        session = restore_id52_127_standby(7000)
        if session is None:
            self.skipTest("build/tests/fixtures/127 firmware components not available")

        # Finish any in-flight frame transfer.
        for _ in range(300):
            if session.frame_raw() == session.mem.read_bytes(FB_BASE, WIDTH * HEIGHT * 2):
                break
            session._advance_ticks(1)

        self.assertTrue(session.lcd.display_on)
        self.assertTrue(session.lcd.sleep_out)
        self.assertEqual(session.lcd.madctl, 0x48)
        self.assertEqual(session.lcd.colmod, 0x55)
        self.assertGreaterEqual(session.lcd.total_frames, 1)

        # 100% pixel-exact match vs FB_BASE (0x0000B8DC).
        gram = session.frame_raw()
        fb_ram = session.mem.read_bytes(FB_BASE, WIDTH * HEIGHT * 2)
        self.assertEqual(len(gram), FB_SIZE)
        self.assertEqual(gram, fb_ram)

        # Snapshot & PNG consistency.
        self.assertEqual(session.state_dict()["lcd_generation"], session.lcd.generation)
        self.assertEqual(session.frame_png(), session.render_png())

        # Trigger VOL+1 and advance 200 ticks (plus finish any in-flight transfer).
        gen_before_vol = session.lcd.generation
        session.handle_action({"type": "encoder", "encoder": "VOL", "delta": 1})
        session._advance_ticks(200)
        for _ in range(300):
            if session.frame_raw() == session.mem.read_bytes(FB_BASE, WIDTH * HEIGHT * 2):
                break
            session._advance_ticks(1)

        gram_after_vol = session.frame_raw()
        fb_after_vol = session.mem.read_bytes(FB_BASE, WIDTH * HEIGHT * 2)
        self.assertEqual(gram_after_vol, fb_after_vol)
        self.assertGreater(session.lcd.generation, gen_before_vol)

        # Partial window update on live GRAM: 10x10 window (10..19, 20..29).
        before_partial = gram_after_vol
        patch_color = 0x07E0
        patch_bytes = _rgb565_be(patch_color)
        _set_window(session.mem, 10, 20, 19, 29)
        _write_cmd(session.mem, 0x2C)
        for _ in range(100):
            _write_data(session.mem, patch_color)

        after_partial = session.frame_raw()
        patch_row = patch_bytes * 10
        row_bytes = WIDTH * 2
        for py in range(HEIGHT):
            row_start = py * row_bytes
            if 20 <= py <= 29:
                x0 = row_start + 10 * 2
                x1 = row_start + 20 * 2
                self.assertEqual(after_partial[row_start:x0], before_partial[row_start:x0])
                self.assertEqual(after_partial[x0:x1], patch_row)
                self.assertEqual(after_partial[x1 : row_start + row_bytes], before_partial[x1 : row_start + row_bytes])
            else:
                self.assertEqual(
                    after_partial[row_start : row_start + row_bytes],
                    before_partial[row_start : row_start + row_bytes],
                )


class Id52StandbyAndColdBootTests(unittest.TestCase):
    """ID-52 1.27 cold boot, standby UI timer, and Quick Speech E2E tests."""

    def _boot_standby(self) -> EmuSession:
        session = restore_id52_127_standby(7000)
        if session is None:
            self.skipTest("Firmware 1.27 components required")
        self.assertEqual(session.status, "max_steps")
        self.assertGreaterEqual(session.ticks, 7000)
        self.assertEqual(session.hooks._hooks, {})
        self.assertEqual(session.mem.read_bytes(0xAF31, 4), bytes(4))
        self.assertGreater(session.state_dict()["lcd_generation"], 0)
        return session

    def test_cold_boot_loads_settings_and_writes_rom_defaults(self):
        comps = load_firmware_components(127)
        zh_ext = load_zh_patched_ext()
        if comps is None or zh_ext is None:
            self.skipTest("Firmware build artifacts not present")
        rom, _ext, dsp = comps

        image = bytearray(b"\xff" * 0x40000)
        image[0x3E4C0:0x3E4C4] = b"TEST"
        image[0x3F943] = 0
        session = EmuSession(rom, zh_ext, eeprom=bytes(image), dsp_rom=dsp)
        session._run_steps(350_000)
        for addr in (0x44490, 0x44976, 0x4B524):
            self.assertEqual(session.mem.read_bytes(addr, 4), b"TEST")
        # Allow 500 ms for the firmware's delayed EEPROM initialization.
        session._advance_ticks(500)
        self.assertEqual(session.status, "max_steps")
        self.assertEqual(session.mem.read_u8(0x46788), 0)
        self.assertEqual(session.eeprom[0x3FA80:0x3FDFC], session.rom[0x38D18:0x39094])

    def test_cold_boot_reaches_rtos_and_vector29_tick(self):
        comps = load_firmware_components(127)
        zh_ext = load_zh_patched_ext()
        if comps is None or zh_ext is None:
            self.skipTest("Firmware build artifacts not present")
        rom, _ext, dsp = comps

        with patch.object(EmuSession, "_run_steps"):
            session = EmuSession(rom, zh_ext, dsp_rom=dsp)
        cpu = session.cpu
        self.assertEqual(cpu.pc, 0xFFFFE281)

        session._run_steps(100_000)
        self.assertEqual(cpu.intb, 0xFFE00030)
        self.assertTrue(cpu.trigger_interrupt(29, ipl=15))
        session._run_steps(50_000)
        self.assertGreater(cpu.steps, 100_000)

    def test_firmware_boot_and_ui_timers(self):
        session = self._boot_standby()
        state = session.state_dict()
        self.assertEqual(state["status"], "max_steps")
        self.assertGreater(state["fb_nonzero"], 0)
        self.assertGreaterEqual(state["tick_irq"], 3000)
        self.assertGreaterEqual(state["timer_irq"], 3000)
        self.assertEqual(session.mem.read_u8(0x4BE02), 0)
        self.assertEqual(session.mem.read_u8(0x4BE0A), 0)
        self.assertGreaterEqual(session.mem.read_u16(0x44FD8), 800)
        rtc_now = session.rtc.read(session.ticks)
        rtc_prev = session.rtc.read(max(0, session.ticks - 1000))
        rtc_next = session.rtc.read(session.ticks + 1000)
        valid_ymd = {rtc_prev[0:3], rtc_now[0:3], rtc_next[0:3]}
        valid_hms = {rtc_prev[4:7], rtc_now[4:7], rtc_next[4:7]}
        rtc_50360 = session.mem.read_bytes(0x50360, 7)
        rtc_4f1da = session.mem.read_bytes(0x4F1DA, 7)
        self.assertIn(rtc_50360[0:3], valid_ymd)
        self.assertIn(rtc_50360[4:7], valid_hms)
        self.assertIn(rtc_4f1da[0:3], valid_ymd)
        self.assertIn(rtc_4f1da[4:7], valid_hms)
        self.assertEqual(session.mem.read_bytes(0x4B21A, 12), b"302E00010000")
        self.assertEqual(session.mem.read_bytes(0x4B23E, 6), bytes.fromhex("0478 0658 0637"))
        self.assertEqual(session.mem.read_u8(0x4B29E), 1)
        self.assertEqual(session.mem.read_bytes(0x4BE1E, 5), b"\x00\x00\x00\x00\x00")
        session.handle_action({"type": "key_hold", "key": "M_CALL"})
        self.assertEqual(session._active_key, "M_CALL")
        session._advance_ticks(1200)
        self.assertEqual(session.mem.read_u8(0x4BE21), 1)
        session.handle_action({"type": "key_release"})
        self.assertIsNone(session._active_key)
        session._advance_ticks(200)
        self.assertEqual(session.mem.read_u8(0x4BE21), 0)
        with self.assertRaises(ValueError):
            session.handle_action({"type": "key", "key": "NO_SUCH_KEY"})
        with self.assertRaises(ValueError):
            session.handle_action({"type": "encoder", "encoder": "NO_SUCH_ENC", "delta": 1})
        with self.assertRaises(ValueError):
            session.handle_action({"type": "encoder", "encoder": "DIAL", "delta": 0})
        session.handle_action({"type": "encoder", "encoder": "DIAL", "delta": -1, "ticks": 200})
        self.assertEqual(session.mem.read_u8(0x4B21A + 48), 255)
        session.handle_action({"type": "encoder", "encoder": "VOL", "delta": 2, "ticks": 200})
        self.assertEqual(session.mem.read_u8(0x4B21A + 49), 2)

        session._advance_ticks(1200)
        self.assertFalse(session.mem.read_u8(0x3F65C) & 0x20)
        fb_before = session.frame_raw()
        session.handle_action({"type": "encoder", "encoder": "DIAL", "delta": 2, "ticks": 200})
        fb_after_dial = session.frame_raw()
        self.assertTrue(fb_before != fb_after_dial, "DIAL should redraw the standby display")
        session.handle_action({"type": "encoder", "encoder": "VOL", "delta": 1})
        self.assertTrue(session.mem.read_u8(0x3F65C) & 0x20)
        # Repeated single-step VOL clicks must not suffer runaway acceleration.
        for _ in range(5):
            session.handle_action({"type": "encoder", "encoder": "VOL", "delta": 1})
        self.assertGreater(session.mem.read_u8(0x4BA12), 0)
        self.assertGreaterEqual(session.mem.read_u8(0x4BD71), 40)
        # The LCD redraw can lag the volume flag after tuning.
        session._advance_ticks(500)
        self.assertTrue(session.mem.read_u8(0x3F65C) & 0x20)
        self.assertTrue(fb_after_dial != session.frame_raw(), "VOL should redraw the display")
        session._advance_ticks(600)
        self.assertGreaterEqual(session.mem.read_u16(0x44F86), 251)
        self.assertFalse(session.mem.read_u8(0x3F65C) & 0x20)
        fb_before_menu = session.frame_raw()
        session.handle_action({"type": "key", "key": "MENU", "ticks": 100})
        session._advance_ticks(200)
        self.assertTrue(fb_before_menu != session.frame_raw(), "MENU should redraw the display")
        session.handle_action({"type": "key", "key": "V_MHZ", "ticks": 100})
        session._advance_ticks(200)
        session.mem.write_u32(0x3F4BC, 122)
        session.mem.write_u16(0x3F4C2, 500)
        session.mem.write_u16(0x44FD8, 0)
        session._advance_ticks(1900)
        self.assertAlmostEqual(session.mem.read_u16(0x44FD8), 475, delta=5)
        self.assertEqual(session.mem.read_u32(0x3F4BC), 122)
        session._advance_ticks(200)
        self.assertEqual(session.mem.read_u32(0x3F4BC), 0)
        self.assertEqual(session.status, "max_steps")

    def test_quick_speech_stop_returns_to_ui_polling(self):
        session = self._boot_standby()
        session.take_audio()
        audio_before = session.audio.frames_consumed
        session.begin_hold({"key": "QUICK"})
        session._advance_ticks(2000)
        session.end_hold()
        session._advance_ticks(600)
        self.assertEqual(session.mem.read_u8(0x4D9D8), 1)
        self.assertEqual(session.mem.read_u8(0x8A504) & 0x20, 0)
        audio = session.take_audio()
        self.assertGreater(len(audio), 0)
        self.assertEqual(len(audio) % 4, 0)
        self.assertGreater(session.audio.frames_consumed, audio_before)
        self.assertEqual(session.state_dict()["audio_rate"], 8000)
        before = session.frame_raw()
        visits = []

        def observe_poll(cpu, mem):
            visits.append(session.ticks)
            return False

        session.hooks.register(0xFFEAF6F3, observe_poll)
        session.schedule_key({"key": "MENU"})
        session._advance_ticks(700)
        self.assertEqual(session.status, "max_steps")
        self.assertEqual(session.mem.read_u8(0x4D9D8), 0)
        self.assertEqual(session.mem.read_u8(0x8A504) & 0x20, 0)
        self.assertEqual(session.mem.read_bytes(0x4BE1E, 5), bytes(5))
        self.assertTrue(visits and visits[-1] > session.ticks - 50)
        self.assertTrue(before != session.frame_raw(), "MENU should redraw after speech stops")


if __name__ == "__main__":
    unittest.main()
