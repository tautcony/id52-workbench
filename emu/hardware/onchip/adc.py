"""12-bit A/D Converter (S12AD0 / S12AD1) controller for Renesas RX64M/RX71M."""

from __future__ import annotations

from emu.core.memory import MemoryBus

S12AD0_BASE = 0x00089000
S12AD1_BASE = 0x00089100
S12AD_SIZE = 0x80

ADCSR_OFFSET = 0x00
ADCSR_ADST_BIT = 0x80  # Bit 15 of 16-bit ADCSR (bit 7 of byte +0x00 in big-endian)

ADDR_BASE_OFFSET = 0x20
NUM_CHANNELS = 21  # ADDR0..ADDR20 (+0x20..+0x49)
ADDR_END_OFFSET = ADDR_BASE_OFFSET + NUM_CHANNELS * 2

DEFAULT_CHANNEL_VALUE = 0x0C00  # 12-bit healthy battery/reference voltage


class S12AdController:
    """Renesas RX64M/RX71M S12AD0 (`0x00089000`) and S12AD1 (`0x00089100`)."""

    def __init__(self, default_value: int = DEFAULT_CHANNEL_VALUE) -> None:
        val = default_value & 0x0FFF
        self._regs: list[bytearray] = [bytearray(S12AD_SIZE), bytearray(S12AD_SIZE)]
        self._channels: list[list[int]] = [
            [val] * NUM_CHANNELS,
            [val] * NUM_CHANNELS,
        ]
        self.overrides: dict[tuple[int, int], int] = {}
        self.conversions: int = 0
        self.unit_conversions: list[int] = [0, 0]

    def install(self, mem: MemoryBus) -> None:
        """Bind S12AD0 and S12AD1 register regions onto the memory bus."""
        mem.bind_region(
            S12AD0_BASE,
            S12AD_SIZE,
            read=lambda addr, size: self._read(0, addr - S12AD0_BASE, size),
            write=lambda addr, size, value: self._write(0, addr - S12AD0_BASE, size, value),
            name="s12ad0",
        )
        mem.bind_region(
            S12AD1_BASE,
            S12AD_SIZE,
            read=lambda addr, size: self._read(1, addr - S12AD1_BASE, size),
            write=lambda addr, size, value: self._write(1, addr - S12AD1_BASE, size, value),
            name="s12ad1",
        )

    def set_channel(self, unit: int, ch: int, value: int) -> None:
        """Set the 12-bit conversion result for (unit, channel)."""
        if unit not in (0, 1):
            raise ValueError(f"ADC unit must be 0 or 1, got {unit}")
        if not (0 <= ch < NUM_CHANNELS):
            raise ValueError(f"ADC channel must be 0..{NUM_CHANNELS - 1}, got {ch}")
        self._channels[unit][ch] = value & 0x0FFF

    def get_channel(self, unit: int, ch: int) -> int:
        """Return the configured 12-bit conversion result for (unit, channel)."""
        if unit not in (0, 1):
            raise ValueError(f"ADC unit must be 0 or 1, got {unit}")
        if not (0 <= ch < NUM_CHANNELS):
            raise ValueError(f"ADC channel must be 0..{NUM_CHANNELS - 1}, got {ch}")
        return self.overrides.get((unit, ch), self._channels[unit][ch])

    def reset(self) -> None:
        """Clear config registers while preserving configured channel voltages."""
        for regs in self._regs:
            for i in range(len(regs)):
                regs[i] = 0
        self.conversions = 0
        self.unit_conversions = [0, 0]

    def _read_byte(self, unit: int, offset: int) -> int:
        if offset < 0 or offset >= S12AD_SIZE:
            return 0
        if ADDR_BASE_OFFSET <= offset < ADDR_END_OFFSET:
            rel = offset - ADDR_BASE_OFFSET
            ch = rel >> 1
            val = self.get_channel(unit, ch)
            return (val >> 8) & 0xFF if (rel & 1) == 0 else val & 0xFF
        return self._regs[unit][offset]

    def _write_byte(self, unit: int, offset: int, val: int) -> None:
        if offset < 0 or offset >= S12AD_SIZE:
            return
        if ADDR_BASE_OFFSET <= offset < ADDR_END_OFFSET:
            # ADDR0..ADDR20 are read-only data registers.
            return
        val &= 0xFF
        if offset == ADCSR_OFFSET and (val & ADCSR_ADST_BIT):
            # Conversion completes immediately; ADST reads back 0.
            self.conversions += 1
            self.unit_conversions[unit] += 1
            val &= ~ADCSR_ADST_BIT
        self._regs[unit][offset] = val

    def _read(self, unit: int, offset: int, size: int) -> int:
        val = 0
        for i in range(size):
            val = (val << 8) | self._read_byte(unit, offset + i)
        return val

    def _write(self, unit: int, offset: int, size: int, value: int) -> None:
        for i in range(size):
            shift = (size - 1 - i) * 8
            self._write_byte(unit, offset + i, (value >> shift) & 0xFF)
