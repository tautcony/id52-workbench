"""ID-52 clone images and raw EEPROM dumps."""

import hashlib
from pathlib import Path

EEPROM_SIZE = 0x40000
CLONE_SIZE = 0x3EA40


def parse_icf(text: str) -> bytes:
    """Parse an Icom Clone Format (.icf) ASCII hex file into a 256 KB EEPROM image."""
    buf = bytearray(b"\xff" * EEPROM_SIZE)
    has_data = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if len(line) == 8:
            int(line, 16)  # model/header line, e.g. 38670001
            continue
        if len(line) < 10:
            raise ValueError(f"无效的 ICF 数据行：{line!r}")
        addr = int(line[:8], 16)
        length = int(line[8:10], 16)
        data = bytes.fromhex(line[10:])
        if len(data) != length:
            raise ValueError(f"ICF 行长度不匹配：0x{addr:08X} 声明 {length} B，实际 {len(data)} B")
        if addr < 0 or addr + length > EEPROM_SIZE:
            raise ValueError(f"ICF 地址超出 256 KB EEPROM 范围：0x{addr:08X}+{length}")
        has_data |= bool(length)
        buf[addr:addr + length] = data
    if not has_data:
        raise ValueError("ICF 缺少数据记录")
    return bytes(buf)


def encode_icf(image: bytes) -> bytes:
    if not 0 < len(image) <= EEPROM_SIZE:
        raise ValueError("BIN 长度应为 1 至 262144 字节")
    image = image.ljust(EEPROM_SIZE, b"\xff")
    end = CLONE_SIZE if not image[CLONE_SIZE:].strip(b"\xff") else EEPROM_SIZE
    lines = ["38670001", "#Comment=", "#MapRev=3", "#EtcData=200001"]
    # Model 3867 expands to 33 88 66 77 38 67 for the ICF checksum.
    digest = hashlib.md5(bytes.fromhex("338866773867"))
    for addr in range(0, end, 64):
        record = addr.to_bytes(4, "big") + b"\x40" + image[addr:addr + 64]
        digest.update(record)
        lines.append(record.hex().upper())
    lines.append("#CD=" + digest.hexdigest().upper())
    return ("\r\n".join(lines) + "\r\n").encode("ascii")


def is_icf(path: Path, raw: bytes) -> bool:
    return path.suffix.lower() == ".icf" or raw.lstrip().startswith(
        (b"38670001\r", b"38670001\n", b"#Comment=", b"#MapRev=")
    )


def load_eeprom_file(path: Path) -> bytes:
    """Load either a raw binary EEPROM dump (<=256 KB) or an Icom .icf text file."""
    raw = path.read_bytes()
    if is_icf(path, raw):
        return parse_icf(raw.decode("ascii"))
    return raw
