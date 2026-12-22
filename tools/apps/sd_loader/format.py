"""Binary container format (ABI v1) for microSD dynamically loaded RX71M apps (.app).

Layout (Big-Endian):
    [0x00..0x3F]  64 B SdAppHeader
    [0x40..]      code_size B payload (word-swapped RX71M code + optional unswapped rodata)
    [optional]    asset_size B trailing assets (read on demand by app via HostApiTable)

CRC32 covers ``header[0x00:0x38] + payload`` using standard IEEE 802.3 CRC32 (zlib.crc32).
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass
from struct import pack, unpack_from

from tools._id52 import dat
from tools.apps import app_hub as hub

APP_MAGIC = b"ID52APP\x00"
APP_ABI_VERSION = 1
APP_HEADER_SIZE = 64
APP_FLAG_PRESWAPPED = 1 << 0

# Lower 16 KiB of Zone 3 Foreground Scratchpad (0x5FD40..0x63D3F)
APP_LOAD_BASE = hub.SCRATCHPAD_ADDR
APP_ARENA_SIZE = 0x4000

_HEADER_FMT = ">8sHHIIIIIII16sII"
assert len(pack(_HEADER_FMT, APP_MAGIC, 0, 0, 0, 0, 0, 0, 0, 0, 0, b"", 0, 0)) == APP_HEADER_SIZE

# HostApiTable v1 field byte offsets (passed in R1 to on_enter / on_render)
API_ABI_VER = 0x00
API_LOAD_BASE = 0x04
API_ARENA_SIZE = 0x08
API_THEME_ADDR = 0x0C
API_FN_LCD_BLIT = 0x10
API_FN_LCD_FILL = 0x14
API_FN_LCD_REFRESH = 0x18
API_FN_BACKLIGHT = 0x1C
API_FN_DRAW_TEXT = 0x20
API_FN_FILL_STRIP = 0x24
API_FN_BLIT_STRIP = 0x28
API_FN_FS_OPEN = 0x2C
API_FN_FS_READ = 0x30
API_FN_FS_WRITE = 0x34
API_FN_FS_LSEEK = 0x38
API_FN_FS_CLOSE = 0x3C
# Extended v1 entries (0x40..0x8C, backwards-compatible with 0x00..0x3C)
API_FN_FS_WAIT = 0x40
API_FN_FS_OPEN_SUBMIT = 0x44
API_FN_FS_READ_SUBMIT = 0x48
API_FN_FS_WRITE_SUBMIT = 0x4C
API_FN_FS_LSEEK_SUBMIT = 0x50
API_FN_FS_MKDIR_SUBMIT = 0x54
API_FN_FS_RMDIR_SUBMIT = 0x58
API_FN_FS_OPENDIR_SUBMIT = 0x5C
API_FN_FS_CLOSEDIR_SUBMIT = 0x60
API_FN_FS_READDIR_SUBMIT = 0x64
API_FN_FS_UNLINK_SUBMIT = 0x68
API_SD_STATE_ADDR = 0x6C
API_FN_EEPROM_READ = 0x70
API_FN_SPI_INIT = 0x74
API_FN_SPI_RESET = 0x78
API_FN_SPI_READ = 0x7C
API_FN_SPI_PIN_A = 0x80
API_FN_SPI_PIN_B = 0x84
API_LCD_BUF_ADDR = 0x88
API_FN_REQUEST_TICK = 0x8C
HOST_API_SIZE = 0x90
HOST_API_COUNT = HOST_API_SIZE // 4


@dataclass(frozen=True)
class SdAppHeader:
    """Parsed 64-byte .app file header."""

    abi_ver: int
    flags: int
    code_size: int
    bss_size: int
    off_on_enter: int
    off_on_key: int
    off_on_render: int
    asset_offset: int
    asset_size: int
    title: str
    crc32: int
    reserved: int = 0


def _pad4(data: bytes) -> bytes:
    rem = len(data) & 3
    return data if rem == 0 else data + b"\x00" * (4 - rem)


def compute_app_crc32(header_prefix_56: bytes, payload: bytes) -> int:
    """Compute IEEE 802.3 CRC32 over header[0..55] followed by stored payload bytes."""
    if len(header_prefix_56) != 56:
        raise ValueError(f"Expected 56-byte header prefix, got {len(header_prefix_56)}")
    crc = zlib.crc32(header_prefix_56)
    return zlib.crc32(payload, crc) & 0xFFFFFFFF


def pack_sd_app(
    *,
    title: str,
    rx_code: bytes,
    off_on_enter: int,
    off_on_key: int,
    off_on_render: int,
    rodata: bytes = b"",
    bss_size: int = 0,
    assets: bytes = b"",
) -> bytes:
    """Pack fetch-order RX71M code + optional unswapped rodata into a .app binary."""
    if not rx_code:
        raise ValueError("rx_code must be non-empty")
    code_padded = _pad4(rx_code)
    swapped_code = dat.word_swap(code_padded)
    rodata_padded = _pad4(rodata)
    payload = swapped_code + rodata_padded
    code_size = len(payload)

    if bss_size < 0 or code_size + bss_size > APP_ARENA_SIZE:
        raise ValueError(
            f"App memory footprint ({code_size} + {bss_size} B) exceeds {APP_ARENA_SIZE} B arena"
        )
    for name, off in (
        ("off_on_enter", off_on_enter),
        ("off_on_key", off_on_key),
        ("off_on_render", off_on_render),
    ):
        if not 0 <= off < len(rx_code):
            raise ValueError(f"{name} ({off:#x}) out of code range (0..{len(rx_code):#x})")

    title_bytes = title.encode("ascii")[:16].ljust(16, b"\x00")
    asset_offset = (APP_HEADER_SIZE + code_size) if assets else 0
    asset_size = len(assets)

    prefix = pack(
        ">8sHHIIIIIII16s",
        APP_MAGIC,
        APP_ABI_VERSION,
        APP_FLAG_PRESWAPPED,
        code_size,
        bss_size,
        off_on_enter,
        off_on_key,
        off_on_render,
        asset_offset,
        asset_size,
        title_bytes,
    )
    crc = compute_app_crc32(prefix, payload)
    header = prefix + pack(">II", crc, 0)
    return header + payload + assets


def unpack_sd_app(blob: bytes) -> tuple[SdAppHeader, bytes, bytes]:
    """Parse and validate a .app binary, returning ``(header, payload, assets)``."""
    if len(blob) < APP_HEADER_SIZE:
        raise ValueError(f".app too small: {len(blob)} B < {APP_HEADER_SIZE} B")

    (
        magic,
        abi_ver,
        flags,
        code_size,
        bss_size,
        off_on_enter,
        off_on_key,
        off_on_render,
        asset_offset,
        asset_size,
        title_raw,
        crc32,
        reserved,
    ) = unpack_from(_HEADER_FMT, blob, 0)

    if magic != APP_MAGIC:
        raise ValueError(f"Bad .app magic: {magic!r}")
    if abi_ver != APP_ABI_VERSION:
        raise ValueError(f"Unsupported .app ABI version: {abi_ver}")
    if not (flags & APP_FLAG_PRESWAPPED):
        raise ValueError(f"Missing APP_FLAG_PRESWAPPED in flags: {flags:#x}")
    if code_size == 0 or (code_size & 3) != 0:
        raise ValueError(f"Invalid code_size: {code_size}")
    if code_size + bss_size > APP_ARENA_SIZE:
        raise ValueError(f"App exceeds arena: {code_size} + {bss_size} > {APP_ARENA_SIZE}")
    if len(blob) < APP_HEADER_SIZE + code_size:
        raise ValueError(f"Truncated .app payload: {len(blob)} < {APP_HEADER_SIZE + code_size}")
    for name, off in (
        ("off_on_enter", off_on_enter),
        ("off_on_key", off_on_key),
        ("off_on_render", off_on_render),
    ):
        if off >= code_size:
            raise ValueError(f"{name} ({off:#x}) >= code_size ({code_size:#x})")

    payload = blob[APP_HEADER_SIZE : APP_HEADER_SIZE + code_size]
    expected_crc = compute_app_crc32(blob[:56], payload)
    if crc32 != expected_crc:
        raise ValueError(f"CRC32 mismatch: header={crc32:#010x}, actual={expected_crc:#010x}")

    assets = b""
    if asset_size:
        if asset_offset < APP_HEADER_SIZE + code_size or asset_offset + asset_size > len(blob):
            raise ValueError(f"Invalid asset range: {asset_offset:#x}..{asset_offset + asset_size:#x}")
        assets = blob[asset_offset : asset_offset + asset_size]

    title = title_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    header = SdAppHeader(
        abi_ver=abi_ver,
        flags=flags,
        code_size=code_size,
        bss_size=bss_size,
        off_on_enter=off_on_enter,
        off_on_key=off_on_key,
        off_on_render=off_on_render,
        asset_offset=asset_offset,
        asset_size=asset_size,
        title=title,
        crc32=crc32,
        reserved=reserved,
    )
    return header, payload, assets
