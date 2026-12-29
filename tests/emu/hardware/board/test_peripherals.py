"""Phase 4 peripheral unit tests: SPI Flash (DSP), KeypadMatrix, S12AD, ICU IRQ."""

from __future__ import annotations

import unittest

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
from tools.analysis.paths import FIXTURES

BUILD_DIR = FIXTURES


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

        # Idle: PORT3 side keys HIGH, Sub-CPU key_columns 0x1F (STM32L051 & 0x1F)
        self.assertEqual(gpio.read_pin(PORT3, PIN_PWR_SW), 1)
        self.assertEqual(gpio.read_pin(PORT3, PIN_SQL), 1)
        self.assertEqual(subcpu.key_columns, 0x1F)
        self.assertEqual(subcpu.build_status_payload()[50], 0x1F)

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
        # Row 1 not active yet -> columns still 0x1F
        _shift_out_16(mem, 0xFFFF)
        self.assertEqual(subcpu.key_columns, 0x1F)

        # Select row 1 (KS0) by driving bit 4 LOW.
        _shift_out_16(mem, 0xFFEF)
        self.assertEqual(subcpu.key_columns, 0x1F & ~SUB_YOBI2_BIT)
        self.assertEqual(subcpu.build_status_payload()[50], 0x1F & ~SUB_YOBI2_BIT)

        # Drive row 2 (KS1) LOW while MENU is held -> SUB_YOBI2 should return HIGH
        _shift_out_16(mem, 0xFFF7)
        self.assertEqual(subcpu.key_columns, 0x1F)

        # Press DOWN (KS1, SUBTXD) and ENT (KS1, SUBRXD) simultaneously
        keypad.press("DOWN")
        keypad.press("ENT")
        self.assertEqual(subcpu.key_columns, 0x1F & ~(SUBTXD_BIT | SUBRXD_BIT))

        # All rows are active for key detection before scanning individual rows.
        _shift_out_16(mem, 0xFFE1)
        self.assertEqual(subcpu.key_columns, 0x1F & ~(SUBTXD_BIT | SUBRXD_BIT | SUB_YOBI2_BIT))

        # Selecting row 3 leaves row 4 unselected.
        keypad.release()
        keypad.press("QUICK")
        _shift_out_16(mem, 0xFFFB)
        self.assertEqual(subcpu.key_columns, 0x1F)
        _shift_out_16(mem, 0xFFFD)
        self.assertEqual(subcpu.key_columns, 0x1F & ~SUBTXD_BIT)

        keypad.reset()
        self.assertEqual(subcpu.key_columns, 0x1F)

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


if __name__ == "__main__":
    unittest.main()
