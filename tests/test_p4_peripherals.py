"""Phase 4 peripheral unit and end-to-end tests: SPI Flash (DSP), KeypadMatrix, S12AD."""

from __future__ import annotations

import unittest
from pathlib import Path

from emu.core.memory import MemoryBus
from emu.hardware.board.dsp import DSP_VERSION_OFFSET_BACKUP, DSP_VERSION_OFFSET_PRIMARY, extract_dsp_version
from emu.hardware.board.keypad_id52 import (
    PIN_CK,
    PIN_DATA,
    PIN_LIOSTB,
    PIN_PWR_SW,
    PIN_SQL,
    SUB_YOBI2_BIT,
    SUBRXD_BIT,
    SUBTXD_BIT,
    KeypadMatrix,
)
from emu.hardware.board.spiflash import (
    SCIFA10_FRDR,
    SCIFA10_FSR,
    SCIFA10_FTDR,
    SCIFA10_SCR,
    SPI_FLASH_SIZE,
    ScifaSpiFlash,
)
from emu.hardware.board.subcpu import SubCpuDevice
from emu.hardware.onchip.adc import (
    ADCSR_ADST_BIT,
    ADDR_BASE_OFFSET,
    DEFAULT_CHANNEL_VALUE,
    S12AD0_BASE,
    S12AD1_BASE,
    S12AdController,
)
from emu.hardware.onchip.gpio import PORT1, PORT3, PORTC, PORTF, PORTG, PORTJ, GpioController
from emu.hardware.onchip.icu import Icu
from emu.runtime.session import EmuSession
from emu.utils.icf import load_eeprom_file
from tools.analysis.paths import FIXTURES

ROOT = Path(__file__).resolve().parents[1]
BUILD_DIR = FIXTURES
ICF_PATH = FIXTURES / "52_JPN_250909.icf"


def _shift_out_16(mem: MemoryBus, value: int) -> None:
    """Shift a 16-bit row mask MSB-first into PORTC.bit6/bit5 and latch on PORTJ.bit3."""
    pdr_base = 0x0008C000
    podr_base = 0x0008C020
    mem.write_u8(pdr_base + PORTC, (1 << PIN_CK) | (1 << PIN_DATA))
    mem.write_u8(pdr_base + PORTJ, 1 << PIN_LIOSTB)
    mem.write_u8(podr_base + PORTJ, 0)
    for bit in range(15, -1, -1):
        data_bit = (value >> bit) & 1
        base = (1 << PIN_DATA) if data_bit else 0
        mem.write_u8(podr_base + PORTC, base)
        mem.write_u8(podr_base + PORTC, base | (1 << PIN_CK))
        mem.write_u8(podr_base + PORTC, base)
    mem.write_u8(podr_base + PORTJ, 1 << PIN_LIOSTB)
    mem.write_u8(podr_base + PORTJ, 0)


