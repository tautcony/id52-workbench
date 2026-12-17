"""Firmware header identification and diagnostics."""

import re
from typing import Any


def firmware_identity(rom: bytes) -> tuple[str, str] | None:
    """Extract (firmware version, RX firmware version) from the ROM header."""
    if len(rom) < 0x28:
        return None
    raw_fw = rom[:8].split(b"\0", 1)[0]
    raw_rx = rom[0x1C:0x28]
    if not raw_rx.startswith(b"DX3867 "):
        return None
    try:
        fw = raw_fw.decode("ascii")
        rx = raw_rx[7:12].decode("ascii")
    except UnicodeDecodeError:
        return None
    if not re.fullmatch(r"\d+\.\d{2}-\d{3}", fw):
        return None
    if not re.fullmatch(r"V\d+\.\d{2}", rx):
        return None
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
