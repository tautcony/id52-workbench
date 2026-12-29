"""Phase 3 bit-bang peripheral unit tests (Sub-CPU, 24xx EEPROM, RX-8130CE RTC)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from emu.core.memory import MemoryBus
from emu.hardware.board.eeprom import (
    EEPROM_SIZE,
    Eeprom24xxDevice,
    phys_to_logical,
)
from emu.hardware.board.eeprom import SCL_PIN as EEP_SCL_PIN
from emu.hardware.board.eeprom import SDA_PIN as EEP_SDA_PIN
from emu.hardware.board.rtc import (
    RX8130_ADDR,
    CalendarClock,
)
from emu.hardware.board.rtc import SCL_PIN as RTC_SCL_PIN
from emu.hardware.board.rtc import SCL_PORT as RTC_SCL_PORT
from emu.hardware.board.rtc import SDA_PIN as RTC_SDA_PIN
from emu.hardware.board.rtc import SDA_PORT as RTC_SDA_PORT
from emu.hardware.board.subcpu import (
    ENCODER_OFFSET,
    FRAME_END,
    FRAME_START,
    PIN_ACK,
    PIN_CLK,
    PIN_MISO,
    PIN_MOSI,
    PIN_REQ,
    SubCpuDevice,
    encode_frame,
    escape_payload,
    unescape_payload,
)
from emu.hardware.onchip.gpio import GPIO_BASE, PORT1, PORT6, PORTG, GpioController
from emu.hardware.onchip.icu import Icu


def _set_pin_output(mem: MemoryBus, port: int, pin: int, level: int) -> None:
    pdr_addr = GPIO_BASE + 0x00 + port
    podr_addr = GPIO_BASE + 0x20 + port
    mask = 1 << pin
    podr = mem.read_u8(podr_addr)
    if level:
        podr |= mask
    else:
        podr &= ~mask
    mem.write_u8(podr_addr, podr)
    mem.write_u8(pdr_addr, mem.read_u8(pdr_addr) | mask)


def _set_pin_input(mem: MemoryBus, port: int, pin: int) -> None:
    pdr_addr = GPIO_BASE + 0x00 + port
    mem.write_u8(pdr_addr, mem.read_u8(pdr_addr) & ~(1 << pin))


class _I2cMasterHelper:
    """Bit-bang I2C master driving open-drain SCL/SDA via GPIO registers."""

    def __init__(
        self,
        mem: MemoryBus,
        gpio: GpioController,
        scl_port: int,
        scl_pin: int,
        sda_port: int,
        sda_pin: int,
    ) -> None:
        self.mem = mem
        self.gpio = gpio
        self.scl_port = scl_port
        self.scl_pin = scl_pin
        self.sda_port = sda_port
        self.sda_pin = sda_pin
        # Idle HIGH: SCL driven high, SDA released (input with pull-up).
        self.scl(1)
        self.sda_release()

    def scl(self, level: int) -> None:
        _set_pin_output(self.mem, self.scl_port, self.scl_pin, level)

    def sda_low(self) -> None:
        _set_pin_output(self.mem, self.sda_port, self.sda_pin, 0)

    def sda_release(self) -> None:
        _set_pin_input(self.mem, self.sda_port, self.sda_pin)

    def sda_read(self) -> int:
        return self.gpio.read_pin(self.sda_port, self.sda_pin)

    def start(self) -> None:
        self.sda_release()
        self.scl(1)
        self.sda_low()
        self.scl(0)

    def repeated_start(self) -> None:
        self.sda_release()
        self.scl(1)
        self.sda_low()
        self.scl(0)

    def stop(self) -> None:
        self.sda_low()
        self.scl(1)
        self.sda_release()

    def write_byte(self, byte: int) -> bool:
        """Write 8 bits MSB-first and return True if slave ACKed (SDA=0)."""
        for i in range(7, -1, -1):
            if (byte >> i) & 1:
                self.sda_release()
            else:
                self.sda_low()
            self.scl(1)
            self.scl(0)
        self.sda_release()
        self.scl(1)
        ack = self.sda_read() == 0
        self.scl(0)
        return ack

    def read_byte(self, *, ack: bool) -> int:
        """Read 8 bits MSB-first and send ACK (ack=True) or NACK (ack=False)."""
        self.sda_release()
        val = 0
        for _ in range(8):
            self.scl(1)
            val = (val << 1) | self.sda_read()
            self.scl(0)
        if ack:
            self.sda_low()
        else:
            self.sda_release()
        self.scl(1)
        self.scl(0)
        self.sda_release()
        return val


class SubCpuBitBangTests(unittest.TestCase):
    def _make_bus(self, *, connected: bool = True) -> tuple[MemoryBus, GpioController, SubCpuDevice]:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        gpio = GpioController()
        gpio.install(mem)
        gpio.set_default_pull(PORTG, 0xFF, True)
        subcpu = SubCpuDevice(connected=connected)
        subcpu.install(gpio)
        # Master idles REQ=1, CLK=1, MOSI=1
        _set_pin_output(mem, PORT6, PIN_REQ, 1)
        _set_pin_output(mem, PORT6, PIN_CLK, 1)
        _set_pin_output(mem, PORT6, PIN_MOSI, 1)
        return mem, gpio, subcpu

    def _master_tx(self, mem: MemoryBus, gpio: GpioController, frame: bytes) -> bool:
        _set_pin_output(mem, PORT6, PIN_REQ, 0)
        if gpio.read_pin(PORTG, PIN_ACK) != 0:
            _set_pin_output(mem, PORT6, PIN_REQ, 1)
            return False
        for byte in frame:
            for bit_idx in range(8):
                _set_pin_output(mem, PORT6, PIN_CLK, 0)
                _set_pin_output(mem, PORT6, PIN_MOSI, (byte >> bit_idx) & 1)
                _set_pin_output(mem, PORT6, PIN_CLK, 1)
        _set_pin_output(mem, PORT6, PIN_MOSI, 1)
        _set_pin_output(mem, PORT6, PIN_REQ, 1)
        return True

    def _master_rx(self, mem: MemoryBus, gpio: GpioController, max_bytes: int = 128) -> bytes:
        self.assertEqual(gpio.read_pin(PORTG, PIN_MISO), 0, "Expected slave MISO low (RX-REQ)")
        _set_pin_output(mem, PORT6, PIN_MOSI, 0)
        out = bytearray()
        for _ in range(max_bytes):
            byte = 0
            for bit_idx in range(8):
                _set_pin_output(mem, PORT6, PIN_CLK, 0)
                bit = gpio.read_pin(PORTG, PIN_MISO)
                _set_pin_output(mem, PORT6, PIN_CLK, 1)
                byte |= bit << bit_idx
            out.append(byte)
            if byte == FRAME_END:
                break
        _set_pin_output(mem, PORT6, PIN_MOSI, 1)
        return bytes(out)

    def test_tx_rx_bitbang_round_trip(self) -> None:
        mem, gpio, subcpu = self._make_bus()
        # Pure PLL/control writes without TX_REG[0x29..0x2B] request bits do not queue an RX status frame.
        pll_frame = encode_frame(0x00, b"\x01\x02\x03")
        self.assertTrue(self._master_tx(mem, gpio, pll_frame))
        self.assertEqual(subcpu.tx_frames, 1)
        self.assertEqual(subcpu.last_tx_frame, pll_frame)
        self.assertEqual(gpio.read_pin(PORTG, PIN_MISO), 1)

        tx_frame = encode_frame(0x29, b"\x03")
        self.assertTrue(self._master_tx(mem, gpio, tx_frame))
        self.assertEqual(subcpu.tx_frames, 2)
        self.assertEqual(subcpu.last_tx_frame, tx_frame)
        self.assertEqual(gpio.read_pin(PORTG, PIN_ACK), 1)

        rx_raw = self._master_rx(mem, gpio)
        self.assertEqual(subcpu.rx_frames, 1)
        self.assertEqual(rx_raw[0], FRAME_START)
        self.assertEqual(rx_raw[1], 0x00)
        self.assertEqual(rx_raw[-1], FRAME_END)
        payload = unescape_payload(rx_raw[2:-1])
        self.assertEqual(len(payload), 53)
        self.assertEqual(payload[0:6], b"302E00")
        self.assertEqual(payload[6:12], b"010000")
        self.assertEqual(payload[50:53], b"\x1F\x01\x0C")
        self.assertEqual(gpio.read_pin(PORTG, PIN_MISO), 1)

    def test_selective_status_slices_match_stm32l051(self) -> None:
        mem, gpio, subcpu = self._make_bus()
        subcpu.key_columns = 0xFF
        # TX_REG[0x29].bit1 requests only offsets 48..52 with payload[50] masked to 5 bits (& 0x1F).
        self.assertTrue(self._master_tx(mem, gpio, encode_frame(0x29, b"\x02")))
        rx_in = self._master_rx(mem, gpio)
        self.assertEqual(rx_in[1], ENCODER_OFFSET)
        self.assertEqual(unescape_payload(rx_in[2:-1]), b"\x00\x00\x1F\x01\x0C")

        # TX_REG[0x2B].bit3 requests only ADC offset 46..47 without resending payload[48..52].
        self.assertTrue(self._master_tx(mem, gpio, encode_frame(0x2B, b"\x08")))
        rx_adc = self._master_rx(mem, gpio)
        self.assertEqual(rx_adc[1], 46)
        self.assertEqual(unescape_payload(rx_adc[2:-1]), b"\x0C\x00")

    def test_escape_0xfb_to_0xff(self) -> None:
        raw = bytes([0x00, 0xFA, 0xFB, 0xFC, 0xFD, 0xFE, 0xFF, 0x42])
        escaped = escape_payload(raw)
        self.assertEqual(
            escaped,
            bytes([0x00, 0xFA, 0xFF, 0x0B, 0xFF, 0x0C, 0xFF, 0x0D, 0xFF, 0x0E, 0xFF, 0x0F, 0x42]),
        )
        self.assertEqual(unescape_payload(escaped), raw)

    def test_adjust_encoder_255_to_0_wrap(self) -> None:
        mem, gpio, subcpu = self._make_bus()
        # Decrement DIAL from 0 -> 255, then increment 255 -> 0.
        subcpu.adjust_encoder(0, -1)
        self.assertEqual(subcpu.encoders[0], 255)
        frame1 = self._master_rx(mem, gpio)
        self.assertEqual(frame1[0], FRAME_START)
        self.assertEqual(frame1[1], ENCODER_OFFSET)
        self.assertEqual(unescape_payload(frame1[2:-1]), bytes([255, 0]))

        subcpu.adjust_encoder(0, 1)
        self.assertEqual(subcpu.encoders[0], 0)
        frame2 = self._master_rx(mem, gpio)
        self.assertEqual(unescape_payload(frame2[2:-1]), bytes([0, 0]))

        # VOL encoder wrap 254 -> 1
        subcpu.adjust_encoder(1, -2)
        self.assertEqual(subcpu.encoders[1], 254)
        _ = self._master_rx(mem, gpio)
        subcpu.adjust_encoder(1, 3)
        self.assertEqual(subcpu.encoders[1], 1)
        frame3 = self._master_rx(mem, gpio)
        self.assertEqual(unescape_payload(frame3[2:-1]), bytes([0, 1]))

    def test_disconnected_timeout(self) -> None:
        mem, gpio, subcpu = self._make_bus(connected=False)
        tx_frame = encode_frame(0x00, b"\x01")
        self.assertFalse(self._master_tx(mem, gpio, tx_frame))
        self.assertEqual(subcpu.tx_frames, 0)
        self.assertEqual(gpio.read_pin(PORTG, PIN_ACK), 1)

    def test_coalesces_pending_status_frames_keeping_latest_key_columns(self) -> None:
        mem, gpio, subcpu = self._make_bus()
        subcpu.adjust_encoder(0, 1)
        subcpu.key_columns = 0xF7
        self.assertTrue(self._master_tx(mem, gpio, encode_frame(0x29, b"\x01")))
        subcpu.key_columns = 0xFB
        self.assertTrue(self._master_tx(mem, gpio, encode_frame(0x29, b"\x02")))
        self.assertEqual(len(subcpu._rx_queue), 2)

        enc_raw = self._master_rx(mem, gpio)
        self.assertEqual(enc_raw[1], ENCODER_OFFSET)
        self.assertEqual(unescape_payload(enc_raw[2:-1]), bytes([1, 0]))

        status_raw = self._master_rx(mem, gpio)
        self.assertEqual(status_raw[1], 0x00)
        payload = unescape_payload(status_raw[2:-1])
        self.assertEqual(payload[50], 0x1B)
        self.assertEqual(gpio.read_pin(PORTG, PIN_MISO), 1)


class Eeprom24xxTests(unittest.TestCase):
    def _make_eeprom(
        self,
        *,
        data: bytearray | None = None,
        eeprom_path: Path | None = None,
    ) -> tuple[MemoryBus, GpioController, Eeprom24xxDevice, _I2cMasterHelper]:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        gpio = GpioController()
        gpio.install(mem)
        buf = data if data is not None else bytearray(b"\xff" * EEPROM_SIZE)
        dev = Eeprom24xxDevice(buf, eeprom_path=eeprom_path)
        dev.install(gpio)
        i2c = _I2cMasterHelper(mem, gpio, PORT1, EEP_SCL_PIN, PORT1, EEP_SDA_PIN)
        return mem, gpio, dev, i2c

    def _i2c_write(self, i2c: _I2cMasterHelper, phys: int, payload: bytes, *, stop: bool = True) -> None:
        bank = (phys >> 16) & 0x03
        ctrl = 0xA0 | (bank << 1)
        i2c.start()
        self.assertTrue(i2c.write_byte(ctrl))
        self.assertTrue(i2c.write_byte((phys >> 8) & 0xFF))
        self.assertTrue(i2c.write_byte(phys & 0xFF))
        for b in payload:
            self.assertTrue(i2c.write_byte(b))
        if stop:
            i2c.stop()

    def _i2c_read(self, i2c: _I2cMasterHelper, phys: int, length: int) -> bytes:
        bank = (phys >> 16) & 0x03
        ctrl_w = 0xA0 | (bank << 1)
        ctrl_r = ctrl_w | 1
        i2c.start()
        self.assertTrue(i2c.write_byte(ctrl_w))
        self.assertTrue(i2c.write_byte((phys >> 8) & 0xFF))
        self.assertTrue(i2c.write_byte(phys & 0xFF))
        i2c.repeated_start()
        self.assertTrue(i2c.write_byte(ctrl_r))
        out = bytearray()
        for idx in range(length):
            out.append(i2c.read_byte(ack=(idx + 1 < length)))
        i2c.stop()
        return bytes(out)

    def test_four_banks_boundaries_and_repeated_start(self) -> None:
        _mem, _gpio, dev, i2c = self._make_eeprom()
        # Write distinct values at the same low offset across all 4 x 64 KiB banks.
        for bank, val in ((0, 0x11), (1, 0x22), (2, 0x33), (3, 0x44)):
            phys = (bank << 16) | 0x0015
            self._i2c_write(i2c, phys, bytes([val]))
        for bank, val in ((0, 0x11), (1, 0x22), (2, 0x33), (3, 0x44)):
            phys = (bank << 16) | 0x0015
            self.assertEqual(self._i2c_read(i2c, phys, 1), bytes([val]))
            self.assertEqual(dev.data[phys_to_logical(phys)], val)

        # Boundary 0xFFFF / 0x10000 and end 0x3FFFF.
        self._i2c_write(i2c, 0x0FFFF, b"\xA5")
        self._i2c_write(i2c, 0x10000, b"\x5A")
        self._i2c_write(i2c, 0x3FFFF, b"\xEE")
        self.assertEqual(self._i2c_read(i2c, 0x0FFFF, 2), b"\xA5\x5A")
        self.assertEqual(self._i2c_read(i2c, 0x3FFFF, 1), b"\xEE")

    def test_64_byte_page_wrap(self) -> None:
        _mem, _gpio, _dev, i2c = self._make_eeprom()
        # Start at offset 62 in page 0; writing 4 bytes writes 62, 63, 0, 1.
        self._i2c_write(i2c, 0x0003E, b"\xDE\xAD\xBE\xEF")
        self.assertEqual(self._i2c_read(i2c, 0x0003E, 2), b"\xDE\xAD")
        self.assertEqual(self._i2c_read(i2c, 0x00000, 2), b"\xBE\xEF")
        # Byte 64 (next page) must remain untouched (0xFF).
        self.assertEqual(self._i2c_read(i2c, 0x00040, 1), b"\xFF")

    def test_last_byte_nack_releases_bus(self) -> None:
        _mem, _gpio, _dev, i2c = self._make_eeprom()
        self._i2c_write(i2c, 0x00000, b"\x12\x34\x56")
        # Read 2 bytes, NACK on 2nd byte -> slave goes IDLE and releases SDA.
        self.assertEqual(self._i2c_read(i2c, 0x00000, 2), b"\x12\x34")
        self.assertEqual(i2c.sda_read(), 1)
        # Subsequent read still works cleanly.
        self.assertEqual(self._i2c_read(i2c, 0x00002, 1), b"\x56")

    def test_aborted_write_before_stop_does_not_mutate_or_persist(self) -> None:
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            path = Path(tmp) / "eeprom.bin"
            path.write_bytes(b"\xff" * EEPROM_SIZE)
            _mem, _gpio, dev, i2c = self._make_eeprom(eeprom_path=path)

            # Write without STOP, then issue a repeated START (or reset) -> must not commit.
            self._i2c_write(i2c, 0x00010, b"\x77\x88", stop=False)
            self.assertEqual(dev.writes, 0)
            self.assertEqual(dev.data[phys_to_logical(0x00010)], 0xFF)

            # Abort by starting a new write transaction to a different address without STOPing first.
            i2c.repeated_start()
            self.assertTrue(i2c.write_byte(0xA0))
            dev.reset()
            self.assertEqual(dev.writes, 0)
            self.assertEqual(dev.data[phys_to_logical(0x00010)], 0xFF)
            self.assertEqual(path.read_bytes()[phys_to_logical(0x00010)], 0xFF)

    def test_temp_file_persistence_across_rebuild(self) -> None:
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            path = Path(tmp) / "eeprom.bin"
            path.write_bytes(b"\xff" * EEPROM_SIZE)
            _mem, _gpio, dev1, i2c1 = self._make_eeprom(eeprom_path=path)
            self._i2c_write(i2c1, 0x20123, b"\xCA\xFE")
            self.assertEqual(dev1.writes, 2)

            # Rebuild a fresh Eeprom24xxDevice from the persisted file.
            reloaded = bytearray(path.read_bytes())
            _mem2, _gpio2, _dev2, i2c2 = self._make_eeprom(data=reloaded, eeprom_path=path)
            self.assertEqual(self._i2c_read(i2c2, 0x20123, 2), b"\xCA\xFE")


class Rx8130RtcTests(unittest.TestCase):
    def _make_rtc(
        self,
        start: datetime,
    ) -> tuple[MemoryBus, GpioController, Icu, CalendarClock, list[int], _I2cMasterHelper]:
        mem = MemoryBus(b"\x00" * 0x100, b"")
        gpio = GpioController()
        gpio.install(mem)
        icu = Icu()
        icu.install(mem)
        ticks = [0]
        rtc = CalendarClock(start)
        rtc.install(mem, lambda: ticks[0], icu=icu, gpio=gpio)
        i2c = _I2cMasterHelper(mem, gpio, RTC_SCL_PORT, RTC_SCL_PIN, RTC_SDA_PORT, RTC_SDA_PIN)
        return mem, gpio, icu, rtc, ticks, i2c

    def _rtc_write_regs(self, i2c: _I2cMasterHelper, reg: int, data: bytes, *, stop: bool = True) -> None:
        i2c.start()
        self.assertTrue(i2c.write_byte((RX8130_ADDR << 1) | 0))
        self.assertTrue(i2c.write_byte(reg))
        for b in data:
            self.assertTrue(i2c.write_byte(b))
        if stop:
            i2c.stop()

    def _rtc_read_regs(self, i2c: _I2cMasterHelper, reg: int, length: int) -> bytes:
        i2c.start()
        self.assertTrue(i2c.write_byte((RX8130_ADDR << 1) | 0))
        self.assertTrue(i2c.write_byte(reg))
        i2c.repeated_start()
        self.assertTrue(i2c.write_byte((RX8130_ADDR << 1) | 1))
        out = bytearray()
        for idx in range(length):
            out.append(i2c.read_byte(ack=(idx + 1 < length)))
        i2c.stop()
        return bytes(out)

    def test_i2c_read_write_bcd_and_commit_on_stop(self) -> None:
        _mem, _gpio, _icu, rtc, _ticks, i2c = self._make_rtc(datetime(2023, 5, 1, 12, 0, 0))
        # Read initial BCD 0x10..0x16: sec=00, min=00, hr=12, wk, day=01, mon=05, yr=23
        regs = self._rtc_read_regs(i2c, 0x10, 7)
        self.assertEqual(regs[0], 0x00)
        self.assertEqual(regs[1], 0x00)
        self.assertEqual(regs[2], 0x12)
        self.assertEqual(regs[4], 0x01)
        self.assertEqual(regs[5], 0x05)
        self.assertEqual(regs[6], 0x23)

        # Write new time 2025-11-23 18:45:30 without STOP -> not committed yet.
        self._rtc_write_regs(
            i2c,
            0x10,
            bytes([0x30, 0x45, 0x18, 0x01, 0x23, 0x11, 0x25]),
            stop=False,
        )
        self.assertEqual(rtc.now(), datetime(2023, 5, 1, 12, 0, 0))

        # STOP commits the new time.
        i2c.stop()
        self.assertEqual(rtc.now(), datetime(2025, 11, 23, 18, 45, 30))
        regs2 = self._rtc_read_regs(i2c, 0x10, 7)
        self.assertEqual(regs2[:3], bytes([0x30, 0x45, 0x18]))
        self.assertEqual(regs2[4:7], bytes([0x23, 0x11, 0x25]))

    def test_midnight_leap_day_rollover(self) -> None:
        _mem, _gpio, _icu, _rtc, ticks, i2c = self._make_rtc(datetime(2024, 2, 28, 23, 59, 59))
        ticks[0] = 1000  # +1 second -> 2024-02-29 00:00:00
        regs = self._rtc_read_regs(i2c, 0x10, 7)
        self.assertEqual(regs[0], 0x00)  # sec
        self.assertEqual(regs[1], 0x00)  # min
        self.assertEqual(regs[2], 0x00)  # hour
        self.assertEqual(regs[4], 0x29)  # day
        self.assertEqual(regs[5], 0x02)  # month
        self.assertEqual(regs[6], 0x24)  # year

    def test_uie_1hz_icu_ir64_and_soft_reset_preserves_time(self) -> None:
        _mem, _gpio, icu, rtc, ticks, i2c = self._make_rtc(datetime(2024, 6, 15, 10, 20, 30))
        self.assertEqual(icu.ir[64], 0)

        # Advance 1 second with UIE=1 (default) -> ICU.IR[64] latches.
        ticks[0] = 1000
        rtc.advance(ticks[0])
        self.assertEqual(icu.ir[64], 1)

        # Clear IR[64] and disable UIE (reg 0x1E = 0x00) -> no IRQ on next second.
        icu.ir[64] = 0
        self._rtc_write_regs(i2c, 0x1E, b"\x00")
        ticks[0] = 2000
        rtc.advance(ticks[0])
        self.assertEqual(icu.ir[64], 0)

        # Soft reset preserves RTC time.
        rtc.reset()
        self.assertEqual(rtc.now(ticks[0]), datetime(2024, 6, 15, 10, 20, 32))


if __name__ == "__main__":
    unittest.main()
