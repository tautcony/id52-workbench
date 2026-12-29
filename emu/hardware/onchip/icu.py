"""Renesas RX64M/RX71M Interrupt Controller Unit (ICU) model."""

from __future__ import annotations

from collections.abc import Callable

from emu.core.cpu import PSW_I
from emu.core.memory import MemoryBus
from emu.hardware.onchip.gpio import PORT3, GpioController

IRQ0_VECTOR = 64

ICU_BASE = 0x00087000
IR_BASE = 0x00087000
IER_BASE = 0x00087200
IPR_BASE = 0x00087300
DMRSR_BASE = 0x00087400
IRQCR_BASE = 0x00087500
IRQFLTE_BASE = 0x00087520
IRQFLTC_BASE = 0x00087528

_CMT_IPR_MAP = {
    28: 4,
    29: 5,
    30: 6,
    31: 7,
}
_IPR_INDEX = tuple(_CMT_IPR_MAP.get(v, v) for v in range(256))


def ipr_index(vector: int) -> int:
    """Return the IPR register index for an RX interrupt vector."""
    return _IPR_INDEX[vector & 0xFF]


class Icu:
    """Renesas RX64M/RX71M Interrupt Controller Unit (ICU)."""

    def __init__(
        self,
        *,
        on_change: Callable[[], None] | None = None,
        before_ir_read: Callable[[], None] | None = None,
    ) -> None:
        self._on_change = on_change
        self.before_ir_read = before_ir_read
        self.ir = bytearray(256)
        self.ier = bytearray(32)
        self.ipr = bytearray(256)
        self.dmrsr = bytearray(8)
        self._dma_handlers: dict[int, Callable[[], bool]] = {}
        self._dmrsr_raw = bytearray(32)
        self.irqcr = bytearray(16)
        self.irqflte = bytearray(2)
        self.irqfltc = bytearray(4)
        self.delivered = [0] * 256
        self._route_gen = 0
        self._ier_mask = 0
        self._dmrsr_mask = 0
        self._active_mask = 0
        self._on_ier_enable: Callable[[], None] | None = None

    def reset(self) -> None:
        """Reset all ICU registers to power-on zero state."""
        self.ir[:] = b"\x00" * len(self.ir)
        self.ier[:] = b"\x00" * len(self.ier)
        self.ipr[:] = b"\x00" * len(self.ipr)
        self.dmrsr[:] = b"\x00" * len(self.dmrsr)
        self._dmrsr_raw[:] = b"\x00" * len(self._dmrsr_raw)
        self.irqcr[:] = b"\x00" * len(self.irqcr)
        self.irqflte[:] = b"\x00" * len(self.irqflte)
        self.irqfltc[:] = b"\x00" * len(self.irqfltc)
        self.delivered = [0] * 256
        self._route_gen += 1
        self._ier_mask = 0
        self._dmrsr_mask = 0
        self._active_mask = 0

    def install(self, mem: MemoryBus) -> None:
        """Bind ICU register regions to ``mem``."""
        mem.bind_region(
            IR_BASE,
            0x100,
            read=self._read_ir,
            write=self._write_ir,
            name="icu.ir",
        )
        mem.bind_region(
            IER_BASE,
            0x20,
            read=self._read_ier,
            write=self._write_ier,
            name="icu.ier",
        )
        mem.bind_region(
            IPR_BASE,
            0x100,
            read=self._read_ipr,
            write=self._write_ipr,
            name="icu.ipr",
        )
        mem.bind_region(
            DMRSR_BASE,
            0x20,
            read=self._read_dmrsr,
            write=self._write_dmrsr,
            name="icu.dmrsr",
        )
        mem.bind_region(
            IRQCR_BASE,
            0x30,
            read=self._read_irq_ctrl,
            write=self._write_irq_ctrl,
            name="icu.irqcr",
        )

    def install_gpio(self, gpio: GpioController) -> None:
        """Watch PORT3 pins 0..7 as external IRQ0..IRQ7 inputs."""
        for pin in range(8):
            gpio.watch_pin(PORT3, pin, self._make_irq_watcher(gpio, pin))

    def _make_irq_watcher(
        self, gpio: GpioController, irq_idx: int
    ) -> Callable[[int, int, int, int], None]:
        mask = 1 << irq_idx
        vector = IRQ0_VECTOR + irq_idx

        def _on_pin_change(port: int, pin: int, old: int, new: int) -> None:
            if not (gpio.pmr[port] & mask):
                return
            irqmd = (self.irqcr[irq_idx] >> 2) & 0x03
            if irqmd == 0:
                triggered = new == 0
            elif irqmd == 1:
                triggered = old == 1 and new == 0
            elif irqmd == 2:
                triggered = old == 0 and new == 1
            else:
                triggered = old != new
            if triggered:
                self.raise_irq(vector)

        return _on_pin_change

    # -- Big-endian multi-byte helpers ---------------------------------------

    @staticmethod
    def _read_be(addr: int, width: int, read_byte: Callable[[int], int]) -> int:
        val = 0
        for i in range(width):
            val = (val << 8) | (read_byte(addr + i) & 0xFF)
        return val

    @staticmethod
    def _write_be(
        addr: int,
        width: int,
        val: int,
        write_byte: Callable[[int, int], None],
    ) -> None:
        for i in range(width):
            shift = 8 * (width - 1 - i)
            write_byte(addr + i, (val >> shift) & 0xFF)

    # -- Region handlers -----------------------------------------------------

    def _read_ir_byte(self, addr: int) -> int:
        idx = addr - IR_BASE
        return self.ir[idx] if 0 <= idx < 256 else 0

    def _write_ir_byte(self, addr: int, byte: int) -> None:
        idx = addr - IR_BASE
        if 0 <= idx < 256 and (byte & 1) == 0:
            self.ir[idx] = 0

    def _read_ir(self, addr: int, width: int) -> int:
        if self.before_ir_read is not None:
            self.before_ir_read()
        if width == 1:
            idx = addr - IR_BASE
            return self.ir[idx] if 0 <= idx < 256 else 0
        return self._read_be(addr, width, self._read_ir_byte)

    def _write_ir(self, addr: int, width: int, val: int) -> None:
        if width == 1:
            idx = addr - IR_BASE
            if 0 <= idx < 256 and (val & 1) == 0:
                self.ir[idx] = 0
            return
        self._write_be(addr, width, val, self._write_ir_byte)

    def _read_ier_byte(self, addr: int) -> int:
        idx = addr - IER_BASE
        return self.ier[idx] if 0 <= idx < 32 else 0

    def sync_route_cache(self) -> None:
        """Rebuild cached active-vector bitmask after bulk IER/DMRSR restore."""
        self._ier_mask = int.from_bytes(self.ier, "little")
        dm = 0
        for route in self.dmrsr:
            if route:
                dm |= 1 << route
        self._dmrsr_mask = dm
        self._active_mask = self._ier_mask | dm
        self._route_gen += 1

    def _notify_ier_change(self, idx: int, old: int, b: int) -> None:
        self.ier[idx] = b
        self._ier_mask ^= (old ^ b) << (idx << 3)
        self._active_mask = self._ier_mask | self._dmrsr_mask
        self._route_gen += 1
        newly_enabled = b & ~old
        if not newly_enabled or self._on_change is None:
            return
        base = idx << 3
        ir = self.ir
        if (
            (newly_enabled & 0x01 and ir[base])
            or (newly_enabled & 0x02 and ir[base + 1])
            or (newly_enabled & 0x04 and ir[base + 2])
            or (newly_enabled & 0x08 and ir[base + 3])
            or (newly_enabled & 0x10 and ir[base + 4])
            or (newly_enabled & 0x20 and ir[base + 5])
            or (newly_enabled & 0x40 and ir[base + 6])
            or (newly_enabled & 0x80 and ir[base + 7])
        ):
            self._on_change()
        elif self._on_ier_enable is not None:
            self._on_ier_enable()
        else:
            self._on_change()

    def _write_ier_byte(self, addr: int, byte: int) -> None:
        idx = addr - IER_BASE
        if 0 <= idx < 32:
            b = byte & 0xFF
            old = self.ier[idx]
            if b != old:
                self._notify_ier_change(idx, old, b)

    def _read_ier(self, addr: int, width: int) -> int:
        if width == 1:
            idx = addr - IER_BASE
            return self.ier[idx] if 0 <= idx < 32 else 0
        return self._read_be(addr, width, self._read_ier_byte)

    def _write_ier(self, addr: int, width: int, val: int) -> None:
        if width == 1:
            idx = addr - IER_BASE
            if 0 <= idx < 32:
                b = val & 0xFF
                old = self.ier[idx]
                if b != old:
                    self._notify_ier_change(idx, old, b)
            return
        self._write_be(addr, width, val, self._write_ier_byte)

    def _read_ipr_byte(self, addr: int) -> int:
        idx = addr - IPR_BASE
        return self.ipr[idx] if 0 <= idx < 256 else 0

    def _write_ipr_byte(self, addr: int, byte: int) -> None:
        idx = addr - IPR_BASE
        if 0 <= idx < 256:
            self.ipr[idx] = byte & 0x0F

    def _read_ipr(self, addr: int, width: int) -> int:
        if width == 1:
            idx = addr - IPR_BASE
            return self.ipr[idx] if 0 <= idx < 256 else 0
        return self._read_be(addr, width, self._read_ipr_byte)

    def _write_ipr(self, addr: int, width: int, val: int) -> None:
        if width == 1:
            idx = addr - IPR_BASE
            if 0 <= idx < 256:
                self.ipr[idx] = val & 0x0F
            return
        self._write_be(addr, width, val, self._write_ipr_byte)

    def _read_dmrsr_byte(self, addr: int) -> int:
        idx = addr - DMRSR_BASE
        return self._dmrsr_raw[idx] if 0 <= idx < 32 else 0

    def _write_dmrsr_byte(self, addr: int, byte: int) -> None:
        idx = addr - DMRSR_BASE
        if 0 <= idx < 32:
            b = byte & 0xFF
            self._dmrsr_raw[idx] = b
            if (idx & 3) == 0:
                if b != self.dmrsr[idx >> 2]:
                    self.dmrsr[idx >> 2] = b
                    dm = 0
                    for route in self.dmrsr:
                        if route:
                            dm |= 1 << route
                    self._dmrsr_mask = dm
                    self._active_mask = self._ier_mask | dm
                    self._route_gen += 1
                    if self._on_change is not None:
                        self._on_change()

    def _read_dmrsr(self, addr: int, width: int) -> int:
        return self._read_be(addr, width, self._read_dmrsr_byte)

    def _write_dmrsr(self, addr: int, width: int, val: int) -> None:
        self._write_be(addr, width, val, self._write_dmrsr_byte)

    def _read_irq_ctrl_byte(self, addr: int) -> int:
        if IRQCR_BASE <= addr < IRQCR_BASE + 16:
            return self.irqcr[addr - IRQCR_BASE]
        if IRQFLTE_BASE <= addr < IRQFLTE_BASE + 2:
            return self.irqflte[addr - IRQFLTE_BASE]
        if IRQFLTC_BASE <= addr < IRQFLTC_BASE + 4:
            return self.irqfltc[addr - IRQFLTC_BASE]
        return 0

    def _write_irq_ctrl_byte(self, addr: int, byte: int) -> None:
        b = byte & 0xFF
        if IRQCR_BASE <= addr < IRQCR_BASE + 16:
            self.irqcr[addr - IRQCR_BASE] = b
        elif IRQFLTE_BASE <= addr < IRQFLTE_BASE + 2:
            self.irqflte[addr - IRQFLTE_BASE] = b
        elif IRQFLTC_BASE <= addr < IRQFLTC_BASE + 4:
            self.irqfltc[addr - IRQFLTC_BASE] = b

    def _read_irq_ctrl(self, addr: int, width: int) -> int:
        return self._read_be(addr, width, self._read_irq_ctrl_byte)

    def _write_irq_ctrl(self, addr: int, width: int, val: int) -> None:
        self._write_be(addr, width, val, self._write_irq_ctrl_byte)

    # -- Interrupt control API -----------------------------------------------

    def on_dma_request(self, channel: int, handler: Callable[[], bool]) -> None:
        """Register the handler for a DMAC channel's routed requests."""
        self._dma_handlers[channel] = handler

    def raise_irq(self, vector: int) -> None:
        """Offer the request to DMAC before latching it for the CPU."""
        vector &= 0xFF
        if vector:
            for channel, route in enumerate(self.dmrsr):
                if route == vector:
                    handler = self._dma_handlers.get(channel)
                    if handler is not None and handler():
                        self.ir[vector] = 0
                        return
        self.ir[vector] = 1
        if self._on_change is not None and (self.ier[vector >> 3] & (1 << (vector & 7))):
            self._on_change()

    def clear_irq(self, vector: int) -> None:
        """Clear the latched interrupt request for ``vector``."""
        self.ir[vector & 0xFF] = 0

    def is_pending(self, vector: int) -> bool:
        """Return True if ``vector`` has a latched interrupt request."""
        return bool(self.ir[vector & 0xFF])

    def is_enabled(self, vector: int) -> bool:
        """Return True if ``vector`` is enabled in IER."""
        v = vector & 0xFF
        return bool(self.ier[v >> 3] & (1 << (v & 7)))

    def is_active_vector(self, vector: int) -> bool:
        """Return True if ``vector`` can interrupt the CPU or trigger DMAC."""
        return bool((self._active_mask >> (vector & 0xFF)) & 1)

    def priority(self, vector: int) -> int:
        """Return the configured 4-bit priority level for ``vector``."""
        return self.ipr[ipr_index(vector)] & 0x0F

    def dmrsr_value(self, ch: int = 0) -> int:
        """Return the DMRSR value for DMAC channel ``ch`` (0..7)."""
        if not (0 <= ch < 8):
            raise ValueError(f"DMAC channel out of range: {ch}")
        return self._dmrsr_raw[4 * ch]

    def pending_interrupt(self, psw: int) -> tuple[int, int] | None:
        """Return ``(vector, priority)`` of the highest-priority deliverable IRQ."""
        if not (psw & PSW_I):
            return None
        ir = self.ir
        v = ir.find(1)
        if v < 0:
            return None
        ier = self.ier
        ipr = self.ipr
        ipr_idx = _IPR_INDEX
        best_vec = -1
        best_prio = (psw >> 24) & 0x0F
        while v >= 0:
            if ier[v >> 3] & (1 << (v & 7)):
                prio = ipr[ipr_idx[v]] & 0x0F
                if prio > best_prio:
                    best_prio = prio
                    best_vec = v
            v = ir.find(1, v + 1)
        if best_vec < 0:
            return None
        return (best_vec, best_prio)

    def deliver_to(self, cpu) -> bool:
        """Deliver the highest-priority pending interrupt to ``cpu`` if eligible."""
        pending = self.pending_interrupt(cpu.psw)
        if pending is None:
            return False
        vec, ipl = pending
        if cpu.trigger_interrupt(vec, ipl):
            self.ir[vec] = 0
            self.delivered[vec] += 1
            return True
        return False

    def snapshot(self) -> dict:
        """Return a JSON-serializable summary of ICU state."""
        return {
            "pending_ir": [v for v in range(256) if self.ir[v]],
            "enabled_vectors": [v for v in range(256) if self.is_enabled(v)],
            "ipr": {str(v): self.priority(v) for v in range(256) if self.priority(v) != 0},
        }
