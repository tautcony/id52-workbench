"""16-bit parallel NOR commands observed when setting the opening picture."""

from pathlib import Path

START = 0xFC0000
END = 0x1000000
SECTOR = 0x20000
UNLOCK = [(0xAAA, 0xAA), (0x554, 0x55)]
ERASE = UNLOCK + [(0xAAA, 0x80)] + UNLOCK


class PictureNor:
    def __init__(self, flash: bytearray):
        self.flash = flash
        self.path: Path | None = None
        self.programmed = 0
        self.erases = 0
        self.pending: list[tuple[int, int]] = []

    def commit(self, offset: int, data: bytes) -> None:
        self.flash[offset : offset + len(data)] = data
        if self.path is not None:
            if not self.path.exists():
                self.path.write_bytes(self.flash[START:END])
            else:
                with self.path.open("r+b") as f:
                    f.seek(offset - START)
                    f.write(data)

    def write(self, offset: int, value: int) -> None:
        pending = self.pending
        pending.append((offset, value))
        if pending == ERASE[: len(pending)]:
            return
        if pending[:-1] == ERASE and offset in (START, START + SECTOR) and value == 0x30:
            self.erases += 1
            self.commit(offset, b"\xff" * SECTOR)
        elif len(pending) >= 3 and pending[:2] == UNLOCK and pending[2] in ((START, 0x25), (START + SECTOR, 0x25)):
            if len(pending) == 3:
                return
            sector = pending[2][0]
            addr, count = pending[3]
            if addr == sector and count < 32:
                if len(pending) < count + 6:
                    return
                start = pending[4][0]
                end = start + 2 * (count + 1)
                if (
                    offset == sector
                    and value == 0x29
                    and sector <= start
                    and end <= sector + SECTOR
                    and start % 2 == 0
                    and all(a == start + 2 * i for i, (a, _) in enumerate(pending[4:-1]))
                ):
                    data = b"".join(v.to_bytes(2, "big") for _, v in pending[4:-1])
                    self.programmed += len(data)
                    self.commit(start, bytes(a & b for a, b in zip(self.flash[start:end], data)))
        pending.clear()
