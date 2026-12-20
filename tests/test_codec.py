"""Tests for the IC25 TI TLV320AIC3105 GPIO bit-bang I2C audio codec."""

import unittest

from emu.core.memory import MemoryBus
from emu.hardware.board.codec import (
    AIC3105_ADDR,
    REG_DAC_POWER,
    REG_LEFT_ADC_PGA,
    REG_LEFT_DAC_VOL,
    REG_LINE1L_LEFT_ADC,
    REG_LINE2L_LEFT_ADC,
    REG_PAGE_SELECT,
    REG_SW_RESET,
    SCL_PIN,
    SCL_PORT,
    SDA_PIN,
    SDA_PORT,
    Tlv320Aic3105,
)
from emu.hardware.onchip.gpio import GpioController


class _BitBangI2cMaster:
    """Drives PORT8.0 (SCL) and open-drain PORT8.2 (SDA) like ID-52 firmware."""

    def __init__(self, gpio: GpioController) -> None:
        self.gpio = gpio
        self.set_scl(1)
        self.set_sda(1)

    def set_scl(self, level: int) -> None:
        pdr = self.gpio.pdr[SCL_PORT] | (1 << SCL_PIN)
        podr = self.gpio.podr[SCL_PORT]
        if level:
            podr |= 1 << SCL_PIN
        else:
            podr &= ~(1 << SCL_PIN)
        self.gpio._write_byte(SCL_PORT, pdr)
        self.gpio._write_byte(0x20 + SCL_PORT, podr)

    def set_sda(self, level: int) -> None:
        # Open-drain style matching firmware: output-0 for low, input Hi-Z for high.
        pdr = self.gpio.pdr[SDA_PORT]
        podr = self.gpio.podr[SDA_PORT] & ~(1 << SDA_PIN)
        self.gpio._write_byte(0x20 + SDA_PORT, podr)
        if level:
            pdr &= ~(1 << SDA_PIN)
        else:
            pdr |= 1 << SDA_PIN
        self.gpio._write_byte(SDA_PORT, pdr)

    def read_sda(self) -> int:
        return self.gpio.read_pin(SDA_PORT, SDA_PIN)

    def start(self) -> None:
        self.set_sda(1)
        self.set_scl(1)
        self.set_sda(0)
        self.set_scl(0)

    def stop(self) -> None:
        self.set_sda(0)
        self.set_scl(1)
        self.set_sda(1)

    def write_byte(self, value: int) -> bool:
        for shift in range(7, -1, -1):
            self.set_sda((value >> shift) & 1)
            self.set_scl(1)
            self.set_scl(0)
        self.set_sda(1)
        self.set_scl(1)
        ack = self.read_sda() == 0
        self.set_scl(0)
        return ack

    def read_byte(self, ack: bool) -> int:
        self.set_sda(1)
        val = 0
        for _ in range(8):
            self.set_scl(1)
            val = (val << 1) | self.read_sda()
            self.set_scl(0)
        self.set_sda(0 if ack else 1)
        self.set_scl(1)
        self.set_scl(0)
        self.set_sda(1)
        return val

    def write_regs(self, reg: int, data: bytes) -> bool:
        self.start()
        if not self.write_byte((AIC3105_ADDR << 1) | 0):
            self.stop()
            return False
        if not self.write_byte(reg):
            self.stop()
            return False
        for b in data:
            if not self.write_byte(b):
                self.stop()
                return False
        self.stop()
        return True

    def read_regs(self, reg: int, count: int) -> bytes:
        self.start()
        assert self.write_byte((AIC3105_ADDR << 1) | 0)
        assert self.write_byte(reg)
        self.start()
        assert self.write_byte((AIC3105_ADDR << 1) | 1)
        out = bytearray()
        for i in range(count):
            out.append(self.read_byte(ack=(i + 1 < count)))
        self.stop()
        return bytes(out)


class Tlv320Aic3105Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.mem = MemoryBus(b"")
        self.gpio = GpioController()
        self.gpio.install(self.mem)
        self.codec = Tlv320Aic3105()
        self.codec.install(self.gpio)
        self.i2c = _BitBangI2cMaster(self.gpio)

    def test_page0_page1_multibyte_write_and_readback(self) -> None:
        self.assertFalse(self.codec.initialized)
        self.assertEqual(self.codec.dac_linear_gains(), (1.0, 1.0))
        self.assertEqual(self.codec.adc_linear_gains(), (1.0, 1.0))

        self.assertTrue(self.i2c.write_regs(REG_DAC_POWER, bytes([0xC0])))
        self.assertTrue(self.i2c.write_regs(REG_LEFT_DAC_VOL, bytes([0x00, 0x0C])))
        self.assertTrue(self.i2c.write_regs(REG_LEFT_ADC_PGA, bytes([0x15, 0x1C])))
        self.assertTrue(self.i2c.write_regs(REG_LINE1L_LEFT_ADC, bytes([0x7C, 0x20])))

        # Switch to Page 1 and write multi-byte IIR filter coefficients.
        self.assertTrue(self.i2c.write_regs(REG_PAGE_SELECT, bytes([0x01])))
        self.assertEqual(self.codec.page, 1)
        self.assertTrue(self.i2c.write_regs(0x01, bytes([0x02, 0xC4])))
        self.assertEqual(self.i2c.read_regs(0x01, 2), bytes([0x02, 0xC4]))

        # Switch back to Page 0 and verify decoded state.
        self.assertTrue(self.i2c.write_regs(REG_PAGE_SELECT, bytes([0x00])))
        self.assertEqual(self.i2c.read_regs(REG_LEFT_DAC_VOL, 2), bytes([0x00, 0x0C]))
        self.assertTrue(self.codec.left_dac_power)
        self.assertTrue(self.codec.right_dac_power)
        self.assertEqual(self.codec.left_dac_gain_db, 0.0)
        self.assertEqual(self.codec.right_dac_gain_db, -6.0)
        self.assertEqual(self.codec.left_adc_gain_db, 10.5)
        self.assertEqual(self.codec.right_adc_gain_db, 14.0)
        self.assertTrue(self.codec.left_adc_power)
        self.assertEqual(self.codec.left_input_source, "LINE2")
        self.assertEqual(self.codec.page1_writes, 2)

        dac_l, dac_r = self.codec.dac_linear_gains()
        self.assertAlmostEqual(dac_l, 1.0, places=4)
        self.assertAlmostEqual(dac_r, 0.5012, places=3)

    def test_tx_routing_software_reset_and_snapshot_roundtrip(self) -> None:
        self.assertTrue(self.i2c.write_regs(REG_LINE1L_LEFT_ADC, bytes([0x24, 0x78])))
        self.assertEqual(self.codec.left_input_source, "LINE1")

        snap = self.codec.snapshot()
        restored = Tlv320Aic3105()
        restored.restore(snap)
        self.assertEqual(restored.left_input_source, "LINE1")
        self.assertEqual(restored.i2c_writes, self.codec.i2c_writes)

        # Software reset clears registers back to datasheet defaults (muted/disconnected).
        self.assertTrue(self.i2c.write_regs(REG_SW_RESET, bytes([0x80])))
        self.assertTrue(self.codec.left_adc_mute)
        self.assertTrue(self.codec.left_dac_mute)
        self.assertFalse(self.codec.left_dac_power)
        self.assertEqual(self.codec.left_input_source, "NONE")


if __name__ == "__main__":
    unittest.main()
