"""Firmware header identification and diagnostics."""

import re
from typing import Any


_HEADER_OFFSETS = (0, 0x8000)
_MODEL_PREFIXES = (b"DX3867 ", b"DX4389 ")


def firmware_header_offset(rom: bytes) -> int | None:
    """Return the offset (0 or 0x8000) where a valid ICOM RX firmware header starts."""
    for base in _HEADER_OFFSETS:
        if len(rom) < base + 0x28:
            continue
        raw_fw = rom[base : base + 8].split(b"\0", 1)[0]
        raw_rx = rom[base + 0x1C : base + 0x28]
        if not raw_rx.startswith(_MODEL_PREFIXES):
            continue
        try:
            fw = raw_fw.decode("ascii")
            rx = raw_rx[7:12].decode("ascii")
        except UnicodeDecodeError:
            continue
        if re.fullmatch(r"\d+\.\d{2}-\d{3}", fw) and re.fullmatch(r"V\d+\.\d{2}", rx):
            return base
    return None


def firmware_identity(rom: bytes) -> tuple[str, str] | None:
    """Extract (firmware version, RX firmware version) from the ROM header."""
    base = firmware_header_offset(rom)
    if base is None:
        return None
    fw = rom[base : base + 8].split(b"\0", 1)[0].decode("ascii")
    rx = rom[base + 0x23 : base + 0x28].decode("ascii")
    return fw, rx


def image_diagnostics(rom: bytes) -> dict[str, Any]:
    """Check image identity/integrity without relying on a fixed firmware version."""
    identity = firmware_identity(rom)
    issues: list[str] = []
    if not rom:
        issues.append("ROM 镜像为空")
    elif len(rom) % 4:
        issues.append(f"ROM 长度未按 4 字节对齐: {len(rom)}")
    if identity is None:
        issues.append("无法识别固件版本头或 RX 版本头")
    return {
        "size": len(rom),
        "firmware": identity[0] if identity else None,
        "rx": identity[1] if identity else None,
        "valid": not issues,
        "issues": issues,
    }
