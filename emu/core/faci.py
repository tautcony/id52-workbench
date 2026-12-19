"""RX71M FACI synchronous program/erase subset (R01UH0435EJ0121, tables 3.1 and 5.1)."""

from .storage import Chip

COMMAND = 0x007E0000
REG = 0x007FE000
DATA = 0x00100000
CODE = 0xFFC00000


class FlashController:
    def __init__(self, mem, code: Chip, data: Chip):
        self.mem = mem
        self.code = code
        self.data = data
        self.protect = 2
        self.mode = self.start = self.end = self.error = self.blank = 0
        self.pending: list[int] = []
        mem.bind_register(0x8C296, 1, lambda: self.protect, self.set_protect, name="FWEPROR")

    def set_protect(self, value):
        self.protect = value & 3

    def read(self, addr, width):
        if REG + 0x80 <= addr and addr + width <= REG + 0x84:
            shift = 8 * (REG + 0x84 - addr - width)
            return ((0x8000 | self.error) >> shift) & ((1 << (8 * width)) - 1)
        return {
            0x10: 0x10 if self.error else 0,
            0x30: self.start,
            0x34: self.end,
            0x84: self.mode,
            0xD4: self.blank,
        }.get(addr - REG, 0)

    def write(self, addr, width, value):
        if addr == REG + 0x84 and width == 2 and value in (0xAA00, 0xAA01, 0xAA80):
            self.mode = value & 255
            self.pending.clear()
        elif addr == REG + 0x30 and width == 4:
            self.start = value
        elif addr == REG + 0x34 and width == 4:
            self.end = value
        elif addr == COMMAND:
            self.command(width, value)

    def command(self, width, value):
        if width == 1 and value in (0x50, 0xB3):
            self.error = 0
            self.pending.clear()
            return
        if self.error:
            return
        code = self.mode == 1
        count = 128 if code else 2
        p = self.pending
        if width == 1 and ((not p and value in (0x20, 0xE8, 0x71)) or (p == [0xE8] and value == count)):
            p.append(value)
            return
        if width == 2 and p[:2] == [0xE8, count] and len(p) < count + 2:
            p.append(value)
            return
        self.pending = []
        self.error = 0x4000
        if self.protect != 1 or not self.mode or width != 1 or value != 0xD0:
            return
        chip = self.code if code else self.data
        off = self.start - (CODE if code else DATA)
        if not 0 <= off < len(chip.data):
            return
        if (
            p == [0x71]
            and not code
            and self.start <= self.end < DATA + len(chip.data)
            and not (self.start | self.end) & 3
        ):
            self.blank = int(any(v != 255 for v in chip.data[off : self.end - DATA + 4]))
            self.error = 0
            return
        if p == [0x20]:
            size = (0x2000 if off >= len(chip.data) - 0x10000 else 0x8000) if code else 64
            payload = b"\xff" * size
        elif len(p) == count + 2:
            payload = b"".join(v.to_bytes(2, "big") for v in p[2:])
            if any((a & b) != b for a, b in zip(chip.data[off : off + len(payload)], payload)):
                self.error = 0x1000
                return
        else:
            return
        if off % len(payload):
            return
        if not chip.commit(off, payload):
            self.error = 0x2000 if p == [0x20] else 0x1000
            return
        if code:
            self.mem.refresh_code(off, len(payload))
        self.error = 0