class SpiFlashDspTests(unittest.TestCase):
    def test_extract_dsp_version_all_builds(self) -> None:
        builds = ["122", "123", "125", "126", "127"]
        found = 0
        versions: dict[str, str] = {}
        for tag in builds:
            path = BUILD_DIR / tag / "component3.bin"
            if not path.is_file():
                continue
            found += 1
            info = extract_dsp_version(path.read_bytes())
            self.assertTrue(info["valid"], f"build/tests/fixtures/{tag}: {info}")
            self.assertTrue(info["consistent"], f"build/tests/fixtures/{tag}: {info}")
            self.assertEqual(info["size"], SPI_FLASH_SIZE)
            self.assertEqual(info["warnings"], [])
            self.assertIsNotNone(info["version"])
            self.assertEqual(info["at_10020"], info["at_3ffee"])
            versions[tag] = info["version"]
        if found == 0:
            self.skipTest("No build/tests/fixtures/*/component3.bin images present")
        if "127" in versions:
            self.assertEqual(versions["127"], "3.61-000")
        if "122" in versions:
            self.assertEqual(versions["122"], "3.41-000")

    def test_extract_dsp_version_diagnostics(self) -> None:
        empty = extract_dsp_version(b"")
        self.assertFalse(empty["valid"])
        self.assertFalse(empty["consistent"])
        self.assertTrue(empty["warnings"])

        truncated = extract_dsp_version(b"\xFF" * 0x20000)
        self.assertFalse(truncated["valid"])
        self.assertTrue(any("size mismatch" in w for w in truncated["warnings"]))

        # Mismatched primary vs backup version
        img = bytearray([0xFF] * SPI_FLASH_SIZE)
        v1 = b"".join(bytes([0, ord(c)]) for c in "3.61-000")
        v2 = b"".join(bytes([0, ord(c)]) for c in "3.41-000")
        img[DSP_VERSION_OFFSET_PRIMARY : DSP_VERSION_OFFSET_PRIMARY + 16] = v1
        img[DSP_VERSION_OFFSET_BACKUP : DSP_VERSION_OFFSET_BACKUP + 16] = v2
        mismatch = extract_dsp_version(img)
        self.assertFalse(mismatch["valid"])
        self.assertFalse(mismatch["consistent"])
        self.assertEqual(mismatch["at_10020"], "3.61-000")
        self.assertEqual(mismatch["at_3ffee"], "3.41-000")
        self.assertTrue(any("mismatch" in w for w in mismatch["warnings"]))

    def test_scifa10_reset_status_and_read_3ffee(self) -> None:
        img = bytearray([0xFF] * SPI_FLASH_SIZE)
        expected = b"".join(bytes([0, ord(c)]) for c in "3.61-000")
        img[DSP_VERSION_OFFSET_BACKUP : DSP_VERSION_OFFSET_BACKUP + 16] = expected

        mem = MemoryBus(b"\x00" * 0x100, b"\x00" * 0x100)
        gpio = GpioController()
        gpio.install(mem)
        mem.write_u8(0x0008C000 + PORT1, 1 << 6)
        mem.write_u8(0x0008C020 + PORT1, 1 << 6)  # CS# high (inactive)

        flash = ScifaSpiFlash(bytes(img))
        flash.install(mem, gpio)
        mem.write_u16(SCIFA10_SCR, 0x0030)  # TE | RE

        def xfer(tx_bytes: list[int]) -> bytes:
            mem.write_u8(0x0008C020 + PORT1, 0)  # CS# low
            rx = bytearray()
            for b in tx_bytes:
                mem.write_u8(SCIFA10_FTDR, b)
                fsr = mem.read_u16(SCIFA10_FSR)
                self.assertTrue(fsr & 0x0002, "RDF should be set after TX")
                rx.append(mem.read_u8(SCIFA10_FRDR))
            mem.write_u8(0x0008C020 + PORT1, 1 << 6)  # CS# high
            return bytes(rx)

        # 0x66 Enable Reset, 0x99 Reset
        xfer([0x66])
        xfer([0x99])

        # 0x05 Read Status Register -> 0x00 (ready, not busy)
        rdsr = xfer([0x05, 0xFF])
        self.assertEqual(rdsr[1], 0x00)

        # 0x03 Read Data at 0x03FFEE (16 bytes)
        cmd = [0x03, 0x03, 0xFF, 0xEE] + [0xFF] * 16
        resp = xfer(cmd)
        self.assertEqual(resp[4:], expected)


