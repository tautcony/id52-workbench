"""Renesas RX64M/RX71M SYSTEM and Clock Generation Circuit (CGC) registers."""

from __future__ import annotations

from collections.abc import Callable

from emu.core.memory import MemoryBus


class SystemController:
    """Models RX64M/RX71M SYSTEM/CLOCK registers on the MMIO bus."""

    def __init__(
        self,
        *,
        on_software_reset: Callable[[], None] | None = None,
        install_spi_status: bool = True,
    ) -> None:
        self._on_software_reset = on_software_reset
        self._install_spi_status = install_spi_status
        self.software_resets = 0
        self.reset()

    def reset(self) -> None:
        """Reset all SYSTEM/CLOCK registers to power-on defaults."""
        self.syscr0 = 0x0001
        self.syscr1 = 0x0001
        self.mstpcra = 0xFFFFFFFF
        self.mstpcrb = 0xFFFFFFFF
        self.mstpcrc = 0xFFFFFFFF
        self.mstpcrd = 0xFFFFFFFF
        self.sckcr = 0x00000000
        self.sckcr2 = 0x0000
        self.sckcr3 = 0x0000
        self.pllcr = 0x0000
        self.pllcr2 = 0x01
        self.mosccr = 0x01
        self.sosccr = 0x01
        self.lococr = 0x00
        self.ilococr = 0x01
        self.hococr = 0x01
        self.mofcr = 0x00
        self.rstsr2 = 0x00
        self.rstsr0 = 0x01
        self.rstsr1 = 0x00
        self.prcr = 0x0000
        self.software_resets = 0

    def _read_oscovfsr(self) -> int:
        return (
            (int((self.mosccr & 1) == 0) << 0)
            | (int((self.sosccr & 1) == 0) << 1)
            | (int((self.pllcr2 & 1) == 0) << 2)
            | (int((self.hococr & 1) == 0) << 3)
            | (int((self.ilococr & 1) == 0) << 4)
        )

    def _write_syscr0(self, val: int) -> None:
        if ((val >> 8) & 0xFF) == 0x5A:
            self.syscr0 = val & 0x0003

    def _write_swrr(self, val: int) -> None:
        if (val & 0xFFFF) == 0xA501:
            self.software_resets += 1
            if self._on_software_reset is not None:
                self._on_software_reset()

    def _write_prcr(self, val: int) -> None:
        if ((val >> 8) & 0xFF) == 0xA5:
            self.prcr = val & 0x000F

    def install(self, mem: MemoryBus) -> None:
        """Bind SYSTEM/CLOCK registers to ``mem``."""
        mem.bind_register(
            0x00080006, 2, lambda: self.syscr0, self._write_syscr0, name="SYSTEM.SYSCR0"
        )
        mem.bind_register(
            0x00080008, 2, lambda: self.syscr1, lambda v: setattr(self, "syscr1", v & 0xFFFF), name="SYSTEM.SYSCR1"
        )

        mem.bind_register(
            0x00080010, 4, lambda: self.mstpcra, lambda v: setattr(self, "mstpcra", v & 0xFFFFFFFF), name="SYSTEM.MSTPCRA"
        )
        mem.bind_register(
            0x00080014, 4, lambda: self.mstpcrb, lambda v: setattr(self, "mstpcrb", v & 0xFFFFFFFF), name="SYSTEM.MSTPCRB"
        )
        mem.bind_register(
            0x00080018, 4, lambda: self.mstpcrc, lambda v: setattr(self, "mstpcrc", v & 0xFFFFFFFF), name="SYSTEM.MSTPCRC"
        )
        mem.bind_register(
            0x0008001C, 4, lambda: self.mstpcrd, lambda v: setattr(self, "mstpcrd", v & 0xFFFFFFFF), name="SYSTEM.MSTPCRD"
        )

        mem.bind_register(
            0x00080020, 4, lambda: self.sckcr, lambda v: setattr(self, "sckcr", v & 0xFFFFFFFF), name="SYSTEM.SCKCR"
        )
        mem.bind_register(
            0x00080024, 2, lambda: self.sckcr2, lambda v: setattr(self, "sckcr2", v & 0xFFFF), name="SYSTEM.SCKCR2"
        )
        mem.bind_register(
            0x00080026, 2, lambda: self.sckcr3, lambda v: setattr(self, "sckcr3", v & 0xFFFF), name="SYSTEM.SCKCR3"
        )
        mem.bind_register(
            0x00080028, 2, lambda: self.pllcr, lambda v: setattr(self, "pllcr", v & 0xFFFF), name="SYSTEM.PLLCR"
        )
        mem.bind_register(
            0x0008002A, 1, lambda: self.pllcr2, lambda v: setattr(self, "pllcr2", v & 0xFF), name="SYSTEM.PLLCR2"
        )

        mem.bind_register(
            0x00080032, 1, lambda: self.mosccr, lambda v: setattr(self, "mosccr", v & 0xFF), name="SYSTEM.MOSCCR"
        )
        mem.bind_register(
            0x00080033, 1, lambda: self.sosccr, lambda v: setattr(self, "sosccr", v & 0xFF), name="SYSTEM.SOSCCR"
        )
        mem.bind_register(
            0x00080034, 1, lambda: self.lococr, lambda v: setattr(self, "lococr", v & 0xFF), name="SYSTEM.LOCOCR"
        )
        mem.bind_register(
            0x00080035, 1, lambda: self.ilococr, lambda v: setattr(self, "ilococr", v & 0xFF), name="SYSTEM.ILOCOCR"
        )
        mem.bind_register(
            0x00080036, 1, lambda: self.hococr, lambda v: setattr(self, "hococr", v & 0xFF), name="SYSTEM.HOCOCR"
        )
        mem.bind_register(
            0x0008003C, 1, self._read_oscovfsr, None, write_mask=0, name="SYSTEM.OSCOVFSR"
        )

        mem.bind_register(
            0x000800A2, 1, lambda: self.mofcr, lambda v: setattr(self, "mofcr", v & 0xFF), name="SYSTEM.MOFCR"
        )
        mem.bind_register(
            0x000800B0, 1, lambda: self.rstsr2, lambda v: setattr(self, "rstsr2", v & 0xFF), name="SYSTEM.RSTSR2"
        )
        mem.bind_register(
            0x000800C0, 1, lambda: self.rstsr0, lambda v: setattr(self, "rstsr0", v & 0xFF), name="SYSTEM.RSTSR0"
        )
        mem.bind_register(
            0x000800C1, 1, lambda: self.rstsr1, lambda v: setattr(self, "rstsr1", v & 0xFF), name="SYSTEM.RSTSR1"
        )
        mem.bind_register(
            0x000800C2, 2, lambda: 0, self._write_swrr, name="SYSTEM.SWRR"
        )
        mem.bind_register(
            0x000803FE, 2, lambda: self.prcr, self._write_prcr, name="SYSTEM.PRCR"
        )

        if self._install_spi_status:
            # Phase 1 placeholder for Phase 4 SPI flash status register.
            mem.bind_register(
                0x000D0048, 2, lambda: 0xFFFF, lambda _v: None, name="SPI.FLASH_STATUS"
            )
