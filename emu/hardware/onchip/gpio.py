"""General-Purpose I/O (PORT) controller for Renesas RX64M/RX71M."""

from __future__ import annotations

from collections.abc import Callable

from emu.core.memory import MemoryBus

PORT0 = 0
PORT1 = 1
PORT2 = 2
PORT3 = 3
PORT4 = 4
PORT5 = 5
PORT6 = 6
PORT7 = 7
PORT8 = 8
PORT9 = 9
PORTA = 10
PORTB = 11
PORTC = 12
PORTD = 13
PORTE = 14
PORTF = 15
PORTG = 16
PORTJ = 18

GPIO_BASE = 0x0008C000
GPIO_SIZE = 0x100

_NUM_PORTS = 32


class GpioController:
    """Renesas RX PORT peripheral (`0x0008C000..0x0008C0FF`)."""

    def __init__(self) -> None:
        self.pdr = bytearray(_NUM_PORTS)
        self.podr = bytearray(_NUM_PORTS)
        self.pmr = bytearray(_NUM_PORTS)
        self.odr = bytearray(_NUM_PORTS * 2)
        self.pcr = bytearray(_NUM_PORTS)
        self.dscr = bytearray(_NUM_PORTS)

        self.ext_mask = bytearray(_NUM_PORTS)
        self.ext_drive = bytearray(_NUM_PORTS)
        self.default_pull = bytearray(_NUM_PORTS)
        self._od_mask = bytearray(_NUM_PORTS)

        self._watchers: dict[
            tuple[int, int], list[Callable[[int, int, int, int], None]]
        ] = {}
        self._pin_watchers: list[tuple[Callable[[int, int, int, int], None], ...]] = [
            () for _ in range(_NUM_PORTS * 8)
        ]
        self._single_watcher: list[Callable[[int, int, int, int], None] | None] = [
            None
        ] * (_NUM_PORTS * 8)
        self._watched_ports: set[int] = set()
        self._watched_mask = bytearray(_NUM_PORTS)

    def install(self, mem: MemoryBus) -> None:
        mem.bind_region(
            GPIO_BASE,
            GPIO_SIZE,
            read=self._read,
            write=self._write,
            name="gpio",
        )

    def reset(self) -> None:
        for buf in (self.pdr, self.podr, self.pmr, self.odr, self.pcr, self.dscr, self._od_mask):
            for i in range(len(buf)):
                buf[i] = 0

    def set_external_input(self, port: int, pin: int, level: int | None) -> None:
        bit = 1 << pin
        watched = bool(self._watched_mask[port] & bit)
        old_val = self.read_port(port) if watched else 0
        if level is None:
            self.ext_mask[port] &= ~bit
            self.ext_drive[port] &= ~bit
        else:
            self.ext_mask[port] |= bit
            if level:
                self.ext_drive[port] |= bit
            else:
                self.ext_drive[port] &= ~bit
        if watched:
            self._notify_port_change(port, old_val)

    def set_default_pull(self, port: int, mask: int, high: bool = True) -> None:
        mask &= 0xFF
        if high:
            self.default_pull[port] |= mask
        else:
            self.default_pull[port] &= ~mask

    def read_pin(self, port: int, pin: int) -> int:
        bit = 1 << pin
        odr_byte = self.odr[port * 2 + (pin >> 2)]
        open_drain = bool(odr_byte & (1 << ((pin & 3) * 2)))
        if self.pdr[port] & bit:
            if not (open_drain and (self.podr[port] & bit) != 0):
                return 1 if (self.podr[port] & bit) else 0
        if self.ext_mask[port] & bit:
            return 1 if (self.ext_drive[port] & bit) else 0
        if (self.pcr[port] & bit) or (self.default_pull[port] & bit):
            return 1
        return 0

    def read_port(self, port: int) -> int:
        pdr = self.pdr[port]
        podr = self.podr[port]
        driving = pdr & ~(self._od_mask[port] & podr)
        ext = ~driving & self.ext_mask[port]
        pull = ~driving & ~ext
        return (
            (driving & podr)
            | (ext & self.ext_drive[port])
            | (pull & (self.pcr[port] | self.default_pull[port]))
        ) & 0xFF

    def watch_pin(
        self,
        port: int,
        pin: int,
        callback: Callable[[int, int, int, int], None],
    ) -> None:
        self._watchers.setdefault((port, pin), []).append(callback)
        slot = (port << 3) | pin
        cbs = self._pin_watchers[slot] + (callback,)
        self._pin_watchers[slot] = cbs
        self._single_watcher[slot] = callback if len(cbs) == 1 else None
        self._watched_ports.add(port)
        self._watched_mask[port] |= 1 << pin

    def _notify_port_change(self, port: int, old_val: int) -> None:
        new_val = self.read_port(port)
        diff = (old_val ^ new_val) & self._watched_mask[port]
        if not diff:
            return
        base = port << 3
        if (diff & (diff - 1)) == 0:
            pin = diff.bit_length() - 1
            slot = base | pin
            cb = self._single_watcher[slot]
            if cb is not None:
                cb(port, pin, (old_val >> pin) & 1, (new_val >> pin) & 1)
                return
            cbs = self._pin_watchers[slot]
            if cbs:
                old_lvl = (old_val >> pin) & 1
                new_lvl = (new_val >> pin) & 1
                for fn in cbs:
                    fn(port, pin, old_lvl, new_lvl)
            return
        pin_watchers = self._pin_watchers
        while diff:
            lsb = diff & -diff
            pin = lsb.bit_length() - 1
            diff ^= lsb
            cbs = pin_watchers[base | pin]
            if cbs:
                old_lvl = (old_val >> pin) & 1
                new_lvl = (new_val >> pin) & 1
                for cb in cbs:
                    cb(port, pin, old_lvl, new_lvl)

    def _read_byte(self, offset: int) -> int:
        if offset < 0x20:
            return self.pdr[offset]
        if offset < 0x40:
            return self.podr[offset - 0x20]
        if offset < 0x60:
            return self.read_port(offset - 0x40)
        if offset < 0x80:
            return self.pmr[offset - 0x60]
        if offset < 0xC0:
            return self.odr[offset - 0x80]
        if offset < 0xE0:
            return self.pcr[offset - 0xC0]
        return self.dscr[offset - 0xE0]

    def _write_byte(self, offset: int, val: int) -> None:
        val &= 0xFF
        if offset < 0x20:
            port = offset
            old_reg = self.pdr[port]
            if old_reg == val:
                return
            wmask = self._watched_mask[port]
            if wmask and ((old_reg ^ val) & wmask):
                old_val = self.read_port(port)
                self.pdr[port] = val
                self._notify_port_change(port, old_val)
            else:
                self.pdr[port] = val
        elif offset < 0x40:
            port = offset - 0x20
            old_reg = self.podr[port]
            if old_reg == val:
                return
            wmask = self._watched_mask[port]
            if wmask and ((old_reg ^ val) & wmask):
                old_val = self.read_port(port)
                self.podr[port] = val
                self._notify_port_change(port, old_val)
            else:
                self.podr[port] = val
        elif offset < 0x60:
            # PIDR is read-only.
            return
        elif offset < 0x80:
            self.pmr[offset - 0x60] = val
        elif offset < 0xC0:
            idx = offset - 0x80
            if self.odr[idx] == val:
                return
            port = idx >> 1
            watched = bool(self._watched_mask[port])
            old_val = self.read_port(port) if watched else 0
            self.odr[idx] = val
            lo = self.odr[port * 2]
            hi = self.odr[port * 2 + 1]
            self._od_mask[port] = (
                (lo & 1) | ((lo >> 1) & 2) | ((lo >> 2) & 4) | ((lo >> 3) & 8)
                | ((hi & 1) << 4) | ((hi & 4) << 3) | ((hi & 16) << 2) | ((hi & 64) << 1)
            )
            if watched:
                self._notify_port_change(port, old_val)
        elif offset < 0xE0:
            port = offset - 0xC0
            old_reg = self.pcr[port]
            if old_reg == val:
                return
            wmask = self._watched_mask[port]
            if wmask and ((old_reg ^ val) & wmask):
                old_val = self.read_port(port)
                self.pcr[port] = val
                self._notify_port_change(port, old_val)
            else:
                self.pcr[port] = val
        else:
            self.dscr[offset - 0xE0] = val

    def _read(self, addr: int, size: int) -> int:
        offset = addr - GPIO_BASE
        if size == 1:
            return self._read_byte(offset)
        val = 0
        for i in range(size):
            val = (val << 8) | self._read_byte(offset + i)
        return val

    def _write(self, addr: int, size: int, value: int) -> None:
        offset = addr - GPIO_BASE
        if size == 1:
            self._write_byte(offset, value)
            return
        for i in range(size):
            shift = (size - 1 - i) * 8
            self._write_byte(offset + i, (value >> shift) & 0xFF)