class KeypadAndAdcTests(unittest.TestCase):
    def test_keypad_side_keys_and_shift_register_matrix(self) -> None:
        mem = MemoryBus(b"\x00" * 0x100, b"\x00" * 0x100)
        gpio = GpioController()
        gpio.install(mem)
        subcpu = SubCpuDevice()
        subcpu.install(gpio)
        keypad = KeypadMatrix()
        keypad.install(gpio, subcpu)

        # Idle: PORT3 side keys HIGH, Sub-CPU key_columns 0xFF
        self.assertEqual(gpio.read_pin(PORT3, PIN_PWR_SW), 1)
        self.assertEqual(gpio.read_pin(PORT3, PIN_SQL), 1)
        self.assertEqual(subcpu.key_columns, 0xFF)
        self.assertEqual(subcpu.build_status_payload()[50], 0xFF)

        keypad.press("PTT")
        self.assertEqual(subcpu.build_status_payload()[51], 0)
        self.assertEqual(gpio.read_pin(PORT3, PIN_PWR_SW), 1)
        keypad.release("PTT")
        self.assertEqual(subcpu.build_status_payload()[51], 1)
        keypad.press("PWR")
        self.assertEqual(gpio.read_pin(PORT3, PIN_PWR_SW), 0)
        keypad.release("PWR")
        self.assertEqual(gpio.read_pin(PORT3, PIN_PWR_SW), 1)

        # Press PWR (PORT3.bit1) and SQL (PORT3.bit5)
        keypad.press("PWR")
        keypad.press("SQL")
        self.assertEqual(gpio.read_pin(PORT3, PIN_PWR_SW), 0)
        self.assertEqual(gpio.read_pin(PORT3, PIN_SQL), 0)

        keypad.release("PWR")
        self.assertEqual(gpio.read_pin(PORT3, PIN_PWR_SW), 1)
        self.assertEqual(gpio.read_pin(PORT3, PIN_SQL), 0)
        keypad.release("SQL")
        self.assertEqual(gpio.read_pin(PORT3, PIN_SQL), 1)

        # MENU is in KS0 (row 1) on SUB_YOBI2.
        keypad.press("MENU")
        # Row 1 not active yet -> columns still 0xFF
        _shift_out_16(mem, 0xFFFF)
        self.assertEqual(subcpu.key_columns, 0xFF)

        # Select row 1 (KS0) by driving bit 4 LOW.
        _shift_out_16(mem, 0xFFEF)
        self.assertEqual(subcpu.key_columns, 0xFF & ~SUB_YOBI2_BIT)
        self.assertEqual(subcpu.build_status_payload()[50], 0xFF & ~SUB_YOBI2_BIT)

        # Drive row 2 (KS1) LOW while MENU is held -> SUB_YOBI2 should return HIGH
        _shift_out_16(mem, 0xFFF7)
        self.assertEqual(subcpu.key_columns, 0xFF)

        # Press DOWN (KS1, SUBTXD) and ENT (KS1, SUBRXD) simultaneously
        keypad.press("DOWN")
        keypad.press("ENT")
        self.assertEqual(subcpu.key_columns, 0xFF & ~(SUBTXD_BIT | SUBRXD_BIT))

        # All rows are active for key detection before scanning individual rows.
        _shift_out_16(mem, 0xFFE1)
        self.assertEqual(subcpu.key_columns, 0xFF & ~(SUBTXD_BIT | SUBRXD_BIT | SUB_YOBI2_BIT))

        # Selecting row 3 leaves row 4 unselected.
        keypad.release()
        keypad.press("QUICK")
        _shift_out_16(mem, 0xFFFB)
        self.assertEqual(subcpu.key_columns, 0xFF)
        _shift_out_16(mem, 0xFFFD)
        self.assertEqual(subcpu.key_columns, 0xFF & ~SUBTXD_BIT)

        keypad.reset()
        self.assertEqual(subcpu.key_columns, 0xFF)

    def test_s12ad_adst_auto_clear_and_channels(self) -> None:
        mem = MemoryBus(b"\x00" * 0x100, b"\x00" * 0x100)
        adc = S12AdController()
        adc.install(mem)

        # Default channel reading
        self.assertEqual(mem.read_u16(S12AD0_BASE + ADDR_BASE_OFFSET), DEFAULT_CHANNEL_VALUE)
        self.assertEqual(mem.read_u16(S12AD1_BASE + ADDR_BASE_OFFSET + 4), DEFAULT_CHANNEL_VALUE)

        # Configure custom channel values
        adc.set_channel(0, 3, 0x0A55)
        adc.set_channel(1, 7, 0x0321)
        self.assertEqual(mem.read_u16(S12AD0_BASE + ADDR_BASE_OFFSET + 3 * 2), 0x0A55)
        self.assertEqual(mem.read_u16(S12AD1_BASE + ADDR_BASE_OFFSET + 7 * 2), 0x0321)

        # Writing ADST=1 increments conversions and auto-clears ADST
        mem.write_u8(S12AD0_BASE, ADCSR_ADST_BIT | 0x10)
        self.assertEqual(adc.conversions, 1)
        self.assertEqual(mem.read_u8(S12AD0_BASE), 0x10)

        mem.write_u16(S12AD1_BASE, (ADCSR_ADST_BIT << 8) | 0x0040)
        self.assertEqual(adc.conversions, 2)
        self.assertEqual(mem.read_u16(S12AD1_BASE), 0x0040)

    def test_icu_port3_irq_triggers_on_configured_edge(self) -> None:
        mem = MemoryBus(b"\x00" * 0x100, b"\x00" * 0x100)
        gpio = GpioController()
        icu = Icu()
        gpio.install(mem)
        icu.install(mem)
        gpio.set_default_pull(PORT3, 0xFF, True)
        icu.install_gpio(gpio)

        # PMR=0 -> no IRQ even on falling edge
        icu.irqcr[1] = 0x04  # falling edge
        gpio.set_external_input(PORT3, PIN_PWR_SW, 0)
        self.assertFalse(icu.is_pending(65))
        gpio.set_external_input(PORT3, PIN_PWR_SW, 1)

        # Enable peripheral mode for P31 (IRQ1)
        gpio.pmr[PORT3] = 1 << PIN_PWR_SW
        gpio.set_external_input(PORT3, PIN_PWR_SW, 0)
        self.assertTrue(icu.is_pending(65))

        # Rising edge ignored when IRQMD=1 (falling)
        icu.clear_irq(65)
        gpio.set_external_input(PORT3, PIN_PWR_SW, 1)
        self.assertFalse(icu.is_pending(65))

    def test_backlight_off_blanks_frame_output(self) -> None:
        rom = bytearray(0x4000)
        rom[0] = 0x2E
        rom[1] = 0x00
        rom[-4:] = (0xFFFFC000).to_bytes(4, "little")
        session = EmuSession(bytes(rom), b"")

        # Write a pixel and enable panel + backlight
        session.mem.write_u16(0x0600FFFE, 0x11)  # SLPOUT
        session.mem.write_u16(0x0600FFFE, 0x29)  # DISPON
        session.mem.write_u16(0x0600FFFE, 0x2C)  # RAMWR
        session.mem.write_u16(0x0601FFFE, 0xF800)

        session.gpio.pdr[PORTG] = 1 << 7
        session.gpio.podr[PORTG] = 1 << 7
        self.assertFalse(session.tx_led_on())
        self.assertFalse(session.busy_led_on())
        self.assertFalse(session.state_dict()["tx_led_on"])
        self.assertFalse(session.state_dict()["busy_led_on"])

        session.gpio.pdr[PORTF] = 1 << 5
        session.gpio.podr[PORTF] = 1 << 5
        self.assertTrue(session.backlight_on())
        self.assertTrue(session.state_dict()["backlight_on"])
        self.assertFalse(session.tx_led_on())
        self.assertTrue(session.busy_led_on())
        self.assertTrue(session.state_dict()["busy_led_on"])
        png_on = session.frame_png()
        self.assertNotEqual(session.frame_raw(), bytes(len(session.frame_raw())))

        session.gpio.podr[PORTF] = 0
        self.assertFalse(session.busy_led_on())
        session.gpio.pdr[PORTG] |= 1 << 0
        session.gpio.podr[PORTG] |= 1 << 0
        self.assertFalse(session.tx_led_on())
        _shift_out_16(session.mem, 0x52C0)
        self.assertTrue(session.panel_powered())
        self.assertTrue(session.backlight_on())
        self.assertTrue(session.tx_led_on())
        self.assertTrue(session.state_dict()["tx_led_on"])
        self.assertEqual(session.frame_png(), png_on)
        session.gpio.podr[PORTG] = 0
        self.assertTrue(session.tx_led_on())
        _shift_out_16(session.mem, 0x0281)
        self.assertFalse(session.backlight_on())
        self.assertFalse(session.state_dict()["backlight_on"])
        self.assertFalse(session.tx_led_on())
        session.gpio.podr[PORTF] = 1 << 5
        session.cpu.waiting = True
        self.assertFalse(session.panel_powered())
        self.assertFalse(session.tx_led_on())
        self.assertFalse(session.busy_led_on())
        session.cpu.waiting = False
        # Transflective color LCD remains visible (dimmed in UI) with backlight off.
        self.assertTrue(session.display_visible())
        self.assertNotEqual(session.frame_raw(), bytes(len(session.frame_raw())))
        self.assertEqual(session.frame_png(), png_on)
        # Turning the LCD panel off (DISPOFF) blanks frame output.
        session.mem.write_u16(0x0600FFFE, 0x28)  # DISPOFF
        self.assertFalse(session.display_visible())
        self.assertEqual(session.frame_raw(), bytes(len(session.frame_raw())))
        self.assertNotEqual(session.frame_png(), png_on)


