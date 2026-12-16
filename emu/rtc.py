"""Epson RX-8130CE RTC (GPIO bit-bang I2C slave) and tick-driven calendar."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from enum import IntEnum

from .gpio import PORT6, PORT7, GpioController
from .hooks import HookManager
from .memory import MemoryBus

SCL_PORT = PORT7
SCL_PIN = 0
SDA_PORT = PORT6
SDA_PIN = 5

RX8130_ADDR = 0x32


class _I2cState(IntEnum):
    IDLE = 0
    ADDR = 1
    ADDR_ACK_WAIT_FALL = 2
    ADDR_ACK_WAIT_RISE = 3
    ADDR_ACK_END = 4
    RX_DATA = 5
    RX_ACK_WAIT_FALL = 6
    RX_ACK_WAIT_RISE = 7
    RX_ACK_END = 8
    TX_DATA = 9
    TX_ACK_WAIT_RISE = 10
    TX_ACK_WAIT_FALL = 11


def _to_bcd(value: int) -> int:
    return ((value // 10) << 4) | (value % 10)


def _from_bcd(value: int) -> int:
    hi = (value >> 4) & 0x0F
    lo = value & 0x0F
    if hi > 9 or lo > 9:
        raise ValueError(f"Invalid BCD byte: 0x{value:02X}")
    return hi * 10 + lo


class CalendarClock:
    """Epson RX-8130CE RTC on PORT7.bit0 (SCL) and PORT6.bit5 (SDA)."""

    def __init__(
        self,
        start: datetime | None = None,
        *,
        epoch: datetime | None = None,
    ) -> None:
        base = start if start is not None else (epoch if epoch is not None else datetime(2020, 1, 1))
        self.start = base.replace(microsecond=0)
        self.epoch_ms = 0
        self.last_second = 0
        self._icu = None
        self._ticks: Callable[[], int] | None = None
        self._last_second = 0

        self._gpio: GpioController | None = None
        self._scl = 1
        self._sda = 1
        self._in_slave_drive = False

        self._state = _I2cState.IDLE
        self._bit_count = 0
        self._shift_reg = 0
        self._rw = 0
        self._expect_reg_addr = False
        self._reg_addr = 0
        self._tx_byte = 0
        self._master_ack = False

        self._regs = bytearray(256)
        self._regs[0x1C] = 0x00
        self._regs[0x1D] = 0x00  # VLF=0, VBLF=0 (oscillator healthy)
        self._regs[0x1E] = 0x20  # UIE=1 (1 Hz update interrupt enabled)

        self._read_snapshot: dict[int, int] = {}
        self._pending_time: dict[int, int] = {}

    def _current_ticks(self, ticks_ms: int | None = None) -> int:
        if ticks_ms is not None:
            return ticks_ms
        if self._ticks is not None:
            return self._ticks()
        return self.epoch_ms

    def seconds(self, ticks: int | None = None) -> int:
        now_ticks = self._current_ticks(ticks)
        return (now_ticks - self.epoch_ms) // 1000

    def now(self, ticks_ms: int | None = None) -> datetime:
        return self.start + timedelta(seconds=self.seconds(ticks_ms))

    def read(self, ticks: int | None = None) -> bytes:
        dt = self.now(ticks)
        return bytes.fromhex(dt.strftime("%y%m%d0%w%H%M%S"))

    def write(self, data: bytes, ticks: int | None = None) -> None:
        try:
            year, month, day, _, hour, minute, second = (int(f"{b:02x}") for b in data)
            value = datetime(2000 + year, month, day, hour, minute, second)
        except ValueError:
            return
        now_ticks = self._current_ticks(ticks)
        self.start = value
        self.epoch_ms = now_ticks
        self.last_second = 0
        self._last_second = 0

    def advance(self, ticks_ms: int | None = None) -> None:
        if self._icu is not None:
            now_ticks = self._current_ticks(ticks_ms)
            sec = self.seconds(now_ticks)
            if sec != self._last_second:
                self._last_second = sec
                if self._regs[0x1E] & 0x20:
                    self._icu.raise_irq(64)

    def reset(self) -> None:
        """Reset I2C state machine and release SDA while preserving RTC time."""
        self._state = _I2cState.IDLE
        self._bit_count = 0
        self._shift_reg = 0
        self._rw = 0
        self._expect_reg_addr = False
        self._tx_byte = 0
        self._master_ack = False
        self._read_snapshot.clear()
        self._pending_time.clear()
        self._drive_sda(None)
        if self._gpio is not None:
            self._scl = self._gpio.read_pin(SCL_PORT, SCL_PIN)
            self._sda = self._gpio.read_pin(SDA_PORT, SDA_PIN)

    def install_gpio(self, gpio: GpioController) -> None:
        self._gpio = gpio
        gpio.set_default_pull(SDA_PORT, 1 << SDA_PIN, True)
        self._scl = gpio.read_pin(SCL_PORT, SCL_PIN)
        self._sda = gpio.read_pin(SDA_PORT, SDA_PIN)
        gpio.watch_pin(SCL_PORT, SCL_PIN, self._on_scl_change)
        gpio.watch_pin(SDA_PORT, SDA_PIN, self._on_sda_change)

    def install(
        self,
        hooks: HookManager | None = None,
        mem: MemoryBus | None = None,
        ticks: Callable[[], int] | None = None,
        *,
        icu=None,
        gpio: GpioController | None = None,
        install_hooks: bool = False,
    ) -> None:
        del hooks, install_hooks
        if ticks is not None:
            self._ticks = ticks
        if icu is not None:
            self._icu = icu
            self._last_second = self.seconds()
        elif mem is not None and ticks is not None:
            # Standalone fallback when no ICU peripheral is attached.
            def pending() -> int:
                return int(self.seconds(ticks()) != self.last_second)

            def acknowledge(value: int) -> None:
                if not value & 1:
                    self.last_second = self.seconds(ticks())

            mem.bind_register(0x00087040, 1, pending, acknowledge, name="rtc:ICU.IR[64]")

        if gpio is not None:
            self.install_gpio(gpio)

    # ------------------------------------------------------------------
    # RX-8130CE register file
    # ------------------------------------------------------------------

    def _snapshot_time_regs(self) -> None:
        dt = self.now()
        week_mask = 1 << ((dt.weekday() + 1) % 7)  # Sun=0x01 .. Sat=0x40
        self._read_snapshot = {
            0x10: _to_bcd(dt.second),
            0x11: _to_bcd(dt.minute),
            0x12: _to_bcd(dt.hour),
            0x13: week_mask,
            0x14: _to_bcd(dt.day),
            0x15: _to_bcd(dt.month),
            0x16: _to_bcd(dt.year % 100),
        }

    def _read_reg(self, addr: int) -> int:
        addr &= 0xFF
        if addr in self._read_snapshot:
            return self._read_snapshot[addr]
        return self._regs[addr]

    def _write_reg(self, addr: int, value: int) -> None:
        addr &= 0xFF
        value &= 0xFF
        self._regs[addr] = value
        if 0x10 <= addr <= 0x16:
            self._pending_time[addr] = value

    def _commit_pending_time(self) -> None:
        if not self._pending_time:
            return
        pending = self._pending_time
        self._pending_time = {}
        now_ticks = self._current_ticks()
        dt = self.now(now_ticks)
        try:
            sec = _from_bcd(pending[0x10] & 0x7F) if 0x10 in pending else dt.second
            minute = _from_bcd(pending[0x11] & 0x7F) if 0x11 in pending else dt.minute
            hour = _from_bcd(pending[0x12] & 0x3F) if 0x12 in pending else dt.hour
            day = _from_bcd(pending[0x14] & 0x3F) if 0x14 in pending else dt.day
            month = _from_bcd(pending[0x15] & 0x1F) if 0x15 in pending else dt.month
            year = 2000 + _from_bcd(pending[0x16]) if 0x16 in pending else dt.year
            new_dt = datetime(year, month, day, hour, minute, sec)
        except ValueError:
            return
        self.start = new_dt
        self.epoch_ms = now_ticks
        self.last_second = 0
        self._last_second = 0

    # ------------------------------------------------------------------
    # I2C bit-bang slave state machine
    # ------------------------------------------------------------------

    def _drive_sda(self, level: int | None) -> None:
        if self._gpio is None:
            return
        self._in_slave_drive = True
        try:
            self._gpio.set_external_input(SDA_PORT, SDA_PIN, level)
        finally:
            self._in_slave_drive = False

    def _drive_tx_bit(self, bit: int) -> None:
        # Open-drain: drive LOW for 0, release Hi-Z for 1.
        self._drive_sda(0 if bit == 0 else None)

    def _on_sda_change(self, port: int, pin: int, old_lvl: int, new_lvl: int) -> None:
        del port, pin
        self._sda = new_lvl
        if self._in_slave_drive:
            return
        if self._scl == 1:
            if old_lvl == 1 and new_lvl == 0:
                # START or Repeated START
                self._commit_pending_time()
                self._drive_sda(None)
                self._state = _I2cState.ADDR
                self._bit_count = 0
                self._shift_reg = 0
            elif old_lvl == 0 and new_lvl == 1:
                # STOP
                self._commit_pending_time()
                self._drive_sda(None)
                self._state = _I2cState.IDLE

    def _on_scl_change(self, port: int, pin: int, old_lvl: int, new_lvl: int) -> None:
        del port, pin
        self._scl = new_lvl
        if old_lvl == 0 and new_lvl == 1:
            self._on_scl_rise()
        elif old_lvl == 1 and new_lvl == 0:
            self._on_scl_fall()

    def _on_scl_rise(self) -> None:
        state = self._state
        if state == _I2cState.ADDR:
            self._shift_reg = ((self._shift_reg << 1) | self._sda) & 0xFF
            self._bit_count += 1
            if self._bit_count == 8:
                if (self._shift_reg >> 1) == RX8130_ADDR:
                    self._rw = self._shift_reg & 1
                    self._state = _I2cState.ADDR_ACK_WAIT_FALL
                else:
                    self._state = _I2cState.IDLE
        elif state == _I2cState.ADDR_ACK_WAIT_RISE:
            self._state = _I2cState.ADDR_ACK_END
        elif state == _I2cState.RX_DATA:
            self._shift_reg = ((self._shift_reg << 1) | self._sda) & 0xFF
            self._bit_count += 1
            if self._bit_count == 8:
                if self._expect_reg_addr:
                    self._reg_addr = self._shift_reg
                    self._expect_reg_addr = False
                else:
                    self._write_reg(self._reg_addr, self._shift_reg)
                    self._reg_addr = (self._reg_addr + 1) & 0xFF
                self._state = _I2cState.RX_ACK_WAIT_FALL
        elif state == _I2cState.RX_ACK_WAIT_RISE:
            self._state = _I2cState.RX_ACK_END
        elif state == _I2cState.TX_DATA:
            self._bit_count += 1
        elif state == _I2cState.TX_ACK_WAIT_RISE:
            self._master_ack = self._sda == 0
            self._state = _I2cState.TX_ACK_WAIT_FALL

    def _on_scl_fall(self) -> None:
        state = self._state
        if state == _I2cState.ADDR_ACK_WAIT_FALL:
            self._drive_sda(0)
            self._state = _I2cState.ADDR_ACK_WAIT_RISE
        elif state == _I2cState.ADDR_ACK_END:
            self._drive_sda(None)
            if self._rw == 0:
                self._expect_reg_addr = True
                self._bit_count = 0
                self._shift_reg = 0
                self._state = _I2cState.RX_DATA
            else:
                self._snapshot_time_regs()
                self._tx_byte = self._read_reg(self._reg_addr)
                self._bit_count = 0
                self._drive_tx_bit((self._tx_byte >> 7) & 1)
                self._state = _I2cState.TX_DATA
        elif state == _I2cState.RX_ACK_WAIT_FALL:
            self._drive_sda(0)
            self._state = _I2cState.RX_ACK_WAIT_RISE
        elif state == _I2cState.RX_ACK_END:
            self._drive_sda(None)
            self._bit_count = 0
            self._shift_reg = 0
            self._state = _I2cState.RX_DATA
        elif state == _I2cState.TX_DATA:
            if self._bit_count < 8:
                self._drive_tx_bit((self._tx_byte >> (7 - self._bit_count)) & 1)
            else:
                self._drive_sda(None)
                self._state = _I2cState.TX_ACK_WAIT_RISE
        elif state == _I2cState.TX_ACK_WAIT_FALL:
            if self._master_ack:
                self._reg_addr = (self._reg_addr + 1) & 0xFF
                self._tx_byte = self._read_reg(self._reg_addr)
                self._bit_count = 0
                self._drive_tx_bit((self._tx_byte >> 7) & 1)
                self._state = _I2cState.TX_DATA
            else:
                self._drive_sda(None)
                self._state = _I2cState.IDLE
