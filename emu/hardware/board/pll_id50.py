"""ID-50 RX64M PORTA to IC206/IC205, LMX2571 receive profile."""

from emu.hardware.onchip.gpio import PORT7, PORTA, PORTC

_IF_HZ = (58_050_000, 57_150_000)


class Id50Pll:
    def __init__(self, gpio, tune):
        self.gpio = gpio
        self.tune = tune
        self.reset()
        gpio.watch_pin(PORTA, 1, self._clock)
        gpio.watch_pin(PORTA, 7, self._b_switch)
        gpio.watch_pin(PORTC, 5, self._io_clock)
        for pin in (2, 4):
            gpio.watch_pin(PORT7, pin, self._io_latch)
        for pin in (2, 3):
            gpio.watch_pin(PORTA, pin, self._latch)

    def reset(self):
        self.word = self.bits = 0
        self.io_word = self.io_bits = 0
        self.switches = [0, 0]
        self.regs = [[0] * 6 for _ in range(2)]

    def snapshot(self):
        return [self.word, self.bits, *self.regs[0], *self.regs[1], self.io_word, self.io_bits, *self.switches]

    def restore(self, values):
        limits = [0xFFFFFF, 25] + [0xFFFF] * 12 + [255, 25, 255, 255]
        if not isinstance(values, list) or len(values) != len(limits) or any(
            type(v) is not int or not 0 <= v <= limit for v, limit in zip(values, limits)
        ):
            raise ValueError("无效的 ID-50 PLL 寄存器")
        self.word, self.bits = values[:2]
        self.regs = [values[2:8], values[8:14]]
        self.io_word, self.io_bits = values[14:16]
        self.switches = values[16:]

    def _io_clock(self, port, pin, old, new):
        if new:
            self.io_word = (self.io_word << 1 | ((self.gpio.podr[PORTC] >> 6) & 1)) & 255
            self.io_bits = min(25, self.io_bits + 1)

    def _io_latch(self, port, pin, old, new):
        if new:
            if pin == 4 and self.io_bits == 24:
                self.switches[0] = self.io_word
            self.io_bits = self.io_word = 0

    def _b_switch(self, port, pin, old, new):
        if new:
            if self.bits == 8:
                self.switches[1] = self.word
            self.word = self.bits = 0

    def _clock(self, port, pin, old, new):
        if new and self.bits < 25:
            self.word = ((self.word << 1) | (self.gpio.podr[PORTA] & 1)) & 0xFFFFFF
            self.bits += 1

    def _latch(self, port, pin, old, new):
        if new and self.bits == 24:
            self._write(pin - 2, self.word >> 16, self.word & 0xFFFF)
        self.word = self.bits = 0

    def _write(self, band, address, value):
        regs = self.regs[band]
        if 17 <= address <= 22:
            regs[address - 17] = value
        elif address == 0:
            if value & 0x2000:
                regs[:] = [0] * 6
            self.tune(band, self._frequency(band, regs) if value & 0x3040 == 0x40 else 0)

    def _frequency(self, band, regs):
        # J1.05 F2: R17 holds the upper bytes of both 24-bit fractions.
        high, num, den, n, reference, divider = regs
        num |= (high & 255) << 16
        den |= (high >> 8) << 16
        if not den or reference != 0x0101 or divider & 31 != 1 or n & 0x8000:
            return 0
        chdiv = (4 + ((divider >> 8) & 3)) << ((divider >> 10) & 7)
        # A uses bits 0..1 of the 24-bit I/O chain, B uses bits 1..2 of PA7's byte.
        ref = 55_950_000 if (self.switches[band] >> band) & 3 == 2 else 57_600_000
        lo = round(4 * ref * ((n & 0xFFF) + num / den) / chdiv / 10) * 10
        for hz in (lo - _IF_HZ[band], lo + _IF_HZ[band]):
            if (137_000_000 if band else 108_000_000) <= hz <= 174_000_000 or 375_000_000 <= hz <= 479_000_000:
                return hz
        return 0