class EndToEndHardwareDspTests(unittest.TestCase):
    def setUp(self) -> None:
        rom_path = BUILD_DIR / "127" / "component1.bin"
        ext_path = BUILD_DIR / "127" / "component4.bin"
        dsp_127_path = BUILD_DIR / "127" / "component3.bin"
        if not (rom_path.is_file() and ext_path.is_file() and dsp_127_path.is_file() and ICF_PATH.is_file()):
            self.skipTest("build/tests/fixtures/127 firmware images or 52_JPN_250909.icf not available")
        self.rom = rom_path.read_bytes()
        self.ext = ext_path.read_bytes()
        self.dsp_127 = dsp_127_path.read_bytes()
        self.eeprom = load_eeprom_file(ICF_PATH)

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
        dsp_122_path = BUILD_DIR / "122" / "component3.bin"
        if not dsp_122_path.is_file():
            self.skipTest("build/tests/fixtures/122/component3.bin not available")
        dsp_122 = dsp_122_path.read_bytes()

        session = EmuSession(self.rom, self.ext, eeprom=self.eeprom, dsp_rom=dsp_122)
        self.assertNotIn(0xFFEAD7C2, session.hooks._hooks)
        session._advance_ticks(600)

        # Must read the actual 1.22 DSP version from SPI flash, NOT patched to 3.61-000
        dsp_ver = session.mem.read_bytes(0x4BD50, 9)
        self.assertEqual(dsp_ver, b"3.41-000\x00")
        diag = session.device_diagnostics()
        self.assertEqual(diag["dsp"]["version"], "3.41-000")

    def test_voltage_samples_refresh_without_source_change(self) -> None:
        session = EmuSession(self.rom, self.ext, eeprom=self.eeprom, dsp_rom=self.dsp_127)
        session._advance_ticks(6500)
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
        session = EmuSession(self.rom, self.ext, eeprom=self.eeprom, dsp_rom=self.dsp_127)
        session._advance_ticks(6500)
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
        session = EmuSession(self.rom, self.ext, eeprom=self.eeprom, dsp_rom=self.dsp_127)
        session._advance_ticks(6500)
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
        session = EmuSession(self.rom, self.ext, eeprom=self.eeprom, dsp_rom=self.dsp_127)
        session._advance_ticks(6500)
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
        session = EmuSession(self.rom, self.ext, eeprom=self.eeprom, dsp_rom=self.dsp_127)
        session._advance_ticks(6500)
        self.assertTrue(session.backlight_on())
        self.assertGreater(session.state_dict()["fb_nonzero"], 0)

        # Long-press PWR -> backlight turns off (screen goes black)
        assert session.keypad is not None
        session.keypad.press("PWR")
        session._advance_ticks(1500)
        session.keypad.release("PWR")
        # POWER OFF... stays visible while firmware finishes shutdown.
        self.assertTrue(session.backlight_on())
        self.assertFalse(session.tx_led_on())
        self.assertFalse(session.busy_led_on())
        self.assertTrue(any(session.frame_raw()))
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
        self.assertGreater(session.state_dict()["fb_nonzero"], 0)


if __name__ == "__main__":
    unittest.main()
