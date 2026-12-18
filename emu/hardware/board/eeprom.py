"""256 KiB page-interleaved I2C EEPROM slave (IC31/IC32: dual Giantec GT24C1024) on GPIO."""

from __future__ import annotations

import os
from enum import Enum, auto
from pathlib import Path

from emu.hardware.onchip.gpio import PORT1, GpioController

EEPROM_SIZE = 256 * 1024
CHIP_SIZE = 128 * 1024
PAGE_SIZE = 64

SCL_PIN = 5
SDA_PIN = 4
SCL_MASK = 1 << SCL_PIN
SDA_MASK = 1 << SDA_PIN


def phys_to_logical(phys: int) -> int:
    """Map 18-bit physical I2C address to 64-byte page-interleaved logical offset."""
    return ((phys & 0x1FFC0) << 1) | (((phys >> 17) & 1) << 6) | (phys & 0x3F)


class _I2cState(Enum):
    IDLE = auto()
    RX_CTRL = auto()
    TX_ACK = auto()
    RX_ADDR_HI = auto()
    RX_ADDR_LO = auto()
    RX_DATA = auto()
    TX_DATA = auto()
    RX_ACK = auto()


class Eeprom24xxDevice:
    """Bit-banged 256 KiB page-interleaved I2C EEPROM attached to PORT1."""

    def __init__(
        self,
        data: bytearray,
        *,
        eeprom_path: Path | None = None,
    ) -> None:
        self.data = data
        self.eeprom_path = eeprom_path
        self.writes = 0
        self.reads = 0
        self.split_paths: dict[str, Path] = {}

        self._gpio: GpioController | None = None
        self._state = _I2cState.IDLE
        self._next_state = _I2cState.IDLE

        self._shift_reg = 0
        self._bit_count = 0
        self._tx_byte = 0xFF

        self._bank = 0
        self._addr_hi = 0
        self._phys_addr = 0
        self._page_base = 0
        self._page_offset = 0
        self._write_buf: list[tuple[int, int]] = []

        self._ack_sampled = False
        self._master_acked = False

        self._in_slave_drive = False
        self._slave_driving_low = False

    def install(self, gpio: GpioController) -> None:
        """Attach EEPROM SDA/SCL watchers to PORT1 and enable SDA pull-up."""
        self._gpio = gpio
        gpio.set_default_pull(PORT1, SDA_MASK, True)
        gpio.watch_pin(PORT1, SCL_PIN, self._on_scl_change)
        gpio.watch_pin(PORT1, SDA_PIN, self._on_sda_change)

    def reset(self) -> None:
        """Reset I2C state machine and discard uncommitted writes; keep data."""
        self._state = _I2cState.IDLE
        self._next_state = _I2cState.IDLE
        self._shift_reg = 0
        self._bit_count = 0
        self._tx_byte = 0xFF
        self._write_buf.clear()
        self._ack_sampled = False
        self._master_acked = False
        self._set_sda(None)

    def _set_sda(self, level: int | None) -> None:
        self._slave_driving_low = level == 0
        if self._gpio is None:
            return
        self._in_slave_drive = True
        try:
            self._gpio.set_external_input(PORT1, SDA_PIN, level)
        finally:
            self._in_slave_drive = False

    def _read_current_byte(self) -> int:
        self.reads += 1
        logical = phys_to_logical(self._phys_addr)
        if 0 <= logical < len(self.data):
            return self.data[logical]
        return 0xFF

    def _drive_tx_bit(self) -> None:
        bit = (self._tx_byte >> (7 - self._bit_count)) & 1
        self._set_sda(0 if bit == 0 else None)

    def _persist_write_buf(self) -> None:
        if self.split_paths:
            key = "ic32" if self._write_buf[0][0] & 0x20000 else "ic31"
            if key in self.split_paths:
                with self.split_paths[key].open("r+b") as f:
                    for address, byte in self._write_buf:
                        f.seek(address & 0x1FFFF)
                        f.write(bytes([byte]))
            return
        if self.eeprom_path is None or not self._write_buf:
            return

        logical_writes: dict[int, int] = {}
        for phys, byte in self._write_buf:
            logical_writes[phys_to_logical(phys)] = byte & 0xFF

        sorted_offsets = sorted(logical_writes)
        ranges: list[tuple[int, bytearray]] = []
        start = sorted_offsets[0]
        buf = bytearray([logical_writes[start]])
        prev = start
        for off in sorted_offsets[1:]:
            if off == prev + 1:
                buf.append(logical_writes[off])
            else:
                ranges.append((start, buf))
                start = off
                buf = bytearray([logical_writes[off]])
            prev = off
        ranges.append((start, buf))

        max_end = sorted_offsets[-1] + 1
        mode = "r+b" if self.eeprom_path.exists() else "wb"
        with open(self.eeprom_path, mode) as f:
            f.seek(0, os.SEEK_END)
            file_len = f.tell()
            if max_end > file_len:
                f.write(b"\xFF" * (max_end - file_len))
            for r_start, r_data in ranges:
                f.seek(r_start)
                f.write(r_data)
            f.flush()

    def _commit_write_buf(self) -> None:
        if not self._write_buf:
            return
        # Persist first so any I/O error leaves _write_buf uncommitted.
        self._persist_write_buf()
        for phys, byte in self._write_buf:
            logical = phys_to_logical(phys)
            if 0 <= logical < len(self.data):
                self.data[logical] = byte & 0xFF
        self.writes += len(self._write_buf)
        self._write_buf.clear()

    def _on_sda_change(self, port: int, pin: int, old_lvl: int, new_lvl: int) -> None:
        if self._in_slave_drive or self._gpio is None:
            return
        scl = self._gpio.read_pin(PORT1, SCL_PIN)
        if scl != 1:
            return

        if old_lvl == 1 and new_lvl == 0:
            # START or Repeated START (only when slave is not driving SDA)
            if not self._slave_driving_low:
                self._state = _I2cState.RX_CTRL
                self._shift_reg = 0
                self._bit_count = 0
                self._ack_sampled = False
                self._master_acked = False
                self._set_sda(None)
        elif old_lvl == 0 and new_lvl == 1:
            # STOP
            self._set_sda(None)
            self._state = _I2cState.IDLE
            self._commit_write_buf()

    def _on_scl_change(self, port: int, pin: int, old_lvl: int, new_lvl: int) -> None:
        if self._gpio is None or self._state == _I2cState.IDLE:
            return

        if old_lvl == 0 and new_lvl == 1:
            self._on_scl_rising()
        elif old_lvl == 1 and new_lvl == 0:
            self._on_scl_falling()

    def _on_scl_rising(self) -> None:
        assert self._gpio is not None
        state = self._state

        if state in (_I2cState.RX_CTRL, _I2cState.RX_ADDR_HI, _I2cState.RX_ADDR_LO, _I2cState.RX_DATA):
            sda = self._gpio.read_pin(PORT1, SDA_PIN)
            self._shift_reg = ((self._shift_reg << 1) | sda) & 0xFF
            self._bit_count += 1
        elif state == _I2cState.TX_DATA:
            self._bit_count += 1
        elif state == _I2cState.RX_ACK:
            sda = self._gpio.read_pin(PORT1, SDA_PIN)
            self._master_acked = sda == 0
            self._ack_sampled = True

    def _on_scl_falling(self) -> None:
        state = self._state

        if state == _I2cState.RX_CTRL:
            if self._bit_count == 8:
                ctrl = self._shift_reg
                if (ctrl & 0xF8) == 0xA0:
                    self._bank = (ctrl & 0x06) >> 1
                    is_read = bool(ctrl & 1)
                    if not is_read:
                        self._write_buf.clear()
                        self._next_state = _I2cState.RX_ADDR_HI
                    else:
                        self._phys_addr = (self._bank << 16) | (self._phys_addr & 0xFFFF)
                        self._next_state = _I2cState.TX_DATA
                    self._set_sda(0)
                    self._state = _I2cState.TX_ACK
                else:
                    self._set_sda(None)
                    self._state = _I2cState.IDLE
        elif state == _I2cState.TX_ACK:
            if self._next_state == _I2cState.TX_DATA:
                self._tx_byte = self._read_current_byte()
                self._bit_count = 0
                self._drive_tx_bit()
                self._state = _I2cState.TX_DATA
            else:
                self._set_sda(None)
                self._shift_reg = 0
                self._bit_count = 0
                self._state = self._next_state
        elif state == _I2cState.RX_ADDR_HI:
            if self._bit_count == 8:
                self._addr_hi = self._shift_reg
                self._set_sda(0)
                self._next_state = _I2cState.RX_ADDR_LO
                self._state = _I2cState.TX_ACK
        elif state == _I2cState.RX_ADDR_LO:
            if self._bit_count == 8:
                addr_lo = self._shift_reg
                self._phys_addr = (self._bank << 16) | (self._addr_hi << 8) | addr_lo
                self._page_base = self._phys_addr & ~0x3F
                self._page_offset = self._phys_addr & 0x3F
                self._write_buf = []
                self._set_sda(0)
                self._next_state = _I2cState.RX_DATA
                self._state = _I2cState.TX_ACK
        elif state == _I2cState.RX_DATA:
            if self._bit_count == 8:
                phys = self._page_base | self._page_offset
                self._write_buf.append((phys, self._shift_reg))
                self._page_offset = (self._page_offset + 1) & 0x3F
                self._set_sda(0)
                self._next_state = _I2cState.RX_DATA
                self._state = _I2cState.TX_ACK
        elif state == _I2cState.TX_DATA:
            if self._bit_count < 8:
                self._drive_tx_bit()
            else:
                self._set_sda(None)
                self._ack_sampled = False
                self._master_acked = False
                self._state = _I2cState.RX_ACK
        elif state == _I2cState.RX_ACK:
            if self._ack_sampled:
                if self._master_acked:
                    self._phys_addr = (self._phys_addr & 0x20000) | (
                        (self._phys_addr + 1) & 0x1FFFF
                    )
                    self._tx_byte = self._read_current_byte()
                    self._bit_count = 0
                    self._drive_tx_bit()
                    self._state = _I2cState.TX_DATA
                else:
                    self._set_sda(None)
                    self._state = _I2cState.IDLE
