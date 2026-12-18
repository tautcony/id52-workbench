"""Synthetic chip images for emulator CLI tests."""

from pathlib import Path

from emu.core.storage import PARTS
from emu.runtime.images import EEPROM, EEPROM_SIZE, IMAGES


def write_runtime(root: Path) -> None:
    root.mkdir(exist_ok=True)
    for key, name in IMAGES.items():
        part = PARTS[key]
        with (root / name).open("wb") as image:
            image.truncate(part.size)
            if key == "rx-code":
                image.seek(part.offset)
                image.write(bytes.fromhex("002e0303"))  # NOP, NOP, BRA.B 0 in RX fetch order
                image.seek(part.size - 4)
                image.write(bytes.fromhex("ffe00000"))
    (root / EEPROM).write_bytes(b"\xff" * EEPROM_SIZE)
