"""Memory bus for ID-52 Renesas RX firmware (Big-Endian MDE=0)."""

from __future__ import annotations

import struct
from typing import Callable


class MemoryErrorTrap(Exception):
    """Raised on unmapped memory access when strict mode is enabled."""


class MemoryBus:
    """Flat 32-bit address space for ID-52 component1 + component4 + RX RAM.

    Data accesses are Big-Endian (MDE=0). Instruction fetches use ``addr ^ 3``
    to match Renesas RX big-endian 32-bit word-swapped instruction fetch.
    """

    RAM_LOW_BASE = 0x00000000
    RAM_LOW_SIZE = 0x00080000  # 512 KB

    MMIO_BASE = 0x00080000
    MMIO_SIZE = 0x00080000     # 0x00080000..0x000FFFFF

    RAM_HIGH_BASE = 0x00FF0000
    RAM_HIGH_SIZE = 0x00010000 # 64 KB (0x00FF0000..0x00FFFFFF)

    EXT_FLASH_BASE = 0x05000000
    EXT_RAM_BASE = 0x07000000
    EXT_RAM_SIZE = 0x00800000  # 8 MB external SRAM/SDRAM
    DISPLAY_IO_BASE = 0x06000000
    DISPLAY_IO_SIZE = 0x00020000  # output-only LCD data ports
    ROM_BASE = 0xFFE00000

    def __init__(
        self,
        rom: bytes,
        ext_flash: bytes = b"",
        *,
        strict: bool = False,
    ) -> None:
        self.rom = bytes(rom)
        # Keep data reads in bus order and precompute instruction order for
        # complete RX words. Partial trailing words use the bus fallback.
        code = bytearray(len(rom) & ~3)
        for lane in range(4):
            code[lane::4] = self.rom[3 - lane : len(code) : 4]
        self.code = bytes(code)
        self.code_end = self.ROM_BASE + len(code)
        self.rom_end = self.ROM_BASE + len(self.rom)
        self.ext_flash = bytearray(ext_flash)
        self.ext_flash_end = self.EXT_FLASH_BASE + len(self.ext_flash)
        self.ram_low = bytearray(self.RAM_LOW_SIZE)
        self.ram_high = bytearray(self.RAM_HIGH_SIZE)
        self.ext_ram = bytearray(self.EXT_RAM_SIZE)
        self.strict = strict
        self.mmio_reads: dict[int, Callable[[int, int], int]] = {}
        self.mmio_writes: dict[int, Callable[[int, int, int], None]] = {}
        self.unmapped_accesses: list[tuple[str, int, int]] = []

    def _resolve(self, addr: int, size: int, write: bool = False) -> tuple[bytes | bytearray | None, int]:
        addr &= 0xFFFFFFFF
        if self.RAM_LOW_BASE <= addr and addr + size <= self.RAM_LOW_SIZE:
            return self.ram_low, addr - self.RAM_LOW_BASE
        if self.RAM_HIGH_BASE <= addr and addr + size <= self.RAM_HIGH_BASE + self.RAM_HIGH_SIZE:
            return self.ram_high, addr - self.RAM_HIGH_BASE
        if self.EXT_RAM_BASE <= addr and addr + size <= self.EXT_RAM_BASE + self.EXT_RAM_SIZE:
            return self.ext_ram, addr - self.EXT_RAM_BASE
        if not write:
            if self.ROM_BASE <= addr and addr + size <= self.rom_end:
                return self.rom, addr - self.ROM_BASE
            if self.EXT_FLASH_BASE <= addr and addr + size <= self.ext_flash_end:
                return self.ext_flash, addr - self.EXT_FLASH_BASE
        return None, 0

    def read_u8(self, addr: int) -> int:
        addr &= 0xFFFFFFFF
        buf, off = self._resolve(addr, 1, write=False)
        if buf is not None:
            return buf[off]
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            cb = self.mmio_reads.get(addr)
            return cb(addr, 1) & 0xFF if cb else 0
        if self.DISPLAY_IO_BASE <= addr and addr + 1 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            return 0
        self.unmapped_accesses.append(("r8", addr, 0))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped read8 at 0x{addr:08X}")
        return 0

    def read_u16(self, addr: int) -> int:
        addr &= 0xFFFFFFFF
        buf, off = self._resolve(addr, 2, write=False)
        if buf is not None:
            return (buf[off] << 8) | buf[off + 1]
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            cb = self.mmio_reads.get(addr)
            return cb(addr, 2) & 0xFFFF if cb else 0
        if self.DISPLAY_IO_BASE <= addr and addr + 2 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            return 0
        self.unmapped_accesses.append(("r16", addr, 0))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped read16 at 0x{addr:08X}")
        return 0

    def read_u32(self, addr: int) -> int:
        addr &= 0xFFFFFFFF
        buf, off = self._resolve(addr, 4, write=False)
        if buf is not None:
            return struct.unpack_from(">I", buf, off)[0]
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            cb = self.mmio_reads.get(addr)
            return cb(addr, 4) & 0xFFFFFFFF if cb else 0
        if self.DISPLAY_IO_BASE <= addr and addr + 4 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            return 0
        self.unmapped_accesses.append(("r32", addr, 0))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped read32 at 0x{addr:08X}")
        return 0

    def write_u8(self, addr: int, val: int) -> None:
        addr &= 0xFFFFFFFF
        val &= 0xFF
        buf, off = self._resolve(addr, 1, write=True)
        if buf is not None:
            buf[off] = val
            return
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            cb = self.mmio_writes.get(addr)
            if cb:
                cb(addr, 1, val)
            return
        if self.DISPLAY_IO_BASE <= addr and addr + 1 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            return
        self.unmapped_accesses.append(("w8", addr, val))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped write8 0x{val:02X} at 0x{addr:08X}")

    def write_u16(self, addr: int, val: int) -> None:
        addr &= 0xFFFFFFFF
        val &= 0xFFFF
        buf, off = self._resolve(addr, 2, write=True)
        if buf is not None:
            buf[off] = (val >> 8) & 0xFF
            buf[off + 1] = val & 0xFF
            return
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            cb = self.mmio_writes.get(addr)
            if cb:
                cb(addr, 2, val)
            return
        if self.DISPLAY_IO_BASE <= addr and addr + 2 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            return
        self.unmapped_accesses.append(("w16", addr, val))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped write16 0x{val:04X} at 0x{addr:08X}")

    def write_u32(self, addr: int, val: int) -> None:
        addr &= 0xFFFFFFFF
        val &= 0xFFFFFFFF
        buf, off = self._resolve(addr, 4, write=True)
        if buf is not None:
            struct.pack_into(">I", buf, off, val)
            return
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            cb = self.mmio_writes.get(addr)
            if cb:
                cb(addr, 4, val)
            return
        if self.DISPLAY_IO_BASE <= addr and addr + 4 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            return
        self.unmapped_accesses.append(("w32", addr, val))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped write32 0x{val:08X} at 0x{addr:08X}")

    def read_bytes(self, addr: int, length: int) -> bytes:
        addr &= 0xFFFFFFFF
        buf, off = self._resolve(addr, length, write=False)
        if buf is not None:
            return bytes(buf[off : off + length])
        return bytes(self.read_u8(addr + i) for i in range(length))

    def write_bytes(self, addr: int, data: bytes) -> None:
        addr &= 0xFFFFFFFF
        buf, off = self._resolve(addr, len(data), write=True)
        if buf is not None:
            buf[off : off + len(data)] = data
            return
        for i, b in enumerate(data):
            self.write_u8(addr + i, b)

    def fetch_u8(self, addr: int) -> int:
        """Fetch one instruction byte using RX BE 32-bit word-swap (addr ^ 3)."""
        addr = (addr & 0xFFFFFFFF) ^ 3
        # Firmware instruction fetches overwhelmingly come from ROM. Bypass
        # the general data-memory router on this path; RAM, MMIO, and unmapped
        # fetches retain the same handling as read_u8.
        if self.ROM_BASE <= addr < self.rom_end:
            return self.rom[addr - self.ROM_BASE]
        return self.read_u8(addr)
