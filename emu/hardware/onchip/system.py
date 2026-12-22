"""Renesas RX64M/RX71M SYSTEM and Clock Generation Circuit (CGC) registers."""

from __future__ import annotations

from collections.abc import Callable

from emu.core.memory import MemoryBus

_PRC0 = 0x01  # Clock generation circuit registers
_PRC1 = 0x02  # Operating mode, low-power consumption, and software reset registers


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
        self.sbycr = 0x0000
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
        # 0x000800A2 is MOSCWTCR on RX71M (kept as ``mofcr`` in snapshots for
        # backward compatibility); MOFCR itself lives at 0x0008C293.
        self.moscwtcr = 0x00
        self.mofcr = 0x00
        self.hocopcr = 0x00
        self.volsr = 0x00
        self.rstsr2 = 0x00
        self.rstsr0 = 0x01
        self.rstsr1 = 0x00
        self.prcr = 0x0000
        self.software_resets = 0
        # Deep software standby (DPS) registers 0x0008C280..0x0008C28D.
        # DPSBYCR/DPSIER/DPSIFR/DPSIEGR are retained across the internal
        # reset that cancels deep software standby.
        self.dpsbycr = 0x00
        self.dpsier = bytearray(4)
        self.dpsifr = bytearray(4)
        self.dpsiegr = bytearray(4)
        # RSTSR0/RSTSR1 at 0x0008C290/0x0008C291 (DPSRSTF is bit 7 of RSTSR0).
        self.rstsr0_lp = 0x01
        self.rstsr1_lp = 0x00

    @property
    def dpsby(self) -> bool:
        """SBYCR.SSBY & DPSBYCR.DPSBY: execute WAIT into deep software standby."""
        return bool((self.sbycr & 0x8000) and (self.dpsbycr & 0x80))

    @property
    def iokeep(self) -> bool:
        """DPSBYCR.IOKEEP: retain I/O port state through deep standby."""
        return bool(self.dpsbycr & 0x40)

    def dps_edge_trigger(self, reg_index: int, bit: int, old: int, new: int) -> bool:
        """Record an external IRQn-DS edge; return True when it is an enabled cancel source."""
        if old == new or not (0 <= reg_index < 4 and 0 <= bit < 8):
            return False
        rising = bool(self.dpsiegr[reg_index] & (1 << bit))
        if (new == 1) != rising:
            return False
        if not (self.dpsier[reg_index] & (1 << bit)):
            return False
        self.dpsifr[reg_index] |= 1 << bit
        return True

    def dps_cancel_request(self, reg_index: int, bit: int) -> bool:
        """Record an internal deep-standby cancel source (RTC/USB/LVD etc.)."""
        if not (0 <= reg_index < 4 and 0 <= bit < 8):
            return False
        if not (self.dpsier[reg_index] & (1 << bit)):
            return False
        self.dpsifr[reg_index] |= 1 << bit
        return True

    def mark_deep_standby_cancel(self) -> None:
        """Set RSTSR0.DPSRSTF after a cancel source releases deep software standby."""
        self.rstsr0_lp |= 0x80

    def dps_state(self) -> dict:
        """Return the DPS state retained across a deep-standby internal reset."""
        return {
            "dpsbycr": int(self.dpsbycr),
            "dpsier": bytes(self.dpsier),
            "dpsifr": bytes(self.dpsifr),
            "dpsiegr": bytes(self.dpsiegr),
            "rstsr0_lp": int(self.rstsr0_lp),
            "rstsr1_lp": int(self.rstsr1_lp),
        }

    def restore_dps_state(self, state: dict) -> None:
        self.dpsbycr = int(state.get("dpsbycr", 0)) & 0xFF
        self.dpsier[:] = bytes(state.get("dpsier", b"\x00" * 4))[:4].ljust(4, b"\x00")
        self.dpsifr[:] = bytes(state.get("dpsifr", b"\x00" * 4))[:4].ljust(4, b"\x00")
        self.dpsiegr[:] = bytes(state.get("dpsiegr", b"\x00" * 4))[:4].ljust(4, b"\x00")
        self.rstsr0_lp = int(state.get("rstsr0_lp", 0x01)) & 0xFF
        self.rstsr1_lp = int(state.get("rstsr1_lp", 0)) & 0xFF

    def _read_oscovfsr(self) -> int:
        return (
            (int((self.mosccr & 1) == 0) << 0)
            | (int((self.sosccr & 1) == 0) << 1)
            | (int((self.pllcr2 & 1) == 0) << 2)
            | (int((self.hococr & 1) == 0) << 3)
            | (int((self.ilococr & 1) == 0) << 4)
        )

    def _prc_setter(self, bit: int, attr: str, mask: int) -> Callable[[int], None]:
        def _set(val: int) -> None:
            if self.prcr & bit:
                setattr(self, attr, val & mask)

        return _set

    def _write_syscr0(self, val: int) -> None:
        if (self.prcr & _PRC1) and ((val >> 8) & 0xFF) == 0x5A:
            self.syscr0 = val & 0x0003

    def _write_swrr(self, val: int) -> None:
        if (self.prcr & _PRC1) and (val & 0xFFFF) == 0xA501:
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
            0x00080008, 2, lambda: self.syscr1, self._prc_setter(_PRC1, "syscr1", 0xFFFF), name="SYSTEM.SYSCR1"
        )
        mem.bind_register(
            0x0008000C, 2, lambda: self.sbycr, self._prc_setter(_PRC1, "sbycr", 0xFFFF), name="SYSTEM.SBYCR"
        )

        mem.bind_register(
            0x00080010, 4, lambda: self.mstpcra, self._prc_setter(_PRC1, "mstpcra", 0xFFFFFFFF), name="SYSTEM.MSTPCRA"
        )
        mem.bind_register(
            0x00080014, 4, lambda: self.mstpcrb, self._prc_setter(_PRC1, "mstpcrb", 0xFFFFFFFF), name="SYSTEM.MSTPCRB"
        )
        mem.bind_register(
            0x00080018, 4, lambda: self.mstpcrc, self._prc_setter(_PRC1, "mstpcrc", 0xFFFFFFFF), name="SYSTEM.MSTPCRC"
        )
        mem.bind_register(
            0x0008001C, 4, lambda: self.mstpcrd, self._prc_setter(_PRC1, "mstpcrd", 0xFFFFFFFF), name="SYSTEM.MSTPCRD"
        )

        mem.bind_register(
            0x00080020, 4, lambda: self.sckcr, self._prc_setter(_PRC0, "sckcr", 0xFFFFFFFF), name="SYSTEM.SCKCR"
        )
        mem.bind_register(
            0x00080024, 2, lambda: self.sckcr2, self._prc_setter(_PRC0, "sckcr2", 0xFFFF), name="SYSTEM.SCKCR2"
        )
        mem.bind_register(
            0x00080026, 2, lambda: self.sckcr3, self._prc_setter(_PRC0, "sckcr3", 0xFFFF), name="SYSTEM.SCKCR3"
        )
        mem.bind_register(
            0x00080028, 2, lambda: self.pllcr, self._prc_setter(_PRC0, "pllcr", 0xFFFF), name="SYSTEM.PLLCR"
        )
        mem.bind_register(
            0x0008002A, 1, lambda: self.pllcr2, self._prc_setter(_PRC0, "pllcr2", 0xFF), name="SYSTEM.PLLCR2"
        )

        mem.bind_register(
            0x00080032, 1, lambda: self.mosccr, self._prc_setter(_PRC0, "mosccr", 0xFF), name="SYSTEM.MOSCCR"
        )
        mem.bind_register(
            0x00080033, 1, lambda: self.sosccr, self._prc_setter(_PRC0, "sosccr", 0xFF), name="SYSTEM.SOSCCR"
        )
        mem.bind_register(
            0x00080034, 1, lambda: self.lococr, self._prc_setter(_PRC0, "lococr", 0xFF), name="SYSTEM.LOCOCR"
        )
        mem.bind_register(
            0x00080035, 1, lambda: self.ilococr, self._prc_setter(_PRC0, "ilococr", 0xFF), name="SYSTEM.ILOCOCR"
        )
        mem.bind_register(
            0x00080036, 1, lambda: self.hococr, self._prc_setter(_PRC0, "hococr", 0xFF), name="SYSTEM.HOCOCR"
        )
        mem.bind_register(
            0x0008003C, 1, self._read_oscovfsr, None, write_mask=0, name="SYSTEM.OSCOVFSR"
        )

        mem.bind_register(
            0x000800A2, 1, lambda: self.moscwtcr, self._prc_setter(_PRC0, "moscwtcr", 0xFF), name="SYSTEM.MOSCWTCR"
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

        self._install_deep_standby(mem)

        if self._install_spi_status:
            # Phase 1 placeholder for Phase 4 SPI flash status register.
            mem.bind_register(
                0x000D0048, 2, lambda: 0xFFFF, lambda _v: None, name="SPI.FLASH_STATUS"
            )

    def _install_deep_standby(self, mem: MemoryBus) -> None:
        """Bind 0x0008C280..0x0008C295: deep software standby and low-power SYSTEM registers."""
        mem.bind_register(
            0x0008C280, 1, lambda: self.dpsbycr, self._prc_setter(_PRC1, "dpsbycr", 0xFF), name="SYSTEM.DPSBYCR"
        )
        mem.bind_register(0x0008C281, 1, lambda: 0, None, write_mask=0, name="SYSTEM.RESERVED_C281")
        for idx in range(4):
            base = 0x0008C282 + idx
            mem.bind_register(
                base,
                1,
                (lambda i=idx: self.dpsier[i]),
                (lambda v, i=idx: self.dpsier.__setitem__(i, v & 0xFF) if (self.prcr & _PRC1) else None),
                name=f"SYSTEM.DPSIER{idx}",
            )
        for idx in range(4):
            base = 0x0008C286 + idx
            # Writing 0 clears flags; writing 1 leaves them unchanged.
            mem.bind_register(
                base,
                1,
                (lambda i=idx: self.dpsifr[i]),
                (lambda v, i=idx: self.dpsifr.__setitem__(i, self.dpsifr[i] & (v & 0xFF)) if (self.prcr & _PRC1) else None),
                name=f"SYSTEM.DPSIFR{idx}",
            )
        for idx in range(4):
            base = 0x0008C28A + idx
            mem.bind_register(
                base,
                1,
                (lambda i=idx: self.dpsiegr[i]),
                (lambda v, i=idx: self.dpsiegr.__setitem__(i, v & 0xFF) if (self.prcr & _PRC1) else None),
                name=f"SYSTEM.DPSIEGR{idx}",
            )
        mem.bind_register(0x0008C28E, 1, lambda: 0, None, write_mask=0, name="SYSTEM.RESERVED_C28E")
        mem.bind_register(0x0008C28F, 1, lambda: 0, None, write_mask=0, name="SYSTEM.RESERVED_C28F")
        mem.bind_register(
            0x0008C290,
            1,
            lambda: self.rstsr0_lp,
            lambda v: setattr(self, "rstsr0_lp", self.rstsr0_lp & (v & 0xFF)),
            name="SYSTEM.RSTSR0",
        )
        mem.bind_register(
            0x0008C291,
            1,
            lambda: self.rstsr1_lp,
            lambda v: setattr(self, "rstsr1_lp", self.rstsr1_lp & (v & 0xFF)),
            name="SYSTEM.RSTSR1",
        )
        mem.bind_register(0x0008C292, 1, lambda: 0, None, write_mask=0, name="SYSTEM.RESERVED_C292")
        mem.bind_register(
            0x0008C293, 1, lambda: self.mofcr, self._prc_setter(_PRC0, "mofcr", 0xFF), name="SYSTEM.MOFCR"
        )
        mem.bind_register(
            0x0008C294, 1, lambda: self.hocopcr, self._prc_setter(_PRC0, "hocopcr", 0xFF), name="SYSTEM.HOCOPCR"
        )
        mem.bind_register(
            0x0008C295, 1, lambda: self.volsr, self._prc_setter(_PRC1, "volsr", 0xFF), name="SYSTEM.VOLSR"
        )
