"""RX71M FACI synchronous program/erase subset (R01UH0435EJ0121, tables 3.1 and 5.1)."""

from .storage import Chip

COMMAND = 0x007E0000
FCU_RAM = 0x007F8000
FCU_SIZE = 0x1000
FCU_ROM = 0xFEFFF000
REG = 0x007FE000
DATA = 0x00100000
CODE = 0xFFC00000

# Deterministic 4 KiB placeholder for the on-chip FCU firmware ROM (0xFEFFF000..0xFEFFFFFF).
_FCU_ROM_IMAGE = b"RX71FCU\x00" * (FCU_SIZE // 8)


class FlashController:
    def __init__(self, mem, code: Chip, data: Chip):
        self.mem = mem
        self.code = code
        self.data = data
        self.protect = 2
        self.mode = self.start = self.end = self.error = self.blank = 0
        self.fprotr = 0
        self.fcurame = 0
        self.fcpsr = 0
        self.freg_e0 = 0
        self.fpckar = 0
        self.fastat = 0
        self.fcu_ram = bytearray(FCU_SIZE)
        self.fcu_rom = _FCU_ROM_IMAGE
        self.fcu_loaded = False
        self.pending: list[int] = []
        mem.bind_register(0x8C296, 1, lambda: self.protect, self.set_protect, name="FWEPROR")

    def set_protect(self, value):
        self.protect = value & 3

    def read_fcu_rom(self, addr: int, width: int) -> int:
        off = addr - FCU_ROM
        if not (0 <= off and off + width <= FCU_SIZE):
            return 0
        val = 0
        for i in range(width):
            val = (val << 8) | self.fcu_rom[off + i]
        return val

    def read_fcu_ram(self, addr: int, width: int) -> int:
        if self.mode != 0 or not (self.fcurame & 1):
            return 0
        off = addr - FCU_RAM
        if not (0 <= off and off + width <= FCU_SIZE):
            return 0
        val = 0
        for i in range(width):
            val = (val << 8) | self.fcu_ram[off + i]
        return val

    def write_fcu_ram(self, addr: int, width: int, value: int) -> None:
        # FCURAME.FCRME (bit 0) and FRAMTRAN (bit 1) must both be 1 while not in P/E mode.
        if self.mode != 0 or self.fcurame != 3:
            return
        off = addr - FCU_RAM
        if not (0 <= off and off + width <= FCU_SIZE):
            return
        for i in range(width):
            shift = 8 * (width - 1 - i)
            self.fcu_ram[off + i] = (value >> shift) & 0xFF
        if not self.fcu_loaded and off + width == FCU_SIZE and self.fcu_ram == self.fcu_rom:
            self.fcu_loaded = True

    def read(self, addr, width):
        if REG + 0x80 <= addr and addr + width <= REG + 0x84:
            shift = 8 * (REG + 0x84 - addr - width)
            return ((0x8000 | self.error) >> shift) & ((1 << (8 * width)) - 1)
        return {
            0x10: self.fastat | (0x10 if self.error else 0),
            0x30: self.start,
            0x34: self.end,
            0x54: self.fcurame,
            0x84: self.mode,
            0x88: self.fprotr,
            0xC0: self.fcpsr,
            0xD4: self.blank,
            0xE0: self.freg_e0,
            0xE4: self.fpckar,
        }.get(addr - REG, 0)

    def write(self, addr, width, value):
        if addr == REG + 0x10 and width == 1:
            # Writing 0 clears ROMAE (bit 7) / DFLAE (bit 3); writing 1 leaves them unchanged.
            self.fastat &= value & 0x88
        elif addr == REG + 0x30 and width == 4:
            self.start = value
        elif addr == REG + 0x34 and width == 4:
            self.end = value
        elif addr == REG + 0x54 and width == 2 and (value >> 8) == 0xC4:
            if self.mode == 0:
                self.fcurame = value & 3
        elif addr == REG + 0x84 and width == 2 and value in (0xAA00, 0xAA01, 0xAA80):
            target = value & 0xFF
            if target != 0 and self.fcurame != 0:
                # Cannot enter P/E mode while FCU RAM access is enabled.
                return
            self.mode = target
            if target == 0:
                self.fprotr = 0
            self.pending.clear()
        elif addr == REG + 0x88 and width == 2 and (value >> 8) == 0x55:
            if self.mode != 0:
                self.fprotr = value & 1
        elif addr == REG + 0xC0 and width == 2:
            self.fcpsr = value & 1
        elif addr == REG + 0xE0 and width == 2:
            self.freg_e0 = value & 0xFFFF
        elif addr == REG + 0xE4 and width == 2 and (value >> 8) == 0x1E:
            self.fpckar = value & 0xFF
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
        # FCLK notification (4..60 MHz) and FCU firmware transfer are required for P/E commands.
        if not (4 <= self.fpckar <= 60) or not self.fcu_loaded:
            return
        # Code Flash erase/program requires FPROTR.FPROTCN=1 (lock-bit protection disabled).
        if code and not self.fprotr:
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
