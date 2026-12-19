"""16-bit parallel NOR commands observed when setting the opening picture."""

from pathlib import Path

from .storage import Chip

START = 0xFC0000
END = 0x1000000
SECTOR = 0x20000
UNLOCK = [(0xAAA, 0xAA), (0x554, 0x55)]
ERASE = UNLOCK + [(0xAAA, 0x80)] + UNLOCK
_ERASED_SECTOR = b"\xff" * SECTOR


class ParallelNor:
    def __init__(self, flash: bytearray):
        self.flash = flash
        self.chip = Chip(flash)
        self.path: Path | None = None
        self.programmed = 0
        self.erases = 0
        self._state = 0
        self._sector = 0
        self._count = 0
        self._start = -1
        self._expect = -1
        self._buf = bytearray()

    @property
    def pending(self) -> list[tuple[int, int]]:
        state = self._state
        if state == 0:
            return []
        if state <= 5:
            return list(ERASE[:state])
        items = [*UNLOCK, (self._sector, 0x25)]
        if state == 6:
            return items
        items.append((self._sector, self._count // 2 - 1))
        buf = self._buf
        start = self._start
        for i in range(0, len(buf), 2):
            items.append((start + i, (buf[i] << 8) | buf[i + 1]))
        return items

    @pending.setter
    def pending(self, items: list[tuple[int, int]]) -> None:
        self._state = 0
        self._sector = 0
        self._count = 0
        self._start = -1
        self._expect = -1
        self._buf.clear()
        for off, val in items:
            self.write(off, val)

    def commit(self, offset: int, data: bytes) -> None:
        if not self.chip.commit(offset, data):
            return
        if len(data) == SECTOR:
            self.erases += 1
        else:
            self.programmed += len(data)
        if self.path is not None and START <= offset < END:
            if not self.path.exists():
                self.path.write_bytes(self.flash[START:END])
            else:
                with self.path.open("r+b") as f:
                    f.seek(offset - START)
                    f.write(data)

    def write(self, offset: int, value: int) -> None:
        state = self._state
        if state == 0:
            if offset % END == 0xAAA and value == 0xAA:
                self._state = 1
            return
        if state == 1:
            self._state = 2 if (offset % END == 0x554 and value == 0x55) else 0
            return
        if state == 2:
            if offset % END == 0xAAA and value == 0x80:
                self._state = 3
            elif offset % SECTOR == 0 and value == 0x25:
                self._sector = offset
                self._state = 6
            else:
                self._state = 0
            return
        if state == 3:
            self._state = 4 if (offset % END == 0xAAA and value == 0xAA) else 0
            return
        if state == 4:
            self._state = 5 if (offset % END == 0x554 and value == 0x55) else 0
            return
        if state == 5:
            self._state = 0
            if offset % SECTOR == 0 and value == 0x30:
                self.commit(offset, _ERASED_SECTOR)
            return
        if state == 6:
            if offset == self._sector and value < 32:
                self._count = (value + 1) * 2
                self._start = -1
                self._expect = -1
                self._buf.clear()
                self._state = 7
            else:
                self._state = 0
            return
        if state == 7:
            if self._start < 0:
                if (
                    offset < self._sector
                    or offset + self._count > self._sector + SECTOR
                    or (offset & 1)
                ):
                    self._state = 0
                    return
                self._start = offset
                self._expect = offset
            if offset != self._expect:
                self._state = 0
                return
            buf = self._buf
            buf.append((value >> 8) & 0xFF)
            buf.append(value & 0xFF)
            self._expect = offset + 2
            if len(buf) == self._count:
                self._state = 8
            return
        # state == 8: buffer program confirm
        self._state = 0
        if offset == self._sector and value == 0x29:
            start = self._start
            size = self._count
            old = self.flash[start : start + size]
            merged = (
                int.from_bytes(old, "big") & int.from_bytes(self._buf, "big")
            ).to_bytes(size, "big")
            self.commit(start, merged)
